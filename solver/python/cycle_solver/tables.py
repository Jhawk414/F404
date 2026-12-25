"""Versioned loaders and writers for gas tables, atmospheres, and maps."""

from dataclasses import dataclass
import hashlib
import json
import os
import struct
from pathlib import Path
from typing import Dict, Mapping, Optional, Sequence

import numpy as np

from cycle_solver._cycle_core import AtmosphereTable, GasTable

GAS_MAGIC = b"GTGA"
GAS_FORMAT_VERSION = 1
DEFAULT_ATTRIBUTION = (
    "Derived from NASA Glenn Research Center pyCycle (Apache License 2.0)."
)


@dataclass(frozen=True)
class ComponentMap:
    """2-D turbomachinery map ready for tracing onto a ``Program``."""

    name: str
    kind: str
    x: np.ndarray
    y: np.ndarray
    z: np.ndarray
    x_name: str
    y_name: str
    defaults: Mapping[str, float]
    rline_stall: Optional[float] = None
    attribution: str = DEFAULT_ATTRIBUTION


def write_gtgas(
    path: os.PathLike,
    *,
    far: Sequence[float],
    p: Sequence[float],
    t: Sequence[float],
    values: np.ndarray,
    properties: Sequence[str],
    units: Mapping[str, str],
    source_library: str,
    source_version: str,
    source_sha256: str,
    far_extrap_limit: float = 0.068,
    attribution: str = DEFAULT_ATTRIBUTION,
    test_only: bool = False,
) -> Path:
    """Write a ``.gtgas`` v1 binary gas table preserving float64 values bit-for-bit."""
    far_a = np.ascontiguousarray(far, dtype="<f8")
    p_a = np.ascontiguousarray(p, dtype="<f8")
    t_a = np.ascontiguousarray(t, dtype="<f8")
    val_a = np.ascontiguousarray(values, dtype="<f8")

    expected_shape = (far_a.size, p_a.size, t_a.size, len(properties))
    if val_a.shape != expected_shape:
        raise ValueError(
            f"values shape {val_a.shape} does not match expected {expected_shape}"
        )

    payload = far_a.tobytes() + p_a.tobytes() + t_a.tobytes() + val_a.tobytes()
    payload_sha256 = hashlib.sha256(payload).hexdigest()

    header = {
        "source_library": source_library,
        "source_version": source_version,
        "source_sha256": source_sha256,
        "payload_sha256": payload_sha256,
        "grid_sizes": [int(far_a.size), int(p_a.size), int(t_a.size)],
        "properties": list(properties),
        "units": dict(units),
        "far_extrap_limit": float(far_extrap_limit),
        "attribution": attribution,
        "test_only": bool(test_only),
    }
    header_bytes = json.dumps(header, sort_keys=True).encode("utf-8")

    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as fh:
        fh.write(GAS_MAGIC)
        fh.write(struct.pack("<II", GAS_FORMAT_VERSION, len(header_bytes)))
        fh.write(header_bytes)
        fh.write(payload)
    return out_path


def load_gas_table(path: Optional[os.PathLike] = None) -> GasTable:
    """Load a validated ``.gtgas`` file. Never falls back to a test fixture."""
    target = path if path is not None else os.environ.get("GAS_TABLE_PATH")
    if not target:
        raise FileNotFoundError(
            "No gas table path supplied (pass path=... or set GAS_TABLE_PATH). "
            "Generate a full table from pinned om-pycycle with:\n"
            "  python benchmarks/export_pycycle_data.py"
        )
    p = Path(target)
    if not p.is_file():
        raise FileNotFoundError(
            f"Gas table file not found: {p}. "
            "Generate a full table from pinned om-pycycle with:\n"
            "  python benchmarks/export_pycycle_data.py"
        )
    return GasTable.from_file(str(p))


def load_atmosphere(path: os.PathLike) -> AtmosphereTable:
    """Load a validated US 1976 atmosphere spline JSON file."""
    return AtmosphereTable.from_file(str(Path(path)))


def load_maps(path: os.PathLike) -> Dict[str, ComponentMap]:
    """Load validated 2-D turbomachinery maps from JSON."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "maps" in raw:
        items = raw["maps"]
        top_attr = raw.get("attribution", DEFAULT_ATTRIBUTION)
    else:
        items = raw
        top_attr = DEFAULT_ATTRIBUTION

    out: Dict[str, ComponentMap] = {}
    for name, entry in items.items():
        axes = entry["axes"]
        tables = entry["tables"]
        kind = entry.get("kind") or ("compressor" if "RlineMap" in axes else "turbine")
        if kind == "compressor":
            x_name, y_name = "NcMap", "RlineMap"
            keys = ("WcMap", "effMap", "PRmap")
        elif kind == "turbine":
            x_name, y_name = "NpMap", "PRmap"
            keys = ("WpMap", "effMap")
        else:
            raise ValueError(f"unsupported map kind {kind!r} for map {name!r}")

        slices = []
        for k in keys:
            arr = np.asarray(tables[k], dtype=float)
            if arr.ndim == 3:
                arr = arr[0]
            slices.append(arr)
        z = np.ascontiguousarray(np.stack(slices, axis=-1), dtype=float)
        out[name] = ComponentMap(
            name=name,
            kind=kind,
            x=np.ascontiguousarray(axes[x_name], dtype=float),
            y=np.ascontiguousarray(axes[y_name], dtype=float),
            z=z,
            x_name=x_name,
            y_name=y_name,
            defaults=dict(entry.get("defaults", {})),
            rline_stall=entry.get("rline_stall"),
            attribution=entry.get("attribution", top_attr),
        )
    return out
