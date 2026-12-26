import json

import pytest

from agent_profile_registry import (
    build_agent_profile_prompt, get_agent_profile, load_profiles,
)


def test_agent_registry_defines_105_non_overlapping_office_role_profiles():
    registry = load_profiles()
    assert registry["agent_count"] == 105
    assert registry["office_count"] == 15
    assert len(registry["profiles"]) == 105
    assert get_agent_profile("editing_design", "executor")["office_title"] == "المونتاج والتصميم"
    prompt = build_agent_profile_prompt("editing_design", "monitor")
    assert "حدود الدور" in prompt
    assert "مراقب الجودة" in prompt


def test_agent_registry_rejects_missing_or_duplicate_profiles(tmp_path):
    registry = load_profiles()
    registry["profiles"].pop()
    path = tmp_path / "missing.json"
    path.write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="Exactly 105"):
        load_profiles(path)



def test_hr_approved_dynamic_office_gets_isolated_role_profile():
    prompt = build_agent_profile_prompt(
        "renewable_energy", "executor", "هندسة الطاقة المتجددة",
    )
    assert "هندسة الطاقة المتجددة" in prompt
    assert "مسؤولية الدور" in prompt
    with pytest.raises(ValueError):
        build_agent_profile_prompt("unknown", "unknown-role", "مكتب جديد")
