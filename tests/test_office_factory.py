import copy

import pytest

from office_factory import (
    ROLES, blueprint_digest, build_office_blueprint,
    build_profile_prompt, validate_blueprint,
)


def sample_blueprint():
    return build_office_blueprint(
        office_id="customer_success",
        office_title="نجاح العملاء",
        purpose="إدارة تجربة العميل ومتابعة طلباته وتحسين رضاه.",
        task_types=["متابعة الطلبات", "تحليل الشكاوى", "تقارير رضا العملاء"],
        boundaries=["لا تعد العميل بتعويض أو استرداد دون موافقة.", "لا ترسل رسائل خارجية دون اعتماد."],
    )


def test_factory_builds_seven_complete_non_overlapping_roles():
    blueprint = sample_blueprint()
    assert len(blueprint["profiles"]) == 7
    assert {p["agent_role"] for p in blueprint["profiles"]} == set(ROLES)
    assert len({p["profile_id"] for p in blueprint["profiles"]}) == 7
    assert all(p["skills"] for p in blueprint["profiles"])
    executor = next(p for p in blueprint["profiles"] if p["agent_role"] == "executor")
    assert "تنفيذ متابعة الطلبات" in executor["skills"]
    assert blueprint["factory_metadata"]["executable_code"] is False
    assert blueprint["factory_metadata"]["external_integrations_enabled"] is False


def test_factory_rejects_invalid_office_ids_and_unbounded_inputs():
    with pytest.raises(ValueError):
        build_office_blueprint(
            office_id="../tenant_b", office_title="مكتب", purpose="غرض",
            task_types=["مهمة"], boundaries=["حد"],
        )
    with pytest.raises(ValueError):
        build_office_blueprint(
            office_id="valid_office", office_title="مكتب", purpose="غرض",
            task_types=[], boundaries=["حد"],
        )
    with pytest.raises(ValueError):
        build_office_blueprint(
            office_id="valid_office", office_title="مكتب", purpose="غرض",
            task_types=["x" * 241], boundaries=["حد"],
        )


def test_blueprint_validation_rejects_missing_or_duplicate_roles():
    blueprint = sample_blueprint()
    malformed = copy.deepcopy(blueprint)
    malformed["profiles"].pop()
    with pytest.raises(ValueError):
        validate_blueprint(malformed)
    malformed = copy.deepcopy(blueprint)
    malformed["profiles"][-1]["agent_role"] = "manager"
    with pytest.raises(ValueError):
        validate_blueprint(malformed)


def test_blueprint_digest_is_stable_and_sensitive_to_content():
    blueprint = sample_blueprint()
    digest = blueprint_digest(blueprint)
    assert digest == blueprint_digest(copy.deepcopy(blueprint))
    changed = copy.deepcopy(blueprint)
    changed["profiles"][0]["responsibility"] += " تعديل"
    assert digest != blueprint_digest(changed)


def test_profile_prompt_contains_scope_skills_and_boundaries():
    blueprint = sample_blueprint()
    profile = next(p for p in blueprint["profiles"] if p["agent_role"] == "executor")
    prompt = build_profile_prompt(profile, blueprint["office_title"])
    assert "نجاح العملاء" in prompt
    assert "المهارات المعتمدة" in prompt
    assert "لا تتجاوز بوابات الموافقة" in prompt


def test_office_factory_requires_explicit_approval_confirmation(api_client):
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
    approved = api_client.post(
        f"/api/office-factory/drafts/{draft_id}/approve",
        json={"confirm": True},
        headers=headers,
    )
    assert approved.status_code == 201
