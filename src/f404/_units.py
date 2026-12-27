"""Minimal local unit-conversion table for F404 outputs (ADR-0016, ADR-0019).

Replaces ``openmdao.utils.units`` in ``f404.studio.sensitivities`` and shares
one table with ``f404.backend`` so neither depends on OpenMDAO at import time.
"""

from __future__ import annotations

import math
from typing import Mapping, Optional

_LBF = 4.4482216152605
_LBM = 0.45359237
_FT = 0.3048
_IN = 0.0254
_BTU = 1055.05585262
_HP = 745.6998715822702

# unit -> (dimension, SI scale, zero offset in unit's own scale before multiplying by SI scale)
UNITS: dict[str, tuple[str, float, float]] = {
    "lbf": ("force", _LBF, 0.0),
    "N": ("force", 1.0, 0.0),
    "kN": ("force", 1e3, 0.0),
    "lbm/s": ("mass flow", _LBM, 0.0),
    "lbm/h": ("mass flow", _LBM / 3600.0, 0.0),
    "kg/s": ("mass flow", 1.0, 0.0),
    "kg/h": ("mass flow", 1.0 / 3600.0, 0.0),
    "lbm/h/lbf": ("TSFC", _LBM / 3600.0 / _LBF, 0.0),
    "lbm/(lbf*h)": ("TSFC", _LBM / 3600.0 / _LBF, 0.0),
    "lbm/(h*lbf)": ("TSFC", _LBM / 3600.0 / _LBF, 0.0),
    "kg/h/N": ("TSFC", 1.0 / 3600.0, 0.0),
    "kg/s/N": ("TSFC", 1.0, 0.0),
    "psi": ("pressure", _LBF / _IN**2, 0.0),
    "lbf/inch**2": ("pressure", _LBF / _IN**2, 0.0),
    "Pa": ("pressure", 1.0, 0.0),
    "kPa": ("pressure", 1e3, 0.0),
    "bar": ("pressure", 1e5, 0.0),
    "degR": ("temperature", 5.0 / 9.0, 0.0),
    "degF": ("temperature", 5.0 / 9.0, 459.67),
    "degK": ("temperature", 1.0, 0.0),
    "K": ("temperature", 1.0, 0.0),
    "degC": ("temperature", 1.0, 273.15),
    "rpm": ("speed", math.pi / 30.0, 0.0),
    "rad/s": ("speed", 1.0, 0.0),
    "inch**2": ("area", _IN**2, 0.0),
    "ft**2": ("area", _FT**2, 0.0),
    "cm**2": ("area", 1e-4, 0.0),
    "m**2": ("area", 1.0, 0.0),
    "ft/s": ("velocity", _FT, 0.0),
    "m/s": ("velocity", 1.0, 0.0),
    "ft": ("length", _FT, 0.0),
    "m": ("length", 1.0, 0.0),
    "hp": ("power", _HP, 0.0),
    "W": ("power", 1.0, 0.0),
    "kW": ("power", 1e3, 0.0),
    "Btu/s": ("power", _BTU, 0.0),
    "ft*lbf/(lbm*degR)": ("gas constant", _FT * _LBF / (_LBM * (5.0 / 9.0)), 0.0),
    "Btu/(lbm*degR)": ("gas constant", _BTU / (_LBM * (5.0 / 9.0)), 0.0),
    "Btu/lbm/degR": ("gas constant", _BTU / (_LBM * (5.0 / 9.0)), 0.0),
    "J/(kg*K)": ("gas constant", 1.0, 0.0),
    "Btu/lbm": ("specific energy", _BTU / _LBM, 0.0),
    "J/kg": ("specific energy", 1.0, 0.0),
    "kJ/kg": ("specific energy", 1e3, 0.0),
}


def valid_units(units: str) -> bool:
    """Return True if ``units`` is a supported F404 unit string."""
    return isinstance(units, str) and units in UNITS


def affine_conversion(from_units: str, to_units: str) -> tuple[float, float]:
    """Return ``(scale, shift)`` such that ``scale * val + shift`` converts ``from_units`` to ``to_units``."""
    if from_units == to_units:
        return 1.0, 0.0
    if from_units not in UNITS:
        raise ValueError(f"unknown units {from_units!r}; supported: {sorted(UNITS)}")
    if to_units not in UNITS:
        raise ValueError(f"unknown units {to_units!r}; supported: {sorted(UNITS)}")
    from_dim, from_si, from_zero = UNITS[from_units]
    to_dim, to_si, to_zero = UNITS[to_units]
    if from_dim != to_dim:
        raise ValueError(f"cannot convert from {from_units!r} ({from_dim}) to {to_units!r} ({to_dim})")
    scale = from_si / to_si
    return scale, scale * from_zero - to_zero


def unit_scale(from_units: str, to_units: str) -> float:
    """Linear derivative scale converting ``from_units`` to ``to_units``."""
    scale, _ = affine_conversion(from_units, to_units)
    return scale


def convert_units(value: float, from_units: str, to_units: str) -> float:
    """Convert scalar ``value`` from ``from_units`` to ``to_units``."""
    scale, shift = affine_conversion(from_units, to_units)
    return float(scale * value + shift)


def column_unit_conversion(
    column: str,
    units: Optional[str],
    column_units: Mapping[str, Optional[str]],
) -> tuple[float, float]:
    """``(scale, shift)`` converting ``column`` from its default unit to ``units``."""
    default = column_units.get(column)
    if units is None or units == default:
        return 1.0, 0.0
    if units not in UNITS:
        raise ValueError(
            f"unknown units {units!r} for output {column!r} with solver='rust'; "
            f"supported: {sorted(UNITS)}"
        )
    if default not in UNITS or UNITS[default][0] != UNITS[units][0]:
        raise ValueError(f"cannot convert output {column!r} from {default!r} to {units!r}")
    return affine_conversion(default, units)
