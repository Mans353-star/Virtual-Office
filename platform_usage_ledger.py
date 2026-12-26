"""Platform-wide, append-only ledger for provider-reported AI usage.

This database stores operational token metadata only (no prompts, outputs or secrets).
It is intentionally separate from each tenant's private task database so the platform
owner can reconcile customer-attributed usage against official provider statements.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sqlite3
import threading
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _connect(path):
    target = str(path)
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=15)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


_INIT_LOCK = threading.Lock()
_INITIALIZED_PATHS = set()


def init_usage_db(path):
    key = str(Path(path).resolve())
    with _INIT_LOCK:
        if key in _INITIALIZED_PATHS and Path(key).is_file():
            return
        with _connect(key) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS provider_usage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    usage_event_id TEXT,
                    occurred_at TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    task_id INTEGER,
                    agent_role TEXT,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    usage_unit TEXT NOT NULL,
                    input_units INTEGER NOT NULL CHECK(input_units >= 0),
                    output_units INTEGER NOT NULL CHECK(output_units >= 0),
                    cached_units INTEGER NOT NULL DEFAULT 0 CHECK(cached_units >= 0),
                    total_units INTEGER NOT NULL CHECK(total_units >= 0),
                    provider_request_id TEXT,
                    usage_source TEXT NOT NULL CHECK(usage_source IN ('provider_reported','simulated')),
                    estimated_cost REAL,
                    currency TEXT,
                    provider_input_cost_usd REAL,
                    provider_output_cost_usd REAL,
                    mintora_input_units INTEGER,
                    mintora_output_units INTEGER,
                    mintora_total_units INTEGER,
                    pricing_status TEXT,
                    rate_version TEXT,
                    created_at TEXT NOT NULL
                )"""
            )
            existing_columns = {row[1] for row in conn.execute("PRAGMA table_info(provider_usage_events)")}
            migrations = {
                "usage_event_id": "TEXT",
                "provider_input_cost_usd": "REAL",
                "provider_output_cost_usd": "REAL",
                "mintora_input_units": "INTEGER",
                "mintora_output_units": "INTEGER",
                "mintora_total_units": "INTEGER",
                "pricing_status": "TEXT",
                "rate_version": "TEXT",
                "policy_version_id": "TEXT NOT NULL DEFAULT ''",
            }
            for column, column_type in migrations.items():
                if column not in existing_columns:
                    conn.execute(f"ALTER TABLE provider_usage_events ADD COLUMN {column} {column_type}")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_provider_usage_event_id_unique ON provider_usage_events(usage_event_id) WHERE usage_event_id IS NOT NULL")
            conn.execute(
                """CREATE INDEX IF NOT EXISTS idx_provider_usage_month
                   ON provider_usage_events(occurred_at, provider, model, usage_unit)"""
            )
            conn.execute(
                """CREATE INDEX IF NOT EXISTS idx_provider_usage_tenant
                   ON provider_usage_events(tenant_id, occurred_at)"""
            )
            conn.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS provider_usage_no_update
                BEFORE UPDATE ON provider_usage_events
                BEGIN SELECT RAISE(ABORT, 'provider usage ledger is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS provider_usage_no_delete
                BEFORE DELETE ON provider_usage_events
                BEGIN SELECT RAISE(ABORT, 'provider usage ledger is append-only'); END;
                """
            )
        _INITIALIZED_PATHS.add(key)


def record_usage(
    path, *, tenant_id, task_id, agent_role, provider, model,
    input_units, output_units, total_units=None, cached_units=0,
    provider_request_id=None, usage_source="provider_reported",
    occurred_at=None, estimated_cost=None, currency=None, event_id=None,
    provider_input_cost_usd=None, provider_output_cost_usd=None,
    mintora_input_units=None, mintora_output_units=None, mintora_total_units=None,
    pricing_status=None, rate_version=None, policy_version_id="", usage_event_id=None,
):
    init_usage_db(path)
    values = [input_units, output_units, cached_units]
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in values):
        raise ValueError("Usage units must be non-negative integers")
    total = input_units + output_units if total_units is None else total_units
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        raise ValueError("total_units must be a non-negative integer")
    if total < max(input_units, output_units):
        raise ValueError("total_units is inconsistent with input/output units")
    if cached_units > input_units:
        raise ValueError("cached_units cannot exceed input_units")
    if usage_source not in ("provider_reported", "simulated"):
        raise ValueError("Unsupported usage source")
    provider = str(provider or "").strip().lower()
    model = str(model or "").strip()
    tenant_id = str(tenant_id or "").strip()
    if not provider or not model or not tenant_id:
        raise ValueError("tenant_id, provider and model are required")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    stamp = occurred_at or now
    event_id = event_id or str(uuid.uuid4())
    usage_event_id = str(usage_event_id or event_id).strip()
    if not usage_event_id or len(usage_event_id) > 200:
        raise ValueError("usage_event_id must be non-empty and length-limited")
    with _connect(path) as conn:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO provider_usage_events
               (event_id,usage_event_id,occurred_at,tenant_id,task_id,agent_role,provider,model,usage_unit,
                input_units,output_units,cached_units,total_units,provider_request_id,
                usage_source,estimated_cost,currency,provider_input_cost_usd,
                provider_output_cost_usd,mintora_input_units,mintora_output_units,
                mintora_total_units,pricing_status,rate_version,policy_version_id,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (event_id, usage_event_id, stamp, tenant_id, task_id, agent_role, provider, model, "tokens",
             input_units, output_units, cached_units, total, provider_request_id,
             usage_source, estimated_cost, currency, provider_input_cost_usd,
             provider_output_cost_usd, mintora_input_units, mintora_output_units,
             mintora_total_units, pricing_status, rate_version, str(policy_version_id or "")[:120], now),
        )
        return bool(cursor.rowcount)


def month_summary(path, month, *, include_simulated=False, tenant_id=None):
    try:
        parsed_month = datetime.strptime(str(month), "%Y-%m")
    except ValueError as exc:
        raise ValueError("month must use a valid YYYY-MM value") from exc
    if parsed_month.strftime("%Y-%m") != str(month):
        raise ValueError("month must use a valid YYYY-MM value")
    init_usage_db(path)
    query = """SELECT tenant_id,provider,model,usage_unit,usage_source,
                      SUM(input_units) AS input_units,
                      SUM(output_units) AS output_units,
                      SUM(cached_units) AS cached_units,
                      SUM(total_units) AS total_units,
                      pricing_status,rate_version,policy_version_id,
                      SUM(estimated_cost) AS estimated_cost,
                      SUM(provider_input_cost_usd) AS provider_input_cost_usd,
                      SUM(provider_output_cost_usd) AS provider_output_cost_usd,
                      SUM(mintora_input_units) AS mintora_input_units,
                      SUM(mintora_output_units) AS mintora_output_units,
                      SUM(mintora_total_units) AS mintora_total_units,
                      COUNT(*) AS call_count
               FROM provider_usage_events
               WHERE occurred_at >= ? AND occurred_at < ?"""
    params = [month + "-01T00:00:00", _next_month(month) + "-01T00:00:00"]
    if not include_simulated:
        query += " AND usage_source='provider_reported'"
    if tenant_id is not None:
        tenant_id = str(tenant_id).strip()
        if not tenant_id:
            raise ValueError("tenant_id must be non-empty when supplied")
        query += " AND tenant_id=?"
        params.append(tenant_id)
    query += " GROUP BY tenant_id,provider,model,usage_unit,usage_source,pricing_status,rate_version,policy_version_id ORDER BY provider,model,tenant_id,usage_source"
    with _connect(path) as conn:
        rows = [dict(row) for row in conn.execute(query, params).fetchall()]
    return rows



def usage_trends(path, month):
    """Return provider-reported daily/monthly totals and customer-level usage for admin charts."""
    try:
        selected = datetime.strptime(str(month), "%Y-%m")
    except ValueError as exc:
        raise ValueError("month must use a valid YYYY-MM value") from exc
    if selected.strftime("%Y-%m") != str(month):
        raise ValueError("month must use a valid YYYY-MM value")

    init_usage_db(path)
    selected_start = selected.replace(day=1)
    selected_end = datetime.strptime(_next_month(month), "%Y-%m")
    monthly_start = selected_start
    for _ in range(11):
        monthly_start = (monthly_start.replace(day=1) - timedelta(days=1)).replace(day=1)

    def aggregate(period_format, start, end):
        query = f"""SELECT {period_format} AS period,
                    SUM(CASE WHEN tenant_id='legacy' THEN input_units ELSE 0 END) AS platform_input,
                    SUM(CASE WHEN tenant_id='legacy' THEN output_units ELSE 0 END) AS platform_output,
                    SUM(CASE WHEN tenant_id!='legacy' THEN input_units ELSE 0 END) AS customers_input,
                    SUM(CASE WHEN tenant_id!='legacy' THEN output_units ELSE 0 END) AS customers_output
                    FROM provider_usage_events
                    WHERE occurred_at >= ? AND occurred_at < ?
                      AND usage_source='provider_reported'
                    GROUP BY period ORDER BY period"""
        with _connect(path) as conn:
            rows = [dict(row) for row in conn.execute(
                query, (start.strftime("%Y-%m-%dT00:00:00"), end.strftime("%Y-%m-%dT00:00:00"))
            ).fetchall()]
        values = {row["period"]: row for row in rows}
        periods = []
        cursor = start
        step = timedelta(days=1) if period_format == "substr(occurred_at,1,10)" else None
        while cursor < end:
            key = cursor.strftime("%Y-%m-%d" if step else "%Y-%m")
            row = values.get(key, {})
            platform_total = int(row.get("platform_input") or 0) + int(row.get("platform_output") or 0)
            customers_total = int(row.get("customers_input") or 0) + int(row.get("customers_output") or 0)
            periods.append({
                "period": key,
                "platform_total_units": platform_total,
                "customers_total_units": customers_total,
                "platform_input_units": int(row.get("platform_input") or 0),
                "platform_output_units": int(row.get("platform_output") or 0),
                "customers_input_units": int(row.get("customers_input") or 0),
                "customers_output_units": int(row.get("customers_output") or 0),
            })
            if step:
                cursor += step
            else:
                cursor = datetime.strptime(_next_month(cursor.strftime("%Y-%m")), "%Y-%m")
        return periods

    daily = aggregate("substr(occurred_at,1,10)", selected_start, selected_end)
    monthly = aggregate("substr(occurred_at,1,7)", monthly_start, selected_end)

    with _connect(path) as conn:
        customer_rows = [dict(row) for row in conn.execute(
            """SELECT tenant_id, SUM(input_units) AS input_units,
                      SUM(output_units) AS output_units,
                      SUM(estimated_cost) AS estimated_cost,
                      SUM(mintora_total_units) AS mintora_total_units,
                      COUNT(*) AS call_count,
                      SUM(CASE WHEN estimated_cost IS NULL THEN 1 ELSE 0 END) AS unpriced_cost_calls,
                      SUM(CASE WHEN mintora_total_units IS NULL THEN 1 ELSE 0 END) AS unpriced_mintora_calls
               FROM provider_usage_events
               WHERE occurred_at >= ? AND occurred_at < ?
                 AND usage_source='provider_reported' AND tenant_id!='legacy'
               GROUP BY tenant_id ORDER BY tenant_id""",
            (selected_start.strftime("%Y-%m-%dT00:00:00"),
             selected_end.strftime("%Y-%m-%dT00:00:00")),
        ).fetchall()]
    return {"month": month, "daily": daily, "monthly": monthly, "customers": customer_rows}

def _next_month(month):
    year, number = map(int, month.split("-"))
    return f"{year + (number == 12):04d}-{1 if number == 12 else number + 1:02d}"


def create_month_archive(path, month, *, tenant_names=None):
    rows = month_summary(path, month, include_simulated=False)
    output = io.StringIO(newline="")
    tenant_names = tenant_names or {}
    fields = ["tenant_id","tenant_name","provider","model","usage_unit","input_units","output_units",
              "cached_units","total_units","estimated_cost","provider_input_cost_usd",
              "provider_output_cost_usd","mintora_input_units","mintora_output_units",
              "mintora_total_units","pricing_status","rate_version","policy_version_id","call_count"]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    writer.writerows({key: tenant_names.get(row["tenant_id"], "") if key == "tenant_name" else row.get(key) for key in fields} for row in rows)
    usage_csv = output.getvalue().encode("utf-8")
    manifest = {
        "schema_version": 1,
        "month": month,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "record_count": len(rows),
        "usage_source": "provider_reported",
        "usage_csv_sha256": hashlib.sha256(usage_csv).hexdigest(),
        "contains_prompts": False,
        "contains_provider_credentials": False,
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    sums = {"usage.csv": manifest["usage_csv_sha256"],
            "manifest.json": hashlib.sha256(manifest_bytes).hexdigest()}
    sums_bytes = (json.dumps(sums, indent=2) + "\n").encode("utf-8")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("usage.csv", usage_csv)
        zf.writestr("manifest.json", manifest_bytes)
        zf.writestr("SHA256SUMS.json", sums_bytes)
    return archive.getvalue(), manifest
