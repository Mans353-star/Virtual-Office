import json
from pathlib import Path

import app as mintora_app
import mintora_security
import pytest


@pytest.fixture
def storage_client(tmp_path, monkeypatch):
    old = {
        "db": mintora_app.DB_PATH,
        "config": mintora_app.OFFICES_CONFIG,
        "uploads": mintora_app.UPLOAD_DIR,
        "outputs": mintora_app.OUTPUT_DIR,
        "testing": mintora_app.app.config.get("TESTING", False),
        "admin_hash": mintora_app.app.config.get("ADMIN_PASSWORD_HASH"),
    }
    monkeypatch.setattr(mintora_security, "RATE_LIMIT_DB", str(tmp_path / "rate.sqlite3"))
    mintora_app.DB_PATH = str(tmp_path / "legacy.sqlite3")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.UPLOAD_DIR = str(tmp_path / "uploads")
    mintora_app.OUTPUT_DIR = str(tmp_path / "outputs")
    mintora_app.app.config.update(TESTING=True, ADMIN_PASSWORD_HASH="")
    mintora_app.init_db()
    with mintora_app.app.test_client() as client:
        with client.session_transaction(base_url="http://127.0.0.1") as current:
            current["mintora_authenticated"] = True
            current["tenant_id"] = "legacy"
            current["tenant_role"] = "superadmin"
            current["tenant_email"] = "sandbox-admin@mintora.invalid"
            current["mintora_csrf"] = "test-csrf"
        with mintora_app.db() as conn:
            office = conn.execute("SELECT id,slug,specialty FROM offices ORDER BY id LIMIT 1").fetchone()
            task_id = mintora_app.create_task_row(conn, "اختبار حفظ نتيجة معتمدة", office["id"])
            result = {
                "title": "نتيجة اختبار التخزين",
                "summary": "نتيجة وهمية معتمدة.",
                "sections": [{"heading": "المخرج", "body": "محتوى تجريبي."}],
                "quality": {"passed": True, "score": 96},
                "manager": {"approved": True, "notes": "approved"},
                "supervisor": {"approved": True, "notes": "supervisor approved"},
                "approved": True,
                "office": office["specialty"],
                "task": "اختبار",
            }
            conn.execute(
                """UPDATE tasks SET result=?,result_json=?,stage='published',
                   status='done',progress=100,approved=1,published_at=? WHERE id=?""",
                ("# result", json.dumps(result, ensure_ascii=False), mintora_app.now_iso(), task_id),
            )
        yield client, task_id, tmp_path
    mintora_app.DB_PATH = old["db"]
    mintora_app.OFFICES_CONFIG = old["config"]
    mintora_app.UPLOAD_DIR = old["uploads"]
    mintora_app.OUTPUT_DIR = old["outputs"]
    mintora_app.app.config["TESTING"] = old["testing"]
    if old["admin_hash"] is None:
        mintora_app.app.config.pop("ADMIN_PASSWORD_HASH", None)
    else:
        mintora_app.app.config["ADMIN_PASSWORD_HASH"] = old["admin_hash"]


def test_local_result_storage_creates_tenant_output_and_download_record(storage_client):
    client, task_id, root = storage_client
    response = client.post(
        f"/api/tasks/{task_id}/storage",
        json={"action": "local", "format": "md"},
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 201
    payload = response.get_json()
    assert payload["provider"] == "local"
    assert payload["filename"].endswith(".md")
    with mintora_app.db() as conn:
        row = conn.execute("SELECT * FROM task_files WHERE id=?", (payload["file_id"],)).fetchone()
    assert row is not None
    assert Path(row["path"]).is_file()
    assert "نتيجة اختبار التخزين".encode() in Path(row["path"]).read_bytes()
    download = client.get(f"/api/files/output/{payload['file_id']}?download=1", headers={"Host": "127.0.0.1"})
    assert download.status_code == 200
    assert "attachment" in download.headers.get("Content-Disposition", "")


def test_storage_rejects_results_not_approved_by_supervisor(storage_client):
    client, task_id, _root = storage_client
    with mintora_app.db() as conn:
        conn.execute("UPDATE tasks SET approved=0,stage='supervisor_rejected' WHERE id=?", (task_id,))
    response = client.post(
        f"/api/tasks/{task_id}/storage",
        json={"action": "local"},
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 409


def test_gcs_archive_is_denied_without_subscription_allowlist(storage_client, monkeypatch):
    client, task_id, _root = storage_client
    monkeypatch.setenv("MINTORA_GCS_SUBSCRIBED_TENANTS", "")
    response = client.post(
        f"/api/tasks/{task_id}/storage",
        json={"action": "gcs"},
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 403
    assert response.get_json()["code"] == "gcs_subscription_required"


def test_drive_sync_requires_user_connected_drive_scope(storage_client):
    client, task_id, _root = storage_client
    response = client.post(
        f"/api/tasks/{task_id}/storage",
        json={"action": "google_drive"},
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 409
    assert response.get_json()["code"] == "customer_account_required"


def test_storage_capabilities_report_local_and_download_options(storage_client):
    client, task_id, _root = storage_client
    response = client.get(
        f"/api/tasks/{task_id}/storage",
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["local"] is True
    assert payload["download"] is True
