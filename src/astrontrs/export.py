"""Reproducible JSON and Markdown export for persisted query results."""

from __future__ import annotations

import importlib.metadata as md
import json
import platform
import sqlite3
from typing import Any

from astrontrs import __version__


def _collect_software_versions() -> dict[str, str]:
    versions = {
        "astrontrs": __version__,
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
    }
    for pkg in ("pdfplumber", "pdfminer.six", "pypdf", "Pint", "platformdirs"):
        try:
            versions[pkg] = md.version(pkg)
        except md.PackageNotFoundError:
            pass
    return versions


def build_export_payload(conn: sqlite3.Connection, result_id: str) -> dict[str, Any]:
    """Assemble a complete, reproducible export payload for a result_id."""
    row = conn.execute("SELECT * FROM results WHERE result_id = ?", (result_id,)).fetchone()
    if row is None:
        raise KeyError(f"Result not found: {result_id}")

    stored = json.loads(row["payload_json"])
    revisions_seen: dict[str, dict[str, Any]] = {}
    for ev in stored.get("evidence", []):
        rev_id = ev.get("revision_id")
        if rev_id and rev_id not in revisions_seen:
            ext_id = ev.get("extraction_id")
            diag = {}
            if ext_id:
                ext_row = conn.execute(
                    "SELECT diagnostics_json FROM extraction_runs WHERE extraction_id = ?",
                    (ext_id,),
                ).fetchone()
                if ext_row and ext_row["diagnostics_json"]:
                    diag = json.loads(ext_row["diagnostics_json"])
            revisions_seen[rev_id] = {
                "document_id": ev.get("document_id"),
                "document_title": ev.get("document_title"),
                "revision_id": rev_id,
                "revision_number": ev.get("revision_number"),
                "content_sha256": ev.get("content_sha256"),
                "extraction_id": ext_id,
                "extraction_diagnostics": diag,
            }

    return {
        "export_schema_version": "1.0",
        "alias_registry_version": stored.get("alias_registry_version", "1.0.0"),
        "result_id": stored["result_id"],
        "query_text": stored["query_text"],
        "status": stored["status"],
        "answer_summary": stored["answer_summary"],
        "primary_quantity_id": stored.get("primary_quantity_id"),
        "requested_slots": stored.get("requested_slots", {}),
        "numeric_conditions": stored.get("numeric_conditions", []),
        "negated_conditions": stored.get("negated_conditions", []),
        "unparsed_terms": stored.get("unparsed_terms", []),
        "unmatched_conditions": stored.get("unmatched_conditions", []),
        "unparsed_tables": stored.get("unparsed_tables", []),
        "source_revisions": list(revisions_seen.values()),
        "evidence": stored.get("evidence", []),
        "calculations": stored.get("calculations", []),
        "alternatives": stored.get("alternatives", []),
        "available_operating_points": stored.get("available_operating_points", []),
        "software_versions": _collect_software_versions(),
    }


def export_result(conn: sqlite3.Connection, result_id: str, fmt: str = "json") -> str:
    """Render a persisted result in deterministic JSON or Markdown format."""
    payload = build_export_payload(conn, result_id)
    fmt_low = fmt.lower()
    if fmt_low == "json":
        return json.dumps(payload, indent=2, sort_keys=True)
    if fmt_low in {"md", "markdown"}:
        lines: list[str] = [
            f"# AstroNTRS Result `{payload['result_id']}`",
            "",
            f"- **Query:** {payload['query_text']}",
            f"- **Status:** `{payload['status']}`",
            f"- **Requested Slots:** `{payload['requested_slots']}`",
            f"- **Numeric Conditions:** `{payload['numeric_conditions']}`",
            f"- **Negated Conditions:** `{payload['negated_conditions']}`",
            f"- **Unparsed Terms:** `{payload['unparsed_terms']}`",
            f"- **Unmatched Conditions:** `{payload['unmatched_conditions']}`",
            f"- **Summary:** {payload['answer_summary']}",
            "",
            "## Source Revisions",
            "",
        ]
        for rev in payload["source_revisions"]:
            lines.append(
                f"- `{rev['revision_id']}` ({rev['document_title']}, rev {rev['revision_number']}, "
                f"SHA-256 `{rev['content_sha256']}`)"
            )
        if not payload["source_revisions"]:
            lines.append("- None")

        lines.extend(["", "## Supporting Evidence", ""])
        for ev in payload["evidence"]:
            unit_str = ev.get("raw_unit") or ev.get("inferred_unit") or ""
            lines.append(
                f"- `{ev['cell_id']}` (`{ev['parameter_name']}`): `{ev['raw_text']}` {unit_str} "
                f"(SI: `{ev['normalized_value']} {ev.get('normalized_unit') or ''}`, "
                f"PDF p. {ev['pdf_page_index']}, printed p. {ev.get('printed_page_label')}, "
                f"table `{ev['table_id']}`, row {ev['row_index']}, provenance={ev['provenance']})"
            )

        if payload["calculations"]:
            lines.extend(["", "## Calculations", ""])
            for calc in payload["calculations"]:
                lines.append(
                    f"- **{calc['formula_id']}** (v{calc['formula_version']}): `{calc['expression']}` -> "
                    f"`{calc['output_value']} {calc['output_unit']}` "
                    f"(inputs={calc['input_ids']}, rounding=`{calc['rounding_policy']}`, "
                    f"assumptions={calc['assumptions']})"
                )

        lines.extend(["", "## Software Versions", ""])
        for k, v in sorted(payload["software_versions"].items()):
            lines.append(f"- `{k}`: `{v}`")
        return "\n".join(lines)

    raise ValueError(f"Unsupported export format '{fmt}'. Expected 'json' or 'markdown'.")
