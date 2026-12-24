"""Opt-in, one-call live smoke tests for explicitly selected AI providers."""
import json
import os

import pytest

from provider_usage_capture import clear_provider_usage, consume_provider_usage
from app import PROVIDERS

_PROVIDER_KEYS = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "omniroute": "OMNIROUTE_API_KEY",
}
_SELECTED = tuple(
    item.strip().lower()
    for item in os.environ.get("MINTORA_LIVE_PROVIDERS", "").split(",")
    if item.strip()
)


@pytest.mark.parametrize("provider", _SELECTED or ("not_configured",))
def test_one_live_provider_call_and_native_usage_capture(provider):
    if os.environ.get("MINTORA_LIVE_PROVIDER_TESTS", "").strip().lower() != "true":
        pytest.skip("Live provider tests require explicit workflow_dispatch opt-in.")
    if provider == "not_configured":
        pytest.fail("MINTORA_LIVE_PROVIDERS must select at least one provider.")
    if provider not in PROVIDERS:
        pytest.fail(f"Unsupported live provider selection: {provider}")
    key_name = _PROVIDER_KEYS[provider]
    if not os.environ.get(key_name, "").strip():
        pytest.fail(f"Required server-side Actions secret is missing: {key_name}")
    if provider == "omniroute" and not os.environ.get("OMNIROUTE_BASE_URL", "").strip():
        pytest.fail("Required server-side Actions variable is missing: OMNIROUTE_BASE_URL")
    model = os.environ.get(f"MINTORA_LIVE_MODEL_{provider.upper()}", "").strip()
    if not model:
        pytest.fail(f"Required model variable is missing: MINTORA_LIVE_MODEL_{provider.upper()}")

    clear_provider_usage()
    try:
        try:
            response = PROVIDERS[provider](
                "Return JSON only with exactly one boolean field named ok set to true.",
                "This is a bounded connectivity and usage-metadata smoke test. Return {\"ok\": true}.",
                model=model,
                files=None,
                max_output_tokens=64,
            )
        except Exception as exc:
            pytest.fail(f"{provider} live call failed: {type(exc).__name__}")

        try:
            payload = json.loads(response)
        except (TypeError, ValueError):
            pytest.fail(f"{provider} did not return the expected JSON response.")
        assert payload == {"ok": True}

        usage = consume_provider_usage()
        assert usage is not None, f"{provider} returned no native usage metadata."
        assert usage.get("provider") == provider
        assert usage.get("model") == model
        assert isinstance(usage.get("input_units"), int) and usage["input_units"] > 0
        assert isinstance(usage.get("output_units"), int) and usage["output_units"] >= 0
        assert usage.get("total_units", 0) >= usage["input_units"] + usage["output_units"]
        assert usage.get("provider_request_id")
    finally:
        clear_provider_usage()
