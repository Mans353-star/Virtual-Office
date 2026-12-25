import base64
import json
from decimal import Decimal

from image_generation import (
    _image_endpoint_price,
    fetch_image_models,
    generate_openrouter_image,
)


def test_image_endpoint_price_uses_output_image_per_image_only():
    result = _image_endpoint_price({
        "endpoints": [
            {"pricing": [
                {"billable": "input_image", "unit": "image", "cost_usd": 0.01},
                {"billable": "output_image", "unit": "image", "cost_usd": 0.018},
                {"billable": "output_image", "unit": "token", "cost_usd": 0.0},
            ]},
            {"pricing": [{"billable": "output_image", "unit": "image", "cost_usd": 0.02}]},
        ]
    })
    assert result == Decimal("0.018")


def test_fetch_image_models_omits_unpriced_or_unsupported_models():
    calls = []

    class Response:
        def __init__(self, value):
            self.value = value
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps(self.value).encode()

    def opener(request, timeout):
        calls.append(request.full_url)
        if request.full_url.endswith("/images/models"):
            return Response({"data": [{
                "id": "vendor/seed-image",
                "name": "Seed Image",
                "endpoints": "/api/v1/images/models/vendor/seed-image/endpoints",
                "supported_parameters": {
                    "aspect_ratio": {"type": "enum", "values": ["1:1", "16:9"]},
                    "resolution": {"type": "enum", "values": ["1K", "2K"]},
                },
            }]})
        return Response({"endpoints": [{"pricing": [
            {"billable": "output_image", "unit": "image", "cost_usd": 0.02}
        ]}]})

    models = fetch_image_models(force_refresh=True, opener=opener, now=1000)
    found = next(row for row in models if row["model"] == "vendor/seed-image")
    assert found["estimated_cost_usd"] == "0.02000000"
    assert found["provider"] == "openrouter"
    assert len(calls) == 2


def test_generate_openrouter_image_requires_provider_reported_cost(monkeypatch):
    import os
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    image = b"\x89PNG\r\n\x1a\n"

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({
                "id": "req-image-1",
                "data": [{"b64_json": base64.b64encode(image).decode(), "media_type": "image/png"}],
                "usage": {"cost": 0.02},
            }).encode()

    def opener(request, timeout):
        assert request.full_url.endswith("/images")
        assert request.get_header("Authorization") == "Bearer test-key"
        return Response()

    image_bytes, media_type, cost, request_id, input_tokens, output_tokens = generate_openrouter_image(
        "vendor/seed-image", "A clean product photo", opener=opener,
    )
    assert image_bytes == image
    assert media_type == "image/png"
    assert cost == Decimal("0.02")
    assert request_id == "req-image-1"
    assert input_tokens == 0
    assert output_tokens == 0



def test_generate_gemini_image_uses_interactions_api_and_reports_usage(monkeypatch):
    from image_generation import generate_gemini_image

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    image = b"\x89PNG\r\n\x1a\n"

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({
                "id": "interaction-image-1",
                "output_image": {
                    "data": base64.b64encode(image).decode(),
                    "mime_type": "image/png",
                },
                "usage": {"input_tokens": 20, "output_tokens": 1680},
            }).encode()

    def opener(request, timeout):
        assert request.full_url.endswith("/v1beta/interactions")
        assert request.get_header("X-goog-api-key") == "test-gemini-key"
        payload = json.loads(request.data.decode())
        assert payload["model"] == "gemini-3.1-flash-image"
        assert payload["response_format"]["image_size"] == "2K"
        return Response()

    image_bytes, media_type, cost, request_id, input_tokens, output_tokens = generate_gemini_image(
        "A cinematic landscape", resolution="2K", aspect_ratio="16:9", opener=opener,
    )
    assert image_bytes == image
    assert media_type == "image/png"
    assert cost == Decimal("0.10081")
    assert request_id == "interaction-image-1"
    assert input_tokens == 20
    assert output_tokens == 1680
