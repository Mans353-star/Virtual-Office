import json
import sqlite3

import pytest

import wallet_policy

from wallet_policy import (
    accept_tenant_policy,
    create_policy_proposal,
    decide_policy_proposal,
    list_policy_proposals,
    load_active_policy,
    tenant_policy_status,
)


def test_policy_proposal_requires_general_manager_decision_and_customer_acceptance(tmp_path):
    db = tmp_path / "policy-state.sqlite3"
    policy_file = tmp_path / "outside-project" / "openrouter_policy.json"
    proposal_id = create_policy_proposal({
        "title": "OpenRouter tariff update",
        "summary": "Updated model prices require customer review.",
        "affected_models": ["vendor/model-a:free", "vendor/model-b"],
        "service_margin_percent": None,
        "effective_at": "2027-01-01T00:00:00Z",
        "pricing_snapshot_at": "2026-12-24T20:00:00Z",
        "model_price_snapshot": [
            {"model": "vendor/model-a:free", "prompt_usd_per_million": 0, "completion_usd_per_million": 0},
            {"model": "vendor/model-b", "prompt_usd_per_million": 1.25, "completion_usd_per_million": 4.5},
        ],
    }, "general-manager", db_path=db)

    proposal = list_policy_proposals(db_path=db)[0]
    assert proposal["proposal_id"] == proposal_id
    assert proposal["status"] == "pending_gm"
    assert not policy_file.exists()

    decision = decide_policy_proposal(
        proposal_id, "general-manager", approve=True,
        file_path=policy_file, db_path=db,
    )
    assert decision == {"proposal_id": proposal_id, "status": "approved", "policy_version": 1}
    assert policy_file.exists()
    assert policy_file.stat().st_mode & 0o777 == 0o600
    saved = load_active_policy(policy_file)
    assert saved["version"] == 1
    assert saved["service_margin_percent"] is None
    assert saved["pricing_snapshot_at"] == "2026-12-24T20:00:00Z"
    assert len(saved["model_price_snapshot"]) == 2
    assert saved["model_price_snapshot"][1]["completion_usd_per_million"] == 4.5
    assert saved["automatic_financial_action"] is False
    assert saved["pricing_application_enabled"] is False

    status = tenant_policy_status("tenant-a", file_path=policy_file, db_path=db)
    assert status["acceptance_required"] is True
    assert status["accepted"] is False

    accepted = accept_tenant_policy(
        "tenant-a", 1, "tenant-owner", file_path=policy_file, db_path=db,
    )
    assert accepted["accepted"] is True
    assert tenant_policy_status("tenant-a", file_path=policy_file, db_path=db)["accepted"] is True
    assert tenant_policy_status("tenant-b", file_path=policy_file, db_path=db)["accepted"] is False


def test_rejected_policy_does_not_change_active_policy(tmp_path):
    db = tmp_path / "policy-state.sqlite3"
    policy_file = tmp_path / "openrouter_policy.json"
    proposal_id = create_policy_proposal({
        "title": "Rejected change",
        "summary": "This must not be applied.",
        "affected_models": ["provider/model"],
    }, "gm", db_path=db)
    result = decide_policy_proposal(
        proposal_id, "gm", approve=False, file_path=policy_file, db_path=db,
    )
    assert result["status"] == "rejected"
    assert not policy_file.exists()
    assert list_policy_proposals(db_path=db)[0]["status"] == "rejected"


def test_policy_proposal_rejects_unapproved_or_invalid_margin_values(tmp_path):
    db = tmp_path / "policy-state.sqlite3"
    with pytest.raises(ValueError):
        create_policy_proposal({
            "title": "Bad tariff", "summary": "Invalid margin",
            "affected_models": ["provider/model"], "service_margin_percent": 150,
        }, "gm", db_path=db)
    with pytest.raises(ValueError):
        create_policy_proposal({
            "title": "Bad tariff", "summary": "No affected models",
            "affected_models": [],
        }, "gm", db_path=db)


def test_customer_cannot_accept_stale_policy_version(tmp_path):
    db = tmp_path / "policy-state.sqlite3"
    policy_file = tmp_path / "openrouter_policy.json"
    proposal_id = create_policy_proposal({
        "title": "Tariff v1", "summary": "Initial", "affected_models": ["provider/model"],
    }, "gm", db_path=db)
    decide_policy_proposal(proposal_id, "gm", approve=True, file_path=policy_file, db_path=db)
    with pytest.raises(ValueError):
        accept_tenant_policy("tenant-a", 0, "tenant-owner", file_path=policy_file, db_path=db)



def test_policy_loader_handles_missing_and_corrupt_external_files(tmp_path):
    missing = tmp_path / "missing.json"
    assert load_active_policy(missing)["configured"] is False
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_active_policy(corrupt)
    corrupt.write_text(json.dumps({"version": "one"}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_active_policy(corrupt)


def test_policy_validation_rejects_bad_actor_models_and_price_snapshots(tmp_path):
    db = tmp_path / "state.sqlite3"
    payload = {"title": "Policy", "summary": "Summary", "affected_models": ["provider/model"]}
    with pytest.raises(ValueError):
        create_policy_proposal(payload, "", db_path=db)
    with pytest.raises(ValueError):
        create_policy_proposal({**payload, "affected_models": ["bad model"]}, "gm", db_path=db)
    with pytest.raises(ValueError):
        create_policy_proposal({**payload, "service_margin_percent": True}, "gm", db_path=db)
    with pytest.raises(ValueError):
        create_policy_proposal({**payload, "model_price_snapshot": "not-a-list"}, "gm", db_path=db)
    with pytest.raises(ValueError):
        create_policy_proposal({**payload, "model_price_snapshot": [
            {"model": "provider/model", "prompt_usd_per_million": True, "completion_usd_per_million": 1},
        ]}, "gm", db_path=db)
    with pytest.raises(ValueError):
        create_policy_proposal({**payload, "model_price_snapshot": [
            {"model": "provider/model", "prompt_usd_per_million": "bad", "completion_usd_per_million": 1},
        ]}, "gm", db_path=db)
    with pytest.raises(ValueError):
        create_policy_proposal({**payload, "model_price_snapshot": [
            {"model": "provider/model", "prompt_usd_per_million": float("inf"), "completion_usd_per_million": 1},
        ]}, "gm", db_path=db)


def test_policy_skips_price_rows_for_unaffected_models_and_rejects_repeat_decisions(tmp_path):
    db = tmp_path / "state.sqlite3"
    file = tmp_path / "active.json"
    proposal_id = create_policy_proposal({
        "title": "Policy", "summary": "Summary", "affected_models": ["provider/model"],
        "model_price_snapshot": [
            {"model": "other/model", "prompt_usd_per_million": 1, "completion_usd_per_million": 2},
            None,
        ],
    }, "gm", db_path=db)
    assert decide_policy_proposal(proposal_id, "gm", approve=True, file_path=file, db_path=db)["status"] == "approved"
    assert load_active_policy(file)["model_price_snapshot"] == []
    with pytest.raises(ValueError):
        decide_policy_proposal(proposal_id, "gm", approve=False, file_path=file, db_path=db)


def test_unconfigured_and_non_customer_policies_do_not_require_acceptance(tmp_path):
    db = tmp_path / "state.sqlite3"
    file = tmp_path / "policy.json"
    assert tenant_policy_status("tenant-a", file_path=file, db_path=db)["accepted"] is True
    file.write_text(json.dumps({"version": 2, "requires_customer_acceptance": False}), encoding="utf-8")
    status = tenant_policy_status("tenant-a", file_path=file, db_path=db)
    assert status["accepted"] is True
    assert status["acceptance_required"] is False
    with pytest.raises(ValueError):
        accept_tenant_policy("tenant-a", 2, "owner", file_path=tmp_path / "missing.json", db_path=db)



def test_approved_policy_has_immutable_version_identifier(tmp_path):
    db = tmp_path / "policy.sqlite3"
    file = tmp_path / "openrouter_policy.json"
    proposal = create_policy_proposal({
        "title": "Tariff revision", "summary": "Review only",
        "affected_models": ["vendor/model"],
    }, "tenant-a:owner", db_path=db)
    result = decide_policy_proposal(
        proposal, "platform-gm", approve=True, file_path=file, db_path=db,
    )
    policy = load_active_policy(file)
    assert result["policy_version"] == 1
    assert policy["policy_version_id"].startswith("wallet-policy-v1-")
    assert policy["usd_to_mintora_units_rate"] is None
    assert policy["service_margin_percent"] is None



def test_conversion_rate_requires_positive_finite_gm_proposal_value(tmp_path):
    db = tmp_path / "policy.sqlite3"
    base = {"title": "Conversion", "summary": "Test", "affected_models": ["vendor/model"]}
    for invalid in (0, -1, True, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            create_policy_proposal(
                {**base, "usd_to_mintora_units_rate": invalid},
                "tenant-a:owner", db_path=db,
            )
    proposal = create_policy_proposal(
        {**base, "usd_to_mintora_units_rate": 1250.5, "service_margin_percent": 55},
        "tenant-a:owner", db_path=db,
    )
    result = decide_policy_proposal(
        proposal, "platform-gm", approve=True,
        file_path=tmp_path / "policy.json", db_path=db,
    )
    policy = load_active_policy(tmp_path / "policy.json")
    assert result["status"] == "approved"
    assert policy["usd_to_mintora_units_rate"] == 1250.5
    assert policy["service_margin_percent"] == 55
    assert policy["pricing_application_enabled"] is False



def test_tariff_activation_requires_conversion_margin_and_openrouter_price_snapshot(tmp_path):
    db = tmp_path / "policy.sqlite3"
    policy_file = tmp_path / "active-policy.json"
    base = {
        "title": "OpenRouter approved tariff",
        "summary": "Explicit GM conversion and margin approval.",
        "affected_models": ["vendor/model"],
        "usd_to_mintora_units_rate": 1250.5,
        "service_margin_percent": 15,
        "model_price_snapshot": [{
            "model": "vendor/model",
            "prompt_usd_per_million": 0.2,
            "completion_usd_per_million": 0.8,
        }],
    }
    proposal = create_policy_proposal(base, "tenant-a:owner", db_path=db)
    decide_policy_proposal(proposal, "platform-gm", approve=True, file_path=policy_file, db_path=db)
    active = load_active_policy(policy_file)
    assert active["pricing_application_enabled"] is True
    assert active["usd_to_mintora_units_rate"] == 1250.5
    assert active["service_margin_percent"] == 15.0

    incomplete = create_policy_proposal(
        {**base, "model_price_snapshot": []},
        "tenant-a:owner", db_path=db,
    )
    next_file = tmp_path / "incomplete-policy.json"
    decide_policy_proposal(incomplete, "platform-gm", approve=True, file_path=next_file, db_path=db)
    assert load_active_policy(next_file)["pricing_application_enabled"] is False


def test_policy_audit_log_and_customer_acceptance_are_append_only(tmp_path):
    db = tmp_path / "policy-audit.sqlite3"
    file = tmp_path / "policy.json"
    proposal = create_policy_proposal({
        "title": "Audit policy", "summary": "Audit test",
        "affected_models": ["vendor/model"],
    }, "tenant-a:owner", db_path=db)
    decide_policy_proposal(proposal, "platform-gm", approve=True, file_path=file, db_path=db)
    policy = load_active_policy(file)
    accept_tenant_policy("tenant-a", policy["version"], "tenant-a:owner", file_path=file, db_path=db)
    import sqlite3
    with sqlite3.connect(db) as conn:
        events = conn.execute(
            "SELECT event_type FROM wallet_policy_audit_events ORDER BY event_id",
        ).fetchall()
        assert [row[0] for row in events] == [
            "proposal_created", "proposal_approved", "customer_policy_accepted",
        ]
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE wallet_policy_audit_events SET details_json='{}' WHERE event_id=1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM wallet_policy_audit_events WHERE event_id=1")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute("DELETE FROM wallet_policy_acceptances WHERE tenant_id='tenant-a'")


@pytest.mark.parametrize(
    "previous_policy",
    [
        None,
        b'{"version":4,"policy_version_id":"wallet-policy-v4"}\n',
    ],
)
def test_policy_file_is_restored_when_approval_database_commit_fails(
    monkeypatch, tmp_path, previous_policy,
):
    db = tmp_path / "policy-state.sqlite3"
    policy_file = tmp_path / "external" / "openrouter_policy.json"
    policy_file.parent.mkdir()
    if previous_policy is not None:
        policy_file.write_bytes(previous_policy)
        policy_file.chmod(0o600)

    proposal_id = create_policy_proposal(
        {
            "title": "Transactional tariff",
            "summary": "Approval must not publish without a committed decision.",
            "affected_models": ["provider/model"],
        },
        "requester",
        db_path=db,
    )

    real_connect = wallet_policy._connect

    class CommitFailure:
        def __init__(self, connection):
            self.connection = connection
            self.commit_count = 0

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def commit(self):
            self.commit_count += 1
            if self.commit_count == 2:
                raise sqlite3.OperationalError("injected final approval commit failure")
            return self.connection.commit()

    monkeypatch.setattr(
        wallet_policy, "_connect",
        lambda path=None: CommitFailure(real_connect(path)),
    )

    with pytest.raises(sqlite3.OperationalError, match="injected final approval commit failure"):
        decide_policy_proposal(
            proposal_id, "general-manager", approve=True,
            file_path=policy_file, db_path=db,
        )

    if previous_policy is None:
        assert not policy_file.exists()
    else:
        assert policy_file.read_bytes() == previous_policy
        assert policy_file.stat().st_mode & 0o777 == 0o600

    proposals = list_policy_proposals(db_path=db)
    assert len(proposals) == 1
    assert proposals[0]["proposal_id"] == proposal_id
    assert proposals[0]["status"] == "pending_gm"


@pytest.mark.parametrize(
    "previous_policy,crash_after_publish",
    [
        (None, True),
        (b'{"version":4,"policy_version_id":"wallet-policy-v4"}\n', True),
        (None, False),
        (b'{"version":4,"policy_version_id":"wallet-policy-v4"}\n', False),
    ],
)
def test_durable_publication_journal_recovers_after_process_crash(
    monkeypatch, tmp_path, previous_policy, crash_after_publish,
):
    db = tmp_path / "policy-state.sqlite3"
    policy_file = tmp_path / "external" / "openrouter_policy.json"
    policy_file.parent.mkdir()
    if previous_policy is not None:
        policy_file.write_bytes(previous_policy)
        policy_file.chmod(0o640)

    proposal_id = create_policy_proposal(
        {
            "title": "Crash-safe publication",
            "summary": "A process crash must never leave an uncommitted policy active.",
            "affected_models": ["provider/model"],
        },
        "requester",
        db_path=db,
    )

    class SimulatedProcessCrash(BaseException):
        pass

    real_atomic_write = wallet_policy._atomic_write_policy

    def crash_during_publication(target, content, mode=0o600):
        if crash_after_publish:
            real_atomic_write(target, content, mode)
        raise SimulatedProcessCrash()

    monkeypatch.setattr(wallet_policy, "_atomic_write_policy", crash_during_publication)
    with pytest.raises(SimulatedProcessCrash):
        decide_policy_proposal(
            proposal_id, "general-manager", approve=True,
            file_path=policy_file, db_path=db,
        )

    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM wallet_policy_publication_journal",
        ).fetchone()[0] == 1

    monkeypatch.setattr(wallet_policy, "_atomic_write_policy", real_atomic_write)
    recovered = load_active_policy(policy_file, db_path=db)
    if previous_policy is None:
        assert recovered["configured"] is False
        assert not policy_file.exists()
    else:
        assert recovered["version"] == 4
        assert policy_file.read_bytes() == previous_policy
        assert policy_file.stat().st_mode & 0o777 == 0o640

    proposals = list_policy_proposals(db_path=db)
    assert proposals[0]["proposal_id"] == proposal_id
    assert proposals[0]["status"] == "pending_gm"
    with sqlite3.connect(db) as conn:
        events = conn.execute(
            "SELECT event_type FROM wallet_policy_audit_events WHERE proposal_id=? ORDER BY event_id",
            (proposal_id,),
        ).fetchall()
        assert [row[0] for row in events] == [
            "proposal_created", "policy_publication_recovered",
        ]
    assert wallet_policy.recover_pending_policy_publications(
        policy_file, db_path=db,
    ) == 0
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM wallet_policy_publication_journal",
        ).fetchone()[0] == 0


def test_orphaned_policy_recovery_journal_fails_closed(tmp_path):
    db = tmp_path / "policy-state.sqlite3"
    policy_file = tmp_path / "active-policy.json"
    policy_file.write_text(
        json.dumps({"version": 3, "policy_version_id": "wallet-policy-v3"}),
        encoding="utf-8",
    )
    create_policy_proposal(
        {
            "title": "Journal schema initialization",
            "summary": "Initialize policy state before injecting an orphan journal row.",
            "affected_models": ["provider/model"],
        },
        "requester",
        db_path=db,
    )
    with sqlite3.connect(db) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            """INSERT INTO wallet_policy_publication_journal
               (publication_id,proposal_id,target_path,previous_policy_bytes,previous_policy_mode,created_at)
               VALUES('orphan-publication','missing-proposal',?,NULL,384,'2026-12-25T00:00:00+00:00')""",
            (str(policy_file.resolve()),),
        )
        conn.commit()

    with pytest.raises(RuntimeError, match="سجل نشر سياسة غير متسق"):
        load_active_policy(policy_file, db_path=db)
