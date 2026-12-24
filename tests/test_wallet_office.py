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


def test_wallet_office_breaks_ties_deterministically():
    records = [
        {"usage_source": "provider_reported", "provider": "z", "model": "b", "call_count": 1, "total_units": 10},
        {"usage_source": "provider_reported", "provider": "a", "model": "a", "call_count": 1, "total_units": 10},
    ]
    result = build_wallet_office_review(records, [])
    assert [(row["provider"], row["model"]) for row in result["ranked_models"]] == [("z", "b"), ("a", "a")]
