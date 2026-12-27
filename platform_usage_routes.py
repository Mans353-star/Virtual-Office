"""Owner-only platform usage and monthly compliance HTTP routes.

The blueprint is intentionally separate from the main Flask composition module.
It receives its storage paths and authorization callbacks from the application.
"""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import zipfile
from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, request, send_file

from platform_usage_ledger import month_summary, create_month_archive, usage_trends
from platform_admin_store import (
    list_platform_admins, list_platform_admin_audit, sync_platform_directory, platform_directory_snapshot,
)


def create_platform_usage_blueprint(
    *,
    usage_db_path,
    tenant_registry_path,
    tenant_data_dir,
    legacy_db_path,
    platform_admin_db_path,
    tenant_directory_loader,
    platform_admin_check,
    tenant_names_loader,
):
    bp = Blueprint("platform_usage", __name__)

    def tenant_names():
        names = {item["id"]: item["name"] for item in tenant_names_loader()}
        names["legacy"] = "إدارة منصة MINTORA"
        return names

    def admin_db_path():
        return platform_admin_db_path() if callable(platform_admin_db_path) else platform_admin_db_path

    def denied():
        if not platform_admin_check():
            return jsonify(error="هذه البيانات متاحة لحساب الإدارة العامة فقط."), 403
        return None

    @bp.route("/api/admin/directory", methods=["GET"])
    def admin_directory():
        denial = denied()
        if denial:
            return denial
        try:
            tenants = tenant_directory_loader()
            sync_platform_directory(admin_db_path(), tenants)
            snapshot = platform_directory_snapshot(admin_db_path())
            response = jsonify(**snapshot)
            response.headers["Cache-Control"] = "no-store"
            return response
        except Exception:
            current_app.logger.exception("Platform directory synchronization failed")
            return jsonify(error="تعذر تحديث دليل حسابات المنصة. راجع سجل الإدارة."), 503

    @bp.route("/api/admin/administrators", methods=["GET"])
    def admin_administrators():
        denial = denied()
        if denial:
            return denial
        response = jsonify(administrators=list_platform_admins(admin_db_path()))
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.route("/api/admin/audit", methods=["GET"])
    def admin_audit():
        denial = denied()
        if denial:
            return denial
        try:
            limit = request.args.get("limit", 100, type=int)
            response = jsonify(events=list_platform_admin_audit(admin_db_path(), limit))
            response.headers["Cache-Control"] = "no-store"
            return response
        except (TypeError, ValueError):
            return jsonify(error="عدد سجلات التدقيق المطلوب غير صالح."), 400

    @bp.route("/api/admin/overview", methods=["GET"])
    def admin_overview():
        denial = denied()
        if denial:
            return denial
        try:
            tenants = tenant_directory_loader()
            sync_platform_directory(admin_db_path(), tenants)
            snapshot = platform_directory_snapshot(admin_db_path())
            usage_month = (request.args.get("month") or datetime.now(timezone.utc).strftime("%Y-%m")).strip()
            usage = month_summary(usage_db_path, usage_month, include_simulated=True)
            snapshot["overview"] = {
                "tenant_count": len(snapshot["tenants"]),
                "customer_tenant_count": sum(1 for item in snapshot["tenants"] if item["tenant_id"] != "legacy"),
                "user_count": snapshot["user_count"],
                "office_count": snapshot["office_count"],
                "usage_group_count": len(usage),
                "usage_month": usage_month,
            }
            response = jsonify(**snapshot)
            response.headers["Cache-Control"] = "no-store"
            return response
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except Exception:
            current_app.logger.exception("Platform administration overview failed")
            return jsonify(error="تعذر تحميل لوحة إدارة المنصة."), 503

    @bp.route("/api/admin/usage/summary", methods=["GET"])
    def admin_usage_summary():
        denial = denied()
        if denial:
            return denial
        month = (request.args.get("month") or "").strip()
        if not month:
            month = datetime.now(timezone.utc).strftime("%Y-%m")
        try:
            rows = month_summary(usage_db_path, month, include_simulated=True)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        names = tenant_names()
        for row in rows:
            row["tenant_name"] = names.get(row["tenant_id"], "عميل غير معروف")
        return jsonify(month=month, records=rows, simulated_included=True)

    @bp.route("/api/admin/usage/trends", methods=["GET"])
    def admin_usage_trends():
        denial = denied()
        if denial:
            return denial
        month = (request.args.get("month") or datetime.now(timezone.utc).strftime("%Y-%m")).strip()
        try:
            result = usage_trends(usage_db_path, month)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        names = tenant_names()
        for row in result["customers"]:
            row["tenant_name"] = names.get(row["tenant_id"], "عميل غير معروف")
            missing = int(row.get("unpriced_cost_calls") or 0)
            row["cost_status"] = "unavailable" if missing == int(row.get("call_count") or 0) else ("partial" if missing else "complete")
            missing_mintora = int(row.get("unpriced_mintora_calls") or 0)
            row["mintora_status"] = "unavailable" if missing_mintora == int(row.get("call_count") or 0) else ("partial" if missing_mintora else "complete")
        response = jsonify(**result, usage_source="provider_reported_only")
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.route("/api/admin/usage/monthly-export", methods=["GET"])
    def admin_usage_monthly_export():
        if denied():
            return denied()
        month = (request.args.get("month") or "").strip()
        try:
            archive, manifest = create_month_archive(
                usage_db_path, month, tenant_names=tenant_names(),
            )
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        response = send_file(
            io.BytesIO(archive), mimetype="application/zip", as_attachment=True,
            download_name=f"mintora-usage-{month}.zip",
        )
        response.headers["X-Mintora-Archive-Records"] = str(manifest["record_count"])
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.route("/api/admin/compliance/monthly-export", methods=["GET"])
    def admin_compliance_monthly_export():
        if denied():
            return denied()
        month = (request.args.get("month") or "").strip()
        try:
            with tempfile.TemporaryDirectory(prefix="mintora-compliance-export-") as workdir:
                from compliance_audit import export_month as export_operational_month
                operations = export_operational_month(
                    tenant_registry_path, tenant_data_dir, workdir, month,
                    legacy_db_path=legacy_db_path,
                )
                usage_bytes, usage_manifest = create_month_archive(
                    usage_db_path, month, tenant_names=tenant_names(),
                )
                with open(operations["path"], "rb") as operations_file:
                    operations_bytes = operations_file.read()
                bundle_manifest = {
                    "schema_version": 1,
                    "month": month,
                    "operations_archive_sha256": hashlib.sha256(operations_bytes).hexdigest(),
                    "usage_archive_sha256": hashlib.sha256(usage_bytes).hexdigest(),
                    "operations_record_count": operations.get("record_count", 0),
                    "usage_group_count": usage_manifest.get("record_count", 0),
                    "privacy": "No task prompts, customer file contents, credentials or OAuth tokens.",
                }
                bundle = io.BytesIO()
                with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr("operations.zip", operations_bytes)
                    archive.writestr("usage.zip", usage_bytes)
                    archive.writestr(
                        "bundle-manifest.json",
                        json.dumps(bundle_manifest, ensure_ascii=False, indent=2) + "\n",
                    )
                bundle.seek(0)
                response = send_file(
                    bundle, mimetype="application/zip", as_attachment=True,
                    download_name=f"mintora-compliance-{month}.zip",
                )
                response.headers["Cache-Control"] = "no-store"
                response.headers["X-Mintora-Usage-Groups"] = str(usage_manifest.get("record_count", 0))
                return response
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except Exception:
            current_app.logger.exception("Monthly compliance bundle export failed for %s", month)
            return jsonify(error="تعذر تجهيز أرشيف الامتثال الشهري. راجع سجل الإدارة."), 500

    return bp
