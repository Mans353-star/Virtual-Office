from datetime import datetime, timezone
import sqlite3

from platform_usage_ledger import record_usage
from wallet_ledger import init_wallet_ledger, reserve_wallet_units, transition_wallet_reservation
from wallet_reconciliation import reconcile_usage_events


def _seed_wallet(path, tenant_id="tenant-a"):
    init_wallet_ledger(path)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    account = "tenant:" + tenant_id
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO wallet_accounts(account_id,tenant_id,account_type,created_at) VALUES(?,?,?,?)",
            (account, tenant_id, "tenant", now),
        )
        conn.execute(
            """INSERT OR IGNORE INTO wallet_transactions
               (transaction_id,idempotency_key,transaction_type,tenant_id,from_account_id,to_account_id,
                amount_units,actor_user_id,created_at)
               VALUES('seed-fund','seed-fund','test_funding',?,'external:funding',?,1000,'test',?)""",
            (tenant_id, account, now),
        )
        conn.execute(
            """INSERT OR IGNORE INTO wallet_entries
               (transaction_id,account_id,direction,amount_units,created_at)
               VALUES('seed-fund',?,'credit',1000,?)""",
            (account, now),
        )


def _settle_wallet(path, event_id, task_id=7, units=42):
    reserve_wallet_units(
        path, "tenant-a", "reservation-" + event_id, 100,
        task_id=task_id, model="test-model", usage_event_id=event_id,
    )
    assert transition_wallet_reservation(path, "reservation-" + event_id, "submitted")
    assert transition_wallet_reservation(
        path, "reservation-" + event_id, "settled",
        actual_units=units, usage_source="provider_reported",
    )


def _record_provider(path, event_id, task_id=7, units=42, pricing_status="priced", request_id="req-1"):
    return record_usage(
        path, tenant_id="tenant-a", task_id=task_id, agent_role="executor",
        provider="openai", model="test-model", input_units=30, output_units=12,
        total_units=42, provider_request_id=request_id, usage_source="provider_reported",
        occurred_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        event_id=event_id, mintora_total_units=units if pricing_status == "priced" else None,
        pricing_status=pricing_status, rate_version="test-rate",
    )


def test_event_level_reconciliation_matches_same_usage_event_id(tmp_path):
    wallet = tmp_path / "wallet.sqlite3"
    usage = tmp_path / "usage.sqlite3"
    _seed_wallet(wallet)
    _settle_wallet(wallet, "event-1")
    _record_provider(usage, "event-1")
    report = reconcile_usage_events(wallet, usage, datetime.now(timezone.utc).strftime("%Y-%m"))
    assert report["status"] == "MATCH"
    assert report["event_count"] == 1
    assert report["exceptions"] == []


def test_event_level_reconciliation_detects_missing_and_unpriced_provider_usage(tmp_path):
    wallet = tmp_path / "wallet.sqlite3"
    usage = tmp_path / "usage.sqlite3"
    _seed_wallet(wallet)
    _settle_wallet(wallet, "missing-provider")
    _settle_wallet(wallet, "unpriced-provider")
    _record_provider(usage, "unpriced-provider", pricing_status="unpriced")
    report = reconcile_usage_events(wallet, usage, datetime.now(timezone.utc).strftime("%Y-%m"))
    kinds = {item["type"] for item in report["exceptions"]}
    assert "wallet_reservation_without_provider_event" in kinds
    assert "unpriced_provider_usage" in kinds
    assert report["status"] == "INCOMPLETE"


def test_event_level_reconciliation_detects_duplicate_provider_request_ids(tmp_path):
    wallet = tmp_path / "wallet.sqlite3"
    usage = tmp_path / "usage.sqlite3"
    _seed_wallet(wallet)
    _settle_wallet(wallet, "event-1", task_id=7)
    _settle_wallet(wallet, "event-2", task_id=8)
    _record_provider(usage, "event-1", task_id=7, request_id="duplicate")
    _record_provider(usage, "event-2", task_id=8, request_id="duplicate")
    report = reconcile_usage_events(wallet, usage, datetime.now(timezone.utc).strftime("%Y-%m"))
    assert any(item["type"] == "duplicate_provider_request_id" for item in report["exceptions"])
    assert report["status"] == "REVIEW"
