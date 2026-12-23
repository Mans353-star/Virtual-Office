"""Regression tests for deterministic routing fallback and evaluation flywheel APIs."""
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
def secured_client(tmp_path):
    old = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "SECRET_KEY": mintora_app.app.config.get("SECRET_KEY"),
        "ADMIN_USERNAME": mintora_app.app.config.get("ADMIN_USERNAME"),
        "ADMIN_PASSWORD_HASH": mintora_app.app.config.get("ADMIN_PASSWORD_HASH"),
        "TESTING": mintora_app.app.config.get("TESTING", False),
        "RATE_LIMIT_DB": mintora_security.RATE_LIMIT_DB,
    }
    mintora_security.RATE_LIMIT_DB = str(tmp_path / "rate-limits.sqlite3")
    mintora_app.DB_PATH = str(tmp_path / "mintora-test.db")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.app.config.update(
        SECRET_KEY="test-only-session-secret",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD_HASH=generate_password_hash("test-password"),
        TESTING=False,
    )
    mintora_app.init_db()
    with mintora_app.app.test_client() as client:
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "test-password"},
        )
        assert response.status_code == 200
        csrf = response.get_json()["csrf_token"]
        yield client, {"X-CSRF-Token": csrf}
    mintora_security.RATE_LIMIT_DB = old["RATE_LIMIT_DB"]
    mintora_app.DB_PATH = old["DB_PATH"]
    mintora_app.OFFICES_CONFIG = old["OFFICES_CONFIG"]
    for key in ("SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD_HASH", "TESTING"):
        mintora_app.app.config[key] = old[key]
    mintora_app._AUTH_FAILURES.clear()


def test_manager_route_uses_deterministic_fallback_when_ai_is_unavailable(secured_client, monkeypatch):
    client, headers = secured_client
    old_auto_run = mintora_app.AUTO_RUN
    mintora_app.AUTO_RUN = False

    def unavailable(*args, **kwargs):
        raise mintora_app.AIError("provider unavailable")

    monkeypatch.setattr(mintora_app, "call_with_fallback", unavailable)
    try:
        response = client.post(
            "/api/manager/route",
            json={"task": "software engineering task"},
            headers=headers,
        )
    finally:
        mintora_app.AUTO_RUN = old_auto_run
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["routing_mode"] == "deterministic_fallback"
    assert payload["matched_specialty"]


def test_feedback_requires_existing_task_and_valid_payload(secured_client):
    client, headers = secured_client
    missing = client.post(
        "/api/tasks/999999/feedback",
        json={"rating": 5, "accepted": True},
        headers=headers,
    )
    assert missing.status_code == 404
    invalid = client.post(
        "/api/tasks/999999/feedback",
        json={"rating": 8, "accepted": True},
        headers=headers,
    )
    assert invalid.status_code == 400


def test_feedback_and_learning_summary_are_persisted(secured_client):
    client, headers = secured_client
    with mintora_app.db() as conn:
        task_id = mintora_app.create_task_row(conn, "اختبار سجل التغذية الراجعة")
    response = client.post(
        f"/api/tasks/{task_id}/feedback",
        json={"rating": 5, "accepted": True, "notes": "ممتاز", "root_cause": ""},
        headers=headers,
    )
    assert response.status_code == 201
    summary = client.get("/api/learning/summary").get_json()
    assert summary["feedback"]["count"] == 1
    assert summary["feedback"]["accepted"] == 1


def test_low_rating_with_root_cause_creates_reusable_lesson(secured_client):
    client, headers = secured_client
    with mintora_app.db() as conn:
        task_id = mintora_app.create_task_row(conn, "مهمة فشلت بسبب غياب الاختبار")
        office = conn.execute("SELECT id FROM offices ORDER BY id LIMIT 1").fetchone()
        conn.execute("UPDATE tasks SET desk_id=? WHERE id=?", (office["id"], task_id))
    response = client.post(
        f"/api/tasks/{task_id}/feedback",
        json={"rating": 1, "accepted": False, "notes": "أضف اختبار انحدار", "root_cause": "لم يتم اختبار المسار"},
        headers=headers,
    )
    assert response.status_code == 201
    lessons = client.get(f"/api/learning/lessons?office_id={office['id']}").get_json()["lessons"]
    assert any(item["source_task_id"] == task_id for item in lessons)


def test_institutional_lesson_validates_office_and_confidence(secured_client):
    client, headers = secured_client
    with mintora_app.db() as conn:
        office = conn.execute("SELECT id FROM offices ORDER BY id LIMIT 1").fetchone()
    response = client.post(
        "/api/learning/lessons",
        json={
            "office_id": office["id"],
            "task_type": "coding",
            "lesson": "أضف اختباراً قبل تعديل مسار حساس.",
            "root_cause": "غياب اختبار انحدار",
            "confidence": 0.9,
        },
        headers=headers,
    )
    assert response.status_code == 201
    listed = client.get(f"/api/learning/lessons?office_id={office['id']}").get_json()
    assert len(listed["lessons"]) == 1
    assert listed["lessons"][0]["confidence"] == 0.9


def test_learning_endpoints_are_protected(secured_client):
    client, _ = secured_client
    client.post("/api/auth/logout", json={},
                headers={"X-CSRF-Token": client.get("/api/auth/session").get_json()["csrf_token"]})
    assert client.get("/api/learning/summary").status_code == 401
