"""Tenant- and office-scoped SQLite FTS5 search index."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


_TOKEN_RE = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def init_search_index(db_path: str | Path) -> None:
    with _connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS search_documents (
                doc_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                office_id TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_id TEXT NOT NULL,
                lifecycle TEXT NOT NULL CHECK(lifecycle IN ('draft','approved','ready','archived')),
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(tenant_id, office_id, source_type, source_id)
            )"""
        )
        conn.execute(
            """CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
                doc_id UNINDEXED, title, body, tokenize='unicode61 remove_diacritics 2'
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_search_scope "
            "ON search_documents(tenant_id, office_id, lifecycle)"
        )
        # Fail at initialization rather than silently running without FTS5.
        conn.execute("SELECT rowid FROM search_fts LIMIT 1").fetchall()


def index_document(
    db_path: str | Path,
    *,
    doc_id: str,
    tenant_id: str,
    office_id: str,
    source_type: str,
    source_id: str,
    title: str,
    body: str,
    lifecycle: str = "approved",
) -> None:
    values = (doc_id, tenant_id, office_id, source_type, source_id, title, body)
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError("Search document identifiers, scope, title, and body are required")
    if lifecycle not in ("draft", "approved", "ready", "archived"):
        raise ValueError("Invalid search document lifecycle")
    init_search_index(db_path)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT tenant_id,office_id FROM search_documents WHERE doc_id=?",
            (doc_id,),
        ).fetchone()
        if existing and (existing["tenant_id"] != tenant_id or existing["office_id"] != office_id):
            raise PermissionError("A search document ID cannot be reassigned across tenant or office scopes")
        conn.execute("DELETE FROM search_fts WHERE doc_id=?", (doc_id,))
        conn.execute(
            """INSERT INTO search_documents
               (doc_id,tenant_id,office_id,source_type,source_id,lifecycle,title,body,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(doc_id) DO UPDATE SET
                 tenant_id=excluded.tenant_id, office_id=excluded.office_id,
                 source_type=excluded.source_type, source_id=excluded.source_id,
                 lifecycle=excluded.lifecycle, title=excluded.title,
                 body=excluded.body, updated_at=excluded.updated_at""",
            (doc_id, tenant_id, office_id, source_type, source_id, lifecycle,
             title[:500], body[:200000], _now()),
        )
        conn.execute(
            "INSERT INTO search_fts(doc_id,title,body) VALUES(?,?,?)",
            (doc_id, title[:500], body[:200000]),
        )


def delete_document(
    db_path: str | Path, *, doc_id: str, tenant_id: str, office_id: str
) -> bool:
    init_search_index(db_path)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT doc_id FROM search_documents WHERE doc_id=? AND tenant_id=? AND office_id=?",
            (doc_id, tenant_id, office_id),
        ).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM search_fts WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM search_documents WHERE doc_id=?", (doc_id,))
        return True


def delete_source(
    db_path: str | Path, *, tenant_id: str, office_id: str,
    source_type: str, source_id: str,
) -> int:
    init_search_index(db_path)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """SELECT doc_id FROM search_documents
               WHERE tenant_id=? AND office_id=? AND source_type=? AND source_id=?""",
            (tenant_id, office_id, source_type, source_id),
        ).fetchall()
        ids = [row["doc_id"] for row in rows]
        for doc_id in ids:
            conn.execute("DELETE FROM search_fts WHERE doc_id=?", (doc_id,))
        conn.execute(
            """DELETE FROM search_documents
               WHERE tenant_id=? AND office_id=? AND source_type=? AND source_id=?""",
            (tenant_id, office_id, source_type, source_id),
        )
        return len(ids)


def _fts_query(query: str) -> str:
    tokens = _TOKEN_RE.findall(str(query or ""))[:16]
    if not tokens:
        return ""
    # Quote each token and join with AND; user text cannot inject FTS operators.
    return " AND ".join('"' + token.replace('"', '""') + '"' for token in tokens)


def search_documents(
    db_path: str | Path,
    *,
    tenant_id: str,
    office_id: str,
    query: str,
    limit: int = 20,
) -> list[dict]:
    if not tenant_id or not office_id:
        raise ValueError("Tenant and office scope are required for search")
    match = _fts_query(query)
    if not match:
        return []
    init_search_index(db_path)
    limit = min(max(int(limit), 1), 100)
    with _connect(db_path) as conn:
        rows = conn.execute(
            """SELECT d.doc_id,d.source_type,d.source_id,d.title,
                      snippet(search_fts,2,'','',' … ',18) AS snippet,
                      bm25(search_fts) AS rank
               FROM search_fts
               JOIN search_documents d ON d.doc_id=search_fts.doc_id
               WHERE search_fts MATCH ?
                 AND d.tenant_id=? AND d.office_id=?
                 AND d.lifecycle IN ('approved','ready')
               ORDER BY rank ASC LIMIT ?""",
            (match, tenant_id, office_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def rebuild_index(db_path: str | Path) -> int:
    init_search_index(db_path)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM search_fts")
        rows = conn.execute(
            "SELECT doc_id,title,body FROM search_documents "
            "WHERE lifecycle IN ('approved','ready')"
        ).fetchall()
        conn.executemany(
            "INSERT INTO search_fts(doc_id,title,body) VALUES(?,?,?)",
            [(row["doc_id"], row["title"], row["body"]) for row in rows],
        )
    return len(rows)



def index_institutional_lessons(
    db_path: str | Path, *, tenant_id: str, office_id: str, lessons: list[dict],
) -> int:
    indexed = 0
    for lesson in lessons:
        lesson_id = str(lesson.get("id") or "")
        text = str(lesson.get("lesson") or "").strip()
        if not lesson_id or not text:
            continue
        root_cause = str(lesson.get("root_cause") or "").strip()
        index_document(
            db_path, doc_id=f"institutional-lesson:{office_id}:{lesson_id}",
            tenant_id=tenant_id, office_id=office_id,
            source_type="institutional_lesson", source_id=lesson_id,
            title="درس مؤسسي معتمد",
            body=(text + (" السبب الجذري: " + root_cause if root_cause else ""))[:200000],
            lifecycle="approved",
        )
        indexed += 1
    return indexed
