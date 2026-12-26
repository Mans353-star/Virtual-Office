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
from quality_evaluation import QualityDetectionError, validate_detection_result  # noqa: E402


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
        "PLATFORM_ADMIN_DB_PATH": mintora_app.PLATFORM_ADMIN_DB_PATH,
    }
    mintora_security.RATE_LIMIT_DB = str(tmp_path / "rate-limits.sqlite3")
    mintora_app.DB_PATH = str(tmp_path / "mintora-test.db")
    mintora_app.PLATFORM_ADMIN_DB_PATH = str(tmp_path / "platform-admin.sqlite3")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.app.config.update(
        SECRET_KEY="test-only-session-secret",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD_HASH=generate_password_hash("test-password"),
        TESTING=False,
    )
    mintora_app.init_platform_admin_db(
        mintora_app.PLATFORM_ADMIN_DB_PATH,
        mintora_app.app.config["ADMIN_USERNAME"],
        mintora_app.app.config["ADMIN_PASSWORD_HASH"],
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
    mintora_app.PLATFORM_ADMIN_DB_PATH = old["PLATFORM_ADMIN_DB_PATH"]
    mintora_app.OFFICES_CONFIG = old["OFFICES_CONFIG"]
    for key in ("SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD_HASH", "TESTING"):
        mintora_app.app.config[key] = old[key]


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
    pending = client.get(
        f"/api/learning/lessons?office_id={office['id']}&status=pending"
    ).get_json()["lessons"]
    proposed = next(item for item in pending if item["source_task_id"] == task_id)
    assert proposed["active"] == 0 and proposed["approved_at"] is None
    assert not any(
        item["source_task_id"] == task_id
        for item in client.get(f"/api/learning/lessons?office_id={office['id']}").get_json()["lessons"]
    )
    approved = client.post(
        f"/api/learning/lessons/{proposed['id']}/approve",
        json={"content_sha256": proposed["content_sha256"]}, headers=headers,
    )
    assert approved.status_code == 200
    active = client.get(f"/api/learning/lessons?office_id={office['id']}").get_json()["lessons"]
    assert any(item["source_task_id"] == task_id and item["approved_at"] for item in active)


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
    assert response.get_json()["status"] == "pending_review"
    listed = client.get(
        f"/api/learning/lessons?office_id={office['id']}&status=pending"
    ).get_json()
    assert len(listed["lessons"]) == 1
    assert listed["lessons"][0]["confidence"] == 0.9
    assert listed["lessons"][0]["active"] == 0
    approved = client.post(
        f"/api/learning/lessons/{response.get_json()['lesson_id']}/approve",
        json={"content_sha256": listed["lessons"][0]["content_sha256"]}, headers=headers,
    )
    assert approved.status_code == 200
    active = client.get(f"/api/learning/lessons?office_id={office['id']}").get_json()
    assert len(active["lessons"]) == 1 and active["lessons"][0]["active"] == 1


def test_learning_endpoints_are_protected(secured_client):
    client, _ = secured_client
    client.post("/api/auth/logout", json={},
                headers={"X-CSRF-Token": client.get("/api/auth/session").get_json()["csrf_token"]})
    assert client.get("/api/learning/summary").status_code == 401



def test_member_cannot_approve_pending_institutional_lesson(secured_client):
    client, headers = secured_client
    with mintora_app.db() as conn:
        office = conn.execute("SELECT id FROM offices ORDER BY id LIMIT 1").fetchone()
        conn.execute(
            """INSERT INTO institutional_lessons
               (office_id, lesson, active, created_at)
               VALUES (?, ?, 0, ?)""",
            (office["id"], "لا تعتمد تلقائياً", mintora_app.now_iso()),
        )
        lesson_id = conn.execute("SELECT MAX(id) FROM institutional_lessons").fetchone()[0]
    with client.session_transaction(base_url="http://localhost") as current:
        current["tenant_role"] = "member"
    denied = client.post(
        f"/api/learning/lessons/{lesson_id}/approve", json={}, headers=headers,
    )
    # A platform-admin session cannot be downgraded into a tenant-member session.
    assert denied.status_code == 401


@pytest.mark.parametrize("payload", [
    {"hallucination_flag": False, "critical_error": False, "evidence": ""},
    {"hallucination_flag": False, "critical_error": False, "evidence": "   "},
    {"hallucination_flag": False, "critical_error": False},
    {"hallucination_flag": 0, "critical_error": False, "evidence": "checked"},
    {"hallucination_flag": False, "critical_error": "false", "evidence": "checked"},
    None,
])
def test_quality_detection_rejects_missing_or_invalid_evidence(payload):
    with pytest.raises(QualityDetectionError):
        validate_detection_result(payload)


def test_quality_detection_preserves_flags_and_bounds_evidence():
    evidence = "  checked claim against task and source material  "
    result = validate_detection_result({
        "hallucination_flag": True,
        "critical_error": False,
        "evidence": evidence,
    })
    assert result == {
        "hallucination_flag": True,
        "critical_error": False,
        "evidence": "checked claim against task and source material",
    }


def test_quality_detection_truncates_oversized_evidence():
    result = validate_detection_result({
        "hallucination_flag": False,
        "critical_error": False,
        "evidence": "x" * 2000,
    })
    assert len(result["evidence"]) == 1500
