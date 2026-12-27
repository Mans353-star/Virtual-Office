"""Read-only inventory and dry-run classifier for legacy tenant office data.

This module has no migration or write code. It requires every input to live
under an explicit isolated root and opens SQLite databases with mode=ro.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from mintora_tenants import resolve_tenant_db_path

LEGACY_TABLES = (
    "offices",
    "office_logic_bindings",
    "office_logic_binding_history",
    "office_factory_drafts",
    "agents",
    "office_reference_usage",
)
CHILD_TYPES = {
    "office_logic_bindings": "logic_binding",
    "office_logic_binding_history": "logic_binding_history",
    "office_factory_drafts": "factory_draft",
    "agents": "agent_role",
    "office_reference_usage": "reference_usage",
}


class InventoryError(RuntimeError):
    """Raised when a safe, read-only inventory cannot be guaranteed."""


def _inside(root: Path, candidate: Path, *, must_exist: bool = True) -> Path:
    root = root.resolve(strict=True)
    target = candidate.resolve(strict=must_exist)
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise InventoryError("All inventory inputs and outputs must remain under --isolated-root") from exc
    return target


def _readonly_connect(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise InventoryError("A required SQLite database is missing")
    wal_path = Path(str(path) + "-wal")
    if wal_path.exists() and wal_path.stat().st_size:
        raise InventoryError("SQLite WAL is non-empty; provide a checkpointed isolated snapshot")
    uri = f"file:{quote(str(path.resolve()), safe='/')}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    if conn.execute("PRAGMA query_only").fetchone()[0] != 1:
        conn.close()
        raise InventoryError("SQLite query_only could not be enforced")
    return conn


def _quote_ident(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise InventoryError("Invalid SQLite identifier")
    return '"' + value.replace('"', '""') + '"'


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    for candidate in (path, Path(str(path) + "-wal")):
        if candidate.exists() and candidate.stat().st_size:
            digest.update(candidate.name.encode("utf-8"))
            with candidate.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
    return digest.hexdigest()


def _schema(conn: sqlite3.Connection) -> dict:
    names = {
        row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    result = {}
    for table in sorted(names):
        quoted = _quote_ident(table)
        columns = [dict(row) for row in conn.execute(f"PRAGMA table_info({quoted})")]
        foreign_keys = [dict(row) for row in conn.execute(f"PRAGMA foreign_key_list({quoted})")]
        indexes = [dict(row) for row in conn.execute(f"PRAGMA index_list({quoted})")]
        count = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
        result[table] = {
            "columns": [column["name"] for column in columns],
            "column_details": columns,
            "foreign_keys": foreign_keys,
            "indexes": indexes,
            "row_count": int(count),
        }
    return result


def _has_office_fk(table_schema: dict) -> bool:
    return any(
        fk.get("table") == "offices" and fk.get("from") in {"office_id", "approved_office_id"}
        for fk in table_schema.get("foreign_keys", [])
    )


def _classify_child(
    table: str, row: sqlite3.Row, office_ids: set[str], schema: dict
) -> tuple[str, list[str], str | None]:
    columns = set(schema.get(table, {}).get("columns", []))
    reasons: list[str] = []
    parent_id = None
    if table == "office_factory_drafts":
        approved = row["approved_office_id"] if "approved_office_id" in columns else None
        raw = row["office_id"] if "office_id" in columns else None
        if approved is not None:
            parent_id = str(approved)
            if raw not in (None, "", parent_id):
                reasons.append("DRAFT_OFFICE_ID_CONFLICTS_WITH_APPROVED_OFFICE_ID")
        else:
            reasons.append("DRAFT_HAS_NO_EXPLICIT_APPROVED_OFFICE_LINK")
        if not _has_office_fk(schema[table]) and approved is not None:
            reasons.append("DRAFT_APPROVED_OFFICE_LINK_HAS_NO_DECLARED_FOREIGN_KEY")
    else:
        link_column = "office_id" if "office_id" in columns else None
        if not link_column:
            reasons.append("CHILD_HAS_NO_OFFICE_ID_COLUMN")
        else:
            value = row[link_column]
            if value is None or str(value).strip() == "":
                reasons.append("CHILD_OFFICE_ID_IS_EMPTY")
            else:
                parent_id = str(value)
                if not _has_office_fk(schema[table]):
                    reasons.append("CHILD_OFFICE_LINK_HAS_NO_DECLARED_FOREIGN_KEY")
    if parent_id is not None and parent_id not in office_ids:
        reasons.append("CHILD_REFERENCES_MISSING_OFFICE")
    if reasons:
        return "blocked", reasons, parent_id
    return "structurally_linked", [], parent_id


def _target_snapshot(conn: sqlite3.Connection) -> tuple[str, dict[str, dict]]:
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    required = {"office_scope", "organizations", "locations", "departments", "users", "roles", "user_roles"}
    if not required.issubset(tables):
        raise InventoryError("RBAC database is missing required ownership tables")
    rows = conn.execute(
        """SELECT o.office_id,o.status,o.organization_id,o.location_id,o.department_id,
                  org.status AS organization_status,loc.status AS location_status,
                  dep.status AS department_status,
                  CASE WHEN dep.organization_id=o.organization_id
                         AND dep.location_id=o.location_id
                         AND loc.organization_id=o.organization_id
                         AND org.id IS NOT NULL AND loc.id IS NOT NULL AND dep.id IS NOT NULL
                       THEN 1 ELSE 0 END AS hierarchy_valid
           FROM office_scope o
           LEFT JOIN organizations org ON org.id=o.organization_id
           LEFT JOIN locations loc ON loc.id=o.location_id
           LEFT JOIN departments dep ON dep.id=o.department_id"""
    ).fetchall()
    offices = {}
    canonical = []
    for row in rows:
        item = dict(row)
        offices[str(item["office_id"])] = item
        canonical.append(item)
    canonical.sort(key=lambda item: item["office_id"])
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest(), offices


def _approver_is_super_admin(conn: sqlite3.Connection, user_id: str) -> bool:
    return conn.execute(
        """SELECT 1 FROM user_roles ur
           JOIN roles r ON r.id=ur.role_id
           JOIN users u ON u.id=ur.user_id
           WHERE ur.user_id=? AND r.role_key='super_admin'
             AND u.status='active' LIMIT 1""",
        (user_id,),
    ).fetchone() is not None


def _load_mappings(mapping_path: Path | None) -> dict[tuple[str, str], dict]:
    if mapping_path is None:
        return {}
    try:
        data = json.loads(mapping_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InventoryError("Mapping evidence file is unreadable or invalid JSON") from exc
    if not isinstance(data, list):
        raise InventoryError("Mapping evidence must be a JSON array")
    result = {}
    targets = set()
    for item in data:
        if not isinstance(item, dict):
            raise InventoryError("Every mapping evidence entry must be an object")
        tenant_id = str(item.get("legacy_tenant_id") or "")
        office_id = str(item.get("legacy_office_id") or "")
        target_id = str(item.get("target_office_id") or "")
        key = (tenant_id, office_id)
        if not all((tenant_id, office_id, target_id, item.get("evidence_ref"),
                    item.get("approved_by"), item.get("mapping_version"),
                    item.get("source_snapshot_sha256"), item.get("target_snapshot_sha256"))):
            raise InventoryError("Mapping evidence is missing mandatory ownership proof fields")
        if key in result or target_id in targets:
            raise InventoryError("Duplicate source or target office mapping")
        result[key] = item
        targets.add(target_id)
    return result


def inventory(
    registry_path: str | Path,
    data_dir: str | Path,
    rbac_path: str | Path,
    isolated_root: str | Path,
    mapping_path: str | Path | None = None,
) -> dict:
    """Inventory isolated tenant snapshots and classify records without writing."""
    root = Path(isolated_root).resolve(strict=True)
    registry = _inside(root, Path(registry_path))
    tenants_root = _inside(root, Path(data_dir))
    rbac_db = _inside(root, Path(rbac_path))
    mapping_file = _inside(root, Path(mapping_path)) if mapping_path else None
    before_registry = _file_digest(registry)
    before_rbac = _file_digest(rbac_db)
    mappings = _load_mappings(mapping_file)
    mapping_digest_before = _file_digest(mapping_file) if mapping_file else None

    report = {
        "report_type": "mintora_legacy_office_read_only_dry_run",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "read_only_dry_run",
        "writes_performed": 0,
        "legacy_routes_opened": 0,
        "migration_performed": False,
        "tenants": {"discovered": 0, "active": 0, "safely_resolved": 0, "blocked": 0},
        "tables": {},
        "resources": {
            name: {"total": 0, "active": 0, "inactive": 0, "structurally_linked": 0, "ownership_proven": 0,
                   "orphaned": 0, "conflicted": 0, "incomplete": 0, "blocked": 0}
            for name in ("office", "logic_binding", "logic_binding_history",
                         "factory_draft", "agent_role", "reference_usage")
        },
        "offices": [],
        "records": [],
        "blockers": [],
        "source_snapshot_digests": {},
        "target_snapshot_sha256": None,
        "mapping_evidence_loaded": len(mappings),
        "foreign_key_violations": {},
        "missing_tables_by_tenant": {},
    }

    with closing(_readonly_connect(registry)) as registry_conn:
        registry_tables = {row[0] for row in registry_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if "tenants" not in registry_tables:
            raise InventoryError("Tenant registry has no tenants table")
        registry_columns = {row["name"] for row in registry_conn.execute("PRAGMA table_info(tenants)")}
        if not {"id", "status"}.issubset(registry_columns):
            raise InventoryError("Tenant registry schema is incomplete")
        tenants = registry_conn.execute(
            "SELECT id,status FROM tenants ORDER BY id"
        ).fetchall()

    with closing(_readonly_connect(rbac_db)) as target_conn:
        target_digest, target_offices = _target_snapshot(target_conn)
        report["target_snapshot_sha256"] = target_digest
        for item in mappings.values():
            approver = str(item["approved_by"])
            if not _approver_is_super_admin(target_conn, approver):
                item["_approver_valid"] = False
            else:
                item["_approver_valid"] = True

    report["tenants"]["discovered"] = len(tenants)
    for tenant in tenants:
        tenant_id, status = str(tenant["id"]), str(tenant["status"])
        if status != "active":
            continue
        report["tenants"]["active"] += 1
        try:
            resolved = resolve_tenant_db_path(str(registry), str(tenants_root), tenant_id)
            expected = (tenants_root / tenant_id / "office.db").resolve(strict=True)
            if not resolved or Path(resolved).resolve(strict=True) != expected:
                raise InventoryError("Tenant path did not pass safe resolver validation")
            source_db = _inside(root, expected)
            source_digest_before = _file_digest(source_db)
            with closing(_readonly_connect(source_db)) as source_conn:
                schema = _schema(source_conn)
                fk_violations = [dict(row) for row in source_conn.execute("PRAGMA foreign_key_check")]
                report["foreign_key_violations"][tenant_id] = {
                    "count": len(fk_violations),
                    "details": fk_violations,
                }
                if "offices" not in schema:
                    raise InventoryError("LEGACY_OFFICES_TABLE_MISSING")
                office_columns = set(schema["offices"]["columns"])
                if "id" not in office_columns:
                    raise InventoryError("LEGACY_OFFICES_PRIMARY_KEY_MISSING")
                office_rows = source_conn.execute(
                    "SELECT * FROM offices ORDER BY id"
                ).fetchall()
                office_ids = {str(row["id"]) for row in office_rows}
                schema_json = json.dumps(schema, sort_keys=True, separators=(",", ":"), default=str)
                report["source_snapshot_digests"][tenant_id] = source_digest_before
                report.setdefault("schema_fingerprints", {})[tenant_id] = hashlib.sha256(schema_json.encode("utf-8")).hexdigest()

                for table in LEGACY_TABLES:
                    if table in schema:
                        entry = report["tables"].setdefault(table, {
                            "tenant_count": 0, "rows": 0, "schemas": [],
                        })
                        entry["tenant_count"] += 1
                        entry["rows"] += schema[table]["row_count"]
                        entry["schemas"].append({
                            "tenant_id": tenant_id,
                            "columns": schema[table]["columns"],
                            "foreign_keys": schema[table]["foreign_keys"],
                            "indexes": schema[table]["indexes"],
                            "row_count": schema[table]["row_count"],
                        })
                    else:
                        report["tables"].setdefault(table, {
                            "tenant_count": 0, "rows": 0, "schemas": [],
                        })
                        report["missing_tables_by_tenant"].setdefault(tenant_id, []).append(table)

                office_resource = report["resources"]["office"]
                office_resource["total"] += len(office_rows)
                seen_slugs = {}
                for row in office_rows:
                    office_id = str(row["id"])
                    reasons = []
                    if "is_active" in office_columns:
                        office_resource["active" if bool(row["is_active"]) else "inactive"] += 1
                    if "slug" not in office_columns or not str(row["slug"] or "").strip():
                        reasons.append("OFFICE_SLUG_MISSING")
                    else:
                        slug_key = str(row["slug"]).strip().casefold()
                        if slug_key in seen_slugs:
                            reasons.append("DUPLICATE_OFFICE_SLUG")
                        seen_slugs[slug_key] = office_id
                    mapping = mappings.get((tenant_id, office_id))
                    target = target_offices.get(str(mapping.get("target_office_id"))) if mapping else None
                    if not mapping:
                        reasons.append("OWNERSHIP_EVIDENCE_MISSING")
                    else:
                        if mapping.get("source_snapshot_sha256") != source_digest_before:
                            reasons.append("SOURCE_SNAPSHOT_EVIDENCE_MISMATCH")
                        if mapping.get("target_snapshot_sha256") != target_digest:
                            reasons.append("TARGET_SNAPSHOT_EVIDENCE_MISMATCH")
                        if not mapping.get("_approver_valid"):
                            reasons.append("APPROVER_IS_NOT_ACTIVE_SUPER_ADMIN")
                        if not target:
                            reasons.append("TARGET_OFFICE_NOT_FOUND")
                        else:
                            if target["status"] != "active":
                                reasons.append("TARGET_OFFICE_NOT_ACTIVE")
                            if any(target.get(field) != "active" for field in
                                   ("organization_status", "location_status", "department_status")):
                                reasons.append("TARGET_ORG_LOCATION_OR_DEPARTMENT_NOT_ACTIVE")
                            if target["hierarchy_valid"] != 1 or not all(
                                target.get(field) for field in
                                ("organization_id", "location_id", "department_id")
                            ):
                                reasons.append("TARGET_OWNERSHIP_HIERARCHY_INVALID")
                    if reasons:
                        office_resource["blocked"] += 1
                        office_resource["incomplete"] += int("OWNERSHIP_EVIDENCE_MISSING" in reasons)
                        office_resource["conflicted"] += int(any("MISMATCH" in reason or "DUPLICATE" in reason for reason in reasons))
                    else:
                        office_resource["ownership_proven"] += 1
                    office_item = {
                        "tenant_id": tenant_id, "legacy_office_id": office_id,
                        "target_office_id": str(mapping["target_office_id"]) if mapping else None,
                        "target_organization_id": target.get("organization_id") if target else None,
                        "target_location_id": target.get("location_id") if target else None,
                        "target_department_id": target.get("department_id") if target else None,
                        "evidence_ref": mapping.get("evidence_ref") if mapping else None,
                        "approved_by": mapping.get("approved_by") if mapping else None,
                        "mapping_version": mapping.get("mapping_version") if mapping else None,
                        "ownership_proven": not reasons, "blockers": reasons,
                        "active": bool(row["is_active"]) if "is_active" in office_columns else None,
                    }
                    report["offices"].append(office_item)

                for table, resource_type in CHILD_TYPES.items():
                    if table not in schema:
                        continue
                    columns = schema[table]["columns"]
                    selected = source_conn.execute(
                        f"SELECT * FROM {_quote_ident(table)} ORDER BY rowid"
                    ).fetchall()
                    resource = report["resources"][resource_type]
                    resource["total"] += len(selected)
                    history_versions = {}
                    if table == "office_logic_binding_history" and "version" in columns and "office_id" in columns:
                        for history_row in selected:
                            history_versions.setdefault(str(history_row["office_id"]), set()).add(
                                int(history_row["version"]) if history_row["version"] is not None else 0
                            )
                    history_gaps = {
                        office_key for office_key, versions in history_versions.items()
                        if versions and (min(versions) != 1 or versions != set(range(1, max(versions) + 1)))
                    }
                    for row_index, row in enumerate(selected, start=1):
                        structural, reasons, parent_id = _classify_child(table, row, office_ids, schema)
                        if table == "office_factory_drafts" and "status" in columns and row["status"] not in {"draft", "approved", "rejected"}:
                            reasons.append("FACTORY_DRAFT_STATUS_INVALID")
                        if table == "office_factory_drafts" and {"blueprint_json", "blueprint_sha256"}.issubset(columns):
                            payload_digest = hashlib.sha256(str(row["blueprint_json"] or "").encode("utf-8")).hexdigest()
                            if payload_digest != str(row["blueprint_sha256"] or "").lower():
                                reasons.append("DRAFT_BLUEPRINT_HASH_MISMATCH")
                        if table == "office_logic_binding_history" and parent_id in history_gaps:
                            reasons.append("LOGIC_HISTORY_VERSION_GAP_OR_NONSTARTING_VERSION")
                        if table == "office_logic_binding_history" and "version" in columns and (row["version"] is None or int(row["version"]) < 1):
                            reasons.append("LOGIC_HISTORY_VERSION_INVALID")
                        if table == "office_logic_bindings" and "version" in columns and (row["version"] is None or int(row["version"]) < 1):
                            reasons.append("LOGIC_BINDING_VERSION_INVALID")
                        if table == "agents" and "role" in columns and row["role"] not in {"manager", "analyst", "executor", "monitor", "research", "reporter", "communicator"}:
                            reasons.append("UNSUPPORTED_AGENT_ROLE_KEY")
                        parent_map = mappings.get((tenant_id, parent_id)) if parent_id is not None else None
                        parent_report = next(
                            (office for office in report["offices"]
                             if office["tenant_id"] == tenant_id
                             and office["legacy_office_id"] == parent_id), None
                        )
                        if structural == "structurally_linked":
                            resource["structurally_linked"] += 1
                        if parent_id is None or (parent_id is not None and parent_id not in office_ids):
                            resource["orphaned"] += 1
                        if parent_report and parent_report["ownership_proven"] and parent_map:
                            if not reasons:
                                resource["ownership_proven"] += 1
                            else:
                                resource["blocked"] += 1
                        else:
                            resource["blocked"] += 1
                            if not parent_map:
                                reasons.append("PARENT_OFFICE_OWNERSHIP_EVIDENCE_MISSING")
                            elif parent_report and parent_report["blockers"]:
                                reasons.extend("PARENT_" + reason for reason in parent_report["blockers"])
                        if any("CONFLICT" in reason or "DUPLICATE" in reason or "MISMATCH" in reason or "INVALID" in reason or "GAP" in reason or "UNSUPPORTED" in reason or "STATUS_INVALID" in reason for reason in reasons):
                            resource["conflicted"] += 1
                        if any("MISSING" in reason or "EMPTY" in reason or "UNRESOLVED" in reason for reason in reasons):
                            resource["incomplete"] += 1
                        record_id = str(row["id"]) if "id" in columns else hashlib.sha256(
                            json.dumps([tenant_id, table, parent_id, row_index], default=str).encode()
                        ).hexdigest()[:16]
                        report["records"].append({
                            "tenant_id": tenant_id, "table": table, "resource_type": resource_type,
                            "legacy_record_id": record_id, "legacy_office_id": parent_id,
                            "structurally_linked": structural == "structurally_linked",
                            "ownership_proven": bool(parent_report and parent_report["ownership_proven"] and not reasons),
                            "blockers": sorted(set(reasons)),
                        })
            source_digest_after = _file_digest(source_db)
            if source_digest_after != source_digest_before:
                raise InventoryError("SOURCE_SNAPSHOT_CHANGED_DURING_READ")
            report["tenants"]["safely_resolved"] += 1
        except (InventoryError, OSError, sqlite3.Error, ValueError) as exc:
            report["tenants"]["blocked"] += 1
            report["blockers"].append({
                "tenant_id": tenant_id,
                "reason": str(exc) if isinstance(exc, InventoryError) else "TENANT_READ_OR_SCHEMA_ERROR",
            })

    if _file_digest(registry) != before_registry:
        raise InventoryError("Tenant registry changed during read-only inventory")
    if _file_digest(rbac_db) != before_rbac:
        raise InventoryError("RBAC database changed during read-only inventory")
    if mapping_file and _file_digest(mapping_file) != mapping_digest_before:
        raise InventoryError("Mapping evidence changed during inventory")

    for table in LEGACY_TABLES:
        report["tables"].setdefault(table, {"tenant_count": 0, "rows": 0, "schemas": []})
    report["tenants"]["blocked"] += report["tenants"]["discovered"] - report["tenants"]["active"]
    report["summary"] = {
        "total_legacy_offices": report["resources"]["office"]["total"],
        "offices_with_complete_ownership_proof": report["resources"]["office"]["ownership_proven"],
        "total_child_records": sum(value["total"] for key, value in report["resources"].items() if key != "office"),
        "child_records_with_complete_ownership_proof": sum(value["ownership_proven"] for key, value in report["resources"].items() if key != "office"),
        "blocked_records": sum(value["blocked"] for value in report["resources"].values()),
        "writes_performed": 0,
        "legacy_routes_opened": 0,
    }
    canonical = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    report["report_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return report


def schema_inventory(database_path: str | Path, isolated_root: str | Path) -> dict:
    """Inspect one current isolated SQLite database without legacy matching."""
    root = Path(isolated_root).resolve(strict=True)
    database = _inside(root, Path(database_path))
    before = _file_digest(database)
    with closing(_readonly_connect(database)) as conn:
        schema = _schema(conn)
        violations = [dict(row) for row in conn.execute("PRAGMA foreign_key_check")]
    after = _file_digest(database)
    if after != before:
        raise InventoryError("DATABASE_CHANGED_DURING_READ_ONLY_SCHEMA_INVENTORY")
    schema_payload = json.dumps(schema, sort_keys=True, separators=(",", ":"), default=str)
    report = {
        "report_type": "mintora_current_schema_read_only_inventory",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "schema_only_read_only",
        "database_role": "caller_supplied_current_isolated_database",
        "schema_fingerprint": hashlib.sha256(schema_payload.encode("utf-8")).hexdigest(),
        "database_snapshot_sha256": before,
        "tables_discovered": len(schema),
        "total_rows_observed": sum(item["row_count"] for item in schema.values()),
        "tables": schema,
        "foreign_key_violations": {
            "count": len(violations),
            "details": violations,
        },
        "legacy_matching_performed": False,
        "ownership_claims_made": 0,
        "migration_performed": False,
        "writes_performed": 0,
        "legacy_routes_opened": 0,
    }
    canonical = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    report["report_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Mintora schema inventory / legacy office dry-run")
    parser.add_argument("--isolated-root", required=True, help="Existing root containing isolated snapshots only")
    parser.add_argument("--output", required=True, help="Report JSON path, inside isolated root")
    parser.add_argument("--schema-only-db", help="Inspect one current isolated SQLite database; no legacy matching")
    parser.add_argument("--registry", help="Isolated legacy tenant registry SQLite file")
    parser.add_argument("--tenant-data-dir", help="Isolated legacy tenant data directory")
    parser.add_argument("--rbac-db", help="Isolated historical RBAC SQLite file")
    parser.add_argument("--mapping-evidence", help="Optional reviewed JSON evidence array; no implicit matches")
    args = parser.parse_args(argv)
    try:
        root = Path(args.isolated_root).resolve(strict=True)
        output = _inside(root, Path(args.output), must_exist=False)
        if args.schema_only_db:
            if any((args.registry, args.tenant_data_dir, args.rbac_db, args.mapping_evidence)):
                raise InventoryError("Schema-only mode cannot be combined with legacy inputs or mapping evidence")
            report = schema_inventory(args.schema_only_db, root)
        else:
            if not all((args.registry, args.tenant_data_dir, args.rbac_db)):
                raise InventoryError("Legacy dry-run requires registry, tenant-data-dir, and historical RBAC inputs")
            report = inventory(
                args.registry, args.tenant_data_dir, args.rbac_db, root, args.mapping_evidence
            )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        summary = report.get("summary", {
            "tables_discovered": report.get("tables_discovered", 0),
            "total_rows_observed": report.get("total_rows_observed", 0),
            "foreign_key_violations": report.get("foreign_key_violations", {}).get("count", 0),
        })
        print(json.dumps({
            "report": str(output.relative_to(root)),
            "report_sha256": report["report_sha256"],
            "summary": summary,
            "writes_performed": 0,
            "legacy_routes_opened": 0,
        }, ensure_ascii=False))
        return 0
    except (InventoryError, OSError, sqlite3.Error, ValueError) as exc:
        print(f"inventory aborted: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
