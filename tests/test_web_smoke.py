"""HTTP smoke and owner-authentication regression tests for the Flask application."""
import os
import sys

import pytest
from werkzeug.security import generate_password_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as mintora_app  # noqa: E402
import mintora_security  # noqa: E402


@pytest.fixture
def client(tmp_path):
    previous = {
        "SECRET_KEY": mintora_app.app.config.get("SECRET_KEY"),
        "ADMIN_USERNAME": mintora_app.app.config.get("ADMIN_USERNAME"),
        "ADMIN_PASSWORD_HASH": mintora_app.app.config.get("ADMIN_PASSWORD_HASH"),
        "TESTING": mintora_app.app.config.get("TESTING", False),
        "PLATFORM_ADMIN_DB_PATH": mintora_app.PLATFORM_ADMIN_DB_PATH,
    }
    old_rate_limit_db = mintora_security.RATE_LIMIT_DB
    mintora_security.RATE_LIMIT_DB = str(tmp_path / "rate-limits.sqlite3")
    mintora_app.PLATFORM_ADMIN_DB_PATH = str(tmp_path / "platform-admin.sqlite3")
    mintora_app.app.config.update(
        SECRET_KEY="test-session-secret",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD_HASH=generate_password_hash("correct-test-password"),
        TESTING=False,
    )
    mintora_app.init_platform_admin_db(mintora_app.PLATFORM_ADMIN_DB_PATH, "admin", mintora_app.app.config["ADMIN_PASSWORD_HASH"])
    with mintora_app.app.test_client() as test_client:
        yield test_client
    mintora_security.RATE_LIMIT_DB = old_rate_limit_db
    mintora_app.PLATFORM_ADMIN_DB_PATH = previous["PLATFORM_ADMIN_DB_PATH"]
    for key, value in previous.items():
        if value is None:
            mintora_app.app.config.pop(key, None)
        else:
            mintora_app.app.config[key] = value


def login(client):
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "correct-test-password"},
    )
    assert response.status_code == 200
    return response.get_json()["csrf_token"]


def test_homepage_serves_login_interface(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"<!doctype html>" in response.data.lower()
    assert b"ChangeMe123!" not in response.data


def test_private_api_rejects_anonymous_requests(client):
    assert client.get("/api/models").status_code == 401
    assert client.get("/api/files").status_code == 401
    assert client.get("/api/files/output/1").status_code == 401


def test_login_grants_access_and_session_endpoint_reports_state(client):
    csrf = login(client)
    assert csrf
    session_response = client.get("/api/auth/session")
    assert session_response.status_code == 200
    assert session_response.get_json()["authenticated"] is True
    assert client.get("/api/models").status_code == 200


def test_state_changing_api_requires_csrf_token(client):
    login(client)
    denied = client.post("/api/offices", json={"specialty": "اختبار أمني"})
    assert denied.status_code == 403
    token = client.get("/api/auth/session").get_json()["csrf_token"]
    allowed_to_validate = client.post(
        "/api/offices",
        json={},
        headers={"X-CSRF-Token": token},
    )
    assert allowed_to_validate.status_code == 400


def test_logout_revokes_private_api_session(client):
    login(client)
    token = client.get("/api/auth/session").get_json()["csrf_token"]
    response = client.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": token})
    assert response.status_code == 200
    assert client.get("/api/models").status_code == 401


def test_login_rejects_invalid_credentials(client):
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "wrong-password"},
    )
    assert response.status_code == 401


def test_login_fails_closed_when_password_hash_is_not_configured(client, tmp_path, monkeypatch):
    mintora_app.app.config["ADMIN_PASSWORD_HASH"] = ""
    empty_admin_db = str(tmp_path / "unconfigured-admin.sqlite3")
    monkeypatch.setattr(mintora_app, "PLATFORM_ADMIN_DB_PATH", empty_admin_db)
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "anything"},
    )
    assert response.status_code == 503
