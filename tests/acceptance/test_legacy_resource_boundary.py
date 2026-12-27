"""Prove all ten legacy office.db resource families remain default-denied.

The application is imported in a child process with an explicitly confirmed,
disposable sandbox root. No source-tree, production, or user database is opened.
"""
import json
import subprocess
import sys
from pathlib import Path


_CHILD = r'''
import json
import os
import sqlite3
import sys

root = sys.argv[1]
os.environ["MINTORA_ENV"] = "test"
os.environ["MINTORA_SANDBOX_MODE"] = "1"
os.environ["MINTORA_SANDBOX_CONFIRM"] = "I_ACCEPT_EPHEMERAL_TEST_DATA"
os.environ["MINTORA_SANDBOX_ROOT"] = root
os.environ["MINTORA_RBAC_DB_PATH"] = os.path.join(root, "rbac.sqlite3")
os.environ.pop("MINTORA_TEST_ALLOW_LEGACY_API", None)

import app as mintora_app
assert os.path.commonpath((os.path.realpath(root), os.path.realpath(mintora_app.RBAC_DB_PATH))) == os.path.realpath(root)
assert os.path.commonpath((os.path.realpath(root), os.path.realpath(mintora_app.PLATFORM_ADMIN_DB_PATH))) == os.path.realpath(root)
import mintora_auth_v2 as auth
import mintora_rbac as rbac
from platform_admin_store import bootstrap_platform_admin

password = "Legacy-Boundary-Acceptance-2026!"
root_email = "platform-boundary@acceptance.test"
bootstrap_platform_admin(mintora_app.PLATFORM_ADMIN_DB_PATH, root_email, password)
with mintora_app.app.app_context():
    auth._sync_platform_admin_identity()

with mintora_app.app.app_context():
    org_id = auth._resolve_or_create_org("Legacy Boundary Acceptance Org")
location_id = rbac.create_location(
    mintora_app.RBAC_DB_PATH, org_id, "Boundary Branch", "boundary-branch"
)
department_a = rbac.create_department(
    mintora_app.RBAC_DB_PATH, org_id, location_id, "Boundary Department A", "boundary-a"
)
department_b = rbac.create_department(
    mintora_app.RBAC_DB_PATH, org_id, location_id, "Boundary Department B", "boundary-b"
)

principals = [
    ("organization_admin", "org-boundary@acceptance.test", "organization_admin", None, None),
    ("location_manager", "manager-boundary@acceptance.test", "location_manager", location_id, None),
    ("worker", "worker-boundary@acceptance.test", "client_worker", location_id, department_a),
    ("client", "client-boundary@acceptance.test", "client_worker", location_id, department_b),
]
for label, email, role, loc, dept in principals:
    user_id = rbac.create_pending_user(
        mintora_app.RBAC_DB_PATH, email, label, password,
        organization_id=org_id, location_id=loc, department_id=dept,
    )
    rbac.assign_role(
        mintora_app.RBAC_DB_PATH, user_id, role,
        organization_id=org_id, location_id=loc, department_id=dept,
    )
    with rbac.connect(mintora_app.RBAC_DB_PATH) as conn:
        conn.execute("UPDATE users SET status='active' WHERE id=?", (user_id,))

clients = []
for label, email in [(p[0], p[1]) for p in principals]:
    client = mintora_app.app.test_client()
    response = client.post("/api/v2/auth/login", json={
        "email": email, "password": password,
        "place_name": "Legacy Boundary Acceptance Org",
    })
    assert response.status_code == 200, (label, response.status_code, response.get_json())
    clients.append((label, client))

platform = mintora_app.app.test_client()
platform_login = platform.post("/api/v2/auth/login", json={
    "email": root_email, "password": password,
})
assert platform_login.status_code == 200, platform_login.get_json()
assert platform_login.get_json()["role"] == "super_admin"
clients.append(("platform_admin", platform))

requests = [
    ("offices", "GET", "/api/offices"),
    ("offices", "POST", "/api/offices"),
    # Legacy /api/offices returns embedded agent rows.
    ("agents", "GET", "/api/offices"),
    ("tasks", "GET", "/api/tasks"),
    ("tasks", "POST", "/api/tasks"),
    ("agent_runs", "POST", "/api/tasks/777/run"),
    ("task_log", "GET", "/api/tasks/777/log"),
    ("attachments", "POST", "/api/upload"),
    ("task_files", "GET", "/api/files"),
    ("hr_requests", "GET", "/api/hr/requests"),
    ("hr_requests", "POST", "/api/hr/requests/777/approve"),
    ("manager_reviews", "GET", "/api/manager/reviews"),
    ("manager_reviews", "POST", "/api/manager/reviews/777/confirm"),
    ("voice_profile", "GET", "/api/voice"),
    ("voice_profile", "POST", "/api/voice"),
]
observed = []
for principal, client in clients:
    for index, (resource, method, path) in enumerate(requests):
        request_id = f"rbac-boundary-{principal}-{index}"
        kwargs = {"headers": {"X-Request-ID": request_id}}
        if method == "POST":
            kwargs["json"] = {"synthetic_acceptance_probe": True}
        response = client.open(path, method=method, **kwargs)
        payload = response.get_json(silent=True) or {}
        assert response.status_code == 403, (principal, resource, response.status_code, payload)
        assert payload.get("code") == "rbac_api_boundary", (principal, resource, payload)
        observed.append((principal, resource, request_id))
with sqlite3.connect(mintora_app.PLATFORM_ADMIN_DB_PATH) as admin_conn:
    admin_conn.row_factory = sqlite3.Row
    admin_row = admin_conn.execute(
        "SELECT id,token_version FROM platform_admins WHERE username=?", (root_email,)
    ).fetchone()
stale_platform = mintora_app.app.test_client()
with stale_platform.session_transaction() as stale_session:
    stale_session["mintora_authenticated"] = True
    stale_session["tenant_id"] = "legacy"
    stale_session["tenant_role"] = "superadmin"
    stale_session["tenant_email"] = root_email
    stale_session["platform_admin_id"] = admin_row["id"]
    stale_session["platform_admin_token_version"] = admin_row["token_version"]
stale_request_id = "rbac-boundary-stale-platform-cookie"
stale_response = stale_platform.get(
    "/api/offices", headers={"X-Request-ID": stale_request_id}
)
stale_payload = stale_response.get_json(silent=True) or {}
assert stale_response.status_code == 403, stale_payload
assert stale_payload.get("code") == "legacy_rbac_migration_required", stale_payload
observed.append(("stale_platform_admin_cookie", "offices", stale_request_id))

with rbac.connect(mintora_app.RBAC_DB_PATH) as conn:
    rows = conn.execute(
        """SELECT actor_user_id,resource_id,request_id,outcome,details_json
           FROM audit_logs WHERE action='legacy_api_boundary_denied'
           ORDER BY id"""
    ).fetchall()
    assert len(rows) == len(observed), (len(rows), len(observed))
    assert {row["request_id"] for row in rows} == {item[2] for item in observed}
    assert {row["outcome"] for row in rows} == {"denied"}
    event_id = conn.execute(
        """SELECT id FROM audit_logs
           WHERE action='legacy_api_boundary_denied' ORDER BY id LIMIT 1"""
    ).fetchone()["id"]
    try:
        conn.execute("UPDATE audit_logs SET action='tampered' WHERE id=?", (event_id,))
    except sqlite3.IntegrityError as exc:
        assert "append-only" in str(exc)
    else:
        raise AssertionError("RBAC audit UPDATE unexpectedly succeeded")
    try:
        conn.execute("DELETE FROM audit_logs WHERE id=?", (event_id,))
    except sqlite3.IntegrityError as exc:
        assert "append-only" in str(exc)
    else:
        raise AssertionError("RBAC audit DELETE unexpectedly succeeded")

print(json.dumps({
    "sandbox_root": root,
    "principals_tested": [item[0] for item in clients],
    "resource_families_tested": [item[0] for item in requests],
    "denied_requests": len(observed),
    "append_only_audit_events": len(rows),
    "legacy_routes_opened": 0,
    "production_data_accessed": False,
    "stale_platform_admin_cookie_tested": True,
}))
'''


def test_all_ten_legacy_resource_families_stay_default_denied_with_audit(tmp_path):
    sandbox_root = tmp_path / "mintora-sandbox-rbac-boundary"
    repo_root = Path(__file__).resolve().parents[2]
    completed = subprocess.run(
        [sys.executable, "-c", _CHILD, str(sandbox_root)],
        cwd=repo_root,
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    assert completed.returncode == 0, (
        f"isolated boundary acceptance failed\nstdout:\n{completed.stdout}\n"
        f"stderr:\n{completed.stderr}"
    )
    summary = json.loads(completed.stdout.strip().splitlines()[-1])
    assert summary["principals_tested"] == [
        "organization_admin", "location_manager", "worker", "client", "platform_admin"
    ]
    assert set(summary["resource_families_tested"]) == {
        "offices", "agents", "tasks", "agent_runs", "task_log",
        "attachments", "task_files", "hr_requests", "manager_reviews", "voice_profile",
    }
    assert summary["denied_requests"] == 76
    assert summary["append_only_audit_events"] == 76
    assert summary["legacy_routes_opened"] == 0
    assert summary["production_data_accessed"] is False
    assert summary["stale_platform_admin_cookie_tested"] is True
