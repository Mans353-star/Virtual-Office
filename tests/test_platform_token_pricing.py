import sqlite3

import pytest

from platform_token_pricing import calculate_usage_pricing, load_rate_card
from platform_usage_ledger import record_usage


def test_gemini_million_tokens_convert_to_mintora_units_by_side():
    card = load_rate_card()
    result = calculate_usage_pricing(
        provider="gemini", model="gemini-3.8-flash",
        input_tokens=1_000_000, output_tokens=1_000_000,
        occurred_on="2026-12-24", rate_card=card,
    )
    assert result["provider_input_cost_usd"] == "0.75000000"
    assert result["provider_output_cost_usd"] == "3.75000000"
    assert result["mintora_input_units"] == 375_000
    assert result["mintora_output_units"] == 375_000
    assert result["mintora_total_units"] == 750_000
    assert result["customer_total_cost_usd"] == "5.40000000"


def test_effective_rate_changes_on_2027_01_01():
    card = load_rate_card()
    before = calculate_usage_pricing(
        provider="gemini", model="gemini-3.8-flash",
        input_tokens=1_000_000, output_tokens=1_000_000,
        occurred_on="2026-12-31", rate_card=card,
    )
    after = calculate_usage_pricing(
        provider="gemini", model="gemini-3.8-flash",
        input_tokens=1_000_000, output_tokens=1_000_000,
        occurred_on="2027-01-01", rate_card=card,
    )
    assert before["provider_total_cost_usd"] == "4.50000000"
    assert after["provider_total_cost_usd"] == "9.00000000"
    assert after["mintora_total_units"] == 1_500_000


def test_cached_input_uses_cached_rate():
    card = load_rate_card()
    result = calculate_usage_pricing(
        provider="gemini", model="gemini-3.8-flash",
        input_tokens=1_000_000, output_tokens=0, cached_input_tokens=400_000,
        occurred_on="2026-12-24", rate_card=card,
    )
    assert result["provider_input_cost_usd"] == "0.48000000"
    assert result["mintora_input_units"] == 240_000


def test_claude_haiku_context_threshold_uses_higher_rate():
    card = load_rate_card()
    result = calculate_usage_pricing(
        provider="claude", model="claude-haiku-5-5",
        input_tokens=100_001, output_tokens=1_000_000,
        occurred_on="2026-12-24", rate_card=card,
    )
    assert result["provider_input_cost_usd"] == "0.05000050"
    assert result["provider_output_cost_usd"] == "2.50000000"
    assert result["mintora_total_units"] == 275_001


def test_default_gemini_model_is_priced():
    card = load_rate_card()
    result = calculate_usage_pricing(
        provider="gemini", model="gemini-3.5-flash-lite",
        input_tokens=1_000_000, output_tokens=1_000_000,
        occurred_on="2026-12-24", rate_card=card,
    )
    assert result["provider_input_cost_usd"] == "0.30000000"
    assert result["provider_output_cost_usd"] == "2.50000000"
    assert result["mintora_total_units"] == 400_000


def test_gm_approved_openrouter_tariff_applies_conversion_and_margin():
    card = load_rate_card()
    policy = {
        "configured": True, "status": "active", "pricing_application_enabled": True,
        "affected_models": ["vendor/model"],
        "usd_to_mintora_units_rate": "100",
        "service_margin_percent": "20",
        "model_price_snapshot": [{
            "model": "vendor/model",
            "prompt_usd_per_million": "1.25",
            "completion_usd_per_million": "4.50",
        }],
    }
    result = calculate_usage_pricing(
        provider="openrouter", model="vendor/model",
        input_tokens=1_000_000, output_tokens=1_000_000,
        occurred_on="2026-12-24", rate_card=card,
        commercial_policy=policy,
    )
    assert result["pricing_status"] == "priced"
    assert result["provider_input_cost_usd"] == "1.25000000"
    assert result["provider_output_cost_usd"] == "4.50000000"
    assert result["mintora_input_units"] == 150
    assert result["mintora_output_units"] == 540
    assert result["mintora_total_units"] == 690
    assert result["tariff_source"] == "gm_approved_policy"
    assert result["usd_to_mintora_units_rate"] == "100"
    assert result["service_margin_percent"] == "20"


def test_affected_model_without_complete_approved_tariff_is_not_billable():
    card = load_rate_card()
    policy = {
        "configured": True, "status": "active", "pricing_application_enabled": False,
        "affected_models": ["vendor/model"],
        "usd_to_mintora_units_rate": None,
        "service_margin_percent": None,
        "model_price_snapshot": [{
            "model": "vendor/model",
            "prompt_usd_per_million": 1,
            "completion_usd_per_million": 2,
        }],
    }
    result = calculate_usage_pricing(
        provider="openrouter", model="vendor/model",
        input_tokens=1000, output_tokens=500,
        rate_card=card, commercial_policy=policy,
    )
    assert result["pricing_status"] == "tariff_unconfigured"
    assert result["provider_total_cost_usd"] is not None
    assert result["mintora_total_units"] is None


def test_approved_policy_does_not_make_missing_provider_price_free():
    policy = {
        "configured": True, "status": "active", "pricing_application_enabled": True,
        "affected_models": ["vendor/missing"],
        "usd_to_mintora_units_rate": 100,
        "service_margin_percent": 0,
        "model_price_snapshot": [],
    }
    result = calculate_usage_pricing(
        provider="openrouter", model="vendor/missing",
        input_tokens=1000, output_tokens=500,
        rate_card=load_rate_card(), commercial_policy=policy,
    )
    assert result["pricing_status"] == "unpriced_model"
    assert result["mintora_total_units"] is None


def test_unknown_model_is_unpriced_not_free():
    card = load_rate_card()
    result = calculate_usage_pricing(
        provider="gemini", model="gemini-not-in-rate-card",
        input_tokens=1_000_000, output_tokens=1_000_000,
        occurred_on="2026-12-24", rate_card=card,
    )
    assert result["pricing_status"] == "unpriced_model"
    assert result["provider_total_cost_usd"] is None
    assert result["mintora_total_units"] is None


@pytest.mark.parametrize("kwargs", [
    {"input_tokens": -1, "output_tokens": 0},
    {"input_tokens": 1, "output_tokens": True},
    {"input_tokens": 1, "output_tokens": 0, "cached_input_tokens": 2},
])
def test_invalid_usage_is_rejected(kwargs):
    card = load_rate_card()
    defaults = {"provider": "gemini", "model": "gemini-3.8-flash"}
    with pytest.raises(ValueError):
        calculate_usage_pricing(**defaults, **kwargs, rate_card=card)


def test_existing_ledger_schema_is_migrated_without_replacing_rows(tmp_path):
    path = tmp_path / "legacy-usage.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute(
            """CREATE TABLE provider_usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                occurred_at TEXT NOT NULL,
                tenant_id TEXT NOT NULL,
                task_id INTEGER,
                agent_role TEXT,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                usage_unit TEXT NOT NULL,
                input_units INTEGER NOT NULL,
                output_units INTEGER NOT NULL,
                cached_units INTEGER NOT NULL DEFAULT 0,
                total_units INTEGER NOT NULL,
                provider_request_id TEXT,
                usage_source TEXT NOT NULL,
                estimated_cost REAL,
                currency TEXT,
                created_at TEXT NOT NULL
            )"""
        )
        conn.execute(
            """INSERT INTO provider_usage_events
               (event_id,occurred_at,tenant_id,provider,model,usage_unit,input_units,
                output_units,cached_units,total_units,usage_source,created_at)
               VALUES ('old-event','2026-12-01T00:00:00+00:00','tenant-a',
                       'openai','old-model','tokens',2,3,0,5,'provider_reported','2026-12-01')"""
        )
    record_usage(
        path, tenant_id="tenant-a", task_id=1, agent_role="executor",
        provider="openai", model="gpt-4o-mini", input_units=10,
        output_units=5, usage_source="provider_reported", event_id="new-event",
    )
    with sqlite3.connect(path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(provider_usage_events)")}
        assert "mintora_total_units" in columns
        assert conn.execute("SELECT COUNT(*) FROM provider_usage_events").fetchone()[0] == 2



def test_gemini_lite_priced_models_have_verified_rates():
    card = load_rate_card()
    cases = [
        ("gemini-3.1-flash-lite", "0.25000000", "1.50000000"),
        ("gemini-2.5-flash-lite", "0.10000000", "0.40000000"),
    ]
    for model, expected_input, expected_output in cases:
        result = calculate_usage_pricing(
            provider="gemini", model=model,
            input_tokens=1_000_000, output_tokens=1_000_000,
            occurred_on="2026-12-24", rate_card=card,
        )
        assert result["provider_input_cost_usd"] == expected_input
        assert result["provider_output_cost_usd"] == expected_output


def test_all_gemini_priced_models_have_a_rate_card_entry():
    from app import GEMINI_PRICED_MODELS

    card = load_rate_card()
    assert GEMINI_PRICED_MODELS
    assert all(model in card["providers"]["gemini"] for model in GEMINI_PRICED_MODELS)



def test_manual_rate_update_preserves_prior_effective_period_and_future_rate(tmp_path):
    import json
    from datetime import date, timedelta
    from platform_token_pricing import update_model_rate

    effective = date.today()
    path = tmp_path / "rates.json"
    path.write_text(json.dumps({
        "version": "v1", "currency": "USD",
        "project_tokens": {"input_usd_per_million": "2.4", "output_usd_per_million": "12"},
        "providers": {"gemini": {"gemini-test": [
            {"effective_from": "2026-01-01", "effective_to": None,
             "input_usd_per_million": "1", "output_usd_per_million": "2",
             "input_threshold_tokens": 100000,
             "over_threshold": {"input_usd_per_million": "3", "output_usd_per_million": "4"}}
        ]}}
    }), encoding="utf-8")
    result = update_model_rate(
        provider="gemini", model="gemini-test",
        input_usd_per_million="0.5", cached_input_usd_per_million="0.1",
        output_usd_per_million="1.5", effective_from=effective.isoformat(), path=path,
    )
    rates = result["rate_card"]["providers"]["gemini"]["gemini-test"]
    assert len(rates) == 2
    assert rates[0]["effective_to"] == (effective - timedelta(days=1)).isoformat()
    assert rates[1]["input_usd_per_million"] == "0.5"
    assert rates[1]["cached_input_usd_per_million"] == "0.1"
    assert rates[1]["source"] == "platform_admin_manual_rate"
    assert rates[1]["input_threshold_tokens"] == 100000
    assert rates[1]["over_threshold"]["input_usd_per_million"] == "3"


def test_manual_rate_update_rejects_past_effective_date(tmp_path):
    import json
    from datetime import date, timedelta
    from platform_token_pricing import update_model_rate

    path = tmp_path / "rates.json"
    path.write_text(json.dumps({
        "version": "v1", "currency": "USD",
        "project_tokens": {"input_usd_per_million": "2.4", "output_usd_per_million": "12"},
        "providers": {}
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="past"):
        update_model_rate(
            provider="gemini", model="gemini-test",
            input_usd_per_million="1", output_usd_per_million="2",
            effective_from=(date.today() - timedelta(days=1)).isoformat(), path=path,
        )

def test_private_package_quote_adds_fixed_twenty_percent_without_reference_conversion():
    from platform_token_pricing import calculate_private_package_price

    result = calculate_private_package_price(
        provider="gemini", model="gemini-3.8-flash",
        input_tokens=1_000_000, output_tokens=1_000_000,
        occurred_on="2026-12-24", rate_card=load_rate_card(),
    )
    assert result["provider_total_cost_usd"] == "4.50000000"
    assert result["customer_total_cost_usd"] == "5.40000000"
    assert result["service_margin_percent"] == "20"
    assert result["package_type"] == "private_model"
