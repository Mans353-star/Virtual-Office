"""Model-specific provider cost and Mintora credit conversion.

All monetary calculations use Decimal. Unknown model rates are explicitly unpriced;
they are never treated as free. Prices are USD per one million tokens.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, InvalidOperation
from pathlib import Path

MILLION = Decimal("1000000")
SERVICE_MARGIN_PERCENT = Decimal("20")
SERVICE_MARGIN_MULTIPLIER = Decimal("1.20")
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



def update_model_rate(*, provider, model, input_usd_per_million,
                      output_usd_per_million, cached_input_usd_per_million=None,
                      effective_from=None, path=None):
    """Append a dated provider-rate revision without rewriting historical periods."""
    provider = str(provider or "").strip().lower()
    model = str(model or "").strip()
    if not provider or len(provider) > 64 or not model or len(model) > 200:
        raise ValueError("A valid provider and model id are required.")
    effective = date.fromisoformat(str(effective_from)) if effective_from else date.today()
    if effective < date.today():
        raise ValueError("The effective date cannot be in the past.")

    input_price = _decimal(input_usd_per_million, "provider input rate")
    output_price = _decimal(output_usd_per_million, "provider output rate")
    cached_price = (
        _decimal(cached_input_usd_per_million, "cached input rate")
        if cached_input_usd_per_million not in (None, "") else None
    )

    config = load_rate_card(path)
    provider_rows = config.setdefault("providers", {}).setdefault(provider, {})
    existing = provider_rows.get(model, [])
    if not isinstance(existing, list):
        raise ValueError("The existing model rate history is invalid.")

    active_templates = []
    prior_templates = []
    for item in existing:
        if not isinstance(item, dict):
            raise ValueError("The existing model rate history is invalid.")
        start = date.fromisoformat(item["effective_from"])
        end = date.fromisoformat(item["effective_to"]) if item.get("effective_to") else None
        if start <= effective:
            prior_templates.append((start, item))
        if start <= effective and (end is None or effective <= end):
            active_templates.append(item)
    template = dict(active_templates[0] if active_templates else (
        max(prior_templates, key=lambda pair: pair[0])[1] if prior_templates else {}
    ))
    preserved_metadata = {
        key: value for key, value in template.items()
        if key not in {
            "effective_from", "effective_to", "input_usd_per_million",
            "cached_input_usd_per_million", "output_usd_per_million", "source",
        }
    }

    preserved = []
    future_starts = []
    for item in existing:
        if not isinstance(item, dict):
            raise ValueError("The existing model rate history is invalid.")
        start = date.fromisoformat(item["effective_from"])
        end = date.fromisoformat(item["effective_to"]) if item.get("effective_to") else None
        if start == effective:
            continue
        if start > effective:
            future_starts.append(start)
        if start < effective and (end is None or end >= effective):
            item = dict(item)
            item["effective_to"] = (effective - timedelta(days=1)).isoformat()
        preserved.append(item)

    next_start = min(future_starts) if future_starts else None
    new_rate = {
        **preserved_metadata,
        "effective_from": effective.isoformat(),
        "effective_to": None,
        "input_usd_per_million": str(input_price),
        "output_usd_per_million": str(output_price),
        "source": "platform_admin_manual_rate",
    }
    if next_start:
        new_rate["effective_to"] = (next_start - timedelta(days=1)).isoformat()
    if cached_price is not None:
        new_rate["cached_input_usd_per_million"] = str(cached_price)

    history = preserved + [new_rate]
    history.sort(key=lambda item: item["effective_from"])
    provider_rows[model] = history
    config["version"] = "manual-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")

    target = Path(path or os.environ.get("MINTORA_TOKEN_PRICING_FILE") or DEFAULT_RATE_CARD)
    temp = target.with_name(target.name + ".tmp")
    try:
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(config, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp, target)
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
    saved = load_rate_card(target)
    return {"rate_card": saved, "rate": new_rate}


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


def _policy_model_rate(commercial_policy, model):
    if not isinstance(commercial_policy, dict):
        return None
    for row in commercial_policy.get("model_price_snapshot") or []:
        if isinstance(row, dict) and str(row.get("model") or "").strip() == str(model).strip():
            return {
                "input_usd_per_million": row.get("prompt_usd_per_million"),
                "output_usd_per_million": row.get("completion_usd_per_million"),
                "cached_input_usd_per_million": row.get(
                    "cached_prompt_usd_per_million", row.get("prompt_usd_per_million")
                ),
            }
    return None


def calculate_usage_pricing(
    *, provider, model, input_tokens, output_tokens, cached_input_tokens=0,
    occurred_on=None, rate_card=None, commercial_policy=None,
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
    policy = commercial_policy if isinstance(commercial_policy, dict) else {}
    affected_models = {str(item) for item in (policy.get("affected_models") or [])}
    policy_tariff_applies = str(model) in affected_models
    rate = _policy_model_rate(policy, model) if policy_tariff_applies else None
    rate_source = "gm_approved_policy" if rate is not None else "provider_rate_card"
    if rate is None:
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
            "tariff_source": rate_source,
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

    if policy_tariff_applies:
        conversion = policy.get("usd_to_mintora_units_rate")
        margin = policy.get("service_margin_percent")
        if (
            policy.get("configured") is not True
            or policy.get("pricing_application_enabled") is not True
            or policy.get("status") not in ("active", None)
            or conversion is None or margin is None
        ):
            return {
                "pricing_status": "tariff_unconfigured",
                "rate_version": str(config.get("version", "unknown")),
                "provider_input_cost_usd": str(input_cost.quantize(Decimal("0.00000001"))),
                "provider_output_cost_usd": str(output_cost.quantize(Decimal("0.00000001"))),
                "provider_total_cost_usd": str(total_cost.quantize(Decimal("0.00000001"))),
                "mintora_input_units": None,
                "mintora_output_units": None,
                "mintora_total_units": None,
                "tariff_source": "gm_approved_policy_required",
            }
        conversion_rate = _decimal(conversion, "USD to Mintora conversion rate")
        margin_percent = _decimal(margin, "service margin")
        if conversion_rate <= 0 or margin_percent > 100:
            raise ValueError("Approved Mintora conversion rate or service margin is outside supported bounds")
        multiplier = Decimal("1") + margin_percent / Decimal("100")
        input_units = int((input_cost * conversion_rate * multiplier).to_integral_value(rounding=ROUND_CEILING))
        output_units = int((output_cost * conversion_rate * multiplier).to_integral_value(rounding=ROUND_CEILING))
        tariff_source = "gm_approved_policy"
    else:
        project = config["project_tokens"]
        project_input_price = _decimal(project["input_usd_per_million"], "project input tariff")
        project_output_price = _decimal(project["output_usd_per_million"], "project output tariff")
        if project_input_price <= 0 or project_output_price <= 0:
            raise ValueError("Mintora project token tariffs must be greater than zero")
        # Multi-model package: add Mintora's 20% service margin before converting
        # provider cost into separate input/output Mintora units.
        customer_input_cost = input_cost * SERVICE_MARGIN_MULTIPLIER
        customer_output_cost = output_cost * SERVICE_MARGIN_MULTIPLIER
        input_units = int((customer_input_cost / project_input_price * MILLION).to_integral_value(rounding=ROUND_CEILING))
        output_units = int((customer_output_cost / project_output_price * MILLION).to_integral_value(rounding=ROUND_CEILING))
        tariff_source = "project_token_rate_card_plus_20_percent"
    return {
        "pricing_status": "priced",
        "rate_version": str(config.get("version", "unknown")),
        "provider_input_cost_usd": str(input_cost.quantize(Decimal("0.00000001"))),
        "provider_output_cost_usd": str(output_cost.quantize(Decimal("0.00000001"))),
        "provider_total_cost_usd": str(total_cost.quantize(Decimal("0.00000001"))),
        "customer_input_cost_usd": str((input_cost * (multiplier if policy_tariff_applies else SERVICE_MARGIN_MULTIPLIER)).quantize(Decimal("0.00000001"))),
        "customer_output_cost_usd": str((output_cost * (multiplier if policy_tariff_applies else SERVICE_MARGIN_MULTIPLIER)).quantize(Decimal("0.00000001"))),
        "customer_total_cost_usd": str((total_cost * (multiplier if policy_tariff_applies else SERVICE_MARGIN_MULTIPLIER)).quantize(Decimal("0.00000001"))),
        "service_margin_percent": str(margin_percent if policy_tariff_applies else SERVICE_MARGIN_PERCENT),
        "mintora_input_units": input_units,
        "mintora_output_units": output_units,
        "mintora_total_units": input_units + output_units,
        "tariff_source": tariff_source,
        "usd_to_mintora_units_rate": str(conversion_rate) if policy_tariff_applies else None,
    }


def calculate_private_package_price(*, provider, model, input_tokens, output_tokens, cached_input_tokens=0,
                                   occurred_on=None, rate_card=None):
    """Quote a single-model private package at provider cost plus a fixed 20% margin.

    Private-package amounts remain USD; the multi-model Mintora-unit conversion is
    intentionally not applied to this quote.
    """
    result = calculate_usage_pricing(
        provider=provider, model=model, input_tokens=input_tokens,
        output_tokens=output_tokens, cached_input_tokens=cached_input_tokens,
        occurred_on=occurred_on, rate_card=rate_card,
    )
    if result.get("pricing_status") != "priced":
        return {**result, "package_type": "private_model", "customer_total_cost_usd": None}
    provider_total = _decimal(result["provider_total_cost_usd"], "provider total cost")
    customer_total = provider_total * SERVICE_MARGIN_MULTIPLIER
    return {
        **result,
        "package_type": "private_model",
        "service_margin_percent": str(SERVICE_MARGIN_PERCENT),
        "customer_input_cost_usd": str((_decimal(result["provider_input_cost_usd"], "provider input cost") * SERVICE_MARGIN_MULTIPLIER).quantize(Decimal("0.00000001"))),
        "customer_output_cost_usd": str((_decimal(result["provider_output_cost_usd"], "provider output cost") * SERVICE_MARGIN_MULTIPLIER).quantize(Decimal("0.00000001"))),
        "customer_total_cost_usd": str(customer_total.quantize(Decimal("0.00000001"))),
    }
