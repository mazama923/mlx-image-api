# mlx-image-api

FastAPI micro-service for local image generation & editing on Apple Silicon
(MLX / [mflux](https://github.com/FoamGPT/mflux)).

- **Text-to-image**: FLUX.3-Klein (`mflux-generate-flux3`), quantized 4-bit,
  `--low-ram`, 8 steps, generated at 1280×720 then upscaled to the
  requested size.
- **Image editing / composition**: FLUX.3-Klein (`mflux-generate-flux3-edit`),
  quantize 4, `--low-ram`, up to 4 reference images.
- Before each render, the service asks oMLX to unload its LLM models so the
  32 GB of unified memory is not saturated. Any HTTP client can use it;
  it was built for [Hermes Agent](https://hermes-agent.nousresearch.com/docs).

## Requirements

- macOS on Apple Silicon, Python 3.14 (via `uv`)
- `uv` — https://docs.astral.sh/uv/

## Install

```bash
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python mflux fastapi uvicorn httpx pillow
```

## Run

```bash
export IMAGE_API_KEY=sk-...      # bearer token clients must present
export OMLX_URL=http://127.0.0.1:8000
export OMLX_API_KEY=sk-...       # used only to unload oMLX models
.venv/bin/uvicorn server:app --host  <ip-lan> --port 8001
```

Optional environment variables:

| Variable | Default | Description |
|---|---|---|
| `GEN_MODEL` | `flux3-image-klein` | Text-to-image model |
| `EDIT_MODEL` | `flux3-image-klein` | Edit model (e.g. `flux2-klein-4b`) |
| `EDIT_BIN` | `.venv/bin/mflux-generate-flux3-edit` | Edit CLI binary |

## API

All endpoints require `Authorization: Bearer $IMAGE_API_KEY`.

`GET /health` · `GET /v1/models`

### Text-to-image

```bash
curl http:// <ip-lan>:8001/v1/images/generations \
  -H "Authorization: Bearer $IMAGE_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "A fox with a green polka-dot scarf", "width": 1920, "height": 1080, "steps": 16}'
```

### Image editing

Reference images are base64-encoded (JPEG/PNG/WebP, ≤ 10 MB each, max 4):

```bash
curl http:// <ip-lan>:8001/v1/images/edits \
  -H "Authorization: Bearer $IMAGE_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "prompt": "Place the wall light from the first image on the wall in the second image, above the mirror",
    "images": ["<base64>", "<base64>"],
    "width": 1024, "height": 1024, "steps": 8
  }'
```

Responses return `{"data": [{"b64_json": "..."}]}` (PNG).

## Run as a LaunchAgent (macOS)

```bash
cp launchd/com.mazama.mlx-image-api.plist.example \
   ~/Library/LaunchAgents/com.mazama.mlx-image-api.plist
# edit the paths and keys, then:
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.mazama.mlx-image-api.plist
```

## Maintenance

```bash
scripts/upgrade.sh   # reinstall dependencies + restart the service
scripts/cleanup.sh   # rotate logs > 10 MB, prune Hermes image cache > 14 days
```
