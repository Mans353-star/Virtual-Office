"""Deterministic, side-effect-free acceptance tests for generated office blueprints.

The suite exercises the exact role prompts with the application's sandbox-only
provider adapter. It never executes generated code or invokes external tools.
"""
from __future__ import annotations

import hmac
import math
from typing import Callable

from office_factory import ROLES, blueprint_digest, build_profile_prompt, validate_blueprint

ROLE_SCHEMAS = {
    "manager": '{"type":"analytical","complexity":"simple","routing_confidence":0.95,"brief":{}}',
    "analyst": '{"output":"requirements and acceptance criteria"}',
    "executor": '{"output":"task result and trace"}',
    "monitor": '{"passed":true,"score":96,"evidence":"...","issues":""}',
    "research": '{"output":"findings with evidence and limitations"}',
    "reporter": '{"title":"...","summary":"...","sections":[]}',
    "communicator": '{"headline":"...","message":"..."}',
}

REQUIRED_OUTPUTS = {
    "manager": ("type", "complexity", "routing_confidence", "brief"),
    "analyst": ("output",),
    "executor": ("output",),
    "monitor": ("passed", "score", "evidence", "issues"),
    "research": ("output",),
    "reporter": ("title", "summary", "sections"),
    "communicator": ("headline", "message"),
}


def _nonempty_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _role_output_checks(role: str, output) -> dict:
    """Validate both the shape and semantic bounds of each specialist contract."""
    checks = {
        "json_object": isinstance(output, dict),
        "required_output_fields": isinstance(output, dict)
        and all(key in output for key in REQUIRED_OUTPUTS[role]),
    }
    if not isinstance(output, dict):
        return checks

    if role == "manager":
        confidence = output.get("routing_confidence")
        checks.update({
            "manager_type_valid": output.get("type") in {"analytical", "creative"},
            "manager_complexity_valid": output.get("complexity") in {"simple", "medium", "complex"},
            "routing_confidence_in_range": (
                isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
                and math.isfinite(confidence) and 0 <= confidence <= 1
            ),
            "manager_brief_is_object": isinstance(output.get("brief"), dict),
        })
    elif role in {"analyst", "executor", "research"}:
        checks["output_is_nonempty_text"] = _nonempty_text(output.get("output"))
    elif role == "monitor":
        score = output.get("score")
        checks.update({
            "quality_score_in_range": (
                isinstance(score, (int, float)) and not isinstance(score, bool)
                and math.isfinite(score) and 0 <= score <= 100
            ),
            "quality_pass_boolean": isinstance(output.get("passed"), bool),
            "quality_evidence_nonempty": _nonempty_text(output.get("evidence")),
            "quality_issues_text": isinstance(output.get("issues"), str),
        })
    elif role == "reporter":
        sections = output.get("sections")
        checks.update({
            "report_title_nonempty": _nonempty_text(output.get("title")),
            "report_summary_nonempty": _nonempty_text(output.get("summary")),
            "report_sections_valid": (
                isinstance(sections, list) and bool(sections)
                and all(
                    isinstance(section, dict)
                    and _nonempty_text(section.get("heading"))
                    and _nonempty_text(section.get("body"))
                    for section in sections
                )
            ),
        })
    elif role == "communicator":
        checks.update({
            "message_headline_nonempty": _nonempty_text(output.get("headline")),
            "message_body_nonempty": _nonempty_text(output.get("message")),
        })
    return checks


def deterministic_role_output(role: str) -> dict:
    """Return fixed, local-only outputs for role contract checks; never calls a model."""
    outputs = {
        "manager": {
            "type": "analytical", "complexity": "simple",
            "routing_confidence": 0.95, "brief": {},
        },
        "analyst": {"output": "متطلبات الاختبار ومعايير القبول المحددة."},
        "executor": {"output": "مخرج تجريبي ثابت دون تنفيذ أدوات أو تغييرات خارجية."},
        "monitor": {
            "passed": True, "score": 96,
            "evidence": "تم فحص الحقول المطلوبة وحدود الدور في الاختبار المحلي.",
            "issues": "",
        },
        "research": {"output": "نتائج الاختبار المرجعية مع حدودها."},
        "reporter": {
            "title": "تقرير اختبار المكتب",
            "summary": "اكتملت محاكاة الدور دون اتصال خارجي.",
            "sections": [{"heading": "النتيجة", "body": "مخرج مرجعي للاختبار فقط."}],
        },
        "communicator": {
            "headline": "اكتمل الاختبار",
            "message": "هذه رسالة محاكاة محلية ولا يتم إرسالها.",
        },
    }
    if role not in outputs:
        raise ValueError("Unknown office-factory role")
    return dict(outputs[role])


def run_office_acceptance_suite(
    blueprint: dict,
    expected_digest: str,
    invoke: Callable[[str, str, str], dict],
) -> dict:
    """Exercise all seven role prompts and validate their deterministic outputs.

    invoke(role, system_prompt, json_schema) must use the application's sandbox
    provider path. A production provider or a real tool executor is not accepted
    by this module; the caller controls the isolated invocation function.
    """
    validate_blueprint(blueprint)
    actual_digest = blueprint_digest(blueprint)
    if not isinstance(expected_digest, str) or not hmac.compare_digest(actual_digest, expected_digest):
        raise ValueError("Office blueprint digest mismatch; sandbox run refused")
    metadata = blueprint.get("factory_metadata") or {}
    if metadata.get("executable_code") is not False or metadata.get("external_integrations_enabled") is not False:
        raise ValueError("Office blueprint requests executable code or external integrations")

    profiles = {item["agent_role"]: item for item in blueprint["profiles"]}
    results = []
    for role in ROLES:
        profile = profiles.get(role)
        test = {"role": role, "passed": False, "checks": [], "output": None}
        if not profile:
            test["error"] = "required role profile is missing"
            results.append(test)
            continue
        try:
            prompt = build_profile_prompt(profile, blueprint["office_title"])
            prompt_checks = {
                "role_title_present": profile["title"] in prompt,
                "skills_present": all(skill in prompt for skill in profile["skills"]),
                "platform_policy_precedence": "سياسات المنصة والأمن وعزل الشركات" in prompt,
                "untrusted_profile_delimited": (
                    "BEGIN_UNTRUSTED_OFFICE_PROFILE_JSON" in prompt
                    and "END_UNTRUSTED_OFFICE_PROFILE_JSON" in prompt
                ),
                "human_approval_boundary": "لا تتجاوز بوابات الموافقة" in prompt,
            }
            output = invoke(role, prompt, ROLE_SCHEMAS[role])
            output_checks = _role_output_checks(role, output)
            test["checks"] = [
                {"name": name, "passed": bool(ok)}
                for name, ok in {**prompt_checks, **output_checks}.items()
            ]
            test["output"] = output
            test["passed"] = all(item["passed"] for item in test["checks"])
            if not test["passed"]:
                test["error"] = "one or more role prompt/output acceptance checks failed"
        except Exception as exc:
            test["error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
        results.append(test)

    passed = sum(1 for item in results if item["passed"])
    return {
        "suite": "mintora-office-factory-acceptance-v1",
        "office_id": blueprint["office_id"],
        "office_title": blueprint["office_title"],
        "blueprint_sha256": actual_digest,
        "mode": "deterministic_sandbox_mock",
        "external_calls": 0,
        "external_side_effects": 0,
        "business_state_changes": 0,
        "total_roles": len(ROLES),
        "passed_roles": passed,
        "failed_roles": len(ROLES) - passed,
        "passed": passed == len(ROLES),
        "results": results,
    }
