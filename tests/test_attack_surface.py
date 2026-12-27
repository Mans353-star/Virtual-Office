"""Regression coverage for authentication and CSRF on registered API routes."""
import os
import re
import sys
from pathlib import Path

import pytest
from werkzeug.routing import BuildError
from werkzeug.security import generate_password_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as mintora_app  # noqa: E402
import mintora_auth_v2  # noqa: E402
import mintora_security  # noqa: E402
from dcr_schema import initialize_dcr_test_database  # noqa: E402


_PUBLIC_API_PATHS = {
    "/api/auth/login", "/api/auth/session", "/api/auth/register", "/api/auth/logout",
    "/api/v2/auth/login", "/api/v2/auth/session", "/api/v2/auth/register",
    "/api/v2/auth/forgot-password", "/api/v2/auth/reset-password",
    "/api/v2/auth/logout",
}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_HOST_HEADERS = {"Host": "127.0.0.1"}


def _api_rules():
    return [
        rule
        for rule in mintora_app.app.url_map.iter_rules()
        if rule.rule.startswith("/api/") and rule.rule not in _PUBLIC_API_PATHS
    ]


def _rule_url(rule):
    if not rule.arguments:
        return rule.rule
    values = dict(rule.defaults or {})
    for name in rule.arguments:
        if name in values:
            continue
        converter = rule._converters[name]
        converter_name = type(converter).__name__.lower()
        if "int" in converter_name:
            values[name] = 1
        elif "float" in converter_name:
            values[name] = 1.0
        elif "uuid" in converter_name:
            values[name] = "00000000-0000-0000-0000-000000000001"
        elif "any" in converter_name:
            choices = getattr(converter, "items", ())
            values[name] = next(iter(choices), "test")
        else:
            values[name] = "test"
    try:
        adapter = mintora_app.app.url_map.bind("127.0.0.1")
        return adapter.build(rule.endpoint, values, force_external=False)
    except BuildError as exc:
        pytest.fail(f"Cannot build test URL for registered route {rule.rule}: {exc}")


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    original_rate_limit_db = mintora_security.RATE_LIMIT_DB
    mintora_security.RATE_LIMIT_DB = str(tmp_path / "rate-limits.sqlite3")
    original_paths = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "UPLOAD_DIR": mintora_app.UPLOAD_DIR,
        "OUTPUT_DIR": mintora_app.OUTPUT_DIR,
        "PLATFORM_ADMIN_DB_PATH": mintora_app.PLATFORM_ADMIN_DB_PATH,
    }
    config_keys = ("SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD_HASH", "TESTING", "MINTORA_DCR_DB_PATH", "MINTORA_ADMIN_SESSION_SECRET")
    original_config = {key: mintora_app.app.config.get(key) for key in config_keys}
    config_presence = {key: key in mintora_app.app.config for key in config_keys}

    mintora_app.DB_PATH = str(tmp_path / "attack-surface.db")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.UPLOAD_DIR = str(tmp_path / "uploads")
    mintora_app.OUTPUT_DIR = str(tmp_path / "outputs")
    mintora_app.PLATFORM_ADMIN_DB_PATH = str(tmp_path / "platform-admin.sqlite3")
    monkeypatch.setenv("MINTORA_ENV", "test")
    dcr_test_path = str(tmp_path / "dcr-registry.sqlite3")
    initialize_dcr_test_database(dcr_test_path, protected_paths=[mintora_app.DB_PATH, mintora_app.PLATFORM_ADMIN_DB_PATH])
    mintora_app.app.config.update(
        MINTORA_DCR_DB_PATH=dcr_test_path,
        MINTORA_ADMIN_SESSION_SECRET="attack-surface-admin-session-secret-at-least-32-bytes",
        SECRET_KEY="attack-surface-test-session-secret",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD_HASH=generate_password_hash("attack-surface-test-password"),
        TESTING=False,
    )
    mintora_app.init_platform_admin_db(mintora_app.PLATFORM_ADMIN_DB_PATH, "admin", mintora_app.app.config["ADMIN_PASSWORD_HASH"])

    try:
        mintora_app.init_db()
        with mintora_app.app.test_client() as client:
            yield client
    finally:
        mintora_security.RATE_LIMIT_DB = original_rate_limit_db
        for name, value in original_paths.items():
            setattr(mintora_app, name, value)
        for key in config_keys:
            if config_presence[key]:
                mintora_app.app.config[key] = original_config[key]
            else:
                mintora_app.app.config.pop(key, None)
    

def test_all_registered_private_api_routes_require_authentication(api_client):
    for rule in _api_rules():
        path = _rule_url(rule)
        methods = sorted(rule.methods - {"HEAD", "OPTIONS"})
        for method in methods:
            response = api_client.open(path, method=method, headers=_HOST_HEADERS)
            assert response.status_code == 401, (
                f"Anonymous {method} {path} (registered as {rule.rule}) "
                f"returned {response.status_code}, expected 401"
            )


def test_all_registered_state_changing_api_methods_require_csrf(api_client):
    login = api_client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "attack-surface-test-password"},
        headers=_HOST_HEADERS,
    )
    assert login.status_code == 200, login.get_json()
    register_without_csrf = api_client.post("/api/auth/register", json={}, headers=_HOST_HEADERS)
    assert register_without_csrf.status_code == 403

    for rule in _api_rules():
        path = _rule_url(rule)
        methods = sorted(rule.methods - _SAFE_METHODS)
        for method in methods:
            response = api_client.open(path, method=method, headers=_HOST_HEADERS)
            assert response.status_code == 403, (
                f"Authenticated {method} {path} without a CSRF token "
                f"(registered as {rule.rule}) returned {response.status_code}, "
                "expected 403"
            )


def test_legacy_tenant_sessions_are_default_denied_until_rbac_scope_migration(api_client, monkeypatch):
    """A valid legacy tenant login is not proof of org/location/department scope."""
    monkeypatch.setenv("MINTORA_ENV", "test")
    monkeypatch.setenv("MINTORA_TEST_ALLOW_LEGACY_API", "0")
    monkeypatch.setitem(mintora_app.app.config, "MINTORA_TEST_ALLOW_LEGACY_API", False)
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        mintora_app, "resolve_tenant_db_path",
        lambda *args, **kwargs: "/tmp/registered-legacy-tenant-test/office.db",
    )
    with api_client.session_transaction() as sess:
        sess.update({
            "mintora_authenticated": True,
            "tenant_id": "a" * 32,
            "tenant_user_id": "b" * 32,
            "tenant_token_version": 0,
            "tenant_role": "owner",
            "tenant_email": "owner@example.test",
            "mintora_csrf": "legacy-logout-csrf-test-token",
        })

    # Every registered legacy API route is denied before its handler executes.
    for rule in _api_rules():
        if rule.rule.startswith("/api/v2/"):
            continue
        path = _rule_url(rule)
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            response = api_client.open(path, method=method, headers=_HOST_HEADERS)
            # Some legacy routes have an earlier, route-specific authentication
            # gate (401) or authorization gate (403). The invariant is that no
            # legacy tenant session may reach a successful response.
            assert response.status_code in (401, 403), (
                f"Legacy tenant {method} {path} unexpectedly reached status {response.status_code}"
            )

    # Some deliberately malformed route probes may clear an invalidated session;
    # re-establish the fixture before independently checking recovery endpoints.
    with api_client.session_transaction() as sess:
        sess.update({
            "mintora_authenticated": True,
            "tenant_id": "a" * 32,
            "tenant_user_id": "b" * 32,
            "tenant_token_version": 0,
            "tenant_role": "owner",
            "tenant_email": "owner@example.test",
            "mintora_csrf": "legacy-logout-csrf-test-token",
        })
    # Session introspection and logout are deliberately retained as recovery paths.
    assert api_client.get("/api/auth/session", headers=_HOST_HEADERS).status_code == 200
    logout_response = api_client.post(
        "/api/auth/logout",
        headers={**_HOST_HEADERS, "X-CSRF-Token": "legacy-logout-csrf-test-token"},
    )
    # A session invalidated during route probing may already be unauthenticated;
    # either a successful logout or an authentication rejection is safe only if
    # the resulting client session is cleared.
    assert logout_response.status_code in (200, 401)
    assert api_client.get("/api/auth/session", headers=_HOST_HEADERS).get_json()["authenticated"] is False



def test_legacy_route_inventory_covers_every_registered_legacy_api_route():
    inventory_path = Path(ROOT) / "docs" / "RBAC_LEGACY_ROUTE_INVENTORY.md"
    inventory = inventory_path.read_text(encoding="utf-8")
    documented = set(re.findall(r"`(/api/(?!v2/)[^`]+)`", inventory))
    registered = {
        rule.rule for rule in mintora_app.app.url_map.iter_rules()
        if rule.rule.startswith("/api/") and not rule.rule.startswith("/api/v2/")
    }
    missing = sorted(registered - documented)
    assert not missing, f"Undocumented legacy API routes: {missing}"



def test_rbac_sessions_cannot_open_gmail_or_institutional_lessons(api_client, tmp_path, monkeypatch):
    import mintora_rbac as rbac

    rbac_path = str(tmp_path / "rbac-boundary.sqlite3")
    monkeypatch.setitem(mintora_app.app.config, "MINTORA_RBAC_DB_PATH", rbac_path)
    rbac.init_rbac_db(rbac_path)
    # The module-level app was registered against another test DB before this fixture
    # swapped its path. Recreate auth-owned tables only in this fresh synthetic DB.
    with mintora_app.app.app_context():
        mintora_auth_v2._init_auth_tables()
    # Use the auth-owned organization resolver so the normalized place-name
    # key used by the login endpoint exists in this isolated RBAC database.
    with mintora_app.app.app_context():
        organization_id = mintora_auth_v2._resolve_or_create_org("Boundary Organization")
    location_id = rbac.create_location(
        rbac_path, organization_id, "Boundary Branch", "boundary-branch",
    )
    department_id = rbac.create_department(
        rbac_path, organization_id, location_id, "Boundary Department",
        "boundary-department",
    )
    password = "Boundary-Session-Password-2026!"
    user_id = rbac.create_pending_user(
        rbac_path, "boundary-user@example.test", "Boundary User", password,
        organization_id=organization_id, location_id=location_id,
        department_id=department_id,
    )
    rbac.assign_role(
        rbac_path, user_id, "client_worker", organization_id=organization_id,
        location_id=location_id, department_id=department_id,
    )
    with rbac.connect(rbac_path) as conn:
        conn.execute("UPDATE users SET status='active' WHERE id=?", (user_id,))

    login = api_client.post("/api/v2/auth/login", json={
        "email": "boundary-user@example.test", "password": password,
        "place_name": "Boundary Organization",
    }, headers=_HOST_HEADERS)
    assert login.status_code == 200, login.get_json()

    probes = (
        ("GET", "/api/gmail/accounts", None),
        ("POST", "/api/gmail/oauth/start", {}),
        ("GET", "/api/gmail/messages", None),
        ("GET", "/api/learning/lessons", None),
        ("POST", "/api/learning/lessons", {
            "lesson": "LEAK_SENTINEL_INSTITUTIONAL_CONTENT",
            "confidence": 1.0,
        }),
    )
    for method, path, payload in probes:
        response = api_client.open(
            path, method=method, json=payload, headers=_HOST_HEADERS,
        )
        assert response.status_code == 403, (
            f"RBAC session unexpectedly reached {method} {path}: "
            f"{response.status_code} {response.get_json(silent=True)}"
        )
        assert response.get_json()["code"] == "rbac_api_boundary"
        assert "LEAK_SENTINEL_INSTITUTIONAL_CONTENT" not in response.get_data(as_text=True)
