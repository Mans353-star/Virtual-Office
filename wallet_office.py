"""Read-only review logic for the wallet's embedded management office.

This module is intentionally separate from office_logic/ and the general office
registry. It reviews provider usage, wallet transactions, top-ups, reservations,
and quota snapshots. It never mutates balances, plans, models, or ledger entries.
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


def build_wallet_office_review(
    records,
    model_catalog,
    *,
    wallet_transactions=None,
    topup_requests=None,
    reservations=None,
    wallet_balance=None,
    wallet_funded_units=None,
    token_quota=None,
    quota_recommendation=None,
):
    """Build an evidence-scoped, advisory-only review from wallet source records."""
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
        if (
            (row["provider"], row["model"]) in catalog_keys
            and row["calls"] <= 2 and row["cost_usd"] > 0
        ):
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

    transactions = [item for item in (wallet_transactions or []) if isinstance(item, dict)]
    provider_debits = 0
    estimated_debits = 0
    simulated_debits = 0
    customer_credits = 0
    for item in transactions:
        amount = _nonnegative_int(item.get("amount_units"))
        kind = str(item.get("transaction_type") or "")
        source = str(item.get("usage_source") or "")
        if kind == "provider_usage":
            if source == "provider_reported":
                provider_debits += amount
            elif source == "estimated":
                estimated_debits += amount
            elif source == "simulated":
                simulated_debits += amount
        elif kind == "customer_credit":
            customer_credits += amount

    topups = [item for item in (topup_requests or []) if isinstance(item, dict)]
    pending_topups = [item for item in topups if item.get("status") == "pending"]
    topup_amounts = {}
    for item in pending_topups:
        currency = str(item.get("currency") or "UNKNOWN").upper()
        topup_amounts[currency] = (
            topup_amounts.get(currency, 0) + _nonnegative_int(item.get("amount_minor"))
        )

    pending_reservations = [
        item for item in (reservations or [])
        if isinstance(item, dict) and item.get("state") in ("pending", "submitted")
    ]
    pending_reserved_units = sum(
        _nonnegative_int(item.get("reserved_units")) for item in pending_reservations
    )
    balance = wallet_balance if isinstance(wallet_balance, dict) else {}
    quota = token_quota if isinstance(token_quota, dict) else {}
    daily_limit = _nonnegative_int(quota.get("daily_limit"))
    used_tokens = _nonnegative_int(quota.get("reserved_or_submitted_today"))
    available_tokens = _nonnegative_int(quota.get("available_today"))
    quota_percent = round((used_tokens / daily_limit) * 100, 1) if daily_limit else None
    funded_units = _nonnegative_int(wallet_funded_units)
    available_wallet_units = _nonnegative_int(balance.get("available_units"))
    wallet_remaining_percent = (
        round((available_wallet_units / funded_units) * 100, 1)
        if funded_units > 0 else None
    )
    if wallet_remaining_percent is None:
        wallet_alert = {
            "status": "unknown",
            "remaining_percent": None,
            "warning_threshold_percent": 20,
            "critical_threshold_percent": 10,
            "message": "لا توجد عمليات شحن معتمدة كافية لحساب نسبة الرصيد المتبقي.",
            "requires_topup_review": False,
        }
    elif wallet_remaining_percent <= 10:
        wallet_alert = {
            "status": "critical",
            "remaining_percent": wallet_remaining_percent,
            "warning_threshold_percent": 20,
            "critical_threshold_percent": 10,
            "message": "الرصيد المتاح وصل إلى 10% أو أقل من إجمالي الوحدات المشحونة؛ راجع طلب شحن جديد.",
            "requires_topup_review": True,
        }
    elif wallet_remaining_percent <= 20:
        wallet_alert = {
            "status": "warning",
            "remaining_percent": wallet_remaining_percent,
            "warning_threshold_percent": 20,
            "critical_threshold_percent": 10,
            "message": "الرصيد المتاح وصل إلى 20% أو أقل من إجمالي الوحدات المشحونة؛ راقب الرصيد وراجع الشحن.",
            "requires_topup_review": True,
        }
    else:
        wallet_alert = {
            "status": "healthy",
            "remaining_percent": wallet_remaining_percent,
            "warning_threshold_percent": 20,
            "critical_threshold_percent": 10,
            "message": "الرصيد المتاح أعلى من حد التحذير.",
            "requires_topup_review": False,
        }

    return {
        "status": "ready" if ranked or transactions or topups or pending_reservations else "insufficient_data",
        "usage_status": "ready" if ranked else "insufficient_data",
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
        "wallet_balance_alert": wallet_alert,
        "ledger_review": {
            "lifetime_customer_credited_units": funded_units,
            "transaction_count": len(transactions),
            "provider_reported_debits_units": provider_debits,
            "estimated_debits_units": estimated_debits,
            "simulated_debits_units": simulated_debits,
            "customer_credited_units": customer_credits,
            "balance_units": _nonnegative_int(balance.get("balance_units")),
            "reserved_units": _nonnegative_int(balance.get("reserved_units")),
            "available_units": _nonnegative_int(balance.get("available_units")),
            "pending_reservation_count": len(pending_reservations),
            "pending_reserved_units": pending_reserved_units,
            "topup_request_count": len(topups),
            "pending_topup_count": len(pending_topups),
            "pending_topup_amounts_minor_by_currency": topup_amounts,
        },
        "quota_review": {
            "daily_limit_tokens": daily_limit,
            "used_or_reserved_tokens": used_tokens,
            "available_tokens": available_tokens,
            "usage_percent": quota_percent,
            "recommendation": quota_recommendation,
        },
        "cash_balance_enabled": False,
        "cash_balance": None,
        "approval_required": "general_manager",
    }
