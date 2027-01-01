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
DEFAULT_URL = 'http:// <ip-lan>:8001/v1'
MAX_BODY = 25 * 1024 * 1024
MAX_REF_BYTES = 10 * 1024 * 1024
PNG_MAGIC = b'\\x89PNG\\r\\n\\x1a\\n'

ASPECT_SIZES = {
    'landscape': (1920, 1080),
    'portrait': (1080, 1920),
    'square': (1024, 1024),
}
EDIT_SIZES = {
    'landscape': (1024, 576),
    'portrait': (576, 1024),
    'square': (1024, 1024),
}


def _load_reference(ref):
    """Return base64 of a local path, file:// URL, http(s) URL, or data: URI."""
    if ref.startswith('data:'):
        _, _, data = ref.partition(',')
        return data
    if ref.startswith('file://'):
        ref = ref[len('file://'):]
    if ref.startswith(('http://', 'https://')):
        with urllib.request.urlopen(ref, timeout=60) as resp:
            raw = resp.read(MAX_REF_BYTES + 1)
    else:
        with open(ref, 'rb') as fh:
            raw = fh.read(MAX_REF_BYTES + 1)
    if len(raw) > MAX_REF_BYTES:
        raise ValueError('Reference image exceeds 10 MB')
    return base64.b64encode(raw).decode()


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

    def generate(self, prompt, aspect_ratio='landscape', *, image_url=None, reference_image_urls=None, **kwargs):
        prompt = (prompt or '').strip()
        ratio = aspect_ratio if aspect_ratio in ASPECT_SIZES else 'landscape'
        refs = ([image_url] if image_url else []) + list(reference_image_urls or [])
        editing = bool(refs)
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
