import json
from pathlib import Path

from agent_profile_registry import load_profiles, get_agent_profile


def test_each_office_logic_is_stored_in_its_own_file():
    root = Path(__file__).resolve().parents[1] / "office_logic"
    files = sorted(root.glob("*.json"))
    assert len(files) == 15
    registry = load_profiles(root)
    assert registry["office_count"] == 15
    assert registry["agent_count"] == 105
    for path in files:
        office = json.loads(path.read_text(encoding="utf-8"))
        assert office["office_id"] == path.stem
        assert len(office["profiles"]) == 7
        assert office["logic"]["purpose"]
        assert get_agent_profile(office["office_id"], "manager", root)


def test_new_office_can_be_added_without_changing_app_module(tmp_path):
    source = Path(__file__).resolve().parents[1] / "office_logic" / "content_creation.json"
    office = json.loads(source.read_text(encoding="utf-8"))
    office["office_id"] = "demo_new_office"
    office["office_title"] = "مكتب تجريبي جديد"
    for profile in office["profiles"]:
        profile["office_id"] = "demo_new_office"
        profile["office_title"] = "مكتب تجريبي جديد"
        profile["domain_focus"] = "نطاق المكتب التجريبي الجديد فقط."
    path = tmp_path / "demo_new_office.json"
    path.write_text(json.dumps(office, ensure_ascii=False), encoding="utf-8")
    loaded = load_profiles(tmp_path)
    assert loaded["office_count"] == 1
    assert loaded["agent_count"] == 7
    assert get_agent_profile("demo_new_office", "executor", tmp_path)



def test_office_profile_cache_refreshes_after_file_change(tmp_path):
    source = Path(__file__).resolve().parents[1] / "office_logic" / "hr.json"
    office = json.loads(source.read_text(encoding="utf-8"))
    target = tmp_path / "hr.json"
    target.write_text(json.dumps(office, ensure_ascii=False), encoding="utf-8")

    first = get_agent_profile("hr", "manager", tmp_path)
    assert first["title"]

    office["profiles"][0]["title"] = "مدير موارد بشرية - نسخة محدثة"
    target.write_text(json.dumps(office, ensure_ascii=False), encoding="utf-8")

    second = get_agent_profile("hr", "manager", tmp_path)
    assert second["title"] == "مدير موارد بشرية - نسخة محدثة"
