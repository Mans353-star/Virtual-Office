"""Role-based authorization tests for tenant administration endpoints."""
import sqlite3

import app as mintora_app
import mintora_security
import mintora_tenants
import pytest


from security_test_helpers import set_platform_admin_session


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    previous_testing = mintora_app.app.config.get("TESTING", False)
    previous_paths = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "UPLOAD_DIR": mintora_app.UPLOAD_DIR,
        "OUTPUT_DIR": mintora_app.OUTPUT_DIR,
        "TENANT_DATA_DIR": mintora_app.TENANT_DATA_DIR,
        "TENANT_REGISTRY_PATH": mintora_app.TENANT_REGISTRY_PATH,
        "PLATFORM_ADMIN_DB_PATH": mintora_app.PLATFORM_ADMIN_DB_PATH,
    }
    previous_rate_db = mintora_security.RATE_LIMIT_DB
    monkeypatch.setattr(mintora_security, "RATE_LIMIT_DB", str(tmp_path / "rate-limits.sqlite3"))
    mintora_app.DB_PATH = str(tmp_path / "tenant-admin.db")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.UPLOAD_DIR = str(tmp_path / "uploads")
    mintora_app.OUTPUT_DIR = str(tmp_path / "outputs")
    mintora_app.TENANT_DATA_DIR = str(tmp_path / "tenants")
    mintora_app.TENANT_REGISTRY_PATH = str(tmp_path / "registry.sqlite3")
    mintora_app.PLATFORM_ADMIN_DB_PATH = str(tmp_path / "platform-admin.sqlite3")
    mintora_app.app.config["TESTING"] = False
    mintora_tenants.init_registry(mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR)
    tenant = mintora_tenants.provision_tenant(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR,
        "Authorization Test", "authorization-owner@example.test",
        "Authorization-Owner-Password-1",
    )
    # Keep direct db() calls in these tests aligned with the authenticated tenant DB.
    mintora_app.DB_PATH = tenant["db_path"]
    mintora_app.init_platform_admin_db(mintora_app.PLATFORM_ADMIN_DB_PATH)
    mintora_app.init_db(tenant["db_path"])
    with mintora_app.app.test_client() as client:
        client._mintora_test_tenant = tenant
        yield client
    mintora_security.RATE_LIMIT_DB = previous_rate_db
    mintora_app.app.config["TESTING"] = previous_testing
    for name, value in previous_paths.items():
        setattr(mintora_app, name, value)


def test_platform_directory_is_platform_admin_only_and_omits_credentials(api_client):
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    denied = api_client.get("/api/admin/directory", headers=headers)
    assert denied.status_code == 403

    set_role(api_client, "superadmin")
    allowed = api_client.get("/api/admin/directory", headers=headers)
    assert allowed.status_code == 200, allowed.get_json()
    payload = allowed.get_json()
    assert "tenants" in payload
    assert all("password_hash" not in user for tenant in payload["tenants"] for user in tenant["users"])
    assert api_client.get("/api/admin/audit", headers=headers).status_code == 200


def set_role(client, role):
    tenant = getattr(client, "_mintora_test_tenant", None)
    if role == "superadmin":
        return set_platform_admin_session(client, mintora_app, "tenant-admin-csrf")
    with client.session_transaction(base_url="http://127.0.0.1") as current:
        current["mintora_authenticated"] = True
        current["tenant_id"] = tenant["tenant_id"] if tenant and role != "superadmin" else "legacy"
        current["tenant_role"] = role
        current["mintora_csrf"] = "tenant-admin-csrf"
        if tenant and role != "superadmin":
            current["tenant_user_id"] = tenant["user_id"]
            current["tenant_token_version"] = 0
            current["tenant_email"] = tenant["email"]
            current["tenant_name"] = tenant["name"]


def test_member_cannot_mutate_offices_hr_reviews_lessons_or_delete_tasks(api_client):
    set_role(api_client, "member")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    requests = [
        ("POST", "/api/offices", {"specialty": "مكتب غير مصرح"}),
        ("PUT", "/api/offices/1", {"specialty": "تعديل غير مصرح"}),
        ("DELETE", "/api/offices/1", {}),
        ("GET", "/api/hr/requests", None),
        ("GET", "/api/office-logic/profiles", None),
        ("PUT", "/api/offices/1/logic", {"profile_office_id": "content_creation"}),
        ("GET", "/api/offices/1/logic/history", None),
        ("POST", "/api/hr/requests/1/approve", {}),
        ("GET", "/api/manager/reviews", None),
        ("POST", "/api/manager/reviews/1/confirm", {"confirm": True}),
        ("POST", "/api/learning/lessons", {"lesson": "درس غير مصرح"}),
        ("POST", "/api/voice", {"text": "أسلوب مشترك غير مصرح"}),
        ("DELETE", "/api/tasks/1", {}),
        ("POST", "/api/tasks/1/status", {"status": "done"}),
    ]
    for method, path, payload in requests:
        response = api_client.open(
            path,
            method=method,
            json=payload,
            headers=headers,
        )
        assert response.status_code == 403, (
            f"{method} {path} returned {response.status_code}, expected 403"
        )
        assert response.get_json()["code"] in {"tenant_admin_required", "office_admin_required"}


@pytest.mark.parametrize("role", ["owner", "admin", "superadmin"])
def test_tenant_admin_can_access_governance_endpoints(api_client, role):
    set_role(api_client, role)
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    assert api_client.get("/api/hr/requests", headers=headers).status_code == 200
    assert api_client.get("/api/manager/reviews", headers=headers).status_code == 200
    created = api_client.post(
        "/api/offices",
        json={"specialty": f"مكتب تجريبي {role}", "slug": f"test_{role}"},
        headers=headers,
    )
    assert created.status_code == 201
    lesson = api_client.post(
        "/api/learning/lessons",
        json={"lesson": "درس مؤسسي معتمد من مدير الحساب", "confidence": 0.7},
        headers=headers,
    )
    assert lesson.status_code == 201



def test_hr_can_bind_versioned_office_logic_and_router_uses_it(api_client):
    from agent_profile_registry import get_agent_profile

    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    created = api_client.post(
        "/api/offices",
        json={"specialty": "مكتب محتوى تجريبي", "slug": "demo_content_office"},
        headers=headers,
    )
    assert created.status_code == 201
    office = created.get_json()

    available = api_client.get("/api/office-logic/profiles", headers=headers)
    assert available.status_code == 200
    assert "content_creation" in {
        item["profile_office_id"] for item in available.get_json()["profiles"]
    }

    first = api_client.put(
        f"/api/offices/{office['id']}/logic",
        json={"profile_office_id": "content_creation"},
        headers=headers,
    )
    assert first.status_code == 200
    assert first.get_json()["version"] == 1

    current = api_client.get(f"/api/offices/{office['id']}/logic", headers=headers)
    assert current.status_code == 200
    assert current.get_json()["binding"]["profile_office_id"] == "content_creation"

    second = api_client.put(
        f"/api/offices/{office['id']}/logic",
        json={"profile_office_id": "content_creation"},
        headers=headers,
    )
    assert second.status_code == 200
    assert second.get_json()["version"] == 2

    history = api_client.get(
        f"/api/offices/{office['id']}/logic/history",
        headers=headers,
    )
    assert history.status_code == 200
    assert [item["version"] for item in history.get_json()["history"]] == [2, 1]
    assert {
        item["profile_office_id"] for item in history.get_json()["history"]
    } == {"content_creation"}

    expected_title = get_agent_profile("content_creation", "executor")["title"]
    prompt = mintora_app.agent_system(
        "executor",
        {"id": office["id"], "slug": office["slug"], "specialty": office["specialty"]},
        "نفّذ المهمة",
        '{"result": "text"}',
    )
    assert expected_title in prompt
    assert "المكتب المستهدف: مكتب محتوى تجريبي" in prompt

    invalid = api_client.put(
        f"/api/offices/{office['id']}/logic",
        json={"profile_office_id": "../outside"},
        headers=headers,
    )
    assert invalid.status_code == 400



def test_hr_approval_binds_selected_profile_to_new_office(api_client, monkeypatch):
    set_role(api_client, "owner")
    monkeypatch.setattr(mintora_app, "AUTO_RUN", False)
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    with mintora_app.db() as conn:
        request_id = conn.execute(
            """INSERT INTO hr_requests
               (requested_specialty, task_title, task_description, reason, status, created_at)
               VALUES (?, ?, ?, ?, 'pending_creation', ?)""",
            (
                "مكتب هندسة الطاقة المتجددة",
                "مهمة اختبار",
                "حلل نظام طاقة شمسية",
                "لا يوجد مكتب مطابق",
                mintora_app.now_iso(),
            ),
        ).lastrowid

    response = api_client.post(
        f"/api/hr/requests/{request_id}/approve",
        json={"profile_office_id": "general_engineering"},
        headers=headers,
    )
    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    assert payload["profile_office_id"] == "general_engineering"
    assert payload["logic_version"] == 1

    binding = api_client.get(
        f"/api/offices/{payload['desk_id']}/logic",
        headers=headers,
    )
    assert binding.status_code == 200
    assert binding.get_json()["binding"]["profile_office_id"] == "general_engineering"



def test_admin_cannot_manually_mark_task_done_outside_pipeline(api_client):
    set_role(api_client, "owner")
    response = api_client.post(
        "/api/tasks/999/status",
        json={"status": "done"},
        headers={"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"},
    )
    assert response.status_code == 403
    assert response.get_json()["code"] == "pipeline_owned_status"


def test_hr_role_can_manage_offices_without_general_admin_privileges(api_client):
    set_role(api_client, "hr")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    assert api_client.get("/api/hr/requests", headers=headers).status_code == 200
    assert api_client.get("/api/office-logic/profiles", headers=headers).status_code == 200
    created = api_client.post(
        "/api/offices",
        json={"specialty": "مكتب HR تجريبي", "slug": "hr_demo_office"},
        headers=headers,
    )
    assert created.status_code == 201
    office_id = created.get_json()["id"]
    bound = api_client.put(
        f"/api/offices/{office_id}/logic",
        json={"profile_office_id": "content_creation"},
        headers=headers,
    )
    assert bound.status_code == 200
    assert api_client.get("/api/manager/reviews", headers=headers).status_code == 403
    assert api_client.post(
        "/api/voice", json={"text": "غير مسموح"}, headers=headers,
    ).status_code == 403
    assert api_client.delete(
        "/api/tasks/1", headers=headers,
    ).status_code == 403


def test_failed_login_is_audited_without_plaintext_username_or_password(api_client):
    username = "unknown-user@mintora.invalid"
    response = api_client.post(
        "/api/auth/login",
        json={"username": username, "password": "not-a-real-password"},
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 401
    with mintora_app.db(mintora_app.DB_PATH) as conn:
        row = conn.execute(
            """SELECT actor_email,status_code FROM audit_events
               WHERE path='/api/auth/login' ORDER BY id DESC LIMIT 1"""
        ).fetchone()
    assert row is not None
    assert row["actor_email"].startswith("sha256:")
    assert username not in row["actor_email"]
    assert row["status_code"] == 401


def test_non_superadmin_cannot_access_platform_wallet_admin_operations(api_client):
    # Keep the authenticated legacy session ID; change only the role so the
    # request reaches the platform-wallet authorization guard (not login validation).
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    requests = [
        ("GET", "/api/wallet/admin/summary", None),
        ("GET", "/api/wallet/admin/reservations", None),
        ("GET", "/api/wallet/admin/reconciliation", None),
        ("POST", "/api/wallet/admin/fund-platform", {}),
        ("POST", "/api/wallet/admin/topup-requests/not-a-real-request/approve", {}),
        ("POST", "/api/wallet/admin/topup-requests/not-a-real-request/reject", {}),
        ("POST", "/api/wallet/admin/reservations/not-a-real-reservation/release", {}),
    ]
    for method, path, payload in requests:
        response = api_client.open(path, method=method, json=payload, headers=headers)
        assert response.status_code == 403, (
            f"tenant owner {method} {path} returned {response.status_code}, expected 403"
        )



def test_platform_admin_can_cancel_and_reactivate_customer_office_without_deleting_history(api_client):
    tenant = mintora_tenants.provision_tenant(
        mintora_app.TENANT_REGISTRY_PATH,
        mintora_app.TENANT_DATA_DIR,
        "Office Subscription Customer",
        "office-subscription@example.test",
        "Office-Subscription-Password-1",
    )
    mintora_app.init_db(tenant["db_path"])
    with mintora_app.db(tenant["db_path"]) as conn:
        office_cursor = conn.execute(
            """INSERT INTO offices (slug,specialty,provider,model,created_at,is_active)
               VALUES(?,?,?,?,?,1)""",
            ("subscription_test_office", "مكتب اختبار الاشتراك", "gemini", "test-model", mintora_app.now_iso()),
        )
        office_id = office_cursor.lastrowid
        task_cursor = conn.execute(
            """INSERT INTO tasks (desk_id,title,description,status,progress,created_at)
               VALUES(?,?,?,'new',0,?)""",
            (office_id, "مهمة محفوظة", "اختبار الاحتفاظ بالمهمة بعد إلغاء الاشتراك", mintora_app.now_iso()),
        )
        task_id = task_cursor.lastrowid

    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    set_role(api_client, "owner")
    denied = api_client.patch(
        f"/api/admin/tenants/{tenant['tenant_id']}/offices/{office_id}/subscription",
        json={"status": "cancelled"}, headers=headers,
    )
    assert denied.status_code == 403

    set_role(api_client, "superadmin")
    cancelled = api_client.patch(
        f"/api/admin/tenants/{tenant['tenant_id']}/offices/{office_id}/subscription",
        json={"status": "cancelled"}, headers=headers,
    )
    assert cancelled.status_code == 200, cancelled.get_json()
    assert cancelled.get_json()["wallet_unchanged"] is True
    assert cancelled.get_json()["historical_tasks_preserved"] is True

    with mintora_app.db(tenant["db_path"]) as conn:
        office = conn.execute("SELECT is_active FROM offices WHERE id=?", (office_id,)).fetchone()
        task = conn.execute("SELECT id FROM tasks WHERE id=? AND desk_id=?", (task_id, office_id)).fetchone()
    assert office["is_active"] == 0
    assert task["id"] == task_id

    with api_client.session_transaction(base_url="http://127.0.0.1") as current:
        current["mintora_authenticated"] = True
        current["mintora_csrf"] = "tenant-admin-csrf"
        current["tenant_id"] = tenant["tenant_id"]
        current["tenant_user_id"] = tenant["user_id"]
        current["tenant_role"] = "owner"
        current["tenant_token_version"] = 0
        current["tenant_email"] = tenant["email"]
        current["tenant_name"] = tenant["name"]
    visible_offices = api_client.get("/api/offices", headers=headers)
    assert visible_offices.status_code == 200
    assert office_id not in {item["id"] for item in visible_offices.get_json()["offices"]}
    blocked_task = api_client.post(
        "/api/tasks",
        json={"description": "محاولة استخدام مكتب ملغي", "desk_id": office_id},
        headers=headers,
    )
    assert blocked_task.status_code == 403

    set_role(api_client, "superadmin")
    overview = api_client.get("/api/admin/overview", headers=headers)
    assert overview.status_code == 200, overview.get_json()
    customer = next(item for item in overview.get_json()["tenants"] if item["tenant_id"] == tenant["tenant_id"])
    listed_office = next(item for item in customer["offices"] if item["office_id"] == str(office_id))
    assert listed_office["is_active"] == 0

    reactivated = api_client.patch(
        f"/api/admin/tenants/{tenant['tenant_id']}/offices/{office_id}/subscription",
        json={"status": "active"}, headers=headers,
    )
    assert reactivated.status_code == 200, reactivated.get_json()
    with mintora_app.db(tenant["db_path"]) as conn:
        assert conn.execute("SELECT is_active FROM offices WHERE id=?", (office_id,)).fetchone()["is_active"] == 1


def test_office_factory_draft_requires_approval_and_binds_custom_profiles(api_client, monkeypatch):
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    payload = {
        "office_id": "customer_success_factory",
        "office_title": "مكتب نجاح العملاء",
        "purpose": "متابعة تجربة العميل وتحليل الشكاوى وتحسين جودة الخدمة.",
        "task_types": ["متابعة الطلبات", "تحليل الشكاوى", "تقارير رضا العملاء"],
        "boundaries": ["لا تعد العميل بتعويض دون موافقة.", "لا ترسل رسائل خارجية دون اعتماد."],
    }
    created = api_client.post("/api/office-factory/drafts", json=payload, headers=headers)
    assert created.status_code == 201, created.get_json()
    draft = created.get_json()
    assert draft["status"] == "draft"
    assert len(draft["blueprint"]["profiles"]) == 7

    listed = api_client.get("/api/office-factory/drafts", headers=headers)
    assert listed.status_code == 200
    assert listed.get_json()["drafts"][0]["id"] == draft["draft_id"]

    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", True)
    sandbox = api_client.post(
        f"/api/office-factory/drafts/{draft['draft_id']}/sandbox-test",
        json={}, headers=headers,
    )
    assert sandbox.status_code == 200, sandbox.get_json()
    approved = api_client.post(
        f"/api/office-factory/drafts/{draft['draft_id']}/approve",
        json={"confirm": True},
        headers=headers,
    )
    assert approved.status_code == 201, approved.get_json()
    office = approved.get_json()
    assert office["profile_office_id"] == f"factory:{draft['draft_id']}"

    binding = api_client.get(f"/api/offices/{office['office_id']}/logic", headers=headers)
    assert binding.status_code == 200
    assert binding.get_json()["binding"]["profile_office_id"] == office["profile_office_id"]

    prompt = mintora_app.agent_system(
        "executor",
        {"id": office["office_id"], "slug": office["office_slug"], "specialty": office["office_title"]},
        "نفذ متابعة طلب عميل",
        '{"result":"text"}',
    )
    assert "مكتب نجاح العملاء" in prompt
    assert "المهارات المعتمدة" in prompt
    assert "لا تتجاوز بوابات الموافقة" in prompt

    repeated = api_client.post(
        f"/api/office-factory/drafts/{draft['draft_id']}/approve",
        json={"confirm": True},
        headers=headers,
    )
    assert repeated.status_code == 409
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with mintora_app.db() as conn:
            conn.execute(
                "UPDATE office_factory_drafts SET blueprint_json='{}' WHERE id=?",
                (draft["draft_id"],),
            )


def test_office_factory_approval_is_blocked_until_sandbox_acceptance(api_client):
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    created = api_client.post(
        "/api/office-factory/drafts",
        json={
            "office_id": "approval_requires_sandbox",
            "office_title": "مكتب اعتماد مشروط",
            "purpose": "اختبار اشتراط تقرير Sandbox.",
            "task_types": ["تحليل", "تنفيذ", "مراجعة"],
            "boundaries": ["لا اتصالات خارجية."],
        },
        headers=headers,
    )
    assert created.status_code == 201
    draft_id = created.get_json()["draft_id"]
    response = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/approve",
        json={"confirm": True},
        headers=headers,
    )
    assert response.status_code == 409
    assert "Sandbox" in response.get_json()["error"]


def test_office_factory_rejects_tampered_blueprint_before_approval(api_client):
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    created = api_client.post(
        "/api/office-factory/drafts",
        json={
            "office_id": "tamper_test_office",
            "office_title": "مكتب اختبار سلامة البصمة",
            "purpose": "اختبار منع اعتماد ملف تم تغييره.",
            "task_types": ["اختبار"],
            "boundaries": ["لا تتجاوز الموافقات."],
        },
        headers=headers,
    )
    assert created.status_code == 201
    draft_id = created.get_json()["draft_id"]
    with mintora_app.db() as conn:
        conn.execute(
            "UPDATE office_factory_drafts SET blueprint_json=? WHERE id=?",
            ('{"schema_version":"1.0","profiles":[]}', draft_id),
        )
    rejected = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/approve",
        json={"confirm": True},
        headers=headers,
    )
    assert rejected.status_code == 409
    with mintora_app.db() as conn:
        row = conn.execute(
            "SELECT status,approved_office_id FROM office_factory_drafts WHERE id=?",
            (draft_id,),
        ).fetchone()
    assert row["status"] == "draft"
    assert row["approved_office_id"] is None


def test_member_cannot_create_or_list_office_factory_drafts(api_client):
    set_role(api_client, "member")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    denied_list = api_client.get("/api/office-factory/drafts", headers=headers)
    assert denied_list.status_code == 403
    denied_create = api_client.post(
        "/api/office-factory/drafts",
        json={
            "office_title": "غير مصرح",
            "purpose": "محاولة تجاوز الصلاحيات",
            "task_types": ["مهمة"],
            "boundaries": ["حد"],
        },
        headers=headers,
    )
    assert denied_create.status_code == 403


def test_office_factory_drafts_are_isolated_between_tenants(api_client, monkeypatch):
    tenant_a = getattr(api_client, "_mintora_test_tenant")
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    created = api_client.post(
        "/api/office-factory/drafts",
        json={
            "office_id": "tenant_a_factory",
            "office_title": "مصنع خاص بالشركة أ",
            "purpose": "ملف مهارات خاص بالشركة أ.",
            "task_types": ["مهمة أ"],
            "boundaries": ["لا تشارك البيانات."],
        },
        headers=headers,
    )
    assert created.status_code == 201

    tenant_b = mintora_tenants.provision_tenant(
        mintora_app.TENANT_REGISTRY_PATH,
        mintora_app.TENANT_DATA_DIR,
        "Factory Isolation Tenant B",
        "factory-isolation-b@example.test",
        "Factory-Isolation-Password-1",
    )
    mintora_app.init_db(tenant_b["db_path"])
    with api_client.session_transaction(base_url="http://127.0.0.1") as current:
        current["mintora_authenticated"] = True
        current["mintora_csrf"] = "tenant-admin-csrf"
        current["tenant_id"] = tenant_b["tenant_id"]
        current["tenant_user_id"] = tenant_b["user_id"]
        current["tenant_role"] = "owner"
        current["tenant_token_version"] = 0
        current["tenant_email"] = tenant_b["email"]
        current["tenant_name"] = tenant_b["name"]
    isolated = api_client.get("/api/office-factory/drafts", headers=headers)
    assert isolated.status_code == 200
    assert isolated.get_json()["drafts"] == []
    assert tenant_a["tenant_id"] != tenant_b["tenant_id"]
    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", True)
    cross_tenant_test = api_client.post(
        f"/api/office-factory/drafts/{created.get_json()['draft_id']}/sandbox-test",
        json={},
        headers=headers,
    )
    assert cross_tenant_test.status_code == 404


def test_office_factory_requires_explicit_approval_confirmation(api_client, monkeypatch):
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    created = api_client.post(
        "/api/office-factory/drafts",
        json={
            "office_title": "مكتب بلا معرّف إنجليزي",
            "purpose": "اختبار توليد معرف آمن تلقائياً.",
            "task_types": ["مهمة"],
            "boundaries": ["لا تتجاوز الموافقات."],
        },
        headers=headers,
    )
    assert created.status_code == 201
    assert created.get_json()["office_id"].startswith("factory_office_")
    draft_id = created.get_json()["draft_id"]
    denied = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/approve",
        json={"confirm": False},
        headers=headers,
    )
    assert denied.status_code == 400
    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", True)
    sandbox = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/sandbox-test",
        json={}, headers=headers,
    )
    assert sandbox.status_code == 200, sandbox.get_json()
    approved = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/approve",
        json={"confirm": True},
        headers=headers,
    )
    assert approved.status_code == 201


def test_office_factory_sandbox_endpoint_runs_all_seven_roles_without_external_calls(api_client, monkeypatch):
    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", True)
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    created = api_client.post(
        "/api/office-factory/drafts",
        json={
            "office_id": "sandbox_api_test",
            "office_title": "مكتب اختبار Sandbox",
            "purpose": "اختبار مخرجات الأدوار قبل الاعتماد.",
            "task_types": ["تحليل الطلب", "تنفيذ المهمة", "مراجعة الجودة"],
            "boundaries": ["لا ترسل رسائل خارجية.", "لا تنفذ عمليات مالية."],
        },
        headers=headers,
    )
    assert created.status_code == 201
    draft_id = created.get_json()["draft_id"]
    response = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/sandbox-test",
        json={},
        headers=headers,
    )
    assert response.status_code == 200, response.get_json()
    report = response.get_json()["report"]
    assert report["passed"] is True
    assert report["passed_roles"] == 7
    assert report["external_calls"] == 0
    assert report["external_side_effects"] == 0
    assert report["business_state_changes"] == 0
    assert report["audit_event_recorded"] is True
    with mintora_app.db() as conn:
        status = conn.execute(
            "SELECT status FROM office_factory_drafts WHERE id=?",
            (draft_id,),
        ).fetchone()["status"]
    assert status == "draft"
    approved = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/approve",
        json={"confirm": True},
        headers=headers,
    )
    assert approved.status_code == 201, approved.get_json()


def test_office_factory_sandbox_test_is_available_in_opted_in_development_without_provider_calls(api_client, monkeypatch):
    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", False)
    monkeypatch.setenv("MINTORA_ENV", "development")
    monkeypatch.setenv("MINTORA_OFFICE_FACTORY_SANDBOX_TESTS", "1")
    monkeypatch.setattr(
        mintora_app, "call_with_fallback",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live provider must not be called")),
    )
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    created = api_client.post(
        "/api/office-factory/drafts",
        json={
            "office_id": "dev_sandbox_test",
            "office_title": "مكتب اختبار التطوير",
            "purpose": "اختبار قبول محلي.",
            "task_types": ["تحليل", "تنفيذ", "مراجعة"],
            "boundaries": ["لا اتصالات خارجية."],
        },
        headers=headers,
    )
    assert created.status_code == 201
    tested = api_client.post(
        f"/api/office-factory/drafts/{created.get_json()['draft_id']}/sandbox-test",
        json={}, headers=headers,
    )
    assert tested.status_code == 200, tested.get_json()
    assert tested.get_json()["report"]["passed"] is True


def test_office_factory_approval_rejects_tampered_sandbox_report(api_client, monkeypatch):
    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", True)
    set_role(api_client, "owner")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"}
    created = api_client.post(
        "/api/office-factory/drafts",
        json={
            "office_id": "tampered_sandbox_report",
            "office_title": "مكتب تقرير اختبار معدل",
            "purpose": "اختبار رفض تقرير غير موثوق.",
            "task_types": ["تحليل", "تنفيذ", "مراجعة"],
            "boundaries": ["لا اتصالات خارجية."],
        },
        headers=headers,
    )
    assert created.status_code == 201
    draft_id = created.get_json()["draft_id"]
    tested = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/sandbox-test",
        json={}, headers=headers,
    )
    assert tested.status_code == 200
    with mintora_app.db() as conn:
        conn.execute(
            "UPDATE office_factory_drafts SET sandbox_report_json=? WHERE id=?",
            ("{}", draft_id),
        )
    approval = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/approve",
        json={"confirm": True}, headers=headers,
    )
    assert approval.status_code == 409


def test_office_factory_sandbox_endpoint_is_hidden_outside_sandbox(api_client, monkeypatch):
    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", False)
    monkeypatch.delenv("MINTORA_ENV", raising=False)
    monkeypatch.delenv("MINTORA_OFFICE_FACTORY_SANDBOX_TESTS", raising=False)
    set_role(api_client, "owner")
    response = api_client.post(
        "/api/office-factory/drafts/1/sandbox-test",
        json={},
        headers={"Host": "127.0.0.1", "X-CSRF-Token": "tenant-admin-csrf"},
    )
    assert response.status_code == 404
