"""Document ingestion, SHA-256 deduplication, revision tracking, and extraction persistence."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from astrontrs.config import RuntimeConfig
from astrontrs.extract import ExtractionOutput, extract_document


@dataclass(frozen=True)
class IngestReport:
    """Summary returned after ingesting a document."""

    document_id: str
    revision_id: str
    extraction_id: str
    content_sha256: str
    action: str  # created | deduplicated
    revision_number: int
    title: str
    ingest_status: str
    page_count: int
    table_count: int
    passage_count: int
    quantity_count: int
    warnings: list[str]
    security_flags: list[str]
    diagnostics: dict[str, Any] = field(default_factory=dict)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stable_id(prefix: str, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def _derive_canonical_key(doc_id_override: str | None, title: str, fallback_stem: str) -> str:
    if doc_id_override:
        return f"explicit:{doc_id_override.strip().lower()}"
    norm_title = re.sub(r"\s+", " ", title).strip().lower()
    if norm_title:
        return f"title:{norm_title}"
    return f"file:{fallback_stem.strip().lower()}"


def persist_extraction(
    conn: sqlite3.Connection,
    document_id: str,
    revision_id: str,
    title: str,
    extracted: ExtractionOutput,
    extraction_version: int = 1,
) -> tuple[str, int, int, int]:
    """Persist an ExtractionOutput version and index its passages/rows into lexical_fts."""
    extraction_id = f"ext_{revision_id}_v{extraction_version}"
    now = _utc_now()

    conn.execute(
        """
        INSERT INTO extraction_runs (
            extraction_id, revision_id, extraction_version, extractor_name,
            extractor_version, page_index_convention, status, warnings_json,
            diagnostics_json, is_active, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
        """,
        (
            extraction_id,
            revision_id,
            extraction_version,
            extracted.extractor_name,
            extracted.extractor_version,
            extracted.page_index_convention,
            extracted.status,
            json.dumps(extracted.warnings),
            json.dumps(extracted.diagnostics),
            now,
        ),
    )

    for page in extracted.pages:
        page_id = f"pg_{extraction_id}_p{page.pdf_page_index}"
        conn.execute(
            """
            INSERT INTO pages (
                page_id, extraction_id, revision_id, pdf_page_index,
                printed_page_label, text_status, char_count, warnings_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                page_id,
                extraction_id,
                revision_id,
                page.pdf_page_index,
                page.printed_page_label,
                page.text_status,
                page.char_count,
                json.dumps(page.warnings),
            ),
        )

    for pas in extracted.passages:
        passage_id = f"pas_{extraction_id}_p{pas.pdf_page_index}_{pas.seq_index}"
        conn.execute(
            """
            INSERT INTO passages (
                passage_id, extraction_id, revision_id, document_id,
                pdf_page_index, printed_page_label, section_label, seq_index,
                text, bbox_json, security_flags_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                passage_id,
                extraction_id,
                revision_id,
                document_id,
                pas.pdf_page_index,
                pas.printed_page_label,
                pas.section_label,
                pas.seq_index,
                pas.text,
                json.dumps(pas.bbox) if pas.bbox else None,
                json.dumps(pas.security_flags),
            ),
        )
        conn.execute(
            """
            INSERT INTO lexical_fts (
                evidence_id, evidence_kind, document_id, revision_id, extraction_id,
                pdf_page_index, printed_page_label, title, section_or_caption, content
            ) VALUES (?, 'passage', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                passage_id,
                document_id,
                revision_id,
                extraction_id,
                pas.pdf_page_index,
                pas.printed_page_label or "",
                title,
                pas.section_label or "",
                pas.text,
            ),
        )

    quantity_count = 0
    for tbl in extracted.tables:
        table_id = f"tbl_{extraction_id}_p{tbl.pdf_page_index}_{tbl.table_seq}"
        headers_payload = [
            {
                "raw_header": h.raw_header,
                "clean_label": h.clean_label,
                "parameter_name": h.parameter_name,
                "printed_unit": h.printed_unit,
            }
            for h in tbl.headers
        ]
        table_meta = dict(tbl.table_metadata)
        table_meta["document_id"] = document_id
        table_meta["revision_id"] = revision_id
        table_meta["document_title"] = title
        conn.execute(
            """
            INSERT INTO extracted_tables (
                table_id, extraction_id, revision_id, document_id,
                pdf_page_index, printed_page_label, section_label, caption,
                table_seq, headers_json, table_metadata_json, bbox_json, row_count, col_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                table_id,
                extraction_id,
                revision_id,
                document_id,
                tbl.pdf_page_index,
                tbl.printed_page_label,
                tbl.section_label,
                tbl.caption,
                tbl.table_seq,
                json.dumps(headers_payload),
                json.dumps(table_meta),
                json.dumps(tbl.bbox) if tbl.bbox else None,
                len(tbl.rows),
                len(tbl.headers),
            ),
        )

        for row_cells in tbl.rows:
            row_summary_parts: list[str] = []
            for cell in row_cells:
                cell_id = f"cel_{table_id}_r{cell.row_index}_c{cell.col_index}"
                typed_json = json.dumps(cell.typed_conditions)
                conn.execute(
                    """
                    INSERT INTO table_cells (
                        cell_id, table_id, extraction_id, revision_id, document_id,
                        pdf_page_index, printed_page_label,
                        row_index, col_index, raw_header, normalized_header,
                        raw_text, is_blank, bbox_json, row_conditions_json, typed_conditions_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cell_id,
                        table_id,
                        extraction_id,
                        revision_id,
                        document_id,
                        cell.pdf_page_index,
                        cell.printed_page_label,
                        cell.row_index,
                        cell.col_index,
                        cell.header.raw_header,
                        cell.header.parameter_name,
                        cell.raw_text,
                        1 if cell.is_blank else 0,
                        json.dumps(cell.bbox) if cell.bbox else None,
                        json.dumps(cell.row_conditions),
                        typed_json,
                    ),
                )

                q = cell.quantity
                qty_id = f"qty_{cell_id}"
                conn.execute(
                    """
                    INSERT INTO quantities (
                        quantity_id, source_kind, source_id, table_id, extraction_id,
                        revision_id, document_id, parameter_name, raw_text,
                        raw_value, raw_unit, inferred_unit, inferred_unit_basis,
                        normalized_value, normalized_unit, dimension, uncertainty_text,
                        operating_conditions_json, typed_conditions_json, provenance_json
                    ) VALUES (?, 'table_cell', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        qty_id,
                        cell_id,
                        table_id,
                        extraction_id,
                        revision_id,
                        document_id,
                        cell.header.parameter_name,
                        q.raw_text,
                        q.raw_value,
                        q.raw_unit,
                        q.inferred_unit,
                        q.inferred_unit_basis,
                        q.normalized_value,
                        q.normalized_unit,
                        q.dimension,
                        q.uncertainty_text,
                        json.dumps(cell.row_conditions),
                        typed_json,
                        json.dumps(list(q.provenance)),
                    ),
                )
                quantity_count += 1
                unit_tag = q.raw_unit or q.inferred_unit or ""
                row_summary_parts.append(f"{cell.header.clean_label}: {cell.raw_text} {unit_tag}".strip())

            # Index each table row deterministically under the row's own page provenance
            row_evidence_id = f"row_{table_id}_r{row_cells[0].row_index}"
            row_page_idx = row_cells[0].pdf_page_index
            row_printed_lbl = row_cells[0].printed_page_label or ""
            section_cap = " | ".join(p for p in [tbl.section_label, tbl.caption] if p)
            conn.execute(
                """
                INSERT INTO lexical_fts (
                    evidence_id, evidence_kind, document_id, revision_id, extraction_id,
                    pdf_page_index, printed_page_label, title, section_or_caption, content
                ) VALUES (?, 'table_row', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_evidence_id,
                    document_id,
                    revision_id,
                    extraction_id,
                    row_page_idx,
                    row_printed_lbl,
                    title,
                    section_cap,
                    " ; ".join(row_summary_parts),
                ),
            )

    conn.commit()
    return extraction_id, len(extracted.tables), len(extracted.passages), quantity_count


def ingest_file(
    conn: sqlite3.Connection,
    file_path: str | Path,
    config: RuntimeConfig,
    doc_id_override: str | None = None,
    title_override: str | None = None,
    source_type: str = "local_file",
) -> IngestReport:
    """Ingest a PDF or UTF-8 file, deduplicating identical bytes by SHA-256."""
    path = Path(file_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")

    size_bytes = path.stat().st_size
    if size_bytes > config.max_file_bytes:
        raise ValueError(f"File exceeds max_file_bytes ({size_bytes} > {config.max_file_bytes}): {path}")

    raw_bytes = path.read_bytes()
    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    now = _utc_now()

    existing_rev = conn.execute(
        "SELECT * FROM revisions WHERE content_sha256 = ?",
        (content_sha256,),
    ).fetchone()

    if existing_rev is not None:
        rev_id = str(existing_rev["revision_id"])
        doc_id = str(existing_rev["document_id"])
        import_id = _stable_id("imp", f"{rev_id}:{path}:{now}:{conn.execute('SELECT COUNT(*) FROM import_history').fetchone()[0]}")
        conn.execute(
            """
            INSERT INTO import_history (
                import_id, revision_id, document_id, original_filename,
                source_locator, action, imported_at
            ) VALUES (?, ?, ?, ?, ?, 'deduplicated', ?)
            """,
            (import_id, rev_id, doc_id, path.name, str(path), now),
        )
        conn.commit()

        ext_row = conn.execute(
            "SELECT extraction_id, diagnostics_json FROM extraction_runs WHERE revision_id = ? AND is_active = 1 ORDER BY extraction_version DESC LIMIT 1",
            (rev_id,),
        ).fetchone()
        ext_id = str(ext_row["extraction_id"]) if ext_row else ""
        diag_data = json.loads(ext_row["diagnostics_json"]) if (ext_row and ext_row["diagnostics_json"]) else {}
        tbl_cnt = conn.execute("SELECT COUNT(*) FROM extracted_tables WHERE extraction_id = ?", (ext_id,)).fetchone()[0]
        pas_cnt = conn.execute("SELECT COUNT(*) FROM passages WHERE extraction_id = ?", (ext_id,)).fetchone()[0]
        qty_cnt = conn.execute("SELECT COUNT(*) FROM quantities WHERE extraction_id = ?", (ext_id,)).fetchone()[0]
        return IngestReport(
            document_id=doc_id,
            revision_id=rev_id,
            extraction_id=ext_id,
            content_sha256=content_sha256,
            action="deduplicated",
            revision_number=int(existing_rev["revision_number"]),
            title=str(existing_rev["title"]),
            ingest_status=str(existing_rev["ingest_status"]),
            page_count=int(existing_rev["page_count"]),
            table_count=int(tbl_cnt),
            passage_count=int(pas_cnt),
            quantity_count=int(qty_cnt),
            warnings=json.loads(existing_rev["warnings_json"]),
            security_flags=json.loads(existing_rev["security_flags_json"]),
            diagnostics=diag_data,
        )

    extracted = extract_document(raw_bytes, path, config)
    effective_title = title_override.strip() if title_override else extracted.title
    canonical_key = _derive_canonical_key(doc_id_override, effective_title, path.stem)
    doc_id = _stable_id("doc", canonical_key)

    existing_doc = conn.execute("SELECT document_id FROM documents WHERE document_id = ?", (doc_id,)).fetchone()
    if existing_doc is None:
        conn.execute(
            """
            INSERT INTO documents (document_id, canonical_key, title, source_type, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (doc_id, canonical_key, effective_title, source_type, now),
        )
        rev_number = 1
    else:
        max_rev = conn.execute(
            "SELECT COALESCE(MAX(revision_number), 0) FROM revisions WHERE document_id = ?",
            (doc_id,),
        ).fetchone()[0]
        rev_number = int(max_rev) + 1

    blob_path = config.blobs_dir / f"{content_sha256}.bin"
    if not blob_path.exists():
        blob_path.write_bytes(raw_bytes)

    rev_id = f"rev_{content_sha256[:16]}"
    if extracted.status == "failed":
        ingest_status = "corrupt_pdf"
    elif extracted.diagnostics.get("table_extraction_incomplete"):
        ingest_status = "table_extraction_incomplete"
    elif extracted.warnings or extracted.security_flags:
        ingest_status = "warnings"
    else:
        ingest_status = "ok"
    conn.execute(
        """
        INSERT INTO revisions (
            revision_id, document_id, revision_number, content_sha256,
            media_type, size_bytes, raw_blob_path, title, ingest_status,
            security_flags_json, warnings_json, page_count, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rev_id,
            doc_id,
            rev_number,
            content_sha256,
            extracted.media_type,
            size_bytes,
            str(blob_path),
            effective_title,
            ingest_status,
            json.dumps(extracted.security_flags),
            json.dumps(extracted.warnings),
            extracted.page_count,
            now,
        ),
    )

    import_id = _stable_id("imp", f"{rev_id}:{path}:{now}")
    conn.execute(
        """
        INSERT INTO import_history (
            import_id, revision_id, document_id, original_filename,
            source_locator, action, imported_at
        ) VALUES (?, ?, ?, ?, ?, 'created', ?)
        """,
        (import_id, rev_id, doc_id, path.name, str(path), now),
    )

    ext_id, tbl_cnt, pas_cnt, qty_cnt = persist_extraction(
        conn, doc_id, rev_id, effective_title, extracted, extraction_version=1
    )

    return IngestReport(
        document_id=doc_id,
        revision_id=rev_id,
        extraction_id=ext_id,
        content_sha256=content_sha256,
        action="created",
        revision_number=rev_number,
        title=effective_title,
        ingest_status=ingest_status,
        page_count=extracted.page_count,
        table_count=tbl_cnt,
        passage_count=pas_cnt,
        quantity_count=qty_cnt,
        warnings=extracted.warnings,
        security_flags=extracted.security_flags,
        diagnostics=extracted.diagnostics,
    )
