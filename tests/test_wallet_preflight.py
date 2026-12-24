from decimal import Decimal

import pytest

from platform_token_pricing import load_rate_card
from wallet_preflight import estimate_task_preflight


def test_demo_estimate_uses_model_rate_and_sums_each_call():
    result = estimate_task_preflight(
        provider="gemini",
        model="gemini-3.8-flash",
        description="اختبار مهمة Mintora",
        output_tokens_per_call=100,
        estimated_calls=2,
        prompt_overhead_tokens=0,
        occurred_on="2026-12-24",
    )
    expected_input = (len("اختبار مهمة Mintora".encode("utf-8")) + 3) // 4
    assert result["pricing_status"] == "priced"
    assert result["estimated_calls"] == 2
    assert result["estimated_input_tokens"] == expected_input * 2
    assert result["estimated_output_tokens"] == 200
    assert result["mintora_total_units"] == (
        result["mintora_input_units"] + result["mintora_output_units"]
    )
    assert Decimal(result["provider_total_cost_usd"]) == (
        Decimal(result["provider_input_cost_usd"])
        + Decimal(result["provider_output_cost_usd"])
    )


def test_demo_estimate_matches_openai_rate_card():
    result = estimate_task_preflight(
        provider="openai",
        model="gpt-4o-mini",
        description="x" * 400,
        output_tokens_per_call=2_000,
        estimated_calls=1,
        prompt_overhead_tokens=0,
        occurred_on="2026-12-24",
    )
    assert result["input_tokens_per_call"] == 100
    assert result["provider_input_cost_usd"] == "0.00001500"
    assert result["provider_output_cost_usd"] == "0.00120000"
    assert result["mintora_total_units"] == 1_215


def test_unknown_model_is_never_reported_as_zero_cost():
    result = estimate_task_preflight(
        provider="gemini",
        model="unknown-model",
        description="test",
        estimated_calls=2,
        occurred_on="2026-12-24",
    )
    assert result["pricing_status"] == "unpriced_model"
    assert result["provider_total_cost_usd"] is None
    assert result["mintora_total_units"] is None


@pytest.mark.parametrize("kwargs", [
    {"estimated_calls": 0},
    {"output_tokens_per_call": -1},
    {"prompt_overhead_tokens": True},
])
def test_invalid_estimate_parameters_are_rejected(kwargs):
    base = {
        "provider": "gemini",
        "model": "gemini-3.8-flash",
        "description": "test",
    }
    with pytest.raises(ValueError):
        estimate_task_preflight(**base, **kwargs)
