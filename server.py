"""oMLX-image: FLUX.1-dev text-to-image + image-edit micro-service.

Restored from the oMLX blog draft, extended with /v1/images/edits
(backed by mflux image-edit models, e.g. flux2-klein-4b, quantize 4,
--low-ram) so Hermes clients on other hosts can edit/compose images
using the Mac's GPU instead of running heavy models locally.
"""
import base64
import binascii
import gc
import glob
import io
import os
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Header, HTTPException
from PIL import Image
from pydantic import BaseModel

app = FastAPI()
lock = threading.Lock()

API_KEY = os.getenv("IMAGE_API_KEY", "")
OMLX_URL = os.getenv("OMLX_URL", "http://127.0.0.1:8000")
OMLX_KEY = os.getenv("OMLX_API_KEY", "")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MFLUX_BIN = os.path.join(BASE_DIR, ".venv/bin/mflux-generate-flux3")
GEN_MODEL = os.getenv("GEN_MODEL", "flux3-image-klein")
EDIT_BIN = os.getenv("EDIT_BIN", os.path.join(BASE_DIR, ".venv/bin/mflux-generate-flux3-edit"))
EDIT_MODEL = os.getenv("EDIT_MODEL", "flux3-image-klein")
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGES = 4
MAX_BODY = 25 * 1024 * 1024


class ImgReq(BaseModel):
    prompt: str
    width: int = 1920
    height: int = 1080
    steps: int = 16


class EditReq(BaseModel):
    prompt: str
    images: list[str]  # base64-encoded JPEG/PNG, in reference order
    width: int = 1024
    height: int = 1024
    steps: int = 16
    model: str = ""  # override EDIT_MODEL when set


def _check_auth(authorization: str):
    if API_KEY and authorization != f"Bearer {API_KEY}":
        raise HTTPException(status_code=401, detail="Invalid API key")


def free_omlx_ram():
    if not OMLX_KEY:
        return
    headers = {"Authorization": f"Bearer {OMLX_KEY}"}
    models_to_unload = ["Muse-Glimmer-1.5-30B-oQ3h", "agent-main"]
    try:
        r = httpx.get(f"{OMLX_URL}/v1/models", headers=headers, timeout=5)
        if r.status_code == 200:
            for m in r.json().get("data", []):
                mid = m.get("id")
                if mid and mid not in models_to_unload:
                    models_to_unload.insert(0, mid)
    except Exception:
        pass
    for mid in models_to_unload:
        encoded_id = quote(mid, safe="")
        for prefix in ("/v1/models", "/admin/api/models"):
            try:
                res = httpx.post(f"{OMLX_URL}{prefix}/{encoded_id}/unload",
                                 headers=headers, timeout=10)
                if res.status_code < 400:
                    time.sleep(2)
                    return
            except Exception:
                pass


def _b64_png(path: str) -> str:
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()


def _decode_reference(encoded: str, dest: str):
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Invalid base64 reference image")
    if len(raw) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Reference image exceeds 10 MB")
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            if im.format not in ("PNG", "JPEG", "WEBP"):
                raise HTTPException(status_code=400, detail=f"Unsupported image format: {im.format}")
            ext = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}[im.format]
            im.convert("RGB").save(dest, format="PNG")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Undecodable reference image: {exc}")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [
        {"id": "agent-image", "object": "model"},
        {"id": "agent-image-edit", "object": "model"},
    ]}


@app.post("/v1/images/generations")
def generate(req: ImgReq, authorization: str = Header(default="")):
    _check_auth(authorization)
    if not req.prompt or len(req.prompt) > 4096:
        raise HTTPException(status_code=400, detail="Prompt must be 1-4096 characters")
    with lock:
        free_omlx_ram()
        gen_w = 1280 if req.width > 1280 else req.width
        gen_h = 720 if req.height > 720 else req.height
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "out.png")
            subprocess.run(
                [MFLUX_BIN, "--model", GEN_MODEL, "--prompt", req.prompt,
                 "--quantize", "4", "--low-ram",
                 "--width", str(gen_w), "--height", str(gen_h),
                 "--steps", str(req.steps), "--output", out_path],
                check=True)
            files = glob.glob(os.path.join(tmpdir, "*.png"))
            actual = files[0] if files else out_path
            if (gen_w, gen_h) != (req.width, req.height):
                with Image.open(actual) as im:
                    im.resize((req.width, req.height), Image.Resampling.LANCZOS).save(actual, format="PNG")
            result = _b64_png(actual)
            gc.collect()
            return {"data": [{"b64_json": result}]}


@app.post("/v1/images/edits")
def edit(req: EditReq, authorization: str = Header(default="")):
    _check_auth(authorization)
    if not req.prompt or len(req.prompt) > 4096:
        raise HTTPException(status_code=400, detail="Prompt must be 1-4096 characters")
    if not req.images or len(req.images) > MAX_IMAGES:
        raise HTTPException(status_code=400, detail=f"Provide 1 to {MAX_IMAGES} reference images")
    model = req.model or EDIT_MODEL
    with lock:
        free_omlx_ram()
        with tempfile.TemporaryDirectory() as tmpdir:
            paths = []
            for i, encoded in enumerate(req.images):
                dest = os.path.join(tmpdir, f"ref-{i}.png")
                _decode_reference(encoded, dest)
                paths.append(dest)
            out_path = os.path.join(tmpdir, "edit.png")
            cmd = [EDIT_BIN, "--model", model, "--prompt", req.prompt,
                   "--quantize", "4", "--low-ram",
                   "--width", str(req.width), "--height", str(req.height),
                   "--steps", str(req.steps), "--output", out_path]
            cmd += ["--image-paths", *paths]
            subprocess.run(cmd, check=True)
            files = glob.glob(os.path.join(tmpdir, "*.png"))
            files = [f for f in files if "ref-" not in os.path.basename(f)] or [out_path]
            result = _b64_png(files[0])
            gc.collect()
            return {"data": [{"b64_json": result}]}
