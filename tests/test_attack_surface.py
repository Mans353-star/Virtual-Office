"""Regression coverage for authentication and CSRF on registered API routes."""
import io
import os
import sys

import pytest
from werkzeug.routing import BuildError
from werkzeug.security import generate_password_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as mintora_app  # noqa: E402
import mintora_security  # noqa: E402


_PUBLIC_API_PATHS = {"/api/auth/login", "/api/auth/session", "/api/auth/register"}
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
def api_client(tmp_path):
    original_rate_limit_db = mintora_security.RATE_LIMIT_DB
    mintora_security.RATE_LIMIT_DB = str(tmp_path / "rate-limits.sqlite3")
    original_paths = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "UPLOAD_DIR": mintora_app.UPLOAD_DIR,
        "OUTPUT_DIR": mintora_app.OUTPUT_DIR,
        "PLATFORM_ADMIN_DB_PATH": mintora_app.PLATFORM_ADMIN_DB_PATH,
    }
    config_keys = ("SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD_HASH", "TESTING")
    original_config = {key: mintora_app.app.config.get(key) for key in config_keys}
    config_presence = {key: key in mintora_app.app.config for key in config_keys}

    mintora_app.DB_PATH = str(tmp_path / "attack-surface.db")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.UPLOAD_DIR = str(tmp_path / "uploads")
    mintora_app.OUTPUT_DIR = str(tmp_path / "outputs")
    mintora_app.PLATFORM_ADMIN_DB_PATH = str(tmp_path / "platform-admin.sqlite3")
    mintora_app.app.config.update(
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


def test_upload_endpoint_rejects_too_many_files_before_saving_any(api_client):
    login = api_client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "attack-surface-test-password"},
        headers=_HOST_HEADERS,
    )
    assert login.status_code == 200, login.get_json()
    headers = {
        **_HOST_HEADERS,
        "X-CSRF-Token": login.get_json()["csrf_token"],
    }
    payload = {
        "files": [
            (io.BytesIO(b"%PDF-1.7"), f"document-{index}.pdf")
            for index in range(21)
        ]
    }
    response = api_client.post("/api/upload", data=payload, headers=headers)
    assert response.status_code == 413
    assert response.get_json()["code"] == "upload_file_count_exceeded"
