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
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    rows = month_summary(mintora_app.PLATFORM_USAGE_DB_PATH, month, include_simulated=True)
    archive, manifest = create_month_archive(mintora_app.PLATFORM_USAGE_DB_PATH, month)
    assert model == "sandbox-mock-v1"
    assert attempts == []
    assert rows and rows[0]["provider"] == "sandbox"
    assert manifest["record_count"] == 0
