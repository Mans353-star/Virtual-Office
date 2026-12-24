import pytest
from datetime import datetime, timezone

import app as mintora_app
from platform_usage_ledger import create_month_archive, month_summary
from provider_usage_capture import capture_provider_usage, clear_provider_usage, consume_provider_usage


def test_provider_usage_capture_is_context_local_and_consumed_once():
    clear_provider_usage()
    capture_provider_usage(provider="openai", model="test-model", input_units=12, output_units=5)
    value = consume_provider_usage()
    assert value == {"provider":"openai","model":"test-model","input_units":12,"output_units":5}
    assert consume_provider_usage() is None


def test_sandbox_task_records_simulated_usage_but_excludes_it_from_official_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", True)
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(tmp_path / "sandbox-usage.sqlite3"))
    value, model, attempts = mintora_app.call_with_fallback(
        "gemini", "sandbox-model", "Return JSON only: {\"output\":\"...\"}",
        "fake task request", task_id=123, agent_role="executor",
    )
    assert value
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    rows = month_summary(mintora_app.PLATFORM_USAGE_DB_PATH, month, include_simulated=True)
    archive, manifest = create_month_archive(mintora_app.PLATFORM_USAGE_DB_PATH, month)
    assert model == "sandbox-mock-v1"
    assert attempts == []
    assert rows and rows[0]["provider"] == "sandbox"
    assert manifest["record_count"] == 0

def test_successful_provider_call_records_native_usage_to_platform_ledger(tmp_path, monkeypatch):
    from platform_usage_ledger import month_summary

    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", False)
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(tmp_path / "platform-usage.sqlite3"))
    monkeypatch.setattr(mintora_app, "current_search_tenant_id", lambda: "tenant-test")
    monkeypatch.setattr(mintora_app, "reserve_ai_tokens", lambda *args, **kwargs: 9)
    monkeypatch.setattr(mintora_app, "transition_ai_reservation", lambda *args, **kwargs: True)

    def fake_provider(system, user, model=None, **kwargs):
        capture_provider_usage(
            provider="openai", model=model or "gpt-4o-mini",
            input_units=120, output_units=30, total_units=150,
            cached_units=20, provider_request_id="provider-request-9",
        )
        return '{"output":"verified mock response"}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "openai", fake_provider)
    value, used_model, attempts = mintora_app.call_with_fallback(
        "openai", "gpt-4o-mini", "system prompt", "user prompt",
        task_id=501, agent_role="executor",
    )
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    rows = month_summary(mintora_app.PLATFORM_USAGE_DB_PATH, month)
    assert value == '{"output":"verified mock response"}'
    assert used_model == "gpt-4o-mini"
    assert attempts == []
    assert len(rows) == 1
    assert rows[0]["tenant_id"] == "tenant-test"
    assert rows[0]["total_units"] == 150
    assert rows[0]["usage_source"] == "provider_reported"
    assert rows[0]["pricing_status"] == "priced"
    assert rows[0]["provider_total_cost_usd"] == pytest.approx(0.0000345)
    assert rows[0]["mintora_input_units"] == 17
    assert rows[0]["mintora_output_units"] == 4
    assert rows[0]["mintora_total_units"] == 21
