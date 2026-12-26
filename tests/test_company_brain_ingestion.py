import sqlite3

import pytest

from company_brain import create_brain_entry, init_company_brain_schema, list_brain_entries
from company_brain_ingestion import (
    init_ingestion_schema, list_ingestion_items, promote_ingestion_item,
    reject_ingestion_item, stage_external_item,
)


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    init_company_brain_schema(connection)
    init_ingestion_schema(connection)
    yield connection
    connection.close()


def _stage(conn, **overrides):
    values = {
        "source_type": "gmail",
        "source_ref": "message-123",
        "title": "Customer policy update",
        "content": "The customer requested a revised return window.",
        "content_type": "text/plain",
        "created_by": "owner-1",
        "metadata": {"account_id": "gmail-connection-1"},
    }
    values.update(overrides)
    return stage_external_item(conn, **values)


def test_external_content_is_quarantined_and_not_available_to_company_brain(conn):
    item = _stage(conn)
    assert item["status"] == "quarantined"
    assert list_ingestion_items(conn, status="quarantined")
    assert list_brain_entries(conn, status="approved") == []
    assert list_brain_entries(conn, status="pending") == []


def test_promotion_creates_only_a_pending_brain_entry_and_is_idempotently_blocked(conn):
    item = _stage(conn)
    entry = promote_ingestion_item(
        conn, item["id"], actor_id="owner-1", create_brain_entry=create_brain_entry,
    )
    assert entry["status"] == "pending"
    assert entry["source_ref"].startswith("gmail:message-123:")
    assert list_brain_entries(conn, status="approved") == []
    promoted = list_ingestion_items(conn, status="promoted")
    assert promoted[0]["promoted_entry_id"] == entry["entry_id"]
    with pytest.raises(ValueError, match="تمت مراجعته"):
        promote_ingestion_item(
            conn, item["id"], actor_id="owner-1", create_brain_entry=create_brain_entry,
        )


def test_source_deduplication_uses_source_and_content_digest(conn):
    first = _stage(conn)
    second = _stage(conn)
    assert first["id"] == second["id"]
    changed = _stage(conn, content="A materially different source payload.")
    assert changed["id"] != first["id"]


def test_external_source_validation_rejects_unsupported_types_and_oversize(conn):
    with pytest.raises(ValueError, match="غير مسموح"):
        _stage(conn, source_type="unknown_connector")
    with pytest.raises(ValueError, match="معرفًا آمنًا"):
        _stage(conn, source_ref="https://example.invalid/import?access_token=secret")
    with pytest.raises(ValueError, match="تجاوز الحد"):
        _stage(conn, content="x" * 20001)
    with pytest.raises(ValueError, match="نوع المحتوى"):
        _stage(conn, content_type="text/html")
    with pytest.raises(ValueError, match="حقولًا غير مسموح"):
        _stage(conn, metadata={"access_token": "do-not-store"})


def test_rejected_ingestion_is_terminal_and_cannot_be_deleted(conn):
    item = _stage(conn)
    assert reject_ingestion_item(conn, item["id"], actor_id="owner-1")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM company_brain_ingestion_items WHERE id=?", (item["id"],))
    assert not reject_ingestion_item(conn, item["id"], actor_id="owner-1")
