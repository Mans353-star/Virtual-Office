"""Read-only review logic for the wallet's embedded management office.

This module is intentionally separate from office_logic/ and the general office
registry. It analyzes only provider-reported usage and emits advisory findings.
It never mutates balances, ledger entries, plans, model selection, or top-ups.
"""
import math


def _nonnegative_int(value):
    if isinstance(value, bool):
        return 0
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, parsed)


def _nonnegative_cost(value):
    try:
        parsed = float(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return parsed if math.isfinite(parsed) and parsed >= 0 else 0.0


def build_wallet_office_review(records, model_catalog):
    """Build an evidence-scoped, advisory-only review from provider usage rows."""
    catalog_keys = {
        (item.get("provider"), item.get("model"))
        for item in (model_catalog or [])
        if isinstance(item, dict)
    }
    grouped = {}
    ignored_unidentified = 0
    for item in records or []:
        if not isinstance(item, dict) or item.get("usage_source") != "provider_reported":
            continue
        provider = str(item.get("provider") or "").strip()
        model = str(item.get("model") or "").strip()
        if not provider or not model:
            ignored_unidentified += 1
            continue
        key = (provider, model)
        row = grouped.setdefault(key, {
            "provider": provider, "model": model, "calls": 0, "tokens": 0,
            "cost_usd": 0.0,
        })
        row["calls"] += _nonnegative_int(item.get("call_count"))
        row["tokens"] += _nonnegative_int(item.get("total_units"))
        row["cost_usd"] += _nonnegative_cost(item.get("estimated_cost"))

    ranked = sorted(
        grouped.values(),
        key=lambda row: (row["tokens"], row["calls"], row["provider"], row["model"]),
        reverse=True,
    )
    recommendations = []
    for row in ranked:
        if (row["provider"], row["model"]) in catalog_keys and row["calls"] <= 2 and row["cost_usd"] > 0:
            recommendations.append({
                "type": "review_low_usage_paid_model",
                **row,
                "message": (
                    "استخدام هذا الموديل المدفوع محدود؛ راجع الحاجة إليه وتكلفته "
                    "قبل التجديد أو تغيير الخطة."
                ),
                "requires_general_manager_approval": True,
            })

    most_used = ranked[0] if ranked else None
    if most_used:
        for recommendation in recommendations:
            if (
                recommendation["type"] == "review_low_usage_paid_model"
                and (recommendation["provider"], recommendation["model"])
                != (most_used["provider"], most_used["model"])
            ):
                recommendation["alternative_candidate"] = most_used["model"]
                recommendation["alternative_provider"] = most_used["provider"]
                recommendation["message"] += (
                    " يمكن مقارنة الموديل الأعلى استخداماً كبديل محتمل بعد اختبار الجودة والتكلفة."
                )
        recommendations.append({
            "type": "most_used_model",
            **most_used,
            "message": "هذا الموديل الأعلى استهلاكاً في الفترة؛ قارن الجودة والتكلفة قبل أي تعديل.",
            "requires_general_manager_approval": True,
        })

    return {
        "status": "ready" if ranked else "insufficient_data",
        "read_only": True,
        "automatic_model_switch": False,
        "automatic_plan_change": False,
        "automatic_financial_action": False,
        "metrics": {
            "provider_model_count": len(ranked),
            "provider_calls": sum(row["calls"] for row in ranked),
            "provider_tokens": sum(row["tokens"] for row in ranked),
            "estimated_provider_cost_usd": round(sum(row["cost_usd"] for row in ranked), 8),
            "unidentified_provider_rows": ignored_unidentified,
        },
        "ranked_models": ranked,
        "recommendations": recommendations,
        "approval_required": "general_manager",
    }
