"""Role-based authorization tests for tenant administration endpoints."""
import app as mintora_app
import mintora_security
import pytest


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    previous_testing = mintora_app.app.config.get("TESTING", False)
    previous_paths = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "UPLOAD_DIR": mintora_app.UPLOAD_DIR,
        "OUTPUT_DIR": mintora_app.OUTPUT_DIR,
    }
    previous_rate_db = mintora_security.RATE_LIMIT_DB
    monkeypatch.setattr(mintora_security, "RATE_LIMIT_DB", str(tmp_path / "rate-limits.sqlite3"))
    mintora_app.DB_PATH = str(tmp_path / "tenant-admin.db")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.UPLOAD_DIR = str(tmp_path / "uploads")
    mintora_app.OUTPUT_DIR = str(tmp_path / "outputs")
    mintora_app.app.config["TESTING"] = False
    mintora_app.init_db()
    with mintora_app.app.test_client() as client:
        yield client
    mintora_security.RATE_LIMIT_DB = previous_rate_db
    mintora_app.app.config["TESTING"] = previous_testing
    for name, value in previous_paths.items():
        setattr(mintora_app, name, value)


def set_role(client, role):
    with client.session_transaction(base_url="http://127.0.0.1") as current:
        current["mintora_authenticated"] = True
        current["tenant_id"] = "legacy"
        current["tenant_role"] = role
        current["mintora_csrf"] = "tenant-admin-csrf"


def test_member_cannot_mutate_offices_hr_reviews_lessons_or_delete_tasks(api_client):
    set_role(api_client, "member")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    requests = [
        ("POST", "/api/offices", {"specialty": "مكتب غير مصرح"}),
        ("PUT", "/api/offices/1", {"specialty": "تعديل غير مصرح"}),
        ("DELETE", "/api/offices/1", {}),
        ("GET", "/api/hr/requests", None),
        ("POST", "/api/hr/requests/1/approve", {}),
        ("GET", "/api/manager/reviews", None),
        ("POST", "/api/manager/reviews/1/confirm", {"confirm": True}),
        ("POST", "/api/learning/lessons", {"lesson": "درس غير مصرح"}),
        ("POST", "/api/voice", {"text": "أسلوب مشترك غير مصرح"}),
        ("DELETE", "/api/tasks/1", {}),
    ]
    for method, path, payload in requests:
        response = api_client.open(
            path,
            method=method,
            json=payload,
            headers=headers,
        )
        assert response.status_code == 403, (
            f"{method} {path} returned {response.status_code}, expected 403"
        )
        assert response.get_json()["code"] == "tenant_admin_required"


@pytest.mark.parametrize("role", ["owner", "admin", "superadmin"])
def test_tenant_admin_can_access_governance_endpoints(api_client, role):
    set_role(api_client, role)
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    assert api_client.get("/api/hr/requests", headers=headers).status_code == 200
    assert api_client.get("/api/manager/reviews", headers=headers).status_code == 200
    created = api_client.post(
        "/api/offices",
        json={"specialty": f"مكتب تجريبي {role}", "slug": f"test_{role}"},
        headers=headers,
    )
    assert created.status_code == 201
    lesson = api_client.post(
        "/api/learning/lessons",
        json={"lesson": "درس مؤسسي معتمد من مدير الحساب", "confidence": 0.7},
        headers=headers,
    )
    assert lesson.status_code == 201
