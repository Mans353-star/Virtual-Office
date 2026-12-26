import sqlite3

import pytest

import app as mintora_app


def test_task_wallet_policy_snapshot_is_immutable_and_survives_policy_drift(
    monkeypatch, tmp_path,
):
    database = tmp_path / "task-snapshots.sqlite3"
    monkeypatch.setattr(
        mintora_app, "current_tenant_db_path", lambda: str(database),
    )
    policy_v1 = {
        "configured": True,
        "version": 10,
        "policy_version_id": "wallet-policy-v10-snapshot-test",
        "pricing_application_enabled": True,
        "affected_models": ["vendor/model"],
        "usd_to_mintora_units_rate": 100,
        "service_margin_percent": 20,
    }
    rate_card_v1 = {
        "version": "rates-v10",
        "providers": {"gemini": {"gemini-test": {"input": 1, "output": 2}}},
    }
    task_id = 910001

    assert mintora_app._bind_wallet_policy_snapshot(
        task_id, policy_v1, rate_card_v1,
    ) == policy_v1["policy_version_id"]

    policy_v2 = {
        **policy_v1,
        "version": 11,
        "policy_version_id": "wallet-policy-v11-snapshot-test",
        "service_margin_percent": 25,
    }
    rate_card_v2 = {
        "version": "rates-v11",
        "providers": {"gemini": {"gemini-test": {"input": 3, "output": 4}}},
    }
    monkeypatch.setattr(mintora_app, "load_active_policy", lambda: policy_v2)
    monkeypatch.setattr(mintora_app, "load_rate_card", lambda: rate_card_v2)

    pinned = mintora_app._wallet_policy_snapshot_for_task(task_id)
    assert pinned["policy_version_id"] == policy_v1["policy_version_id"]
    assert pinned["policy_version"] == 10
    assert pinned["rate_version"] == "rates-v10"
    assert pinned["commercial_policy"] == policy_v1
    assert pinned["rate_card"] == rate_card_v1

    with pytest.raises(ValueError, match="إصدار سياسة أو تسعير سابق"):
        mintora_app._bind_wallet_policy_snapshot(
            task_id, policy_v2, rate_card_v2,
        )

    with sqlite3.connect(database) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="snapshot is immutable"):
            conn.execute(
                "UPDATE task_wallet_policy_snapshots SET policy_version=11 WHERE task_id=?",
                (task_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="snapshot is immutable"):
            conn.execute(
                "DELETE FROM task_wallet_policy_snapshots WHERE task_id=?",
                (task_id,),
            )


def test_task_wallet_policy_snapshot_requires_a_task_id():
    with pytest.raises(ValueError, match="task_id is required"):
        mintora_app._bind_wallet_policy_snapshot(
            None, {"version": 1}, {"version": "rates-v1"},
        )
