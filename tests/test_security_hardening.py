"""Regression coverage for request-hardening protections added after the red-team review."""
import io
import multiprocessing
import os
import sys

import pytest
from werkzeug.security import generate_password_hash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as mintora_app  # noqa: E402
import mintora_security  # noqa: E402


def _consume_shared_rate_slot(db_path, barrier, results):
    mintora_security.RATE_LIMIT_DB = db_path
    barrier.wait(timeout=10)
    results.put(mintora_security.consume_rate_limit("test-write", "same-client", 1, 60))


@pytest.fixture
def secured_client(tmp_path):
    old = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "UPLOAD_DIR": mintora_app.UPLOAD_DIR,
        "OUTPUT_DIR": mintora_app.OUTPUT_DIR,
        "PLATFORM_ADMIN_DB_PATH": mintora_app.PLATFORM_ADMIN_DB_PATH,
        "SECRET_KEY": mintora_app.app.config.get("SECRET_KEY"),
        "ADMIN_USERNAME": mintora_app.app.config.get("ADMIN_USERNAME"),
        "ADMIN_PASSWORD_HASH": mintora_app.app.config.get("ADMIN_PASSWORD_HASH"),
        "TESTING": mintora_app.app.config.get("TESTING", False),
        "RATE_LIMIT_DB": mintora_security.RATE_LIMIT_DB,
    }
    mintora_security.RATE_LIMIT_DB = str(tmp_path / "rate-limits.sqlite3")
    mintora_app.DB_PATH = str(tmp_path / "security-test.db")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.UPLOAD_DIR = str(tmp_path / "uploads")
    mintora_app.OUTPUT_DIR = str(tmp_path / "outputs")
    mintora_app.PLATFORM_ADMIN_DB_PATH = str(tmp_path / "platform-admin.sqlite3")
    mintora_app.app.config.update(
        SECRET_KEY="security-test-session-secret",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD_HASH=generate_password_hash("security-test-password"),
        TESTING=False,
    )
    mintora_app.init_platform_admin_db(mintora_app.PLATFORM_ADMIN_DB_PATH, "admin", mintora_app.app.config["ADMIN_PASSWORD_HASH"])
    mintora_app.init_db()
    with mintora_app.app.test_client() as client:
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "security-test-password"},
            headers={"Host": "127.0.0.1"},
        )
        assert response.status_code == 200
        csrf = response.get_json()["csrf_token"]
        yield client, {"Host": "127.0.0.1", "X-CSRF-Token": csrf}
    mintora_security.RATE_LIMIT_DB = old["RATE_LIMIT_DB"]
    mintora_app.DB_PATH = old["DB_PATH"]
    mintora_app.OFFICES_CONFIG = old["OFFICES_CONFIG"]
    mintora_app.UPLOAD_DIR = old["UPLOAD_DIR"]
    mintora_app.OUTPUT_DIR = old["OUTPUT_DIR"]
    mintora_app.PLATFORM_ADMIN_DB_PATH = old["PLATFORM_ADMIN_DB_PATH"]
    for key in ("SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD_HASH", "TESTING"):
        mintora_app.app.config[key] = old[key]


def test_numeric_route_ids_reject_overflow_and_non_ascii_digits(secured_client):
    client, headers = secured_client
    huge = client.get("/api/tasks/9223372036854775808/result", headers=headers)
    arabic = client.get("/api/tasks/٣/log", headers=headers)
    wide = client.get("/api/tasks/２/log", headers=headers)
    assert huge.status_code == 404
    assert arabic.status_code == 404
    assert wide.status_code == 404


@pytest.mark.parametrize("body", [b"[]", b"123", b'"text"', b"null", b"{", b'{"task":1e999}'])
def test_non_object_or_malformed_json_never_causes_server_error(secured_client, body):
    client, headers = secured_client
    response = client.post(
        "/api/voice",
        data=body,
        content_type="application/json",
        headers=headers,
    )
    assert response.status_code in (200, 400, 413, 422)
    assert response.status_code < 500


def test_ai_prompt_fields_have_a_hard_length_limit(secured_client):
    client, headers = secured_client
    response = client.post(
        "/api/manager/route",
        json={"task": "x" * (mintora_security.MAX_TEXT_CHARS + 1)},
        headers=headers,
    )
    assert response.status_code == 413


def test_host_and_cross_origin_mutations_are_rejected(secured_client):
    client, headers = secured_client
    bad_host = client.get("/api/tasks", headers={"Host": "attacker.example"})
    assert bad_host.status_code == 400
    cross_origin = client.post(
        "/api/voice",
        json={"text": "test"},
        headers={**headers, "Origin": "https://attacker.example"},
    )
    assert cross_origin.status_code == 403


def test_api_security_headers_and_private_cache_policy(secured_client):
    client, headers = secured_client
    response = client.get("/api/auth/session", headers=headers)
    assert response.headers.get("X-Content-Type-Options") == "nosniff"
    assert response.headers.get("X-Frame-Options") == "DENY"
    assert response.headers.get("Referrer-Policy")
    assert response.headers.get("Cross-Origin-Resource-Policy") == "same-origin"
    assert "no-store" in response.headers.get("Cache-Control", "")


def test_write_rate_limit_returns_429(secured_client, monkeypatch):
    client, headers = secured_client
    monkeypatch.setattr(mintora_security, "WRITE_LIMIT", 1)
    first = client.post("/api/voice", json={"text": "one"}, headers=headers)
    second = client.post("/api/voice", json={"text": "two"}, headers=headers)
    assert first.status_code < 500
    assert second.status_code == 429


def test_json_cleaner_coerces_wrong_scalar_types_and_strips_label_controls():
    cleaned = mintora_security._clean_json({
        "task": ["unexpected", "list"],
        "provider": {"name": "gemini"},
        "specialty": "team\r\n\u202eadmin\u200b",
    })
    assert isinstance(cleaned["task"], str)
    assert isinstance(cleaned["provider"], str)
    assert "\r" not in cleaned["specialty"]
    assert "\n" not in cleaned["specialty"]
    assert "\u202e" not in cleaned["specialty"]
    assert "\u200b" not in cleaned["specialty"]

def test_active_uploaded_content_is_downloaded_and_storage_path_is_confined(secured_client, tmp_path):
    client, headers = secured_client
    active_file = tmp_path / "uploads" / "sample.html"
    active_file.parent.mkdir(parents=True, exist_ok=True)
    active_file.write_text("<script>alert(1)</script>", encoding="utf-8")
    with mintora_app.db() as conn:
        cur = conn.execute(
            "INSERT INTO attachments (task_id, name, ext, kind, path, size, created_at) "
            "VALUES (NULL, ?, ?, ?, ?, ?, ?)",
            ("sample.html", "html", "text", str(active_file), active_file.stat().st_size, mintora_app.now_iso()),
        )
        file_id = cur.lastrowid
    response = client.get(f"/api/files/attachment/{file_id}", headers=headers)
    assert response.status_code == 200
    assert "attachment" in response.headers.get("Content-Disposition", "").lower()
    assert "sandbox" in response.headers.get("Content-Security-Policy", "")

    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    with mintora_app.db() as conn:
        cur = conn.execute(
            "INSERT INTO attachments (task_id, name, ext, kind, path, size, created_at) "
            "VALUES (NULL, ?, ?, ?, ?, ?, ?)",
            ("outside.txt", "txt", "text", str(outside), outside.stat().st_size, mintora_app.now_iso()),
        )
        outside_id = cur.lastrowid
    rejected = client.get(f"/api/files/attachment/{outside_id}", headers=headers)
    assert rejected.status_code == 404


def test_upload_rejects_fake_media_signature(secured_client):
    client, headers = secured_client
    response = client.post(
        "/api/upload",
        data={"files": (io.BytesIO(b"<script>alert(1)</script>"), "fake.png")},
        headers=headers,
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert not (response.get_json() or {}).get("files")



def test_login_failures_are_shared_across_workers_by_client_address(secured_client):
    client, _headers = secured_client
    for _ in range(mintora_security._AUTH_MAX_FAILURES):
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "wrong-password"},
            headers={"Host": "127.0.0.1"},
        )
        assert response.status_code == 401
    blocked = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "security-test-password"},
        headers={"Host": "127.0.0.1"},
    )
    assert blocked.status_code == 429


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="requires fork")
def test_write_rate_limit_is_shared_between_worker_processes(tmp_path):
    ctx = multiprocessing.get_context("fork")
    db_path = str(tmp_path / "shared-rate-limit.sqlite3")
    barrier = ctx.Barrier(2)
    results = ctx.Queue()
    workers = [
        ctx.Process(target=_consume_shared_rate_slot, args=(db_path, barrier, results))
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    outcomes = [results.get(timeout=15), results.get(timeout=15)]
    for worker in workers:
        worker.join(timeout=15)
        assert worker.exitcode == 0
    assert sorted(outcomes) == [False, True]


def test_upload_rejects_and_removes_file_when_malware_scanner_flags_it(secured_client, tmp_path, monkeypatch):
    client, headers = secured_client
    monkeypatch.setattr(
        mintora_app, "scan_uploaded_file",
        lambda _path: {"clean": False, "status": "infected", "error": "malware detected"},
    )
    response = client.post(
        "/api/upload",
        data={"files": (io.BytesIO(b"%PDF-1.7 safe-looking header"), "suspicious.pdf")},
        headers=headers,
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert "malware detected" in response.get_json()["error"]
    upload_dir = tmp_path / "uploads"
    assert not list(upload_dir.glob("*")) if upload_dir.exists() else True
    with mintora_app.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0] == 0


def test_upload_enforces_per_file_size_limit_before_storage(secured_client, monkeypatch):
    client, headers = secured_client
    monkeypatch.setenv("MINTORA_MAX_UPLOAD_FILE_BYTES", "8")
    monkeypatch.setenv("MINTORA_MAX_UPLOAD_TOTAL_BYTES", "100")
    monkeypatch.setenv("MINTORA_UPLOAD_SCAN_MODE", "off")
    response = client.post(
        "/api/upload",
        data={"files": (io.BytesIO(b"%PDF-1.7 larger-than-limit"), "large.pdf")},
        headers=headers,
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert "حجم الملف" in response.get_json()["error"]
    with mintora_app.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0] == 0


def test_upload_enforces_aggregate_size_limit_before_saving_any_file(secured_client, monkeypatch):
    client, headers = secured_client
    monkeypatch.setenv("MINTORA_MAX_UPLOAD_FILE_BYTES", "100")
    monkeypatch.setenv("MINTORA_MAX_UPLOAD_TOTAL_BYTES", "20")
    monkeypatch.setenv("MINTORA_UPLOAD_SCAN_MODE", "off")
    response = client.post(
        "/api/upload",
        data={"files": [
            (io.BytesIO(b"%PDF-1.7 first"), "first.pdf"),
            (io.BytesIO(b"%PDF-1.7 second"), "second.pdf"),
        ]},
        headers=headers,
        content_type="multipart/form-data",
    )
    assert response.status_code == 413
    with mintora_app.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0] == 0


def test_html_content_security_policy_blocks_inline_scripts_and_styles(secured_client):
    client, _headers = secured_client
    response = client.get("/", headers={"Host": "127.0.0.1"})
    assert response.status_code == 200
    policy = response.headers.get("Content-Security-Policy", "")
    assert "script-src 'self'" in policy
    assert "style-src 'self'" in policy
    assert "'unsafe-inline'" not in policy



def test_tools_api_exposes_only_capability_counts_not_internal_tool_names(secured_client):
    import json

    client, headers = secured_client
    response = client.get("/api/tools", headers=headers)
    assert response.status_code == 200
    payload = json.dumps(response.get_json(), ensure_ascii=False).lower()
    for internal_name in (
        "ruff", "py_compile", "bandit", "semgrep", "sympy",
        "cantools", "pandas", "ffmpeg", "pillow", "install",
    ):
        assert internal_name not in payload
    for office_tools in response.get_json()["tools"].values():
        assert set(office_tools) == {"count", "available_count"}


def test_task_log_api_masks_historical_internal_tool_names(secured_client):
    client, headers = secured_client
    with mintora_app.db() as conn:
        mintora_app.log_event(
            conn, None, "tool_run", "منفذ المهام",
            "Bandit على customer.docx; pip install bandit",
        )
        mintora_app.log_event(
            conn, None, "tool_missing", "منفذ المهام",
            "أداة Ruff مش منزّلة: pip install ruff",
        )

    response = client.get("/api/log", headers=headers)
    assert response.status_code == 200
    events = response.get_json()["events"]
    tool_events = [item for item in events if item["event"] in {"tool_run", "tool_missing"}]
    assert len(tool_events) == 2
    assert all("bandit" not in item["detail"].lower() for item in tool_events)
    assert all("ruff" not in item["detail"].lower() for item in tool_events)
    assert all("pip install" not in item["detail"].lower() for item in tool_events)
