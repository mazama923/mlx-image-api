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

## Hermes Agent plugin

The plugin in `hermes-plugin/local-ml/` is a copy of the plugin installed
on the Mac (`~/.hermes/plugins/image_gen/local-ml/`). It implements the
`ImageGenProvider` interface:

- **No reference image** → `POST /v1/images/generations`, sizes
  landscape 1920×1080 / portrait 1080×1920 / square 1024×1024, 8 steps.
- **With `image_url` or `reference_image_urls`** (local path, `file://`,
  `http(s)://` or `data:` URI, max 4, ≤ 10 MB each) → the plugin downloads
  and base64-encodes them and calls `POST /v1/images/edits` at 1024 px.
  Reference images are only ever processed on the Mac — never on the
  Hermes host (important for low-RAM LXC clients).
- The result is a PNG, saved through `save_b64_image` and returned with
  `success_response`. Timeouts: 900 s (the render is slow by nature).

Install it on any Hermes host (including a remote LXC):

```bash
cp -r hermes-plugin/local-ml ~/.hermes/plugins/image_gen/
```

### `~/.hermes/config.yaml`

```yaml
image_gen:
  provider: local-ml

plugins:
  enabled:
    - image_gen/local-ml
  entries:
    image_gen/local-ml:
      allow_tool_override: false
      base_url: http:// <ip-lan>:8001/v1   # the Mac running mlx-image-api
      api_key: ${IMAGE_API_KEY}
```

And in `~/.hermes/.env` on **every** Hermes host:

```bash
IMAGE_API_KEY=sk-...   # same value as in the LaunchAgent / server env
```

`allow_tool_override: false` keeps the provider pinned to `local-ml` even
if a tool tries to switch it. The base URL is read from the plugin entry;
the `LOCAL_ML_BASE_URL` environment variable can override it at runtime
(default `http:// <ip-lan>:8001/v1`).

## Maintenance

```bash
scripts/upgrade.sh   # reinstall dependencies + restart the service
scripts/cleanup.sh   # rotate logs > 10 MB, prune Hermes image cache > 14 days
```
