"""Validate and render the 14 x 7 office-specific agent profile registry."""
from __future__ import annotations

import json
from pathlib import Path

DEFAULT_PROFILES = Path(__file__).with_name("agent_profiles.json")
EXPECTED_ROLES = {
    "manager", "analyst", "executor", "monitor", "research", "reporter", "communicator",
}


def load_profiles(path: str | Path = DEFAULT_PROFILES) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema_version") != "1.0" or data.get("office_count") != 14 or data.get("agent_count") != 98:
        raise ValueError("Agent profile registry header must declare 14 offices and 98 agents")
    profiles = data.get("profiles")
    if not isinstance(profiles, list) or len(profiles) != 98:
        raise ValueError("Exactly 98 agent profiles are required")
    keys = set()
    office_roles = {}
    for profile in profiles:
        if not isinstance(profile, dict):
            raise ValueError("Agent profile must be an object")
        office_id = profile.get("office_id")
        role = profile.get("agent_role")
        key = f"{office_id}:{role}"
        if not isinstance(office_id, str) or not office_id or role not in EXPECTED_ROLES:
            raise ValueError("Invalid office or agent role")
        if key in keys:
            raise ValueError("Duplicate office/agent role profile")
        keys.add(key)
        office_roles.setdefault(office_id, set()).add(role)
        for field in ("title", "responsibility", "domain_focus", "boundary", "handoff_contract", "output_contract"):
            if not isinstance(profile.get(field), str) or not profile[field].strip():
                raise ValueError(f"Agent profile field is missing: {field}")
    if len(office_roles) != 14 or any(roles != EXPECTED_ROLES for roles in office_roles.values()):
        raise ValueError("Each of the 14 offices must define all 7 non-overlapping roles")
    return data


def get_agent_profile(office_id: str, agent_role: str, path: str | Path = DEFAULT_PROFILES) -> dict | None:
    data = load_profiles(path)
    return next(
        (profile for profile in data["profiles"]
         if profile["office_id"] == office_id and profile["agent_role"] == agent_role),
        None,
    )


def build_agent_profile_prompt(
    office_id: str, agent_role: str, office_title: str | None = None,
    path: str | Path = DEFAULT_PROFILES,
) -> str:
    profile = get_agent_profile(office_id, agent_role, path)
    if not profile:
        if agent_role not in EXPECTED_ROLES or not office_id or not office_title:
            raise ValueError("No approved agent profile exists for this office and role")
        # HR-approved dynamic offices inherit the same strict role boundaries,
        # while the domain focus is bound to that new office's own title.
        profile = {
            "title": f"{agent_role} — {office_title}",
            "responsibility": "نفّذ مسؤولية الدور المحددة فقط داخل المكتب المعتمد.",
            "domain_focus": f"نطاق التخصص: {office_title}. لا تنفذ خارج نطاق المكتب.",
            "boundary": "لا تنفذ مسؤوليات أي دور آخر، ولا تتجاوز الموافقات البشرية.",
            "handoff_contract": "سلّم المدخلات والافتراضات والقيود إلى الدور التالي دون تنفيذ مهمته.",
            "output_contract": "التزم بمخطط JSON الذي يحدده AI Router.",
        }
    return "\n".join((
        f"ملف الوكيل: {profile['title']}",
        f"المسؤولية الحصرية: {profile['responsibility']}",
        profile["domain_focus"],
        f"حدود الدور: {profile['boundary']}",
        f"تسليم العمل: {profile['handoff_contract']}",
        f"عقد المخرج: {profile['output_contract']}",
        "ممنوع تنفيذ مسؤوليات أي دور آخر أو ادعاء تنفيذها.",
    ))
