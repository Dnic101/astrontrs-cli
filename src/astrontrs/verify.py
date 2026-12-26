"""Self-contained offline verification checks for `astrontrs verify`."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from astrontrs.config import NetworkAuditLog, enforce_offline_network, load_config
from astrontrs.db import connect, init_db
from astrontrs.export import export_result
from astrontrs.index import rebuild_index, search_lexical
from astrontrs.ingest import ingest_file
from astrontrs.query import ask_question
from astrontrs.units import IncompatibleUnitError, convert_value


def run_verification(active_db_path: Path | None = None) -> dict[str, Any]:
    """Run offline self-checks for units, ingestion, retrieval, abstention, and rebuilds."""
    checks: list[dict[str, Any]] = []
    audit_log = NetworkAuditLog()

    with enforce_offline_network(audit_log):
        # 1. Unit round-trip and incompatible conversion check
        fwd = convert_value(460.0, "mN", "N")
        rev = convert_value(fwd.output_value, "N", "mN")
        rejected = False
        try:
            convert_value(460.0, "mN", "kW")
        except IncompatibleUnitError:
            rejected = True
        checks.append(
            {
                "check": "units_roundtrip_and_rejection",
                "passed": abs(fwd.output_value - 0.46) < 1e-12 and abs(rev.output_value - 460.0) < 1e-12 and rejected,
                "detail": f"460 mN -> {fwd.exact_decimal_str} N -> {rev.exact_decimal_str} mN; mN->kW rejected={rejected}",
            }
        )

        # 2. Isolated synthetic ingest + blank/zero + abstention + rebuild determinism
        with tempfile.TemporaryDirectory(prefix="astrontrs_verify_") as tmp:
            tmp_path = Path(tmp)
            cfg = load_config(tmp_path / "data")
            conn = connect(cfg.db_path)
            init_db(conn)
            try:
                sample = tmp_path / "verify_sample.md"
                sample.write_text(
                    "# Synthetic Verification Thruster\n\n"
                    "## Performance\n\n"
                    "| Power, kW | Thrust, mN | Efficiency | Specific Impulse |\n"
                    "| --- | --- | --- | --- |\n"
                    "| 10.0 | 0 | 0.70 |  |\n"
                    "| 20.0 | 400 | 0.75 | 8000 |\n",
                    encoding="utf-8",
                )
                rep1 = ingest_file(conn, sample, cfg)
                rep2 = ingest_file(conn, sample, cfg)
                hits_before = [h.evidence_id for h in search_lexical(conn, "400")]
                rebuild_index(conn)
                hits_after = [h.evidence_id for h in search_lexical(conn, "400")]

                ans_ok = ask_question(conn, "What thrust is reported at 20.0 kW for Verification?")
                ans_miss = ask_question(conn, "What thrust is reported at 25.0 kW for Verification?")
                exp_json = json.loads(export_result(conn, ans_ok.result_id, fmt="json"))

                zero_row = conn.execute(
                    "SELECT raw_value, is_blank FROM table_cells c "
                    "JOIN quantities q ON q.source_id = c.cell_id "
                    "WHERE c.normalized_header = 'thrust' AND c.row_index = 0"
                ).fetchone()
                blank_row = conn.execute(
                    "SELECT raw_value, is_blank FROM table_cells c "
                    "JOIN quantities q ON q.source_id = c.cell_id "
                    "WHERE c.normalized_header = 'specific_impulse' AND c.row_index = 0"
                ).fetchone()

                # Loud-failure check for unbound Table caption
                bad_doc = tmp_path / "unparsed_caption.md"
                bad_doc.write_text("# Incomplete Doc\n\nTable 1. Unparsed Data\n\nNo table follows.\n", encoding="utf-8")
                bad_rep = ingest_file(conn, bad_doc, cfg)

                passed = (
                    rep1.action == "created"
                    and rep2.action == "deduplicated"
                    and hits_before == hits_after
                    and len(hits_before) >= 1
                    and ans_ok.status == "resolved"
                    and ans_miss.status == "missing_evidence"
                    and exp_json["result_id"] == ans_ok.result_id
                    and zero_row is not None and zero_row["raw_value"] == 0.0 and zero_row["is_blank"] == 0
                    and blank_row is not None and blank_row["raw_value"] is None and blank_row["is_blank"] == 1
                    and bad_rep.ingest_status == "table_extraction_incomplete"
                )
                checks.append(
                    {
                        "check": "synthetic_pipeline_and_determinism",
                        "passed": passed,
                        "detail": (
                            f"dedup={rep2.action}, rebuild_match={hits_before == hits_after}, "
                            f"resolved={ans_ok.status}, abstention={ans_miss.status}, "
                            f"loud_fail={bad_rep.ingest_status}"
                        ),
                    }
                )
            finally:
                conn.close()

        # 3. Optional active DB integrity & incomplete extraction visibility check
        if active_db_path is not None and active_db_path.exists():
            act_conn = sqlite3.connect(str(active_db_path))
            try:
                integrity = act_conn.execute("PRAGMA integrity_check;").fetchone()[0]
                incomplete_rows = act_conn.execute(
                    "SELECT revision_id, title FROM revisions WHERE ingest_status = 'table_extraction_incomplete'"
                ).fetchall()
                inc_note = (
                    f"; incomplete_table_revisions={[f'{r[0]}:{r[1]}' for r in incomplete_rows]}"
                    if incomplete_rows
                    else ""
                )
                checks.append(
                    {
                        "check": "active_database_integrity",
                        "passed": integrity == "ok",
                        "detail": f"PRAGMA integrity_check -> {integrity}{inc_note}",
                    }
                )
            finally:
                act_conn.close()

    checks.append(
        {
            "check": "offline_network_guard",
            "passed": len(audit_log.attempts) == 0,
            "detail": f"outbound_attempts={len(audit_log.attempts)}",
        }
    )

    all_passed = all(c["passed"] for c in checks)
    return {"overall_passed": all_passed, "checks": checks, "network_attempts": audit_log.attempts}
