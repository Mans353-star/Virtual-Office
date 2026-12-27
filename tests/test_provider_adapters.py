import json

import pytest

from provider_adapters import (
    ProviderAdapterError,
    ask_omniroute,
    ask_openrouter,
)
from provider_usage_capture import clear_provider_usage, consume_provider_usage


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return False
    def read(self, limit):
        assert len(self.payload) <= limit
        return self.payload


def _success(model="vendor/model"):
    return {
        "id": "req-mock-001",
        "model": model,
        "choices": [{"message": {"content": "{\"ok\":true}"}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


def test_openrouter_mock_request_preserves_model_and_native_usage(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "mock-openrouter-secret")
    captured = {}
    def opener(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["authorization"] = request.get_header("Authorization")
        return FakeResponse(_success())
    clear_provider_usage()
    result = ask_openrouter("system", "user", "vendor/model", opener=opener)
    usage = consume_provider_usage()
    assert result == "{\"ok\":true}"
    assert captured["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert captured["body"]["model"] == "vendor/model"
    assert captured["authorization"] == "Bearer mock-openrouter-secret"
    assert captured["timeout"] == 45
    assert usage == {
        "provider": "openrouter", "model": "vendor/model",
        "input_units": 11, "output_units": 7, "total_units": 18,
        "provider_request_id": "req-mock-001",
    }


def test_omniroute_mock_request_uses_only_configured_loopback_endpoint(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "mock-omni-secret")
    monkeypatch.setenv("OMNIROUTE_BASE_URL", "http://127.0.0.1:20128/v1")
    captured = {}
    def opener(request, timeout):
        captured["url"] = request.full_url
        captured["model"] = json.loads(request.data.decode("utf-8"))["model"]
        return FakeResponse(_success("gemini-test"))
    clear_provider_usage()
    assert ask_omniroute("system", "user", "gemini-test", opener=opener) == "{\"ok\":true}"
    usage = consume_provider_usage()
    assert captured == {
        "url": "http://127.0.0.1:20128/v1/chat/completions",
        "model": "gemini-test",
    }
    assert usage == {
        "provider": "omniroute", "model": "gemini-test",
        "input_units": 11, "output_units": 7, "total_units": 18,
        "provider_request_id": "req-mock-001",
    }


def test_missing_credentials_or_unsafe_endpoint_never_send_request(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    calls = []
    with pytest.raises(ProviderAdapterError):
        ask_openrouter("s", "u", "vendor/model", opener=lambda *_a, **_k: calls.append(1))
    assert calls == []
    monkeypatch.setenv("OMNIROUTE_API_KEY", "mock")
    monkeypatch.setenv("OMNIROUTE_BASE_URL", "http://remote-host:20128/v1")
    with pytest.raises(ProviderAdapterError):
        ask_omniroute("s", "u", "model", opener=lambda *_a, **_k: calls.append(1))
    assert calls == []


@pytest.mark.parametrize("payload", [
    {},
    {"choices": []},
    {"choices": [{"message": {"content": ""}}]},
])
def test_invalid_provider_responses_fail_closed(monkeypatch, payload):
    monkeypatch.setenv("OPENROUTER_API_KEY", "mock")
    with pytest.raises(ProviderAdapterError):
        ask_openrouter(
            "s", "u", "vendor/model",
            opener=lambda *_a, **_k: FakeResponse(payload),
        )



def test_app_registers_three_provider_routes_but_keeps_new_providers_gated(monkeypatch):
    import app as mintora_app

    assert {"gemini", "openrouter", "omniroute"}.issubset(mintora_app.PROVIDERS)
    assert {"gemini", "openrouter", "omniroute"}.issubset(set(mintora_app.VALID_PROVIDERS))
    monkeypatch.setattr(mintora_app, "current_search_tenant_id", lambda: "tenant-mock")
    monkeypatch.setattr(mintora_app, "load_active_policy", lambda: {"configured": False, "version": 0})
    monkeypatch.setattr(
        mintora_app, "tenant_policy_status",
        lambda _tenant: {"policy": {"version": 0}, "accepted": True, "acceptance_required": False},
    )
    with pytest.raises(mintora_app.AIError, match="محجوب"):
        mintora_app.call_with_fallback(
            "openrouter", "vendor/model", "system", "user",
            task_id=None, agent_role="executor",
        )
