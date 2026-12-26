"""Evidence inspection across the document -> revision -> cell/passage -> quantity -> result chain."""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in row.keys():
        val = row[key]
        if key.endswith("_json") and isinstance(val, str):
            out[key[:-5]] = json.loads(val)
        else:
            out[key] = val
    return out


def inspect_evidence(conn: sqlite3.Connection, evidence_id: str) -> dict[str, Any]:
    """Inspect any entity ID in the AstroNTRS lineage graph."""
    if evidence_id.startswith("doc_"):
        doc = conn.execute("SELECT * FROM documents WHERE document_id = ?", (evidence_id,)).fetchone()
        if not doc:
            raise KeyError(f"Document not found: {evidence_id}")
        revs = conn.execute(
            "SELECT revision_id, revision_number, content_sha256, ingest_status, page_count, created_at "
            "FROM revisions WHERE document_id = ? ORDER BY revision_number ASC",
            (evidence_id,),
        ).fetchall()
        imports = conn.execute(
            "SELECT * FROM import_history WHERE document_id = ? ORDER BY imported_at ASC",
            (evidence_id,),
        ).fetchall()
        return {
            "kind": "document",
            "document": _row_to_dict(doc),
            "revisions": [_row_to_dict(r) for r in revs],
            "import_history": [_row_to_dict(i) for i in imports],
        }

    if evidence_id.startswith("rev_"):
        rev = conn.execute("SELECT * FROM revisions WHERE revision_id = ?", (evidence_id,)).fetchone()
        if not rev:
            raise KeyError(f"Revision not found: {evidence_id}")
        pages = conn.execute(
            "SELECT pdf_page_index, printed_page_label, text_status, char_count, warnings_json "
            "FROM pages WHERE revision_id = ? ORDER BY pdf_page_index ASC",
            (evidence_id,),
        ).fetchall()
        tables = conn.execute(
            "SELECT table_id, pdf_page_index, printed_page_label, caption, row_count, col_count, table_metadata_json "
            "FROM extracted_tables WHERE revision_id = ? ORDER BY pdf_page_index ASC, table_seq ASC",
            (evidence_id,),
        ).fetchall()
        ext_run = conn.execute(
            "SELECT extraction_id, extraction_version, status, warnings_json, diagnostics_json "
            "FROM extraction_runs WHERE revision_id = ? AND is_active = 1 ORDER BY extraction_version DESC LIMIT 1",
            (evidence_id,),
        ).fetchone()
        return {
            "kind": "revision",
            "revision": _row_to_dict(rev),
            "extraction": _row_to_dict(ext_run) if ext_run else None,
            "diagnostics": json.loads(ext_run["diagnostics_json"]) if (ext_run and ext_run["diagnostics_json"]) else {},
            "pages": [_row_to_dict(p) for p in pages],
            "tables": [_row_to_dict(t) for t in tables],
        }

    if evidence_id.startswith("ext_"):
        ext_run = conn.execute("SELECT * FROM extraction_runs WHERE extraction_id = ?", (evidence_id,)).fetchone()
        if not ext_run:
            raise KeyError(f"Extraction run not found: {evidence_id}")
        return {
            "kind": "extraction_run",
            "extraction": _row_to_dict(ext_run),
        }

    if evidence_id.startswith("pas_"):
        pas = conn.execute(
            """
            SELECT p.*, r.content_sha256, r.title AS document_title
            FROM passages p
            JOIN revisions r ON r.revision_id = p.revision_id
            WHERE p.passage_id = ?
            """,
            (evidence_id,),
        ).fetchone()
        if not pas:
            raise KeyError(f"Passage not found: {evidence_id}")
        return {"kind": "passage", "passage": _row_to_dict(pas)}

    if evidence_id.startswith("tbl_"):
        tbl = conn.execute(
            """
            SELECT t.*, r.content_sha256, r.title AS document_title
            FROM extracted_tables t
            JOIN revisions r ON r.revision_id = t.revision_id
            WHERE t.table_id = ?
            """,
            (evidence_id,),
        ).fetchone()
        if not tbl:
            raise KeyError(f"Table not found: {evidence_id}")
        cells = conn.execute(
            """
            SELECT c.*, q.quantity_id, q.raw_value, q.raw_unit, q.inferred_unit,
                   q.inferred_unit_basis, q.normalized_value, q.normalized_unit, q.provenance_json
            FROM table_cells c
            LEFT JOIN quantities q ON q.source_id = c.cell_id AND q.source_kind = 'table_cell'
            WHERE c.table_id = ?
            ORDER BY c.row_index ASC, c.col_index ASC
            """,
            (evidence_id,),
        ).fetchall()
        return {
            "kind": "table",
            "table": _row_to_dict(tbl),
            "cells": [_row_to_dict(c) for c in cells],
        }

    if evidence_id.startswith("row_"):
        # Format: row_<table_id>_r<row_idx>
        if "_r" not in evidence_id:
            raise KeyError(f"Malformed row evidence ID: {evidence_id}")
        prefix, r_str = evidence_id[4:].rsplit("_r", 1)
        row_idx = int(r_str)
        tbl = conn.execute(
            """
            SELECT t.*, r.content_sha256, r.title AS document_title
            FROM extracted_tables t
            JOIN revisions r ON r.revision_id = t.revision_id
            WHERE t.table_id = ?
            """,
            (prefix,),
        ).fetchone()
        if not tbl:
            raise KeyError(f"Table not found for row: {evidence_id}")
        cells = conn.execute(
            """
            SELECT c.*, q.quantity_id, q.raw_value, q.raw_unit, q.inferred_unit,
                   q.inferred_unit_basis, q.normalized_value, q.normalized_unit,
                   q.dimension, q.uncertainty_text, q.provenance_json
            FROM table_cells c
            LEFT JOIN quantities q ON q.source_id = c.cell_id AND q.source_kind = 'table_cell'
            WHERE c.table_id = ? AND c.row_index = ?
            ORDER BY c.col_index ASC
            """,
            (prefix, row_idx),
        ).fetchall()
        if not cells:
            raise KeyError(f"Row {row_idx} not found in table {prefix}")
        return {
            "kind": "table_row",
            "row_evidence_id": evidence_id,
            "table": _row_to_dict(tbl),
            "row_index": row_idx,
            "cells": [_row_to_dict(c) for c in cells],
        }

    if evidence_id.startswith("cel_"):
        cell = conn.execute(
            """
            SELECT c.*, COALESCE(c.pdf_page_index, t.pdf_page_index) AS pdf_page_index,
                   COALESCE(c.printed_page_label, t.printed_page_label) AS printed_page_label,
                   t.caption, t.section_label, r.content_sha256, r.title AS document_title
            FROM table_cells c
            JOIN extracted_tables t ON t.table_id = c.table_id
            JOIN revisions r ON r.revision_id = c.revision_id
            WHERE c.cell_id = ?
            """,
            (evidence_id,),
        ).fetchone()
        if not cell:
            raise KeyError(f"Cell not found: {evidence_id}")
        qty = conn.execute(
            "SELECT * FROM quantities WHERE source_id = ? AND source_kind = 'table_cell'",
            (evidence_id,),
        ).fetchone()
        return {
            "kind": "table_cell",
            "cell": _row_to_dict(cell),
            "quantity": _row_to_dict(qty) if qty else None,
        }

    if evidence_id.startswith("qty_"):
        qty = conn.execute("SELECT * FROM quantities WHERE quantity_id = ?", (evidence_id,)).fetchone()
        if not qty:
            raise KeyError(f"Quantity not found: {evidence_id}")
        return {"kind": "quantity", "quantity": _row_to_dict(qty)}

    if evidence_id.startswith("res_"):
        res = conn.execute("SELECT * FROM results WHERE result_id = ?", (evidence_id,)).fetchone()
        if not res:
            raise KeyError(f"Result not found: {evidence_id}")
        return {"kind": "result", "result": _row_to_dict(res)}

    raise KeyError(f"Unsupported or unknown evidence ID: {evidence_id}")
