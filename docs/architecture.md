# AstroNTRS Architecture (Stage A)

## Overview

AstroNTRS is an offline-first, deterministic research assistant for aerospace propulsion literature. It runs locally on a CPU using Python, `pdfplumber`, `pypdf`, `pint`, and SQLite FTS5 without network access, embeddings, GPUs, or cloud models.

## Directory & Storage Separation

- **Synced Master Repository (`AstroNTRS Master Repo/`)**: Source code (`src/astrontrs/`), CLI wrappers (`Custom Tools/`), tests & fixtures (`tests/`), configuration template (`config.example.toml`), lockfile (`requirements.lock`), and documentation (`docs/`).
- **Local Runtime Data Directory (outside synced Drive tree)**: Defaults to `platformdirs.user_data_dir("AstroNTRS")` (`~/Library/Application Support/AstroNTRS/data` on macOS) or `ASTRONTRS_DATA_DIR` / `--data-dir`. Holds:
  - `astrontrs.sqlite3`: Relational evidence graph + FTS5 lexical index.
  - `blobs/<sha256>.bin`: Immutable copies of ingested raw document bytes for deterministic index rebuilds.

## Data Contract & Lineage

Every claim follows a strict immutable lineage:

`document` -> `revision` -> `extraction_run` -> (`passage` | `table` -> `table_cell`) -> `quantity` -> `result`

- **Document Identity vs. Revision vs. Import History**:
  - `document_id` tracks the logical report (by `--doc-id`, extracted report number, or canonical title/filename).
  - `revision_id` (`rev_<sha256[:16]>`) is content-addressed by the SHA-256 of the raw file bytes. Importing identical bytes under any filename deduplicates to the existing `revision_id` while appending an `import_history` record. Changing any byte produces a new `revision_id`.
- **Page Indexing Convention**:
  - `pdf_page_index` is always a **1-based PDF page index** (`1..N`).
  - `printed_page_label` is stored separately (e.g., `"8"` on PDF page 12 of `NASA/TM-2004-213194`) and never conflated with `pdf_page_index`.
- **Immutability & Extraction Versioning**:
  - Raw source bytes are never modified.
  - Re-extraction creates a new `extraction_run` version (`v1`, `v2`, ...) while preserving earlier extractions and citations.
- **Quantity Representation**:
  - Stores exact `raw_text`, `raw_value`, `raw_unit`, `normalized_value` (SI), `normalized_unit` (SI), `dimension`, `inferred_unit` + `inferred_unit_basis` (when a header omits a unit and report context establishes it), `uncertainty_text` (`NULL` = unknown), `operating_conditions_json`, and `provenance_json` (supports multi-label provenance such as `["published", "measured"]`).
  - Blank cells (`""`, `"-"`, `"N/A"`, `"TBD"`) remain `raw_value = NULL` (`unknown`), never `0`.

## Module Boundaries (`src/astrontrs/`)

| Module | Responsibility |
|---|---|
| `config.py` | Runtime data paths, safety limits, offline network guard, software version metadata. |
| `db.py` | SQLite connection management, relational schema, FTS5 table setup, index wipe/rebuild helpers. |
| `ingest.py` | Byte hashing (SHA-256), blob archiving, PDF/UTF-8 validation, untrusted-input bounds, active-content/injection scanning. |
| `extract.py` | PDF (`pdfplumber` + `pypdf`) and UTF-8 Markdown/text extraction: pages, printed page labels, sections, ruled/text tables, cell bounding boxes, blank/zero distinction, empty/garbled page flags. |
| `units.py` | `pint`-backed dimensional registry, unit parsing, SI normalization, strict dimensional mismatch rejection, exact scaling vs. consistency formula helpers. |
| `index.py` | Deterministic FTS5 lexical indexing and query ranking (`bm25` + `evidence_id` tie-break), document/revision filtering, index rebuild from immutable DB or blob store. |
| `evidence.py` | Entity inspection (`inspect <id>`), provenance formatting, and cross-revision/cross-document lookup. |
| `query.py` | General table-lookup QA: parses parameter + operating condition + document keywords, converts operating conditions to SI, detects missing operating points (abstention without interpolation), conflicting revisions, and ambiguous multi-document matches, and computes optional physics consistency checks. |
| `export.py` | Deterministic Markdown and JSON export with query, evidence locators, formulas (`formula_id`, `version`, `input_ids`, `assumptions`, `rounding_policy`), source SHA-256 hashes, and package versions. |
| `verify.py` | Self-contained offline verification suite for `astrontrs verify`. |
| `cli.py` | `astrontrs` command-line interface (`ingest`, `search`, `ask`, `inspect`, `export`, `verify`, `rebuild-index`). |

## Key Design Decisions & Alternatives

1. **Permissive PDF stack (`pdfplumber` + `pypdf`) over PyMuPDF**: Avoids AGPL-3.0 licensing constraints while retaining bounding-box table extraction (`pdfplumber`) and structural PDF action/catalog inspection (`pypdf`).
2. **SQLite FTS5 with custom `tokenchars '._-/'`**: Enables exact matching on scientific tokens (`24.4`, `mg/s`, `NASA/TM-2004-213194`) in a single zero-dependency embedded database with deterministic ordering.
3. **Header-driven column semantics**: Table columns are mapped dynamically from each table's own parsed headers and unit tags rather than fixed column indices, accommodating shuffled columns, repeated headers, and multi-line headers.
4. **Explicit consistency calculation separation**: Published measurements (`["published", "measured"]`) are never overwritten by derived checks (`["calculated"]`); when `Power`, `Efficiency`, and `Specific Impulse` co-occur on a matched row, `F = 2 * eta * P / (g0 * Isp)` is reported side-by-side with explicit shared-measurement caveats.
