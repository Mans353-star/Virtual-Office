import pytest

from wallet_office import build_wallet_office_review


CATALOG = [
    {"provider": "openai", "model": "paid-low-use"},
    {"provider": "gemini", "model": "high-use"},
]


def test_wallet_office_uses_only_provider_reported_usage():
    result = build_wallet_office_review([
        {"usage_source": "simulated", "provider": "openai", "model": "paid-low-use", "call_count": 99, "total_units": 9999, "estimated_cost": 99},
        {"usage_source": "provider_reported", "provider": "openai", "model": "paid-low-use", "call_count": 2, "total_units": 200, "estimated_cost": 1.25},
        {"usage_source": "provider_reported", "provider": "gemini", "model": "high-use", "call_count": 8, "total_units": 800, "estimated_cost": 0.75},
    ], CATALOG)
    assert result["status"] == "ready"
    assert result["metrics"]["provider_model_count"] == 2
    assert result["metrics"]["provider_calls"] == 10
    assert result["metrics"]["provider_tokens"] == 1000
    assert [row["model"] for row in result["ranked_models"]] == ["high-use", "paid-low-use"]
    low_use = next(row for row in result["recommendations"] if row["type"] == "review_low_usage_paid_model")
    assert low_use["alternative_candidate"] == "high-use"
    assert low_use["requires_general_manager_approval"] is True


def test_wallet_office_reports_insufficient_data_without_simulated_usage():
    result = build_wallet_office_review([
        {"usage_source": "simulated", "provider": "openai", "model": "paid-low-use", "call_count": 1, "total_units": 100, "estimated_cost": 1},
    ], CATALOG)
    assert result["status"] == "insufficient_data"
    assert result["metrics"]["provider_model_count"] == 0
    assert result["recommendations"] == []


def test_wallet_office_never_authorizes_automatic_changes_or_financial_actions():
    result = build_wallet_office_review([
        {"usage_source": "provider_reported", "provider": "gemini", "model": "high-use", "call_count": 3, "total_units": 50, "estimated_cost": 0.1},
    ], CATALOG)
    assert result["read_only"] is True
    assert result["automatic_model_switch"] is False
    assert result["automatic_plan_change"] is False
    assert result["automatic_financial_action"] is False
    assert result["approval_required"] == "general_manager"


def test_wallet_office_sanitizes_invalid_negative_and_non_finite_usage_values():
    result = build_wallet_office_review([
        {"usage_source": "provider_reported", "provider": "gemini", "model": "high-use", "call_count": -5, "total_units": "bad", "estimated_cost": float("nan")},
        {"usage_source": "provider_reported", "provider": "openai", "model": "paid-low-use", "call_count": 1, "total_units": 20, "estimated_cost": float("inf")},
        {"usage_source": "provider_reported", "provider": "", "model": "missing-provider", "call_count": 2, "total_units": 50, "estimated_cost": 1},
    ], CATALOG)
    assert result["metrics"]["provider_calls"] == 1
    assert result["metrics"]["provider_tokens"] == 20
    assert result["metrics"]["estimated_provider_cost_usd"] == 0
    assert result["metrics"]["unidentified_provider_rows"] == 1


@pytest.mark.parametrize(
    ("available", "expected_status", "expected_percent"),
    [
        (800, "healthy", 80.0),
        (200, "warning", 20.0),
        (100, "critical", 10.0),
        (0, "critical", 0.0),
    ],
)
def test_wallet_balance_alert_thresholds(available, expected_status, expected_percent):
    result = build_wallet_office_review(
        [], [],
        wallet_balance={
            "balance_units": available, "reserved_units": 0,
            "available_units": available,
        },
        wallet_funded_units=1000,
    )
    alert = result["wallet_balance_alert"]
    assert alert["status"] == expected_status
    assert alert["remaining_percent"] == expected_percent
    assert alert["warning_threshold_percent"] == 20
    assert alert["critical_threshold_percent"] == 10


def test_wallet_balance_alert_is_unknown_without_verified_funding_total():
    result = build_wallet_office_review(
        [], [],
        wallet_balance={"balance_units": 0, "reserved_units": 0, "available_units": 0},
        wallet_funded_units=0,
    )
    assert result["wallet_balance_alert"]["status"] == "unknown"
    assert result["wallet_balance_alert"]["requires_topup_review"] is False


def test_wallet_office_breaks_ties_deterministically():
    records = [
        {"usage_source": "provider_reported", "provider": "z", "model": "b", "call_count": 1, "total_units": 10},
        {"usage_source": "provider_reported", "provider": "a", "model": "a", "call_count": 1, "total_units": 10},
    ]
    result = build_wallet_office_review(records, [])
    assert [(row["provider"], row["model"]) for row in result["ranked_models"]] == [("z", "b"), ("a", "a")]


def test_wallet_office_reviews_ledger_topups_reservations_and_quota():
    result = build_wallet_office_review(
        [],
        [],
        wallet_transactions=[
            {"transaction_type": "provider_usage", "amount_units": 120, "usage_source": "provider_reported"},
            {"transaction_type": "provider_usage", "amount_units": 30, "usage_source": "estimated"},
            {"transaction_type": "provider_usage", "amount_units": 500, "usage_source": "simulated"},
            {"transaction_type": "customer_credit", "amount_units": 900},
        ],
        topup_requests=[
            {"status": "pending", "amount_minor": 1500, "currency": "EGP"},
            {"status": "pending", "amount_minor": 250, "currency": "USD"},
            {"status": "approved", "amount_minor": 1000, "currency": "EGP"},
        ],
        reservations=[
            {"state": "pending", "reserved_units": 40},
            {"state": "submitted", "reserved_units": 60},
            {"state": "settled", "reserved_units": 200},
        ],
        wallet_balance={
            "balance_units": 800, "reserved_units": 100, "available_units": 700,
        },
        token_quota={
            "daily_limit": 1000, "reserved_or_submitted_today": 850,
            "available_today": 150,
        },
        quota_recommendation={"type": "review_quota_increase", "usage_percent": 85},
    )
    ledger = result["ledger_review"]
    assert ledger["transaction_count"] == 4
    assert ledger["provider_reported_debits_units"] == 120
    assert ledger["estimated_debits_units"] == 30
    assert ledger["simulated_debits_units"] == 500
    assert ledger["customer_credited_units"] == 900
    assert ledger["pending_reservation_count"] == 2
    assert ledger["pending_reserved_units"] == 100
    assert ledger["pending_topup_count"] == 2
    assert ledger["pending_topup_amounts_minor_by_currency"] == {"EGP": 1500, "USD": 250}
    assert ledger["available_units"] == 700
    assert result["quota_review"]["usage_percent"] == 85
    assert result["quota_review"]["recommendation"]["type"] == "review_quota_increase"
    assert result["cash_balance_enabled"] is False
    assert result["cash_balance"] is None
