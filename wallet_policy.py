"""External commercial-policy approval state for Mintora wallet/OpenRouter.

The active policy JSON and workflow state live outside the application source tree.
This module never changes wallet balances or executes financial transactions.
"""
from __future__ import annotations

import json
import os
import fcntl
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def policy_path():
    return Path(os.environ.get("MINTORA_OPENROUTER_POLICY_PATH", "/etc/mintora/openrouter_policy.json"))


def state_path():
    return Path(os.environ.get("MINTORA_WALLET_POLICY_DB_PATH", "/var/lib/mintora/wallet_policy.sqlite3"))


def _connect(path=None):
    target = Path(path) if path else state_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(target), timeout=15)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=FULL")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS wallet_policy_proposals (
            proposal_id TEXT PRIMARY KEY,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending_gm','approved','rejected')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            decided_by TEXT,
            decided_at TEXT,
            policy_version INTEGER
        );
        CREATE TABLE IF NOT EXISTS wallet_policy_acceptances (
            tenant_id TEXT NOT NULL,
            policy_version INTEGER NOT NULL,
            accepted_by TEXT NOT NULL,
            accepted_at TEXT NOT NULL,
            PRIMARY KEY(tenant_id, policy_version)
        );
        CREATE TABLE IF NOT EXISTS wallet_policy_publication_journal (
            publication_id TEXT PRIMARY KEY,
            proposal_id TEXT NOT NULL UNIQUE,
            target_path TEXT NOT NULL UNIQUE,
            previous_policy_bytes BLOB,
            previous_policy_mode INTEGER NOT NULL DEFAULT 384,
            created_at TEXT NOT NULL,
            FOREIGN KEY(proposal_id) REFERENCES wallet_policy_proposals(proposal_id)
        );
        CREATE TABLE IF NOT EXISTS wallet_policy_audit_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            proposal_id TEXT,
            tenant_id TEXT,
            event_type TEXT NOT NULL,
            actor_user_id TEXT NOT NULL,
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS wallet_policy_audit_no_update
            BEFORE UPDATE ON wallet_policy_audit_events
            BEGIN SELECT RAISE(ABORT, 'wallet policy audit log is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS wallet_policy_audit_no_delete
            BEFORE DELETE ON wallet_policy_audit_events
            BEGIN SELECT RAISE(ABORT, 'wallet policy audit log is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS wallet_policy_acceptance_no_update
            BEFORE UPDATE ON wallet_policy_acceptances
            BEGIN SELECT RAISE(ABORT, 'wallet policy acceptance is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS wallet_policy_acceptance_no_delete
            BEFORE DELETE ON wallet_policy_acceptances
            BEGIN SELECT RAISE(ABORT, 'wallet policy acceptance is immutable'); END;
    """)
    return conn


@contextmanager
def _publication_lock(db_path=None):
    target = Path(str(db_path) if db_path else state_path()).resolve()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = str(target) + ".publication.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.chmod(lock_path, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _read_policy_file(target):
    target = Path(target)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"configured": False, "version": 0, "status": "not_configured"}
    except (OSError, ValueError) as exc:
        raise ValueError("ملف السياسة التجارية الخارجي غير صالح أو غير قابل للقراءة.") from exc
    if not isinstance(data, dict) or isinstance(data.get("version"), bool) or not isinstance(data.get("version"), int):
        raise ValueError("بنية ملف السياسة التجارية غير صالحة.")
    data.setdefault("policy_version_id", f"wallet-policy-v{data['version']}")
    return {"configured": True, **data, "status": "active"}


def _recover_pending_policy_publications_locked(file_path=None, db_path=None):
    target = Path(file_path) if file_path else policy_path()
    canonical_target = str(target.resolve())
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """SELECT j.*, p.status AS proposal_status
               FROM wallet_policy_publication_journal AS j
               LEFT JOIN wallet_policy_proposals AS p ON p.proposal_id=j.proposal_id
               WHERE j.target_path=? ORDER BY j.created_at""",
            (canonical_target,),
        ).fetchall()
    finally:
        conn.close()
    for row in rows:
        if row["proposal_status"] != "pending_gm":
            raise RuntimeError(
                "سجل نشر سياسة غير متسق مع حالة الطلب؛ تم إيقاف قراءة السياسة ويلزم فحص يدوي."
            )
        try:
            previous = row["previous_policy_bytes"]
            if previous is not None:
                previous = bytes(previous)
            _restore_policy_file(target, previous, int(row["previous_policy_mode"]))
            conn = _connect(db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = conn.execute(
                    "SELECT proposal_id FROM wallet_policy_publication_journal WHERE publication_id=?",
                    (row["publication_id"],),
                ).fetchone()
                if current:
                    conn.execute(
                        """INSERT INTO wallet_policy_audit_events
                           (proposal_id,event_type,actor_user_id,details_json,created_at)
                           VALUES(?,'policy_publication_recovered','system',?,?)""",
                        (
                            row["proposal_id"],
                            json.dumps({
                                "publication_id": row["publication_id"],
                                "action": "restored_previous_policy",
                            }, sort_keys=True),
                            _now(),
                        ),
                    )
                    conn.execute(
                        "DELETE FROM wallet_policy_publication_journal WHERE publication_id=?",
                        (row["publication_id"],),
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            raise RuntimeError(
                "تعذرت استعادة ملف السياسة من سجل الاسترداد؛ تم إيقاف استخدام السياسة قبل أي تنفيذ مالي."
            ) from exc
    return len(rows)


def recover_pending_policy_publications(file_path=None, *, db_path=None):
    with _publication_lock(db_path):
        return _recover_pending_policy_publications_locked(file_path, db_path)


def load_active_policy(path=None, *, db_path=None):
    # A caller-supplied standalone file path has no implied state database.
    # Production callers use the configured default paths or pass db_path explicitly.
    if path is not None and db_path is None:
        return _read_policy_file(Path(path))
    if db_path is None and not state_path().exists() and not policy_path().exists():
        # An entirely unconfigured installation has no journal to recover.
        return _read_policy_file(policy_path())
    with _publication_lock(db_path):
        _recover_pending_policy_publications_locked(path, db_path)
        return _read_policy_file(Path(path) if path else policy_path())


def _validate_payload(payload):
    if not isinstance(payload, dict):
        raise ValueError("بيانات السياسة مطلوبة.")
    title = str(payload.get("title") or "").strip()
    summary = str(payload.get("summary") or "").strip()
    models = payload.get("affected_models")
    margin = payload.get("service_margin_percent")
    conversion = payload.get("usd_to_mintora_units_rate")
    if not title or len(title) > 160 or not summary or len(summary) > 2000:
        raise ValueError("عنوان التحديث وملخصه مطلوبان وبحدود الطول المسموح.")
    if not isinstance(models, list) or not models or len(models) > 500:
        raise ValueError("حدد موديلًا واحدًا على الأقل ضمن الموديلات المتأثرة.")
    clean_models = []
    for item in models:
        model = str(item or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,160}", model):
            raise ValueError("يوجد اسم موديل غير صالح.")
        if model not in clean_models:
            clean_models.append(model)
    if margin is not None:
        if isinstance(margin, bool) or not isinstance(margin, (int, float)) or not 0 <= margin <= 100:
            raise ValueError("نسبة هامش الخدمة يجب أن تكون بين صفر و100 أو تترك دون تحديد.")
        margin = float(margin)
    if conversion is not None:
        if isinstance(conversion, bool) or not isinstance(conversion, (int, float)) or not 0 < conversion < float("inf"):
            raise ValueError("معدل تحويل الدولار إلى وحدات Mintora يجب أن يكون رقمًا موجبًا أو يترك دون تحديد.")
        conversion = float(conversion)
    effective_at = str(payload.get("effective_at") or "").strip()
    if len(effective_at) > 40:
        raise ValueError("تاريخ السريان غير صالح.")
    def clean_snapshot(name):
        rows = payload.get(name) or []
        if not isinstance(rows, list) or len(rows) > 500:
            raise ValueError("لقطة الأسعار المرجعية غير صالحة.")
        result = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            model = str(row.get("model") or "").strip()
            prompt = row.get("prompt_usd_per_million")
            completion = row.get("completion_usd_per_million")
            if model not in clean_models:
                raise ValueError("كل سعر في اللقطة يجب أن يخص موديلًا موجودًا في قائمة الموديلات المتأثرة.")
            if any(existing["model"] == model for existing in result):
                raise ValueError("لا تكرر نفس الموديل في لقطة الأسعار.")
            if isinstance(prompt, bool) or isinstance(completion, bool):
                raise ValueError("أسعار المزود المرجعية غير صالحة.")
            try:
                prompt = float(prompt)
                completion = float(completion)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("أسعار المزود المرجعية غير صالحة.") from exc
            if not (0 <= prompt < float("inf") and 0 <= completion < float("inf")):
                raise ValueError("أسعار المزود المرجعية غير صالحة.")
            source = str(row.get("source") or "openrouter_live_model_catalog").strip()
            if source not in ("openrouter_live_model_catalog", "platform_admin_manual_rate"):
                raise ValueError("مصدر تسعير الموديل غير معتمد.")
            if source == "platform_admin_manual_rate" and "/" in model:
                raise ValueError("موديلات OpenRouter يجب أن تستخدم السعر المرجعي الحي من كتالوج المزود.")
            result.append({
                "model": model,
                "prompt_usd_per_million": prompt,
                "completion_usd_per_million": completion,
                "source": source,
            })
        return result
    return {
        "title": title,
        "summary": summary,
        "affected_models": clean_models,
        "service_margin_percent": margin,
        "usd_to_mintora_units_rate": conversion,
        "effective_at": effective_at,
        "pricing_snapshot_at": str(payload.get("pricing_snapshot_at") or "")[:40],
        "model_price_snapshot": clean_snapshot("model_price_snapshot"),
        "previous_model_price_snapshot": clean_snapshot("previous_model_price_snapshot"),
        "daily_free_requests_per_tenant": 1,
        "shared_free_pool": True,
        "automatic_fallback": False,
        "automatic_model_switch": False,
        "automatic_financial_action": False,
        "requires_customer_acceptance": True,
        "pricing_application_enabled": False,
    }


def create_policy_proposal(payload, actor_user_id, *, db_path=None):
    clean = _validate_payload(payload)
    actor = str(actor_user_id or "").strip()
    if not actor:
        raise ValueError("هوية المدير العام مطلوبة.")
    proposal_id = uuid4().hex
    conn = _connect(db_path)
    try:
        conn.execute(
            "INSERT INTO wallet_policy_proposals(proposal_id,payload_json,status,created_by,created_at) VALUES(?,?,?,?,?)",
            (proposal_id, json.dumps(clean, ensure_ascii=False, sort_keys=True), "pending_gm", actor, _now()),
        )
        conn.execute(
            """INSERT INTO wallet_policy_audit_events
               (proposal_id,tenant_id,event_type,actor_user_id,details_json,created_at)
               VALUES(?,?,'proposal_created',?,?,?)""",
            (proposal_id, actor.split(":", 1)[0] if ":" in actor else None,
             actor, json.dumps({"title": clean["title"], "affected_models": clean["affected_models"]}, sort_keys=True), _now()),
        )
        conn.commit()
    finally:
        conn.close()
    return proposal_id


def list_policy_proposals(*, db_path=None, limit=50):
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM wallet_policy_proposals ORDER BY created_at DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
        return [{
            "proposal_id": row["proposal_id"],
            "payload": json.loads(row["payload_json"]),
            "status": row["status"],
            "created_by": row["created_by"],
            "created_at": row["created_at"],
            "decided_by": row["decided_by"],
            "decided_at": row["decided_at"],
            "policy_version": row["policy_version"],
        } for row in rows]
    finally:
        conn.close()


def _fsync_directory(directory):
    try:
        fd = os.open(str(directory), getattr(os, "O_DIRECTORY", 0) | os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write_policy(target, content, mode=0o600):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=".mintora-policy-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, mode)
        os.replace(temp_name, target)
        _fsync_directory(target.parent)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def _restore_policy_file(target, previous_bytes, previous_mode):
    target = Path(target)
    if previous_bytes is None:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        _fsync_directory(target.parent)
        return
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=".mintora-policy-restore-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(previous_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, previous_mode or 0o600)
        os.replace(temp_name, target)
        _fsync_directory(target.parent)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def decide_policy_proposal(proposal_id, actor_user_id, *, approve, file_path=None, db_path=None):
    actor = str(actor_user_id or "").strip()
    if not actor or not isinstance(approve, bool):
        raise ValueError("هوية المدير العام وقرار الاعتماد مطلوبان.")
    target = Path(file_path) if file_path else policy_path()
    with _publication_lock(db_path):
        _recover_pending_policy_publications_locked(target, db_path)
        conn = _connect(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM wallet_policy_proposals WHERE proposal_id=?",
                (str(proposal_id),),
            ).fetchone()
            if not row or row["status"] != "pending_gm":
                raise ValueError("طلب السياسة غير موجود أو سبق اتخاذ قرار بشأنه.")
            version = None
            policy = None
            previous_policy_bytes = None
            previous_policy_mode = 0o600
            if approve:
                active = _read_policy_file(target)
                version = int(active.get("version") or 0) + 1
                payload = json.loads(row["payload_json"])
                priced_models = {
                    str(item.get("model") or "")
                    for item in (payload.get("model_price_snapshot") or [])
                    if isinstance(item, dict)
                }
                openrouter_models = {
                    str(model) for model in (payload.get("affected_models") or [])
                    if "/" in str(model)
                }
                tariff_complete = (
                    payload.get("usd_to_mintora_units_rate") is not None
                    and payload.get("service_margin_percent") is not None
                    and openrouter_models.issubset(priced_models)
                )
                policy = {
                    **payload,
                    "pricing_application_enabled": bool(tariff_complete),
                    "version": version,
                    "policy_version_id": f"wallet-policy-v{version}-{uuid4().hex[:12]}",
                    "approved_by": actor,
                    "approved_at": _now(),
                    "source": "general_manager_approval",
                }
                try:
                    previous_policy_bytes = target.read_bytes()
                    previous_policy_mode = target.stat().st_mode & 0o777
                except FileNotFoundError:
                    previous_policy_bytes = None
                serialized_policy = json.dumps(
                    policy, ensure_ascii=False, indent=2, sort_keys=True,
                ) + "\n"
                conn.execute(
                    """INSERT INTO wallet_policy_publication_journal
                       (publication_id,proposal_id,target_path,previous_policy_bytes,previous_policy_mode,created_at)
                       VALUES(?,?,?,?,?,?)""",
                    (
                        uuid4().hex, str(proposal_id), str(target.resolve()),
                        previous_policy_bytes, previous_policy_mode, _now(),
                    ),
                )
                conn.commit()
                # The durable journal is committed before the external file is replaced.
                _atomic_write_policy(target, serialized_policy, 0o600)
                conn.execute("BEGIN IMMEDIATE")

            status = "approved" if approve else "rejected"
            decided_at = _now()
            cursor = conn.execute(
                """UPDATE wallet_policy_proposals
                   SET status=?,decided_by=?,decided_at=?,policy_version=?
                   WHERE proposal_id=? AND status='pending_gm'""",
                (status, actor, decided_at, version, str(proposal_id)),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("تعذر تثبيت قرار السياسة؛ لم يعد الطلب معلقًا.")
            conn.execute(
                """INSERT INTO wallet_policy_audit_events
                   (proposal_id,event_type,actor_user_id,details_json,created_at)
                   VALUES(?, 'proposal_' || ?, ?, ?, ?)""",
                (
                    str(proposal_id), status, actor,
                    json.dumps({
                        "policy_version": version,
                        "policy_version_id": policy.get("policy_version_id") if approve else None,
                    }, sort_keys=True),
                    decided_at,
                ),
            )
            if approve:
                conn.execute(
                    "DELETE FROM wallet_policy_publication_journal WHERE proposal_id=?",
                    (str(proposal_id),),
                )
            conn.commit()
            return {"proposal_id": str(proposal_id), "status": status, "policy_version": version}
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            # A committed journal is the recovery authority. If final approval did not
            # atomically remove it, recovery restores the prior file and leaves the proposal pending.
            try:
                _recover_pending_policy_publications_locked(target, db_path)
            except Exception as recovery_error:
                raise RuntimeError(
                    "تعذر استرداد نشر السياسة؛ تم إيقاف استخدامها ويلزم فحص يدوي قبل أي تنفيذ مالي."
                ) from recovery_error
            raise
        finally:
            conn.close()


def tenant_policy_status(tenant_id, *, file_path=None, db_path=None):
    tenant = str(tenant_id or "").strip()
    policy = load_active_policy(file_path, db_path=db_path)
    if not tenant or not policy.get("configured"):
        return {"policy": policy, "accepted": not policy.get("configured"), "acceptance_required": False}
    if not policy.get("requires_customer_acceptance"):
        return {"policy": policy, "accepted": True, "acceptance_required": False}
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT 1 FROM wallet_policy_acceptances WHERE tenant_id=? AND policy_version=?",
            (tenant, int(policy["version"])),
        ).fetchone()
    finally:
        conn.close()
    accepted = row is not None
    return {"policy": policy, "accepted": accepted, "acceptance_required": not accepted}


def accept_tenant_policy(tenant_id, policy_version, actor_user_id, *, file_path=None, db_path=None):
    tenant = str(tenant_id or "").strip()
    actor = str(actor_user_id or "").strip()
    policy = load_active_policy(file_path, db_path=db_path)
    if not tenant or not actor or not policy.get("configured"):
        raise ValueError("لا توجد سياسة معتمدة متاحة لقبولها.")
    if isinstance(policy_version, bool) or int(policy_version) != int(policy["version"]):
        raise ValueError("إصدار السياسة تغيّر؛ حدّث الصفحة وراجع السياسة الحالية.")
    conn = _connect(db_path)
    try:
        accepted_at = _now()
        cursor = conn.execute(
            "INSERT OR IGNORE INTO wallet_policy_acceptances(tenant_id,policy_version,accepted_by,accepted_at) VALUES(?,?,?,?)",
            (tenant, int(policy["version"]), actor, accepted_at),
        )
        if cursor.rowcount:
            conn.execute(
                """INSERT INTO wallet_policy_audit_events
                   (tenant_id,event_type,actor_user_id,details_json,created_at)
                   VALUES(?,'customer_policy_accepted',?,?,?)""",
                (tenant, actor, json.dumps({
                    "policy_version": int(policy["version"]),
                    "policy_version_id": policy.get("policy_version_id"),
                }, sort_keys=True), accepted_at),
            )
        conn.commit()
    finally:
        conn.close()
    return {"accepted": True, "policy_version": int(policy["version"])}
