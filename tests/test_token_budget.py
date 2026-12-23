"""Regression tests for preflight AI token and media-resource budgeting."""
import os
import sys

import pytest
from werkzeug.security import generate_password_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as mintora_app  # noqa: E402


@pytest.fixture
def budget_client(tmp_path, monkeypatch):
    original_paths = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "UPLOAD_DIR": mintora_app.UPLOAD_DIR,
        "OUTPUT_DIR": mintora_app.OUTPUT_DIR,
    }
    keys = ("SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD_HASH", "TESTING")
    original_config = {key: mintora_app.app.config.get(key) for key in keys}
    config_presence = {key: key in mintora_app.app.config for key in keys}
    mintora_app.DB_PATH = str(tmp_path / "token-budget.db")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.UPLOAD_DIR = str(tmp_path / "uploads")
    mintora_app.OUTPUT_DIR = str(tmp_path / "outputs")
    mintora_app.app.config.update(
        SECRET_KEY="token-budget-test-session-secret",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD_HASH=generate_password_hash("token-budget-test-password"),
        TESTING=False,
    )
    mintora_app.init_db()
    mintora_app._AUTH_FAILURES.clear()
    monkeypatch.setenv("MINTORA_TOKEN_DAILY_LIMIT", "100000")
    monkeypatch.setenv("MINTORA_TOKEN_TASK_LIMIT", "50000")
    monkeypatch.setenv("MINTORA_TOKEN_AGENT_LIMIT", "10000")
    monkeypatch.setenv("MINTORA_TOKEN_CALL_LIMIT", "20000")
    monkeypatch.setenv("MINTORA_TOKEN_MAX_OUTPUT", "1000")
    with mintora_app.app.test_client() as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "token-budget-test-password"},
            headers={"Host": "127.0.0.1"},
        )
        assert login.status_code == 200
        yield client
    for name, value in original_paths.items():
        setattr(mintora_app, name, value)
    for key in keys:
        if config_presence[key]:
            mintora_app.app.config[key] = original_config[key]
        else:
            mintora_app.app.config.pop(key, None)
    mintora_app._AUTH_FAILURES.clear()


def test_insufficient_daily_tokens_reject_before_provider_call(budget_client, monkeypatch):
    monkeypatch.setenv("MINTORA_TOKEN_DAILY_LIMIT", "0")
    called = []

    def provider(system, user, model=None, max_output_tokens=None):
        called.append(True)
        return '{"desk_id": 1, "unclassified": false, "reason": "test"}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "budget_test", provider)
    csrf = budget_client.get("/api/auth/session").get_json()["csrf_token"]
    response = budget_client.post(
        "/api/manager/route",
        json={"task": "route this task", "provider": "budget_test"},
        headers={"Host": "127.0.0.1", "X-CSRF-Token": csrf},
    )
    assert response.status_code == 402
    assert response.get_json()["error"] == "insufficient tokens"
    assert response.get_json()["code"] == "insufficient_tokens"
    assert called == []
    with mintora_app.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ai_token_reservations").fetchone()[0] == 0


def test_task_run_preflights_budget_before_starting_async_work(budget_client, monkeypatch):
    monkeypatch.setenv("MINTORA_TOKEN_DAILY_LIMIT", "0")
    called = []

    def provider(system, user, model=None, max_output_tokens=None):
        called.append(True)
        return '{"type": "quick", "complexity": "low", "brief": {}}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "gemini", provider)
    with mintora_app.db() as conn:
        office = conn.execute("SELECT id FROM offices ORDER BY id LIMIT 1").fetchone()
        conn.execute("UPDATE offices SET provider='gemini' WHERE id=?", (office["id"],))
        task_id = mintora_app.create_task_row(conn, "small test task", office["id"], stage="routed")
    csrf = budget_client.get("/api/auth/session").get_json()["csrf_token"]
    response = budget_client.post(
        f"/api/tasks/{task_id}/run",
        json={},
        headers={"Host": "127.0.0.1", "X-CSRF-Token": csrf},
    )
    assert response.status_code == 402
    assert response.get_json()["error"] == "insufficient tokens"
    assert called == []
    with mintora_app.db() as conn:
        row = conn.execute("SELECT stage FROM tasks WHERE id=?", (task_id,)).fetchone()
        assert row["stage"] == "failed"
        assert conn.execute(
            "SELECT COUNT(*) FROM ai_token_reservations WHERE task_id=?", (task_id,)
        ).fetchone()[0] == 0


def test_agent_task_budget_is_reserved_atomically(budget_client, monkeypatch):
    monkeypatch.setenv("MINTORA_TOKEN_AGENT_LIMIT", "1300")
    mintora_app.reserve_ai_tokens(7, "analyst", "test-model", "system", "user", None, 1000)
    with pytest.raises(mintora_app.InsufficientTokens, match="insufficient tokens"):
        mintora_app.reserve_ai_tokens(7, "analyst", "test-model", "system", "user", None, 1000)
    with mintora_app.db() as conn:
        rows = conn.execute(
            "SELECT reserved_tokens FROM ai_token_reservations WHERE task_id=? AND agent_role=?",
            (7, "analyst"),
        ).fetchall()
    assert len(rows) == 1


def test_media_byte_budget_rejects_before_reservation(budget_client, tmp_path, monkeypatch):
    media = tmp_path / "input.bin"
    media.write_bytes(b"xx")
    monkeypatch.setenv("MINTORA_MEDIA_CALL_BYTES_LIMIT", "1")
    with pytest.raises(mintora_app.InsufficientTokens, match="insufficient tokens"):
        mintora_app.reserve_ai_tokens(
            10, "analyst", "test-model", "system", "user", [{"path": str(media)}], 1000
        )
    with mintora_app.db() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM ai_token_reservations WHERE task_id=?", (10,)
        ).fetchone()[0] == 0


def test_provider_receives_a_hard_output_token_cap(budget_client, monkeypatch):
    observed = {}

    def provider(system, user, model=None, max_output_tokens=None):
        observed["max_output_tokens"] = max_output_tokens
        return '{"ok": true}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "budget_test", provider)
    reservation_id = mintora_app.reserve_ai_tokens(
        8, "executor", "test-model", "system", "user", None, 1000
    )
    value, _, _ = mintora_app.call_with_fallback(
        "budget_test", "test-model", "system", "user",
        task_id=8, agent_role="executor", pre_reserved_id=reservation_id,
    )
    assert value == '{"ok": true}'
    assert observed["max_output_tokens"] == 1000
    with mintora_app.db() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM ai_token_reservations WHERE task_id=? AND agent_role=?",
            (8, "executor"),
        ).fetchone()[0] == 1


def test_budget_database_failure_fails_closed_before_provider(budget_client, monkeypatch):
    called = []

    def provider(system, user, model=None, max_output_tokens=None):
        called.append(True)
        return '{"ok": true}'

    def unavailable_db(*args, **kwargs):
        raise mintora_app.sqlite3.OperationalError("database unavailable")

    monkeypatch.setitem(mintora_app.PROVIDERS, "budget_test", provider)
    monkeypatch.setattr(mintora_app, "db", unavailable_db)
    with pytest.raises(mintora_app.AIError, match="تعذر التحقق من ميزانية الرموز"):
        mintora_app.call_with_fallback(
            "budget_test", "test-model", "system", "user",
            task_id=9, agent_role="manager",
        )
    assert called == []
