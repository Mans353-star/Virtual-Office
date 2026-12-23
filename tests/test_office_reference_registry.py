import json

import pytest

from office_reference_registry import (
    approved_references, build_reference_prompt, load_registry,
    record_reference_usage, validate_reference_ids,
)


def test_registry_has_fourteen_offices_and_approved_office_references():
    registry = load_registry()
    assert len(registry["offices"]) == 14
    references = approved_references("editing_design")
    assert any(item["reference_id"] == "ffmpeg-docs" for item in references)
    assert "FFmpeg Documentation" in build_reference_prompt("editing_design")
    assert approved_references("not-an-office") == []


def test_reference_validation_accepts_only_approved_ids():
    valid, invalid = validate_reference_ids(
        "software_engineering", ["python-docs", "unknown", "python-docs"]
    )
    assert valid == ["python-docs"]
    assert invalid == ["unknown"]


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


def test_registry_rejects_duplicate_or_missing_offices(tmp_path):
    registry = load_registry()
    registry["offices"].pop()
    path = tmp_path / "short.json"
    path.write_text(json.dumps(registry), encoding="utf-8")
    with pytest.raises(ValueError, match="exactly 14"):
        load_registry(path)
    registry = load_registry()
    registry["offices"][1]["office_id"] = registry["offices"][0]["office_id"]
    path.write_text(json.dumps(registry), encoding="utf-8")
    with pytest.raises(ValueError, match="exactly 14"):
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
