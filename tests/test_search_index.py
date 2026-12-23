import pytest

from search_index import (
    delete_document, delete_source, index_document, index_institutional_lessons,
    rebuild_index, search_documents,
)


def _add(db, doc_id, tenant, office, body, lifecycle="approved"):
    index_document(
        db, doc_id=doc_id, tenant_id=tenant, office_id=office,
        source_type="task_output", source_id=doc_id,
        title="مستند مشروع", body=body, lifecycle=lifecycle,
    )


def test_search_is_scoped_to_tenant_and_office(tmp_path):
    db = tmp_path / "search.sqlite3"
    _add(db, "a-1", "tenant-a", "editing_design", "video color correction")
    _add(db, "b-1", "tenant-b", "editing_design", "video color correction secret")
    _add(db, "a-2", "tenant-a", "software_engineering", "video color correction code")
    result = search_documents(
        db, tenant_id="tenant-a", office_id="editing_design",
        query="video correction",
    )
    assert [row["doc_id"] for row in result] == ["a-1"]
    assert search_documents(
        db, tenant_id="tenant-b", office_id="editing_design", query="secret"
    )[0]["doc_id"] == "b-1"


def test_draft_documents_are_hidden_and_updates_replace_indexed_text(tmp_path):
    db = tmp_path / "search.sqlite3"
    _add(db, "draft", "tenant-a", "editing_design", "secret draft phrase", "draft")
    assert search_documents(
        db, tenant_id="tenant-a", office_id="editing_design", query="secret"
    ) == []
    _add(db, "approved", "tenant-a", "editing_design", "old wording")
    _add(db, "approved", "tenant-a", "editing_design", "new approved wording")
    assert search_documents(
        db, tenant_id="tenant-a", office_id="editing_design", query="old"
    ) == []
    assert len(search_documents(
        db, tenant_id="tenant-a", office_id="editing_design", query="approved"
    )) == 1


def test_document_id_cannot_be_reassigned_between_tenants_or_offices(tmp_path):
    db = tmp_path / "search.sqlite3"
    _add(db, "fixed-id", "tenant-a", "editing_design", "private text")
    with pytest.raises(PermissionError):
        _add(db, "fixed-id", "tenant-b", "editing_design", "replacement")
    with pytest.raises(PermissionError):
        _add(db, "fixed-id", "tenant-a", "software_engineering", "replacement")


def test_delete_requires_exact_scope_and_delete_source_is_scoped(tmp_path):
    db = tmp_path / "search.sqlite3"
    _add(db, "doc-1", "tenant-a", "editing_design", "editing video")
    _add(db, "doc-2", "tenant-a", "editing_design", "editing audio")
    assert not delete_document(
        db, doc_id="doc-1", tenant_id="tenant-b", office_id="editing_design"
    )
    assert delete_source(
        db, tenant_id="tenant-a", office_id="editing_design",
        source_type="task_output", source_id="doc-1",
    ) == 1
    assert delete_document(
        db, doc_id="doc-2", tenant_id="tenant-a", office_id="editing_design"
    )
    assert search_documents(
        db, tenant_id="tenant-a", office_id="editing_design", query="editing"
    ) == []


def test_search_handles_empty_input_limits_and_fts_operator_text(tmp_path):
    db = tmp_path / "search.sqlite3"
    _add(db, "doc", "tenant-a", "editing_design", "alpha beta gamma")
    assert search_documents(
        db, tenant_id="tenant-a", office_id="editing_design", query="!!!"
    ) == []
    assert search_documents(
        db, tenant_id="tenant-a", office_id="editing_design", query="alpha beta",
        limit=1000,
    )
    assert search_documents(
        db, tenant_id="tenant-a", office_id="editing_design", query='alpha OR beta "'
    ) == []
    with pytest.raises(ValueError):
        search_documents(db, tenant_id="", office_id="editing_design", query="alpha")


def test_rebuild_index_restores_missing_fts_entries(tmp_path):
    db = tmp_path / "search.sqlite3"
    _add(db, "doc", "tenant-a", "editing_design", "rebuild target")
    with __import__("sqlite3").connect(db) as conn:
        conn.execute("DELETE FROM search_fts")
    assert rebuild_index(db) == 1
    assert search_documents(
        db, tenant_id="tenant-a", office_id="editing_design", query="rebuild"
    )



def test_institutional_lessons_are_indexed_per_tenant_and_office(tmp_path):
    db = tmp_path / "search.sqlite3"
    count = index_institutional_lessons(
        db, tenant_id="tenant-a", office_id="editing_design",
        lessons=[
            {"id": 1, "lesson": "Keep audio and video synchronized",
             "root_cause": "Different stream timestamps"},
            {"id": 2, "lesson": "", "root_cause": "ignored"},
            {"lesson": "missing identity"},
        ],
    )
    assert count == 1
    result = search_documents(
        db, tenant_id="tenant-a", office_id="editing_design",
        query="synchronized timestamps",
    )
    assert result and result[0]["source_type"] == "institutional_lesson"
    assert search_documents(
        db, tenant_id="tenant-b", office_id="editing_design",
        query="synchronized",
    ) == []
