import json

import pytest

from openrouter_catalog import clear_catalog_cache, fetch_openrouter_models, normalize_model


def test_normalize_openrouter_model_preserves_separate_live_input_output_prices():
    model = normalize_model({
        "id": "vendor/free-model:free",
        "name": "Free Model",
        "description": "A text model",
        "context_length": 32768,
        "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        "pricing": {"prompt": "0", "completion": "0"},
    })
    assert model["provider"] == "openrouter"
    assert model["free"] is True
    assert model["request_mode"] == "text_only"
    assert model["supports_file_upload"] is False
    assert model["pricing"]["prompt_usd_per_million"] == 0
    assert model["pricing"]["completion_usd_per_million"] == 0
    assert model["pricing_source"] == "openrouter_live_catalog"
    assert model["pricing_is_mintora_tariff"] is False


def test_free_model_classification_suggests_high_medium_and_low_without_usd_price():
    from openrouter_catalog import classify_free_model

    assert classify_free_model("vendor/model-pro")["mintora_units_per_provider_million"] == 1_500_000
    assert classify_free_model("vendor/model-mini")["mintora_units_per_provider_million"] == 800_000
    assert classify_free_model("vendor/model-base")["mintora_units_per_provider_million"] == 1_000_000


def test_free_openrouter_model_includes_review_tier_but_zero_provider_price():
    model = normalize_model({
        "id": "vendor/model-mini", "name": "Model Mini",
        "architecture": {"output_modalities": ["text"]},
        "pricing": {"prompt": "0", "completion": "0"},
    })
    assert model["free"] is True
    assert model["mintora_tier_suggestion"] == "low"
    assert model["mintora_units_per_provider_million"] == 800_000
    assert model["pricing"]["prompt_usd_per_million"] == 0
    assert model["pricing_is_mintora_tariff"] is False

def test_normalize_openrouter_model_rejects_missing_prices_but_keeps_non_text_for_admin_review():
    assert normalize_model({"id": "x/y", "pricing": {"prompt": "0"}}) is None
    model = normalize_model({
        "id": "x/image",
        "architecture": {"output_modalities": ["image"]},
        "pricing": {"prompt": "0", "completion": "0"},
    })
    assert model["free"] is True
    assert model["request_mode"] == "unsupported"
    assert model["execution_enabled"] is False


def test_fetch_openrouter_catalog_filters_and_sorts_free_first():
    clear_catalog_cache()
    payload = {"data": [
        {"id": "vendor/paid", "name": "Paid", "architecture": {"output_modalities": ["text"]},
         "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
        {"id": "vendor/free:free", "name": "Free", "architecture": {"output_modalities": ["text"]},
         "pricing": {"prompt": "0", "completion": "0"}},
        {"id": "vendor/unpriced", "architecture": {"output_modalities": ["text"]}, "pricing": {}},
    ]}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps(payload).encode()

    calls = []
    def opener(request, timeout):
        calls.append((request.full_url, timeout))
        return Response()

    first = fetch_openrouter_models(force_refresh=True, opener=opener, now=1000)
    second = fetch_openrouter_models(opener=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("cache miss")), now=1001)
    assert [item["model"] for item in first] == ["vendor/free:free", "vendor/paid"]
    assert second == first
    assert len(calls) == 1
    assert first[0]["pricing_retrieved_at"]



def test_normalize_rejects_invalid_identifier_and_non_finite_price():
    assert normalize_model({"id": "x" * 201, "pricing": {"prompt": "0", "completion": "0"}}) is None
    assert normalize_model({
        "id": "vendor/model",
        "architecture": {"output_modalities": ["text"]},
        "pricing": {"prompt": "NaN", "completion": "0"},
    }) is None


def test_catalog_fetch_rejects_unexpected_payload_and_oversized_body():
    clear_catalog_cache()

    class Response:
        def __init__(self, body):
            self.body = body
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return self.body

    with pytest.raises(RuntimeError):
        fetch_openrouter_models(force_refresh=True, opener=lambda *_a, **_k: Response(b'{"data":{}}'), now=2000)
    with pytest.raises(ValueError):
        fetch_openrouter_models(force_refresh=True, opener=lambda *_a, **_k: Response(b"x" * (12 * 1024 * 1024 + 1)), now=3000)


def test_catalog_fetch_wraps_network_errors_and_cache_can_be_cleared():
    clear_catalog_cache()
    with pytest.raises(RuntimeError):
        fetch_openrouter_models(force_refresh=True, opener=lambda *_a, **_k: (_ for _ in ()).throw(OSError("offline")), now=4000)
    clear_catalog_cache()
    with pytest.raises(RuntimeError):
        fetch_openrouter_models(force_refresh=True, opener=lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError("timeout")), now=5000)
