from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest
from flask import Flask, session

from approval_center_governance import create_approval_center_blueprint
from budget_ledger import get_tenant_budget_policy, set_tenant_budget_policy


TENANT_A = "a" * 32
TENANT_B = "b" * 32


@pytest.fixture
def api(tmp_path):
    app = Flask(__name__)
    app.secret_key = "test-only-secret"
    paths = {TENANT_A: tmp_path / "tenant-a.sqlite3", TENANT_B: tmp_path / "tenant-b.sqlite3"}
    wallet = tmp_path / "platform-wallet.sqlite3"

    def db_factory(path=None):
        assert path is not None, "Company Brain approval records must never use a shared/default database"
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def platform_admin_check():
        return (
            session.get("tenant_id") == "legacy"
            and session.get("tenant_role") == "superadmin"
            and bool(session.get("platform_admin_id"))
        )

    app.register_blueprint(create_approval_center_blueprint(
        db_factory=db_factory,
        tenant_context=lambda _path: nullcontext(),
        tenant_path_resolver=lambda tenant_id: paths.get(tenant_id),
        platform_admin_check=platform_admin_check,
        wallet_db_path=lambda: wallet,
        default_daily=lambda: 0,
        default_monthly=lambda: 0,
    ))
    return app.test_client(), paths, wallet


def _login(client, *, tenant=TENANT_A, role="owner", user="owner-a"):
    with client.session_transaction() as sess:
        sess["tenant_id"] = tenant
        sess["tenant_role"] = role
        sess["tenant_user_id"] = user
        if tenant == "legacy":
            sess["platform_admin_id"] = user


def _request(client, tenant=TENANT_A, policy=None, key="request-1"):
    _login(client, tenant=tenant)
    return client.post(
        f"/api/wallet/budgets/{tenant}/approval-requests",
        json={
            "policy": policy or {
                "daily_limit_units": 500,
                "monthly_limit_units": 5000,
                "unlimited_enabled": False,
            },
            "reason": "Approved budget adjustment for controlled rollout",
            "idempotency_key": key,
            "expires_in_hours": 24,
        },
    )


def _platform_decide(client, tenant, request_id, digest, decision="approve", confirmed=True):
    _login(client, tenant="legacy", role="superadmin", user="platform-admin-1")
    return client.post(
        f"/api/platform/approval-center/tenants/{tenant}/requests/{request_id}/decision",
        json={"decision": decision, "confirmed": confirmed, "action_sha256": digest,
              "reason": "Reviewed and explicitly authorized"},
    )


def _platform_execute(client, tenant, request_id, digest):
    _login(client, tenant="legacy", role="superadmin", user="platform-admin-1")
    return client.post(
        f"/api/platform/approval-center/tenants/{tenant}/requests/{request_id}/execute",
        json={"confirmed": True, "action_sha256": digest},
    )


def test_tenant_cannot_create_budget_approval_for_another_tenant(api):
    client, _paths, _wallet = api
    _login(client, tenant=TENANT_A)
    response = client.post(
        f"/api/wallet/budgets/{TENANT_B}/approval-requests",
        json={"policy": {"daily_limit_units": 1, "monthly_limit_units": 2},
              "reason": "cross tenant", "idempotency_key": "cross"},
    )
    assert response.status_code == 403
    assert response.json["code"] == "tenant_scope_denied"


def test_platform_approval_requires_explicit_confirmation_and_exact_digest(api):
    client, _paths, wallet = api
    created = _request(client)
    assert created.status_code == 201
    request_id, digest = created.json["request_id"], created.json["action_sha256"]

    denied = _platform_decide(client, TENANT_A, request_id, digest, confirmed=False)
    assert denied.status_code == 400

    tampered = _platform_decide(client, TENANT_A, request_id, "f" * 64)
    assert tampered.status_code == 409

    approved = _platform_decide(client, TENANT_A, request_id, digest)
    assert approved.status_code == 200
    assert approved.json["request"]["status"] == "approved"
    assert approved.json["execution_performed"] is False

    executed = _platform_execute(client, TENANT_A, request_id, digest)
    assert executed.status_code == 200
    assert executed.json["execution_status"] == "completed"
    policy = get_tenant_budget_policy(wallet, TENANT_A, default_daily=0, default_monthly=0)
    assert policy["daily_limit_units"] == 500
    assert policy["monthly_limit_units"] == 5000
    assert policy["unlimited_enabled"] is False

    replay = _platform_execute(client, TENANT_A, request_id, digest)
    assert replay.status_code == 409


def test_unlimited_requires_explicit_expiry_and_platform_approval(api):
    client, _paths, wallet = api
    expiry = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    created = _request(
        client,
        policy={
            "daily_limit_units": 0, "monthly_limit_units": 0,
            "unlimited_enabled": True, "unlimited_expires_at": expiry,
        },
        key="unlimited-approval",
    )
    assert created.status_code == 201
    request_id, digest = created.json["request_id"], created.json["action_sha256"]
    approved = _platform_decide(client, TENANT_A, request_id, digest)
    assert approved.status_code == 200
    executed = _platform_execute(client, TENANT_A, request_id, digest)
    assert executed.status_code == 200
    policy = get_tenant_budget_policy(wallet, TENANT_A, default_daily=0, default_monthly=0)
    assert policy["unlimited_valid"] is True
    assert policy["unlimited_approved_by"] == "platform-admin-1"


def test_unlimited_request_without_expiry_is_rejected(api):
    client, _paths, _wallet = api
    response = _request(
        client,
        policy={"daily_limit_units": 0, "monthly_limit_units": 0, "unlimited_enabled": True},
    )
    assert response.status_code == 400


def test_tenant_admin_cannot_access_platform_review_queue(api):
    client, _paths, _wallet = api
    _login(client, tenant=TENANT_A, role="admin")
    response = client.get(f"/api/platform/approval-center/tenants/{TENANT_A}/requests")
    assert response.status_code == 403


def test_platform_rejects_unknown_tenant_and_cross_tenant_approval_id(api):
    client, _paths, _wallet = api
    created = _request(client, key="tenant-a-only")
    request_id, digest = created.json["request_id"], created.json["action_sha256"]
    missing = _platform_decide(client, "c" * 32, request_id, digest)
    assert missing.status_code == 404
    cross_tenant = _platform_decide(client, TENANT_B, request_id, digest)
    assert cross_tenant.status_code == 404


def test_rejected_request_cannot_be_executed(api):
    client, _paths, _wallet = api
    created = _request(client, key="reject-me")
    request_id, digest = created.json["request_id"], created.json["action_sha256"]
    rejected = _platform_decide(client, TENANT_A, request_id, digest, decision="reject")
    assert rejected.status_code == 200
    execution = _platform_execute(client, TENANT_A, request_id, digest)
    assert execution.status_code == 409


def test_policy_application_is_idempotent_by_approval_reference(api):
    _client, _paths, wallet = api
    kwargs = dict(
        daily_limit_units=700, monthly_limit_units=7000,
        actor_user_id="platform-admin-1", reason="approved change",
        approval_ref="approval-once-001",
    )
    first = set_tenant_budget_policy(wallet, TENANT_A, **kwargs)
    second = set_tenant_budget_policy(wallet, TENANT_A, **kwargs)
    assert first == second
    assert first["version"] == 1
    with pytest.raises(ValueError, match="already applied"):
        set_tenant_budget_policy(
            wallet, TENANT_A, daily_limit_units=701, monthly_limit_units=7000,
            actor_user_id="platform-admin-1", reason="changed payload",
            approval_ref="approval-once-001",
        )
