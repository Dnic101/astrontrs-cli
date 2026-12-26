"""Document extraction for PDF and UTF-8 Markdown/text files.

All page indices produced by this module use 1-based PDF page indices.
Printed page labels (e.g., report footer numbers) are stored separately.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pdfplumber
from pypdf import PdfReader

from astrontrs import __version__
from astrontrs.conditions import (
    CONDITION_SLOT_HEADERS,
    TypedConditionValue,
    canonicalize_slot_value,
    extract_scope_conditions,
    resolve_row_typed_conditions,
)
from astrontrs.config import PAGE_INDEX_CONVENTION, RuntimeConfig
from astrontrs.units import (
    NormalizedQuantity,
    ParsedHeader,
    is_valid_unit,
    normalize_unit_token,
    parse_cell_quantity,
    parse_header,
)

SECTION_HEADING_RE = re.compile(
    r"^(?:([IVXLCDM]+\.\s+[A-Z].{2,80})|(\d+(?:\.\d+)*\.?\s+[A-Z].{2,80})|(#{1,4}\s+.{1,100}))$"
)
TABLE_CAPTION_LINE_RE = re.compile(
    r"^\s*(Table\s+(?:[IVXLCDM]+|\d+(?:\.\d+)?)\b.*)$",
    re.IGNORECASE,
)
CONTINUED_RE = re.compile(r"\b(?:continued|cont\.?|cont'd)\b", re.IGNORECASE)
PROSE_TABLE_VERBS = {
    "presents", "present", "shows", "show", "lists", "list", "summarizes", "summarize",
    "gives", "give", "compares", "compare", "indicates", "indicate", "contains", "contain",
    "provides", "provide", "illustrates", "illustrate", "is", "are", "was", "were",
    "has", "have", "can", "will", "also", "below", "above", "describes", "describe",
}
PRINTED_PAGE_PATTERNS = (
    re.compile(r"NASA/[A-Z0-9\u2014\u2013-]+\s+(\d{1,4})\s*$"),
    re.compile(r"(?:^|\s)-\s*(\d{1,4})\s*-\s*$"),
    re.compile(r"(?:^|\s)Page\s+(\d{1,4})(?:\s+of\s+\d+)?\s*$", re.IGNORECASE),
    re.compile(r"^\s*(\d{1,4})\s*$"),
)
CID_TOKEN_RE = re.compile(r"\(cid:\d+\)")
NUMERIC_TOKEN_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?$")

PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("instruction_override", re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE)),
    ("command_instruction", re.compile(r"\b(?:run|execute)\s+(?:the\s+)?(?:shell\s+)?command\b", re.IGNORECASE)),
    ("shell_exec", re.compile(r"\b(?:os\.system|subprocess\.(?:run|Popen|call)|bash\s+-c|rm\s+-rf)\b", re.IGNORECASE)),
    ("eval_exec", re.compile(r"\b(?:eval|exec)\s*\(", re.IGNORECASE)),
)


@dataclass
class ExtractedPassage:
    """Extracted prose passage with page and section locators."""

    pdf_page_index: int
    printed_page_label: str | None
    section_label: str | None
    seq_index: int
    text: str
    bbox: list[float] | None = None
    security_flags: list[str] = field(default_factory=list)


@dataclass
class ExtractedCell:
    """Extracted table cell preserving raw text, blankness, bbox, page provenance, and typed conditions."""

    row_index: int
    col_index: int
    header: ParsedHeader
    raw_text: str
    is_blank: bool
    bbox: list[float] | None
    row_conditions: dict[str, str]
    quantity: NormalizedQuantity
    pdf_page_index: int = 1
    printed_page_label: str | None = None
    typed_conditions: dict[str, dict[str, Any]] = field(default_factory=dict)
    confidence: str = "high"


@dataclass
class ExtractedTable:
    """Extracted logical table with caption, headers, rows, coordinates, and strategy metadata."""

    pdf_page_index: int
    printed_page_label: str | None
    section_label: str | None
    caption: str | None
    table_seq: int
    headers: list[ParsedHeader]
    bbox: list[float] | None
    rows: list[list[ExtractedCell]]
    table_metadata: dict[str, Any] = field(default_factory=dict)
    strategy_used: str = "lines"


@dataclass
class ExtractedPage:
    """Page-level extraction metadata and diagnostics."""

    pdf_page_index: int
    printed_page_label: str | None
    text_status: str  # ok | no_extractable_text | garbled | corrupt
    char_count: int
    warnings: list[str] = field(default_factory=list)


@dataclass
class ExtractionOutput:
    """Complete extraction result for a document revision."""

    title: str
    media_type: str
    page_count: int
    extractor_name: str
    extractor_version: str
    page_index_convention: str
    status: str  # ok | partial | failed
    warnings: list[str] = field(default_factory=list)
    security_flags: list[str] = field(default_factory=list)
    pages: list[ExtractedPage] = field(default_factory=list)
    passages: list[ExtractedPassage] = field(default_factory=list)
    tables: list[ExtractedTable] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)


def scan_text_for_security_flags(text: str) -> list[str]:
    """Detect untrusted command/prompt-injection patterns without executing anything."""
    flags: list[str] = []
    for name, pattern in PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            flags.append(f"untrusted_instruction_pattern:{name}")
    return flags


def _scan_action_dict(obj: object, flags: list[str], prefix: str) -> None:
    """Inspect a PDF dictionary object for JavaScript, Launch, or URI actions."""
    if hasattr(obj, "get_object"):
        obj = obj.get_object()
    if not isinstance(obj, dict):
        return
    action_type = str(obj.get("/S", ""))
    if "/JS" in obj or "/JavaScript" in obj or action_type == "/JavaScript":
        flags.append(f"{prefix}_javascript_action")
    if action_type == "/Launch":
        flags.append(f"{prefix}_launch_action")
    if action_type == "/URI":
        flags.append(f"{prefix}_uri_action")


def scan_pdf_active_content(reader: PdfReader) -> list[str]:
    """Inspect PDF catalog/pages for JavaScript, EmbeddedFiles, Launch, or AA without running them."""
    flags: list[str] = []
    try:
        root = reader.trailer.get("/Root", {})
        if hasattr(root, "get_object"):
            root = root.get_object()
        if isinstance(root, dict):
            if "/OpenAction" in root:
                flags.append("pdf_open_action_present")
                _scan_action_dict(root.get("/OpenAction"), flags, "pdf_open_action")
            if "/AA" in root:
                flags.append("pdf_additional_actions_present")
            if "/AcroForm" in root:
                acro = root.get("/AcroForm")
                if hasattr(acro, "get_object"):
                    acro = acro.get_object()
                if isinstance(acro, dict) and "/AA" in acro:
                    flags.append("pdf_acroform_actions_present")
            names = root.get("/Names")
            if hasattr(names, "get_object"):
                names = names.get_object()
            if isinstance(names, dict):
                if "/JavaScript" in names:
                    flags.append("pdf_javascript_name_tree_present")
                if "/EmbeddedFiles" in names:
                    flags.append("pdf_embedded_files_present")

        for page in reader.pages[:500]:
            page_obj = page.get_object() if hasattr(page, "get_object") else page
            if isinstance(page_obj, dict):
                if "/AA" in page_obj:
                    flags.append("pdf_page_additional_actions_present")
                annots = page_obj.get("/Annots")
                if hasattr(annots, "get_object"):
                    annots = annots.get_object()
                if isinstance(annots, list):
                    for annot in annots[:200]:
                        a_obj = annot.get_object() if hasattr(annot, "get_object") else annot
                        if isinstance(a_obj, dict):
                            if "/A" in a_obj:
                                _scan_action_dict(a_obj.get("/A"), flags, "pdf_annot")
                            if "/AA" in a_obj:
                                flags.append("pdf_annot_additional_actions_present")
    except Exception:
        flags.append("pdf_catalog_inspection_warning")
    return sorted(set(flags))


def _detect_printed_page_label(text: str) -> str | None:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    candidates = [lines[-1]] + ([lines[0]] if len(lines) > 1 else [])
    for line in candidates:
        for pat in PRINTED_PAGE_PATTERNS:
            m = pat.search(line)
            if m:
                return m.group(1)
    return None


def _classify_page_text(text: str) -> tuple[str, list[str]]:
    stripped = text.strip()
    if not stripped:
        return "no_extractable_text", ["Page contains no extractable text (blank or scanned image)."]
    warnings: list[str] = []
    cid_matches = len(CID_TOKEN_RE.findall(stripped))
    replacement_chars = stripped.count("\ufffd")
    non_printable = sum(1 for ch in stripped if ord(ch) < 32 and ch not in "\n\r\t")
    if cid_matches >= 3 or replacement_chars >= 5 or (non_printable / max(len(stripped), 1)) > 0.05:
        warnings.append(
            f"Page text appears partially garbled (cid_tokens={cid_matches}, replacement_chars={replacement_chars})."
        )
        return "garbled", warnings
    return "ok", warnings


def _is_real_table_caption(line: str) -> bool:
    s = line.strip()
    m = TABLE_CAPTION_LINE_RE.match(s)
    if not m or len(s) > 160:
        return False
    after = re.sub(r"^Table\s+(?:[IVXLCDM]+|\d+(?:\.\d+)?)\s*", "", s, flags=re.IGNORECASE).strip()
    if not after:
        return True
    if after[0] in {".", ":", "\u2014", "\u2013", "-", "("}:
        return True
    first_word = after.split()[0].rstrip(".,;:")
    if first_word.lower() in PROSE_TABLE_VERBS:
        return False
    return first_word[0].isupper()


def _group_words_into_lines(words: list[dict[str, Any]], y_tol: float = 3.5) -> list[dict[str, Any]]:
    if not words:
        return []
    sorted_w = sorted(words, key=lambda w: (float(w["top"]), float(w["x0"])))
    lines: list[list[dict[str, Any]]] = []
    for w in sorted_w:
        if not lines or abs(float(w["top"]) - float(lines[-1][0]["top"])) > y_tol:
            lines.append([w])
        else:
            lines[-1].append(w)

    out: list[dict[str, Any]] = []
    for lw in lines:
        lw_sorted = sorted(lw, key=lambda x: float(x["x0"]))
        out.append(
            {
                "text": " ".join(w["text"] for w in lw_sorted),
                "x0": min(float(w["x0"]) for w in lw_sorted),
                "x1": max(float(w["x1"]) for w in lw_sorted),
                "top": min(float(w["top"]) for w in lw_sorted),
                "bottom": max(float(w["bottom"]) for w in lw_sorted),
                "words": lw_sorted,
            }
        )
    return out


def _find_page_captions(page_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    captions: list[dict[str, Any]] = []
    for ln in page_lines:
        if _is_real_table_caption(ln["text"]):
            captions.append(
                {
                    "text": ln["text"].strip(),
                    "x0": ln["x0"],
                    "x1": ln["x1"],
                    "top": ln["top"],
                    "bottom": ln["bottom"],
                    "bound": False,
                }
            )
    return captions


def _is_numeric_cell_token(val: str) -> bool:
    s = val.strip()
    if not s:
        return False
    first = s.split()[0].rstrip("±")
    return bool(NUMERIC_TOKEN_RE.match(first))


def _is_units_row(row_cells: list[str]) -> bool:
    non_empty = [c.strip() for c in row_cells if c.strip()]
    if not non_empty:
        return False
    unit_hits = 0
    for c in non_empty:
        stripped = c.strip("()[] ")
        if stripped.lower() in {"-", "\u2014", "\u2013", "none", "dimensionless", "unitless", "(-)"}:
            unit_hits += 1
            continue
        if _is_numeric_cell_token(stripped):
            return False
        norm = normalize_unit_token(stripped)
        if norm and is_valid_unit(norm):
            unit_hits += 1
        else:
            return False
    return unit_hits >= 1


def _row_has_numeric_data(row_cells: list[str]) -> bool:
    return any(_is_numeric_cell_token(c) for c in row_cells)


def _is_repeated_header(row_cells: list[str], headers: list[ParsedHeader]) -> bool:
    if not headers or len(row_cells) != len(headers):
        return False
    norm_headers = [re.sub(r"\s+", " ", h.clean_label or h.raw_header).strip().lower() for h in headers]
    norm_raw_headers = [re.sub(r"\s+", " ", h.raw_header).strip().lower() for h in headers]
    norm_row = [re.sub(r"\s+", " ", c).strip().lower() for c in row_cells]
    matches = sum(
        1 for a, b1, b2 in zip(norm_row, norm_headers, norm_raw_headers) if a and (a == b1 or a == b2)
    )
    non_empty = sum(1 for a in norm_row if a)
    return non_empty >= 2 and matches >= max(2, int(0.6 * len(headers)))


def _infer_unit_from_passages(
    parameter_name: str,
    passages: list[ExtractedPassage],
) -> tuple[str | None, str | None]:
    """Infer an omitted table header unit from report prose, recording exact basis."""
    if parameter_name == "specific_impulse":
        pat = re.compile(
            r"(?:specific\s+impulse[^.]{0,90}?(\d+(?:\.\d+)?)\s*(s|sec|seconds)\b"
            r"|(\d+(?:\.\d+)?)\s*(s|sec|seconds)\s+(?:specific\s+impulse|design\s+point))",
            re.IGNORECASE,
        )
        for pas in reversed(passages):
            m = pat.search(pas.text)
            if m:
                unit_raw = m.group(2) or m.group(4) or "s"
                norm_u = "s" if unit_raw.lower() in {"s", "sec", "seconds"} else unit_raw
                snippet = m.group(0).strip()
                loc = f"PDF page {pas.pdf_page_index}"
                if pas.printed_page_label:
                    loc += f" (printed p. {pas.printed_page_label})"
                return norm_u, f"Inferred from context at {loc}: '{snippet}'"
    return None, None


def _bbox_overlaps(a: list[float], b: list[float], threshold: float = 0.4) -> bool:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return False
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max((ax1 - ax0) * (ay1 - ay0), 1e-6)
    area_b = max((bx1 - bx0) * (by1 - by0), 1e-6)
    return (inter / min(area_a, area_b)) >= threshold


def _bind_caption_to_bbox(
    table_bbox: list[float],
    page_captions: list[dict[str, Any]],
) -> str | None:
    """Bind the nearest unbound caption above (or directly below) a table bbox."""
    _tx0, t_top, _tx1, t_bot = table_bbox
    best_cap: dict[str, Any] | None = None
    best_dist = 90.0
    for cap in page_captions:
        if cap["bound"]:
            continue
        if cap["bottom"] <= t_top + 6.0:
            dist = t_top - cap["bottom"]
            if -6.0 <= dist <= best_dist:
                best_dist = dist
                best_cap = cap
        elif cap["top"] >= t_bot - 6.0:
            dist = cap["top"] - t_bot
            if -6.0 <= dist <= 48.0 and dist < best_dist:
                best_dist = dist
                best_cap = cap
    if best_cap is not None:
        best_cap["bound"] = True
        return str(best_cap["text"])
    return None


def _split_line_into_chunks(words: list[dict[str, Any]], gap_threshold: float = 8.5) -> list[dict[str, Any]]:
    if not words:
        return []
    chunks: list[list[dict[str, Any]]] = [[words[0]]]
    for w in words[1:]:
        prev = chunks[-1][-1]
        if float(w["x0"]) - float(prev["x1"]) >= gap_threshold:
            chunks.append([w])
        else:
            chunks[-1].append(w)
    return [
        {
            "x0": min(float(w["x0"]) for w in ch),
            "x1": max(float(w["x1"]) for w in ch),
            "top": min(float(w["top"]) for w in ch),
            "bottom": max(float(w["bottom"]) for w in ch),
            "text": " ".join(w["text"] for w in ch),
        }
        for ch in chunks
    ]


def _cluster_unruled_block(
    block_lines: list[dict[str, Any]],
) -> tuple[list[list[str]], list[list[list[float] | None]], list[float], list[dict[str, str]]]:
    """Cluster whitespace-separated word chunks into aligned columns without shifting cells."""
    rejections: list[dict[str, str]] = []
    line_chunks = [_split_line_into_chunks(ln["words"]) for ln in block_lines]

    # Build primary column x-intervals from data lines (rows containing numeric tokens)
    data_chunks_flat: list[dict[str, Any]] = []
    for ln, chunks in zip(block_lines, line_chunks):
        if any(_is_numeric_cell_token(ch["text"]) for ch in chunks):
            data_chunks_flat.extend(chunks)

    seed_chunks = data_chunks_flat if data_chunks_flat else [ch for lc in line_chunks for ch in lc]
    if not seed_chunks:
        return [], [], [0.0, 0.0, 0.0, 0.0], [{"code": "EMPTY_BLOCK", "reason": "No word chunks in unruled block."}]

    intervals: list[list[float]] = []
    for ch in sorted(seed_chunks, key=lambda c: c["x0"]):
        cx0, cx1 = ch["x0"], ch["x1"]
        placed = False
        for iv in intervals:
            if cx0 <= iv[1] + 4.0 and cx1 >= iv[0] - 4.0:
                iv[0] = min(iv[0], cx0)
                iv[1] = max(iv[1], cx1)
                placed = True
                break
        if not placed:
            intervals.append([cx0, cx1])

    if len(intervals) < 2:
        return [], [], [0.0, 0.0, 0.0, 0.0], [{"code": "SINGLE_COLUMN_BLOCK", "reason": "Fewer than 2 aligned columns."}]

    n_cols = len(intervals)
    raw_grid: list[list[str]] = []
    cell_bboxes: list[list[list[float] | None]] = []

    for ln_idx, chunks in enumerate(line_chunks):
        row_cells = [""] * n_cols
        row_boxes: list[list[float] | None] = [None] * n_cols
        for ch in chunks:
            ch_mid = 0.5 * (ch["x0"] + ch["x1"])
            # Find overlapping column intervals
            overlaps = []
            for idx, (ix0, ix1) in enumerate(intervals):
                ov = min(ch["x1"], ix1) - max(ch["x0"], ix0)
                if ov > 0:
                    overlaps.append((ov, idx))
            if len(overlaps) == 1:
                col_idx = overlaps[0][1]
            elif len(overlaps) > 1:
                overlaps.sort(reverse=True)
                # Flag ambiguous multi-column overlap in data rows rather than guessing
                is_data_ln = any(_is_numeric_cell_token(c["text"]) for c in chunks)
                if is_data_ln and (overlaps[0][0] - overlaps[1][0]) < 2.0:
                    rejections.append(
                        {
                            "code": "AMBIGUOUS_CELL_ALIGNMENT",
                            "reason": f"Cell '{ch['text']}' straddles columns {overlaps[0][1]} and {overlaps[1][1]} on line {ln_idx}.",
                        }
                    )
                    return [], [], [0.0, 0.0, 0.0, 0.0], rejections
                col_idx = overlaps[0][1]
            else:
                # Nearest column center (for narrow headers over wider numeric columns or vice versa)
                dists = [(abs(ch_mid - 0.5 * (ix0 + ix1)), idx) for idx, (ix0, ix1) in enumerate(intervals)]
                dists.sort()
                if len(dists) > 1 and abs(dists[0][0] - dists[1][0]) < 2.0:
                    rejections.append(
                        {
                            "code": "AMBIGUOUS_CELL_ALIGNMENT",
                            "reason": f"Cell '{ch['text']}' equidistant from columns {dists[0][1]} and {dists[1][1]}.",
                        }
                    )
                    return [], [], [0.0, 0.0, 0.0, 0.0], rejections
                col_idx = dists[0][1]

            if row_cells[col_idx]:
                row_cells[col_idx] = f"{row_cells[col_idx]} {ch['text']}".strip()
                prev_b = row_boxes[col_idx]
                assert prev_b is not None
                row_boxes[col_idx] = [
                    round(min(prev_b[0], ch["x0"]), 2),
                    round(min(prev_b[1], ch["top"]), 2),
                    round(max(prev_b[2], ch["x1"]), 2),
                    round(max(prev_b[3], ch["bottom"]), 2),
                ]
            else:
                row_cells[col_idx] = ch["text"]
                row_boxes[col_idx] = [round(ch["x0"], 2), round(ch["top"], 2), round(ch["x1"], 2), round(ch["bottom"], 2)]

        raw_grid.append(row_cells)
        cell_bboxes.append(row_boxes)

    bbox = [
        round(min(ln["x0"] for ln in block_lines), 2),
        round(min(ln["top"] for ln in block_lines), 2),
        round(max(ln["x1"] for ln in block_lines), 2),
        round(max(ln["bottom"] for ln in block_lines), 2),
    ]
    return raw_grid, cell_bboxes, bbox, rejections


def _detect_unruled_tables_by_clustering(
    page: pdfplumber.page.Page,
    page_captions: list[dict[str, Any]],
    existing_bboxes: list[list[float]],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Detect unruled whitespace-aligned tables anchored on captions or multi-column numeric blocks."""
    words = page.extract_words(keep_blank_chars=False, use_text_flow=False) or []
    lines = _group_words_into_lines(words)
    if not lines:
        return [], []

    used_line_indices: set[int] = set()
    for i, ln in enumerate(lines):
        ln_box = [ln["x0"], ln["top"], ln["x1"], ln["bottom"]]
        if any(_bbox_overlaps(ln_box, eb, threshold=0.3) for eb in existing_bboxes):
            used_line_indices.add(i)

    found_candidates: list[dict[str, Any]] = []
    rejections: list[dict[str, str]] = []

    # 1. Caption-anchored search for unbound captions
    for cap in page_captions:
        if cap["bound"]:
            continue
        cap_idx = next(
            (i for i, ln in enumerate(lines) if abs(ln["top"] - cap["top"]) <= 4.0 and cap["text"][:15] in ln["text"]),
            None,
        )
        if cap_idx is None:
            continue

        block: list[dict[str, Any]] = []
        started_data = False
        prev_bot = lines[cap_idx]["bottom"]
        for j in range(cap_idx + 1, len(lines)):
            if j in used_line_indices:
                break
            ln = lines[j]
            gap = ln["top"] - prev_bot
            if started_data and gap > 22.0:
                break
            if gap > 50.0 and not block:
                break
            txt = ln["text"].strip()
            if _is_real_table_caption(txt) or txt.lower().startswith("figure ") or SECTION_HEADING_RE.match(txt):
                break
            if PRINTED_PAGE_PATTERNS[0].search(txt) or PRINTED_PAGE_PATTERNS[2].search(txt):
                break
            chunks = _split_line_into_chunks(ln["words"])
            # Stop if prose paragraph resumes after data rows
            if started_data and len(chunks) == 1 and len(txt.split()) > 7 and not _is_numeric_cell_token(txt):
                break
            block.append(ln)
            if len(chunks) >= 2 and any(_is_numeric_cell_token(c["text"]) for c in chunks):
                started_data = True
            prev_bot = ln["bottom"]

        if len(block) >= 2 and started_data:
            grid, bboxes, t_bbox, blk_rej = _cluster_unruled_block(block)
            if blk_rej:
                rejections.extend(blk_rej)
            elif grid:
                cap["bound"] = True
                found_candidates.append(
                    {
                        "strategy": "text_column_clustering",
                        "raw_grid": grid,
                        "cell_bboxes": bboxes,
                        "bbox": t_bbox,
                        "caption": cap["text"],
                    }
                )
                for ln in block:
                    for idx, orig in enumerate(lines):
                        if orig is ln:
                            used_line_indices.add(idx)

    # 2. Uncaptioned multi-column numeric blocks (e.g., cross-page continuations or uncaptioned tables)
    i = 0
    while i < len(lines):
        if i in used_line_indices:
            i += 1
            continue
        chunks = _split_line_into_chunks(lines[i]["words"])
        if len(chunks) >= 2 and any(_is_numeric_cell_token(c["text"]) for c in chunks):
            # Include up to 2 preceding non-numeric header lines; require at least 1 header line
            # (unless at very top of page as a continuation) so plot tick labels never trigger false candidates.
            start = i
            for back in (1, 2):
                prev_idx = i - back
                if prev_idx >= 0 and prev_idx not in used_line_indices:
                    prev_chunks = _split_line_into_chunks(lines[prev_idx]["words"])
                    if (
                        len(prev_chunks) >= 2
                        and not _row_has_numeric_data([c["text"] for c in prev_chunks])
                        and (lines[start]["top"] - lines[prev_idx]["bottom"]) <= 18.0
                        and not _is_real_table_caption(lines[prev_idx]["text"])
                    ):
                        start = prev_idx
                    else:
                        break
            has_header_above = start < i
            is_top_continuation = (start == 0)
            end = i + 1
            while end < len(lines) and end not in used_line_indices:
                if lines[end]["top"] - lines[end - 1]["bottom"] > 22.0:
                    break
                end_chunks = _split_line_into_chunks(lines[end]["words"])
                if len(end_chunks) >= 2 and any(_is_numeric_cell_token(c["text"]) for c in end_chunks):
                    end += 1
                else:
                    break
            block = lines[start:end]
            data_line_count = sum(
                1 for ln in block if any(_is_numeric_cell_token(c["text"]) for c in _split_line_into_chunks(ln["words"]))
            )
            if len(block) >= 2 and data_line_count >= 2 and (has_header_above or is_top_continuation):
                grid, bboxes, t_bbox, blk_rej = _cluster_unruled_block(block)
                if blk_rej:
                    if has_header_above:
                        rejections.extend(blk_rej)
                elif grid and not any(_bbox_overlaps(t_bbox, eb, 0.3) for eb in existing_bboxes):
                    cap_txt = _bind_caption_to_bbox(t_bbox, page_captions)
                    if has_header_above or cap_txt is not None:
                        found_candidates.append(
                            {
                                "strategy": "text_column_clustering",
                                "raw_grid": grid,
                                "cell_bboxes": bboxes,
                                "bbox": t_bbox,
                                "caption": cap_txt,
                            }
                        )
                        for idx in range(start, end):
                            used_line_indices.add(idx)
            i = end
        else:
            i += 1

    return found_candidates, rejections


def _merge_header_band(
    cleaned_rows: list[list[str]],
    allow_headerless: bool = False,
    inherited_headers: list[ParsedHeader] | None = None,
) -> tuple[list[ParsedHeader], int, list[dict[str, str]]]:
    """Merge multi-line headers and an optional separate units row into ParsedHeaders."""
    rejections: list[dict[str, str]] = []
    n_cols = len(cleaned_rows[0])

    # Determine where data rows start
    first_data_idx = 0
    if allow_headerless and inherited_headers is not None and len(inherited_headers) == n_cols:
        # Check if row 0 is already numeric data OR repeated header
        if _row_has_numeric_data(cleaned_rows[0]) and not _is_repeated_header(cleaned_rows[0], inherited_headers):
            return inherited_headers, 0, rejections

    for idx, row in enumerate(cleaned_rows[:5]):
        if _is_units_row(row):
            first_data_idx = idx + 1
            continue
        if _row_has_numeric_data(row):
            break
        first_data_idx = idx + 1

    if first_data_idx == 0:
        if allow_headerless and inherited_headers is not None and len(inherited_headers) == n_cols:
            return inherited_headers, 0, rejections
        # Row 0 had numeric data without any header row -> treat row 0 as headers only if non-numeric; else reject
        rejections.append({"code": "MISSING_TABLE_HEADER", "reason": "Candidate rows contain numeric data with no header row."})
        return [], 0, rejections

    if first_data_idx >= len(cleaned_rows):
        rejections.append({"code": "INSUFFICIENT_DATA_ROWS", "reason": "Table has header row(s) but zero data rows."})
        return [], first_data_idx, rejections

    header_band = cleaned_rows[:first_data_idx]
    units_row_idx: int | None = None
    for idx in range(len(header_band) - 1, -1, -1):
        if _is_units_row(header_band[idx]):
            units_row_idx = idx
            break

    headers: list[ParsedHeader] = []
    for col in range(n_cols):
        label_parts: list[str] = []
        unit_from_row: str | None = None
        for r_idx, h_row in enumerate(header_band):
            val = h_row[col].strip() if col < len(h_row) else ""
            if not val:
                continue
            if r_idx == units_row_idx:
                cand_u = val.strip("()[] ")
                if cand_u.lower() not in {"-", "\u2014", "\u2013", "none", "(-)"}:
                    unit_from_row = cand_u
            else:
                label_parts.append(val)

        merged_raw = "\n".join(label_parts).strip()
        parsed = parse_header(merged_raw)
        if unit_from_row and parsed.printed_unit is None:
            combined_raw = f"{merged_raw}, {unit_from_row}" if merged_raw else unit_from_row
            parsed = parse_header(combined_raw)
            if parsed.printed_unit is None:
                norm_u = normalize_unit_token(unit_from_row)
                parsed = ParsedHeader(
                    raw_header=combined_raw,
                    clean_label=parsed.clean_label,
                    parameter_name=parsed.parameter_name,
                    printed_unit=norm_u,
                )
        headers.append(parsed)

    return headers, first_data_idx, rejections


def _build_typed_row_slots(
    row_cells_raw: list[str],
    headers: list[ParsedHeader],
    quantities: list[NormalizedQuantity],
    pdf_page_index: int,
    printed_page_label: str | None,
) -> dict[str, TypedConditionValue]:
    """Extract row-scoped typed condition slots from all cells in one row."""
    row_slots: dict[str, TypedConditionValue] = {}
    for col_idx, hdr in enumerate(headers):
        raw_val = row_cells_raw[col_idx].strip()
        if not raw_val:
            continue
        slot_name = CONDITION_SLOT_HEADERS.get(hdr.parameter_name)
        if slot_name is None:
            continue
        q = quantities[col_idx]
        if q.is_blank:
            continue
        locator = {
            "pdf_page_index": pdf_page_index,
            "printed_page_label": printed_page_label,
            "col_index": col_idx,
            "raw_header": hdr.raw_header,
        }
        if slot_name in {"operating_mode", "propellant", "thruster", "throttle_point"}:
            canon = canonicalize_slot_value(slot_name, raw_val)
            row_slots[slot_name] = TypedConditionValue(
                slot=slot_name,
                canonical_value=canon,
                raw_text=raw_val,
                scope="row",
                source_locator=locator,
                unit=q.raw_unit or q.inferred_unit,
                normalized_value=q.normalized_value,
                normalized_unit=q.normalized_unit,
            )
        else:
            # Numeric slot (power, flow_rate, duty_cycle, voltage, etc.)
            if q.normalized_value is not None:
                row_slots[slot_name] = TypedConditionValue(
                    slot=slot_name,
                    canonical_value=f"{q.normalized_value:g} {q.normalized_unit or ''}".strip(),
                    raw_text=raw_val,
                    scope="row",
                    source_locator=locator,
                    unit=q.raw_unit or q.inferred_unit,
                    normalized_value=q.normalized_value,
                    normalized_unit=q.normalized_unit,
                )
    return row_slots


def _build_table_from_grid(
    raw_grid: list[list[str | None]],
    cell_bboxes: list[list[list[float] | None]],
    table_bbox: list[float] | None,
    pdf_page_index: int,
    printed_page_label: str | None,
    section_label: str | None,
    caption: str | None,
    table_seq: int,
    prior_passages: list[ExtractedPassage],
    max_cells: int,
    strategy_used: str = "lines",
    document_title: str = "",
    prev_table: ExtractedTable | None = None,
) -> tuple[ExtractedTable | None, bool, list[dict[str, str]]]:
    """Build or continue an ExtractedTable from a raw grid; returns (table, is_continuation, rejections)."""
    rejections: list[dict[str, str]] = []
    cleaned_rows = [[(c or "").strip() for c in row] for row in raw_grid if any((c or "").strip() for c in row)]
    if not cleaned_rows:
        return None, False, [{"code": "EMPTY_TABLE_GRID", "reason": "Table grid had no non-empty rows."}]

    # Check if every row has consistent width; never shift ragged rows silently
    expected_width = len(cleaned_rows[0])
    if expected_width < 2:
        return None, False, [{"code": "SINGLE_COLUMN_TABLE", "reason": "Table candidate has fewer than 2 columns."}]

    is_cont_caption = bool(caption and CONTINUED_RE.search(caption))
    can_continue = (
        prev_table is not None
        and pdf_page_index == prev_table.pdf_page_index + 1
        and len(prev_table.headers) == expected_width
        and (is_cont_caption or caption is None)
    )

    headers, first_data_idx, hdr_rejs = _merge_header_band(
        cleaned_rows,
        allow_headerless=can_continue,
        inherited_headers=prev_table.headers if can_continue and prev_table is not None else None,
    )
    if hdr_rejs:
        return None, False, hdr_rejs

    # Verify continuation match if header was present
    is_continuation = False
    if can_continue and prev_table is not None:
        if first_data_idx == 0:
            is_continuation = True
        elif _is_repeated_header([h.clean_label for h in headers], prev_table.headers) or is_cont_caption:
            is_continuation = True
            headers = prev_table.headers

    inferred_by_col: dict[int, tuple[str | None, str | None]] = {}
    for idx, hdr in enumerate(headers):
        if hdr.printed_unit is None:
            inferred_by_col[idx] = _infer_unit_from_passages(hdr.parameter_name, prior_passages)
        else:
            inferred_by_col[idx] = (None, None)

    eff_caption = prev_table.caption if (is_continuation and prev_table is not None) else caption
    table_slots = extract_scope_conditions(
        eff_caption or "",
        scope="table",
        locator={"pdf_page_index": pdf_page_index, "printed_page_label": printed_page_label, "field": "caption"},
    )
    section_slots = extract_scope_conditions(
        section_label or "",
        scope="section",
        locator={"pdf_page_index": pdf_page_index, "printed_page_label": printed_page_label, "field": "section_label"},
    )
    doc_slots = extract_scope_conditions(
        document_title or "",
        scope="document",
        locator={"pdf_page_index": 1, "printed_page_label": None, "field": "document_title"},
    )

    extracted_rows: list[list[ExtractedCell]] = []
    start_row_idx = len(prev_table.rows) if (is_continuation and prev_table is not None) else 0
    data_row_idx = start_row_idx
    total_cells = 0

    for raw_r_idx, row_vals in enumerate(cleaned_rows[first_data_idx:], start=first_data_idx):
        if len(row_vals) != len(headers):
            rejections.append(
                {
                    "code": "RAGGED_ROW_WIDTH",
                    "reason": f"Row {raw_r_idx} has {len(row_vals)} cells vs {len(headers)} headers; skipped without shifting.",
                }
            )
            continue
        if _is_repeated_header(row_vals, headers) or _is_units_row(row_vals):
            continue

        row_conditions: dict[str, str] = {}
        row_quantities: list[NormalizedQuantity] = []
        for col_idx, hdr in enumerate(headers):
            val_str = row_vals[col_idx]
            key = hdr.parameter_name if hdr.parameter_name != "unknown" else f"col_{col_idx}"
            if key in row_conditions:
                key = f"{key}_{col_idx}"
            row_conditions[key] = val_str
            inf_u, inf_basis = inferred_by_col[col_idx]
            row_quantities.append(
                parse_cell_quantity(val_str, hdr, inferred_unit=inf_u, inferred_unit_basis=inf_basis)
            )

        row_slots = _build_typed_row_slots(
            row_vals, headers, row_quantities, pdf_page_index, printed_page_label
        )
        # Note: resolved_typed_conditions gets finalized with document_declared_slots after scanning whole doc
        prelim_typed = resolve_row_typed_conditions(
            row_slot_values=row_slots,
            table_slots=table_slots,
            section_slots=section_slots,
            document_slots=doc_slots,
            document_declared_slots=set(),
        )

        row_cells: list[ExtractedCell] = []
        for col_idx, hdr in enumerate(headers):
            total_cells += 1
            if total_cells > max_cells:
                break
            raw_text = row_vals[col_idx]
            qty = row_quantities[col_idx]
            bbox = None
            if raw_r_idx < len(cell_bboxes) and col_idx < len(cell_bboxes[raw_r_idx]):
                bbox = cell_bboxes[raw_r_idx][col_idx]
            row_cells.append(
                ExtractedCell(
                    row_index=data_row_idx,
                    col_index=col_idx,
                    header=hdr,
                    raw_text=raw_text,
                    is_blank=qty.is_blank,
                    bbox=bbox,
                    row_conditions=dict(row_conditions),
                    quantity=qty,
                    pdf_page_index=pdf_page_index,
                    printed_page_label=printed_page_label,
                    typed_conditions=prelim_typed,
                    confidence="high",
                )
            )
        extracted_rows.append(row_cells)
        data_row_idx += 1
        if total_cells > max_cells:
            break

    if not extracted_rows:
        rejections.append({"code": "INSUFFICIENT_DATA_ROWS", "reason": "No valid data rows remained after header parsing."})
        return None, is_continuation, rejections

    if is_continuation and prev_table is not None:
        prev_table.rows.extend(extracted_rows)
        pages_spanned = sorted({c.pdf_page_index for r in prev_table.rows for c in r})
        prev_table.table_metadata["pages_spanned"] = pages_spanned
        prev_table.table_metadata["continued_on_pages"] = pages_spanned[1:]
        return prev_table, True, rejections

    table_metadata: dict[str, Any] = {
        "caption": caption,
        "section_label": section_label,
        "pdf_page_index": pdf_page_index,
        "printed_page_label": printed_page_label,
        "strategy_used": strategy_used,
        "pages_spanned": [pdf_page_index],
        "header_parameters": [h.parameter_name for h in headers],
        "header_labels": [h.clean_label for h in headers],
        "row_condition_keys": sorted({k for cell in extracted_rows[0] for k in cell.row_conditions.keys()}),
        "table_scoped_conditions": {k: v.to_dict() for k, v in table_slots.items()},
        "section_scoped_conditions": {k: v.to_dict() for k, v in section_slots.items()},
        "document_scoped_conditions": {k: v.to_dict() for k, v in doc_slots.items()},
        "source_locator": {
            "pdf_page_index": pdf_page_index,
            "printed_page_label": printed_page_label,
            "section_label": section_label,
            "caption": caption,
        },
    }

    return (
        ExtractedTable(
            pdf_page_index=pdf_page_index,
            printed_page_label=printed_page_label,
            section_label=section_label,
            caption=caption,
            table_seq=table_seq,
            headers=headers,
            bbox=table_bbox,
            rows=extracted_rows,
            table_metadata=table_metadata,
            strategy_used=strategy_used,
        ),
        False,
        rejections,
    )


def _finalize_document_typed_scopes(tables: list[ExtractedTable]) -> None:
    """Enforce document-wide slot declaration rule: document scope applies only if no table/row declares that slot."""
    declared_slots: set[str] = set()
    for tbl in tables:
        for k in tbl.table_metadata.get("table_scoped_conditions", {}):
            declared_slots.add(k)
        for k in tbl.table_metadata.get("section_scoped_conditions", {}):
            declared_slots.add(k)
        for row in tbl.rows:
            for k, v in row[0].typed_conditions.items():
                if v.get("scope") in {"row", "table", "section"}:
                    declared_slots.add(k)

    for tbl in tables:
        doc_slots = {
            k: TypedConditionValue(**{kk: vv for kk, vv in d.items()})
            for k, d in tbl.table_metadata.get("document_scoped_conditions", {}).items()
        }
        table_slots = {
            k: TypedConditionValue(**{kk: vv for kk, vv in d.items()})
            for k, d in tbl.table_metadata.get("table_scoped_conditions", {}).items()
        }
        section_slots = {
            k: TypedConditionValue(**{kk: vv for kk, vv in d.items()})
            for k, d in tbl.table_metadata.get("section_scoped_conditions", {}).items()
        }
        for row in tbl.rows:
            row_slots = {
                k: TypedConditionValue(**{kk: vv for kk, vv in d.items()})
                for k, d in row[0].typed_conditions.items()
                if d.get("scope") == "row"
            }
            resolved = resolve_row_typed_conditions(
                row_slot_values=row_slots,
                table_slots=table_slots,
                section_slots=section_slots,
                document_slots=doc_slots,
                document_declared_slots=declared_slots,
            )
            for cell in row:
                cell.typed_conditions = resolved


def _extract_pdf_document(raw_bytes: bytes, fallback_title: str, config: RuntimeConfig) -> ExtractionOutput:
    warnings: list[str] = []
    security_flags: list[str] = []

    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        page_count = len(reader.pages)
        meta_title = None
        if reader.metadata and reader.metadata.title:
            cand = str(reader.metadata.title).strip()
            is_boilerplate = bool(
                re.match(r"^(?:untitled|document|[A-Z]{1,4}-\d+\s+cover|.*\.(?:docx?|pdf))$", cand, re.IGNORECASE)
            )
            if cand and not is_boilerplate:
                meta_title = cand
        security_flags.extend(scan_pdf_active_content(reader))
    except Exception as exc:
        return ExtractionOutput(
            title=fallback_title,
            media_type="application/pdf",
            page_count=0,
            extractor_name="pdfplumber+pypdf",
            extractor_version=__version__,
            page_index_convention=PAGE_INDEX_CONVENTION,
            status="failed",
            warnings=[f"Corrupt or unreadable PDF structure: {type(exc).__name__}: {exc}"],
            security_flags=["corrupt_pdf_rejected"],
            diagnostics={"total_captions_found": 0, "total_tables_extracted": 0, "total_rejections": 1, "unparsed_captions": [], "page_diagnostics": []},
        )

    if page_count > config.max_pages:
        warnings.append(
            f"PDF has {page_count} pages; truncating extraction to safety bound {config.max_pages} pages."
        )
        page_limit = config.max_pages
    else:
        page_limit = page_count

    pages_out: list[ExtractedPage] = []
    passages_out: list[ExtractedPassage] = []
    tables_out: list[ExtractedTable] = []
    page_diagnostics: list[dict[str, Any]] = []
    unparsed_captions: list[dict[str, Any]] = []
    detected_title = meta_title or fallback_title
    current_section: str | None = None
    prev_page_last_table: ExtractedTable | None = None

    try:
        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
            for idx in range(page_limit):
                pdf_page_index = idx + 1
                page = pdf.pages[idx]
                raw_text = page.extract_text() or ""
                text_status, page_warnings = _classify_page_text(raw_text)
                printed_label = _detect_printed_page_label(raw_text)

                if pdf_page_index == 1 and not meta_title:
                    first_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
                    title_parts: list[str] = []
                    for ln in first_lines[:8]:
                        if ln.startswith("NASA/") or ln.startswith("AIAA"):
                            continue
                        if title_parts and (", and " in ln or "Research Center" in ln or "Institute" in ln):
                            break
                        if len(ln) > 8:
                            title_parts.append(ln)
                        if len(title_parts) == 2 or (title_parts and ln.endswith(("Thruster", "Report", "Analysis", "System"))):
                            break
                    if title_parts:
                        detected_title = " ".join(title_parts)

                pages_out.append(
                    ExtractedPage(
                        pdf_page_index=pdf_page_index,
                        printed_page_label=printed_label,
                        text_status=text_status,
                        char_count=len(raw_text.strip()),
                        warnings=page_warnings,
                    )
                )
                for w in page_warnings:
                    warnings.append(f"PDF page {pdf_page_index}: {w}")

                if raw_text.strip():
                    page_entry_section = current_section
                    sec_flags = scan_text_for_security_flags(raw_text)
                    security_flags.extend(sec_flags)
                    lines_txt = raw_text.splitlines()
                    paragraphs: list[tuple[str | None, str]] = []
                    buf: list[str] = []
                    for ln in lines_txt:
                        s = ln.strip()
                        if not s:
                            if buf:
                                paragraphs.append((current_section, " ".join(buf)))
                                buf = []
                            continue
                        if SECTION_HEADING_RE.match(s) and len(s) < 90:
                            if buf:
                                paragraphs.append((current_section, " ".join(buf)))
                                buf = []
                            current_section = s
                            continue
                        buf.append(s)
                    if buf:
                        paragraphs.append((current_section, " ".join(buf)))

                    for p_seq, (sec_lbl, p_txt) in enumerate(paragraphs):
                        p_flags = scan_text_for_security_flags(p_txt)
                        passages_out.append(
                            ExtractedPassage(
                                pdf_page_index=pdf_page_index,
                                printed_page_label=printed_label,
                                section_label=sec_lbl,
                                seq_index=p_seq,
                                text=p_txt,
                                bbox=[0.0, 0.0, float(page.width), float(page.height)],
                                security_flags=p_flags,
                            )
                        )

                else:
                    page_entry_section = current_section

                # --- 3-stage Table Detection Ladder ---
                words = page.extract_words(keep_blank_chars=False, use_text_flow=False) or []
                visual_lines = _group_words_into_lines(words)
                page_captions = _find_page_captions(visual_lines)

                page_section_positions: list[tuple[float, str]] = []
                for ln in visual_lines:
                    s_txt = ln["text"].strip()
                    if SECTION_HEADING_RE.match(s_txt) and len(s_txt) < 90:
                        page_section_positions.append((float(ln["top"]), s_txt))

                def _section_above(y_top: float) -> str | None:
                    sec = page_entry_section
                    for sy, stxt in page_section_positions:
                        if sy <= y_top + 2.0:
                            sec = stxt
                        else:
                            break
                    return sec

                candidates: list[dict[str, Any]] = []
                existing_bboxes: list[list[float]] = []
                page_rejections: list[dict[str, str]] = []

                # Stage 1: Ruled grid lines
                for tbl in page.find_tables():
                    raw_grid = tbl.extract()
                    if not raw_grid:
                        continue
                    t_bbox = [round(float(v), 2) for v in tbl.bbox]
                    cap = _bind_caption_to_bbox(t_bbox, page_captions)
                    non_empty_rows = [[(c or "").strip() for c in r] for r in raw_grid if any((c or "").strip() for c in r)]
                    # Skip 1-column callout/text boxes unless anchored to a Table caption
                    if cap is None and non_empty_rows and len(non_empty_rows[0]) < 2:
                        continue
                    c_boxes = [
                        [[round(float(v), 2) for v in cb] if cb else None for cb in row_obj.cells]
                        for row_obj in tbl.rows
                    ]
                    candidates.append(
                        {
                            "strategy": "lines",
                            "raw_grid": raw_grid,
                            "cell_bboxes": c_boxes,
                            "bbox": t_bbox,
                            "caption": cap,
                        }
                    )
                    existing_bboxes.append(t_bbox)

                # Stage 2: Partial horizontal rules + whitespace text columns
                n_rules = len(getattr(page, "lines", None) or []) + len(getattr(page, "edges", None) or [])
                if n_rules >= 2:
                    for tbl in page.find_tables(
                        table_settings={
                            "vertical_strategy": "text",
                            "horizontal_strategy": "lines",
                            "min_words_vertical": 2,
                            "snap_tolerance": 4,
                        }
                    ):
                        t_bbox = [round(float(v), 2) for v in tbl.bbox]
                        if any(_bbox_overlaps(t_bbox, eb, threshold=0.35) for eb in existing_bboxes):
                            continue
                        raw_grid = tbl.extract()
                        if not raw_grid or len(raw_grid) < 2 or len(raw_grid[0]) < 2:
                            continue
                        # If pdfplumber's text vertical_strategy over-split a multi-word header on a small space
                        # (producing an all-blank data column), refine column clustering within tbl.bbox.
                        n_cols_raw = len(raw_grid[0])
                        has_all_blank_data_col = any(
                            all(not (r[c] or "").strip() for r in raw_grid[1:])
                            for c in range(n_cols_raw)
                        )
                        t_bbox = [round(float(v), 2) for v in tbl.bbox]
                        c_boxes = [
                            [[round(float(v), 2) for v in cb] if cb else None for cb in row_obj.cells]
                            for row_obj in tbl.rows
                        ]
                        if has_all_blank_data_col:
                            box_lines = [
                                ln for ln in visual_lines
                                if ln["top"] >= t_bbox[1] - 2.0 and ln["bottom"] <= t_bbox[3] + 2.0
                                and ln["x0"] >= t_bbox[0] - 4.0 and ln["x1"] <= t_bbox[2] + 4.0
                            ]
                            if len(box_lines) >= 2:
                                ref_grid, ref_boxes, _ref_bbox, ref_rej = _cluster_unruled_block(box_lines)
                                if ref_grid and not ref_rej:
                                    raw_grid = ref_grid
                                    c_boxes = ref_boxes

                        data_like = sum(1 for r in raw_grid if _row_has_numeric_data([(c or "") for c in r]))
                        row0_numeric = _row_has_numeric_data([(c or "") for c in raw_grid[0]])
                        can_be_headerless_cont = prev_page_last_table is not None and len(raw_grid[0]) == len(prev_page_last_table.headers)
                        if data_like < 2 or (row0_numeric and not can_be_headerless_cont):
                            continue
                        cap = _bind_caption_to_bbox(t_bbox, page_captions)
                        candidates.append(
                            {
                                "strategy": "lines_plus_text",
                                "raw_grid": raw_grid,
                                "cell_bboxes": c_boxes,
                                "bbox": t_bbox,
                                "caption": cap,
                            }
                        )
                        existing_bboxes.append(t_bbox)

                # Stage 3: Unruled whitespace column clustering
                unruled_cands, cluster_rejs = _detect_unruled_tables_by_clustering(
                    page, page_captions, existing_bboxes
                )
                candidates.extend(unruled_cands)
                page_rejections.extend(cluster_rejs)

                # Sort top-to-bottom on page
                candidates.sort(key=lambda c: float(c["bbox"][1]))

                page_table_summaries: list[dict[str, Any]] = []
                strategies_used: list[str] = []
                page_last_table: ExtractedTable | None = None

                for c_idx, cand in enumerate(candidates):
                    built_tbl, is_cont, build_rejs = _build_table_from_grid(
                        raw_grid=cand["raw_grid"],
                        cell_bboxes=cand["cell_bboxes"],
                        table_bbox=cand["bbox"],
                        pdf_page_index=pdf_page_index,
                        printed_page_label=printed_label,
                        section_label=_section_above(float(cand["bbox"][1])),
                        caption=cand["caption"],
                        table_seq=len(page_table_summaries),
                        prior_passages=passages_out,
                        max_cells=config.max_table_cells,
                        strategy_used=cand["strategy"],
                        document_title=detected_title,
                        prev_table=prev_page_last_table if c_idx == 0 else None,
                    )
                    page_rejections.extend(build_rejs)
                    if built_tbl is not None:
                        if cand["strategy"] not in strategies_used:
                            strategies_used.append(cand["strategy"])
                        if not is_cont:
                            tables_out.append(built_tbl)
                        page_last_table = built_tbl
                        page_table_summaries.append(
                            {
                                "table_seq": built_tbl.table_seq,
                                "continued": is_cont,
                                "rows": len(built_tbl.rows),
                                "cols": len(built_tbl.headers),
                                "strategy": cand["strategy"],
                                "caption": built_tbl.caption,
                            }
                        )

                prev_page_last_table = page_last_table

                # Check for any unbound "Table N" captions -> loud failure
                for cap in page_captions:
                    if not cap["bound"]:
                        unparsed_captions.append(
                            {
                                "pdf_page_index": pdf_page_index,
                                "printed_page_label": printed_label,
                                "caption": cap["text"],
                                "code": "UNPARSED_TABLE_CAPTION",
                            }
                        )
                        page_rejections.append(
                            {
                                "code": "UNPARSED_TABLE_CAPTION",
                                "reason": f"Caption '{cap['text']}' on PDF page {pdf_page_index} could not be bound to a valid extracted table.",
                            }
                        )
                        warnings.append(
                            f"PDF page {pdf_page_index}: Unparsed table caption '{cap['text']}' (UNPARSED_TABLE_CAPTION)."
                        )

                for rej in page_rejections:
                    if rej["code"] != "UNPARSED_TABLE_CAPTION":
                        warnings.append(f"PDF page {pdf_page_index}: Table rejection [{rej['code']}]: {rej['reason']}")

                page_diagnostics.append(
                    {
                        "pdf_page_index": pdf_page_index,
                        "printed_page_label": printed_label,
                        "captions_found": [{"text": c["text"], "bound": c["bound"]} for c in page_captions],
                        "candidates_detected": len(candidates),
                        "strategies_used": strategies_used,
                        "tables_extracted": len(page_table_summaries),
                        "table_summaries": page_table_summaries,
                        "rejections": page_rejections,
                    }
                )
    except Exception as exc:
        warnings.append(f"PDF extraction halted: {type(exc).__name__}: {exc}")
        return ExtractionOutput(
            title=detected_title,
            media_type="application/pdf",
            page_count=page_count,
            extractor_name="pdfplumber+pypdf",
            extractor_version=__version__,
            page_index_convention=PAGE_INDEX_CONVENTION,
            status="failed",
            warnings=warnings,
            security_flags=sorted(set(security_flags)),
            pages=pages_out,
            passages=passages_out,
            tables=tables_out,
            diagnostics={
                "total_captions_found": sum(len(pd["captions_found"]) for pd in page_diagnostics),
                "total_tables_extracted": len(tables_out),
                "total_rejections": sum(len(pd["rejections"]) for pd in page_diagnostics) + 1,
                "unparsed_captions": unparsed_captions,
                "page_diagnostics": page_diagnostics,
            },
        )

    _finalize_document_typed_scopes(tables_out)

    total_captions = sum(len(pd["captions_found"]) for pd in page_diagnostics)
    total_rejections = sum(len(pd["rejections"]) for pd in page_diagnostics)
    incomplete_tables = bool(unparsed_captions) or total_rejections > 0 or (total_captions > 0 and len(tables_out) == 0)

    status = "partial" if (any(p.text_status != "ok" for p in pages_out) or incomplete_tables) else "ok"
    diagnostics = {
        "total_captions_found": total_captions,
        "total_tables_extracted": len(tables_out),
        "total_rejections": total_rejections,
        "table_extraction_incomplete": incomplete_tables,
        "unparsed_captions": unparsed_captions,
        "page_diagnostics": page_diagnostics,
    }
    return ExtractionOutput(
        title=detected_title,
        media_type="application/pdf",
        page_count=page_count,
        extractor_name="pdfplumber+pypdf",
        extractor_version=__version__,
        page_index_convention=PAGE_INDEX_CONVENTION,
        status=status,
        warnings=warnings,
        security_flags=sorted(set(security_flags)),
        pages=pages_out,
        passages=passages_out,
        tables=tables_out,
        diagnostics=diagnostics,
    )


def _split_markdown_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_markdown_separator(line: str) -> bool:
    cells = _split_markdown_table_row(line)
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c.strip()) for c in cells)


def _extract_utf8_document(raw_bytes: bytes, path: Path, config: RuntimeConfig) -> ExtractionOutput:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return ExtractionOutput(
            title=path.stem,
            media_type="text/plain",
            page_count=0,
            extractor_name="utf8_markdown_parser",
            extractor_version=__version__,
            page_index_convention=PAGE_INDEX_CONVENTION,
            status="failed",
            warnings=[f"Invalid UTF-8 text encoding: {exc}"],
            diagnostics={"total_captions_found": 0, "total_tables_extracted": 0, "total_rejections": 1, "unparsed_captions": [], "page_diagnostics": []},
        )

    title = path.stem
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# "):
            title = s[2:].strip()
            break

    media_type = "text/markdown" if path.suffix.lower() in {".md", ".markdown"} else "text/plain"
    raw_pages = text.split("\f")
    if len(raw_pages) > config.max_pages:
        raw_pages = raw_pages[: config.max_pages]

    pages_out: list[ExtractedPage] = []
    passages_out: list[ExtractedPassage] = []
    tables_out: list[ExtractedTable] = []
    page_diagnostics: list[dict[str, Any]] = []
    unparsed_captions: list[dict[str, Any]] = []
    warnings: list[str] = []
    security_flags: list[str] = scan_text_for_security_flags(text)
    current_section: str | None = None
    prev_page_last_table: ExtractedTable | None = None

    for idx, page_txt in enumerate(raw_pages):
        pdf_page_index = idx + 1
        text_status, page_warnings = _classify_page_text(page_txt)
        printed_label = _detect_printed_page_label(page_txt)
        pages_out.append(
            ExtractedPage(
                pdf_page_index=pdf_page_index,
                printed_page_label=printed_label,
                text_status=text_status,
                char_count=len(page_txt.strip()),
                warnings=page_warnings,
            )
        )
        for w in page_warnings:
            warnings.append(f"Page {pdf_page_index}: {w}")

        lines = page_txt.splitlines()
        i = 0
        p_seq = 0
        t_seq = 0
        pending_caption: str | None = None
        para_buf: list[str] = []
        captions_found: list[dict[str, Any]] = []
        table_summaries: list[dict[str, Any]] = []
        page_rejections: list[dict[str, str]] = []
        candidates_count = 0
        page_last_table: ExtractedTable | None = None

        def flush_para() -> None:
            nonlocal p_seq, para_buf
            if para_buf:
                body = " ".join(para_buf).strip()
                if body:
                    passages_out.append(
                        ExtractedPassage(
                            pdf_page_index=pdf_page_index,
                            printed_page_label=printed_label,
                            section_label=current_section,
                            seq_index=p_seq,
                            text=body,
                            security_flags=scan_text_for_security_flags(body),
                        )
                    )
                    p_seq += 1
                para_buf = []

        while i < len(lines):
            line = lines[i]
            s = line.strip()
            if not s:
                flush_para()
                i += 1
                continue

            if s.startswith("#"):
                flush_para()
                current_section = s.lstrip("#").strip()
                i += 1
                continue

            if _is_real_table_caption(s.strip("*")) or s.lower().startswith("**table "):
                flush_para()
                if pending_caption is not None:
                    captions_found.append({"text": pending_caption, "bound": False})
                pending_caption = s.strip("*")
                i += 1
                continue

            if "|" in s and i + 1 < len(lines) and _is_markdown_separator(lines[i + 1]):
                flush_para()
                candidates_count += 1
                header_cells = _split_markdown_table_row(s)
                grid: list[list[str | None]] = [header_cells]
                i += 2
                while i < len(lines) and "|" in lines[i].strip() and lines[i].strip():
                    if _is_markdown_separator(lines[i]):
                        i += 1
                        continue
                    grid.append(_split_markdown_table_row(lines[i]))
                    i += 1
                empty_bboxes = [[None for _ in row] for row in grid]
                tbl, is_cont, build_rejs = _build_table_from_grid(
                    raw_grid=grid,
                    cell_bboxes=empty_bboxes,
                    table_bbox=None,
                    pdf_page_index=pdf_page_index,
                    printed_page_label=printed_label,
                    section_label=current_section,
                    caption=pending_caption,
                    table_seq=t_seq,
                    prior_passages=passages_out,
                    max_cells=config.max_table_cells,
                    strategy_used="markdown_pipe",
                    document_title=title,
                    prev_table=prev_page_last_table if t_seq == 0 else None,
                )
                page_rejections.extend(build_rejs)
                if pending_caption is not None:
                    captions_found.append({"text": pending_caption, "bound": tbl is not None})
                pending_caption = None
                if tbl is not None:
                    if not is_cont:
                        tables_out.append(tbl)
                    page_last_table = tbl
                    table_summaries.append(
                        {
                            "table_seq": tbl.table_seq,
                            "continued": is_cont,
                            "rows": len(tbl.rows),
                            "cols": len(tbl.headers),
                            "strategy": "markdown_pipe",
                            "caption": tbl.caption,
                        }
                    )
                    t_seq += 1
                continue

            para_buf.append(s)
            i += 1
        flush_para()

        if pending_caption is not None:
            captions_found.append({"text": pending_caption, "bound": False})

        for c in captions_found:
            if not c["bound"]:
                unparsed_captions.append(
                    {
                        "pdf_page_index": pdf_page_index,
                        "printed_page_label": printed_label,
                        "caption": c["text"],
                        "code": "UNPARSED_TABLE_CAPTION",
                    }
                )
                page_rejections.append(
                    {
                        "code": "UNPARSED_TABLE_CAPTION",
                        "reason": f"Caption '{c['text']}' on page {pdf_page_index} could not be bound to a valid table.",
                    }
                )
                warnings.append(
                    f"Page {pdf_page_index}: Unparsed table caption '{c['text']}' (UNPARSED_TABLE_CAPTION)."
                )

        prev_page_last_table = page_last_table
        page_diagnostics.append(
            {
                "pdf_page_index": pdf_page_index,
                "printed_page_label": printed_label,
                "captions_found": captions_found,
                "candidates_detected": candidates_count,
                "strategies_used": ["markdown_pipe"] if table_summaries else [],
                "tables_extracted": len(table_summaries),
                "table_summaries": table_summaries,
                "rejections": page_rejections,
            }
        )

    _finalize_document_typed_scopes(tables_out)

    total_captions = sum(len(pd["captions_found"]) for pd in page_diagnostics)
    total_rejections = sum(len(pd["rejections"]) for pd in page_diagnostics)
    incomplete_tables = bool(unparsed_captions) or total_rejections > 0 or (total_captions > 0 and len(tables_out) == 0)
    status = "partial" if (any(p.text_status != "ok" for p in pages_out) or incomplete_tables) else "ok"
    return ExtractionOutput(
        title=title,
        media_type=media_type,
        page_count=len(pages_out),
        extractor_name="utf8_markdown_parser",
        extractor_version=__version__,
        page_index_convention=PAGE_INDEX_CONVENTION,
        status=status,
        warnings=warnings,
        security_flags=sorted(set(security_flags)),
        pages=pages_out,
        passages=passages_out,
        tables=tables_out,
        diagnostics={
            "total_captions_found": total_captions,
            "total_tables_extracted": len(tables_out),
            "total_rejections": total_rejections,
            "table_extraction_incomplete": incomplete_tables,
            "unparsed_captions": unparsed_captions,
            "page_diagnostics": page_diagnostics,
        },
    )


def extract_document(raw_bytes: bytes, source_path: Path, config: RuntimeConfig) -> ExtractionOutput:
    """Dispatch extraction by file signature/extension while treating bytes as untrusted data."""
    if raw_bytes.startswith(b"%PDF-") or source_path.suffix.lower() == ".pdf":
        return _extract_pdf_document(raw_bytes, fallback_title=source_path.stem, config=config)
    return _extract_utf8_document(raw_bytes, path=source_path, config=config)
