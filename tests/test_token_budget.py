"""Regression tests for preflight AI token and media-resource budgeting."""
import os
import sys
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from werkzeug.security import generate_password_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as mintora_app  # noqa: E402
import mintora_security  # noqa: E402


@pytest.fixture
def budget_client(tmp_path, monkeypatch):
    original_paths = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "UPLOAD_DIR": mintora_app.UPLOAD_DIR,
        "OUTPUT_DIR": mintora_app.OUTPUT_DIR,
        "PLATFORM_ADMIN_DB_PATH": mintora_app.PLATFORM_ADMIN_DB_PATH,
    }
    keys = ("SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD_HASH", "TESTING")
    original_config = {key: mintora_app.app.config.get(key) for key in keys}
    config_presence = {key: key in mintora_app.app.config for key in keys}
    monkeypatch.setattr(mintora_security, "RATE_LIMIT_DB", str(tmp_path / "rate-limits.sqlite3"))
    mintora_app.DB_PATH = str(tmp_path / "token-budget.db")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.UPLOAD_DIR = str(tmp_path / "uploads")
    mintora_app.OUTPUT_DIR = str(tmp_path / "outputs")
    mintora_app.PLATFORM_ADMIN_DB_PATH = str(tmp_path / "platform-admin.sqlite3")
    mintora_app.app.config.update(
        SECRET_KEY="token-budget-test-session-secret",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD_HASH=generate_password_hash("token-budget-test-password"),
        TESTING=False,
    )
    mintora_app.init_platform_admin_db(mintora_app.PLATFORM_ADMIN_DB_PATH, "admin", mintora_app.app.config["ADMIN_PASSWORD_HASH"])
    mintora_app.init_db()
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
        client._mintora_test_csrf = login.get_json()["csrf_token"]
        yield client
    for name, value in original_paths.items():
        setattr(mintora_app, name, value)
    for key in keys:
        if config_presence[key]:
            mintora_app.app.config[key] = original_config[key]
        else:
            mintora_app.app.config.pop(key, None)


def test_insufficient_daily_tokens_reject_before_provider_call(budget_client, monkeypatch):
    monkeypatch.setenv("MINTORA_TOKEN_DAILY_LIMIT", "0")
    called = []

    def provider(system, user, model=None, max_output_tokens=None):
        called.append(True)
        return '{"desk_id": 1, "unclassified": false, "reason": "test"}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "budget_test", provider)
    csrf = budget_client._mintora_test_csrf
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
        conn.execute(
            "UPDATE offices SET provider='gemini', model='gemini-3.8-flash' WHERE id=?",
            (office["id"],),
        )
        task_id = mintora_app.create_task_row(conn, "small test task", office["id"], stage="routed")
    csrf = budget_client._mintora_test_csrf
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


def test_reservation_lifecycle_counts_each_submitted_provider_call_once(budget_client):
    reservation_id = mintora_app.reserve_ai_tokens(
        21, "analyst", "test-model", "system", "user", None, 1000
    )
    with mintora_app.db() as conn:
        row = conn.execute(
            "SELECT state FROM ai_token_reservations WHERE id=?", (reservation_id,)
        ).fetchone()
        assert row["state"] == "pending"
        assert conn.execute(
            "SELECT COUNT(*) FROM ai_resource_usage WHERE task_id=? AND resource='provider_calls'",
            (21,),
        ).fetchone()[0] == 0

    assert mintora_app.transition_ai_reservation(reservation_id, "submitted", "pending")
    assert not mintora_app.transition_ai_reservation(reservation_id, "submitted", "pending")
    assert mintora_app.transition_ai_reservation(reservation_id, "charged", "submitted")
    assert not mintora_app.transition_ai_reservation(reservation_id, "charged", "submitted")
    with mintora_app.db() as conn:
        row = conn.execute(
            "SELECT state FROM ai_token_reservations WHERE id=?", (reservation_id,)
        ).fetchone()
        assert row["state"] == "charged"
        assert conn.execute(
            "SELECT COUNT(*) FROM ai_resource_usage WHERE task_id=? AND resource='provider_calls'",
            (21,),
        ).fetchone()[0] == 1


def test_selected_model_failure_does_not_trigger_automatic_switch(budget_client, monkeypatch):
    calls = []

    def provider(system, user, model=None, max_output_tokens=None):
        calls.append(model)
        raise RuntimeError("temporary provider failure")

    monkeypatch.setitem(mintora_app.PROVIDERS, "budget_test", provider)
    mintora_app.COOLDOWNS.clear()
    with pytest.raises(mintora_app.AIError, match="الموديل المحدد فشل"):
        mintora_app.call_with_fallback(
            "budget_test", "first-model", "system", "user",
            chain=["first-model", "second-model"], task_id=22, agent_role="analyst",
        )
    assert calls == ["first-model"]
    with mintora_app.db() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM ai_resource_usage WHERE task_id=? AND resource='provider_calls'",
            (22,),
        ).fetchone()[0] == 1
        states = [
            row["state"] for row in conn.execute(
                "SELECT state FROM ai_token_reservations WHERE task_id=? ORDER BY id", (22,)
            ).fetchall()
        ]
    assert states == ["charged"]


def test_recovery_releases_pending_but_keeps_submitted_reservations(budget_client):
    with mintora_app.db() as conn:
        office_id = conn.execute("SELECT id FROM offices ORDER BY id LIMIT 1").fetchone()["id"]
        task_id = mintora_app.create_task_row(conn, "interrupted budget test", office_id, stage="planning")
        orphan_task_id = mintora_app.create_task_row(conn, "orphaned preflight test", office_id, stage="routed")
        conn.execute("UPDATE tasks SET status='working' WHERE id=?", (orphan_task_id,))
    orphan_pending_id = mintora_app.reserve_ai_tokens(
        orphan_task_id, "manager", "test-model", "system", "user", None, 1000
    )
    pending_id = mintora_app.reserve_ai_tokens(
        task_id, "manager", "test-model", "system", "user", None, 1000
    )
    submitted_id = mintora_app.reserve_ai_tokens(
        task_id, "analyst", "test-model", "system", "user", None, 1000
    )
    assert mintora_app.transition_ai_reservation(submitted_id, "submitted", "pending")

    mintora_app.recover_interrupted()

    with mintora_app.db() as conn:
        states = {
            row["id"]: row["state"] for row in conn.execute(
                "SELECT id, state FROM ai_token_reservations WHERE task_id=?", (task_id,)
            ).fetchall()
        }
        task = conn.execute("SELECT stage, status FROM tasks WHERE id=?", (task_id,)).fetchone()
    assert states[pending_id] == "released"
    assert states[submitted_id] == "submitted"
    with mintora_app.db() as conn:
        orphan_state = conn.execute(
            "SELECT state FROM ai_token_reservations WHERE id=?", (orphan_pending_id,)
        ).fetchone()["state"]
    assert orphan_state == "released"
    with mintora_app.db() as conn:
        orphan_task = conn.execute(
            "SELECT stage, status FROM tasks WHERE id=?", (orphan_task_id,)
        ).fetchone()
    assert orphan_task["stage"] == "failed"
    assert orphan_task["status"] == "new"
    assert task["stage"] == "failed"
    assert task["status"] == "new"


def test_agent_handoff_is_unique_per_pipeline_event(budget_client):
    with mintora_app.db() as conn:
        assert mintora_app.record_agent_handoff(
            conn, 23, "pipeline-run-1", "1", "manager", "analyst"
        )
    with mintora_app.db() as conn:
        assert not mintora_app.record_agent_handoff(
            conn, 23, "pipeline-run-1", "1", "manager", "analyst"
        )
        assert conn.execute(
            "SELECT COUNT(*) FROM agent_handoffs WHERE task_id=?", (23,)
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM ai_resource_usage WHERE task_id=? AND resource='agent_handoffs'",
            (23,),
        ).fetchone()[0] == 1


def test_cancelled_task_releases_only_pending_reservations(budget_client):
    pending_id = mintora_app.reserve_ai_tokens(
        24, "manager", "test-model", "system", "user", None, 1000
    )
    submitted_id = mintora_app.reserve_ai_tokens(
        24, "analyst", "test-model", "system", "user", None, 1000
    )
    mintora_app.transition_ai_reservation(submitted_id, "submitted", "pending")
    assert mintora_app.release_pending_ai_reservations(24, cancelled=True) == 1
    with mintora_app.db() as conn:
        states = {
            row["id"]: row["state"] for row in conn.execute(
                "SELECT id, state FROM ai_token_reservations WHERE task_id=?", (24,)
            ).fetchall()
        }
    assert states[pending_id] == "cancelled"
    assert states[submitted_id] == "submitted"


def test_sqlite_task_claim_prevents_duplicate_worker_start(budget_client):
    with mintora_app.db() as conn:
        office_id = conn.execute("SELECT id FROM offices ORDER BY id LIMIT 1").fetchone()["id"]
        task_id = mintora_app.create_task_row(conn, "concurrent claim test", office_id, stage="routed")

    barrier = threading.Barrier(8)

    def try_claim(_):
        barrier.wait()
        return mintora_app.claim_task_execution(task_id)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(try_claim, range(8)))
    assert sum(results) == 1
    with mintora_app.db() as conn:
        row = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
    assert row["status"] == "working"


def test_legacy_reservations_migrate_as_charged_not_refunded(budget_client, tmp_path):
    legacy_path = tmp_path / "legacy-budget.db"
    with sqlite3.connect(legacy_path) as conn:
        conn.execute(
            """CREATE TABLE ai_token_reservations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                budget_day TEXT NOT NULL, task_id INTEGER NOT NULL,
                agent_role TEXT NOT NULL, model TEXT, input_tokens INTEGER NOT NULL,
                output_tokens INTEGER NOT NULL, reserved_tokens INTEGER NOT NULL,
                media_bytes INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
            )"""
        )
        conn.execute(
            """INSERT INTO ai_token_reservations
               (budget_day, task_id, agent_role, input_tokens, output_tokens,
                reserved_tokens, media_bytes, created_at)
               VALUES ('2026-12-23', 91, 'manager', 100, 100, 200, 0, '2026-12-23T00:00:00Z')"""
        )
    original_db_path = mintora_app.DB_PATH
    mintora_app.DB_PATH = str(legacy_path)
    try:
        mintora_app.init_db()
        with mintora_app.db() as conn:
            row = conn.execute(
                "SELECT state FROM ai_token_reservations WHERE task_id=91"
            ).fetchone()
        assert row["state"] == "charged"
    finally:
        mintora_app.DB_PATH = original_db_path



def test_manager_task_persists_customer_selected_model(budget_client, monkeypatch):
    calls = []

    def provider(system, user, model=None, max_output_tokens=None):
        calls.append(model)
        return '{"desk_id": 2, "unclassified": false, "reason": "test routing"}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "gemini", provider)
    monkeypatch.setattr(mintora_app, "AUTO_RUN", False)
    response = budget_client.post(
        "/api/manager/route",
        json={"task": "اختبار اختيار موديل المهمة", "provider": "gemini", "model": "gemini-3.6-flash"},
        headers={"Host": "127.0.0.1", "X-CSRF-Token": budget_client._mintora_test_csrf},
    )
    assert response.status_code == 200
    assert calls == ["gemini-3.6-flash"]
    task_id = response.get_json()["task_id"]
    task = next(
        item for item in budget_client.get("/api/tasks", headers={"Host": "127.0.0.1"}).get_json()["tasks"]
        if item["id"] == task_id
    )
    assert task["provider"] == "gemini"
    assert task["model"] == "gemini-3.6-flash"


def test_direct_office_task_persists_customer_selected_model(budget_client, monkeypatch):
    monkeypatch.setattr(mintora_app, "AUTO_RUN", False)
    with mintora_app.db() as conn:
        office_id = conn.execute("SELECT id FROM offices ORDER BY id LIMIT 1").fetchone()["id"]
    response = budget_client.post(
        "/api/tasks",
        json={
            "description": "اختبار موديل مباشر",
            "desk_id": office_id,
            "provider": "openai",
            "model": "gpt-4o-mini",
        },
        headers={"Host": "127.0.0.1", "X-CSRF-Token": budget_client._mintora_test_csrf},
    )
    assert response.status_code == 201
    task_id = response.get_json()["task_id"]
    task = next(
        item for item in budget_client.get("/api/tasks", headers={"Host": "127.0.0.1"}).get_json()["tasks"]
        if item["id"] == task_id
    )
    assert task["provider"] == "openai"
    assert task["model"] == "gpt-4o-mini"
