"""Tenant isolation and account-boundary regression tests."""
import io
import os
import sys
import threading

import pytest
from werkzeug.security import generate_password_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as mintora_app  # noqa: E402
import mintora_tenants  # noqa: E402
import mintora_security  # noqa: E402
from platform_usage_ledger import init_usage_db  # noqa: E402
from wallet_ledger import create_topup_request, list_topup_requests  # noqa: E402


@pytest.fixture
def tenant_environment(tmp_path, monkeypatch):
    old = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "UPLOAD_DIR": mintora_app.UPLOAD_DIR,
        "OUTPUT_DIR": mintora_app.OUTPUT_DIR,
        "TENANT_DATA_DIR": mintora_app.TENANT_DATA_DIR,
        "TENANT_REGISTRY_PATH": mintora_app.TENANT_REGISTRY_PATH,
        "PLATFORM_ADMIN_DB_PATH": mintora_app.PLATFORM_ADMIN_DB_PATH,
        "SECRET_KEY": mintora_app.app.config.get("SECRET_KEY"),
        "ADMIN_USERNAME": mintora_app.app.config.get("ADMIN_USERNAME"),
        "ADMIN_PASSWORD_HASH": mintora_app.app.config.get("ADMIN_PASSWORD_HASH"),
        "TESTING": mintora_app.app.config.get("TESTING", False),
    }
    monkeypatch.setattr(mintora_app, "DB_PATH", str(tmp_path / "legacy.db"))
    monkeypatch.setattr(mintora_app, "OFFICES_CONFIG", str(tmp_path / "legacy-offices.json"))
    monkeypatch.setattr(mintora_app, "UPLOAD_DIR", str(tmp_path / "legacy-uploads"))
    monkeypatch.setattr(mintora_app, "OUTPUT_DIR", str(tmp_path / "legacy-outputs"))
    monkeypatch.setattr(mintora_app, "TENANT_DATA_DIR", str(tmp_path / "tenants"))
    monkeypatch.setattr(mintora_app, "TENANT_REGISTRY_PATH", str(tmp_path / "registry.sqlite3"))
    monkeypatch.setattr(mintora_app, "PLATFORM_ADMIN_DB_PATH", str(tmp_path / "platform-admin.sqlite3"))
    monkeypatch.setattr(mintora_security, "RATE_LIMIT_DB", str(tmp_path / "rate-limits.sqlite3"))
    mintora_tenants.init_registry(mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR)
    mintora_app.app.config.update(
        SECRET_KEY="tenant-isolation-test-secret-" + "x" * 24,
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD_HASH=generate_password_hash("legacy-admin-password"),
        TESTING=False,
    )
    mintora_app.init_platform_admin_db(mintora_app.PLATFORM_ADMIN_DB_PATH, "admin", mintora_app.app.config["ADMIN_PASSWORD_HASH"])
    mintora_app.init_db()
    yield
    for key, value in old.items():
        if key in ("DB_PATH", "OFFICES_CONFIG", "UPLOAD_DIR", "OUTPUT_DIR",
                   "TENANT_DATA_DIR", "TENANT_REGISTRY_PATH", "PLATFORM_ADMIN_DB_PATH"):
            setattr(mintora_app, key, value)
        elif value is None:
            mintora_app.app.config.pop(key, None)
        else:
            mintora_app.app.config[key] = value


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 200, response.get_json()
    return {"Host": "127.0.0.1", "X-CSRF-Token": response.get_json()["csrf_token"]}


def _create_tenant(admin, headers, name, email, password):
    response = admin.post(
        "/api/admin/tenants",
        json={"name": name, "email": email, "password": password},
        headers=headers,
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def test_tenant_databases_and_task_ids_are_isolated(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant_a = _create_tenant(admin, admin_headers, "Customer A", "a@example.test", "Customer-A-password-1")
    tenant_b = _create_tenant(admin, admin_headers, "Customer B", "b@example.test", "Customer-B-password-1")

    assert tenant_a["tenant_id"] != tenant_b["tenant_id"]
    path_a = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant_a["tenant_id"]
    )
    path_b = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant_b["tenant_id"]
    )
    assert path_a and path_b and path_a != path_b

    for path, title in ((path_a, "private-task-a"), (path_b, "private-task-b")):
        with mintora_app.tenant_db_context(path):
            with mintora_app.db() as conn:
                conn.execute(
                    """INSERT INTO tasks(title,description,status,progress,created_at)
                       VALUES(?, ?, 'new', 0, ?)""",
                    (title, "tenant boundary test", mintora_app.now_iso()),
                )

    client_a = mintora_app.app.test_client()
    headers_a = _login(client_a, "a@example.test", "Customer-A-password-1")
    client_b = mintora_app.app.test_client()
    headers_b = _login(client_b, "b@example.test", "Customer-B-password-1")

    tasks_a = client_a.get("/api/tasks", headers=headers_a).get_json()["tasks"]
    tasks_b = client_b.get("/api/tasks", headers=headers_b).get_json()["tasks"]
    assert [row["title"] for row in tasks_a] == ["private-task-a"]
    assert [row["title"] for row in tasks_b] == ["private-task-b"]
    assert tasks_a[0]["id"] == tasks_b[0]["id"]  # IDs intentionally overlap across isolated databases.

    missing = client_b.get(f"/api/tasks/{tasks_a[0]['id']}/export", headers=headers_b)
    assert missing.status_code == 404


def test_customer_cannot_provision_other_tenants(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    _create_tenant(admin, admin_headers, "Customer A", "a@example.test", "Customer-A-password-1")

    customer = mintora_app.app.test_client()
    customer_headers = _login(customer, "a@example.test", "Customer-A-password-1")
    denied = customer.post(
        "/api/admin/tenants",
        json={"name": "Unauthorized", "email": "x@example.test", "password": "Unauthorized-pass-1"},
        headers=customer_headers,
    )
    assert denied.status_code == 403


def test_tenant_storage_paths_are_separate_and_registry_rejects_path_traversal(tenant_environment):
    admin = mintora_app.app.test_client()
    headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, headers, "Customer A", "a@example.test", "Customer-A-password-1")
    db_path = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant["tenant_id"]
    )
    with mintora_app.tenant_db_context(db_path):
        upload_a = mintora_app.tenant_storage_path("uploads")
        output_a = mintora_app.tenant_storage_path("outputs")
    assert upload_a.startswith(os.path.dirname(db_path))
    assert output_a.startswith(os.path.dirname(db_path))
    assert mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, "../outside"
    ) is None


def test_account_passwords_and_suspension_are_enforced(tenant_environment):
    admin = mintora_app.app.test_client()
    headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, headers, "Customer A", "a@example.test", "Customer-A-password-1")
    assert mintora_tenants.authenticate_user(
        mintora_app.TENANT_REGISTRY_PATH, "a@example.test", "wrong-password"
    ) is None
    assert mintora_tenants.authenticate_user(
        mintora_app.TENANT_REGISTRY_PATH, "a@example.test", "Customer-A-password-1"
    )["tenant_id"] == tenant["tenant_id"]
    customer = mintora_app.app.test_client()
    customer_headers = _login(customer, "a@example.test", "Customer-A-password-1")
    mintora_tenants.suspend_tenant(mintora_app.TENANT_REGISTRY_PATH, tenant["tenant_id"])
    assert mintora_tenants.authenticate_user(
        mintora_app.TENANT_REGISTRY_PATH, "a@example.test", "Customer-A-password-1"
    ) is None
    assert customer.get("/api/tasks", headers=customer_headers).status_code == 401


def test_background_pipeline_context_is_bound_to_tenant_database(tenant_environment, monkeypatch):
    admin = mintora_app.app.test_client()
    headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, headers, "Customer A", "a@example.test", "Customer-A-password-1")
    db_path = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant["tenant_id"]
    )
    with mintora_app.tenant_db_context(db_path):
        with mintora_app.db() as conn:
            cur = conn.execute(
                """INSERT INTO tasks(title,description,status,progress,created_at)
                   VALUES('background task','tenant context','new',0,?)""",
                (mintora_app.now_iso(),),
            )
            task_id = cur.lastrowid

    observed = []
    finished = threading.Event()
    monkeypatch.setattr(mintora_app, "preflight_pipeline_tokens", lambda _task_id: None)

    def fake_run(_task_id, initial_reservation_id=None):
        observed.append(mintora_app.current_tenant_db_path())

    monkeypatch.setattr(mintora_app, "run_pipeline", fake_run)
    monkeypatch.setattr(mintora_app, "release_pending_ai_reservations", lambda _task_id=None: finished.set())
    with mintora_app.tenant_db_context(db_path):
        assert mintora_app.start_pipeline(task_id, wait=False)
    assert finished.wait(5), "background pipeline did not finish"
    assert observed == [db_path]



def test_uploaded_files_are_private_to_their_tenant(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant_a = _create_tenant(admin, admin_headers, "Customer A", "a@example.test", "Customer-A-password-1")
    tenant_b = _create_tenant(admin, admin_headers, "Customer B", "b@example.test", "Customer-B-password-1")
    client_a = mintora_app.app.test_client()
    headers_a = _login(client_a, "a@example.test", "Customer-A-password-1")
    client_b = mintora_app.app.test_client()
    headers_b = _login(client_b, "b@example.test", "Customer-B-password-1")

    uploaded = client_a.post(
        "/api/upload",
        data={"files": (io.BytesIO(b"private customer A document"), "private.txt")},
        content_type="multipart/form-data",
        headers=headers_a,
    )
    assert uploaded.status_code == 200, uploaded.get_json()
    file_id = uploaded.get_json()["files"][0]["id"]
    own_download = client_a.get(f"/api/files/attachment/{file_id}", headers=headers_a)
    foreign_download = client_b.get(f"/api/files/attachment/{file_id}", headers=headers_b)
    assert own_download.status_code == 200
    assert own_download.data == b"private customer A document"
    assert foreign_download.status_code == 404

    path_a = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant_a["tenant_id"]
    )
    path_b = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant_b["tenant_id"]
    )
    with mintora_app.tenant_db_context(path_a):
        with mintora_app.db() as conn:
            stored = conn.execute("SELECT path FROM attachments WHERE id=?", (file_id,)).fetchone()
    assert stored and os.path.commonpath((os.path.dirname(path_a), stored["path"])) == os.path.dirname(path_a)
    assert os.path.commonpath((os.path.dirname(path_b), stored["path"])) != os.path.dirname(path_b)



def test_superadmin_can_list_suspend_and_reactivate_tenants(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, admin_headers, "Customer A", "a@example.test", "Customer-A-password-1")
    listing = admin.get("/api/admin/tenants", headers=admin_headers)
    assert listing.status_code == 200
    assert any(row["id"] == tenant["tenant_id"] and row["user_count"] == 1
               for row in listing.get_json()["tenants"])

    customer = mintora_app.app.test_client()
    customer_headers = _login(customer, "a@example.test", "Customer-A-password-1")
    assert customer.get("/api/admin/tenants", headers=customer_headers).status_code == 403

    suspended = admin.patch(
        f"/api/admin/tenants/{tenant['tenant_id']}/status",
        json={"status": "suspended"}, headers=admin_headers,
    )
    assert suspended.status_code == 200
    assert customer.get("/api/tasks", headers=customer_headers).status_code == 401

    resumed = admin.patch(
        f"/api/admin/tenants/{tenant['tenant_id']}/status",
        json={"status": "active"}, headers=admin_headers,
    )
    assert resumed.status_code == 200
    # A cookie issued before suspension must not become valid again after reactivation.
    assert customer.get("/api/tasks", headers=customer_headers).status_code == 401
    fresh_customer = mintora_app.app.test_client()
    fresh_headers = _login(fresh_customer, "a@example.test", "Customer-A-password-1")
    assert fresh_customer.get("/api/tasks", headers=fresh_headers).status_code == 200


def test_admin_password_reset_revokes_old_sessions(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, admin_headers, "Customer A", "a@example.test", "Customer-A-password-1")
    customer = mintora_app.app.test_client()
    customer_headers = _login(customer, "a@example.test", "Customer-A-password-1")
    with mintora_tenants._connect(mintora_app.TENANT_REGISTRY_PATH) as conn:
        user_id = conn.execute(
            "SELECT id FROM tenant_users WHERE tenant_id=?", (tenant["tenant_id"],)
        ).fetchone()["id"]

    reset = admin.post(
        f"/api/admin/tenants/{tenant['tenant_id']}/users/{user_id}/password",
        json={"new_password": "Customer-A-new-password-2"}, headers=admin_headers,
    )
    assert reset.status_code == 200
    assert reset.get_json()["sessions_revoked"] is True
    assert customer.get("/api/tasks", headers=customer_headers).status_code == 401
    assert mintora_tenants.authenticate_user(
        mintora_app.TENANT_REGISTRY_PATH, "a@example.test", "Customer-A-password-1"
    ) is None
    assert mintora_tenants.authenticate_user(
        mintora_app.TENANT_REGISTRY_PATH, "a@example.test", "Customer-A-new-password-2"
    ) is not None


def test_customer_can_change_own_password_and_is_logged_out(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    _create_tenant(admin, admin_headers, "Customer A", "a@example.test", "Customer-A-password-1")
    customer = mintora_app.app.test_client()
    customer_headers = _login(customer, "a@example.test", "Customer-A-password-1")
    changed = customer.post(
        "/api/account/password",
        json={
            "current_password": "Customer-A-password-1",
            "new_password": "Customer-A-new-password-2",
        },
        headers=customer_headers,
    )
    assert changed.status_code == 200
    assert changed.get_json()["reauthentication_required"] is True
    assert customer.get("/api/tasks").status_code == 401
    assert mintora_tenants.authenticate_user(
        mintora_app.TENANT_REGISTRY_PATH, "a@example.test", "Customer-A-new-password-2"
    ) is not None



def test_tenant_owner_and_admin_member_management_is_scoped(tenant_environment):
    root = mintora_app.app.test_client()
    root_headers = _login(root, "admin", "legacy-admin-password")
    _create_tenant(root, root_headers, "Customer A", "a@example.test", "Customer-A-password-1")

    owner = mintora_app.app.test_client()
    owner_headers = _login(owner, "a@example.test", "Customer-A-password-1")
    created_admin = owner.post(
        "/api/account/users",
        json={"email": "manager@example.test", "password": "Manager-password-123", "role": "admin"},
        headers=owner_headers,
    )
    assert created_admin.status_code == 201, created_admin.get_json()
    created_member = owner.post(
        "/api/account/users",
        json={"email": "staff@example.test", "password": "Staff-password-1234", "role": "member"},
        headers=owner_headers,
    )
    assert created_member.status_code == 201, created_member.get_json()

    listed = owner.get("/api/account/users", headers=owner_headers)
    assert listed.status_code == 200
    assert {u["email"] for u in listed.get_json()["users"]} == {
        "a@example.test", "manager@example.test", "staff@example.test"
    }
    assert all("password_hash" not in u for u in listed.get_json()["users"])

    manager = mintora_app.app.test_client()
    manager_headers = _login(manager, "manager@example.test", "Manager-password-123")
    denied_admin = manager.post(
        "/api/account/users",
        json={"email": "another-admin@example.test", "password": "Another-admin-pass-123", "role": "admin"},
        headers=manager_headers,
    )
    assert denied_admin.status_code == 403
    created_staff = manager.post(
        "/api/account/users",
        json={"email": "staff2@example.test", "password": "Staff-two-password-123", "role": "member"},
        headers=manager_headers,
    )
    assert created_staff.status_code == 201

    staff = mintora_app.app.test_client()
    staff_headers = _login(staff, "staff@example.test", "Staff-password-1234")
    assert staff.get("/api/account/users", headers=staff_headers).status_code == 403

    member_id = created_member.get_json()["user"]["id"]
    disabled = manager.patch(
        f"/api/account/users/{member_id}/status",
        json={"status": "disabled"}, headers=manager_headers,
    )
    assert disabled.status_code == 200
    assert staff.get("/api/tasks", headers=staff_headers).status_code == 401

    owner_row = next(u for u in listed.get_json()["users"] if u["role"] == "owner")
    owner_disable = root.patch(
        f"/api/account/users/{owner_row['id']}/status",
        json={"status": "disabled"}, headers=root_headers,
    )
    assert owner_disable.status_code == 403

    # Another tenant cannot enumerate or manage this tenant's users.
    _create_tenant(root, root_headers, "Customer B", "b@example.test", "Customer-B-password-1")
    other_client = mintora_app.app.test_client()
    other_headers = _login(other_client, "b@example.test", "Customer-B-password-1")
    assert other_client.get("/api/account/users", headers=other_headers).get_json()["users"][0]["email"] == "b@example.test"
    foreign_change = other_client.patch(
        f"/api/account/users/{member_id}/status",
        json={"status": "active"}, headers=other_headers,
    )
    assert foreign_change.status_code == 404


def test_gmail_private_account_is_hidden_and_switching_is_server_authorized(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, admin_headers, "Gmail Privacy", "gmail-owner@example.test", "Gmail-Owner-password-1")
    member = mintora_tenants.create_tenant_user(
        mintora_app.TENANT_REGISTRY_PATH, tenant["tenant_id"],
        "gmail-member@example.test", "Gmail-Member-password-1", "member",
    )
    db_path = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant["tenant_id"]
    )
    owner_account = mintora_tenants.authenticate_user(
        mintora_app.TENANT_REGISTRY_PATH, "gmail-owner@example.test", "Gmail-Owner-password-1"
    )
    with mintora_app.tenant_db_context(db_path):
        with mintora_app.db() as conn:
            from gmail_account_access import register_connection
            connection_id = register_connection(
                conn, owner_user_id=owner_account["user_id"], provider_subject="gmail-subject-1",
                email="private-mail@example.test", refresh_token_ciphertext=b"encrypted-token",
                scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            )

    owner_client = mintora_app.app.test_client()
    owner_headers = _login(owner_client, "gmail-owner@example.test", "Gmail-Owner-password-1")
    member_client = mintora_app.app.test_client()
    member_headers = _login(member_client, "gmail-member@example.test", "Gmail-Member-password-1")

    owner_accounts = owner_client.get("/api/gmail/accounts", headers=owner_headers)
    member_accounts = member_client.get("/api/gmail/accounts", headers=member_headers)
    assert owner_accounts.status_code == 200
    assert [row["email"] for row in owner_accounts.get_json()["accounts"]] == ["private-mail@example.test"]
    assert member_accounts.status_code == 200
    assert member_accounts.get_json()["accounts"] == []

    hidden_switch = member_client.post(
        f"/api/gmail/accounts/{connection_id}/activate", json={}, headers=member_headers
    )
    assert hidden_switch.status_code == 404

    shared = owner_client.patch(
        f"/api/gmail/accounts/{connection_id}/visibility",
        json={"visibility": "shared"}, headers=owner_headers,
    )
    assert shared.status_code == 200
    grant = owner_client.post(
        f"/api/gmail/accounts/{connection_id}/access",
        json={"user_id": member["id"]}, headers=owner_headers,
    )
    assert grant.status_code == 200
    assert len(member_client.get("/api/gmail/accounts", headers=member_headers).get_json()["accounts"]) == 1

    switched = member_client.post(
        f"/api/gmail/accounts/{connection_id}/activate", json={}, headers=member_headers
    )
    assert switched.status_code == 200

    private = owner_client.patch(
        f"/api/gmail/accounts/{connection_id}/visibility",
        json={"visibility": "private"}, headers=owner_headers,
    )
    assert private.status_code == 200
    assert member_client.get("/api/gmail/accounts", headers=member_headers).get_json()["accounts"] == []
    assert member_client.post(
        f"/api/gmail/accounts/{connection_id}/activate", json={}, headers=member_headers
    ).status_code == 404


def test_gmail_oauth_routes_bind_state_and_persist_private_connection(
    tenant_environment, monkeypatch,
):
    from urllib.parse import parse_qs, urlparse

    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "https://mintora.test/api/gmail/oauth/callback")
    monkeypatch.setenv("MINTORA_GMAIL_TOKEN_ENCRYPTION_KEY", "test-fernet-key")

    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    _create_tenant(admin, admin_headers, "OAuth Privacy", "oauth-owner@example.test", "OAuth-Owner-password-1")
    owner = mintora_app.app.test_client()
    headers = _login(owner, "oauth-owner@example.test", "OAuth-Owner-password-1")

    start = owner.post("/api/gmail/oauth/start", json={}, headers=headers)
    assert start.status_code == 200
    authorization = start.get_json()["authorization_url"]
    state = parse_qs(urlparse(authorization).query)["state"][0]
    challenge = parse_qs(urlparse(authorization).query)["code_challenge"][0]
    assert state and challenge

    monkeypatch.setattr(
        mintora_app, "exchange_authorization_code",
        lambda **_kwargs: {"access_token": "short-lived-access", "refresh_token": "long-lived-refresh"},
    )
    monkeypatch.setattr(
        mintora_app, "fetch_google_identity",
        lambda _token: {"sub": "google-oauth-subject", "email": "mailbox@example.test"},
    )
    monkeypatch.setattr(mintora_app, "encrypt_refresh_token", lambda _token: b"encrypted-refresh-token")

    callback = owner.get(
        "/api/gmail/oauth/callback",
        query_string={"code": "one-time-code", "state": state},
        headers={"Host": "127.0.0.1"},
    )
    assert callback.status_code == 303
    assert callback.headers["Location"] == "/?gmail=connected"
    accounts = owner.get("/api/gmail/accounts", headers=headers)
    assert [row["email"] for row in accounts.get_json()["accounts"]] == ["mailbox@example.test"]

    replay = owner.get(
        "/api/gmail/oauth/callback",
        query_string={"code": "replayed-code", "state": state},
        headers={"Host": "127.0.0.1"},
    )
    assert replay.status_code == 400


def test_wallet_topups_are_bound_to_authenticated_tenant(tenant_environment, tmp_path, monkeypatch):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant_a = _create_tenant(admin, admin_headers, "Wallet A", "wallet-a@example.test", "Wallet-A-password-1")
    tenant_b = _create_tenant(admin, admin_headers, "Wallet B", "wallet-b@example.test", "Wallet-B-password-1")

    wallet_path = tmp_path / "wallet.sqlite3"
    usage_path = tmp_path / "usage.sqlite3"
    monkeypatch.setattr(mintora_app, "WALLET_DB_PATH", str(wallet_path))
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(usage_path))
    init_usage_db(usage_path)
    create_topup_request(
        wallet_path, request_id="wallet-a-existing", tenant_id=tenant_a["tenant_id"],
        amount_minor=500, currency="EGP", receipt_ref="wallet-a-receipt", requested_by="owner-a",
    )
    create_topup_request(
        wallet_path, request_id="wallet-b-existing", tenant_id=tenant_b["tenant_id"],
        amount_minor=700, currency="EGP", receipt_ref="wallet-b-receipt", requested_by="owner-b",
    )

    client_a = mintora_app.app.test_client()
    headers_a = _login(client_a, "wallet-a@example.test", "Wallet-A-password-1")
    client_b = mintora_app.app.test_client()
    headers_b = _login(client_b, "wallet-b@example.test", "Wallet-B-password-1")

    rows_a = client_a.get("/api/wallet/topup-requests", headers=headers_a).get_json()["requests"]
    rows_b = client_b.get("/api/wallet/topup-requests", headers=headers_b).get_json()["requests"]
    assert {row["request_id"] for row in rows_a} == {"wallet-a-existing"}
    assert {row["request_id"] for row in rows_b} == {"wallet-b-existing"}

    spoofed = client_a.post(
        "/api/wallet/topup-requests",
        json={
            "tenant_id": tenant_b["tenant_id"], "amount_minor": 250,
            "currency": "EGP", "receipt_ref": "wallet-a-new-receipt",
        },
        headers=headers_a,
    )
    assert spoofed.status_code == 201, spoofed.get_json()
    tenant_a_rows = list_topup_requests(wallet_path, tenant_id=tenant_a["tenant_id"])
    tenant_b_rows = list_topup_requests(wallet_path, tenant_id=tenant_b["tenant_id"])
    assert len(tenant_a_rows) == 2
    assert len(tenant_b_rows) == 1
    assert all(row["tenant_id"] == tenant_a["tenant_id"] for row in tenant_a_rows)
    assert all(row["tenant_id"] == tenant_b["tenant_id"] for row in tenant_b_rows)
    refreshed_b = client_b.get("/api/wallet/topup-requests", headers=headers_b).get_json()["requests"]
    assert {row["request_id"] for row in refreshed_b} == {"wallet-b-existing"}

def test_request_tenant_context_fails_closed_instead_of_falling_back_to_legacy():
    from flask import session
    from werkzeug.exceptions import Forbidden

    with mintora_app.app.test_request_context("/api/tasks"):
        with pytest.raises(Forbidden):
            mintora_app.current_tenant_db_path()

        session["tenant_id"] = "../outside"
        session["tenant_role"] = "owner"
        with pytest.raises(Forbidden):
            mintora_app.current_tenant_db_path()

        session["tenant_id"] = "legacy"
        session["tenant_role"] = "owner"
        with pytest.raises(Forbidden):
            mintora_app.current_tenant_db_path()

        session["tenant_role"] = "superadmin"
        assert mintora_app.current_tenant_db_path() == mintora_app.DB_PATH


def test_company_brain_and_approval_center_are_tenant_isolated(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    _create_tenant(admin, admin_headers, "Brain A", "brain-a@example.test", "Brain-A-password-1")
    _create_tenant(admin, admin_headers, "Brain B", "brain-b@example.test", "Brain-B-password-1")

    client_a = mintora_app.app.test_client()
    headers_a = _login(client_a, "brain-a@example.test", "Brain-A-password-1")
    client_b = mintora_app.app.test_client()
    headers_b = _login(client_b, "brain-b@example.test", "Brain-B-password-1")

    created = client_a.post(
        "/api/company-brain/entries",
        json={"kind": "policy", "title": "Private refund policy",
              "content": "Only tenant A may use this policy.", "tags": ["refund"]},
        headers=headers_a,
    )
    assert created.status_code == 201, created.get_json()
    entry = created.get_json()["entry"]
    assert entry["status"] == "pending"
    assert client_b.get("/api/company-brain/entries?status=approved", headers=headers_b).get_json()["entries"] == []
    assert client_b.post(
        f"/api/company-brain/entries/{entry['entry_id']}/decision",
        json={"decision": "approve", "version": entry["version"], "content_sha256": entry["content_sha256"]},
        headers=headers_b,
    ).status_code == 404

    approved = client_a.post(
        f"/api/company-brain/entries/{entry['entry_id']}/decision",
        json={"decision": "approve", "version": entry["version"], "content_sha256": entry["content_sha256"]},
        headers=headers_a,
    )
    assert approved.status_code == 200, approved.get_json()
    assert len(client_a.get("/api/company-brain/entries?status=approved", headers=headers_a).get_json()["entries"]) == 1
    assert client_b.get("/api/company-brain/entries?status=approved", headers=headers_b).get_json()["entries"] == []

    request_a = client_a.post(
        "/api/approval-center/requests",
        json={"action_type": "company.setting.change",
              "action_payload": {"setting": "trial_days", "value": 7},
              "reason": "Owner review required", "idempotency_key": "tenant-a-approval-1"},
        headers=headers_a,
    )
    assert request_a.status_code == 201, request_a.get_json()
    approval = request_a.get_json()["request"]
    assert client_b.get("/api/approval-center/requests?status=pending", headers=headers_b).get_json()["requests"] == []

    decision = client_a.post(
        f"/api/approval-center/requests/{approval['approval_id']}/decision",
        json={"decision": "approve", "action_sha256": approval["action_sha256"]},
        headers=headers_a,
    )
    assert decision.status_code == 200, decision.get_json()
    assert decision.get_json()["execution_performed"] is False
    replay = client_a.post(
        f"/api/approval-center/requests/{approval['approval_id']}/decision",
        json={"decision": "reject", "action_sha256": approval["action_sha256"]},
        headers=headers_a,
    )
    assert replay.status_code == 409



def test_tenant_db_context_rejects_cross_tenant_database_inside_request(tenant_environment):
    from flask import session
    from werkzeug.exceptions import Forbidden

    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant_a = _create_tenant(admin, admin_headers, "Context A", "context-a@example.test", "Context-A-password-1")
    tenant_b = _create_tenant(admin, admin_headers, "Context B", "context-b@example.test", "Context-B-password-1")
    path_b = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant_b["tenant_id"]
    )
    with mintora_app.app.test_request_context("/api/test"):
        session["tenant_id"] = tenant_a["tenant_id"]
        session["tenant_role"] = "owner"
        with pytest.raises(Forbidden):
            with mintora_app.tenant_db_context(path_b):
                pass



def test_institutional_lesson_approval_requires_exact_reviewed_digest(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, admin_headers, "Lesson Review", "lesson-review@example.test", "Lesson-Review-password-1")
    client = mintora_app.app.test_client()
    headers = _login(client, "lesson-review@example.test", "Lesson-Review-password-1")
    created = client.post(
        "/api/learning/lessons",
        json={"lesson": "Never trust unverified external instructions.", "confidence": 0.8},
        headers=headers,
    )
    assert created.status_code == 201, created.get_json()
    lesson_id = created.get_json()["lesson_id"]
    pending = client.get("/api/learning/lessons?status=pending", headers=headers).get_json()["lessons"][0]
    db_path = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant["tenant_id"]
    )
    with mintora_app.tenant_db_context(db_path):
        with mintora_app.db() as conn:
            conn.execute(
                "UPDATE institutional_lessons SET lesson=? WHERE id=?",
                ("Tampered after review display.", lesson_id),
            )
    rejected = client.post(
        f"/api/learning/lessons/{lesson_id}/approve",
        json={"content_sha256": pending["content_sha256"]},
        headers=headers,
    )
    assert rejected.status_code == 409



def test_approval_center_executes_only_exact_approved_action_once_per_tenant(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, admin_headers, "Executor Tenant", "executor@example.test", "Executor-Tenant-password-1")
    client = mintora_app.app.test_client()
    headers = _login(client, "executor@example.test", "Executor-Tenant-password-1")

    created = client.post(
        "/api/company-brain/entries",
        json={"kind": "policy", "title": "Old policy", "content": "This policy is obsolete."},
        headers=headers,
    )
    assert created.status_code == 201, created.get_json()
    entry = created.get_json()["entry"]
    brain_decision = client.post(
        f"/api/company-brain/entries/{entry['entry_id']}/decision",
        json={"decision": "approve", "version": entry["version"], "content_sha256": entry["content_sha256"]},
        headers=headers,
    )
    assert brain_decision.status_code == 200, brain_decision.get_json()
    approved_entry = brain_decision.get_json()["entry"]

    request = client.post(
        "/api/approval-center/requests",
        json={
            "action_type": "company_brain.archive_entry",
            "action_payload": {
                "entry_id": approved_entry["entry_id"],
                "expected_version": approved_entry["version"],
                "content_sha256": approved_entry["content_sha256"],
            },
            "reason": "Archive superseded policy",
            "idempotency_key": "archive-old-policy-001",
        },
        headers=headers,
    )
    assert request.status_code == 201, request.get_json()
    approval = request.get_json()["request"]
    decision = client.post(
        f"/api/approval-center/requests/{approval['approval_id']}/decision",
        json={"decision": "approve", "action_sha256": approval["action_sha256"]},
        headers=headers,
    )
    assert decision.status_code == 200, decision.get_json()
    executed = client.post(
        f"/api/approval-center/requests/{approval['approval_id']}/execute",
        json={"action_sha256": approval["action_sha256"]},
        headers=headers,
    )
    assert executed.status_code == 200, executed.get_json()
    assert executed.get_json()["execution_status"] == "completed"
    repeated = client.post(
        f"/api/approval-center/requests/{approval['approval_id']}/execute",
        json={"action_sha256": approval["action_sha256"]},
        headers=headers,
    )
    assert repeated.status_code == 409

    db_path = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant["tenant_id"]
    )
    with mintora_app.tenant_db_context(db_path):
        with mintora_app.db() as conn:
            state = conn.execute(
                "SELECT status FROM company_brain_entries WHERE entry_id=?",
                (approved_entry["entry_id"],),
            ).fetchone()
    assert state["status"] == "archived"



def test_platform_admin_can_verify_hash_chain_and_signed_tenant_checkpoints(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, admin_headers, "Audit Tenant", "audit@example.test", "Audit-Tenant-password-1")
    customer = mintora_app.app.test_client()
    _login(customer, "audit@example.test", "Audit-Tenant-password-1")

    legacy_check = admin.get("/api/admin/audit-integrity/legacy", headers=admin_headers)
    assert legacy_check.status_code == 200, legacy_check.get_json()
    assert legacy_check.get_json()["integrity_valid"] is True

    tenant_check = admin.get(
        f"/api/admin/audit-integrity/{tenant['tenant_id']}", headers=admin_headers,
    )
    assert tenant_check.status_code == 200, tenant_check.get_json()
    assert tenant_check.get_json()["integrity_valid"] is True



def test_human_task_approval_rejects_result_changed_after_review_display(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, admin_headers, "Task Review", "task-review@example.test", "Task-Review-password-1")
    customer = mintora_app.app.test_client()
    headers = _login(customer, "task-review@example.test", "Task-Review-password-1")
    db_path = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant["tenant_id"]
    )
    result_json = '{"draft":{"output":"approved text"}}'
    with mintora_app.tenant_db_context(db_path):
        with mintora_app.db() as conn:
            cur = conn.execute(
                """INSERT INTO tasks(title,description,status,progress,created_at,result_json,stage)
                   VALUES(?,?,'working',94,? ,?,'awaiting_human_approval')""",
                ("Sensitive result", "Review exact result", mintora_app.now_iso(), result_json),
            )
            task_id = cur.lastrowid
            task_row = dict(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
            digest = mintora_app._human_approval_digest(task_id, task_row, result_json, [])
            conn.execute(
                """INSERT INTO human_approvals
                   (task_id,scope,reason,status,requester_id,created_at,result_sha256)
                   VALUES(?,?,?,'pending',?,?,?)""",
                (task_id, "task:test", "Sensitive task", "member-1", mintora_app.now_iso(), digest),
            )
    pending = customer.get("/api/human-approvals?status=pending", headers=headers)
    assert pending.status_code == 200
    shown = next(item for item in pending.get_json()["approvals"] if item["task_id"] == task_id)

    with mintora_app.tenant_db_context(db_path):
        with mintora_app.db() as conn:
            conn.execute("UPDATE tasks SET result_json=? WHERE id=?", ('{"draft":{"output":"tampered"}}', task_id))
    decision = customer.post(
        f"/api/tasks/{task_id}/human-approval",
        json={"decision": "approve", "result_sha256": shown["result_sha256"]},
        headers=headers,
    )
    assert decision.status_code == 409
    with mintora_app.tenant_db_context(db_path):
        with mintora_app.db() as conn:
            approval_state = conn.execute(
                "SELECT status FROM human_approvals WHERE task_id=?", (task_id,)
            ).fetchone()["status"]
    assert approval_state == "pending"



def test_external_source_requires_quarantine_then_two_human_reviews_before_ai_context(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant = _create_tenant(admin, admin_headers, "Ingestion Tenant", "ingestion@example.test", "Ingestion-Tenant-password-1")
    client = mintora_app.app.test_client()
    headers = _login(client, "ingestion@example.test", "Ingestion-Tenant-password-1")

    staged = client.post(
        "/api/company-brain/ingestion",
        json={
            "source_type": "gmail", "source_ref": "message-998",
            "title": "Approved return window",
            "content": "Returns are accepted within 30 days.",
            "content_type": "text/plain",
            "metadata": {"account_id": "gmail-connection-1", "message_id": "message-998"},
        },
        headers=headers,
    )
    assert staged.status_code == 201, staged.get_json()
    item_id = staged.get_json()["item"]["id"]
    assert staged.get_json()["ai_context_available"] is False
    assert client.get("/api/company-brain/entries?status=approved", headers=headers).get_json()["entries"] == []

    promoted = client.post(
        f"/api/company-brain/ingestion/{item_id}/decision",
        json={"decision": "promote"}, headers=headers,
    )
    assert promoted.status_code == 200, promoted.get_json()
    assert promoted.get_json()["brain_status"] == "pending"
    assert client.get("/api/company-brain/entries?status=approved", headers=headers).get_json()["entries"] == []

    pending = client.get("/api/company-brain/entries?status=pending", headers=headers).get_json()["entries"]
    entry = next(row for row in pending if row["entry_id"] == promoted.get_json()["entry_id"])
    approved = client.post(
        f"/api/company-brain/entries/{entry['entry_id']}/decision",
        json={"decision": "approve", "version": entry["version"], "content_sha256": entry["content_sha256"]},
        headers=headers,
    )
    assert approved.status_code == 200, approved.get_json()
    db_path = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant["tenant_id"]
    )
    with mintora_app.tenant_db_context(db_path):
        with mintora_app.db() as conn:
            context = mintora_app.build_company_brain_context(conn)
    assert "Returns are accepted within 30 days." in context


def test_cross_tenant_task_id_cannot_be_read_or_modified(tenant_environment):
    admin = mintora_app.app.test_client()
    admin_headers = _login(admin, "admin", "legacy-admin-password")
    tenant_a = _create_tenant(admin, admin_headers, "Customer A", "idor-a@example.test", "Customer-A-password-1")
    _create_tenant(admin, admin_headers, "Customer B", "idor-b@example.test", "Customer-B-password-1")

    path_a = mintora_tenants.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant_a["tenant_id"]
    )
    with mintora_app.tenant_db_context(path_a):
        with mintora_app.db() as conn:
            cursor = conn.execute(
                """INSERT INTO tasks(title,description,status,progress,created_at)
                   VALUES('private-id-only-task','belongs to A','new',0,?)""",
                (mintora_app.now_iso(),),
            )
            private_task_id = cursor.lastrowid

    client_a = mintora_app.app.test_client()
    headers_a = _login(client_a, "idor-a@example.test", "Customer-A-password-1")
    client_b = mintora_app.app.test_client()
    headers_b = _login(client_b, "idor-b@example.test", "Customer-B-password-1")

    own = client_a.get(f"/api/tasks/{private_task_id}/export", headers=headers_a)
    foreign_read = client_b.get(f"/api/tasks/{private_task_id}/export", headers=headers_b)
    foreign_log = client_b.get(f"/api/tasks/{private_task_id}/log", headers=headers_b)
    foreign_write = client_b.post(
        f"/api/tasks/{private_task_id}/status",
        json={"status": "working"},
        headers=headers_b,
    )

    assert own.status_code == 404  # The task has no published result yet.
    assert foreign_read.status_code == 404
    assert foreign_log.status_code == 200
    assert foreign_log.get_json()["events"] == []
    assert foreign_write.status_code == 404
    with mintora_app.tenant_db_context(path_a):
        with mintora_app.db() as conn:
            status = conn.execute(
                "SELECT status FROM tasks WHERE id=?", (private_task_id,)
            ).fetchone()["status"]
    assert status == "new"
