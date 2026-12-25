import json

import pytest

from office_reference_registry import (
    approved_references, build_reference_prompt, load_registry,
    index_office_references, record_reference_usage, validate_reference_ids, evaluate_reference_gate,
)


def test_registry_loads_seeded_offices_and_approved_office_references():
    registry = load_registry()
    assert registry["offices"]
    assert len({office["office_id"] for office in registry["offices"]}) == len(registry["offices"])
    references = approved_references("editing_design")
    assert any(item["reference_id"] == "ffmpeg-docs" for item in references)
    prompt = build_reference_prompt("editing_design")
    assert "FFmpeg Documentation" in prompt
    assert "quality-pytest" in prompt
    assert approved_references("not-an-office") == []
    assert all(item["reference_id"].startswith("quality-") for item in approved_references("platform_compliance"))
    assert "[CANDIDATE] awesome-design-md" in build_reference_prompt("ui_ux")


def test_reference_validation_accepts_only_approved_ids():
    valid, invalid = validate_reference_ids(
        "software_engineering", ["python-docs", "unknown", "python-docs"]
    )
    assert valid == ["python-docs"]
    assert invalid == ["unknown"]
    candidate_valid, candidate_invalid = validate_reference_ids(
        "ui_ux", ["awesome-design-md"]
    )
    assert candidate_valid == []
    assert candidate_invalid == ["awesome-design-md"]


def test_registry_rejects_missing_invalid_and_non_https_sources(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_registry(tmp_path / "missing.json")
    malformed = tmp_path / "bad.json"
    malformed.write_text("{bad", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        load_registry(malformed)
    registry = load_registry()
    registry["offices"][0]["references"] = [{
        "reference_id": "bad", "title": "bad", "url": "http://example.test",
    }]
    invalid = tmp_path / "http.json"
    invalid.write_text(json.dumps(registry), encoding="utf-8")
    with pytest.raises(ValueError, match="HTTPS"):
        load_registry(invalid)


def test_registry_allows_dynamic_office_count_and_rejects_duplicate_ids(tmp_path):
    registry = load_registry()
    registry["offices"].append({
        "office_id": "future_office",
        "title": "مكتب مستقبلي",
        "references": [],
    })
    path = tmp_path / "expanded.json"
    path.write_text(json.dumps(registry), encoding="utf-8")
    assert len(load_registry(path)["offices"]) == len(registry["offices"])

    registry["offices"][1]["office_id"] = registry["offices"][0]["office_id"]
    path.write_text(json.dumps(registry), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_registry(path)

    registry["offices"][1] = None
    path.write_text(json.dumps(registry), encoding="utf-8")
    with pytest.raises(ValueError, match="object"):
        load_registry(path)


def test_reference_usage_audit_records_reference_ids(tmp_path):
    import sqlite3
    db = tmp_path / "tenant.sqlite3"
    with sqlite3.connect(db) as conn:
        record_reference_usage(
            conn, task_id=10, office_id=4, office_slug="editing_design",
            agent_role="executor", reference_ids=["ffmpeg-docs"], status="used",
        )
        row = conn.execute(
            "SELECT task_id,office_slug,reference_ids_json,status FROM office_reference_usage"
        ).fetchone()
    assert row[0] == 10
    assert row[1] == "editing_design"
    assert json.loads(row[2]) == ["ffmpeg-docs"]
    assert row[3] == "used"


def test_approved_references_are_indexed_for_exact_office(tmp_path):
    from search_index import search_documents
    db = tmp_path / "tenant.sqlite3"
    count = index_office_references(
        db, tenant_id="a" * 32, office_id="editing_design",
    )
    assert count == 3
    hits = search_documents(
        db, tenant_id="a" * 32, office_id="editing_design",
        query="FFmpeg filters",
    )
    assert hits and hits[0]["source_type"] == "office_reference"
    assert search_documents(
        db, tenant_id="b" * 32, office_id="editing_design",
        query="FFmpeg",
    ) == []



def test_reference_gate_requires_approved_reference_for_medium_and_complex_tasks():
    import sqlite3

    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        record_reference_usage(
            conn, task_id=21, office_id=4, office_slug="editing_design",
            agent_role="executor", reference_ids=[], status="missing",
        )
        missing = evaluate_reference_gate(
            conn, task_id=21, office_id=4, office_slug="editing_design", complexity="medium",
        )
        assert missing == {
            "required": True, "passed": False, "reason": "approved_reference_not_recorded",
        }
        record_reference_usage(
            conn, task_id=22, office_id=4, office_slug="editing_design",
            agent_role="executor", reference_ids=["ffmpeg-docs"], status="used",
        )
        used = evaluate_reference_gate(
            conn, task_id=22, office_id=4, office_slug="editing_design", complexity="complex",
        )
        assert used["required"] is True and used["passed"] is True
        simple = evaluate_reference_gate(
            conn, task_id=21, office_id=4, office_slug="editing_design", complexity="simple",
        )
        assert simple["required"] is False and simple["passed"] is True


def test_reference_gate_rejects_unapproved_reference_claims():
    import sqlite3

    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        record_reference_usage(
            conn, task_id=23, office_id=7, office_slug="ui_ux",
            agent_role="research", reference_ids=["awesome-design-md"], status="invalid",
        )
        result = evaluate_reference_gate(
            conn, task_id=23, office_id=7, office_slug="ui_ux", complexity="medium",
        )
        assert result["required"] is True
        assert result["passed"] is False
        assert result["reason"] == "unapproved_reference_claimed"
