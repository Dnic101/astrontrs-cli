"""Unit tests for header parsing, provenance, SI conversion, and export contracts."""

from __future__ import annotations

import json

import pytest

from astrontrs.export import export_result
from astrontrs.ingest import ingest_file
from astrontrs.query import ask_question
from astrontrs.units import parse_cell_quantity, parse_header


def test_header_parsing_variants() -> None:
    h1 = parse_header("Flow Rate,\nmg/s")
    assert h1.parameter_name == "flow_rate"
    assert h1.printed_unit == "mg/s"

    h2 = parse_header("Thrust (mN)")
    assert h2.parameter_name == "thrust"
    assert h2.printed_unit == "mN"

    h3 = parse_header("Specific\nImpulse")
    assert h3.parameter_name == "specific_impulse"
    assert h3.printed_unit is None


def test_blank_and_uncertainty_parsing() -> None:
    hdr = parse_header("Thrust, mN")
    blank_q = parse_cell_quantity("   ", hdr)
    assert blank_q.is_blank is True
    assert blank_q.raw_value is None

    dash_q = parse_cell_quantity("\u2014", hdr)
    assert dash_q.is_blank is True
    assert dash_q.raw_value is None

    unc_q = parse_cell_quantity("460 ± 5", hdr)
    assert unc_q.is_blank is False
    assert unc_q.raw_value == pytest.approx(460.0)
    assert unc_q.uncertainty_text == "±5"
    assert unc_q.normalized_value == pytest.approx(0.46)
    assert unc_q.normalized_unit == "N"


def test_si_query_unit_conversion_and_export(isolated_env, tmp_path) -> None:
    cfg, conn = isolated_env
    md = tmp_path / "si_test.md"
    md.write_text(
        "# Xenon Ion Engine\n\n"
        "Nominal specific impulse is 8000 s.\n\n"
        "| Power, kW | Flow Rate, mg/s | Efficiency | Thrust, mN | Specific Impulse |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| 24.4 | 5.6 | 0.76 | 460 | 8270 |\n",
        encoding="utf-8",
    )
    ingest_file(conn, md, cfg)

    # Ask using W instead of kW to verify SI condition matching
    ans = ask_question(conn, "What thrust is reported at 24400 W for Xenon Ion Engine?", target_unit="mN")
    assert ans.status == "resolved"
    assert ans.calculations[0]["output_exact_decimal"] == "460"
    assert ans.calculations[0]["output_unit"] == "mN"

    exported_json = json.loads(export_result(conn, ans.result_id, fmt="json"))
    assert exported_json["export_schema_version"] == "1.0"
    assert len(exported_json["source_revisions"]) == 1
    assert "Pint" in exported_json["software_versions"]
