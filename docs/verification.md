# AstroNTRS Verification Report (v0.1.2)

**Verification Date:** 2026-12-15  
**Software Version:** `0.1.2`  
**Environment:** macOS, Python `3.12.12`, SQLite `3.50.4` (FTS5), `/usr/bin/sandbox-exec`, non-editable wheel installed in `~/Library/Application Support/AstroNTRS/venv_v012`  
**Preserved Baselines:** `v0.1.0` (`docs/version_manifest_v0.1.0.json`); `v0.1.1` (`docs/version_manifest_v0.1.1.json`, `~/Library/Application Support/AstroNTRS/snapshots/v0.1.1`, manifest sha256 `80666acb45f749e6851e04c15bf00547111dbdeb3feda05243e1b0f484d70f47`, git tag `v0.1.1`).

## Root Cause Analysis: Wrong-Mode Defect in v0.1.1

Although GATEA-R1 introduced named-condition matching, wrong-mode rows still slipped through on unseen multi-mode reports for four compounding structural reasons:

1. **Untyped token-bag extraction (`extract.py`):** `_build_table_from_grid` stored `row_conditions` only as raw header-to-cell strings without typed slot identities (`operating_mode`, `propellant`, `thruster`, etc.) or provenance scopes (`row`, `table`, `section`, `document`).
2. **Permissive token-union eligibility (`query.py`):** `_check_named_conditions_for_row` combined row tokens, caption, section heading, column headers, and (filtered) document title into a single `eligible_union` bag. Any query token matching a header or caption word passed, even when the row's own `Mode` cell held a different mode (for example, `CW` or `DC` passing a `pulsed` query when `"pulsed"` appeared in the document title or table caption).
3. **Brittle sibling-discriminator subtraction (`_collect_sibling_discriminators`):** The heuristic only subtracted rival tokens found in *other* tables of the same revision. When only one table existed, or when a rival mode word appeared in the table's own caption or header without a sibling table using that token, subtraction did nothing and wrong-mode rows passed eligibility.
4. **Stopword loss of slot context (`parse_question`):** Words such as `mode`, `propellant`, and `thruster` were discarded in `FRAMING_STOPWORDS` instead of binding the adjacent qualifier to its typed slot, losing both slot identity and unrecognized-qualifier enforcement.

**v0.1.2 Remediation:** Deleted the token-union path and `_collect_sibling_discriminators` entirely; added `src/astrontrs/conditions.py` (`ALIAS_REGISTRY_VERSION = "1.0.0"`) to extract typed, scope-tagged condition slots (`row > table > section > fallback document`) and enforce strict slot-by-slot eligibility before any ranking.

## Acceptance Test Traceability Table

| ID | Requirement | Test File & Function | Execution Command | Result | Evidence / Observed Outcome |
|---|---|---|---|---|---|
| AT-01 | Deduplicate identical bytes across renames; track modified revision separately | `tests/test_acceptance_at01_to_at09.py::test_at01_dedup_rename_and_modified_revision` | `python -m pytest -v tests -k test_at01` | **pass** | Renamed identical PDF deduplicated; modified PDF created rev 2 separately searchable by `revision_id`. |
| AT-02 | Preserve blank vs zero, skip repeated headers, handle shuffled columns & differing operating conditions | `tests/test_acceptance_at01_to_at09.py::test_at02_blank_zero_repeated_header_shuffled_cols_and_conditions` | `python -m pytest -v tests -k test_at02` | **pass** | Explicit `0` kept as `0.0`, blank kept `NULL`, repeated header skipped, `DC` vs `Microwave` resolved and unqualified query returned `ambiguous`. |
| AT-02a | Every extracted mode and condition preserves its exact source association | `tests/test_gate_r1.py::test_at02a_source_association_for_modes_and_conditions` | `python -m pytest -v tests -k test_at02a` | **pass** | Multi-table dual-mode PDF kept distinct `table_id`, `caption`, `pdf_page_index`, and cell `row_conditions`; `DC` table rejected `Pulsed` queries. |
| AT-03 | Exact unit round-trip (`460 mN <-> N`) and reject incompatible conversion (`mN -> kW`) | `tests/test_acceptance_at01_to_at09.py::test_at03_unit_roundtrip_and_incompatible_rejection` | `python -m pytest -v tests -k test_at03` | **pass** | `460 mN -> 0.46 N -> 460 mN` exact decimal scaling; `mN -> kW` raised `IncompatibleUnitError`. |
| AT-04 | Safely handle corrupt PDF, no-text page, and embedded command instruction without executing | `tests/test_acceptance_at01_to_at09.py::test_at04_corrupt_pdf_empty_page_and_prompt_injection` | `python -m pytest -v tests -k test_at04` | **pass** | Corrupt PDF flagged `corrupt_pdf`; empty page flagged `no_extractable_text`; injection text flagged inertly. |
| AT-04b | Real PDF with embedded instruction text AND active content (JavaScript/OpenAction, EmbeddedFiles) is flagged and inert | `tests/test_gate_r1.py::test_at04b_real_pdf_with_active_content_and_embedded_instructions` | `python -m pytest -v tests -k test_at04b` | **pass** | Real PDF flagged `/OpenAction`, `/JavaScript`, `/EmbeddedFiles`, and instruction patterns; dropper/marker untouched; valid table resolved (`0.46 N`). |
| AT-05 | Abstain on missing operating point; expose both citations on contradictory revisions | `tests/test_acceptance_at01_to_at09.py::test_at05_missing_operating_point_and_contradictory_revisions` | `python -m pytest -v tests -k test_at05` | **pass** | `27.0 kW` abstained without interpolation; contradictory revisions returned `conflict` citing both `revision_id`s. |
| AT-06 | Offline CLI execution with verified positive-control monitor | `tests/test_acceptance_at01_to_at09.py::test_at06_offline_network_enforcement_and_cli_log` | `python -m pytest -v tests -k test_at06` | **pass** | `sitecustomize` monitor caught deliberate raw socket attempt first; CLI suite logged `0` outbound attempts; in-process guard blocked `socket.connect`. |
| AT-06b | Monitor positive controls, guard-disabled mutation check, and macOS `sandbox-exec` OS-level run | `tests/test_gate_r1.py::test_at06b_offline_monitor_mutation_negative_controls_and_os_sandbox` | `python -m pytest -v tests -k test_at06b` | **pass** | TCP/UDP blocked in-process; mutation check failed when guard disabled; `sandbox-exec (deny network*)` blocked `curl` and raw sockets while CLI suite passed. |
| AT-07 | Delete disposable index/DB, rebuild from fixtures, and verify identical ranked IDs & values | `tests/test_acceptance_at01_to_at09.py::test_at07_deterministic_index_rebuild` | `python -m pytest -v tests -k test_at07` | **pass** | Index rebuild and full DB wipe + re-ingest produced identical `evidence_id`s, `result_id`, `evidence`, and `calculations`. |
| AT-08 | Extract NASA NTRS 20040139476 Table I across 7 rows x 5 cols and match visual reference | `tests/test_acceptance_at01_to_at09.py::test_at08_nasa_hipep_table1_public_reference` | `python -m pytest -v tests -k test_at08` | **pass** | All 7 rows x 5 columns matched visual reference (`c3d6db2fa9049b43ee0464058d813aa4c6990450239c94dfbd987754e5f684c1`, 602,567 bytes, PDF p. 12, printed p. 8). |
| AT-09 | Second document with altered values & row order; clarify ambiguous queries | `tests/test_acceptance_at01_to_at09.py::test_at09_second_document_reordered_rows_and_ambiguous_query` | `python -m pytest -v tests -k test_at09` | **pass** | Beta document resolved `0.51 N`; unqualified `24.4 kW` returned `ambiguous` with labeled alternatives. |
| AT-10 | Named-condition mandatory eligibility across HiPEP-only and synthetic matrices | `tests/test_gate_r1.py::test_at10_named_conditions_hipep_only_and_matrix`, `test_at10_source_mode_unknown_abstains_when_mode_requested` | `python -m pytest -v tests -k test_at10` | **pass** | All unsupported conditions (`NSTAR`, `microwave`, `pulsed`, `pulse-modulated`, `Xylophone-9`, `50% duty cycle`, wrong flow rate, `24.41 kW`, unknown mode) abstained naming the condition. |
| AT-11 | Unseen table layouts (unruled, partially ruled, multi-line headers, units row, cell units, cross-page continuation) and loud diagnostics | `tests/test_gate_r2.py::test_at11_*` | `python -m pytest -v tests -k test_at11` | **pass** | Unruled (`text_column_clustering`), horizontal-rule/booktabs (`lines_plus_text` / clustering), multi-line headers, units row, cell units, cross-page continuation (per-cell pages 1 and 2), and loud `UNPARSED_TABLE_CAPTION` failure all verified. |
| AT-12 | Typed condition slots (`row > table > section > doc`), synonyms, negations, unknown qualifiers, and rival-word isolation | `tests/test_gate_r2.py::test_at12_*` | `python -m pytest -v tests -k test_at12` | **pass** | Rival mode words in title/caption never made wrong-mode rows eligible; `direct current`, `pulse-modulated`, `Xe` matched; negated/missing/unknown qualifiers abstained naming slot & value; rebuild/export deterministic; token-union mutation killed. |
| R4 Limits | Enforce file size cap, page cap truncation, and blank-cell abstention | `tests/test_gate_r1.py::test_r4_limits_file_size_page_cap_and_blank_cell_abstention` | `python -m pytest -v tests -k test_r4` | **pass** | Oversize file rejected; 6-page PDF truncated to 3 pages with warning; blank target cell returned `missing_evidence`. |

## In-Process vs. OS-Level Offline Enforcement

- **In-process guard (`enforce_offline_network`):** Best-effort Python monkeypatch over `socket`, `urllib.request`, and `http.client`. It cannot constrain external subprocesses (such as `curl`) or C extensions bypassing Python's `socket` module.
- **OS-level enforced control (`sandbox-exec`):** The full 25-test `pytest` suite and `astrontrs verify` (plus CLI subcommands in `AT-06b`) run and pass under `sandbox-exec -p '(version 1)(allow default)(deny network*)'`, blocking outbound sockets across Python and child processes at the macOS kernel level.

## Reproduction Commands

```sh
VENV12="$HOME/Library/Application Support/AstroNTRS/venv_v012"
PYTHONDONTWRITEBYTECODE=1 "$VENV12/bin/python" -m pytest -v tests
PYTHONDONTWRITEBYTECODE=1 sandbox-exec -p '(version 1)(allow default)(deny network*)' "$VENV12/bin/python" -m pytest -v tests
PYTHONDONTWRITEBYTECODE=1 sandbox-exec -p '(version 1)(allow default)(deny network*)' "$VENV12/bin/astrontrs" verify
PYTHONDONTWRITEBYTECODE=1 "$VENV12/bin/python" "Custom Tools/check_hipep_reference.py" --json
```

## Open Defects & Known Limitations

See `KNOWN_LIMITATIONS.md` for full details:
1. In-process network guard is best-effort; OS-level `sandbox-exec (deny network*)` is the enforced offline control.
2. No OCR for scanned/image-only pages (`no_extractable_text` flagged on HiPEP PDF pages 17, 19, 20).
3. `ask` is table-centric; free-prose claims use `search` + `inspect`.
4. Unruled column clustering requires `>= 8.5` pt column gutters and non-numeric headers (unless continuing a cross-page table), failing loudly with `table_extraction_incomplete` when ambiguous.
5. `v0.1.2` verification results are reproducible offline via `pytest` and `Custom Tools/check_hipep_reference.py`.
