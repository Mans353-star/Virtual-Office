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
    client, task_id, _root = storage_client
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
        json={"action": "gcs", "confirmed": True},
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 403
    assert response.get_json()["code"] == "gcs_subscription_required"


def test_drive_sync_requires_user_connected_drive_scope(storage_client):
    client, task_id, _root = storage_client
    response = client.post(
        f"/api/tasks/{task_id}/storage",
        json={"action": "google_drive", "confirmed": True},
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 409
    assert response.get_json()["code"] == "customer_account_required"



@pytest.mark.parametrize("action", ["google_drive", "gcs"])
def test_external_result_storage_requires_explicit_confirmation(storage_client, action, monkeypatch):
    client, task_id, _root = storage_client
    calls = []
    if action == "gcs":
        monkeypatch.setenv("MINTORA_GCS_SUBSCRIBED_TENANTS", "legacy")
        monkeypatch.setenv("MINTORA_GCS_BUCKET", "mintora-test-bucket")
        import storage_backend
        monkeypatch.setattr(
            storage_backend, "GoogleCloudStorageBackend",
            lambda *_args, **_kwargs: calls.append("constructed"),
        )
    else:
        monkeypatch.setattr(
            mintora_app, "_active_google_drive_access_token",
            lambda: calls.append("token_requested"),
        )

    response = client.post(
        f"/api/tasks/{task_id}/storage",
        json={"action": action, "format": "md"},
        headers={"Host": "127.0.0.1"},
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "human_confirmation_required"
    assert calls == []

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


def _use_demo_tenant_session(client, tenant_id):
    with client.session_transaction(base_url="http://127.0.0.1") as current:
        current["mintora_authenticated"] = True
        current["tenant_id"] = tenant_id
        current["tenant_user_id"] = "demo-user"
        current["tenant_token_version"] = 0
        current["tenant_role"] = "member"


def test_subscribed_tenant_can_archive_result_to_gcs(storage_client, monkeypatch):
    client, task_id, _root = storage_client
    tenant_id = "b" * 32
    _use_demo_tenant_session(client, tenant_id)
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app, "resolve_tenant_db_path",
        lambda *_args: mintora_app.DB_PATH,
    )
    monkeypatch.setenv("MINTORA_GCS_SUBSCRIBED_TENANTS", tenant_id)
    monkeypatch.setenv("MINTORA_GCS_BUCKET", "mintora-test-bucket")
    calls = {}
    class FakeGCS:
        def __init__(self, bucket_name):
            calls["bucket"] = bucket_name
        def upload(self, supplied_tenant, object_key, source_path):
            calls.update(tenant=supplied_tenant, key=object_key, exists=Path(source_path).is_file())
            return "gs://mintora-test-bucket/" + object_key
    import storage_backend
    monkeypatch.setattr(storage_backend, "GoogleCloudStorageBackend", FakeGCS)

    response = client.post(
        f"/api/tasks/{task_id}/storage",
        json={"action": "gcs", "format": "md", "confirmed": True},
        headers={"Host": "127.0.0.1"},
    )

    assert response.status_code == 201
    assert response.get_json()["provider"] == "gcs"
    assert calls["tenant"] == tenant_id
    assert calls["exists"] is True


def test_connected_drive_scope_can_sync_result(storage_client, monkeypatch):
    client, task_id, _root = storage_client
    tenant_id = "c" * 32
    _use_demo_tenant_session(client, tenant_id)
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app, "resolve_tenant_db_path",
        lambda *_args: mintora_app.DB_PATH,
    )
    monkeypatch.setattr(
        mintora_app, "_active_google_drive_access_token",
        lambda: ("short-lived-oauth-access-token", None),
    )
    calls = {}
    class FakeDrive:
        def __init__(self, **kwargs):
            calls["max_bytes"] = kwargs["max_bytes"]
        def upload_file(self, source_path, **kwargs):
            calls["exists"] = Path(source_path).is_file()
            calls["filename"] = kwargs["filename"]
            return {"id": "drive-file-1", "webViewLink": "https://drive.google.com/file/d/drive-file-1/view"}
    import google_drive_adapter
    monkeypatch.setattr(google_drive_adapter, "GoogleDriveAdapter", FakeDrive)

    response = client.post(
        f"/api/tasks/{task_id}/storage",
        json={"action": "google_drive", "format": "md", "confirmed": True},
        headers={"Host": "127.0.0.1"},
    )

    assert response.status_code == 201
    assert response.get_json()["provider"] == "google_drive"
    assert calls["exists"] is True
    assert calls["filename"].endswith(".md")
