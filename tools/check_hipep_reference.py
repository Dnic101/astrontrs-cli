#!/usr/bin/env python3
"""Thin wrapper for independent offline verification of NASA HiPEP Table I."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

from astrontrs.config import NetworkAuditLog, enforce_offline_network, load_config
from astrontrs.db import connect, init_db
from astrontrs.evidence import inspect_evidence
from astrontrs.export import export_result
from astrontrs.ingest import ingest_file
from astrontrs.query import ask_question


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Reproducibly verify NASA NTRS 20040139476 Table I extraction and 24.4 kW lookup offline."
    )
    parser.add_argument(
        "--pdf",
        type=Path,
        default=repo_root / "tests" / "fixtures" / "hipep_20040139476.pdf",
        help="Path to the local HiPEP PDF.",
    )
    parser.add_argument(
        "--reference",
        type=Path,
        default=repo_root / "tests" / "fixtures" / "hipep_table1_reference.json",
        help="Path to the visually checked Table I JSON reference.",
    )
    parser.add_argument("--json", action="store_true", help="Emit full JSON verification payload.")
    args = parser.parse_args()

    ref = json.loads(args.reference.read_text(encoding="utf-8"))
    actual_sha = hashlib.sha256(args.pdf.read_bytes()).hexdigest()
    audit_log = NetworkAuditLog()

    with enforce_offline_network(audit_log), tempfile.TemporaryDirectory(prefix="astrontrs_ref_") as tmp:
        cfg = load_config(Path(tmp) / "data")
        conn = connect(cfg.db_path)
        init_db(conn)
        try:
            rep = ingest_file(conn, args.pdf, cfg)
            rev_info = inspect_evidence(conn, rep.revision_id)
            table_match = next(
                (t for t in rev_info["tables"] if "Table I" in (t.get("caption") or "")),
                None,
            )
            if table_match is None:
                raise RuntimeError("Table I was not found in extracted tables.")

            table_detail = inspect_evidence(conn, table_match["table_id"])
            cells_by_rc = {(c["row_index"], c["col_index"]): c for c in table_detail["cells"]}

            mismatches: list[str] = []
            col_keys = ["power_kw", "flow_rate_mg_s", "efficiency", "thrust_mn", "specific_impulse"]
            for exp_row in ref["rows"]:
                r_idx = exp_row["row_index"]
                for c_idx, key in enumerate(col_keys):
                    got = cells_by_rc.get((r_idx, c_idx), {}).get("raw_text", "<MISSING>")
                    if got != exp_row[key]:
                        mismatches.append(f"row {r_idx} col {c_idx} ({key}): got {got!r} != expected {exp_row[key]!r}")

            ans_24_4 = ask_question(conn, "What thrust is reported at 24.4 kW for DC HiPEP?")
            ans_27_0 = ask_question(conn, "What thrust is reported at 27.0 kW for DC HiPEP?")
            exported_json = json.loads(export_result(conn, ans_24_4.result_id, fmt="json"))

            summary = {
                "pdf_sha256_actual": actual_sha,
                "pdf_sha256_expected": ref["source_sha256"],
                "sha256_match": actual_sha == ref["source_sha256"],
                "document_id": rep.document_id,
                "revision_id": rep.revision_id,
                "table_id": table_match["table_id"],
                "pdf_page_index": table_match["pdf_page_index"],
                "printed_page_label": table_match["printed_page_label"],
                "row_count_extracted": len({c["row_index"] for c in table_detail["cells"]}),
                "mismatches": mismatches,
                "query_24_4_kw": {
                    "result_id": ans_24_4.result_id,
                    "status": ans_24_4.status,
                    "summary": ans_24_4.answer_summary,
                    "calculations": exported_json["calculations"],
                },
                "query_27_0_kw_abstention": {
                    "result_id": ans_27_0.result_id,
                    "status": ans_27_0.status,
                    "summary": ans_27_0.answer_summary,
                },
                "network_attempts": len(audit_log.attempts),
            }
        finally:
            conn.close()

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"HiPEP PDF SHA-256 match: {summary['sha256_match']} ({summary['pdf_sha256_actual']})")
        print(
            f"Table I locator: {summary['table_id']} | PDF p. {summary['pdf_page_index']} "
            f"(printed p. {summary['printed_page_label']}) | rows={summary['row_count_extracted']} | mismatches={len(mismatches)}"
        )
        print(f"24.4 kW query [{summary['query_24_4_kw']['status']}]: {summary['query_24_4_kw']['summary']}")
        print(f"27.0 kW query [{summary['query_27_0_kw_abstention']['status']}]: {summary['query_27_0_kw_abstention']['summary']}")
        print(f"Outbound network attempts: {summary['network_attempts']}")

    return 0 if (summary["sha256_match"] and not mismatches and summary["network_attempts"] == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
