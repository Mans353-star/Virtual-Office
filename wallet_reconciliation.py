"""Event-level provider usage and wallet reservation reconciliation."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone


def _connect(path):
    conn = sqlite3.connect(str(path), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=20000")
    return conn


def reconcile_usage_events(wallet_path, usage_path, month, *, stale_minutes=15):
    try:
        start = datetime.strptime(str(month), "%Y-%m").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise ValueError("month must use YYYY-MM") from exc
    if start.strftime("%Y-%m") != str(month):
        raise ValueError("month must use YYYY-MM")
    end = datetime(start.year + (start.month == 12), 1 if start.month == 12 else start.month + 1, 1, tzinfo=timezone.utc)
    start_text = start.isoformat(timespec="seconds")
    end_text = end.isoformat(timespec="seconds")
    with _connect(wallet_path) as conn:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(wallet_reservations)")}
        if "usage_event_id" not in columns:
            return {"month": month, "status": "INCOMPLETE", "exceptions": [{"type":"wallet_schema_missing_usage_event_id"}], "events":[]}
        wallet_rows = [dict(r) for r in conn.execute(
            """SELECT r.reservation_id,r.usage_event_id,r.tenant_id,r.task_id,
                      r.reserved_units,r.actual_units,r.state,r.usage_source,r.policy_version_id,r.created_at,r.updated_at,
                      COALESCE((SELECT SUM(e.amount_units) FROM wallet_entries e
                                WHERE e.transaction_id='usage:' || r.reservation_id
                                  AND e.account_id='tenant:' || r.tenant_id
                                  AND e.direction='debit'),0) AS wallet_debit_units
               FROM wallet_reservations r WHERE r.created_at>=? AND r.created_at<?""",
            (start_text,end_text),
        ).fetchall()]
    with _connect(usage_path) as conn:
        usage_rows = [dict(r) for r in conn.execute(
            """SELECT COALESCE(usage_event_id,event_id) AS usage_event_id,
                      tenant_id,task_id,provider,model,provider_request_id,
                      usage_source,mintora_total_units,pricing_status,policy_version_id,
                      occurred_at,rate_version
               FROM provider_usage_events WHERE occurred_at>=? AND occurred_at<? 
                 AND usage_source='provider_reported'""",
            (start_text,end_text),
        ).fetchall()]
    wallet_by_id = {}
    for row in wallet_rows:
        event_id = row.get("usage_event_id")
        if event_id:
            wallet_by_id.setdefault(event_id, []).append(row)
    usage_by_id = {}
    for row in usage_rows:
        usage_by_id.setdefault(row["usage_event_id"], []).append(row)
    exceptions, events = [], []
    for event_id in sorted(set(wallet_by_id) | set(usage_by_id)):
        ws, us = wallet_by_id.get(event_id, []), usage_by_id.get(event_id, [])
        if len(ws) > 1:
            exceptions.append({"type":"duplicate_wallet_event","usage_event_id":event_id,"tenant_id":ws[0]["tenant_id"]})
        if len(us) > 1:
            exceptions.append({"type":"duplicate_provider_event","usage_event_id":event_id,"tenant_id":us[0]["tenant_id"]})
        if not ws:
            exceptions.append({"type":"provider_event_without_wallet_reservation","usage_event_id":event_id,"tenant_id":us[0]["tenant_id"]})
            continue
        if not us:
            for pending_row in ws:
                if pending_row["state"] in ("pending","submitted"):
                    age = (datetime.now(timezone.utc) - datetime.fromisoformat(pending_row["created_at"].replace("Z","+00:00"))).total_seconds()
                    issue = "stale_reservation" if age > stale_minutes*60 else "reservation_pending"
                    exceptions.append({"type":issue,"usage_event_id":event_id,"tenant_id":pending_row["tenant_id"]})
                elif pending_row["state"] == "settled":
                    issue_type = ("estimated_wallet_reservation_without_provider_event"
                                  if pending_row.get("usage_source") == "estimated"
                                  else "wallet_reservation_without_provider_event")
                    exceptions.append({"type":issue_type,"usage_event_id":event_id,"tenant_id":pending_row["tenant_id"]})
            continue
        w, u = ws[0], us[0]
        issues = []
        if w["tenant_id"] != u["tenant_id"]:
            issues.append("tenant_mismatch")
        if w["task_id"] != u["task_id"]:
            issues.append("task_mismatch")
        if str(w.get("policy_version_id") or "") != str(u.get("policy_version_id") or ""):
            issues.append("policy_version_mismatch")
        if u["pricing_status"] not in ("priced", "priced_image") or u["mintora_total_units"] is None:
            issues.append("unpriced_provider_usage")
        if w["state"] in ("pending","submitted"):
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(w["created_at"].replace("Z","+00:00"))).total_seconds()
            if age > stale_minutes*60:
                issues.append("stale_reservation")
            else:
                issues.append("reservation_not_settled")
        elif w["state"] != "settled":
            issues.append("wallet_reservation_not_settled")
        if u["mintora_total_units"] is not None and w["actual_units"] is not None and int(w["actual_units"]) != int(u["mintora_total_units"]):
            issues.append("unit_mismatch")
        if w["state"] == "settled" and w["actual_units"] is not None and int(w["wallet_debit_units"] or 0) != int(w["actual_units"]):
            issues.append("wallet_ledger_debit_mismatch")
        if issues:
            for issue in issues:
                exceptions.append({"type":issue,"usage_event_id":event_id,"tenant_id":w["tenant_id"]})
        events.append({"usage_event_id":event_id,"tenant_id":w["tenant_id"],"task_id":w["task_id"],
                       "wallet_state":w["state"],"wallet_units":w["actual_units"],
                       "wallet_debit_units":w["wallet_debit_units"],
                       "provider_units":u["mintora_total_units"],"status":"MATCH" if not issues else "REVIEW",
                       "issues":issues})
    request_ids = {}
    for row in usage_rows:
        request_id = row.get("provider_request_id")
        if request_id:
            request_ids.setdefault((row["provider"],request_id), []).append(row["usage_event_id"])
    for (provider, request_id), ids in request_ids.items():
        if len(ids) > 1:
            tenant_ids = sorted({row["tenant_id"] for row in usage_rows
                                 if row["provider"] == provider and row["provider_request_id"] == request_id})
            exceptions.append({"type":"duplicate_provider_request_id","provider":provider,
                              "provider_request_id":request_id,"usage_event_ids":ids,
                              "tenant_ids":tenant_ids})
    # Unlinked legacy reservations are explicit exceptions, never silently MATCH.
    for row in wallet_rows:
        if not row.get("usage_event_id") and row["state"] in ("pending","submitted","settled"):
            issue_type = ("legacy_estimated_wallet_reservation_without_usage_event_id"
                          if row.get("usage_source") == "estimated"
                          else "legacy_wallet_reservation_without_usage_event_id")
            exceptions.append({"type":issue_type,"tenant_id":row["tenant_id"],"task_id":row["task_id"]})
    incomplete_types = ("unpriced_provider_usage","wallet_reservation_without_provider_event",
                        "provider_event_without_wallet_reservation",
                        "legacy_wallet_reservation_without_usage_event_id")
    tenant_statuses = {}
    for issue in exceptions:
        affected = issue.get("tenant_ids") or ([issue["tenant_id"]] if issue.get("tenant_id") else [])
        for tenant in affected:
            severity = "INCOMPLETE" if issue["type"] in incomplete_types else "REVIEW"
            if tenant_statuses.get(tenant) != "INCOMPLETE":
                tenant_statuses[tenant] = severity
    status = "MATCH" if not exceptions and events else "INCOMPLETE" if any(
        value == "INCOMPLETE" for value in tenant_statuses.values()
    ) else "REVIEW"
    return {"month":month,"status":status,"tenant_statuses":tenant_statuses,
            "event_count":len(events),"exception_count":len(exceptions),
            "exceptions":exceptions,"events":events}
