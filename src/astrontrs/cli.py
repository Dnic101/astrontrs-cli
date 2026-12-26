"""Command-line interface for AstroNTRS."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from astrontrs.config import NetworkAuditLog, enforce_offline_network, load_config
from astrontrs.db import connect, init_db
from astrontrs.evidence import inspect_evidence
from astrontrs.export import export_result
from astrontrs.index import rebuild_index, search_lexical
from astrontrs.ingest import ingest_file
from astrontrs.query import ask_question
from astrontrs.verify import run_verification


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="astrontrs",
        description="Offline scientific literature ingestion, extraction, unit conversion, and traceable lookup.",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="Override local runtime data directory.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="Ingest a PDF or UTF-8 Markdown/text document.")
    p_ingest.add_argument("path", type=Path, help="Path to the input file.")
    p_ingest.add_argument("--doc-id", default=None, help="Optional explicit document identifier.")
    p_ingest.add_argument("--title", default=None, help="Optional explicit title override.")

    p_search = sub.add_parser("search", help="Search the deterministic lexical index.")
    p_search.add_argument("query", help="Search query string or quoted phrase.")
    p_search.add_argument("--doc-id", default=None, help="Filter by document_id.")
    p_search.add_argument("--revision-id", default=None, help="Filter by revision_id.")
    p_search.add_argument("--limit", type=int, default=20, help="Maximum hits to return.")

    p_ask = sub.add_parser("ask", help="Query extracted tables with unit conversion and evidence tracking.")
    p_ask.add_argument("question", help="Natural-language scientific query.")
    p_ask.add_argument("--doc-id", default=None, help="Restrict lookup to a document_id.")
    p_ask.add_argument("--revision-id", default=None, help="Restrict lookup to a revision_id.")
    p_ask.add_argument("--unit", default=None, help="Requested output unit (defaults to SI).")

    p_inspect = sub.add_parser("inspect", help="Inspect a document, revision, passage, table, row, cell, quantity, or result.")
    p_inspect.add_argument("evidence_id", help="Evidence or entity identifier.")

    p_export = sub.add_parser("export", help="Export a persisted result as JSON or Markdown.")
    p_export.add_argument("result_id", help="Result ID returned by `ask`.")
    p_export.add_argument("--format", choices=["json", "markdown", "md"], default="json")
    p_export.add_argument("--output", type=Path, default=None, help="Write export to a file instead of stdout.")

    sub.add_parser("rebuild-index", help="Drop and deterministically rebuild the FTS5 index.")
    sub.add_parser("verify", help="Run self-contained offline verification checks.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(args.data_dir)

    with enforce_offline_network(NetworkAuditLog()):
        if args.command == "verify":
            report = run_verification(cfg.db_path)
            if args.as_json:
                print(json.dumps(report, indent=2))
            else:
                for chk in report["checks"]:
                    tag = "PASS" if chk["passed"] else "FAIL"
                    print(f"[{tag}] {chk['check']}: {chk['detail']}")
            return 0 if report["overall_passed"] else 1

        conn = connect(cfg.db_path)
        init_db(conn)
        try:
            if args.command == "ingest":
                rep = ingest_file(conn, args.path, cfg, doc_id_override=args.doc_id, title_override=args.title)
                if args.as_json:
                    print(json.dumps(asdict(rep), indent=2))
                else:
                    diag = rep.diagnostics or {}
                    print(
                        f"Ingest {rep.action}: doc={rep.document_id} rev={rep.revision_id} "
                        f"(v{rep.revision_number}) sha256={rep.content_sha256} status={rep.ingest_status} "
                        f"pages={rep.page_count} tables={rep.table_count} passages={rep.passage_count} "
                        f"captions={diag.get('total_captions_found', 0)} rejections={diag.get('total_rejections', 0)}"
                    )
                    for w in rep.warnings:
                        print(f"  warning: {w}")
                    for sf in rep.security_flags:
                        print(f"  security_flag: {sf}")
                return 0

            if args.command == "search":
                hits = search_lexical(
                    conn,
                    args.query,
                    document_id=args.doc_id,
                    revision_id=args.revision_id,
                    limit=args.limit,
                )
                if args.as_json:
                    print(json.dumps([asdict(h) for h in hits], indent=2))
                else:
                    if not hits:
                        print("No matching evidence found.")
                    for h in hits:
                        p_lbl = f" (printed p. {h.printed_page_label})" if h.printed_page_label else ""
                        print(
                            f"[{h.evidence_id}] ({h.evidence_kind}) {h.title} | "
                            f"PDF p. {h.pdf_page_index}{p_lbl} | rev={h.revision_id}\n"
                            f"  {h.content[:200]}"
                        )
                return 0

            if args.command == "ask":
                outcome = ask_question(
                    conn,
                    args.question,
                    document_id=args.doc_id,
                    revision_id=args.revision_id,
                    target_unit=args.unit,
                )
                if args.as_json:
                    print(json.dumps(asdict(outcome), indent=2))
                else:
                    print(f"[{outcome.result_id}] status={outcome.status}")
                    print(outcome.answer_summary)
                    for calc in outcome.calculations:
                        print(
                            f"  calc {calc['formula_id']}: {calc['output_value']} {calc['output_unit']} "
                            f"(inputs={calc['input_ids']})"
                        )
                return 0

            if args.command == "inspect":
                try:
                    data = inspect_evidence(conn, args.evidence_id)
                except KeyError as exc:
                    print(str(exc), file=sys.stderr)
                    return 1
                print(json.dumps(data, indent=2))
                return 0

            if args.command == "export":
                try:
                    rendered = export_result(conn, args.result_id, fmt=args.format)
                except (KeyError, ValueError) as exc:
                    print(str(exc), file=sys.stderr)
                    return 1
                if args.output is not None:
                    args.output.write_text(rendered, encoding="utf-8")
                    print(f"Exported {args.result_id} to {args.output}")
                else:
                    print(rendered)
                return 0

            if args.command == "rebuild-index":
                counts = rebuild_index(conn)
                if args.as_json:
                    print(json.dumps(counts, indent=2))
                else:
                    print(f"Rebuilt lexical_fts: {counts}")
                return 0
        finally:
            conn.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
