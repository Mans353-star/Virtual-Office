"""Append-only Mintora unit ledger with tenant isolation and manual funding approval.

This module never contacts a payment provider. External deposits and customer transfers
are recorded only after an authorized platform operator confirms the receipt.
"""
from __future__ import annotations

import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone


MAX_LEDGER_AMOUNT = 10**15


def _strict_int(value, field_name):
    raw = "" if value is None else str(value).strip()
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", raw):
        raise ValueError(f"{field_name} must be a whole integer")
    return int(raw)


class WalletInsufficientBalance(ValueError):
    """Raised when an account cannot cover a requested reservation or transfer."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _connect(path):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15, isolation_level=None)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        if conn.in_transaction:
            conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def init_wallet_ledger(path):
    with _connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS wallet_accounts (
                account_id TEXT PRIMARY KEY,
                tenant_id TEXT UNIQUE,
                account_type TEXT NOT NULL CHECK(account_type IN ('platform','tenant','external')),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wallet_transactions (
                transaction_id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                transaction_type TEXT NOT NULL,
                tenant_id TEXT,
                from_account_id TEXT NOT NULL,
                to_account_id TEXT NOT NULL,
                amount_units INTEGER NOT NULL CHECK(amount_units > 0),
                amount_minor INTEGER,
                currency TEXT,
                receipt_ref TEXT,
                actor_user_id TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wallet_entries (
                entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id TEXT NOT NULL REFERENCES wallet_transactions(transaction_id),
                account_id TEXT NOT NULL REFERENCES wallet_accounts(account_id),
                direction TEXT NOT NULL CHECK(direction IN ('debit','credit')),
                amount_units INTEGER NOT NULL CHECK(amount_units > 0),
                created_at TEXT NOT NULL,
                UNIQUE(transaction_id, account_id, direction)
            );
            CREATE TABLE IF NOT EXISTS wallet_reservations (
                reservation_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                task_id INTEGER,
                agent_role TEXT,
                model TEXT,
                reserved_units INTEGER NOT NULL CHECK(reserved_units > 0),
                actual_units INTEGER,
                state TEXT NOT NULL CHECK(state IN ('pending','submitted','settled','released')),
                usage_source TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                usage_event_id TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_wallet_reservations_tenant_state
                ON wallet_reservations(tenant_id, state);
            CREATE TABLE IF NOT EXISTS wallet_topup_requests (
                request_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                currency TEXT NOT NULL,
                receipt_ref TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
                requested_by TEXT,
                requested_at TEXT NOT NULL,
                reviewed_by TEXT,
                reviewed_at TEXT,
                credited_units INTEGER,
                transfer_transaction_id TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_wallet_topups_tenant
                ON wallet_topup_requests(tenant_id, requested_at DESC);
            CREATE TABLE IF NOT EXISTS wallet_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT,
                transaction_id TEXT,
                tenant_id TEXT,
                event_type TEXT NOT NULL,
                actor_user_id TEXT,
                details TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS wallet_entries_no_update
                BEFORE UPDATE ON wallet_entries BEGIN SELECT RAISE(ABORT, 'wallet entries are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS wallet_entries_no_delete
                BEFORE DELETE ON wallet_entries BEGIN SELECT RAISE(ABORT, 'wallet entries are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS wallet_transactions_no_update
                BEFORE UPDATE ON wallet_transactions BEGIN SELECT RAISE(ABORT, 'wallet transactions are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS wallet_transactions_no_delete
                BEFORE DELETE ON wallet_transactions BEGIN SELECT RAISE(ABORT, 'wallet transactions are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS wallet_events_no_update
                BEFORE UPDATE ON wallet_events BEGIN SELECT RAISE(ABORT, 'wallet events are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS wallet_events_no_delete
                BEFORE DELETE ON wallet_events BEGIN SELECT RAISE(ABORT, 'wallet events are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS wallet_tenant_debit_nonnegative
                BEFORE INSERT ON wallet_entries
                WHEN NEW.direction='debit'
                  AND (SELECT account_type FROM wallet_accounts WHERE account_id=NEW.account_id)='tenant'
                  AND (
                    SELECT COALESCE(SUM(CASE WHEN direction='credit' THEN amount_units ELSE -amount_units END),0)
                    FROM wallet_entries WHERE account_id=NEW.account_id
                  ) < NEW.amount_units
                BEGIN SELECT RAISE(ABORT, 'tenant wallet balance cannot become negative'); END;
            """
        )
        reservation_columns = {row[1] for row in conn.execute("PRAGMA table_info(wallet_reservations)")}
        if "policy_version_id" not in reservation_columns:
            conn.execute("ALTER TABLE wallet_reservations ADD COLUMN policy_version_id TEXT NOT NULL DEFAULT ''")
        if "usage_event_id" not in reservation_columns:
            conn.execute("ALTER TABLE wallet_reservations ADD COLUMN usage_event_id TEXT")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_wallet_reservations_usage_event_unique ON wallet_reservations(usage_event_id) WHERE usage_event_id IS NOT NULL")
        conn.executescript("""
            CREATE TRIGGER IF NOT EXISTS wallet_reservation_policy_version_immutable
            BEFORE UPDATE OF policy_version_id ON wallet_reservations
            WHEN OLD.policy_version_id != NEW.policy_version_id
            BEGIN SELECT RAISE(ABORT, 'wallet reservation policy version is immutable'); END;
            CREATE TRIGGER IF NOT EXISTS wallet_reservation_usage_event_immutable
            BEFORE UPDATE OF usage_event_id ON wallet_reservations
            WHEN OLD.usage_event_id IS NOT NULL AND OLD.usage_event_id != NEW.usage_event_id
            BEGIN SELECT RAISE(ABORT, 'wallet reservation usage event id is immutable'); END;
        """)
        conn.execute(
            "INSERT OR IGNORE INTO wallet_accounts(account_id,tenant_id,account_type,created_at) VALUES('platform:reserve','platform','platform',?)",
            (_now(),),
        )
        conn.execute(
            "INSERT OR IGNORE INTO wallet_accounts(account_id,tenant_id,account_type,created_at) VALUES('external:funding','external','external',?)",
            (_now(),),
        )


def _ensure_tenant_account(conn, tenant_id):
    tenant_id = str(tenant_id or "").strip()
    if not tenant_id or len(tenant_id) > 160:
        raise ValueError("tenant_id is required")
    account_id = "tenant:" + tenant_id
    conn.execute(
        "INSERT OR IGNORE INTO wallet_accounts(account_id,tenant_id,account_type,created_at) VALUES(?,?, 'tenant', ?)",
        (account_id, tenant_id, _now()),
    )
    return account_id


def _balance(conn, account_id):
    row = conn.execute(
        """SELECT COALESCE(SUM(CASE WHEN direction='credit' THEN amount_units ELSE -amount_units END),0)
           AS balance FROM wallet_entries WHERE account_id=?""",
        (account_id,),
    ).fetchone()
    return int(row["balance"] or 0)


def tenant_wallet_balance(path, tenant_id):
    init_wallet_ledger(path)
    with _connect(path) as conn:
        account_id = _ensure_tenant_account(conn, tenant_id)
        balance = _balance(conn, account_id)
        reserved = int(conn.execute(
            "SELECT COALESCE(SUM(reserved_units),0) FROM wallet_reservations WHERE tenant_id=? AND state IN ('pending','submitted')",
            (str(tenant_id),),
        ).fetchone()[0] or 0)
        return {"balance_units": balance, "reserved_units": reserved, "available_units": max(0, balance - reserved)}


def tenant_wallet_credited_units(path, tenant_id):
    """Return all immutable customer-credit units ever posted to one tenant wallet."""
    tenant = str(tenant_id or "").strip()
    if not tenant or len(tenant) > 160:
        raise ValueError("tenant_id is required")
    init_wallet_ledger(path)
    with _connect(path) as conn:
        row = conn.execute(
            """SELECT COALESCE(SUM(amount_units),0)
               FROM wallet_transactions
               WHERE tenant_id=? AND transaction_type='customer_credit'""",
            (tenant,),
        ).fetchone()
        return int(row[0] or 0)


def platform_wallet_balance(path):
    init_wallet_ledger(path)
    with _connect(path) as conn:
        return _balance(conn, "platform:reserve")


def reserve_wallet_units(path, tenant_id, reservation_id, units, *, task_id=None, agent_role="", model="", policy_version_id="", usage_event_id=None):
    units = _strict_int(units, "units")
    tenant_id = str(tenant_id or "").strip()
    reservation_id = str(reservation_id or "").strip()
    policy_version_id = str(policy_version_id or "")
    usage_event_id = str(usage_event_id or "").strip() or None
    if (
        not (0 < units <= MAX_LEDGER_AMOUNT)
        or not tenant_id or len(tenant_id) > 160
        or not reservation_id or len(reservation_id) > 200
        or len(policy_version_id) > 120
    ):
        raise ValueError("wallet reservation fields are invalid or outside supported limits")
    init_wallet_ledger(path)
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        account_id = _ensure_tenant_account(conn, tenant_id)
        existing = conn.execute(
            "SELECT tenant_id,reserved_units,state,policy_version_id,usage_event_id FROM wallet_reservations WHERE reservation_id=?",
            (str(reservation_id),),
        ).fetchone()
        if existing:
            if (
                existing["tenant_id"] != str(tenant_id)
                or int(existing["reserved_units"]) != units
                or str(existing["policy_version_id"] or "") != policy_version_id
                or (usage_event_id and str(existing["usage_event_id"] or "") != usage_event_id)
            ):
                raise ValueError("wallet reservation idempotency conflict")
            return str(reservation_id)
        balance = _balance(conn, account_id)
        held = int(conn.execute(
            "SELECT COALESCE(SUM(reserved_units),0) FROM wallet_reservations WHERE tenant_id=? AND state IN ('pending','submitted')",
            (str(tenant_id),),
        ).fetchone()[0] or 0)
        if balance - held < units:
            raise WalletInsufficientBalance("رصيد وحدات Mintora غير كافٍ؛ أوقفنا الطلب قبل استدعاء المزود.")
        now = _now()
        conn.execute(
            """INSERT INTO wallet_reservations
               (reservation_id,tenant_id,task_id,agent_role,model,reserved_units,state,created_at,updated_at,policy_version_id,usage_event_id)
               VALUES(?,?,?,?,?,?,'pending',?,?,?,?)""",
            (str(reservation_id), str(tenant_id), task_id, str(agent_role), str(model), units, now, now, policy_version_id, usage_event_id),
        )
        conn.execute(
            """INSERT INTO wallet_events(tenant_id,event_type,actor_user_id,details,created_at)
               VALUES(?,'wallet_units_reserved','system',?,?)""",
            (str(tenant_id), f"{reservation_id}:{units}:{model}", now),
        )
        conn.commit()
    return str(reservation_id)


def transition_wallet_reservation(path, reservation_id, state, *, actual_units=None, usage_source="provider_reported"):
    if state not in ("submitted", "settled", "released"):
        raise ValueError("invalid wallet reservation state")
    init_wallet_ledger(path)
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM wallet_reservations WHERE reservation_id=?",
            (str(reservation_id),),
        ).fetchone()
        if not row:
            return False
        if row["state"] == "settled":
            conn.commit()
            return state == "settled"
        if row["state"] == "released":
            conn.commit()
            return state == "released"
        now = _now()
        if state == "submitted":
            if row["state"] != "pending":
                conn.rollback()
                return False
            conn.execute(
                "UPDATE wallet_reservations SET state='submitted',updated_at=? WHERE reservation_id=?",
                (now, str(reservation_id)),
            )
            conn.execute(
                """INSERT INTO wallet_events(tenant_id,event_type,actor_user_id,details,created_at)
                   VALUES(?,'wallet_reservation_submitted','system',?,?)""",
                (row["tenant_id"], str(reservation_id), now),
            )
        elif state == "released":
            conn.execute(
                "UPDATE wallet_reservations SET state='released',updated_at=? WHERE reservation_id=?",
                (now, str(reservation_id)),
            )
            conn.execute(
                """INSERT INTO wallet_events(tenant_id,event_type,actor_user_id,details,created_at)
                   VALUES(?,'wallet_reservation_released','system',?,?)""",
                (row["tenant_id"], str(reservation_id), now),
            )
        else:
            if row["state"] != "submitted":
                conn.rollback()
                return False
            units = _strict_int(
                actual_units if actual_units is not None else row["reserved_units"],
                "actual_units",
            )
            if not (0 <= units <= MAX_LEDGER_AMOUNT):
                conn.rollback()
                raise ValueError("actual wallet units are outside the supported range")
            if usage_source not in ("provider_reported", "estimated", "simulated"):
                conn.rollback()
                raise ValueError("usage_source is invalid")
            tenant_id = str(row["tenant_id"])
            if units == 0:
                conn.execute(
                    "UPDATE wallet_reservations SET state='settled',actual_units=0,usage_source=?,updated_at=? WHERE reservation_id=?",
                    (str(usage_source), now, str(reservation_id)),
                )
                conn.execute(
                    """INSERT INTO wallet_events(tenant_id,event_type,actor_user_id,details,created_at)
                       VALUES(?,'wallet_usage_settled','system',?,?)""",
                    (tenant_id, f"units=0;source={usage_source}", now),
                )
                conn.commit()
                return True
            account_id = _ensure_tenant_account(conn, tenant_id)
            current_balance = _balance(conn, account_id)
            other_held = int(conn.execute(
                """SELECT COALESCE(SUM(reserved_units),0)
                   FROM wallet_reservations
                   WHERE tenant_id=? AND state IN ('pending','submitted')
                     AND reservation_id<>?""",
                (tenant_id, str(reservation_id)),
            ).fetchone()[0] or 0)
            if current_balance - other_held < units:
                conn.rollback()
                raise WalletInsufficientBalance(
                    "الاستهلاك الفعلي يتجاوز الرصيد المتاح بعد حماية الحجوزات الأخرى؛ "
                    "أبقينا الحجز للمراجعة ولم نسمح برصيد سالب."
                )
            transaction_id = "usage:" + str(reservation_id)
            idem = transaction_id
            conn.execute(
                """INSERT OR IGNORE INTO wallet_transactions
                   (transaction_id,idempotency_key,transaction_type,tenant_id,from_account_id,to_account_id,
                    amount_units,actor_user_id,created_at)
                   VALUES(?,?, 'provider_usage', ?, ?, ?, ?, 'system', ?)""",
                (transaction_id, idem, tenant_id, account_id, "external:funding", units, now),
            )
            conn.execute(
                """INSERT OR IGNORE INTO wallet_entries(transaction_id,account_id,direction,amount_units,created_at)
                   VALUES(?,?,'debit',?,?)""",
                (transaction_id, account_id, units, now),
            )
            conn.execute(
                """INSERT OR IGNORE INTO wallet_entries(transaction_id,account_id,direction,amount_units,created_at)
                   VALUES(?, 'external:funding','credit',?,?)""",
                (transaction_id, units, now),
            )
            conn.execute(
                "UPDATE wallet_reservations SET state='settled',actual_units=?,usage_source=?,updated_at=? WHERE reservation_id=?",
                (units, str(usage_source), now, str(reservation_id)),
            )
            conn.execute(
                """INSERT INTO wallet_events(transaction_id,tenant_id,event_type,actor_user_id,details,created_at)
                   VALUES(?,?,'wallet_usage_settled','system',?,?)""",
                (transaction_id, tenant_id, f"units={units};source={usage_source}", now),
            )
        conn.commit()
    return True


def record_platform_funding(path, *, transaction_id, idempotency_key, amount_units, amount_minor,
                            currency, receipt_ref, actor_user_id):
    amount_units = _strict_int(amount_units, "amount_units")
    amount_minor = _strict_int(amount_minor, "amount_minor")
    currency = str(currency or "").strip().upper()
    idempotency_key = str(idempotency_key or "").strip()
    receipt_ref = str(receipt_ref or "").strip()
    if not (0 < amount_units <= MAX_LEDGER_AMOUNT and 0 < amount_minor <= MAX_LEDGER_AMOUNT):
        raise ValueError("funding amounts are outside the supported positive range")
    if (
        len(currency) != 3 or not currency.isalpha()
        or not receipt_ref or len(receipt_ref) > 200
        or not idempotency_key or len(idempotency_key) > 120
    ):
        raise ValueError("currency, receipt_ref and idempotency_key are required and length-limited")
    init_wallet_ledger(path)
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            """SELECT transaction_id,amount_units,amount_minor,currency,receipt_ref
               FROM wallet_transactions WHERE idempotency_key=?""",
            (idempotency_key,),
        ).fetchone()
        if existing:
            if (
                int(existing["amount_units"]) != amount_units
                or int(existing["amount_minor"]) != amount_minor
                or existing["currency"] != currency
                or existing["receipt_ref"] != receipt_ref
            ):
                raise ValueError("funding idempotency key reused with different values")
            conn.commit()
            return existing["transaction_id"]
        now = _now()
        tx = str(transaction_id or uuid.uuid4().hex)
        conn.execute(
            """INSERT INTO wallet_transactions
               (transaction_id,idempotency_key,transaction_type,tenant_id,from_account_id,to_account_id,
                amount_units,amount_minor,currency,receipt_ref,actor_user_id,created_at)
               VALUES(?,?, 'platform_funding','platform','external:funding','platform:reserve',?,?,?,?,?,?)""",
            (tx, idempotency_key, amount_units, amount_minor, currency,
             receipt_ref[:200], str(actor_user_id)[:120], now),
        )
        conn.execute(
            "INSERT INTO wallet_entries(transaction_id,account_id,direction,amount_units,created_at) VALUES(?, 'external:funding','debit',?,?)",
            (tx, amount_units, now),
        )
        conn.execute(
            "INSERT INTO wallet_entries(transaction_id,account_id,direction,amount_units,created_at) VALUES(?, 'platform:reserve','credit',?,?)",
            (tx, amount_units, now),
        )
        conn.execute(
            "INSERT INTO wallet_events(transaction_id,tenant_id,event_type,actor_user_id,details,created_at) VALUES(?,'platform','platform_funded',?,?,?)",
            (tx, str(actor_user_id)[:120], str(receipt_ref)[:200], now),
        )
        conn.commit()
        return tx


def create_topup_request(path, *, request_id, tenant_id, amount_minor, currency, receipt_ref, requested_by):
    amount_minor = _strict_int(amount_minor, "amount_minor")
    currency = str(currency or "").strip().upper()
    receipt_ref = str(receipt_ref or "").strip()
    request_id = str(request_id or "").strip()
    tenant_id = str(tenant_id or "").strip()
    if (
        not (0 < amount_minor <= MAX_LEDGER_AMOUNT)
        or len(currency) != 3 or not currency.isalpha()
        or not receipt_ref or len(receipt_ref) > 200
        or not request_id or len(request_id) > 120
        or not tenant_id or len(tenant_id) > 160
    ):
        raise ValueError("top-up request fields are invalid or outside supported limits")
    init_wallet_ledger(path)
    with _connect(path) as conn:
        now = _now()
        conn.execute(
            """INSERT INTO wallet_topup_requests
               (request_id,tenant_id,amount_minor,currency,receipt_ref,status,requested_by,requested_at)
               VALUES(?,?,?,?,?,'pending',?,?)""",
            (str(request_id), str(tenant_id), amount_minor, currency, receipt_ref[:200],
             str(requested_by)[:120], now),
        )
        conn.execute(
            "INSERT INTO wallet_events(request_id,tenant_id,event_type,actor_user_id,details,created_at) VALUES(?,?,'topup_requested',?,?,?)",
            (str(request_id), str(tenant_id), str(requested_by)[:120], f"{amount_minor} {currency}", now),
        )
    return str(request_id)


def list_topup_requests(path, *, tenant_id=None, status=None, limit=100):
    init_wallet_ledger(path)
    query = "SELECT * FROM wallet_topup_requests WHERE 1=1"
    args = []
    if tenant_id is not None:
        query += " AND tenant_id=?"
        args.append(str(tenant_id))
    if status is not None:
        query += " AND status=?"
        args.append(str(status))
    query += " ORDER BY requested_at DESC LIMIT ?"
    args.append(max(1, min(int(limit), 200)))
    with _connect(path) as conn:
        return [dict(row) for row in conn.execute(query, args).fetchall()]


def approve_topup_request(path, *, request_id, amount_units, idempotency_key, actor_user_id):
    amount_units = _strict_int(amount_units, "amount_units")
    idempotency_key = str(idempotency_key or "").strip()
    if not (0 < amount_units <= MAX_LEDGER_AMOUNT) or not idempotency_key or len(idempotency_key) > 120:
        raise ValueError("amount_units and idempotency_key are required and length-limited")
    init_wallet_ledger(path)
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        request = conn.execute(
            "SELECT * FROM wallet_topup_requests WHERE request_id=?",
            (str(request_id),),
        ).fetchone()
        if not request:
            raise ValueError("topup request not found")
        if request["status"] == "approved":
            existing = request["transfer_transaction_id"]
            transaction = conn.execute(
                """SELECT amount_units,idempotency_key FROM wallet_transactions
                   WHERE transaction_id=? AND transaction_type='customer_credit'""",
                (str(existing),),
            ).fetchone()
            if (
                transaction is None
                or int(transaction["amount_units"]) != amount_units
                or str(transaction["idempotency_key"]) != idempotency_key
            ):
                raise ValueError("approved top-up replay conflicts with the original amount or idempotency key")
            conn.commit()
            return existing
        if request["status"] != "pending":
            raise ValueError("topup request is not pending")
        platform_balance = _balance(conn, "platform:reserve")
        if platform_balance < amount_units:
            raise WalletInsufficientBalance("رصيد حساب الإدارة لا يكفي للتحويل؛ لم يتم شحن حساب العميل.")
        now = _now()
        tx = "transfer:" + str(request_id)
        conn.execute(
            """INSERT INTO wallet_transactions
               (transaction_id,idempotency_key,transaction_type,tenant_id,from_account_id,to_account_id,
                amount_units,amount_minor,currency,receipt_ref,actor_user_id,created_at)
               VALUES(?,?, 'customer_credit', ?, 'platform:reserve', ?, ?, ?, ?, ?, ?, ?)""",
            (tx, str(idempotency_key), request["tenant_id"], "tenant:" + request["tenant_id"],
             amount_units, request["amount_minor"], request["currency"], request["receipt_ref"],
             str(actor_user_id)[:120], now),
        )
        account_id = _ensure_tenant_account(conn, request["tenant_id"])
        conn.execute(
            "INSERT INTO wallet_entries(transaction_id,account_id,direction,amount_units,created_at) VALUES(?, 'platform:reserve','debit',?,?)",
            (tx, amount_units, now),
        )
        conn.execute(
            "INSERT INTO wallet_entries(transaction_id,account_id,direction,amount_units,created_at) VALUES(?,?,'credit',?,?)",
            (tx, account_id, amount_units, now),
        )
        conn.execute(
            """UPDATE wallet_topup_requests
               SET status='approved',reviewed_by=?,reviewed_at=?,credited_units=?,transfer_transaction_id=?
               WHERE request_id=?""",
            (str(actor_user_id)[:120], now, amount_units, tx, str(request_id)),
        )
        conn.execute(
            "INSERT INTO wallet_events(request_id,transaction_id,tenant_id,event_type,actor_user_id,details,created_at) VALUES(?,?,?,'topup_approved',?,?,?)",
            (str(request_id), tx, request["tenant_id"], str(actor_user_id)[:120],
             f"credited_units={amount_units}", now),
        )
        conn.commit()
        return tx


def reject_topup_request(path, *, request_id, actor_user_id, reason=""):
    init_wallet_ledger(path)
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM wallet_topup_requests WHERE request_id=?",
            (str(request_id),),
        ).fetchone()
        if not row:
            raise ValueError("topup request not found")
        if row["status"] != "pending":
            raise ValueError("topup request is not pending")
        now = _now()
        conn.execute(
            "UPDATE wallet_topup_requests SET status='rejected',reviewed_by=?,reviewed_at=? WHERE request_id=?",
            (str(actor_user_id)[:120], now, str(request_id)),
        )
        conn.execute(
            "INSERT INTO wallet_events(request_id,tenant_id,event_type,actor_user_id,details,created_at) VALUES(?,?,'topup_rejected',?,?,?)",
            (str(request_id), row["tenant_id"], str(actor_user_id)[:120], str(reason)[:500], now),
        )
        conn.commit()



def tenant_wallet_transactions(path, tenant_id, limit=50):
    init_wallet_ledger(path)
    with _connect(path) as conn:
        rows = conn.execute(
            """SELECT t.transaction_id,t.transaction_type,t.amount_units,t.amount_minor,t.currency,
                      t.receipt_ref,t.created_at,t.actor_user_id,r.usage_source
               FROM wallet_transactions AS t
               LEFT JOIN wallet_reservations AS r
                 ON t.transaction_id='usage:' || r.reservation_id
               WHERE t.tenant_id=?
               ORDER BY t.created_at DESC LIMIT ?""",
            (str(tenant_id), max(1, min(int(limit), 100))),
        ).fetchall()
        return [dict(row) for row in rows]



def list_wallet_reservations(path, *, tenant_id=None, states=("pending", "submitted"), limit=100):
    init_wallet_ledger(path)
    states = tuple(str(item) for item in states)
    if not states or any(item not in ("pending", "submitted", "settled", "released") for item in states):
        raise ValueError("invalid reservation states")
    placeholders = ",".join("?" for _ in states)
    query = f"SELECT * FROM wallet_reservations WHERE state IN ({placeholders})"
    args = list(states)
    if tenant_id is not None:
        query += " AND tenant_id=?"
        args.append(str(tenant_id))
    query += " ORDER BY created_at DESC LIMIT ?"
    args.append(max(1, min(int(limit), 200)))
    with _connect(path) as conn:
        return [dict(row) for row in conn.execute(query, args).fetchall()]


def admin_release_wallet_reservation(path, *, reservation_id, actor_user_id, reason, confirmed_no_charge):
    if confirmed_no_charge is not True or not str(reason or "").strip():
        raise ValueError("explicit no-charge confirmation and reason are required")
    init_wallet_ledger(path)
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM wallet_reservations WHERE reservation_id=?",
            (str(reservation_id),),
        ).fetchone()
        if not row:
            raise ValueError("wallet reservation not found")
        if row["state"] not in ("pending", "submitted"):
            raise ValueError("wallet reservation is not releasable")
        now = _now()
        conn.execute(
            "UPDATE wallet_reservations SET state='released',updated_at=? WHERE reservation_id=?",
            (now, str(reservation_id)),
        )
        conn.execute(
            """INSERT INTO wallet_events(tenant_id,event_type,actor_user_id,details,created_at)
               VALUES(?,'reservation_released_after_review',?,?,?)""",
            (row["tenant_id"], str(actor_user_id)[:120], str(reason)[:500], now),
        )
        conn.commit()
    return True



def wallet_reconciliation_summary(path, month):
    try:
        parsed = datetime.strptime(str(month), "%Y-%m")
    except ValueError as exc:
        raise ValueError("month must use YYYY-MM") from exc
    if parsed.strftime("%Y-%m") != str(month):
        raise ValueError("month must use YYYY-MM")
    if parsed.month == 12:
        next_month = parsed.replace(year=parsed.year + 1, month=1)
    else:
        next_month = parsed.replace(month=parsed.month + 1)
    start = str(month) + "-01T00:00:00"
    end = next_month.strftime("%Y-%m") + "-01T00:00:00"
    init_wallet_ledger(path)
    with _connect(path) as conn:
        rows = conn.execute(
            """SELECT tenant_id,usage_source,
                      SUM(actual_units) AS settled_units,
                      COUNT(*) AS settled_calls
               FROM wallet_reservations
               WHERE state='settled' AND updated_at>=? AND updated_at<?
               GROUP BY tenant_id,usage_source""",
            (start, end),
        ).fetchall()
        pending = conn.execute(
            """SELECT tenant_id,SUM(reserved_units) AS pending_units,
                      COUNT(*) AS pending_calls
               FROM wallet_reservations
               WHERE state IN ('pending','submitted')
               GROUP BY tenant_id""",
        ).fetchall()
        result = {}
        for row in rows:
            item = result.setdefault(row["tenant_id"], {
                "tenant_id": row["tenant_id"],
                "wallet_provider_reported_units": 0,
                "wallet_provider_reported_calls": 0,
                "wallet_estimated_units": 0,
                "wallet_estimated_calls": 0,
                "pending_reserved_units": 0,
                "pending_reservations": 0,
            })
            source = row["usage_source"]
            if source == "provider_reported":
                item["wallet_provider_reported_units"] += int(row["settled_units"] or 0)
                item["wallet_provider_reported_calls"] += int(row["settled_calls"] or 0)
            else:
                item["wallet_estimated_units"] += int(row["settled_units"] or 0)
                item["wallet_estimated_calls"] += int(row["settled_calls"] or 0)
        for row in pending:
            item = result.setdefault(row["tenant_id"], {
                "tenant_id": row["tenant_id"],
                "wallet_provider_reported_units": 0,
                "wallet_provider_reported_calls": 0,
                "wallet_estimated_units": 0,
                "wallet_estimated_calls": 0,
                "pending_reserved_units": 0,
                "pending_reservations": 0,
            })
            item["pending_reserved_units"] = int(row["pending_units"] or 0)
            item["pending_reservations"] = int(row["pending_calls"] or 0)
        return list(result.values())
