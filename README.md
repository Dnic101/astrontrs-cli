# AstroNTRS

**Offline-first scientific literature ingestion, table extraction, dimensional unit verification, and traceable evidence lookup.**

## Architecture

![AstroNTRS Offline Pipeline Architecture](docs/architecture.png)

## Purpose

AstroNTRS allows aerospace propulsion researchers to ingest local public PDF and UTF-8 Markdown/text technical reports, extract tables and passages with exact page/section/cell locators, normalize physical quantities to SI units using `pint`, search deterministically via SQLite FTS5, and reproduce numerical answers and consistency checks completely offline on a CPU.

## Supported Inputs & Storage Boundary

- **Supported inputs:** Local PDF (`.pdf`) and UTF-8 text/Markdown (`.md`, `.txt`) files.
- **Runtime isolation:** Live SQLite databases (`astrontrs.sqlite3`) and immutable raw byte blobs (`blobs/<sha256>.bin`) are stored outside any synced folder (defaulting to `~/Library/Application Support/AstroNTRS/data` on macOS, or configurable via `ASTRONTRS_DATA_DIR` / `--data-dir`).
- **Page indexing convention:** `pdf_page_index` is always 1-based (`1..N`). Printed page labels (such as report footer page numbers) are stored separately as `printed_page_label`.

## Installation (Isolated Non-Editable Snapshot)

```sh
APP_DIR="$HOME/Library/Application Support/AstroNTRS"
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install -r requirements.lock
"$APP_DIR/venv/bin/pip" wheel --no-build-isolation --no-deps --wheel-dir "$APP_DIR/dist" .
"$APP_DIR/venv/bin/pip" install --force-reinstall --no-deps "$APP_DIR"/dist/astrontrs-*.whl
```

## Offline CLI Usage & Worked Example

All CLI commands execute under an in-process outbound network guard (`enforce_offline_network`).

```sh
# 1. Ingest a local NASA technical report
astrontrs ingest "./tests/fixtures/hipep_20040139476.pdf"

# 2. Search the deterministic FTS5 lexical index
astrontrs search "DC HiPEP thruster performance"

# 3. Query a reported operating point (returns published value, SI conversion, and consistency check)
astrontrs ask "What thrust is reported at 24.4 kW for DC HiPEP?"

# 4. Query an unreported operating point (abstains without interpolating)
astrontrs ask "What thrust is reported at 27.0 kW for DC HiPEP?"

# 5. Inspect any document, revision, table, row, cell, quantity, or result ID
astrontrs inspect <evidence-id>

# 6. Export a persisted result in JSON or Markdown
astrontrs export <result-id> --format json

# 7. Run self-contained offline verification checks
astrontrs verify
```

### Custom Tools

- `Custom Tools/check_hipep_reference.py`: Compares automated extraction and `24.4 kW` calculation against the visually verified NASA HiPEP Table I reference (`tests/fixtures/hipep_table1_reference.json`).
- `Custom Tools/benchmark_offline.py`: Measures ingest, search, lookup, deterministic index rebuild, and export timings offline.

## Known Limitations (Stage A)

1. **No OCR for scanned pages:** Pages with zero extractable text (e.g., PDF pages 17, 19, 20 of `hipep_20040139476.pdf`) are flagged `no_extractable_text` rather than OCR-processed.
2. **Table-centric lookup:** `ask` resolves queries against extracted tables; free-prose-only numerical claims without tabular structure require `search` and `inspect`.
3. **No accreditation or export-control guarantee:** Offline operation is tested, but this software does not establish export-control compliance, security accreditation, or suitability for restricted data.
4. **Cloud sync boundary:** Local execution is verified on local filesystem storage; cloud-synced folder state is outside local verification.

## License

MIT License. See [LICENSE](LICENSE).
