"""Rebuildable, deterministic SQLite FTS5 lexical index and search."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from astrontrs.db import reset_fts_table


@dataclass(frozen=True)
class SearchHit:
    """A single deterministically ranked lexical search hit."""

    evidence_id: str
    evidence_kind: str
    document_id: str
    revision_id: str
    extraction_id: str
    pdf_page_index: int
    printed_page_label: str | None
    title: str
    section_or_caption: str
    content: str
    score: float


def _build_fts_query(raw_query: str) -> str:
    """Convert user search text into a safe FTS5 MATCH expression.

    Preserves quoted exact phrases and keeps technical tokens such as 12.5,
    mg/s, and TM-YYYY-NNNNNN intact.
    """
    stripped = raw_query.strip()
    if not stripped:
        return ""
    tokens: list[str] = []
    for part in re.findall(r'"[^"]+"|\S+', stripped):
        if part.startswith('"') and part.endswith('"') and len(part) >= 2:
            inner = part[1:-1].replace('"', '""').strip()
            if inner:
                tokens.append(f'"{inner}"')
        else:
            cleaned = part.strip(",;:!?()[]{}")
            if not cleaned:
                continue
            # Quote tokens containing punctuation recognized by tokenchars so FTS5 never treats '-' as NOT
            safe = cleaned.replace('"', '""')
            tokens.append(f'"{safe}"')
    return " AND ".join(tokens) if len(tokens) <= 4 else " OR ".join(tokens)


def search_lexical(
    conn: sqlite3.Connection,
    query: str,
    document_id: str | None = None,
    revision_id: str | None = None,
    limit: int = 20,
) -> list[SearchHit]:
    """Search the FTS5 index with deterministic ranking and tie-breaking."""
    fts_expr = _build_fts_query(query)
    if not fts_expr:
        return []

    clauses = ["lexical_fts MATCH ?"]
    params: list[object] = [fts_expr]
    if document_id is not None:
        clauses.append("document_id = ?")
        params.append(document_id)
    if revision_id is not None:
        clauses.append("revision_id = ?")
        params.append(revision_id)

    where_sql = " AND ".join(clauses)
    sql = f"""
        SELECT
            evidence_id, evidence_kind, document_id, revision_id, extraction_id,
            CAST(pdf_page_index AS INTEGER) AS pdf_page_index,
            printed_page_label, title, section_or_caption, content,
            bm25(lexical_fts) AS rank_score
        FROM lexical_fts
        WHERE {where_sql}
        ORDER BY rank_score ASC, evidence_id ASC
        LIMIT ?
    """
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [
        SearchHit(
            evidence_id=str(r["evidence_id"]),
            evidence_kind=str(r["evidence_kind"]),
            document_id=str(r["document_id"]),
            revision_id=str(r["revision_id"]),
            extraction_id=str(r["extraction_id"]),
            pdf_page_index=int(r["pdf_page_index"]),
            printed_page_label=str(r["printed_page_label"]) if r["printed_page_label"] else None,
            title=str(r["title"]),
            section_or_caption=str(r["section_or_caption"]),
            content=str(r["content"]),
            score=float(r["rank_score"]),
        )
        for r in rows
    ]


def rebuild_index(conn: sqlite3.Connection) -> dict[str, int]:
    """Drop and deterministically rebuild lexical_fts from stored passages and table rows."""
    reset_fts_table(conn)

    passages = conn.execute(
        """
        SELECT p.passage_id, p.document_id, p.revision_id, p.extraction_id,
               p.pdf_page_index, p.printed_page_label, p.section_label, p.text,
               r.title
        FROM passages p
        JOIN revisions r ON r.revision_id = p.revision_id
        JOIN extraction_runs e ON e.extraction_id = p.extraction_id
        WHERE e.is_active = 1
        ORDER BY p.passage_id ASC
        """
    ).fetchall()

    for p in passages:
        conn.execute(
            """
            INSERT INTO lexical_fts (
                evidence_id, evidence_kind, document_id, revision_id, extraction_id,
                pdf_page_index, printed_page_label, title, section_or_caption, content
            ) VALUES (?, 'passage', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                p["passage_id"],
                p["document_id"],
                p["revision_id"],
                p["extraction_id"],
                p["pdf_page_index"],
                p["printed_page_label"] or "",
                p["title"],
                p["section_label"] or "",
                p["text"],
            ),
        )

    tables = conn.execute(
        """
        SELECT t.table_id, t.document_id, t.revision_id, t.extraction_id,
               t.pdf_page_index, t.printed_page_label, t.section_label, t.caption,
               r.title
        FROM extracted_tables t
        JOIN revisions r ON r.revision_id = t.revision_id
        JOIN extraction_runs e ON e.extraction_id = t.extraction_id
        WHERE e.is_active = 1
        ORDER BY t.table_id ASC
        """
    ).fetchall()

    row_count = 0
    for t in tables:
        cells = conn.execute(
            """
            SELECT c.row_index, c.col_index, c.raw_header, c.raw_text,
                   q.raw_unit, q.inferred_unit
            FROM table_cells c
            LEFT JOIN quantities q ON q.source_id = c.cell_id AND q.source_kind = 'table_cell'
            WHERE c.table_id = ?
            ORDER BY c.row_index ASC, c.col_index ASC
            """,
            (t["table_id"],),
        ).fetchall()

        rows_grouped: dict[int, list[sqlite3.Row]] = {}
        for c in cells:
            rows_grouped.setdefault(int(c["row_index"]), []).append(c)

        section_cap = " | ".join(part for part in [t["section_label"], t["caption"]] if part)
        for r_idx in sorted(rows_grouped):
            parts: list[str] = []
            for c in rows_grouped[r_idx]:
                clean_hdr = " ".join(str(c["raw_header"]).split())
                unit_tag = c["raw_unit"] or c["inferred_unit"] or ""
                parts.append(f"{clean_hdr}: {c['raw_text']} {unit_tag}".strip())
            row_evidence_id = f"row_{t['table_id']}_r{r_idx}"
            conn.execute(
                """
                INSERT INTO lexical_fts (
                    evidence_id, evidence_kind, document_id, revision_id, extraction_id,
                    pdf_page_index, printed_page_label, title, section_or_caption, content
                ) VALUES (?, 'table_row', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_evidence_id,
                    t["document_id"],
                    t["revision_id"],
                    t["extraction_id"],
                    t["pdf_page_index"],
                    t["printed_page_label"] or "",
                    t["title"],
                    section_cap,
                    " ; ".join(parts),
                ),
            )
            row_count += 1

    conn.commit()
    return {"passages_indexed": len(passages), "table_rows_indexed": row_count}
