"""Bundled Jet-A/air tabular thermodynamics for the F404 model (ADR-0018).

``air_jeta_f404.npz`` is a P/T-cropped copy of ``pycycle/thermo/tabular/air_jetA.pkl``
from NASA Glenn Research Center's pyCycle (Apache License 2.0), specifically
OpenMDAO/pyCycle PR #135 at commit ``45947075e6dc0970825ee3b2689adcdd0d141af4``
(24,598,581 bytes, SHA-256
``4e0578c2b13d5196c030e7c3aedee10224c9afb52fb24dddcabca11378390281``).

Exact slices kept (no re-interpolation):
- ``FAR``: ``[0:16]`` (0.0 to 0.05)
- ``P``: ``[78:178]`` (1,000.0 Pa to 6,422,325.42 Pa)
- ``T``: ``[16:141]`` (146.49 K to 2,823.59 K)
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
import hashlib
from importlib import resources
import math
from pathlib import Path

import numpy as np

F404_GAS_TABLE_FILENAME = "air_jeta_f404.npz"
F404_GAS_TABLE_PROPS = ("h", "S", "gamma", "Cp", "Cv", "rho", "R")
F404_GAS_TABLE_KEYS = ("FAR", "P", "T", *F404_GAS_TABLE_PROPS)

F404_GAS_TABLE_UNITS = {
    "FAR": "unitless",
    "P": "Pa",
    "T": "K",
    "h": "J/kg",
    "S": "J/(kg*K)",
    "gamma": "unitless",
    "Cp": "J/(kg*K)",
    "Cv": "J/(kg*K)",
    "rho": "kg/m**3",
    "R": "J/(kg*K)",
}
# Highest FAR the Rust solver may extrapolate the table to.
F404_GAS_TABLE_FAR_EXTRAP_LIMIT = 0.068

F404_GAS_TABLE_SOURCE_COMMIT = "45947075e6dc0970825ee3b2689adcdd0d141af4"
F404_GAS_TABLE_SOURCE_SIZE = 24_598_581
F404_GAS_TABLE_SOURCE_SHA256 = (
    "4e0578c2b13d5196c030e7c3aedee10224c9afb52fb24dddcabca11378390281"
)
F404_GAS_TABLE_P_SLICE = (78, 178)
F404_GAS_TABLE_T_SLICE = (16, 141)
F404_GAS_TABLE_SHA256 = (
    "57ea44d438199fe3f573e928d6bf2bac65c17c0e4ab29d421a1122c8f0c345be"
)
F404_GAS_TABLE_ATTRIBUTION = (
    "Cropped from NASA Glenn Research Center pyCycle PR #135 "
    "(commit 45947075e6dc0970825ee3b2689adcdd0d141af4, "
    "https://github.com/OpenMDAO/pyCycle/pull/135), Apache License 2.0."
)


def gas_table_sha256(spec: Mapping[str, np.ndarray]) -> str:
    """Return the canonical little-endian float64 SHA-256 digest of a table dict."""
    h = hashlib.sha256()
    for key in F404_GAS_TABLE_KEYS:
        arr = np.ascontiguousarray(spec[key], dtype="<f8")
        h.update(key.encode("utf-8"))
        h.update(arr.tobytes())
    return h.hexdigest()


@lru_cache(maxsize=1)
def load_f404_gas_table() -> dict[str, np.ndarray]:
    """Load the bundled F404 Jet-A/air gas table as a dict of read-only float64 arrays."""
    local_path = Path(__file__).resolve().with_name(F404_GAS_TABLE_FILENAME)
    if local_path.is_file():
        with np.load(local_path, allow_pickle=False) as data:
            return _extract_readonly_arrays(data)
    resource = resources.files(__package__).joinpath(F404_GAS_TABLE_FILENAME)
    with resources.as_file(resource) as path, np.load(path, allow_pickle=False) as data:
        return _extract_readonly_arrays(data)


def _extract_readonly_arrays(data) -> dict[str, np.ndarray]:
    table: dict[str, np.ndarray] = {}
    for key in F404_GAS_TABLE_KEYS:
        arr = np.ascontiguousarray(data[key], dtype=np.float64)
        arr.setflags(write=False)
        table[key] = arr
    return table


_F404_STATION_PREFIXES = (
    "fc.Fl_O:tot", "fc.Fl_O:stat",
    "inlet.Fl_O:tot", "inlet.Fl_O:stat",
    "fan.Fl_O:tot", "fan.Fl_O:stat",
    "hpc.Fl_O:tot", "hpc.Fl_O:stat",
    "burner.Fl_O:tot", "burner.Fl_O:stat",
    "hpt.Fl_O:tot", "hpt.Fl_O:stat",
    "lpt.Fl_O:tot", "lpt.Fl_O:stat",
    "mixer.Fl_O:tot", "mixer.Fl_O:stat",
    "afterburner.Fl_O:tot", "afterburner.Fl_O:stat",
    "mixed_nozz.Throat:stat", "mixed_nozz.Fl_O:stat",
)


def f404_gas_table_bounds() -> tuple[float, float, float, float]:
    """Return ``(P_min, P_max, T_min, T_max)`` in Pa and K from the loaded F404 table."""
    table = load_f404_gas_table()
    return (
        float(table["P"][0]),
        float(table["P"][-1]),
        float(table["T"][0]),
        float(table["T"][-1]),
    )


def uses_f404_gas_table(prob, pt: str) -> bool:
    """Return True if subsystem ``pt`` uses the bundled ``air_jeta_f404.npz`` table."""
    model = getattr(prob, "model", None)
    if model is None or not hasattr(model, "_get_subsystem"):
        return False
    sub = model._get_subsystem(pt)
    options = getattr(sub, "options", None)
    if options is None or "thermo_data" not in options:
        return False
    return options["thermo_data"] is load_f404_gas_table()


def out_of_table_pt(prob, pt: str):
    """Return ``(var_path, val, lo, hi, units)`` if a converged F404 station leaves the table.

    Applies only to subsystems whose ``thermo_data`` is ``load_f404_gas_table()``
    so custom ``CycleSpec`` models using another table are unaffected (ADR-0018).
    """
    if not uses_f404_gas_table(prob, pt):
        return None
    p_lo, p_hi, t_lo, t_hi = f404_gas_table_bounds()
    for station in _F404_STATION_PREFIXES:
        p_path = f"{pt}.{station}:P"
        try:
            p_val = float(np.asarray(prob.get_val(p_path, units="Pa")).item())
        except KeyError:
            continue
        if not (math.isfinite(p_val) and p_lo <= p_val <= p_hi):
            return (f"{station}:P", p_val, p_lo, p_hi, "Pa")
        t_path = f"{pt}.{station}:T"
        try:
            t_val = float(np.asarray(prob.get_val(t_path, units="degK")).item())
        except KeyError:
            continue
        if not (math.isfinite(t_val) and t_lo <= t_val <= t_hi):
            return (f"{station}:T", t_val, t_lo, t_hi, "K")
    return None
