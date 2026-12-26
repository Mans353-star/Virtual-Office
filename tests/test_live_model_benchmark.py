"""Explicit opt-in benchmark; makes three bounded synthetic calls per selected provider."""
import json
import os

import pytest

from model_benchmark import ALLOWED_PROVIDERS, run_model_benchmark
from provider_usage_capture import clear_provider_usage, consume_provider_usage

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
_CONFIRM = "I_ACCEPT_PROVIDER_COSTS"


@pytest.mark.parametrize("provider", _SELECTED or ("not_configured",))
def test_live_model_benchmark_against_sandbox_golden_cases(provider):
    if os.environ.get("MINTORA_LIVE_BENCHMARK", "").strip().lower() != "true":
        pytest.skip("Live model benchmark requires explicit opt-in.")
    if os.environ.get("MINTORA_LIVE_BENCHMARK_CONFIRM") != _CONFIRM:
        pytest.fail("Set the exact benchmark cost-confirmation repository variable before running.")
    if len(_SELECTED) != len(set(_SELECTED)):
        pytest.fail("MINTORA_LIVE_PROVIDERS contains duplicate providers; refusing duplicate paid benchmark runs.")
    if provider == "not_configured":
        pytest.fail("MINTORA_LIVE_PROVIDERS must select at least one provider.")
    if provider not in ALLOWED_PROVIDERS:
        pytest.fail(f"Unsupported live provider selection: {provider}")
    if not os.environ.get(_PROVIDER_KEYS[provider], "").strip():
        pytest.fail(f"Required server-side Actions secret is missing: {_PROVIDER_KEYS[provider]}")
    if provider == "omniroute" and not os.environ.get("OMNIROUTE_BASE_URL", "").strip():
        pytest.fail("Required server-side Actions variable is missing: OMNIROUTE_BASE_URL")
    model = os.environ.get(f"MINTORA_LIVE_MODEL_{provider.upper()}", "").strip()
    if not model:
        pytest.fail(f"Required model variable is missing: MINTORA_LIVE_MODEL_{provider.upper()}")
    try:
        minimum_score = int(os.environ.get("MINTORA_BENCHMARK_MIN_SCORE", "80"))
    except ValueError:
        pytest.fail("MINTORA_BENCHMARK_MIN_SCORE must be an integer from 0 to 100.")

    from app import PROVIDERS

    report = run_model_benchmark(
        provider, model, PROVIDERS[provider],
        consume_provider_usage, clear_provider_usage,
        max_output_tokens=128, minimum_score=minimum_score,
    )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    assert report["passed"], (
        f"{provider}/{model} benchmark failed: "
        f"quality={report['quality_score']} usage_complete={report['usage_complete']}"
    )
