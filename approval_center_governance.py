"""Platform-governed approval workflows for tenant-scoped sensitive budget changes.

Tenant users may submit immutable requests. Only an authenticated Platform Admin
may decide and execute the exact approved payload. The approval record remains in
the requesting tenant's Company Brain database; the resulting budget policy lives
in the platform wallet ledger and is applied idempotently by approval reference.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from flask import Blueprint, jsonify, request, session

from company_brain import (
    init_company_brain_schema,
    create_approval_request,
    list_approval_requests,
    decide_approval_request,
    claim_approved_action,
    complete_approved_action,
)
from budget_ledger import set_tenant_budget_policy
from company_access_policy import has_capability

BUDGET_ACTION = "wallet.budget.policy.update"
BUDGET_PAYLOAD_KEYS = {
    "tenant_id", "daily_limit_units", "monthly_limit_units",
    "unlimited_enabled", "unlimited_expires_at",
}


def _platform_admin(check):
    return bool(check()) and has_capability("superadmin", "platform.approval.review") and has_capability("superadmin", "platform.approval.execute")


def _tenant_id_ok(value):
    return bool(re.fullmatch(r"[a-f0-9]{32}", str(value or "")))


def _build_budget_payload(tenant_id, data):
    if not isinstance(data, dict):
        raise ValueError("بيانات سياسة الميزانية غير صالحة.")
    allowed = {
        "daily_limit_units", "monthly_limit_units", "unlimited_enabled",
        "unlimited_expires_at",
    }
    if set(data) - allowed:
        raise ValueError("الطلب يحتوي حقولاً غير مسموح بتغييرها.")
    daily = data.get("daily_limit_units")
    monthly = data.get("monthly_limit_units")
    unlimited = data.get("unlimited_enabled", False)
    if isinstance(daily, bool) or not isinstance(daily, int) or daily < 0:
        raise ValueError("الحد اليومي يجب أن يكون عدداً صحيحاً غير سالب.")
    if isinstance(monthly, bool) or not isinstance(monthly, int) or monthly < 0:
        raise ValueError("الحد الشهري يجب أن يكون عدداً صحيحاً غير سالب.")
    if not isinstance(unlimited, bool):
        raise ValueError("unlimited_enabled يجب أن تكون قيمة منطقية صريحة.")
    expiry = data.get("unlimited_expires_at")
    if unlimited:
        if daily != 0 or monthly != 0 or not isinstance(expiry, str) or not expiry.strip():
            raise ValueError("Unlimited يتطلب حدين صفريين وموعد انتهاء صريحاً.")
        try:
            expiry_dt = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("موعد انتهاء Unlimited يجب أن يكون ISO-8601.") from exc
        if expiry_dt.tzinfo is None or expiry_dt <= datetime.now(timezone.utc):
            raise ValueError("موعد انتهاء Unlimited يجب أن يكون مستقبلياً ومحدداً بمنطقة زمنية.")
        expiry = expiry_dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    elif daily <= 0 or monthly <= 0 or expiry not in (None, ""):
        raise ValueError("السياسة المحدودة تتطلب حدين موجبين ولا تقبل تاريخ Unlimited.")
    return {
        "tenant_id": str(tenant_id),
        "daily_limit_units": daily,
        "monthly_limit_units": monthly,
        "unlimited_enabled": unlimited,
        "unlimited_expires_at": expiry.strip() if isinstance(expiry, str) and expiry.strip() else None,
    }


def create_approval_center_blueprint(
    *, db_factory, tenant_context, tenant_path_resolver, platform_admin_check,
    wallet_db_path, default_daily, default_monthly,
):
    bp = Blueprint("approval_center_governance", __name__)

    def _tenant_db(tenant_id):
        if not _tenant_id_ok(tenant_id):
            return None
        return tenant_path_resolver(tenant_id)

    @bp.route("/api/wallet/budgets/<tenant_id>/approval-requests", methods=["POST"])
    def request_budget_policy_change(tenant_id):
        current_tenant = str(session.get("tenant_id") or "")
        if current_tenant == "legacy" or current_tenant != str(tenant_id):
            return jsonify(error="لا يمكن إنشاء طلب ميزانية خارج مساحة العميل الحالية.", code="tenant_scope_denied"), 403
        if not has_capability(session.get("tenant_role"), "budget.policy.request"):
            return jsonify(error="طلب تعديل الميزانية متاح لمالك الحساب أو مديره فقط.", code="approval_request_forbidden"), 403
        data = request.get_json(silent=True) or {}
        reason = str(data.get("reason") or "").strip()
        idem = str(data.get("idempotency_key") or "").strip()
        if not reason or len(reason) > 1000 or not idem or len(idem) > 128:
            return jsonify(error="السبب ومفتاح التكرار مطلوبان.", code="approval_request_invalid"), 400
        try:
            payload = _build_budget_payload(tenant_id, data.get("policy") or {})
            path = _tenant_db(tenant_id)
            if not path:
                return jsonify(error="مساحة العميل غير موجودة.", code="tenant_not_found"), 404
            with tenant_context(path):
                with db_factory(path) as conn:
                    init_company_brain_schema(conn)
                    row = create_approval_request(
                        conn, action_type=BUDGET_ACTION, action_payload=payload,
                        reason=reason,
                        requester_id=str(session.get("tenant_user_id") or ""),
                        idempotency_key=idem,
                        expires_in_hours=data.get("expires_in_hours", 24),
                        tenant_id=tenant_id,
                    )
            return jsonify(ok=True, status=row["status"], request_id=row["approval_id"],
                           action_sha256=row["action_sha256"], expires_at=row["expires_at"],
                           human_approval_required=True), 201
        except (TypeError, ValueError) as exc:
            return jsonify(error=str(exc), code="approval_request_invalid"), 400

    @bp.route("/api/platform/approval-center/tenants/<tenant_id>/requests", methods=["GET"])
    def platform_list_tenant_approvals(tenant_id):
        if not _platform_admin(platform_admin_check):
            return jsonify(error="مركز الاعتمادات الحساسة متاح لمسؤول المنصة فقط.", code="platform_admin_required"), 403
        path = _tenant_db(tenant_id)
        if not path:
            return jsonify(error="مساحة العميل غير موجودة.", code="tenant_not_found"), 404
        status = request.args.get("status", "pending")
        try:
            with tenant_context(path):
                with db_factory(path) as conn:
                    init_company_brain_schema(conn)
                    rows = list_approval_requests(conn, status=status, limit=request.args.get("limit", 50, type=int))
            for row in rows:
                row["action_payload"] = json.loads(row.pop("action_payload_json"))
            return jsonify(tenant_id=tenant_id, requests=rows)
        except ValueError as exc:
            return jsonify(error=str(exc), code="approval_query_invalid"), 400

    @bp.route("/api/platform/approval-center/tenants/<tenant_id>/requests/<approval_id>/decision", methods=["POST"])
    def platform_decide_tenant_approval(tenant_id, approval_id):
        if not _platform_admin(platform_admin_check):
            return jsonify(error="اعتماد الإجراءات الحساسة متاح لمسؤول المنصة فقط.", code="platform_admin_required"), 403
        path = _tenant_db(tenant_id)
        if not path:
            return jsonify(error="مساحة العميل غير موجودة.", code="tenant_not_found"), 404
        data = request.get_json(silent=True) or {}
        if data.get("confirmed") is not True:
            return jsonify(error="يلزم تأكيد بشري صريح للقرار.", code="explicit_confirmation_required"), 400
        decision = data.get("decision")
        if decision not in ("approve", "reject"):
            return jsonify(error="القرار يجب أن يكون approve أو reject.", code="decision_invalid"), 400
        try:
            with tenant_context(path):
                with db_factory(path) as conn:
                    init_company_brain_schema(conn)
                    row = decide_approval_request(
                        conn, approval_id, approve=(decision == "approve"),
                        actor_id=str(session.get("platform_admin_id") or ""),
                        actor_role="superadmin",
                        expected_action_sha256=data.get("action_sha256"),
                        reason=data.get("reason", ""),
                    )
            if row is None:
                return jsonify(error="طلب الاعتماد غير موجود في مساحة العميل المحددة.", code="approval_not_found"), 404
            row.pop("action_payload_json", None)
            return jsonify(ok=True, request=row, execution_performed=False)
        except ValueError as exc:
            return jsonify(error=str(exc), code="approval_decision_rejected"), 409

    @bp.route("/api/platform/approval-center/tenants/<tenant_id>/requests/<approval_id>/execute", methods=["POST"])
    def platform_execute_tenant_approval(tenant_id, approval_id):
        if not _platform_admin(platform_admin_check):
            return jsonify(error="تنفيذ الإجراءات الحساسة متاح لمسؤول المنصة فقط.", code="platform_admin_required"), 403
        path = _tenant_db(tenant_id)
        if not path:
            return jsonify(error="مساحة العميل غير موجودة.", code="tenant_not_found"), 404
        data = request.get_json(silent=True) or {}
        expected_sha = str(data.get("action_sha256") or "")
        if data.get("confirmed") is not True or not re.fullmatch(r"[a-f0-9]{64}", expected_sha):
            return jsonify(error="يلزم تأكيد بشري وبصمة SHA-256 للإجراء المعتمد.", code="execution_confirmation_required"), 400
        actor = str(session.get("platform_admin_id") or "")
        try:
            with tenant_context(path):
                with db_factory(path) as conn:
                    init_company_brain_schema(conn)
                    conn.execute("BEGIN IMMEDIATE")
                    claimed = claim_approved_action(
                        conn, approval_id, tenant_id=tenant_id,
                        expected_action_sha256=expected_sha, actor_id=actor,
                        supported_action_types={BUDGET_ACTION},
                    )
                    if claimed is None:
                        conn.rollback()
                        return jsonify(error="طلب الاعتماد غير موجود في مساحة العميل المحددة.", code="approval_not_found"), 404
                    if claimed.get("expired"):
                        conn.commit()
                        return jsonify(error="انتهت صلاحية الاعتماد قبل التنفيذ.", code="approval_expired"), 409
                    payload = claimed["action_payload"]
                    if set(payload) != BUDGET_PAYLOAD_KEYS or payload.get("tenant_id") != tenant_id:
                        raise ValueError("حمولة الميزانية لا تطابق المستأجر أو المخطط المعتمد.")
                    policy = set_tenant_budget_policy(
                        wallet_db_path(), tenant_id,
                        daily_limit_units=payload["daily_limit_units"],
                        monthly_limit_units=payload["monthly_limit_units"],
                        actor_user_id=actor,
                        reason=claimed["reason"],
                        unlimited_enabled=payload["unlimited_enabled"],
                        approval_ref=approval_id,
                        unlimited_expires_at=payload["unlimited_expires_at"],
                    )
                    result_hash = complete_approved_action(
                        conn, approval_id, execution_token=claimed["execution_token"],
                        result={"tenant_id": tenant_id, "policy": policy},
                    )
                    conn.commit()
            return jsonify(ok=True, approval_id=approval_id, execution_status="completed",
                           policy=policy, result_sha256=result_hash)
        except (TypeError, ValueError) as exc:
            return jsonify(error=str(exc), code="approved_action_rejected"), 409
        except Exception:
            return jsonify(error="تعذر تنفيذ الإجراء المعتمد؛ لم يتم تأكيد نجاحه.", code="approved_action_failed"), 503

    return bp
