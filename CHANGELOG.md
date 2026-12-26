# Changelog

## [0.1.2] - 2026-12-15

### Fixed
- **R1 (General unseen-layout table extraction & loud diagnostics):** Added a 3-stage PDF table detection ladder (`lines` -> `lines_plus_text` -> `text_column_clustering` on `extract_words()`), multi-line header band merging, separate units-row parsing, cell-level unit parsing, cross-page table continuation with per-cell page provenance (`pdf_page_index`, `printed_page_label`), caption anchoring, and per-page extraction diagnostics (`diagnostics_json`). Unbound `Table N` captions or rejected table candidates now fail loudly with `status = "partial"`, `ingest_status = "table_extraction_incomplete"`, CLI warnings, and abstention diagnostics.
- **R2 (Typed named conditions & strict eligibility):** Replaced `v0.1.1`'s untyped token-union condition filter and `_collect_sibling_discriminators` heuristic with `src/astrontrs/conditions.py` (`ALIAS_REGISTRY_VERSION = "1.0.0"`), storing typed, scope-tagged condition slots (`operating_mode`, `propellant`, `thruster`, `power`, `flow_rate`, `throttle_point`, `duty_cycle`) with strict precedence (`row > table > section > fallback document`). Added explicit handling for synonyms (`direct current`, `Xe`, `pulse-modulated`), negated conditions (`not`, `non-`, `without`), unrecognized qualifiers, and separate `unparsed_terms` reporting.
- **R3 (Generic regression suite):** Added `tests/test_gate_r2.py` (`AT-11`, `AT-12`) and `tests/fixtures/gate_r2_generator.py` while keeping all `v0.1.1` test files byte-identical.
- **R5 (Hygiene & documentation):** Added `KNOWN_LIMITATIONS.md`, updated `docs/verification.md` with `AT-11`/`AT-12`, documented the wrong-mode root cause and OS vs. in-process offline enforcement, bumped version to `0.1.2`, and built a non-editable wheel into `venv_v012`.

## [0.1.1] - 2026-12-15 (GATEA-R1)

### Fixed
- **R1 (Named condition enforcement):** Replaced prose-bag scoring with mandatory eligibility filtering against document title, table caption, section heading, table headers, and row operating conditions before ranking; unmatched named conditions return `missing_evidence` naming the unsupported condition(s). Added comma-formatted numeric parsing (`24,400 W`), tightened numeric tolerance (`rel_tol=1e-6`), and carried `named_conditions`/`unmatched_conditions` and `table_metadata` through storage and export (`AT-02a`, `AT-10`).
- **R2 (Offline enforcement & OS sandbox):** Strengthened `enforce_offline_network` to block UDP `sendto`/`sendmsg` and `http.client` connections; added monitor positive control, guard-disabled mutation check, and macOS `sandbox-exec` `(deny network*)` CLI verification (`AT-06`, `AT-06b`).
- **R3 (Real active PDF injection test):** Expanded `scan_pdf_active_content` to inspect `/EmbeddedFiles`, `/AcroForm`, page `/AA`, and annotation `/JavaScript`/`/Launch`/`/URI` actions; added real active PDF test (`AT-04b`).
- **R4 (Limits coverage):** Added explicit tests for `max_file_bytes`, `max_pages` truncation, active-content flags, and blank-cell abstention.
- **R5 (Hygiene):** Installed `astrontrs` into the isolated venv from a non-editable wheel snapshot, corrected `source_manifest.json` HiPEP byte count (`602567`), corrected SQLite version (`3.50.4`), preserved `v0.1.0` snapshot (`docs/version_manifest_v0.1.0.json`), and recorded open limitations truthfully in `docs/verification.md`.

## [0.1.0] - 2026-12-14 (Stage A)

### Added
- Ground-up Python package `astrontrs` under `src/astrontrs/` with isolated local storage outside synced Drive trees.
- SHA-256 content-addressed ingestion (`ingest.py`) with document/revision/import-history separation and immutable raw blob storage.
- Bounded untrusted-input PDF/UTF-8 extraction (`extract.py`) tracking 1-based `pdf_page_index`, separate `printed_page_label`, section labels, table bounding boxes, blank-vs-zero fidelity, repeated header skipping, empty/garbled page flags, and active PDF/instruction pattern scanning.
- `pint`-backed dimensional unit engine (`units.py`) with exact decimal scaling, explicit dimensional mismatch rejection, and context-based unit inference with recorded basis.
- Deterministic SQLite FTS5 lexical index (`index.py`) with custom technical tokenization (`._-/`) and rebuild support (`rebuild-index`).
- General table-lookup QA (`query.py`) with SI condition matching, missing-point abstention (no interpolation), cross-revision conflict reporting, multi-document/multi-condition ambiguity reporting, and optional `F = 2*eta*P/(g0*Isp)` internal consistency checks.
- Reproducible JSON/Markdown export (`export.py`), lineage inspection (`evidence.py`), CLI (`cli.py`), self-check (`verify.py`), and `Custom Tools/` verification wrappers.
- Acceptance test suite covering AT-01 through AT-09 against synthetic fixtures and public NASA NTRS 20040139476.

### Open Limitations
- Scanned image-only pages are flagged (`no_extractable_text`) without OCR.
- `ask` answers against structured tables; prose-only lookups use `search` + `inspect`.
- Git is intentionally not initialized in the synced Google Drive directory; file integrity is recorded in `docs/version_manifest.json`.
