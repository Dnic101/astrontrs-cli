"""Versioned typed condition slot schema, alias registry, and scope-resolution helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

ALIAS_REGISTRY_VERSION = "1.0.0"

OPERATING_MODE_ALIASES: dict[str, str] = {
    "dc": "dc",
    "d.c.": "dc",
    "direct current": "dc",
    "direct-current": "dc",
    "dc mode": "dc",
    "continuous dc": "dc",
    "pulsed": "pulsed",
    "pulse": "pulsed",
    "pulse-modulated": "pulsed",
    "pulse modulated": "pulsed",
    "pulsed mode": "pulsed",
    "pulsed-mode": "pulsed",
    "microwave": "microwave",
    "ecr": "microwave",
    "microwave ecr": "microwave",
    "microwave-ecr": "microwave",
    "rf": "rf",
    "radio frequency": "rf",
    "radio-frequency": "rf",
    "cw": "cw",
    "continuous": "cw",
    "continuous wave": "cw",
    "continuous-wave": "cw",
    "steady state": "steady_state",
    "steady-state": "steady_state",
    "idle": "idle",
    "standby": "idle",
}

PROPELLANT_ALIASES: dict[str, str] = {
    "xenon": "xenon",
    "xe": "xenon",
    "krypton": "krypton",
    "kr": "krypton",
    "argon": "argon",
    "ar": "argon",
    "iodine": "iodine",
    "i2": "iodine",
    "bismuth": "bismuth",
    "bi": "bismuth",
    "cesium": "cesium",
    "cs": "cesium",
    "mercury": "mercury",
    "hg": "mercury",
    "nitrogen": "nitrogen",
    "n2": "nitrogen",
    "helium": "helium",
    "he": "helium",
    "hydrogen": "hydrogen",
    "h2": "hydrogen",
}

GENERIC_DEVICE_WORDS = {
    "table", "figure", "section", "appendix", "performance", "thruster",
    "ion", "hall", "engine", "propulsion", "electric", "power", "high",
    "low", "data", "summary", "characteristics", "test", "testing", "bench",
    "measurements", "measurement", "results", "result", "parameters",
    "comparison", "study", "report", "continued", "cont", "cont'd",
    "operating", "mode", "modes", "propellant", "nominal", "typical",
    "corrected", "flow", "rate", "thrust", "efficiency", "specific",
    "impulse", "the", "and", "for", "with", "under", "of", "in", "on", "at",
    "to", "from", "by", "using", "a", "an",
}

SCOPE_RANK: dict[str, int] = {
    "row": 4,
    "table": 3,
    "section": 2,
    "document": 1,
}

CONDITION_SLOT_HEADERS: dict[str, str] = {
    "operating_mode": "operating_mode",
    "mode": "operating_mode",
    "regime": "operating_mode",
    "propellant": "propellant",
    "gas": "propellant",
    "fuel": "propellant",
    "thruster": "thruster",
    "device": "thruster",
    "engine": "thruster",
    "power": "power",
    "flow_rate": "flow_rate",
    "throttle_point": "throttle_point",
    "throttle": "throttle_point",
    "set_point": "throttle_point",
    "operating_point": "throttle_point",
    "duty_cycle": "duty_cycle",
    "discharge_voltage": "discharge_voltage",
    "voltage": "voltage",
}


@dataclass(frozen=True)
class TypedConditionValue:
    """A single typed, scope-tagged condition value extracted from evidence."""

    slot: str
    canonical_value: str
    raw_text: str
    scope: str  # row | table | section | document
    source_locator: dict[str, Any] = field(default_factory=dict)
    unit: str | None = None
    normalized_value: float | None = None
    normalized_unit: str | None = None
    ambiguous: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "canonical_value": self.canonical_value,
            "raw_text": self.raw_text,
            "scope": self.scope,
            "source_locator": self.source_locator,
            "unit": self.unit,
            "normalized_value": self.normalized_value,
            "normalized_unit": self.normalized_unit,
            "ambiguous": self.ambiguous,
        }


def find_mode_aliases_in_text(text: str) -> list[tuple[str, str]]:
    """Return all (canonical_mode, matched_raw_phrase) pairs found at word boundaries."""
    low = text.lower()
    found: list[tuple[str, str]] = []
    seen_canon: set[str] = set()
    for alias in sorted(OPERATING_MODE_ALIASES.keys(), key=len, reverse=True):
        pat = rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
        m = re.search(pat, low)
        if m:
            canon = OPERATING_MODE_ALIASES[alias]
            if canon not in seen_canon:
                seen_canon.add(canon)
                found.append((canon, text[m.start() : m.end()]))
    return found


def find_propellant_aliases_in_text(text: str) -> list[tuple[str, str]]:
    """Return all (canonical_propellant, matched_raw_phrase) pairs found at word boundaries."""
    low = text.lower()
    found: list[tuple[str, str]] = []
    seen_canon: set[str] = set()
    for alias in sorted(PROPELLANT_ALIASES.keys(), key=len, reverse=True):
        # Avoid matching 2-letter element symbols inside unrelated acronyms unless exact word token
        pat = rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
        m = re.search(pat, low)
        if m:
            canon = PROPELLANT_ALIASES[alias]
            if canon not in seen_canon:
                seen_canon.add(canon)
                found.append((canon, text[m.start() : m.end()]))
    return found


def extract_device_tokens(text: str) -> list[str]:
    """Extract candidate thruster/device identifier tokens from a caption or title."""
    cleaned = re.sub(r"^\s*Table\s+(?:[IVXLCDM]+|\d+(?:\.\d+)?)[\.:\u2014\u2013-]?\s*", "", text, flags=re.IGNORECASE)
    tokens: list[str] = []
    for raw_tok in re.findall(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", cleaned):
        low = raw_tok.lower()
        if low in GENERIC_DEVICE_WORDS:
            continue
        if low in OPERATING_MODE_ALIASES or low in PROPELLANT_ALIASES:
            continue
        if len(low) < 2 and not low.isdigit():
            continue
        if low not in tokens:
            tokens.append(low)
    return tokens


def canonicalize_slot_value(slot: str, raw_text: str) -> str:
    """Normalize a raw cell or qualifier string for a typed slot."""
    cleaned = re.sub(r"\s+", " ", raw_text).strip()
    low = cleaned.lower()
    if slot == "operating_mode":
        if low in OPERATING_MODE_ALIASES:
            return OPERATING_MODE_ALIASES[low]
        matches = find_mode_aliases_in_text(cleaned)
        if len(matches) == 1:
            return matches[0][0]
        return low
    if slot == "propellant":
        if low in PROPELLANT_ALIASES:
            return PROPELLANT_ALIASES[low]
        matches = find_propellant_aliases_in_text(cleaned)
        if len(matches) == 1:
            return matches[0][0]
        return low
    return low


def extract_scope_conditions(
    text: str,
    scope: str,
    locator: dict[str, Any],
) -> dict[str, TypedConditionValue]:
    """Extract typed condition slots from a caption, section label, or title string."""
    if not text or not text.strip():
        return {}
    out: dict[str, TypedConditionValue] = {}

    modes = find_mode_aliases_in_text(text)
    if len(modes) == 1:
        canon, raw_m = modes[0]
        out["operating_mode"] = TypedConditionValue(
            slot="operating_mode",
            canonical_value=canon,
            raw_text=raw_m,
            scope=scope,
            source_locator=locator,
        )
    elif len(modes) > 1:
        # Caption/title mentions multiple rival modes without distinguishing individual rows
        out["operating_mode"] = TypedConditionValue(
            slot="operating_mode",
            canonical_value="|".join(m[0] for m in modes),
            raw_text=", ".join(m[1] for m in modes),
            scope=scope,
            source_locator=locator,
            ambiguous=True,
        )

    props = find_propellant_aliases_in_text(text)
    if len(props) == 1:
        canon, raw_p = props[0]
        out["propellant"] = TypedConditionValue(
            slot="propellant",
            canonical_value=canon,
            raw_text=raw_p,
            scope=scope,
            source_locator=locator,
        )
    elif len(props) > 1:
        out["propellant"] = TypedConditionValue(
            slot="propellant",
            canonical_value="|".join(p[0] for p in props),
            raw_text=", ".join(p[1] for p in props),
            scope=scope,
            source_locator=locator,
            ambiguous=True,
        )

    dev_toks = extract_device_tokens(text)
    if dev_toks:
        out["thruster"] = TypedConditionValue(
            slot="thruster",
            canonical_value=" ".join(dev_toks),
            raw_text=text.strip(),
            scope=scope,
            source_locator=locator,
        )
    return out


def resolve_row_typed_conditions(
    row_slot_values: dict[str, TypedConditionValue],
    table_slots: dict[str, TypedConditionValue],
    section_slots: dict[str, TypedConditionValue],
    document_slots: dict[str, TypedConditionValue],
    document_declared_slots: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Resolve effective typed conditions for a row enforcing row > table > section > document.

    A document-level slot may satisfy a slot ONLY if no row or table in that document
    declares any value for that slot.
    """
    doc_declared = document_declared_slots or set()
    resolved: dict[str, dict[str, Any]] = {}

    all_slots = (
        set(row_slot_values.keys())
        | set(table_slots.keys())
        | set(section_slots.keys())
        | set(document_slots.keys())
    )
    for slot in sorted(all_slots):
        if slot == "thruster" and slot not in row_slot_values:
            # Device/thruster identity may combine table caption, section, and document title
            # when no row-level Thruster column is present, preserving each scope's locator.
            parts_raw: list[str] = []
            parts_canon: list[str] = []
            scopes_used: list[str] = []
            locators: list[dict[str, Any]] = []
            for sc_name, sc_map in (("table", table_slots), ("section", section_slots), ("document", document_slots)):
                if slot in sc_map:
                    parts_canon.append(sc_map[slot].canonical_value)
                    parts_raw.append(sc_map[slot].raw_text)
                    scopes_used.append(sc_name)
                    locators.append(sc_map[slot].source_locator)
            if parts_canon:
                resolved[slot] = TypedConditionValue(
                    slot="thruster",
                    canonical_value=" ".join(parts_canon),
                    raw_text=" | ".join(parts_raw),
                    scope="+".join(scopes_used),
                    source_locator={"sources": locators},
                ).to_dict()
            continue

        chosen: TypedConditionValue | None = None
        if slot in row_slot_values:
            chosen = row_slot_values[slot]
        elif slot in table_slots:
            chosen = table_slots[slot]
        elif slot in section_slots:
            chosen = section_slots[slot]
        elif slot in document_slots and slot not in doc_declared:
            chosen = document_slots[slot]

        if chosen is not None:
            resolved[slot] = chosen.to_dict()
    return resolved
