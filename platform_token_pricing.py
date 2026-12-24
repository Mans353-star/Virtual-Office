"""Model-specific provider cost and Mintora credit conversion.

All monetary calculations use Decimal. Unknown model rates are explicitly unpriced;
they are never treated as free. Prices are USD per one million tokens.
"""
from __future__ import annotations

import json
import os
from datetime import date
from decimal import Decimal, ROUND_CEILING, InvalidOperation
from pathlib import Path

MILLION = Decimal("1000000")
DEFAULT_RATE_CARD = Path(__file__).with_name("platform_token_pricing.json")


def _decimal(value, field):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a valid decimal") from exc
    if not result.is_finite() or result < 0:
        raise ValueError(f"{field} must be finite and non-negative")
    return result


def load_rate_card(path=None):
    target = Path(path or os.environ.get("MINTORA_TOKEN_PRICING_FILE") or DEFAULT_RATE_CARD)
    with target.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("providers"), dict):
        raise ValueError("Invalid Mintora token pricing configuration")
    project = data.get("project_tokens", {})
    _decimal(project.get("input_usd_per_million"), "project input tariff")
    _decimal(project.get("output_usd_per_million"), "project output tariff")
    return data


def _select_rate(data, provider, model, on_date):
    provider_rates = data["providers"].get(str(provider).strip().lower(), {})
    model_rates = provider_rates.get(str(model).strip())
    if not isinstance(model_rates, list):
        return None
    for rate in model_rates:
        start = date.fromisoformat(rate["effective_from"])
        end = date.fromisoformat(rate["effective_to"]) if rate.get("effective_to") else None
        if start <= on_date and (end is None or on_date <= end):
            return rate
    return None


def calculate_usage_pricing(
    *, provider, model, input_tokens, output_tokens, cached_input_tokens=0,
    occurred_on=None, rate_card=None,
):
    """Return provider USD cost and separate Mintora input/output credit units."""
    for name, value in (("input_tokens", input_tokens), ("output_tokens", output_tokens),
                        ("cached_input_tokens", cached_input_tokens)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if cached_input_tokens > input_tokens:
        raise ValueError("cached_input_tokens cannot exceed input_tokens")

    config = rate_card if rate_card is not None else load_rate_card()
    pricing_date = date.fromisoformat(str(occurred_on)) if occurred_on else date.today()
    rate = _select_rate(config, provider, model, pricing_date)
    if rate is None:
        return {
            "pricing_status": "unpriced_model",
            "rate_version": str(config.get("version", "unknown")),
            "provider_input_cost_usd": None,
            "provider_output_cost_usd": None,
            "provider_total_cost_usd": None,
            "mintora_input_units": None,
            "mintora_output_units": None,
            "mintora_total_units": None,
        }

    threshold = rate.get("input_threshold_tokens")
    if threshold is not None and input_tokens > int(threshold):
        input_rate = rate.get("over_threshold", rate)
    else:
        input_rate = rate

    input_price = _decimal(input_rate["input_usd_per_million"], "provider input rate")
    output_price = _decimal(input_rate["output_usd_per_million"], "provider output rate")
    cached_price = _decimal(
        input_rate.get("cached_input_usd_per_million", input_rate["input_usd_per_million"]),
        "provider cached input rate",
    )
    uncached_tokens = input_tokens - cached_input_tokens
    input_cost = (
        Decimal(uncached_tokens) * input_price
        + Decimal(cached_input_tokens) * cached_price
    ) / MILLION
    output_cost = Decimal(output_tokens) * output_price / MILLION
    total_cost = input_cost + output_cost

    project = config["project_tokens"]
    project_input_price = _decimal(project["input_usd_per_million"], "project input tariff")
    project_output_price = _decimal(project["output_usd_per_million"], "project output tariff")
    if project_input_price <= 0 or project_output_price <= 0:
        raise ValueError("Mintora project token tariffs must be greater than zero")

    input_units = int((input_cost / project_input_price * MILLION).to_integral_value(rounding=ROUND_CEILING))
    output_units = int((output_cost / project_output_price * MILLION).to_integral_value(rounding=ROUND_CEILING))
    return {
        "pricing_status": "priced",
        "rate_version": str(config.get("version", "unknown")),
        "provider_input_cost_usd": str(input_cost.quantize(Decimal("0.00000001"))),
        "provider_output_cost_usd": str(output_cost.quantize(Decimal("0.00000001"))),
        "provider_total_cost_usd": str(total_cost.quantize(Decimal("0.00000001"))),
        "mintora_input_units": input_units,
        "mintora_output_units": output_units,
        "mintora_total_units": input_units + output_units,
    }
