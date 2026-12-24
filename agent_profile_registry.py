"""Load office-specific agent logic from separate files.

Each office owns one JSON file under office_logic/. The legacy consolidated
agent_profiles.json remains readable for backward compatibility and migration.
"""
from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path

DEFAULT_PROFILES = Path(__file__).with_name("office_logic")
LEGACY_PROFILES = Path(__file__).with_name("agent_profiles.json")
EXPECTED_ROLES = {
    "manager", "analyst", "executor", "monitor", "research", "reporter", "communicator",
}


def _validate_profiles(data: dict) -> dict:
    profiles = data.get("profiles")
    if not isinstance(profiles, list):
        raise ValueError("Agent profiles must be a list")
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
    if any(roles != EXPECTED_ROLES for roles in office_roles.values()):
        raise ValueError("Each office must define all 7 non-overlapping roles")
    return {
        "schema_version": "1.0",
        "office_count": len(office_roles),
        "agent_count": len(profiles),
        "roles_per_office": 7,
        "profiles": profiles,
    }


def _load_profiles_uncached(path: str | Path) -> dict:
    source = Path(path)
    if source.is_dir():
        profiles = []
        office_ids = set()
        files = sorted(source.glob("*.json"))
        if not files:
            raise FileNotFoundError(f"No office logic files found in: {source}")
        for file_path in files:
            office = json.loads(file_path.read_text(encoding="utf-8"))
            office_id = office.get("office_id")
            if not isinstance(office_id, str) or not office_id:
                raise ValueError(f"Invalid office_id in {file_path.name}")
            if office_id in office_ids:
                raise ValueError(f"Duplicate office logic: {office_id}")
            office_ids.add(office_id)
            office_profiles = office.get("profiles")
            if not isinstance(office_profiles, list) or len(office_profiles) != 7:
                raise ValueError(f"{file_path.name} must define exactly 7 agent profiles")
            if any(item.get("office_id") != office_id for item in office_profiles):
                raise ValueError(f"Profile office_id mismatch in {file_path.name}")
            profiles.extend(office_profiles)
        return _validate_profiles({"profiles": profiles})

    # Backward-compatible loading for tests and older deployments using one file.
    data = json.loads(source.read_text(encoding="utf-8"))
    if data.get("schema_version") != "1.0":
        raise ValueError("Invalid agent profile registry schema")
    declared_count = data.get("agent_count")
    profiles = data.get("profiles", [])
    if not isinstance(declared_count, int) or len(profiles) != declared_count:
        raise ValueError(f"Exactly {declared_count} agent profiles are required in the legacy registry")
    validated = _validate_profiles(data)
    if data.get("office_count") != validated["office_count"] or declared_count != validated["agent_count"]:
        raise ValueError("Legacy agent profile registry counts do not match profile data")
    return validated



def _profile_source_signature(source: Path) -> tuple:
    """Build a cheap cache key that changes whenever an office profile file changes."""
    if source.is_dir():
        files = sorted(source.glob("*.json"))
        if not files:
            raise FileNotFoundError(f"No office logic files found in: {source}")
        return (
            "directory",
            tuple(
                (item.name, item.stat().st_mtime_ns, item.stat().st_size)
                for item in files
            ),
        )
    stat = source.stat()
    return ("file", stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=32)
def _load_profiles_cached(source_path: str, signature: tuple) -> dict:
    # signature is part of the cache key so edits invalidate the parsed registry.
    return _load_profiles_uncached(Path(source_path))


def load_profiles(path: str | Path = DEFAULT_PROFILES) -> dict:
    source = Path(path).resolve()
    signature = _profile_source_signature(source)
    return copy.deepcopy(_load_profiles_cached(str(source), signature))


def get_agent_profile(office_id: str, agent_role: str, path: str | Path = DEFAULT_PROFILES) -> dict | None:
    source = Path(path).resolve()
    signature = _profile_source_signature(source)
    data = _load_profiles_cached(str(source), signature)
    profile = next(
        (item for item in data["profiles"]
         if item["office_id"] == office_id and item["agent_role"] == agent_role),
        None,
    )
    return dict(profile) if profile else None


def list_office_logic_profiles(path: str | Path = DEFAULT_PROFILES) -> list[dict]:
    """List only validated office logic profiles available to HR for binding."""
    registry = load_profiles(path)
    titles = {}
    for profile in registry["profiles"]:
        titles.setdefault(
            profile["office_id"],
            profile.get("office_title") or profile["office_id"],
        )
    return [
        {"profile_office_id": office_id, "office_title": titles[office_id]}
        for office_id in sorted(titles)
    ]


def build_agent_profile_prompt(
    office_id: str, agent_role: str, office_title: str | None = None,
    path: str | Path = DEFAULT_PROFILES,
) -> str:
    profile = get_agent_profile(office_id, agent_role, path)
    if not profile:
        if agent_role not in EXPECTED_ROLES or not office_id or not office_title:
            raise ValueError("No approved agent profile exists for this office and role")
        # HR-approved dynamic offices inherit strict role boundaries and bind
        # their domain to the approved office title; they need no app.py edit.
        profile = {
            "title": f"{agent_role} — {office_title}",
            "responsibility": "نفّذ مسؤولية الدور المحددة فقط داخل المكتب المعتمد.",
            "domain_focus": f"نطاق التخصص: {office_title}. لا تنفذ خارج نطاق المكتب.",
            "boundary": "لا تنفذ مسؤوليات أي دور آخر، ولا تتجاوز الموافقات البشرية.",
            "handoff_contract": "سلّم المدخلات والافتراضات والقيود إلى الدور التالي دون تنفيذ مهمته.",
            "output_contract": "التزم بمخطط JSON الذي يحدده AI Router.",
        }
    target_title = office_title or profile.get("office_title") or office_id
    return "\n".join((
        f"ملف الوكيل: {profile['title']}",
        f"المكتب المستهدف: {target_title}",
        f"المسؤولية الحصرية: {profile['responsibility']}",
        profile["domain_focus"],
        f"حدود الدور: {profile['boundary']}",
        f"تسليم العمل: {profile['handoff_contract']}",
        f"عقد المخرج: {profile['output_contract']}",
        "ممنوع تنفيذ مسؤوليات أي دور آخر أو ادعاء تنفيذها.",
    ))
