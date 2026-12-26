from flask import session

import app as mintora_app


def _seed_tasks(db_path, count):
    mintora_app.init_db(str(db_path))
    with mintora_app.db() as conn:
        for index in range(count):
            conn.execute(
                """INSERT INTO tasks
                   (title, description, status, progress, stage, created_at)
                   VALUES (?, ?, 'new', 0, 'received', ?)""",
                (f"Task {index + 1}", "pagination test", mintora_app.now_iso()),
            )


def test_task_list_returns_descending_keyset_pages(tmp_path, monkeypatch):
    db_path = tmp_path / "task-pages.sqlite3"
    monkeypatch.setattr(mintora_app, "DB_PATH", str(db_path))
    _seed_tasks(db_path, 5)

    with mintora_app.app.test_request_context("/api/tasks?limit=2"):
        session["tenant_id"] = "legacy"
        session["tenant_role"] = "superadmin"
        first = mintora_app.list_tasks().get_json()
    assert [item["id"] for item in first["tasks"]] == [5, 4]
    assert first["has_more"] is True
    assert first["next_cursor"] == 4
    assert first["limit"] == 2

    with mintora_app.app.test_request_context(
        f"/api/tasks?limit=2&before_id={first['next_cursor']}"
    ):
        session["tenant_id"] = "legacy"
        session["tenant_role"] = "superadmin"
        second = mintora_app.list_tasks().get_json()
    assert [item["id"] for item in second["tasks"]] == [3, 2]
    assert second["has_more"] is True
    assert second["next_cursor"] == 2

    with mintora_app.app.test_request_context(
        f"/api/tasks?limit=2&before_id={second['next_cursor']}"
    ):
        session["tenant_id"] = "legacy"
        session["tenant_role"] = "superadmin"
        third = mintora_app.list_tasks().get_json()
    assert [item["id"] for item in third["tasks"]] == [1]
    assert third["has_more"] is False
    assert third["next_cursor"] is None


def test_task_list_rejects_non_positive_cursor_and_caps_page_size(tmp_path, monkeypatch):
    db_path = tmp_path / "task-pages-validation.sqlite3"
    monkeypatch.setattr(mintora_app, "DB_PATH", str(db_path))
    _seed_tasks(db_path, 3)

    with mintora_app.app.test_request_context("/api/tasks?before_id=0"):
        session["tenant_id"] = "legacy"
        session["tenant_role"] = "superadmin"
        _response, status = mintora_app.list_tasks()
    assert status == 400

    with mintora_app.app.test_request_context("/api/tasks?limit=10000"):
        session["tenant_id"] = "legacy"
        session["tenant_role"] = "superadmin"
        data = mintora_app.list_tasks().get_json()
    assert data["limit"] == 100
    assert len(data["tasks"]) == 3
