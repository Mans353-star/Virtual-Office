from concurrent.futures import ThreadPoolExecutor
import multiprocessing
import os

import app as mintora_app


def _insert_task(conn, title, status, stage, worker_id=None, lease_expires_at=None):
    cursor = conn.execute(
        """INSERT INTO tasks
           (title, description, status, progress, stage, worker_id, lease_expires_at, created_at)
           VALUES (?, ?, ?, 0, ?, ?, ?, ?)""",
        (
            title,
            "runtime lease test",
            status,
            stage,
            worker_id,
            lease_expires_at,
            mintora_app.now_iso(),
        ),
    )
    return cursor.lastrowid


def _insert_pending_reservation(conn, task_id):
    conn.execute(
        """INSERT INTO ai_token_reservations
           (budget_day, task_id, agent_role, model, input_tokens, output_tokens,
            reserved_tokens, media_bytes, created_at, state)
           VALUES ('2099-01-01', ?, 'manager', 'test-model', 10, 10, 20, 0, ?, 'pending')""",
        (task_id, mintora_app.now_iso()),
    )


def test_task_claim_is_atomic_across_independent_database_connections(tmp_path, monkeypatch):
    db_path = tmp_path / "runtime.sqlite3"
    monkeypatch.setattr(mintora_app, "DB_PATH", str(db_path))
    mintora_app.init_db(str(db_path))
    with mintora_app.db() as conn:
        task_id = _insert_task(conn, "claim-race", "new", "received")

    def claim(worker_id):
        return mintora_app.claim_task_execution(task_id, worker_id, now=1000)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ("worker-a", "worker-b")))

    assert sorted(results) == [False, True]
    with mintora_app.db() as conn:
        row = conn.execute(
            "SELECT status, worker_id, lease_expires_at FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone()
    assert row["status"] == "working"
    assert row["worker_id"] in ("worker-a", "worker-b")
    assert row["lease_expires_at"] == 1000 + mintora_app.TASK_LEASE_SECONDS


def test_only_current_worker_can_renew_or_release_a_lease(tmp_path, monkeypatch):
    db_path = tmp_path / "runtime.sqlite3"
    monkeypatch.setattr(mintora_app, "DB_PATH", str(db_path))
    mintora_app.init_db(str(db_path))
    with mintora_app.db() as conn:
        task_id = _insert_task(conn, "lease-owner", "new", "received")

    assert mintora_app.claim_task_execution(task_id, "worker-a", now=1000)
    assert not mintora_app.renew_task_lease(task_id, "worker-b", now=1010)
    assert mintora_app.renew_task_lease(task_id, "worker-a", now=1010)
    assert not mintora_app.release_task_lease(task_id, "worker-b")
    assert mintora_app.release_task_lease(task_id, "worker-a")
    with mintora_app.db() as conn:
        row = conn.execute(
            "SELECT worker_id, lease_expires_at FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone()
    assert row["worker_id"] is None
    assert row["lease_expires_at"] is None


def test_recovery_preserves_live_workers_and_releases_only_stale_task_reservations(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "runtime.sqlite3"
    monkeypatch.setattr(mintora_app, "DB_PATH", str(db_path))
    mintora_app.init_db(str(db_path))
    with mintora_app.db() as conn:
        live_id = _insert_task(conn, "live-task", "working", "planning", "worker-live", 1100)
        stale_id = _insert_task(conn, "stale-task", "working", "execution", "worker-dead", 999)
        _insert_pending_reservation(conn, live_id)
        _insert_pending_reservation(conn, stale_id)

    assert mintora_app.recover_interrupted(now=1000) == 1

    with mintora_app.db() as conn:
        live = conn.execute(
            "SELECT status, stage, worker_id, lease_expires_at FROM tasks WHERE id=?",
            (live_id,),
        ).fetchone()
        stale = conn.execute(
            "SELECT status, stage, worker_id, lease_expires_at FROM tasks WHERE id=?",
            (stale_id,),
        ).fetchone()
        reservation_states = {
            row["task_id"]: row["state"]
            for row in conn.execute(
                "SELECT task_id, state FROM ai_token_reservations"
            ).fetchall()
        }
        stale_events = conn.execute(
            "SELECT event FROM task_log WHERE task_id=? ORDER BY id",
            (stale_id,),
        ).fetchall()

    assert live["status"] == "working"
    assert live["stage"] == "planning"
    assert live["worker_id"] == "worker-live"
    assert live["lease_expires_at"] == 1100
    assert stale["status"] == "new"
    assert stale["stage"] == "failed"
    assert stale["worker_id"] is None
    assert stale["lease_expires_at"] is None
    assert reservation_states[live_id] == "pending"
    assert reservation_states[stale_id] == "released"
    assert [row["event"] for row in stale_events] == ["pipeline_failed"]


def test_legacy_working_task_without_lease_is_recovered(tmp_path, monkeypatch):
    db_path = tmp_path / "runtime.sqlite3"
    monkeypatch.setattr(mintora_app, "DB_PATH", str(db_path))
    mintora_app.init_db(str(db_path))
    with mintora_app.db() as conn:
        task_id = _insert_task(conn, "legacy-working", "working", "planning")

    assert mintora_app.recover_interrupted(now=1000) == 1
    with mintora_app.db() as conn:
        row = conn.execute(
            "SELECT status, stage FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone()
    assert row["status"] == "new"
    assert row["stage"] == "failed"


def _claim_from_forked_worker(task_id, worker_id, barrier, results):
    barrier.wait(timeout=10)
    results.put(mintora_app.claim_task_execution(task_id, worker_id, now=1000))


def test_separate_worker_processes_cannot_claim_the_same_task(tmp_path, monkeypatch):
    if os.name == "nt":
        return
    db_path = tmp_path / "runtime.sqlite3"
    monkeypatch.setattr(mintora_app, "DB_PATH", str(db_path))
    mintora_app.init_db(str(db_path))
    with mintora_app.db() as conn:
        task_id = _insert_task(conn, "process-claim-race", "new", "received")

    context = multiprocessing.get_context("fork")
    barrier = context.Barrier(2)
    results = context.Queue()
    workers = [
        context.Process(
            target=_claim_from_forked_worker,
            args=(task_id, worker_id, barrier, results),
        )
        for worker_id in ("process-a", "process-b")
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=15)
    assert all(not worker.is_alive() and worker.exitcode == 0 for worker in workers)
    assert sorted((results.get(timeout=2), results.get(timeout=2))) == [False, True]
