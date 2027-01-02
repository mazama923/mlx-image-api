"""Hermes image generation/editing via the local omlx-image endpoint.

Text-to-image: FLUX.1-dev. Image editing/composition: mflux edit models
(server /v1/images/edits) on the Mac - reference images are fetched and
forwarded as base64, never processed on the client host.
"""
import base64
import binascii
import http.client
import json
import os
import urllib.request
from urllib.parse import urlsplit

from agent.image_gen_provider import ImageGenProvider, error_response, save_b64_image, success_response
from agent.secret_scope import get_secret

MODEL = 'agent-image'
EDIT_MODEL = 'agent-image-edit'
DEFAULT_URL = 'http://<ip-lan>:8001/v1'
MAX_BODY = 25 * 1024 * 1024
MAX_REF_BYTES = 10 * 1024 * 1024
PNG_MAGIC = bytes.fromhex('89504e470d0a1a0a')

ASPECT_SIZES = {
    'landscape': (1920, 1080),
    'portrait': (1080, 1920),
    'square': (1024, 1024),
}
EDIT_SIZES = {
    'landscape': (1820, 1024),
    'portrait': (1024, 1820),
    'square': (1024, 1024),
}


def _reference_bytes(ref):
    """Return raw bytes of a local path, file:// URL, http(s) URL, or data: URI."""
    if ref.startswith('data:'):
        _, _, data = ref.partition(',')
        raw = base64.b64decode(data)
    elif ref.startswith('file://'):
        with open(ref[len('file://'):], 'rb') as fh:
            raw = fh.read(MAX_REF_BYTES + 1)
    elif ref.startswith(('http://', 'https://')):
        with urllib.request.urlopen(ref, timeout=60) as resp:
            raw = resp.read(MAX_REF_BYTES + 1)
    else:
        with open(ref, 'rb') as fh:
            raw = fh.read(MAX_REF_BYTES + 1)
    if len(raw) > MAX_REF_BYTES:
        raise ValueError('Reference image exceeds 10 MB')
    return raw


def _load_reference(ref):
    return base64.b64encode(_reference_bytes(ref)).decode()


def _image_size(raw):
    """(width, height) for PNG/JPEG/WebP bytes, or None if not parseable."""
    import struct
    if raw[:8] == b'\x89PNG\r\n\x1a\n' and len(raw) >= 24:
        return struct.unpack('>II', raw[16:24])
    if raw[:2] == b'\xff\xd8':  # JPEG: scan markers for SOF0/SOF2
        i = 2
        while i + 9 < len(raw):
            if raw[i] != 0xFF:
                break
            marker = raw[i + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack('>HH', raw[i + 5:i + 9])
                return (w, h)
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
            else:
                i += 2 + struct.unpack('>H', raw[i + 2:i + 4])[0]
        return None
    if raw[:4] == b'RIFF' and raw[8:12] == b'WEBP' and len(raw) >= 30:
        if raw[12:16] == b'VP8X':
            return (int.from_bytes(raw[24:27], 'little') + 1,
                    int.from_bytes(raw[27:30], 'little') + 1)
        if raw[12:16] == b'VP8 ' and len(raw) >= 30:
            return (struct.unpack('<H', raw[26:28])[0] & 0x3FFF,
                    struct.unpack('<H', raw[28:30])[0] & 0x3FFF)
    return None


def _ratio_for_size(size):
    if not size:
        return None
    w, h = size
    if w == h:
        return 'square'
    return 'landscape' if w > h else 'portrait'


class LocalML(ImageGenProvider):
    name = 'local-ml'
    display_name = 'Local ML — FLUX.3-Klein Full HD / image edit'

    def is_available(self):
        return bool(get_secret('IMAGE_API_KEY'))

    def default_model(self):
        return MODEL

    def list_models(self):
        return [
            {'id': MODEL, 'display': 'FLUX.3-Klein Q4 · Full HD'},
            {'id': EDIT_MODEL, 'display': 'Image edit (flux3-image-klein) · 1024'},
        ]

    def generate(self, prompt, aspect_ratio=None, *, image_url=None, reference_image_urls=None, **kwargs):
        prompt = (prompt or '').strip()
        raw_refs = ([image_url] if image_url else []) + list(reference_image_urls or [])
        # De-duplicate (same path/URL/data-URI twice) while preserving order:
        # sending the scene twice plus the product crashes Metal.
        refs = list(dict.fromkeys(raw_refs))
        editing = bool(refs)
        ratio = aspect_ratio if aspect_ratio in ASPECT_SIZES else 'landscape'
        if editing:
            # Derive output ratio from the FIRST reference (the scene to
            # edit) unless the caller explicitly picked a different one.
            # A portrait scene forced into landscape degrades the edit.
            if aspect_ratio not in ASPECT_SIZES:
                try:
                    detected = _ratio_for_size(_image_size(_reference_bytes(refs[0])))
                except Exception:
                    detected = None
                if detected:
                    ratio = detected
        width, height = (EDIT_SIZES[ratio] if editing else ASPECT_SIZES[ratio])
        model = EDIT_MODEL if editing else MODEL

        def failure(message, kind='invalid_input'):
            return error_response(error=message, error_type=kind, provider=self.name,
                                  model=model, prompt=prompt, aspect_ratio=ratio)

        if not prompt or len(prompt) > 4096:
            return failure('Provide a prompt of 1 to 4096 characters.')
        if editing and len(refs) > 4:
            return failure('Provide at most 4 reference images.')
        key = get_secret('IMAGE_API_KEY')
        if not key:
            return failure('IMAGE_API_KEY is not configured.', 'auth_error')
        try:
            url = urlsplit(os.environ.get('LOCAL_ML_BASE_URL', DEFAULT_URL))
            if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
                    or url.query or url.fragment or url.path.rstrip('/') != '/v1'):
                return failure('LOCAL_ML_BASE_URL must be an HTTP(S) base URL ending in /v1.')
            if editing:
                try:
                    images = [_load_reference(r) for r in refs]
                except Exception as exc:
                    return failure(f'Could not load reference image ({type(exc).__name__}).')
                endpoint = '/v1/images/edits'
                payload = {'prompt': prompt, 'images': images, 'width': width, 'height': height, 'steps': 8}
            else:
                endpoint = '/v1/images/generations'
                payload = {'prompt': prompt, 'width': width, 'height': height, 'steps': 8}
            cls = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
            conn = cls(url.hostname, url.port, timeout=900)
            try:
                conn.request('POST', endpoint, body=json.dumps(payload).encode(),
                             headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
                response = conn.getresponse()
                if response.status != 200:
                    return failure(f'Local image endpoint returned HTTP {response.status}.', 'provider_error')
                body = response.read(MAX_BODY + 1)
            finally:
                conn.close()
            if len(body) > MAX_BODY:
                return failure('Image response exceeds the allowed size.', 'provider_error')
            encoded = json.loads(body)['data'][0]['b64_json']
            png = base64.b64decode(encoded, validate=True)
            if not png.startswith(PNG_MAGIC):
                return failure('Local image endpoint did not return a PNG.', 'provider_error')
            path = save_b64_image(encoded, prefix=self.name, extension='png')
            return success_response(image=str(path), model=model, prompt=prompt, aspect_ratio=ratio,
                                    provider=self.name)
        except (OSError, ValueError, KeyError, TypeError, IndexError, http.client.HTTPException, binascii.Error) as exc:
            return failure(f'Local image request failed ({type(exc).__name__}).', 'provider_error')


def register(ctx):
    ctx.register_image_gen_provider(LocalML())
