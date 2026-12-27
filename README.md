# AstroNTRS

[![CI](https://github.com/Dnic101/astrontrs-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/Dnic101/astrontrs-cli/actions/workflows/ci.yml)

**Offline-first, citation-grounded literature retrieval and dimensional verification for aerospace engineering.**

## Why Offline, Citation-Grounded Retrieval Matters

Standard LLM and RAG workflows routinely hallucinate numbers, silently interpolate between table rows, mix up units (mN vs N, kW vs W), or drop page and table provenance. In aerospace propulsion and systems engineering, an unverified number or silent interpolation is worse than no answer at all.

AstroNTRS runs completely offline on a CPU. It ingests local PDF and Markdown/text technical reports, extracts tables and passages with exact page/table/row/cell locators, normalizes physical quantities to SI units using `pint`, indexes text deterministically in SQLite FTS5, runs physics consistency checks, and **explicitly abstains** rather than interpolating when an operating point is not reported.

## Live Demo (NASA HiPEP Ion Thruster Report)

![AstroNTRS Live CLI Demo](docs/demo.gif)

### Exact Reproducible CLI Output

Captured directly from a fresh install against the bundled public NASA technical report (`tests/fixtures/hipep_20040139476.pdf`):

```text
$ astrontrs ingest ./tests/fixtures/hipep_20040139476.pdf
Ingest created: doc=doc_eaafefcc186c067d rev=rev_c3d6db2fa9049b43 (v1) sha256=c3d6db2fa9049b43ee0464058d813aa4c6990450239c94dfbd987754e5f684c1 status=warnings pages=20 tables=2 passages=37 captions=1 rejections=0
  warning: PDF page 17: Page contains no extractable text (blank or scanned image).
  warning: PDF page 19: Page contains no extractable text (blank or scanned image).
  warning: PDF page 20: Page contains no extractable text (blank or scanned image).
  security_flag: pdf_open_action_present

$ astrontrs ask "What thrust is reported at 24.4 kW for DC HiPEP?"
[res_d7915390b38099ed] status=resolved
460 mN (0.46 N) reported in 'The High Power Electric Propulsion (HiPEP) Ion Thruster' [PDF page 12, printed p. 8, Table I. DC HiPEP Thruster Performance, row 3, rev rev_c3d6db2fa9049b43]. Internal consistency check F=2*eta*P/(g0*Isp) = 0.4573 N.
  calc unit_conversion_v1: 0.46 N (inputs=['qty_cel_tbl_ext_rev_c3d6db2fa9049b43_v1_p12_0_r3_c3'])
  calc ideal_ion_thrust_consistency_v1: 0.4573 N (inputs=['qty_cel_tbl_ext_rev_c3d6db2fa9049b43_v1_p12_0_r3_c0', 'qty_cel_tbl_ext_rev_c3d6db2fa9049b43_v1_p12_0_r3_c2', 'qty_cel_tbl_ext_rev_c3d6db2fa9049b43_v1_p12_0_r3_c4'])

$ astrontrs ask "What thrust is reported at 27.0 kW for DC HiPEP?"
[res_933ee377b180a757] status=missing_evidence
No evidence found satisfying numeric condition(s) (27.0 kW). Refusing to interpolate or invent an unreported operating point. Reported operating points in eligible table(s): 9.7 kW, 15.9 kW, 20.2 kW, 24.4 kW, 29.6 kW, 34.6 kW, 39.3 kW.
```

## Architecture

![AstroNTRS Offline Pipeline Architecture](docs/architecture.png)

## Installation (Linux, macOS, Windows)

Requires Python 3.11+ (tested on Python 3.12 and 3.13).

### Linux / macOS
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock
pip install --no-deps .
```

### Windows (PowerShell)
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.lock
pip install --no-deps .
```

### Storage Boundary & Configuration
- **Supported inputs:** Local PDF (`.pdf`) and UTF-8 text/Markdown (`.md`, `.txt`) files.
- **Runtime isolation:** Live SQLite databases (`astrontrs.sqlite3`) and immutable raw byte blobs (`blobs/<sha256>.bin`) are stored outside any synced folder (configurable via `ASTRONTRS_DATA_DIR` or `--data-dir`).
- **Page indexing convention:** `pdf_page_index` is always 1-based (`1..N`). Printed page labels (such as report footer page numbers) are stored separately as `printed_page_label`.

## CLI Commands & Verification Tools

All CLI commands execute under an in-process outbound network guard (`enforce_offline_network`).

```bash
# Ingest a local technical report
astrontrs ingest "./tests/fixtures/hipep_20040139476.pdf"

# Search the deterministic FTS5 lexical index
astrontrs search "DC HiPEP thruster performance"

# Query a reported operating point (returns published value, SI conversion, and consistency check)
astrontrs ask "What thrust is reported at 24.4 kW for DC HiPEP?"

# Query an unreported operating point (abstains without interpolating)
astrontrs ask "What thrust is reported at 27.0 kW for DC HiPEP?"

# Inspect any document, revision, table, row, cell, quantity, or result ID
astrontrs inspect <evidence-id>

# Export a persisted result in JSON or Markdown
astrontrs export <result-id> --format json

# Run self-contained offline verification checks
astrontrs verify
```

### Verification Tools (`tools/`)

- `tools/check_hipep_reference.py`: Compares automated extraction and `24.4 kW` calculation against the visually verified NASA HiPEP Table I reference (`tests/fixtures/hipep_table1_reference.json`).
- `tools/benchmark_offline.py`: Measures ingest, search, lookup, deterministic index rebuild, and export timings offline.

## Known Limitations

1. **No OCR for scanned pages:** Pages with zero extractable text (e.g., PDF pages 17, 19, 20 of `hipep_20040139476.pdf`) are flagged `no_extractable_text` rather than OCR-processed.
2. **Table-centric lookup:** `ask` resolves queries against extracted tables; free-prose-only numerical claims without tabular structure require `search` and `inspect`.
3. **No accreditation or export-control guarantee:** Offline operation is tested, but this software does not establish export-control compliance, security accreditation, or suitability for restricted data.
4. **Cloud sync boundary:** Local execution is verified on local filesystem storage; cloud-synced folder state is outside local verification.

## License

MIT License. See [LICENSE](LICENSE).
