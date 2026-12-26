"""Export pinned om-pycycle tables, US 1976 atmosphere, and maps for benchmarks.

Writes generated files to ``benchmarks/.cache/`` (git-ignored) and verifies
bit-for-bit float64 preservation on reload.
"""

import argparse
import hashlib
import json
from pathlib import Path
import pickle

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_PYCYCLE_VERSION = "4.4.1"
PROPS = ["h", "S", "gamma", "Cp", "Cv", "rho", "R"]
UNITS = {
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
ATTRIBUTION = (
    "Derived from NASA Glenn Research Center pyCycle 4.4.1 "
    "(https://github.com/OpenMDAO/pyCycle), Apache License 2.0."
)


def _spec_sha256(spec) -> str:
    h = hashlib.sha256()
    for key in ("FAR", "P", "T", *PROPS):
        arr = np.ascontiguousarray(spec[key], dtype="<f8")
        h.update(key.encode("utf-8"))
        h.update(arr.tobytes())
    return h.hexdigest()


def export_gtgas(
    spec,
    out_path: Path,
    pycycle_version: str,
    *,
    label: str,
    source_library: str | None = None,
    attribution: str = ATTRIBUTION,
    test_only: bool = False,
) -> None:
    from cycle_solver.tables import load_gas_table, write_gtgas

    values = np.stack([np.asarray(spec[p], dtype="<f8") for p in PROPS], axis=-1)
    src_sha = _spec_sha256(spec)
    write_gtgas(
        out_path,
        far=spec["FAR"],
        p=spec["P"],
        t=spec["T"],
        values=values,
        properties=PROPS,
        units=UNITS,
        source_library=source_library or f"om-pycycle ({label})",
        source_version=pycycle_version,
        source_sha256=src_sha,
        far_extrap_limit=0.068,
        attribution=attribution,
        test_only=test_only,
    )
    loaded = load_gas_table(out_path)
    assert np.array_equal(loaded.far_axis(), np.asarray(spec["FAR"], dtype="<f8")), "FAR mismatch"
    assert np.array_equal(loaded.p_axis(), np.asarray(spec["P"], dtype="<f8")), "P mismatch"
    assert np.array_equal(loaded.t_axis(), np.asarray(spec["T"], dtype="<f8")), "T mismatch"
    assert np.array_equal(
        loaded.values_flat(), np.ascontiguousarray(values, dtype="<f8").ravel()
    ), "values mismatch"
    print(f"Wrote {out_path} ({out_path.stat().st_size:,} bytes, grid={loaded.grid_sizes}, bit-exact)")


def _export_map_bundle(out_path: Path, map_specs) -> None:
    maps = {
        "format_version": 1,
        "attribution": ATTRIBUTION,
        "maps": {},
    }
    for name, kind, m in map_specs:
        def _to_2d(values):
            arr = np.asarray(values, dtype=float)
            if arr.ndim == 3:
                # Select default alphaMap slice (index 0) explicitly.
                arr = arr[0]
            if arr.ndim != 2:
                raise ValueError(f"expected 2-D or 3-D map table for {name}, got shape {arr.shape}")
            return arr.tolist()

        entry = {
            "kind": kind,
            "alpha_slice": 0,
            "defaults": {k: float(v) for k, v in m.defaults.items()},
            "axes": {p["name"]: np.asarray(p["values"], dtype=float).tolist() for p in m.param_data},
            "tables": {p["name"]: _to_2d(p["values"]) for p in m.output_data},
        }
        if hasattr(m, "RlineStall"):
            entry["rline_stall"] = float(m.RlineStall)
        maps["maps"][name] = entry
    out_path.write_text(json.dumps(maps), encoding="utf-8")
    print(f"Wrote {out_path} ({out_path.stat().st_size:,} bytes)")


def export_all(
    out_dir: Path,
    *,
    allow_version_mismatch: bool = False,
    pycycle_repo: Path = None,
) -> None:
    import pycycle
    import pycycle.api as pyc
    from pycycle.constants import AIR_JETA_TAB_SPEC
    from pycycle.elements.US1976 import P_interp, T_interp, USatm1976Data as A

    if pycycle.__version__ != EXPECTED_PYCYCLE_VERSION and not allow_version_mismatch:
        raise RuntimeError(
            f"Expected om-pycycle=={EXPECTED_PYCYCLE_VERSION}, found {pycycle.__version__}. "
            "Pass --allow-version-mismatch to override."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    export_gtgas(
        AIR_JETA_TAB_SPEC,
        out_dir / "air_jeta_full.gtgas",
        pycycle.__version__,
        label="AIR_JETA_TAB_SPEC",
    )

    from f404.gas_table import (
        F404_GAS_TABLE_ATTRIBUTION,
        F404_GAS_TABLE_FILENAME,
        F404_GAS_TABLE_SOURCE_COMMIT,
        load_f404_gas_table,
    )

    export_gtgas(
        load_f404_gas_table(),
        out_dir / "air_jeta_f404.gtgas",
        f"pr135-{F404_GAS_TABLE_SOURCE_COMMIT[:12]}",
        label=F404_GAS_TABLE_FILENAME,
        source_library=f"f404 ({F404_GAS_TABLE_FILENAME})",
        attribution=F404_GAS_TABLE_ATTRIBUTION,
    )

    coarse_pkl = Path(pycycle.__file__).parent / "thermo" / "tabular" / "air_jetA_coarse.pkl"
    if coarse_pkl.is_file():
        with coarse_pkl.open("rb") as fh:
            coarse_spec = pickle.load(fh)
        export_gtgas(
            coarse_spec,
            out_dir / "air_jeta_coarse.gtgas",
            pycycle.__version__,
            label="air_jetA_coarse.pkl",
        )

    atm = {
        "format_version": 1,
        "source": f"om-pycycle=={pycycle.__version__} USatm1976Data (Apache 2.0)",
        "alt": A.alt.astype(float).tolist(),
        "T_c": T_interp.c.astype(float).ravel().tolist(),
        "P_c": P_interp.c.astype(float).ravel().tolist(),
    }
    atm_path = out_dir / "atm_us1976.json"
    atm_path.write_text(json.dumps(atm), encoding="utf-8")
    print(f"Wrote {atm_path} ({atm_path.stat().st_size:,} bytes)")

    _export_map_bundle(
        out_dir / "turbojet_maps.json",
        (("AXI5", "compressor", pyc.AXI5), ("LPT2269", "turbine", pyc.LPT2269)),
    )
    _export_map_bundle(
        out_dir / "f404_maps.json",
        (
            ("AXI5", "compressor", pyc.AXI5),
            ("HPCMap", "compressor", pyc.HPCMap),
            ("HPTMap", "turbine", pyc.HPTMap),
            ("LPTMap", "turbine", pyc.LPTMap),
        ),
    )

    if pycycle_repo is not None:
        import sys

        n3_dir = Path(pycycle_repo) / "example_cycles" / "N+3ref"
        if not n3_dir.is_dir():
            raise FileNotFoundError(f"N+3ref directory not found: {n3_dir}")
        sys.path.insert(0, str(n3_dir))
        try:
            import N3_Fan_map
            import N3_HPC_map
            import N3_HPT_map
            import N3_LPC_map
            import N3_LPT_map
        finally:
            sys.path.remove(str(n3_dir))
        _export_map_bundle(
            out_dir / "n3_maps.json",
            (
                ("FanMap", "compressor", N3_Fan_map.FanMap),
                ("LPCMap", "compressor", N3_LPC_map.LPCMap),
                ("HPCMap", "compressor", N3_HPC_map.HPCMap),
                ("HPTMap", "turbine", N3_HPT_map.HPTMap),
                ("LPTMap", "turbine", N3_LPT_map.LPTMap),
            ),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "benchmarks" / ".cache",
        help="Directory for exported .gtgas and JSON files",
    )
    parser.add_argument(
        "--allow-version-mismatch",
        action="store_true",
        help="Allow exporting from an om-pycycle version other than the pinned one",
    )
    parser.add_argument(
        "--pycycle-repo",
        type=Path,
        default=None,
        help="Optional path to an OpenMDAO/pyCycle checkout to also export n3_maps.json",
    )
    args = parser.parse_args()
    export_all(
        args.out_dir,
        allow_version_mismatch=args.allow_version_mismatch,
        pycycle_repo=args.pycycle_repo,
    )


if __name__ == "__main__":
    main()
