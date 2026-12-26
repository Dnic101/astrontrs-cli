"""Typed-slot table lookup QA with mandatory condition eligibility, abstention, and conflict detection."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from astrontrs.conditions import (
    ALIAS_REGISTRY_VERSION,
    OPERATING_MODE_ALIASES,
    PROPELLANT_ALIASES,
    canonicalize_slot_value,
    find_mode_aliases_in_text,
    find_propellant_aliases_in_text,
)
from astrontrs.config import PAGE_INDEX_CONVENTION, STANDARD_GRAVITY_M_S2
from astrontrs.units import (
    PARAMETER_SYNONYMS,
    convert_value,
    get_dimension_str,
    is_valid_unit,
    normalize_unit_token,
    resolve_si_unit,
    round_sig_figs,
)

# Ordinary English / query-framing words that never trigger false abstention.
ORDINARY_QUERY_WORDS = {
    "what", "which", "who", "where", "when", "why", "how", "much", "many",
    "is", "are", "was", "were", "be", "been", "being", "do", "does", "did",
    "can", "could", "would", "will", "should", "may", "might",
    "the", "a", "an", "for", "at", "in", "on", "of", "to", "with", "and",
    "or", "by", "from", "under", "into", "as", "than", "about", "during",
    "while", "if", "that", "this", "these", "those", "it", "its",
    "you", "me", "us", "please", "look", "up", "tell", "give", "show", "find",
    "list", "get", "return", "report", "reports", "reported", "state", "states",
    "stated", "produce", "produces", "produced", "deliver", "delivers", "delivered",
    "operate", "operated", "operating", "run", "running", "using", "use",
    "table", "row", "rows", "column", "columns", "figure", "document", "paper",
    "value", "values", "data", "output", "performance", "si", "unit", "units",
    "convert", "converted", "equivalent", "exact", "between", "same", "only",
    "operation", "regime", "condition", "conditions", "level", "levels",
    "thruster", "engine", "device", "system", "mode", "modes", "propellant",
    "ion", "hall", "electric", "propulsion",
    "point", "points", "throttle", "duty", "cycle",
}

CONDITION_PAIR_RE = re.compile(
    r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?(?:[eE][+-]?\d+)?|[+-]?\.\d+(?:[eE][+-]?\d+)?)"
    r"\s*([A-Za-zµμ%°/^*²³0-9_-]+)"
)
NEGATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:not|without|excluding|except)\s+([a-z0-9][a-z0-9-]{1,30}(?:\s+[a-z0-9][a-z0-9-]{1,20})?)", re.IGNORECASE),
    re.compile(r"\bnon-([a-z0-9][a-z0-9-]{1,30})\b", re.IGNORECASE),
)
QUALIFIER_AFTER_PREP_RE = re.compile(
    r"\b(?:for|on|using|in)\s+(?:the\s+|a\s+|an\s+)?([A-Za-z0-9][A-Za-z0-9_-]*(?:\s+[A-Za-z0-9][A-Za-z0-9_-]*){0,3})",
    re.IGNORECASE,
)
QUALIFIER_BEFORE_SLOT_RE = re.compile(
    r"\b([A-Za-z0-9][A-Za-z0-9_-]*)\s+(mode|thruster|engine|device|propellant|point)\b",
    re.IGNORECASE,
)
QUALIFIER_AFTER_SLOT_RE = re.compile(
    r"\b(mode|thruster|engine|device|propellant|throttle\s+point|point)\s+(?:is\s+|=\s*)?([A-Za-z0-9][A-Za-z0-9_-]*)\b",
    re.IGNORECASE,
)
TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@dataclass(frozen=True)
class NumericCondition:
    """Parsed numeric operating condition with SI normalization."""

    raw_text: str
    value: float
    unit: str
    si_value: float
    si_unit: str
    dimension: str
    parameter_hint: str | None = None


@dataclass(frozen=True)
class ParsedQuestion:
    """Structured typed-slot representation of a scientific lookup question."""

    raw_query: str
    target_parameter: str | None
    conditions: list[NumericCondition]
    requested_slots: dict[str, str]
    requested_slot_raw: dict[str, str]
    negated_conditions: list[dict[str, str]]
    unknown_qualifiers: list[dict[str, str]]
    unparsed_terms: list[str]
    duty_cycle_requested: bool = False


@dataclass
class QueryOutcome:
    """Structured answer returned by ask() and persisted in results."""

    result_id: str
    query_text: str
    status: str  # resolved | missing_evidence | conflict | ambiguous
    answer_summary: str
    primary_quantity_id: str | None
    evidence: list[dict[str, Any]] = field(default_factory=list)
    calculations: list[dict[str, Any]] = field(default_factory=list)
    alternatives: list[dict[str, Any]] = field(default_factory=list)
    available_operating_points: list[str] = field(default_factory=list)
    requested_slots: dict[str, str] = field(default_factory=dict)
    numeric_conditions: list[dict[str, Any]] = field(default_factory=list)
    negated_conditions: list[dict[str, str]] = field(default_factory=list)
    unparsed_terms: list[str] = field(default_factory=list)
    unmatched_conditions: list[str] = field(default_factory=list)
    unmatched_slot_details: list[str] = field(default_factory=list)
    unparsed_tables: list[dict[str, Any]] = field(default_factory=list)


def _match_parameter_hint(snippet: str) -> str | None:
    low = re.sub(r"[^a-z0-9\s]+", " ", snippet.lower())
    low = re.sub(r"\s+", " ", low).strip()
    for phrase in sorted(PARAMETER_SYNONYMS.keys(), key=len, reverse=True):
        if len(phrase) <= 2:
            if re.search(rf"\b{re.escape(phrase)}\b", low):
                return PARAMETER_SYNONYMS[phrase]
        elif re.search(rf"\b{re.escape(phrase)}\b", low):
            return PARAMETER_SYNONYMS[phrase]
    return None


def _slot_key_from_noun(noun: str) -> str:
    low = noun.lower().strip()
    if low == "mode":
        return "operating_mode"
    if low == "propellant":
        return "propellant"
    if low in {"thruster", "engine", "device"}:
        return "thruster"
    if low in {"point", "throttle point"}:
        return "throttle_point"
    return low


def parse_question(query: str) -> ParsedQuestion:
    """Parse a natural-language question into typed condition slots, numeric conditions, negations, and qualifiers."""
    conditions: list[NumericCondition] = []
    consumed_spans: list[tuple[int, int]] = []

    for m in CONDITION_PAIR_RE.finditer(query):
        num_str, unit_raw = m.group(1), m.group(2)
        unit_clean = unit_raw.rstrip(".,;:?!)")
        if is_valid_unit(unit_clean):
            norm_u = normalize_unit_token(unit_clean)
            assert norm_u is not None
            dim = get_dimension_str(norm_u)
            si_u = resolve_si_unit(norm_u)
            num_val = float(num_str.replace(",", ""))
            conv = convert_value(num_val, norm_u, si_u)

            param_hint = None
            if dim == "dimensionless":
                post_words = re.findall(r"[a-z0-9]+", query[m.end() : min(len(query), m.end() + 25)].lower())[:3]
                pre_words = re.findall(r"[a-z0-9]+", query[max(0, m.start() - 25) : m.start()].lower())[-3:]
                adj = " ".join(post_words) + " " + " ".join(pre_words)
                if "duty cycle" in adj:
                    param_hint = "duty_cycle"
                else:
                    param_hint = _match_parameter_hint(" ".join(post_words)) or _match_parameter_hint(" ".join(pre_words))

            conditions.append(
                NumericCondition(
                    raw_text=f"{num_str} {unit_clean}",
                    value=num_val,
                    unit=norm_u,
                    si_value=conv.output_value,
                    si_unit=si_u,
                    dimension=dim,
                    parameter_hint=param_hint,
                )
            )
            consumed_spans.append((m.start(), m.end()))

    residual_parts: list[str] = []
    last = 0
    for s, e in consumed_spans:
        residual_parts.append(query[last:s])
        last = e
    residual_parts.append(query[last:])
    residual_text = " ".join(residual_parts)
    residual_clean = re.sub(r"\s+", " ", residual_text).strip()

    # 1. Negated conditions (abstain / clarify rather than silently ignoring)
    negated_conditions: list[dict[str, str]] = []
    for pat in NEGATION_PATTERNS:
        for nm in pat.finditer(residual_clean):
            raw_neg = nm.group(0).strip()
            target_neg = nm.group(1).strip()
            modes = find_mode_aliases_in_text(target_neg)
            props = find_propellant_aliases_in_text(target_neg)
            if modes:
                negated_conditions.append({"slot": "operating_mode", "raw": raw_neg, "canonical": modes[0][0]})
            elif props:
                negated_conditions.append({"slot": "propellant", "raw": raw_neg, "canonical": props[0][0]})
            else:
                negated_conditions.append({"slot": "qualifier", "raw": raw_neg, "canonical": target_neg.lower()})

    # 2. Target parameter detection
    low_res = re.sub(r"[^a-z0-9\s-]+", " ", residual_clean.lower())
    low_res = re.sub(r"\s+", " ", low_res).strip()
    low_res_spaces = low_res.replace("-", " ")

    target_param: str | None = None
    matched_param_phrase = ""
    for phrase in sorted(PARAMETER_SYNONYMS.keys(), key=len, reverse=True):
        if len(phrase) <= 2:
            if re.search(rf"\b{re.escape(phrase)}\b", low_res_spaces):
                target_param = PARAMETER_SYNONYMS[phrase]
                matched_param_phrase = phrase
                break
        elif re.search(rf"\b{re.escape(phrase)}\b", low_res_spaces):
            target_param = PARAMETER_SYNONYMS[phrase]
            matched_param_phrase = phrase
            break

    param_words = set(matched_param_phrase.split()) if matched_param_phrase else set()

    # 3. Typed slot extraction via versioned alias registry
    requested_slots: dict[str, str] = {}
    requested_slot_raw: dict[str, str] = {}
    matched_alias_tokens: set[str] = set()

    if "duty cycle" in low_res_spaces:
        duty_cycle_requested = True
        matched_alias_tokens.update({"duty", "cycle"})
    else:
        duty_cycle_requested = False

    mode_hits = find_mode_aliases_in_text(residual_clean)
    if len(mode_hits) == 1:
        requested_slots["operating_mode"] = mode_hits[0][0]
        requested_slot_raw["operating_mode"] = mode_hits[0][1].lower()
        matched_alias_tokens.update(TOKEN_RE.findall(mode_hits[0][1].lower()))
    elif len(mode_hits) > 1:
        requested_slots["operating_mode"] = "|".join(m[0] for m in mode_hits)
        requested_slot_raw["operating_mode"] = "|".join(m[1].lower() for m in mode_hits)
        for _, raw_m in mode_hits:
            matched_alias_tokens.update(TOKEN_RE.findall(raw_m.lower()))

    prop_hits = find_propellant_aliases_in_text(residual_clean)
    if len(prop_hits) == 1:
        requested_slots["propellant"] = prop_hits[0][0]
        requested_slot_raw["propellant"] = prop_hits[0][1].lower()
        matched_alias_tokens.update(TOKEN_RE.findall(prop_hits[0][1].lower()))
    elif len(prop_hits) > 1:
        requested_slots["propellant"] = "|".join(p[0] for p in prop_hits)
        requested_slot_raw["propellant"] = "|".join(p[1].lower() for p in prop_hits)
        for _, raw_p in prop_hits:
            matched_alias_tokens.update(TOKEN_RE.findall(raw_p.lower()))

    # 4. Qualifier-position checks (for/on/using/in + slot nouns mode/thruster/propellant/point)
    unknown_qualifiers: list[dict[str, str]] = []
    qualifier_tokens: set[str] = set()

    for qm in QUALIFIER_BEFORE_SLOT_RE.finditer(residual_clean):
        cand_val = qm.group(1).strip()
        noun = qm.group(2).strip()
        low_val = cand_val.lower()
        if low_val in ORDINARY_QUERY_WORDS or low_val in param_words:
            continue
        slot_k = _slot_key_from_noun(noun)
        qualifier_tokens.update(TOKEN_RE.findall(low_val))
        if slot_k == "operating_mode":
            if low_val not in OPERATING_MODE_ALIASES and slot_k not in requested_slots:
                unknown_qualifiers.append({"slot": slot_k, "value": low_val, "raw": qm.group(0)})
        elif slot_k == "propellant":
            if low_val not in PROPELLANT_ALIASES and slot_k not in requested_slots:
                unknown_qualifiers.append({"slot": slot_k, "value": low_val, "raw": qm.group(0)})
        elif slot_k == "thruster":
            if low_val not in matched_alias_tokens:
                requested_slots["thruster"] = low_val
        elif slot_k == "throttle_point":
            requested_slots["throttle_point"] = low_val

    for qm in QUALIFIER_AFTER_SLOT_RE.finditer(residual_clean):
        noun = qm.group(1).strip()
        cand_val = qm.group(2).strip()
        low_val = cand_val.lower()
        if low_val in ORDINARY_QUERY_WORDS or low_val in param_words:
            continue
        slot_k = _slot_key_from_noun(noun)
        qualifier_tokens.update(TOKEN_RE.findall(low_val))
        if slot_k == "throttle_point":
            requested_slots["throttle_point"] = low_val
        elif slot_k == "operating_mode" and low_val not in OPERATING_MODE_ALIASES and slot_k not in requested_slots:
            unknown_qualifiers.append({"slot": slot_k, "value": low_val, "raw": qm.group(0)})
        elif slot_k == "propellant" and low_val not in PROPELLANT_ALIASES and slot_k not in requested_slots:
            unknown_qualifiers.append({"slot": slot_k, "value": low_val, "raw": qm.group(0)})
        elif slot_k == "thruster" and low_val not in matched_alias_tokens:
            requested_slots["thruster"] = low_val

    for pm in QUALIFIER_AFTER_PREP_RE.finditer(residual_clean):
        phrase = pm.group(1).strip()
        # Keep only non-ordinary, non-parameter, non-alias tokens as thruster/entity qualifier
        # Stop at natural clause boundaries like "what", "when", "does", "with", etc.
        kept: list[str] = []
        for raw_w in phrase.split():
            tok = raw_w.strip(",.;:?!)(").lower()
            if not tok:
                continue
            if tok in ORDINARY_QUERY_WORDS or tok in param_words:
                if kept:
                    break
                continue
            if tok in matched_alias_tokens:
                continue
            kept.append(tok)
            qualifier_tokens.add(tok)
        if kept and "thruster" not in requested_slots:
            # Check if preceded by "on"/"using" with propellant intent vs "for" thruster
            prep_word = pm.group(0).split()[0].lower()
            cand_str = " ".join(kept)
            if prep_word in {"on", "using"} and not any(ch.isdigit() for ch in cand_str) and len(kept) == 1:
                # Could be an unknown propellant or thruster; record qualifier check
                if cand_str not in PROPELLANT_ALIASES and cand_str not in OPERATING_MODE_ALIASES:
                    unknown_qualifiers.append({"slot": "propellant_or_thruster", "value": cand_str, "raw": pm.group(0)})
            else:
                requested_slots["thruster"] = cand_str

    # 5. Any remaining unparsed words (reported in output, never used for eligibility or ranking!)
    accounted = set(ORDINARY_QUERY_WORDS) | param_words | matched_alias_tokens | qualifier_tokens
    if "thruster" in requested_slots:
        accounted.update(TOKEN_RE.findall(requested_slots["thruster"]))
    for neg in negated_conditions:
        accounted.update(TOKEN_RE.findall(neg["raw"].lower()))

    unparsed_terms: list[str] = []
    for tok in TOKEN_RE.findall(low_res):
        if tok in accounted:
            continue
        if len(tok) < 2 and not tok.isdigit():
            continue
        if tok not in unparsed_terms:
            unparsed_terms.append(tok)

    return ParsedQuestion(
        raw_query=query,
        target_parameter=target_param,
        conditions=conditions,
        requested_slots=requested_slots,
        requested_slot_raw=requested_slot_raw,
        negated_conditions=negated_conditions,
        unknown_qualifiers=unknown_qualifiers,
        unparsed_terms=unparsed_terms,
        duty_cycle_requested=duty_cycle_requested,
    )


def _deterministic_result_id(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"res_{digest}"


def _fetch_row_bundle(conn: sqlite3.Connection, table_id: str, row_index: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.cell_id, c.table_id, c.extraction_id, c.revision_id, c.document_id,
               COALESCE(c.pdf_page_index, t.pdf_page_index) AS cell_pdf_page_index,
               COALESCE(c.printed_page_label, t.printed_page_label) AS cell_printed_page_label,
               c.row_index, c.col_index, c.raw_header, c.normalized_header,
               c.raw_text, c.is_blank, c.bbox_json, c.row_conditions_json,
               c.typed_conditions_json,
               q.quantity_id, q.parameter_name, q.raw_value, q.raw_unit,
               q.inferred_unit, q.inferred_unit_basis, q.normalized_value,
               q.normalized_unit, q.dimension, q.uncertainty_text, q.provenance_json,
               t.section_label, t.caption, t.table_metadata_json,
               r.revision_number, r.content_sha256, r.title AS document_title
        FROM table_cells c
        JOIN extracted_tables t ON t.table_id = c.table_id
        JOIN revisions r ON r.revision_id = c.revision_id
        LEFT JOIN quantities q ON q.source_id = c.cell_id AND q.source_kind = 'table_cell'
        WHERE c.table_id = ? AND c.row_index = ?
        ORDER BY c.col_index ASC
        """,
        (table_id, row_index),
    ).fetchall()
    bundle: list[dict[str, Any]] = []
    for r in rows:
        bundle.append(
            {
                "document_id": r["document_id"],
                "document_title": r["document_title"],
                "revision_id": r["revision_id"],
                "revision_number": int(r["revision_number"]),
                "content_sha256": r["content_sha256"],
                "extraction_id": r["extraction_id"],
                "pdf_page_index": int(r["cell_pdf_page_index"]),
                "printed_page_label": r["cell_printed_page_label"],
                "page_index_convention": PAGE_INDEX_CONVENTION,
                "section_label": r["section_label"],
                "caption": r["caption"],
                "table_metadata": json.loads(r["table_metadata_json"]) if r["table_metadata_json"] else {},
                "table_id": r["table_id"],
                "row_index": int(r["row_index"]),
                "col_index": int(r["col_index"]),
                "cell_id": r["cell_id"],
                "quantity_id": r["quantity_id"],
                "parameter_name": r["parameter_name"] or r["normalized_header"],
                "raw_header": r["raw_header"],
                "raw_text": r["raw_text"],
                "is_blank": bool(r["is_blank"]),
                "bbox": json.loads(r["bbox_json"]) if r["bbox_json"] else None,
                "operating_conditions": json.loads(r["row_conditions_json"]),
                "typed_conditions": json.loads(r["typed_conditions_json"]) if r["typed_conditions_json"] else {},
                "raw_value": r["raw_value"],
                "raw_unit": r["raw_unit"],
                "inferred_unit": r["inferred_unit"],
                "inferred_unit_basis": r["inferred_unit_basis"],
                "normalized_value": r["normalized_value"],
                "normalized_unit": r["normalized_unit"],
                "dimension": r["dimension"],
                "uncertainty_text": r["uncertainty_text"],
                "provenance": json.loads(r["provenance_json"]) if r["provenance_json"] else [],
            }
        )
    return bundle


def _check_row_typed_eligibility(
    parsed: ParsedQuestion,
    bundle: list[dict[str, Any]],
) -> tuple[bool, list[str], list[str]]:
    """Enforce ALL typed condition slots and numeric conditions against a row's resolved typed conditions.

    Returns (eligible, unmatched_tokens, unmatched_slot_details).
    """
    if not bundle:
        return False, ["empty_row"], ["empty_row"]

    typed = bundle[0].get("typed_conditions", {})
    unmatched_tokens: list[str] = []
    unmatched_details: list[str] = []

    if parsed.duty_cycle_requested and "duty_cycle" not in typed:
        unmatched_tokens.extend(["duty", "cycle", "duty_cycle"])
        unmatched_details.append("duty_cycle: absent from source")

    for slot, req_val in parsed.requested_slots.items():
        raw_req = parsed.requested_slot_raw.get(slot, req_val)
        if slot not in typed:
            unmatched_tokens.append(req_val)
            if raw_req != req_val:
                unmatched_tokens.append(raw_req)
            unmatched_details.append(f"{slot}='{raw_req}' (source unknown)")
            continue
        src_entry = typed[slot]
        if src_entry.get("ambiguous"):
            unmatched_tokens.append(req_val)
            if raw_req != req_val:
                unmatched_tokens.append(raw_req)
            unmatched_details.append(f"{slot}='{raw_req}' (source ambiguous: '{src_entry.get('raw_text')}')")
            continue
        src_canon = str(src_entry.get("canonical_value", "")).lower()

        if slot in {"operating_mode", "propellant", "throttle_point"}:
            if "|" in req_val:
                unmatched_tokens.append(req_val)
                if raw_req != req_val:
                    unmatched_tokens.append(raw_req)
                unmatched_details.append(f"{slot}='{raw_req}' (conflicting values in query)")
            elif src_canon != canonicalize_slot_value(slot, req_val):
                unmatched_tokens.append(req_val)
                if raw_req != req_val:
                    unmatched_tokens.append(raw_req)
                unmatched_details.append(
                    f"{slot}='{raw_req}' (source has '{src_entry.get('raw_text')}' at scope={src_entry.get('scope')})"
                )
        elif slot == "thruster":
            req_tokens = TOKEN_RE.findall(req_val.lower())
            src_tokens = set(TOKEN_RE.findall(src_canon)) | set(
                TOKEN_RE.findall(str(src_entry.get("raw_text", "")).lower())
            )
            missing_toks = [t for t in req_tokens if t not in src_tokens]
            if not req_tokens or missing_toks:
                unmatched_tokens.append(req_val)
                for mt in missing_toks:
                    if mt not in unmatched_tokens:
                        unmatched_tokens.append(mt)
                unmatched_details.append(
                    f"thruster='{req_val}' (source has '{src_entry.get('raw_text')}' at scope={src_entry.get('scope')})"
                )

    for cond in parsed.conditions:
        cond_matched = False
        for cell in bundle:
            if cell.get("normalized_value") is None:
                continue
            if cond.parameter_hint is not None and cell.get("parameter_name") != cond.parameter_hint:
                continue
            if cell.get("dimension") == cond.dimension:
                nv = float(cell["normalized_value"])
                if math.isclose(nv, cond.si_value, rel_tol=1e-6, abs_tol=1e-12):
                    cond_matched = True
                    break
        if not cond_matched:
            unmatched_tokens.append(cond.raw_text)
            unmatched_details.append(cond.raw_text)

    return len(unmatched_details) == 0, unmatched_tokens, unmatched_details


def _collect_unparsed_table_diagnostics(
    conn: sqlite3.Connection,
    document_id: str | None = None,
    revision_id: str | None = None,
) -> list[dict[str, Any]]:
    sql = """
        SELECT r.document_id, r.revision_id, r.title, r.ingest_status, e.diagnostics_json
        FROM revisions r
        JOIN extraction_runs e ON e.revision_id = r.revision_id AND e.is_active = 1
        WHERE 1=1
    """
    params: list[object] = []
    if document_id is not None:
        sql += " AND r.document_id = ?"
        params.append(document_id)
    if revision_id is not None:
        sql += " AND r.revision_id = ?"
        params.append(revision_id)

    notes: list[dict[str, Any]] = []
    for r in conn.execute(sql, params).fetchall():
        diag = json.loads(r["diagnostics_json"]) if r["diagnostics_json"] else {}
        if r["ingest_status"] == "table_extraction_incomplete" or diag.get("table_extraction_incomplete"):
            notes.append(
                {
                    "document_id": r["document_id"],
                    "revision_id": r["revision_id"],
                    "title": r["title"],
                    "ingest_status": r["ingest_status"],
                    "unparsed_captions": diag.get("unparsed_captions", []),
                    "total_rejections": diag.get("total_rejections", 0),
                }
            )
    return notes


def _build_calculations(
    target_cell: dict[str, Any],
    row_bundle: list[dict[str, Any]],
    requested_unit: str | None = None,
) -> list[dict[str, Any]]:
    calcs: list[dict[str, Any]] = []
    raw_val = target_cell.get("raw_value")
    eff_unit = target_cell.get("raw_unit") or target_cell.get("inferred_unit")

    if raw_val is not None and eff_unit is not None:
        target_u = requested_unit or target_cell.get("normalized_unit") or eff_unit
        conv = convert_value(float(raw_val), eff_unit, target_u)
        calcs.append(
            {
                "formula_id": "unit_conversion_v1",
                "formula_version": "1.0.0",
                "expression": f"y = x * ({conv.scale_factor})",
                "input_ids": [target_cell["quantity_id"]],
                "inputs": [
                    {
                        "quantity_id": target_cell["quantity_id"],
                        "parameter": target_cell["parameter_name"],
                        "raw_value": raw_val,
                        "unit": eff_unit,
                    }
                ],
                "output_value": conv.output_value,
                "output_unit": conv.output_unit,
                "output_exact_decimal": conv.exact_decimal_str,
                "assumptions": (
                    [target_cell["inferred_unit_basis"]]
                    if target_cell.get("inferred_unit_basis")
                    else ["Unit explicitly stated in table header or cell."]
                ),
                "rounding_policy": "exact_decimal_scaling",
                "provenance": ["calculated", "unit_conversion"],
            }
        )

    if target_cell.get("parameter_name") == "thrust":
        by_param = {c["parameter_name"]: c for c in row_bundle if c.get("normalized_value") is not None}
        if {"power", "efficiency", "specific_impulse"}.issubset(by_param.keys()):
            p_cell = by_param["power"]
            eta_cell = by_param["efficiency"]
            isp_cell = by_param["specific_impulse"]
            if (
                p_cell.get("normalized_unit") == "W"
                and eta_cell.get("normalized_unit") == "dimensionless"
                and isp_cell.get("normalized_unit") == "s"
                and float(isp_cell["normalized_value"]) > 0.0
            ):
                p_w = float(p_cell["normalized_value"])
                eta = float(eta_cell["normalized_value"])
                isp_s = float(isp_cell["normalized_value"])
                f_calc = (2.0 * eta * p_w) / (STANDARD_GRAVITY_M_S2 * isp_s)
                f_rounded = round_sig_figs(f_calc, 4)
                assumptions = [
                    f"Standard gravity g0 = {STANDARD_GRAVITY_M_S2} m/s^2",
                    "Internal consistency check only: inputs may derive from shared test measurements and do not constitute independent experimental validation.",
                ]
                if isp_cell.get("inferred_unit_basis"):
                    assumptions.append(f"Specific impulse unit basis: {isp_cell['inferred_unit_basis']}")
                calcs.append(
                    {
                        "formula_id": "ideal_ion_thrust_consistency_v1",
                        "formula_version": "1.0.0",
                        "expression": "F = (2 * eta * P) / (g0 * Isp)",
                        "input_ids": [p_cell["quantity_id"], eta_cell["quantity_id"], isp_cell["quantity_id"]],
                        "inputs": [
                            {"quantity_id": p_cell["quantity_id"], "parameter": "power", "value": p_w, "unit": "W"},
                            {"quantity_id": eta_cell["quantity_id"], "parameter": "efficiency", "value": eta, "unit": "dimensionless"},
                            {"quantity_id": isp_cell["quantity_id"], "parameter": "specific_impulse", "value": isp_s, "unit": "s"},
                        ],
                        "output_value": f_rounded,
                        "output_value_unrounded": f_calc,
                        "output_unit": "N",
                        "assumptions": assumptions,
                        "rounding_policy": "half_even_4_sig_figs",
                        "provenance": ["calculated", "consistency_check"],
                    }
                )
    return calcs


def _persist_result(conn: sqlite3.Connection, outcome: QueryOutcome) -> QueryOutcome:
    payload = {
        "result_id": outcome.result_id,
        "query_text": outcome.query_text,
        "status": outcome.status,
        "answer_summary": outcome.answer_summary,
        "primary_quantity_id": outcome.primary_quantity_id,
        "alias_registry_version": ALIAS_REGISTRY_VERSION,
        "evidence": outcome.evidence,
        "calculations": outcome.calculations,
        "alternatives": outcome.alternatives,
        "available_operating_points": outcome.available_operating_points,
        "requested_slots": outcome.requested_slots,
        "numeric_conditions": outcome.numeric_conditions,
        "negated_conditions": outcome.negated_conditions,
        "unparsed_terms": outcome.unparsed_terms,
        "unmatched_conditions": outcome.unmatched_conditions,
        "unmatched_slot_details": outcome.unmatched_slot_details,
        "unparsed_tables": outcome.unparsed_tables,
    }
    evidence_ids = [e["cell_id"] for e in outcome.evidence if "cell_id" in e]
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        INSERT OR REPLACE INTO results (
            result_id, query_text, status, answer_summary, primary_quantity_id,
            evidence_ids_json, calculations_json, payload_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            outcome.result_id,
            outcome.query_text,
            outcome.status,
            outcome.answer_summary,
            outcome.primary_quantity_id,
            json.dumps(evidence_ids),
            json.dumps(outcome.calculations),
            json.dumps(payload),
            now,
        ),
    )
    conn.commit()
    return outcome


def ask_question(
    conn: sqlite3.Connection,
    query: str,
    document_id: str | None = None,
    revision_id: str | None = None,
    target_unit: str | None = None,
) -> QueryOutcome:
    """Resolve a scientific lookup question deterministically with strict typed-slot eligibility."""
    parsed = parse_question(query)
    num_conds_meta = [
        {
            "raw_text": c.raw_text,
            "si_value": c.si_value,
            "si_unit": c.si_unit,
            "dimension": c.dimension,
            "parameter_hint": c.parameter_hint,
        }
        for c in parsed.conditions
    ]
    unparsed_table_notes = _collect_unparsed_table_diagnostics(conn, document_id, revision_id)

    def _abstain(
        reason_text: str,
        unmatched: list[str],
        details: list[str] | None = None,
        available: list[str] | None = None,
    ) -> QueryOutcome:
        full_summary = reason_text
        if unparsed_table_notes:
            caps = [
                f"{n['title']} ({n['ingest_status']}: {len(n['unparsed_captions'])} unparsed caption(s), "
                f"{n['total_rejections']} rejection(s))"
                for n in unparsed_table_notes
            ]
            full_summary += f" Extraction incomplete diagnostics: {'; '.join(caps)}."
        base_payload = {
            "query": query,
            "status": "missing_evidence",
            "unmatched_conditions": unmatched,
            "unmatched_slot_details": details or unmatched,
            "requested_slots": parsed.requested_slots,
            "available": available or [],
            "unparsed_tables": unparsed_table_notes,
        }
        return _persist_result(
            conn,
            QueryOutcome(
                result_id=_deterministic_result_id(base_payload),
                query_text=query,
                status="missing_evidence",
                answer_summary=full_summary,
                primary_quantity_id=None,
                available_operating_points=available or [],
                requested_slots=parsed.requested_slots,
                numeric_conditions=num_conds_meta,
                negated_conditions=parsed.negated_conditions,
                unparsed_terms=parsed.unparsed_terms,
                unmatched_conditions=unmatched,
                unmatched_slot_details=details or unmatched,
                unparsed_tables=unparsed_table_notes,
            ),
        )

    # 1. Negated conditions and unrecognized qualifier-position terms always abstain explicitly
    if parsed.negated_conditions:
        neg_toks = [n["canonical"] for n in parsed.negated_conditions]
        negs = [f"{n['slot']}:'{n['raw']}'" for n in parsed.negated_conditions]
        return _abstain(
            f"Negated condition(s) cannot be safely assumed or resolved automatically ({', '.join(negs)}). "
            "Specify the positive operating condition explicitly.",
            unmatched=neg_toks,
            details=negs,
        )

    if parsed.unknown_qualifiers:
        unk_toks = [q["value"] for q in parsed.unknown_qualifiers]
        unks = [f"{q['slot']}='{q['value']}'" for q in parsed.unknown_qualifiers]
        return _abstain(
            f"Unrecognized qualifier condition(s): {', '.join(unks)}. Abstaining without guessing.",
            unmatched=unk_toks,
            details=unks,
        )

    sql = """
        SELECT t.table_id, t.document_id, t.revision_id, t.extraction_id,
               t.pdf_page_index, t.printed_page_label, t.section_label, t.caption,
               t.headers_json, r.revision_number, r.content_sha256, r.title AS document_title
        FROM extracted_tables t
        JOIN revisions r ON r.revision_id = t.revision_id
        JOIN extraction_runs e ON e.extraction_id = t.extraction_id
        WHERE e.is_active = 1
    """
    params: list[object] = []
    if document_id is not None:
        sql += " AND t.document_id = ?"
        params.append(document_id)
    if revision_id is not None:
        sql += " AND t.revision_id = ?"
        params.append(revision_id)
    sql += " ORDER BY t.table_id ASC"

    tables = conn.execute(sql, params).fetchall()

    # 2. Enforce typed eligibility on every row BEFORE any ranking or target selection
    eligible_rows: list[tuple[sqlite3.Row, int, list[dict[str, Any]], dict[str, Any] | None]] = []
    available_points: list[str] = []
    unmatched_slot_tokens: list[str] = []
    unmatched_slot_details: list[str] = []
    unmatched_num_tokens: list[str] = []

    for tbl in tables:
        headers = json.loads(tbl["headers_json"])
        col_params = {h["parameter_name"] for h in headers}
        if parsed.target_parameter and parsed.target_parameter not in col_params:
            continue

        row_indices = [
            int(r["row_index"])
            for r in conn.execute(
                "SELECT DISTINCT row_index FROM table_cells WHERE table_id = ? ORDER BY row_index ASC",
                (tbl["table_id"],),
            ).fetchall()
        ]
        for r_idx in row_indices:
            bundle = _fetch_row_bundle(conn, tbl["table_id"], r_idx)
            ok, unm_toks, unm_dets = _check_row_typed_eligibility(parsed, bundle)
            if ok:
                target_cell = (
                    next((c for c in bundle if c["parameter_name"] == parsed.target_parameter), None)
                    if parsed.target_parameter
                    else None
                )
                eligible_rows.append((tbl, r_idx, bundle, target_cell))
            else:
                named_only = ParsedQuestion(
                    raw_query=parsed.raw_query,
                    target_parameter=parsed.target_parameter,
                    conditions=[],
                    requested_slots=parsed.requested_slots,
                    requested_slot_raw=parsed.requested_slot_raw,
                    negated_conditions=[],
                    unknown_qualifiers=[],
                    unparsed_terms=[],
                    duty_cycle_requested=parsed.duty_cycle_requested,
                )
                ok_slots_only, _, _ = _check_row_typed_eligibility(named_only, bundle)
                if ok_slots_only and parsed.conditions:
                    cond0 = parsed.conditions[0]
                    for cell in bundle:
                        if cell.get("dimension") == cond0.dimension and cell.get("raw_text"):
                            u = cell.get("raw_unit") or cell.get("inferred_unit") or ""
                            pt = f"{cell['raw_text']} {u}".strip()
                            if pt not in available_points:
                                available_points.append(pt)
                    for ut in unm_toks:
                        if ut not in unmatched_num_tokens:
                            unmatched_num_tokens.append(ut)
                else:
                    for ut in unm_toks:
                        if ut not in unmatched_slot_tokens:
                            unmatched_slot_tokens.append(ut)
                    for ud in unm_dets:
                        if ud not in unmatched_slot_details:
                            unmatched_slot_details.append(ud)

    if not eligible_rows:
        if unmatched_num_tokens and available_points:
            pts_msg = ", ".join(available_points)
            return _abstain(
                f"No evidence found satisfying numeric condition(s) ({', '.join(unmatched_num_tokens)}). "
                f"Refusing to interpolate or invent an unreported operating point. "
                f"Reported operating points in eligible table(s): {pts_msg}.",
                unmatched=unmatched_num_tokens,
                details=unmatched_num_tokens,
                available=available_points,
            )
        all_unmatched_toks = unmatched_slot_tokens or unmatched_num_tokens or (
            list(parsed.requested_slots.values())
            + [c.raw_text for c in parsed.conditions]
            + ([parsed.target_parameter] if parsed.target_parameter else [])
        )
        all_details = unmatched_slot_details or unmatched_num_tokens or all_unmatched_toks
        return _abstain(
            f"No eligible evidence satisfies requested condition(s): {', '.join(all_details)}.",
            unmatched=all_unmatched_toks,
            details=all_details,
            available=available_points,
        )

    if not parsed.target_parameter:
        base_payload = {
            "query": query,
            "status": "ambiguous",
            "reason": "no_target_parameter",
            "requested_slots": parsed.requested_slots,
        }
        return _persist_result(
            conn,
            QueryOutcome(
                result_id=_deterministic_result_id(base_payload),
                query_text=query,
                status="ambiguous",
                answer_summary=(
                    "Unable to identify the requested physical parameter (e.g., thrust, power, flow rate, "
                    "efficiency, or specific impulse). Please clarify the target parameter."
                ),
                primary_quantity_id=None,
                requested_slots=parsed.requested_slots,
                numeric_conditions=num_conds_meta,
                negated_conditions=parsed.negated_conditions,
                unparsed_terms=parsed.unparsed_terms,
                unparsed_tables=unparsed_table_notes,
            ),
        )

    distinct_docs = {t["document_id"] for t, _, _, _ in eligible_rows}
    distinct_revs = {t["revision_id"] for t, _, _, _ in eligible_rows}

    if len(eligible_rows) > 1:
        alternatives: list[dict[str, Any]] = []
        all_evidence: list[dict[str, Any]] = []
        distinct_values: set[tuple[Any, Any]] = set()
        for tbl, r_idx, bundle, tcell in eligible_rows:
            assert tcell is not None
            distinct_values.add((tcell["raw_value"], tcell["raw_unit"] or tcell["inferred_unit"]))
            all_evidence.append(tcell)
            alternatives.append(
                {
                    "document_id": tbl["document_id"],
                    "document_title": tbl["document_title"],
                    "revision_id": tbl["revision_id"],
                    "revision_number": int(tbl["revision_number"]),
                    "content_sha256": tbl["content_sha256"],
                    "pdf_page_index": tcell["pdf_page_index"],
                    "printed_page_label": tcell["printed_page_label"],
                    "table_id": tbl["table_id"],
                    "caption": tbl["caption"],
                    "row_index": r_idx,
                    "cell_id": tcell["cell_id"],
                    "quantity_id": tcell["quantity_id"],
                    "raw_text": tcell["raw_text"],
                    "raw_value": tcell["raw_value"],
                    "raw_unit": tcell["raw_unit"],
                    "normalized_value": tcell["normalized_value"],
                    "normalized_unit": tcell["normalized_unit"],
                    "operating_conditions": tcell["operating_conditions"],
                    "typed_conditions": tcell["typed_conditions"],
                }
            )

        if len(distinct_docs) == 1 and len(distinct_revs) > 1:
            status = "conflict" if len(distinct_values) > 1 else "ambiguous"
            summary = (
                f"Conflicting values found across {len(distinct_revs)} revisions of '{eligible_rows[0][0]['document_title']}': "
                + "; ".join(
                    f"rev {a['revision_number']} ({a['revision_id']}, sha256={a['content_sha256'][:12]}): "
                    f"{a['raw_text']} {a['raw_unit'] or ''}".strip()
                    for a in alternatives
                )
            )
        else:
            status = "ambiguous"
            summary = (
                f"Multiple matching rows/documents found ({len(alternatives)} candidates). "
                "Specify a document, revision, or distinguishing operating condition: "
                + "; ".join(
                    f"[{a['document_title']} | {a['revision_id']} | p.{a['pdf_page_index']} | row {a['row_index']}]: "
                    f"{a['raw_text']} {a['raw_unit'] or ''} (conditions={a['operating_conditions']})"
                    for a in alternatives
                )
            )

        base_payload = {"query": query, "status": status, "alternatives": alternatives}
        return _persist_result(
            conn,
            QueryOutcome(
                result_id=_deterministic_result_id(base_payload),
                query_text=query,
                status=status,
                answer_summary=summary,
                primary_quantity_id=None,
                evidence=all_evidence,
                alternatives=alternatives,
                requested_slots=parsed.requested_slots,
                numeric_conditions=num_conds_meta,
                negated_conditions=parsed.negated_conditions,
                unparsed_terms=parsed.unparsed_terms,
                unparsed_tables=unparsed_table_notes,
            ),
        )

    tbl, r_idx, bundle, target_cell = eligible_rows[0]
    assert target_cell is not None
    if target_cell["is_blank"] or target_cell["raw_value"] is None:
        base_payload = {"query": query, "status": "missing_evidence", "cell_id": target_cell["cell_id"]}
        return _persist_result(
            conn,
            QueryOutcome(
                result_id=_deterministic_result_id(base_payload),
                query_text=query,
                status="missing_evidence",
                answer_summary=(
                    f"Matched row {r_idx} in {tbl['caption'] or tbl['table_id']} "
                    f"(PDF p. {target_cell['pdf_page_index']}), but the '{target_cell['raw_header']}' cell is blank/unknown "
                    f"(raw_text={target_cell['raw_text']!r}) and is never treated as zero."
                ),
                primary_quantity_id=target_cell["quantity_id"],
                evidence=bundle,
                requested_slots=parsed.requested_slots,
                numeric_conditions=num_conds_meta,
                negated_conditions=parsed.negated_conditions,
                unparsed_terms=parsed.unparsed_terms,
                unmatched_conditions=[f"blank_cell:{target_cell['parameter_name']}"],
                unparsed_tables=unparsed_table_notes,
            ),
        )

    calcs = _build_calculations(target_cell, bundle, requested_unit=target_unit)
    unit_disp = target_cell["raw_unit"] or target_cell["inferred_unit"] or ""
    si_disp = (
        f"{calcs[0]['output_exact_decimal']} {calcs[0]['output_unit']}"
        if calcs
        else f"{target_cell['normalized_value']} {target_cell['normalized_unit'] or ''}"
    )
    loc_parts = [f"PDF page {target_cell['pdf_page_index']}"]
    if target_cell["printed_page_label"]:
        loc_parts.append(f"printed p. {target_cell['printed_page_label']}")
    if tbl["caption"]:
        loc_parts.append(tbl["caption"])

    summary = (
        f"{target_cell['raw_text']} {unit_disp}".strip()
        + f" ({si_disp.strip()}) reported in '{tbl['document_title']}' "
        + f"[{', '.join(loc_parts)}, row {r_idx}, rev {tbl['revision_id']}]."
    )
    if len(calcs) > 1 and calcs[1]["formula_id"] == "ideal_ion_thrust_consistency_v1":
        summary += f" Internal consistency check F=2*eta*P/(g0*Isp) = {calcs[1]['output_value']} {calcs[1]['output_unit']}."

    base_payload = {
        "query": query,
        "status": "resolved",
        "primary_quantity_id": target_cell["quantity_id"],
        "evidence": bundle,
        "calculations": calcs,
    }
    return _persist_result(
        conn,
        QueryOutcome(
            result_id=_deterministic_result_id(base_payload),
            query_text=query,
            status="resolved",
            answer_summary=summary,
            primary_quantity_id=target_cell["quantity_id"],
            evidence=bundle,
            calculations=calcs,
            requested_slots=parsed.requested_slots,
            numeric_conditions=num_conds_meta,
            negated_conditions=parsed.negated_conditions,
            unparsed_terms=parsed.unparsed_terms,
            unparsed_tables=unparsed_table_notes,
        ),
    )
