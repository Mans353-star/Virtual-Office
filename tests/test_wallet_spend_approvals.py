import sqlite3

import pytest

from wallet_spend_approvals import (
    claim_approved_spend,
    complete_spend_approval,
    create_or_get_spend_approval,
    decide_spend_approval,
    list_spend_approvals,
    mark_spend_submitted,
)


def _request(db, **overrides):
    values = {
        "tenant_id": "tenant-a", "task_id": 17, "agent_role": "executor",
        "provider": "gemini", "model": "gemini-flash",
        "estimated_units": 125, "estimated_input_tokens": 900,
        "estimated_output_tokens": 400, "policy_version_id": "policy-v4",
        "rate_version": "rates-v2", "quote_sha256": "a" * 64,
        "requester_id": "tenant-a:owner", "db_path": db,
    }
    values.update(overrides)
    return create_or_get_spend_approval(**values)


def test_request_is_pending_and_idempotent_for_exact_quote(tmp_path):
    db = tmp_path / "policy.sqlite3"
    first = _request(db)
    second = _request(db)
    assert first["approval_id"] == second["approval_id"]
    assert first["status"] == "pending_gm"
    assert first["estimated_units"] == 125
    assert [x["approval_id"] for x in list_spend_approvals(db_path=db)] == [first["approval_id"]]


def test_changed_quote_or_policy_creates_separate_approval(tmp_path):
    db = tmp_path / "policy.sqlite3"
    first = _request(db)
    second = _request(db, estimated_units=126)
    third = _request(db, policy_version_id="policy-v5")
    assert len({first["approval_id"], second["approval_id"], third["approval_id"]}) == 3


def test_customer_cannot_decide_and_repeat_gm_decision_is_rejected(tmp_path):
    db = tmp_path / "policy.sqlite3"
    request = _request(db)
    with pytest.raises(ValueError):
        decide_spend_approval(request["approval_id"], "", approve=True, confirmed=True, db_path=db)
    with pytest.raises(ValueError):
        decide_spend_approval(request["approval_id"], "gm", approve=True, confirmed=False, db_path=db)
    assert decide_spend_approval(
        request["approval_id"], "platform-gm", approve=True, confirmed=True, db_path=db,
    )["status"] == "approved"
    with pytest.raises(ValueError):
        decide_spend_approval(request["approval_id"], "platform-gm", approve=False, confirmed=True, db_path=db)


def test_rejected_request_cannot_be_claimed_or_executed(tmp_path):
    db = tmp_path / "policy.sqlite3"
    request = _request(db)
    decide_spend_approval(request["approval_id"], "gm", approve=False, confirmed=True, reason="رفض", db_path=db)
    assert claim_approved_spend(request["approval_id"], db_path=db) is None


def test_approval_can_be_claimed_and_submitted_only_once(tmp_path):
    db = tmp_path / "policy.sqlite3"
    request = _request(db)
    decide_spend_approval(request["approval_id"], "gm", approve=True, confirmed=True, db_path=db)
    claim = claim_approved_spend(request["approval_id"], db_path=db)
    assert claim and claim["execution_token"]
    assert claim_approved_spend(request["approval_id"], db_path=db) is None
    assert mark_spend_submitted(request["approval_id"], claim["execution_token"], db_path=db)
    assert not mark_spend_submitted(request["approval_id"], claim["execution_token"], db_path=db)
    assert complete_spend_approval(request["approval_id"], claim["execution_token"], db_path=db)
    assert not complete_spend_approval(request["approval_id"], claim["execution_token"], db_path=db)
    row = list_spend_approvals(statuses=("completed",), db_path=db)[0]
    assert row["status"] == "completed"


def test_tenant_and_task_are_pinned_in_each_approval(tmp_path):
    db = tmp_path / "policy.sqlite3"
    one = _request(db)
    other = _request(db, tenant_id="tenant-b")
    assert one["tenant_id"] == "tenant-a"
    assert other["tenant_id"] == "tenant-b"
    assert one["task_id"] == other["task_id"]


def test_concurrent_claims_can_consume_one_gm_approval_only_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    db = tmp_path / "policy-race.sqlite3"
    request = _request(db)
    decide_spend_approval(request["approval_id"], "platform-gm", approve=True, confirmed=True, db_path=db)
    with ThreadPoolExecutor(max_workers=12) as pool:
        claims = list(pool.map(
            lambda _index: claim_approved_spend(request["approval_id"], db_path=db),
            range(12),
        ))
    successful = [claim for claim in claims if claim]
    assert len(successful) == 1
    assert successful[0]["execution_token"]


def test_audit_events_are_append_only(tmp_path):
    db = tmp_path / "policy.sqlite3"
    request = _request(db)
    decide_spend_approval(request["approval_id"], "gm", approve=True, confirmed=True, db_path=db)
    with sqlite3.connect(db) as conn:
        events = conn.execute(
            "SELECT event_type FROM wallet_spend_approval_events ORDER BY event_id"
        ).fetchall()
        assert [row[0] for row in events] == ["requested", "gm_approved"]
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE wallet_spend_approval_events SET details_json='{}'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM wallet_spend_approval_events")
        with pytest.raises(sqlite3.IntegrityError, match="quote is immutable"):
            conn.execute("UPDATE wallet_spend_approvals SET estimated_units=999")
        with pytest.raises(sqlite3.IntegrityError, match="approval is immutable"):
            conn.execute("DELETE FROM wallet_spend_approvals")
