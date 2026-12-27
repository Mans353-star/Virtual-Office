"""Conservative, customer-facing demo preflight estimates for Mintora wallet previews.

These estimates are advisory only. They do not create a balance, charge a customer,
or replace per-provider token reservations and reconciliation.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from math import ceil

from platform_token_pricing import calculate_usage_pricing, load_rate_card


def estimate_task_preflight(
    *,
    provider: str,
    model: str,
    description: str,
    output_tokens_per_call: int = 2_000,
    estimated_calls: int = 8,
    prompt_overhead_tokens: int = 512,
    occurred_on: str | None = None,
    rate_card: dict | None = None,
    commercial_policy: dict | None = None,
) -> dict:
    """Estimate an upper-bound style task budget without contacting an AI provider.

    The description estimate uses UTF-8 bytes / 4 plus a fixed prompt allowance.
    Pricing is calculated per call so per-request provider thresholds are respected.
    """
    provider = str(provider or "").strip().lower()
    model = str(model or "").strip()
    if not provider or not model:
        raise ValueError("provider and model are required")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("description is required")
    for name, value in (
        ("output_tokens_per_call", output_tokens_per_call),
        ("estimated_calls", estimated_calls),
        ("prompt_overhead_tokens", prompt_overhead_tokens),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if output_tokens_per_call == 0 or estimated_calls == 0:
        raise ValueError("output_tokens_per_call and estimated_calls must be greater than zero")

    input_per_call = max(
        1, ceil(len(description.encode("utf-8")) / 4) + prompt_overhead_tokens
    )
    config = rate_card if rate_card is not None else load_rate_card()
    pricing_date = occurred_on or date.today().isoformat()
    totals = {
        "provider_input_cost_usd": Decimal("0"),
        "provider_output_cost_usd": Decimal("0"),
        "provider_total_cost_usd": Decimal("0"),
        "mintora_input_units": 0,
        "mintora_output_units": 0,
        "mintora_total_units": 0,
    }
    rate_version = str(config.get("version", "unknown"))
    for _ in range(estimated_calls):
        item = calculate_usage_pricing(
            provider=provider,
            model=model,
            input_tokens=input_per_call,
            output_tokens=output_tokens_per_call,
            occurred_on=pricing_date,
            rate_card=config,
            commercial_policy=commercial_policy,
        )
        if item["pricing_status"] != "priced":
            return {
                "pricing_status": item["pricing_status"],
                "rate_version": item["rate_version"],
                "provider": provider,
                "model": model,
                "estimated_calls": estimated_calls,
                "input_tokens_per_call": input_per_call,
                "output_tokens_per_call": output_tokens_per_call,
                "estimated_input_tokens": input_per_call * estimated_calls,
                "estimated_output_tokens": output_tokens_per_call * estimated_calls,
                "estimated_total_tokens": (input_per_call + output_tokens_per_call) * estimated_calls,
                "provider_total_cost_usd": None,
                "mintora_total_units": None,
                "estimate_kind": "preliminary_demo_estimate",
                "estimate_disclaimer": "تقدير أولي تجريبي مبني على وصف المهمة وافتراض عدد استدعاءات محدد؛ قد يزيد الاستهلاك الفعلي مع المرفقات أو المراجعات، وليس فاتورة نهائية.",
            }
        for field in ("provider_input_cost_usd", "provider_output_cost_usd", "provider_total_cost_usd"):
            totals[field] += Decimal(item[field])
        for field in ("mintora_input_units", "mintora_output_units", "mintora_total_units"):
            totals[field] += int(item[field])

    return {
        "pricing_status": "priced",
        "rate_version": rate_version,
        "provider": provider,
        "model": model,
        "estimated_calls": estimated_calls,
        "input_tokens_per_call": input_per_call,
        "output_tokens_per_call": output_tokens_per_call,
        "estimated_input_tokens": input_per_call * estimated_calls,
        "estimated_output_tokens": output_tokens_per_call * estimated_calls,
        "estimated_total_tokens": (input_per_call + output_tokens_per_call) * estimated_calls,
        "provider_input_cost_usd": f"{totals['provider_input_cost_usd']:.8f}",
        "provider_output_cost_usd": f"{totals['provider_output_cost_usd']:.8f}",
        "provider_total_cost_usd": f"{totals['provider_total_cost_usd']:.8f}",
        "mintora_input_units": totals["mintora_input_units"],
        "mintora_output_units": totals["mintora_output_units"],
        "mintora_total_units": totals["mintora_total_units"],
        "estimate_kind": "preliminary_demo_estimate",
        "estimate_disclaimer": "تقدير أولي تجريبي مبني على وصف المهمة وافتراض عدد استدعاءات محدد؛ قد يزيد الاستهلاك الفعلي مع المرفقات أو المراجعات، وليس فاتورة نهائية.",
    }
