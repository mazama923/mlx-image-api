#!/usr/bin/env bash
# Reinstall dependencies and restart the service.
set -e
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
uv pip install --python "$REPO/.venv/bin/python" -U mflux fastapi uvicorn httpx pillow
launchctl kickstart -k "gui/$(id -u)/com.mazama.mlx-image-api"
