"""Pint-backed dimensional analysis, unit parsing, and SI normalization."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN

import pint

ureg = pint.UnitRegistry()
ureg.define("sccm = centimeter ** 3 / minute")

SI_UNIT_BY_DIMENSION: dict[str, str] = {
    "[power]": "W",
    "[mass] * [length] ** 2 / [time] ** 3": "W",
    "[force]": "N",
    "[mass] * [length] / [time] ** 2": "N",
    "[mass] / [time]": "kg/s",
    "[time]": "s",
    "[length]": "m",
    "[mass]": "kg",
    "[velocity]": "m/s",
    "[length] / [time]": "m/s",
    "[current]": "A",
    "[electric_potential]": "V",
    "[mass] * [length] ** 2 / [current] / [time] ** 3": "V",
    "[pressure]": "Pa",
    "[mass] / [length] / [time] ** 2": "Pa",
    "dimensionless": "dimensionless",
}

PARAMETER_SYNONYMS: dict[str, str] = {
    "power": "power",
    "input power": "power",
    "thruster power": "power",
    "beam power": "power",
    "p": "power",
    "thrust": "thrust",
    "force": "thrust",
    "f": "thrust",
    "flow rate": "flow_rate",
    "mass flow": "flow_rate",
    "mass flow rate": "flow_rate",
    "propellant flow": "flow_rate",
    "propellant flow rate": "flow_rate",
    "mdot": "flow_rate",
    "efficiency": "efficiency",
    "total efficiency": "efficiency",
    "thruster efficiency": "efficiency",
    "eta": "efficiency",
    "specific impulse": "specific_impulse",
    "isp": "specific_impulse",
    "discharge voltage": "discharge_voltage",
    "voltage": "voltage",
    "operating mode": "operating_mode",
    "mode": "operating_mode",
    "propellant": "propellant",
}

DEFAULT_UNIT_BY_PARAMETER: dict[str, str] = {
    "efficiency": "dimensionless",
}

UNIT_CLEAN_RE = re.compile(r"\s+")
NUMERIC_CELL_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r"(?:\s*(?:±|\+/-)\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?))?"
    r"(?:\s*([A-Za-zµμ%°/^*²³0-9_-]+))?\s*$"
)
BLANK_TOKENS = {"", "-", "\u2014", "\u2013", "n/a", "na", "none", "tbd", "unknown"}


class IncompatibleUnitError(ValueError):
    """Raised when attempting to convert between incompatible physical dimensions."""


@dataclass(frozen=True)
class ParsedHeader:
    """Structured header metadata extracted from a table column header."""

    raw_header: str
    clean_label: str
    parameter_name: str
    printed_unit: str | None


@dataclass(frozen=True)
class ConversionResult:
    """Result of converting a quantity to a target unit."""

    input_value: float
    input_unit: str
    output_value: float
    output_unit: str
    dimension: str
    scale_factor: float
    exact_decimal_str: str


@dataclass(frozen=True)
class NormalizedQuantity:
    """Normalized physical quantity parsed from raw table or passage text."""

    raw_text: str
    raw_value: float | None
    raw_unit: str | None
    inferred_unit: str | None
    inferred_unit_basis: str | None
    normalized_value: float | None
    normalized_unit: str | None
    dimension: str | None
    uncertainty_text: str | None
    is_blank: bool
    provenance: tuple[str, ...]


def normalize_unit_token(unit_str: str | None) -> str | None:
    """Clean a printed unit token into a Pint-compatible unit string."""
    if unit_str is None:
        return None
    cleaned = UNIT_CLEAN_RE.sub("", unit_str).strip()
    if not cleaned:
        return None
    if cleaned in {"%", "percent"}:
        return "percent"
    cleaned = cleaned.replace("μ", "u").replace("µ", "u")
    if cleaned.lower() in {"dimensionless", "unitless"}:
        return "dimensionless"
    return cleaned


def is_valid_unit(unit_str: str | None) -> bool:
    """Return True if Pint recognizes the unit string."""
    norm = normalize_unit_token(unit_str)
    if norm is None:
        return False
    if norm == "dimensionless":
        return True
    try:
        ureg.parse_units(norm)
        return True
    except Exception:
        return False


def canonicalize_parameter_name(label: str) -> str:
    """Map a cleaned column or parameter label to a canonical parameter identifier."""
    low = re.sub(r"[^a-z0-9\s]+", " ", label.lower())
    low = UNIT_CLEAN_RE.sub(" ", low).strip()
    if low in PARAMETER_SYNONYMS:
        return PARAMETER_SYNONYMS[low]
    for key, canonical in PARAMETER_SYNONYMS.items():
        if key in low.split() or (len(key) > 3 and key in low):
            return canonical
    return re.sub(r"\s+", "_", low) if low else "unknown_parameter"


def parse_header(raw_header: str) -> ParsedHeader:
    """Parse a printed column header into label, canonical parameter name, and unit.

    Examples:
        'Power, kW' -> ('Power', 'power', 'kW')
        'Flow Rate,\\nmg/s' -> ('Flow Rate', 'flow_rate', 'mg/s')
        'Thrust (mN)' -> ('Thrust', 'thrust', 'mN')
        'Specific\\nImpulse' -> ('Specific Impulse', 'specific_impulse', None)
    """
    collapsed = UNIT_CLEAN_RE.sub(" ", raw_header).strip()
    if not collapsed:
        return ParsedHeader(raw_header=raw_header, clean_label="", parameter_name="unknown", printed_unit=None)

    # Pattern 1: "Label, unit"
    if "," in collapsed:
        parts = [p.strip() for p in collapsed.rsplit(",", 1)]
        if len(parts) == 2 and is_valid_unit(parts[1]):
            label = parts[0]
            return ParsedHeader(
                raw_header=raw_header,
                clean_label=label,
                parameter_name=canonicalize_parameter_name(label),
                printed_unit=normalize_unit_token(parts[1]),
            )

    # Pattern 2: "Label (unit)" or "Label [unit]"
    bracket_match = re.match(r"^(.*?)\s*[\(\[]([^\)\]]+)[\)\]]\s*$", collapsed)
    if bracket_match:
        label, cand_unit = bracket_match.group(1).strip(), bracket_match.group(2).strip()
        if is_valid_unit(cand_unit):
            return ParsedHeader(
                raw_header=raw_header,
                clean_label=label,
                parameter_name=canonicalize_parameter_name(label),
                printed_unit=normalize_unit_token(cand_unit),
            )

    return ParsedHeader(
        raw_header=raw_header,
        clean_label=collapsed,
        parameter_name=canonicalize_parameter_name(collapsed),
        printed_unit=None,
    )


def get_dimension_str(unit_str: str) -> str:
    """Return a canonical Pint dimensionality string for a unit."""
    norm = normalize_unit_token(unit_str)
    if norm == "dimensionless" or norm is None:
        return "dimensionless"
    qty = ureg.Quantity(1, norm)
    dim = str(qty.dimensionality)
    if dim == "dimensionless":
        return "dimensionless"
    return dim


def resolve_si_unit(unit_str: str) -> str:
    """Determine the canonical SI target unit for a given unit."""
    norm = normalize_unit_token(unit_str)
    if norm is None or norm == "dimensionless":
        return "dimensionless"
    qty = ureg.Quantity(1, norm)
    dim = str(qty.dimensionality)
    if dim in SI_UNIT_BY_DIMENSION:
        return SI_UNIT_BY_DIMENSION[dim]
    base = qty.to_base_units()
    return f"{base.units:~}"


def convert_value(value: float, from_unit: str, to_unit: str) -> ConversionResult:
    """Convert a numeric value between units, rejecting incompatible dimensions."""
    src = normalize_unit_token(from_unit)
    dst = normalize_unit_token(to_unit)
    if src is None or dst is None:
        raise IncompatibleUnitError(f"Cannot convert with missing unit: {from_unit!r} -> {to_unit!r}")

    if src == "dimensionless" and dst == "dimensionless":
        return ConversionResult(
            input_value=float(value),
            input_unit="dimensionless",
            output_value=float(value),
            output_unit="dimensionless",
            dimension="dimensionless",
            scale_factor=1.0,
            exact_decimal_str=str(Decimal(str(value))),
        )

    try:
        src_qty = ureg.Quantity(1.0, src)
        dst_qty = ureg.Quantity(1.0, dst)
    except Exception as exc:
        raise IncompatibleUnitError(f"Unrecognized unit in conversion ({from_unit!r} -> {to_unit!r}): {exc}") from exc

    if src_qty.dimensionality != dst_qty.dimensionality:
        dim_names = {
            "[mass] * [length] / [time] ** 2": "force",
            "[mass] * [length] ** 2 / [time] ** 3": "power",
            "[mass] / [time]": "mass flow rate",
            "[time]": "time",
            "[length]": "length",
            "[mass]": "mass",
            "[length] / [time]": "velocity",
            "[current]": "electric current",
            "[mass] * [length] ** 2 / [current] / [time] ** 3": "electric potential",
            "[mass] / [length] / [time] ** 2": "pressure",
        }
        s_dim = str(src_qty.dimensionality)
        d_dim = str(dst_qty.dimensionality)
        s_lbl = f"{dim_names[s_dim]}: {s_dim}" if s_dim in dim_names else s_dim
        d_lbl = f"{dim_names[d_dim]}: {d_dim}" if d_dim in dim_names else d_dim
        raise IncompatibleUnitError(
            f"Incompatible physical dimensions: cannot convert '{from_unit}' "
            f"({s_lbl}) to '{to_unit}' ({d_lbl})."
        )

    # Compute conversion factor via Pint and apply via Decimal when finite to avoid binary float drift.
    factor_float = float(ureg.Quantity(1.0, src).to(dst).magnitude)
    try:
        dec_val = Decimal(str(value))
        dec_factor = Decimal(f"{factor_float:.15g}")
        dec_out = (dec_val * dec_factor).normalize()
        out_float = float(dec_out)
        if dec_out == 0:
            exact_str = "0"
        elif Decimal("1e-6") <= abs(dec_out) < Decimal("1e12"):
            exact_str = format(dec_out, "f")
            if "." in exact_str:
                exact_str = exact_str.rstrip("0").rstrip(".")
        else:
            exact_str = str(dec_out)
    except (InvalidOperation, ValueError):
        out_float = float(ureg.Quantity(value, src).to(dst).magnitude)
        exact_str = str(out_float)

    return ConversionResult(
        input_value=float(value),
        input_unit=src,
        output_value=out_float,
        output_unit=dst,
        dimension=str(src_qty.dimensionality),
        scale_factor=factor_float,
        exact_decimal_str=exact_str,
    )


def parse_cell_quantity(
    raw_text: str,
    header: ParsedHeader,
    inferred_unit: str | None = None,
    inferred_unit_basis: str | None = None,
) -> NormalizedQuantity:
    """Parse a table cell into a normalized scientific quantity without turning blanks into 0."""
    stripped = raw_text.strip()
    if stripped.lower() in BLANK_TOKENS:
        provenance = ("tbd",) if stripped.lower() == "tbd" else ("unknown",)
        return NormalizedQuantity(
            raw_text=raw_text,
            raw_value=None,
            raw_unit=header.printed_unit,
            inferred_unit=inferred_unit,
            inferred_unit_basis=inferred_unit_basis,
            normalized_value=None,
            normalized_unit=None,
            dimension=get_dimension_str(header.printed_unit) if header.printed_unit else None,
            uncertainty_text=None,
            is_blank=True,
            provenance=provenance,
        )

    match = NUMERIC_CELL_RE.match(stripped)
    if not match:
        # Non-numeric categorical operating condition (e.g., "DC", "Microwave ECR")
        return NormalizedQuantity(
            raw_text=raw_text,
            raw_value=None,
            raw_unit=header.printed_unit,
            inferred_unit=None,
            inferred_unit_basis=None,
            normalized_value=None,
            normalized_unit=None,
            dimension=None,
            uncertainty_text=None,
            is_blank=False,
            provenance=("published",),
        )

    val = float(match.group(1))
    unc_str = match.group(2)
    cell_unit = normalize_unit_token(match.group(3)) if match.group(3) and is_valid_unit(match.group(3)) else None

    effective_printed_unit = cell_unit or header.printed_unit
    eff_inferred_unit = None
    eff_basis = None
    provenance = ["published", "measured"]

    if effective_printed_unit is None:
        if inferred_unit is not None:
            eff_inferred_unit = normalize_unit_token(inferred_unit)
            eff_basis = inferred_unit_basis
            provenance.append("inferred")
        elif header.parameter_name in DEFAULT_UNIT_BY_PARAMETER:
            eff_inferred_unit = DEFAULT_UNIT_BY_PARAMETER[header.parameter_name]
            eff_basis = f"Standard dimensionless definition for '{header.clean_label}'."
            provenance.append("inferred")

    unit_for_norm = effective_printed_unit or eff_inferred_unit
    if unit_for_norm is not None:
        si_unit = resolve_si_unit(unit_for_norm)
        conv = convert_value(val, unit_for_norm, si_unit)
        norm_val: float | None = conv.output_value
        norm_unit: str | None = conv.output_unit
        dim: str | None = conv.dimension
    else:
        norm_val = val
        norm_unit = None
        dim = None

    return NormalizedQuantity(
        raw_text=raw_text,
        raw_value=val,
        raw_unit=effective_printed_unit,
        inferred_unit=eff_inferred_unit,
        inferred_unit_basis=eff_basis,
        normalized_value=norm_val,
        normalized_unit=norm_unit,
        dimension=dim,
        uncertainty_text=f"±{unc_str}" if unc_str else None,
        is_blank=False,
        provenance=tuple(provenance),
    )


def round_sig_figs(value: float, sig_figs: int = 4) -> float:
    """Round a non-zero float to N significant figures using half-even rounding."""
    if value == 0.0 or not math.isfinite(value):
        return value
    magnitude = math.floor(math.log10(abs(value)))
    decimals = sig_figs - 1 - magnitude
    quant = Decimal(10) ** (-decimals)
    return float(Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_EVEN))
