"""SQLite persistence, schema initialization, and disposable FTS5 index lifecycle."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS documents (
    document_id TEXT PRIMARY KEY,
    canonical_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    source_type TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS revisions (
    revision_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    revision_number INTEGER NOT NULL,
    content_sha256 TEXT UNIQUE NOT NULL,
    media_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    raw_blob_path TEXT NOT NULL,
    title TEXT NOT NULL,
    ingest_status TEXT NOT NULL,
    security_flags_json TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    page_count INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_history (
    import_id TEXT PRIMARY KEY,
    revision_id TEXT NOT NULL REFERENCES revisions(revision_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    original_filename TEXT NOT NULL,
    source_locator TEXT NOT NULL,
    action TEXT NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extraction_runs (
    extraction_id TEXT PRIMARY KEY,
    revision_id TEXT NOT NULL REFERENCES revisions(revision_id) ON DELETE CASCADE,
    extraction_version INTEGER NOT NULL,
    extractor_name TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    page_index_convention TEXT NOT NULL,
    status TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    diagnostics_json TEXT NOT NULL DEFAULT '{}',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pages (
    page_id TEXT PRIMARY KEY,
    extraction_id TEXT NOT NULL REFERENCES extraction_runs(extraction_id) ON DELETE CASCADE,
    revision_id TEXT NOT NULL REFERENCES revisions(revision_id) ON DELETE CASCADE,
    pdf_page_index INTEGER NOT NULL,
    printed_page_label TEXT,
    text_status TEXT NOT NULL,
    char_count INTEGER NOT NULL,
    warnings_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS passages (
    passage_id TEXT PRIMARY KEY,
    extraction_id TEXT NOT NULL REFERENCES extraction_runs(extraction_id) ON DELETE CASCADE,
    revision_id TEXT NOT NULL REFERENCES revisions(revision_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    pdf_page_index INTEGER NOT NULL,
    printed_page_label TEXT,
    section_label TEXT,
    seq_index INTEGER NOT NULL,
    text TEXT NOT NULL,
    bbox_json TEXT,
    security_flags_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extracted_tables (
    table_id TEXT PRIMARY KEY,
    extraction_id TEXT NOT NULL REFERENCES extraction_runs(extraction_id) ON DELETE CASCADE,
    revision_id TEXT NOT NULL REFERENCES revisions(revision_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    pdf_page_index INTEGER NOT NULL,
    printed_page_label TEXT,
    section_label TEXT,
    caption TEXT,
    table_seq INTEGER NOT NULL,
    headers_json TEXT NOT NULL,
    table_metadata_json TEXT NOT NULL DEFAULT '{}',
    bbox_json TEXT,
    row_count INTEGER NOT NULL,
    col_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS table_cells (
    cell_id TEXT PRIMARY KEY,
    table_id TEXT NOT NULL REFERENCES extracted_tables(table_id) ON DELETE CASCADE,
    extraction_id TEXT NOT NULL REFERENCES extraction_runs(extraction_id) ON DELETE CASCADE,
    revision_id TEXT NOT NULL REFERENCES revisions(revision_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    pdf_page_index INTEGER,
    printed_page_label TEXT,
    row_index INTEGER NOT NULL,
    col_index INTEGER NOT NULL,
    raw_header TEXT NOT NULL,
    normalized_header TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    is_blank INTEGER NOT NULL,
    bbox_json TEXT,
    row_conditions_json TEXT NOT NULL,
    typed_conditions_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS quantities (
    quantity_id TEXT PRIMARY KEY,
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    table_id TEXT,
    extraction_id TEXT NOT NULL REFERENCES extraction_runs(extraction_id) ON DELETE CASCADE,
    revision_id TEXT NOT NULL REFERENCES revisions(revision_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    parameter_name TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    raw_value REAL,
    raw_unit TEXT,
    inferred_unit TEXT,
    inferred_unit_basis TEXT,
    normalized_value REAL,
    normalized_unit TEXT,
    dimension TEXT,
    uncertainty_text TEXT,
    operating_conditions_json TEXT NOT NULL,
    typed_conditions_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS results (
    result_id TEXT PRIMARY KEY,
    query_text TEXT NOT NULL,
    status TEXT NOT NULL,
    answer_summary TEXT NOT NULL,
    primary_quantity_id TEXT,
    evidence_ids_json TEXT NOT NULL,
    calculations_json TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_revisions_doc ON revisions(document_id);
CREATE INDEX IF NOT EXISTS idx_passages_rev ON passages(revision_id);
CREATE INDEX IF NOT EXISTS idx_tables_rev ON extracted_tables(revision_id);
CREATE INDEX IF NOT EXISTS idx_cells_table ON table_cells(table_id);
CREATE INDEX IF NOT EXISTS idx_quantities_param ON quantities(parameter_name, revision_id);
"""

FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS lexical_fts USING fts5(
    evidence_id UNINDEXED,
    evidence_kind UNINDEXED,
    document_id UNINDEXED,
    revision_id UNINDEXED,
    extraction_id UNINDEXED,
    pdf_page_index UNINDEXED,
    printed_page_label UNINDEXED,
    title,
    section_or_caption,
    content,
    tokenize="unicode61 tokenchars '._-/'"
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection with row factory and foreign keys enabled."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create relational tables and the FTS5 virtual table if absent."""
    conn.executescript(SCHEMA_SQL)
    tbl_cols = {r["name"] for r in conn.execute("PRAGMA table_info(extracted_tables)").fetchall()}
    if "table_metadata_json" not in tbl_cols:
        conn.execute("ALTER TABLE extracted_tables ADD COLUMN table_metadata_json TEXT NOT NULL DEFAULT '{}';")
    ext_cols = {r["name"] for r in conn.execute("PRAGMA table_info(extraction_runs)").fetchall()}
    if "diagnostics_json" not in ext_cols:
        conn.execute("ALTER TABLE extraction_runs ADD COLUMN diagnostics_json TEXT NOT NULL DEFAULT '{}';")
    cell_cols = {r["name"] for r in conn.execute("PRAGMA table_info(table_cells)").fetchall()}
    if "pdf_page_index" not in cell_cols:
        conn.execute("ALTER TABLE table_cells ADD COLUMN pdf_page_index INTEGER;")
    if "printed_page_label" not in cell_cols:
        conn.execute("ALTER TABLE table_cells ADD COLUMN printed_page_label TEXT;")
    if "typed_conditions_json" not in cell_cols:
        conn.execute("ALTER TABLE table_cells ADD COLUMN typed_conditions_json TEXT NOT NULL DEFAULT '{}';")
    qty_cols = {r["name"] for r in conn.execute("PRAGMA table_info(quantities)").fetchall()}
    if "typed_conditions_json" not in qty_cols:
        conn.execute("ALTER TABLE quantities ADD COLUMN typed_conditions_json TEXT NOT NULL DEFAULT '{}';")
    conn.executescript(FTS_DDL)
    conn.commit()


def reset_fts_table(conn: sqlite3.Connection) -> None:
    """Drop and recreate only the disposable FTS5 virtual index."""
    conn.execute("DROP TABLE IF EXISTS lexical_fts;")
    conn.executescript(FTS_DDL)
    conn.commit()
