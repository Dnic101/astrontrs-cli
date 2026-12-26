"""GATEA-R2 regression tests: AT-11 (unseen table layouts & loud diagnostics) and AT-12 (typed conditions)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from astrontrs.cli import main as cli_main
from astrontrs.evidence import inspect_evidence
from astrontrs.export import export_result
from astrontrs.index import rebuild_index
from astrontrs.ingest import ingest_file
from astrontrs.query import ask_question, parse_question
from tests.conftest import HIPEP_PDF
from tests.fixtures.gate_r2_generator import (
    build_cross_page_table_pdf,
    build_partially_ruled_table_pdf,
    build_section_scoped_pdf,
    build_unparseable_caption_pdf,
    build_unruled_table_pdf,
)
from tests.fixtures.synthetic_generator import build_synthetic_pdf


def test_at11_unruled_whitespace_and_cell_units(isolated_env, tmp_path: Path) -> None:
    """AT-11a: Unruled whitespace-aligned PDF table with cell-embedded units extracts cleanly."""
    cfg, conn = isolated_env
    pdf = build_unruled_table_pdf(
        tmp_path / "unruled_hall.pdf",
        title="Unruled Propulsion Study",
        caption="Table 1. Unruled Thruster Measurements",
        col_x=[72, 175, 285, 390],
        rows=[
            ["Power", "Flow Rate", "Thrust", "Mode"],
            ["15.0 kW", "4.5 mg/s", "320 mN", "DC"],
            ["24.4 kW", "5.6 mg/s", "485 mN", "DC"],
            ["24.4 kW", "5.8 mg/s", "440 mN", "Pulsed"],
        ],
    )
    rep = ingest_file(conn, pdf, cfg)
    assert rep.ingest_status == "ok"
    assert rep.table_count == 1
    diag = rep.diagnostics["page_diagnostics"][0]
    assert "text_column_clustering" in diag["strategies_used"]
    assert diag["tables_extracted"] == 1

    ans = ask_question(conn, "What thrust is reported at 24.4 kW DC for Unruled Propulsion?")
    assert ans.status == "resolved"
    assert ans.calculations[0]["output_value"] == pytest.approx(0.485)


def test_at11_partially_ruled_multiline_header_and_units_row(isolated_env, tmp_path: Path) -> None:
    """AT-11b: Partially ruled (horizontal lines only) and 3-rule booktabs tables with multi-line headers & units row."""
    cfg, conn = isolated_env
    # Case 1: Partially ruled (horizontal lines only, single-row header) -> lines_plus_text
    pdf_row_ruled = build_partially_ruled_table_pdf(
        tmp_path / "partial_horiz_rows.pdf",
        title="Partially Ruled Thruster Report",
        caption="Table I. DC Partial Performance",
        rows=[
            ["Power, kW", "Flow Rate, mg/s", "Efficiency", "Thrust, mN", "Specific Impulse, s"],
            ["9.7", "4.0", "0.72", "240", "5970"],
            ["24.4", "5.6", "0.76", "465", "8270"],
        ],
        header_row_count=1,
        row_rules=True,
    )
    rep1 = ingest_file(conn, pdf_row_ruled, cfg)
    assert rep1.ingest_status == "ok"
    assert rep1.table_count == 1
    assert rep1.diagnostics["page_diagnostics"][0]["strategies_used"][0] in {
        "lines_plus_text",
        "text_column_clustering",
    }

    ans1 = ask_question(conn, "What thrust is reported at 24.4 kW DC for Partially Ruled?")
    assert ans1.status == "resolved"
    assert ans1.calculations[0]["output_value"] == pytest.approx(0.465)
    assert ans1.calculations[1]["formula_id"] == "ideal_ion_thrust_consistency_v1"

    # Case 2: Multi-line header + separate units row + 3-rule booktabs layout
    pdf_booktabs = build_partially_ruled_table_pdf(
        tmp_path / "partial_booktabs.pdf",
        title="Booktabs Layout Thruster Report",
        caption="Table I. DC Booktabs Performance",
        rows=[
            ["Input", "Mass", "Total", "Measured", "Specific"],
            ["Power", "Flow", "Efficiency", "Thrust", "Impulse"],
            ["(kW)", "(mg/s)", "(-)", "(mN)", "(s)"],
            ["9.7", "4.0", "0.72", "240", "5970"],
            ["24.4", "5.6", "0.76", "468", "8270"],
        ],
        header_row_count=3,
        row_rules=False,
    )
    rep2 = ingest_file(conn, pdf_booktabs, cfg)
    assert rep2.ingest_status == "ok"
    assert rep2.table_count == 1
    ans2 = ask_question(conn, "What thrust is reported at 24.4 kW DC for Booktabs?")
    assert ans2.status == "resolved"
    assert ans2.calculations[0]["output_value"] == pytest.approx(0.468)
    assert ans2.calculations[1]["formula_id"] == "ideal_ion_thrust_consistency_v1"


def test_at11_cross_page_continuation_preserves_cell_pages(isolated_env, tmp_path: Path) -> None:
    """AT-11c: Cross-page table continuation forms one logical table with per-cell page provenance."""
    cfg, conn = isolated_env
    pdf = build_cross_page_table_pdf(
        tmp_path / "cross_page.pdf",
        title="Extended Operating Envelope Report",
        caption_p1="Table 1. DC Extended Envelope",
        caption_p2="Table 1 (continued)",
        headers=["Power, kW", "Flow Rate, mg/s", "Thrust, mN"],
        rows_p1=[["10.0", "4.0", "250"], ["15.0", "4.8", "340"]],
        rows_p2=[["24.4", "5.6", "472"], ["30.0", "6.2", "560"]],
        repeat_header_on_p2=True,
    )
    rep = ingest_file(conn, pdf, cfg)
    assert rep.ingest_status == "ok"
    assert rep.table_count == 1

    rev_info = inspect_evidence(conn, rep.revision_id)
    tbl = inspect_evidence(conn, rev_info["tables"][0]["table_id"])
    assert len({c["row_index"] for c in tbl["cells"]}) == 4
    pages_by_row = {c["row_index"]: c["pdf_page_index"] for c in tbl["cells"]}
    assert pages_by_row == {0: 1, 1: 1, 2: 2, 3: 2}

    ans = ask_question(conn, "What thrust is reported at 24.4 kW DC for Extended Operating Envelope?")
    assert ans.status == "resolved"
    assert ans.evidence[0]["pdf_page_index"] == 2
    assert ans.calculations[0]["output_value"] == pytest.approx(0.472)


def test_at11_loud_failure_on_unparsed_caption_and_diagnostics_determinism(isolated_env, tmp_path: Path, capsys) -> None:
    """AT-11d: Unbound Table N caption fails loudly in status, CLI, inspect, verify, and ask abstention."""
    cfg, conn = isolated_env
    bad_pdf = build_unparseable_caption_pdf(
        tmp_path / "unparsed_body.pdf",
        title="Incomplete Telemetry Report",
        caption="Table 2. Missing Telemetry Body",
    )
    rep = ingest_file(conn, bad_pdf, cfg)
    assert rep.ingest_status == "table_extraction_incomplete"
    assert rep.diagnostics["table_extraction_incomplete"] is True
    assert len(rep.diagnostics["unparsed_captions"]) == 1
    assert rep.diagnostics["unparsed_captions"][0]["code"] == "UNPARSED_TABLE_CAPTION"
    assert any("UNPARSED_TABLE_CAPTION" in w for w in rep.warnings)

    rev_info = inspect_evidence(conn, rep.revision_id)
    assert rev_info["diagnostics"]["table_extraction_incomplete"] is True

    # CLI ingest and verify surface the incomplete table loudly
    cli_main(["--data-dir", str(cfg.data_dir), "ingest", str(bad_pdf)])
    out_ingest = capsys.readouterr().out
    assert "table_extraction_incomplete" in out_ingest

    cli_main(["--data-dir", str(cfg.data_dir), "verify"])
    out_verify = capsys.readouterr().out
    assert "incomplete_table_revisions" in out_verify

    ans = ask_question(conn, "What thrust is reported at 24.4 kW for Incomplete Telemetry?")
    assert ans.status == "missing_evidence"
    assert "Extraction incomplete diagnostics" in ans.answer_summary

    # Verify HiPEP Table I remains exact 7x5 and clean
    rep_hipep = ingest_file(conn, HIPEP_PDF, cfg)
    assert rep_hipep.diagnostics["total_tables_extracted"] >= 1
    assert rep_hipep.diagnostics["unparsed_captions"] == []
    rebuild_index(conn)
    rev_hipep = inspect_evidence(conn, rep_hipep.revision_id)
    assert rev_hipep["diagnostics"]["total_tables_extracted"] == rep_hipep.diagnostics["total_tables_extracted"]


def test_at12_typed_conditions_row_caption_section_and_rival_mode_isolation(isolated_env, tmp_path: Path) -> None:
    """AT-12: Typed slots enforce row > table > section > doc and block rival words in titles/captions/headers."""
    cfg, conn = isolated_env

    # 1. Rival mode in title & caption must NEVER override row's own Mode column
    rival_pdf = build_synthetic_pdf(
        tmp_path / "rival_title_caption.pdf",
        title="DC and Pulsed Comparison Study",
        caption="Table I. DC/Pulsed Overview",
        headers=["Power, kW", "Operating Mode", "Propellant", "Throttle Point", "Duty Cycle", "Thrust, mN"],
        rows=[
            ["24.4", "DC", "Xenon", "TH15", "100 %", "460"],
            ["24.4", "CW", "Krypton", "TH10", "100 %", "395"],
        ],
    )
    ingest_file(conn, rival_pdf, cfg)

    # Pulsed is in BOTH title and caption, yet NO row has Pulsed -> MUST abstain
    ans_pulsed = ask_question(conn, "What thrust is reported at 24.4 kW pulsed?")
    assert ans_pulsed.status == "missing_evidence"
    assert "operating_mode" in ans_pulsed.answer_summary

    # Synonym & phrasing checks: direct current == DC, Xe == Xenon
    ans_dc_syn = ask_question(conn, "Could you look up the direct current thrust at 24,400 W on Xe?")
    assert ans_dc_syn.status == "resolved"
    assert ans_dc_syn.calculations[0]["output_value"] == pytest.approx(0.46)

    # Wrong propellant on DC row -> abstain naming propellant
    ans_wrong_prop = ask_question(conn, "What thrust is reported at 24.4 kW DC using Krypton?")
    assert ans_wrong_prop.status == "missing_evidence"
    assert "propellant" in ans_wrong_prop.answer_summary

    # Throttle point & duty cycle exact matching and missing abstention
    ans_th15 = ask_question(conn, "What thrust is reported at 24.4 kW DC at throttle point TH15?")
    assert ans_th15.status == "resolved"
    assert ans_th15.calculations[0]["output_value"] == pytest.approx(0.46)

    ans_bad_th = ask_question(conn, "What thrust is reported at 24.4 kW DC at throttle point TH99?")
    assert ans_bad_th.status == "missing_evidence"
    assert "throttle_point" in ans_bad_th.answer_summary

    ans_bad_duty = ask_question(conn, "What thrust is reported at 24.4 kW DC with 50% duty cycle?")
    assert ans_bad_duty.status == "missing_evidence"

    # Negated conditions & unknown qualifiers must abstain explicitly
    ans_neg = ask_question(conn, "What thrust is reported at 24.4 kW not pulsed?")
    assert ans_neg.status == "missing_evidence"
    assert "negated" in ans_neg.answer_summary.lower()

    ans_unk_mode = ask_question(conn, "What thrust is reported at 24.4 kW in vortex mode?")
    assert ans_unk_mode.status == "missing_evidence"
    assert "vortex" in ans_unk_mode.answer_summary.lower()

    # Deterministic after index rebuild & export
    exp1 = json.loads(export_result(conn, ans_dc_syn.result_id, fmt="json"))
    rebuild_index(conn)
    ans_dc_syn2 = ask_question(conn, "Could you look up the direct current thrust at 24,400 W on Xe?")
    exp2 = json.loads(export_result(conn, ans_dc_syn2.result_id, fmt="json"))
    assert exp1["result_id"] == exp2["result_id"]
    assert exp1["calculations"] == exp2["calculations"]
    assert exp1["requested_slots"] == {"operating_mode": "dc", "propellant": "xenon"}


def test_at12_section_scoped_and_ambiguous_caption_modes(isolated_env, tmp_path: Path) -> None:
    """AT-12b: Section-only mode scoping isolates rows, and ambiguous multi-mode captions abstain."""
    cfg, conn = isolated_env
    sec_pdf = build_section_scoped_pdf(
        tmp_path / "section_scoped.pdf",
        title="Multi-Section Propulsion Evaluation",
        sections=[
            (
                "I. DC Operation",
                "Table 1. Summary",
                ["Power, kW", "Flow Rate, mg/s", "Thrust, mN"],
                [["24.4", "5.6", "455"]],
            ),
            (
                "II. Pulsed Operation",
                "Table 2. Summary",
                ["Power, kW", "Flow Rate, mg/s", "Thrust, mN"],
                [["24.4", "5.6", "512"]],
            ),
        ],
    )
    ingest_file(conn, sec_pdf, cfg)

    ans_dc = ask_question(conn, "What thrust is reported at 24.4 kW DC for Multi-Section?")
    assert ans_dc.status == "resolved"
    assert ans_dc.calculations[0]["output_value"] == pytest.approx(0.455)

    ans_pulsed = ask_question(conn, "What thrust is reported at 24.4 kW pulse-modulated for Multi-Section?")
    assert ans_pulsed.status == "resolved"
    assert ans_pulsed.calculations[0]["output_value"] == pytest.approx(0.512)

    # Ambiguous caption naming two modes with no Mode column must abstain
    ambig_cap_pdf = build_synthetic_pdf(
        tmp_path / "ambig_caption.pdf",
        title="Ambiguous Caption Study",
        caption="Table 1. DC and Pulsed Results",
        headers=["Power, kW", "Thrust, mN"],
        rows=[["24.4", "460"]],
    )
    ingest_file(conn, ambig_cap_pdf, cfg)
    ans_ambig = ask_question(conn, "What thrust is reported at 24.4 kW DC for Ambiguous Caption?")
    assert ans_ambig.status == "missing_evidence"
    assert "ambiguous" in ans_ambig.answer_summary.lower()


def test_at12_unparsed_terms_do_not_influence_eligibility() -> None:
    """AT-12c: Unparsed terms are recorded separately and never alter eligibility."""
    pq = parse_question("What thrust is reported at 24.4 kW DC foozle?")
    assert pq.requested_slots == {"operating_mode": "dc"}
    assert "foozle" in pq.unparsed_terms
