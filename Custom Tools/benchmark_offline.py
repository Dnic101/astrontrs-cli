#!/usr/bin/env python3
"""Repeatable offline benchmark and determinism check wrapper."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

from astrontrs.config import NetworkAuditLog, enforce_offline_network, load_config
from astrontrs.db import connect, init_db
from astrontrs.export import export_result
from astrontrs.index import rebuild_index, search_lexical
from astrontrs.ingest import ingest_file
from astrontrs.query import ask_question


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Benchmark AstroNTRS offline pipeline stages.")
    parser.add_argument(
        "--pdf",
        type=Path,
        default=repo_root / "tests" / "fixtures" / "hipep_20040139476.pdf",
    )
    args = parser.parse_args()

    audit_log = NetworkAuditLog()
    with enforce_offline_network(audit_log), tempfile.TemporaryDirectory(prefix="astrontrs_bench_") as tmp:
        cfg = load_config(Path(tmp) / "data")
        conn = connect(cfg.db_path)
        init_db(conn)
        try:
            t0 = time.perf_counter()
            rep = ingest_file(conn, args.pdf, cfg)
            t_ingest = time.perf_counter() - t0

            t0 = time.perf_counter()
            hits_1 = [h.evidence_id for h in search_lexical(conn, "DC HiPEP thruster performance")]
            t_search = time.perf_counter() - t0

            t0 = time.perf_counter()
            ans = ask_question(conn, "What thrust is reported at 24.4 kW for DC HiPEP?")
            t_ask = time.perf_counter() - t0

            t0 = time.perf_counter()
            rebuild_index(conn)
            hits_2 = [h.evidence_id for h in search_lexical(conn, "DC HiPEP thruster performance")]
            t_rebuild = time.perf_counter() - t0

            t0 = time.perf_counter()
            _ = export_result(conn, ans.result_id, fmt="json")
            t_export = time.perf_counter() - t0

            report = {
                "document_id": rep.document_id,
                "revision_id": rep.revision_id,
                "timings_seconds": {
                    "ingest": round(t_ingest, 4),
                    "search": round(t_search, 4),
                    "ask": round(t_ask, 4),
                    "rebuild_and_search": round(t_rebuild, 4),
                    "export_json": round(t_export, 4),
                },
                "deterministic_hit_order_match": hits_1 == hits_2,
                "hit_count": len(hits_1),
                "result_id": ans.result_id,
                "network_attempts": len(audit_log.attempts),
            }
            print(json.dumps(report, indent=2))
            return 0 if (hits_1 == hits_2 and len(audit_log.attempts) == 0) else 1
        finally:
            conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
