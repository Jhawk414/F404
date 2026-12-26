"""Solver backend protocol and optional Rust F404 backend (ADR-0016).

``pycycle`` stays the default backend through Wave 3. ``cycle_solver`` is
imported lazily only when ``solver="rust"`` is requested, so pure-Python
installs and ``uv sync`` do not require Rust.
"""

from __future__ import annotations

from importlib.metadata import version
import math
import os
from pathlib import Path
import re
from types import MappingProxyType, SimpleNamespace
from typing import Any, Mapping, NamedTuple, Optional, Protocol, Sequence, Union

import numpy as np

from f404.config import DesignInputs, PlaSchedule, axis
from f404.deck import Deck
from f404.engine_model import BOUND_TOL_FRAC
from f404.mp_cycle import AB_CD, AB_ETA, AB_K_M, DUCT_MN, HPC_MN
from f404.sweep_utils import (
    DECK_COLUMNS,
    DIAGNOSTIC_COLUMNS,
    F404_STUDIO_COLUMNS,
    FAILURE_COLUMN,
    STATIC_MN,
    _TARGET_TOL_DEGR,
    build_snake_sweep,
)

SUPPORTED_SOLVERS = ("pycycle", "rust")
REQUIRED_SOLVER_MIN = (0, 3, 0)
REQUIRED_SOLVER_MAX = (0, 4, 0)

# Exact filenames inside data_dir (ADR-0016 §1; never selected by globbing).
DEFAULT_GAS_TABLE_NAME = "air_jeta_full.gtgas"
ATMOSPHERE_FILENAME = "atm_us1976.json"
F404_MAPS_FILENAME = "f404_maps.json"

_R_CONV = 5.380320456  # J/(kg*K) per ft*lbf/(lbm*degR)
_TSTD_DEGR = 518.67
_PSTD_PSI = 14.696

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")

# Map canonical F404 deck column names -> Rust Solution variable names.
_RUST_VAR_MAP = {
    "Fn": "Fn",
    "Fg": "Fg",
    "TSFC": "TSFC",
    "W": "W",
    "BPR": "BPR",
    "FAR_core": "burner.FAR",
    "FAR_ab": "FAR_ab",
    "OPR": "OPR",
    "fan_PR": "fan.PR",
    "hpc_PR": "hpc.PR",
    "hpt_PR": "hpt.PR",
    "lpt_PR": "lpt.PR",
    "T4": "burner.Tt",
    "T7": "afterburner.Tt",
    "LP_Nmech": "LPN",
    "HP_Nmech": "HPN",
    "Wf_core": "Wf_core",
    "Wf_ab": "Wf_ab",
    "A8": "nozz.A8",
    "Ps_amb": "fc.Ps",
    "F_ram": "F_ram",
    "Tt2": "inlet.Tt",
    "Pt2": "inlet.Pt",
    "fan_Rline": "fan.Rline",
    "fan_Nc": "fan.Nc",
    "fan_Wc": "fan.Wc",
    "fan_eff": "fan.eff",
    "fan_SMN": "fan.SMN",
    "fan_SMW": "fan.SMW",
    "hpc_Rline": "hpc.Rline",
    "hpc_Nc": "hpc.Nc",
    "hpc_Wc": "hpc.Wc",
    "hpc_eff": "hpc.eff",
    "hpc_SMN": "hpc.SMN",
    "hpc_SMW": "hpc.SMW",
    "Tt3": "hpc.Tt",
    "Pt3": "hpc.Pt",
    "Tt45": "hpt.Tt",
    "Tt5": "lpt.Tt",
    "Pt5": "lpt.Pt",
    "Tt6": "mixer_duct.Tt",
    "Pt6": "mixer_duct.Pt",
    "MN6": "mixer_duct.MN",
    "ab_dPqP": "afterburner.dPqP",
    "eta_burner": "burner.eta",
    "eta_ab": "afterburner.eta",
    "Pt7": "afterburner.Pt",
    "W7": "afterburner.W",
    "gamma7": "afterburner.gamma",
    "R7": "afterburner.R",
    "nozz_PR": "nozz.PR",
    "A9": "nozz.A9",
    "MN9": "nozz.MN9",
    "Ps9": "fc.Ps",
    "V9": "nozz.V9",
    "Ps3": "hpc.Ps",
}

# Default units of each named output, and the units RustBackend can convert to:
# unit -> (dimension, SI scale, zero offset).
_COLUMN_UNITS = {
    **{c: spec[1] for c, spec in {**DECK_COLUMNS, **F404_STUDIO_COLUMNS}.items() if not callable(spec)},
    "TSFC": "lbm/h/lbf",
}
_LBF = 4.4482216152605
_LBM = 0.45359237
_UNITS = {
    "lbf": ("force", _LBF, 0.0),
    "N": ("force", 1.0, 0.0),
    "kN": ("force", 1e3, 0.0),
    "lbm/s": ("mass flow", _LBM, 0.0),
    "lbm/h": ("mass flow", _LBM / 3600.0, 0.0),
    "kg/s": ("mass flow", 1.0, 0.0),
    "kg/h": ("mass flow", 1.0 / 3600.0, 0.0),
    "lbm/h/lbf": ("TSFC", _LBM / 3600.0 / _LBF, 0.0),
    "kg/h/N": ("TSFC", 1.0 / 3600.0, 0.0),
    "kg/s/N": ("TSFC", 1.0, 0.0),
    "psi": ("pressure", _LBF / 0.0254**2, 0.0),
    "Pa": ("pressure", 1.0, 0.0),
    "kPa": ("pressure", 1e3, 0.0),
    "bar": ("pressure", 1e5, 0.0),
    "degR": ("temperature", 5.0 / 9.0, 0.0),
    "degF": ("temperature", 5.0 / 9.0, 459.67),
    "degK": ("temperature", 1.0, 0.0),
    "degC": ("temperature", 1.0, 273.15),
    "rpm": ("speed", math.pi / 30.0, 0.0),
    "rad/s": ("speed", 1.0, 0.0),
    "inch**2": ("area", 0.0254**2, 0.0),
    "ft**2": ("area", 0.3048**2, 0.0),
    "cm**2": ("area", 1e-4, 0.0),
    "m**2": ("area", 1.0, 0.0),
    "ft/s": ("velocity", 0.3048, 0.0),
    "m/s": ("velocity", 1.0, 0.0),
}

# Map coordinates per component: (component, map name, x variable, y variable).
_MAP_AXES = (
    ("fan", "AXI5", "NcMap", "Rline"),
    ("hpc", "HPCMap", "NcMap", "Rline"),
    ("hpt", "HPTMap", "NpMap", "PRmap"),
    ("lpt", "LPTMap", "NpMap", "PRmap"),
)
_KNOT_RTOL = 1e-9

_RUST_OD_OUTPUT_COLUMNS = tuple(c for c in _RUST_VAR_MAP if c not in F404_STUDIO_COLUMNS)


def _parse_version(version_str: str) -> tuple[int, int, int]:
    m = _VERSION_RE.match(version_str.strip())
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _import_cycle_solver():
    """Lazily import ``cycle_solver`` and verify its pre-1.0 version contract."""
    install_hint = (
        "Install a prebuilt wheel from the solver_ci.yml workflow artifact, "
        "or build locally from solver/ with maturin."
    )
    try:
        import cycle_solver  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            f"solver='rust' requires the optional cycle_solver extension, which is not installed. "
            f"{install_hint}"
        ) from exc

    ver_str = getattr(cycle_solver, "__version__", "0.0.0")
    ver = _parse_version(ver_str)
    if not (REQUIRED_SOLVER_MIN <= ver < REQUIRED_SOLVER_MAX):
        lo = ".".join(map(str, REQUIRED_SOLVER_MIN))
        hi = ".".join(map(str, REQUIRED_SOLVER_MAX))
        raise RuntimeError(
            f"solver='rust' requires cycle_solver >={lo},<{hi}, found {ver_str!r}. "
            f"{install_hint}"
        )
    return cycle_solver


def _resolve_rust_data_paths(
    data_dir: Optional[Union[str, Path]],
    gas_table: Optional[Union[str, Path]],
) -> tuple[Path, Path, Path]:
    """Resolve exact ``(gas_path, atm_path, maps_path)`` without globbing."""
    export_hint = (
        "Generate these files from a repository checkout with:\n"
        "  python benchmarks/export_pycycle_data.py"
    )
    raw_dir = data_dir if data_dir is not None else os.environ.get("F404_DATA_DIR")
    raw_gas = gas_table if gas_table is not None else os.environ.get("F404_GAS_TABLE")

    if not raw_dir:
        raise FileNotFoundError(
            "solver='rust' requires data_dir=... (--data-dir) or F404_DATA_DIR pointing to a directory "
            f"containing {DEFAULT_GAS_TABLE_NAME}, {ATMOSPHERE_FILENAME}, and {F404_MAPS_FILENAME}. "
            f"{export_hint}"
        )
    d = Path(raw_dir)
    gas_path = Path(raw_gas) if raw_gas else (d / DEFAULT_GAS_TABLE_NAME)
    atm_path = d / ATMOSPHERE_FILENAME
    maps_path = d / F404_MAPS_FILENAME

    for label, p in (
        ("gas table", gas_path),
        ("atmosphere table", atm_path),
        ("F404 maps", maps_path),
    ):
        if not p.is_file():
            raise FileNotFoundError(
                f"Required {label} file not found: {p}. {export_hint}"
            )
    return gas_path, atm_path, maps_path


def _attach_solve_error_attrs(exc: Exception, err: Any) -> Exception:
    """Copy structured ``cycle_solver.SolveError`` fields onto an ``f404`` exception."""
    for attr in (
        "code",
        "component",
        "variable",
        "value",
        "lo",
        "hi",
        "reason",
        "iterations",
        "residual",
    ):
        if hasattr(err, attr):
            setattr(exc, attr, getattr(err, attr))
    return exc


def _check_saturated(
    values: Mapping[str, float],
    bounds: Mapping[str, tuple[Optional[float], Optional[float]]],
    *,
    unchecked_lower: frozenset[str] = frozenset(),
    tol_frac: float = 0.01,
) -> list[tuple[str, float, str, float]]:
    hits = []
    for name, (lo, hi) in bounds.items():
        if name not in values:
            continue
        val = float(values[name])
        if not math.isfinite(val):
            continue
        check_lo = None if name in unchecked_lower else lo
        if check_lo is not None and hi is not None:
            tol = tol_frac * (hi - check_lo)
            if val < check_lo + tol:
                hits.append((name, val, "lower", check_lo))
            elif val > hi - tol:
                hits.append((name, val, "upper", hi))
        elif check_lo is not None and val < check_lo:
            hits.append((name, val, "lower", check_lo))
        elif hi is not None and val > hi:
            hits.append((name, val, "upper", hi))
    return hits


def _off_table_token(off_map: Optional[Sequence[str]]) -> Optional[str]:
    """Encode Rust off-table flags into a lossless non-empty CSV token."""
    if off_map is None:
        return None
    if len(off_map) == 0:
        return "none"
    return ";".join(off_map)


def _dynamic_head(cs, g, m):
    m2 = m * m
    return 0.5 * g * m2 * (1.0 + 0.5 * (g - 1.0) * m2) ** (-1.0 * g / (g - 1.0))


def _flow_fn(cs, g):
    return cs.sqrt(g) * (2.0 / (g + 1.0)) ** ((g + 1.0) / (2.0 * (g - 1.0)))


def _eta_comb(cs, f, ref, eta_ref, b_exp):
    degr = 5.0 / 9.0
    return 1.0 - (1.0 - eta_ref) * (
        (f.W / ref[0]) * (ref[1] / f.P) ** 1.8 * cs.exp((ref[2] - f.T) / degr / 540.0)
    ) ** b_exp


def _build_f404_rust_program(
    cs,
    gas,
    atm,
    maps: Mapping[str, Any],
    inputs: DesignInputs,
    *,
    size: Optional[dict[str, Any]],
    wet: bool,
    design_bounds: Mapping[str, tuple[Optional[float], Optional[float]]],
    od_bounds: Mapping[str, tuple[Optional[float], Optional[float]]],
):
    """Trace the F404 mixed-flow afterburning turbofan onto ``cycle_solver``."""
    from cycle_solver.engine import DEGR, FT, GAM, GC, PSI, RGAS, Flow, Var, maximum

    des = size is None
    e = cs.Engine("design" if des else ("wet" if wet else "dry"), gas, atm)
    c = cs.Cycle(e, size, design=des)

    alt = e.input("alt", 0.0)
    mn = e.input("MN", STATIC_MN)
    dts = e.input("dTs", 0.0)
    fc = e.flight(alt, mn, dts)

    fn_target = e.input("fn_target", float(inputs.fn_target)) if des else None
    t4_in = e.input("mil_Tt4", float(inputs.mil_Tt4)) if des else e.input("T4", float(inputs.mil_Tt4))
    fan_pr = e.input("fan_PR", float(inputs.fan_PR)) if des else None
    fan_eff = e.input("fan_eff", float(inputs.fan_eff)) if des else None
    hpc_pr = e.input("hpc_PR", float(inputs.hpc_PR)) if des else None
    hpc_eff = e.input("hpc_eff", float(inputs.hpc_eff)) if des else None
    hpt_eff = e.input("hpt_eff", float(inputs.hpt_eff)) if des else None
    lpt_eff = e.input("lpt_eff", float(inputs.lpt_eff)) if des else None
    lp_n_in = e.input("LP_Nmech", float(inputs.LP_Nmech)) if des else None
    hp_n_in = e.input("HP_Nmech", float(inputs.HP_Nmech)) if des else None

    ram_rec = e.input("ram_recovery", float(inputs.ram_recovery))
    inlet_dp = e.input("inlet_duct_dPqP", float(inputs.inlet_duct_dPqP))
    core_dp = e.input("splitter_core_duct_dPqP", float(inputs.splitter_core_duct_dPqP))
    hpt_dp = e.input("hpt_duct_dPqP", float(inputs.hpt_duct_dPqP))
    lpt_dp = e.input("lpt_duct_dPqP", float(inputs.lpt_duct_dPqP))
    byp_dp = e.input("bypass_duct_dPqP", float(inputs.bypass_duct_dPqP))
    mix_dp = e.input("mixer_duct_dPqP", float(inputs.mixer_duct_dPqP))
    cool1_frac = e.input("hpc_cool1_frac_W", float(inputs.hpc_cool1_frac_W))
    cool3_frac = e.input("bld3_cool3_frac_W", float(inputs.bld3_cool3_frac_W))
    hpx_hp = e.input("HPX", float(inputs.HPX))
    burner_eta_ref = e.input("burner_eff_ref", float(inputs.burner_eff_ref))
    burner_b = None if des else e.input("burner_eff_B", float(inputs.burner_eff_B))
    ab_eta_ref = e.input("ab_eff_ref", float(inputs.ab_eff_ref)) if wet else None
    ab_b = e.input("ab_eff_B", float(inputs.ab_eff_B)) if wet else None

    if des:
        w_lo, w_hi = design_bounds["W"]
        b_lo, b_hi = design_bounds["BPR"]
        f_lo, _ = design_bounds["FAR_core"]
        hp_lo, hp_hi = design_bounds["hpt_PR"]
        lp_lo, lp_hi = design_bounds["lpt_PR"]
        w_guess = 144.0 * float(inputs.fn_target) / 11000.0
        w_guess = float(np.clip(w_guess, w_lo * 1.02, w_hi * 0.98))
        pmix_guess = (
            _PSTD_PSI * float(inputs.ram_recovery) * (1.0 - float(inputs.inlet_duct_dPqP))
            * float(inputs.fan_PR) * (1.0 - float(inputs.bypass_duct_dPqP)) * 0.96
        )
        prh_guess = float(np.clip(2.6 * (float(inputs.hpc_PR) / 6.5) ** 0.4, hp_lo + 0.05, hp_hi - 0.05))
        prl_guess = float(np.clip(2.4 * (float(inputs.fan_PR) / 4.1) ** 0.3, lp_lo + 0.05, lp_hi - 0.05))
        W = e.unknown("W", w_guess, w_lo, w_hi)
        BPR = e.unknown("BPR", 0.65, b_lo, b_hi)
        FAR = e.unknown("FAR", 0.027, f_lo, 0.06)
        PRh = e.unknown("PRh", prh_guess, hp_lo, hp_hi)
        PRl = e.unknown("PRl", prl_guess, lp_lo, lp_hi)
        Pm = e.unknown("Pmix", pmix_guess, 5.0, 500.0)
        LPN, HPN = lp_n_in, hp_n_in
        Rf = Rh = None
        fan_kw = dict(PR=fan_pr, eff=fan_eff)
        hpc_kw = dict(PR=hpc_pr, eff=hpc_eff)
    else:
        x0 = size["x"]
        lp_n_corr = e.unknown("LPN_corr", x0["LPN_corr"], 500.0, 3.0e4)
        hp_n_corr = e.unknown("HPN_corr", x0["HPN_corr"], 500.0, 4.0e4)
        Rf = e.unknown("fan_R", x0["fan_R"], -20.0, 40.0)
        Rh = e.unknown("hpc_R", x0["hpc_R"], -20.0, 40.0)
        BPR = e.unknown("BPR", x0["BPR"], 0.05, 4.0)
        FAR = e.unknown("FAR", x0["FAR"], 1e-4, 0.06, 5e-3)
        PRh = e.unknown("PRh", x0["PRh"], 1.001, 8.0)
        PRl = e.unknown("PRl", x0["PRl"], 1.001, 8.0)
        Pm_ratio = e.unknown("Pmix_ratio", x0["Pmix_ratio"], 0.3, 1.5)
        W = None
        th = cs.sqrt(fc[3] / DEGR / _TSTD_DEGR)
        LPN = lp_n_corr * th
        HPN = hp_n_corr * th
        fan_kw = dict(Rline=Rf)
        hpc_kw = dict(Rline=Rh)

    e.scope = "inlet"
    f2 = c.show(e.total_T(W, 0.0, fc[4] * ram_rec, fc[3]))
    fd = c.duct("inlet_duct", f2, inlet_dp)
    f13, pf = c.compressor("fan", fd, LPN, maps["AXI5"], W_from_map=not des, **fan_kw)
    W_in = fd.W
    ram = W_in * (fc[1] / FT) / GC

    f_core, f_byp = c.split("splitter", f13, BPR)
    f25 = c.duct("core_duct", f_core, core_dp)
    f3, ph, b1 = c.compressor(
        "hpc",
        f25,
        HPN,
        maps["HPCMap"],
        bleed={"cool1": (cool1_frac, 0.5)},
        **hpc_kw,
    )
    c.begin("hpc")
    c.statics("hpc", f3, HPC_MN)  # Ps3
    f31, b3 = c.bleed_out("bld3", f3, {"cool3": cool3_frac})

    def _ref(name, q):
        return [c.scale(f"{name}.ref{i}", lambda z=z: z) for i, z in enumerate((q.W, q.P, q.T))]

    r3 = _ref("burner", f31)
    eta_b = burner_eta_ref if des else _eta_comb(cs, f31, r3, burner_eta_ref, burner_b)
    f4, wf = c.burner("burner", f31, FAR, 0.0, eta_b)

    f45, pt = c.turbine(
        "hpt",
        f4,
        HPN,
        maps["HPTMap"],
        PRh,
        eff=hpt_eff,
        bleed=[(*b3["cool3"], 1.0)],
    )
    f46 = c.duct("hpt_duct", f45, hpt_dp)
    f5, pl = c.turbine(
        "lpt",
        f46,
        LPN,
        maps["LPTMap"],
        PRl,
        eff=lpt_eff,
        bleed=[(*b1["cool1"], 1.0)],
    )
    f55 = c.duct("lpt_duct", f5, lpt_dp)

    f16 = c.duct("bypass_duct", f_byp, byp_dp)
    s16 = c.statics("bypass_duct", f16, DUCT_MN)
    A16 = Var(e, e.names["bypass_duct.area"])
    Pm_val = Pm if des else (Pm_ratio * f16.P / PSI)

    fm, _sm = c.mixer("mixer", f55, f16, s16, A16, Pm_val)
    f6 = c.duct("mixer_duct", fm, mix_dp)
    _s6 = c.statics("mixer_duct", f6, DUCT_MN)
    r6 = _ref("ab", f6) if (des or wet) else None

    e.scope = "afterburner"
    mn6 = Var(e, e.names["mixer_duct.MN"])
    g6, r6_gas = e.props(f6.far, f6.P, f6.T, GAM, RGAS)
    q_dyn = _dynamic_head(cs, g6, AB_K_M * mn6)
    loss_dry = q_dyn * AB_CD
    wfa = e.const(0.0)
    if wet:
        t7_cmd = e.input("T7", float(inputs.max_Tt7))
        fa_ab = e.unknown("FAR_ab", 0.04, 0.0, 0.06, 1e-3)
        tt7_eff = maximum(t7_cmd * DEGR, f6.T)
        loss = q_dyn * (AB_CD + AB_ETA * (tt7_eff / f6.T - 1.0))
        eta_a = _eta_comb(cs, f6, r6, ab_eta_ref, ab_b)
        f7, wfa = c.burner("afterburner", f6, fa_ab, loss, eta_a)
        e.residual("T7 target", f7.T / tt7_eff - 1.0)
    else:
        loss = loss_dry
        fa_ab = e.const(0.0)
        f7 = c.duct("afterburner", f6, loss)
    g7, r7_gas = e.props(f7.far, f7.P, f7.T, GAM, RGAS)
    e.scope = "afterburner"
    e.name(gamma=g7, R=r7_gas / _R_CONV)
    if not wet:
        e.name(dPqP=loss)

    fg, a8 = c.nozzle("nozz", f7, fc[0])
    a8_dsn = c.scale("A8", lambda: a8)

    e.scope = e.title
    fn = fg - ram
    opr = Var(e, e.names["fan.PR"]) * Var(e, e.names["hpc.PR"])
    e.name(
        Fn=fn,
        Fg=fg,
        F_ram=ram,
        OPR=opr,
        Wf_core=wf,
        Wf_ab=wfa,
        TSFC=(wf + wfa) * 3600.0 / fn,
        HPN=HPN,
        LPN=LPN,
    )
    if not des:
        e.name(W=W_in, Pmix=Pm_val)
    if not wet:
        e.name(FAR_ab=fa_ab)
    if des:
        e.residual("thrust target", fn / fn_target - 1.0)
        e.residual("mixer pressure ratio", f55.P / f16.P - 1.0)
    else:
        if wet:
            law = (
                a8_dsn
                * (f7.W / f6.W)
                * cs.sqrt(r7_gas * f7.T / (r6_gas * f6.T))
                * _flow_fn(cs, g6)
                / _flow_fn(cs, g7)
                * (1.0 - loss_dry)
                / (1.0 - loss)
            )
        else:
            law = a8_dsn
        e.residual("nozzle area", a8 / law - 1.0)

    e.residual("T4 target", f4.T / (t4_in * DEGR) - 1.0)
    e.residual("LP shaft power", pl / (-pf) - 1.0)
    e.residual("HP shaft power", (pt - hpx_hp) / (-ph) - 1.0)
    _name_flow_stall_margin(e, "fan", maps["AXI5"])
    _name_flow_stall_margin(e, "hpc", maps["HPCMap"])
    return e.finish(), c


def _name_flow_stall_margin(e, comp: str, cmap) -> None:
    """Name ``<comp>.SMW``, pyCycle's constant-flow stall margin (percent).

    The stall line gives PR as a function of map flow. It is traced as a map that
    is flat in its second axis, because ``map2`` extrapolates and
    ``Engine.schedule()`` raises outside its table.
    """
    from cycle_solver.engine import Var

    k = list(cmap.y).index(cmap.rline_stall)
    pr = cmap.z[:, k, 2]
    line = SimpleNamespace(
        x=np.ascontiguousarray(cmap.z[:, k, 0]),
        y=np.array([0.0, 1.0]),
        z=np.stack([pr, pr], axis=1)[:, :, None],
    )
    e.scope = comp
    pr_stall = e.map2(line, Var(e, e.names[f"{comp}.WcMap"]), e.const(0.0), flag=False)
    e.name(SMW=(pr_stall / Var(e, e.names[f"{comp}.PRmap"]) - 1.0) * 100.0)
    e.scope = e.title


def _extract_canonical(sol) -> dict[str, float]:
    """Read the F404 deck columns and ``Ps3`` from a ``cycle_solver.Solution``."""
    return {
        col: float(sol[name]) if name in sol.names else math.nan
        for col, name in _RUST_VAR_MAP.items()
    }


def _format_points(points: Mapping[str, tuple[Mapping[str, float], Any]]) -> str:
    """Table of every named output, one column per ``{title: (values, solution)}``."""
    lines = [f"{'output':<11}{'units':<20}" + "".join(f"{title:>14}" for title in points)]
    for name in _RUST_VAR_MAP:
        cells = (vals[name] for vals, _ in points.values())
        lines.append(
            f"{name:<11}{_COLUMN_UNITS.get(name) or '':<20}"
            + "".join(f"{'-' if math.isnan(v) else format(v, '.6g'):>14}" for v in cells)
        )
    lines += [
        f"{title}: outside the tables at {', '.join(sol.off_map)}"
        for title, (_, sol) in points.items() if sol.off_map
    ]
    return "\n".join(lines)


def _check_field_names(cycle, names: Sequence[str]) -> None:
    """Reject inputs that Rust cannot vary: it has no raw OpenMDAO paths."""
    models = (cycle.inputs_model, cycle.schedules_model)
    fields = {name for model in models if model is not None for name in model.model_fields}
    unknown = [name for name in names if name not in fields]
    if unknown:
        raise ValueError(
            f"unknown input(s) {unknown} with solver='rust', which has no OpenMDAO paths; "
            f"supported: {sorted(fields)}"
        )


def _unit_conversion(column: str, units: Optional[str]) -> tuple[float, float]:
    """``(scale, shift)`` such that ``scale * value + shift`` is ``column`` in ``units``."""
    default = _COLUMN_UNITS.get(column)
    if units is None or units == default:
        return 1.0, 0.0
    if units not in _UNITS:
        raise ValueError(
            f"unknown units {units!r} for output {column!r} with solver='rust'; "
            f"supported: {sorted(_UNITS)}"
        )
    if default not in _UNITS or _UNITS[default][0] != _UNITS[units][0]:
        raise ValueError(f"cannot convert output {column!r} from {default!r} to {units!r}")
    _, from_si, from_zero = _UNITS[default]
    _, to_si, to_zero = _UNITS[units]
    scale = from_si / to_si
    return scale, scale * from_zero - to_zero


def _interior_knot(grid, x: float) -> Optional[int]:
    """Index of the interior grid line that ``x`` sits on, if any."""
    i = int(np.argmin(np.abs(grid - x)))
    on_line = abs(grid[i] - x) <= _KNOT_RTOL * abs(x)
    return i if on_line and 0 < i < len(grid) - 1 else None


def _slope_changes(grid, z, i: int) -> bool:
    """Whether the table ``z`` (first axis ``grid``) changes slope at line ``i``."""
    below = (z[i] - z[i - 1]) / (grid[i] - grid[i - 1])
    above = (z[i + 1] - z[i]) / (grid[i + 1] - grid[i])
    return not np.allclose(below, above, rtol=1e-9, atol=0.0)


def _command_slopes(engine, mode: str, power: float, name: str) -> tuple[float, float]:
    """``(dT4_cmd, dT7_cmd) / d(name)`` from ``resolve_command()``, without a solve.

    A PLA difference stays in the schedule segment of the unperturbed point, so it
    is one-sided at a landmark (ADR-0017 §1).
    """
    models = {"inputs": engine.inputs, "schedules": engine.schedules}
    owner = "inputs" if name in type(engine.inputs).model_fields else "schedules"
    x0 = float(getattr(models[owner], name))
    h = 1e-6 * max(abs(x0), 1.0)

    def segment(sch):
        return mode == "pla" and (power <= sch.mil_pla, power < sch.min_ab_pla)

    def command(x):
        m = {**models, owner: models[owner].model_copy(update={name: x})}
        if segment(m["schedules"]) != segment(engine.schedules):
            return None
        try:
            cmd = engine.cycle.resolve_command(power, m["inputs"], mode, m["schedules"])
        except ValueError:  # the step left the schedule's PLA range
            return None
        return np.array([cmd.row_fields["T4_cmd"], cmd.row_fields["T7_cmd"]])

    lo, mid, hi = command(x0 - h), command(x0), command(x0 + h)
    if lo is None and hi is None:
        raise ValueError(f"cannot differentiate the power command with respect to {name!r}")
    slope = (mid - lo) / h if hi is None else (hi - mid) / h if lo is None else (hi - lo) / (2.0 * h)
    return float(slope[0]), float(slope[1])


class PointResult(NamedTuple):
    """Outputs, and optional derivatives, of one ``DESIGN`` or off-design point."""

    y: np.ndarray
    converged: bool = True
    failure: Optional[str] = None
    J: Optional[np.ndarray] = None  # [output, input]
    needs_fd: Optional[np.ndarray] = None  # entries of J the backend has no derivative for
    linear_solves: int = 0
    knots: Mapping[str, float] = MappingProxyType({})  # table axis -> grid line under the point


class SolverBackend(Protocol):
    """Contract shared by ``PyCycleBackend`` and ``RustBackend`` (ADR-0016)."""

    name: str

    def design(self, inputs, *, schedules=None, cycle=None, verbose=False): ...

    def sweep(
        self,
        engine,
        *,
        mode=None,
        mach=None,
        alt=None,
        dts=None,
        throttle=None,
        pla=None,
        out_dir=None,
        verbose=False,
        diagnostics=False,
    ) -> Deck: ...

    def run_point(
        self,
        engine,
        *,
        mode=None,
        alt,
        mach,
        dts,
        throttle=None,
        pla=None,
        verbose=False,
        diagnostics=False,
    ) -> dict[str, Any]: ...

    def evaluate_point(
        self,
        engine,
        point,
        outputs: Sequence[tuple[str, Optional[str]]],
        wrt: Optional[Sequence[str]] = None,
        *,
        derived: Optional[Mapping[str, Any]] = None,
    ) -> PointResult:
        """Evaluate ``(name, units)`` outputs at ``point``, with derivatives if ``wrt`` is given.

        ``point`` is ``"DESIGN"`` or a mapping of ``run_point()`` arguments.
        """
        ...

    def design_values(self, engine, keys: Sequence[str]) -> dict[str, float]: ...

    def mil_values(self, engine, keys: Sequence[str]) -> dict[str, float]: ...

    def anchor_values(self, engine, keys: Sequence[str]) -> dict[str, float]: ...

    def get_prob(self, engine): ...

    def restore_anchor(self, engine) -> None: ...

    def versions(self) -> dict[str, str]: ...


class PyCycleBackend:
    """Thin wrapper over the existing OpenMDAO/pyCycle solver (zero behavior change)."""

    name = "pycycle"

    def design(self, inputs, *, schedules=None, cycle=None, verbose=False):
        from f404.problems import F404_CYCLE, _solve_pycycle

        cyc = F404_CYCLE if cycle is None else cycle
        return _solve_pycycle(inputs, verbose, schedules, cycle=cyc)

    def sweep(
        self,
        engine,
        *,
        mode=None,
        mach=None,
        alt=None,
        dts=None,
        throttle=None,
        pla=None,
        out_dir=None,
        verbose=False,
        diagnostics=False,
    ) -> Deck:
        from f404.sweep_full_envelope import (
            DEFAULT_ALTS,
            DEFAULT_DTS,
            DEFAULT_MACHS,
            _sweep_pycycle,
        )

        return _sweep_pycycle(
            engine,
            mode=mode,
            mach=DEFAULT_MACHS if mach is None else mach,
            alt=DEFAULT_ALTS if alt is None else alt,
            dts=DEFAULT_DTS if dts is None else dts,
            throttle=throttle,
            pla=pla,
            out_dir=out_dir,
            verbose=verbose,
            diagnostics=diagnostics,
        )

    def run_point(
        self,
        engine,
        *,
        mode=None,
        alt,
        mach,
        dts,
        throttle=None,
        pla=None,
        verbose=False,
        diagnostics=False,
    ) -> dict[str, Any]:
        if (throttle is None) == (pla is None):
            raise ValueError("pass exactly one of throttle or pla")
        deck = self.sweep(
            engine,
            mode=mode,
            mach=[mach],
            alt=[alt],
            dts=[dts],
            throttle=None if throttle is None else [throttle],
            pla=None if pla is None else [pla],
            verbose=verbose,
            diagnostics=diagnostics,
        )
        return deck[0]

    def evaluate_point(self, engine, point, outputs, wrt=None, *, derived=None) -> PointResult:
        from f404.studio.sensitivities import _evaluate_pycycle_point

        return _evaluate_pycycle_point(engine, point, outputs, wrt, derived or {})

    def design_values(self, engine, keys: Sequence[str]) -> dict[str, float]:
        from f404.sweep_utils import _scalar

        prob = engine.prob
        return {
            k: _scalar(prob.get_val(f"DESIGN.{DECK_COLUMNS[k][0]}", units=DECK_COLUMNS[k][1]))
            for k in keys
        }

    def mil_values(self, engine, keys: Sequence[str]) -> dict[str, float]:
        if engine.mil_snapshot is None:
            raise ValueError("Engine does not have a saved dry-mil snapshot")
        return {k: float(engine.mil_snapshot[k]) for k in keys}

    def anchor_values(self, engine, keys: Sequence[str]) -> dict[str, float]:
        from f404.sweep_utils import _scalar

        prob = engine.prob
        od = prob.model.od_pt
        return {
            k: _scalar(prob.get_val(f"{od}.{DECK_COLUMNS[k][0]}", units=DECK_COLUMNS[k][1]))
            for k in keys
        }

    def get_prob(self, engine):
        return engine._prob

    def restore_anchor(self, engine) -> None:
        from f404.problems import _od_outputs

        _od_outputs(engine._prob)[:] = engine.anchor

    def versions(self) -> dict[str, str]:
        return {"om-pycycle": version("om-pycycle")}


class RustBackend:
    """Selectable Rust F404 solver backend implementing ADR-0016."""

    name = "rust"

    def __init__(
        self,
        *,
        data_dir: Optional[Union[str, Path]] = None,
        gas_table: Optional[Union[str, Path]] = None,
    ) -> None:
        self._cs = _import_cycle_solver()
        gas_path, atm_path, maps_path = _resolve_rust_data_paths(data_dir, gas_table)
        self.gas_path = gas_path
        self.atm_path = atm_path
        self.maps_path = maps_path
        self._gas = self._cs.load_gas_table(gas_path)
        self.gas_table_sha256 = self._gas.payload_sha256
        self._atm = self._cs.load_atmosphere(atm_path)
        self._maps = self._cs.load_maps(maps_path)

    def _map_design_error(self, err, *, stage: str):
        from f404.problems import (
            AnchorConvergenceError,
            DesignConvergenceError,
            InfeasibleDesignError,
            OffTableError,
        )

        code = getattr(err, "code", "")
        msg = str(err)
        var = getattr(err, "variable", "") or ""
        if code == "off_map":
            return _attach_solve_error_attrs(OffTableError(msg), err)
        if stage in ("mil", "anchor"):
            label = "SLS dry-mil anchor" if stage == "mil" else "SLS max-AB anchor"
            return _attach_solve_error_attrs(
                AnchorConvergenceError(f"{label} failed: {msg}"), err
            )
        if code == "bad_input":
            return _attach_solve_error_attrs(InfeasibleDesignError(msg), err)
        if code == "at_bound":
            rev_map = {rname: cname for cname, rname in _RUST_VAR_MAP.items()}
            rev_map["fan.W"] = "W"
            canon = rev_map.get(var)
            sat = (f"balance.{canon}",) if canon else ()
            return _attach_solve_error_attrs(
                InfeasibleDesignError(msg, saturated=sat), err
            )
        return _attach_solve_error_attrs(DesignConvergenceError(msg), err)

    def _size_state_from_design(self, c_des, sol_des) -> dict[str, Any]:
        sizes: dict[str, Any] = c_des.sizes(sol_des)
        tt2 = sol_des["inlet.Tt"]
        rt = math.sqrt(tt2 / _TSTD_DEGR)
        sizes["N"] = (sol_des["LPN"], sol_des["HPN"])
        sizes["x"] = {
            "BPR": sol_des["BPR"],
            "FAR": sol_des["FAR"],
            "PRh": sol_des["PRh"],
            "PRl": sol_des["PRl"],
            "LPN_corr": sol_des["LPN"] / rt,
            "HPN_corr": sol_des["HPN"] / rt,
            "Pmix_ratio": sol_des["Pmix"] / sol_des["bypass_duct.Pt"],
            "fan_R": float(self._maps["AXI5"].defaults["RlineMap"]),
            "hpc_R": float(self._maps["HPCMap"].defaults["RlineMap"]),
        }
        return sizes

    def design(self, inputs, *, schedules=None, cycle=None, verbose=False):
        from f404.problems import (
            Engine,
            F404CycleSpec,
            F404_CYCLE,
            InfeasibleDesignError,
            MaxTt7TooLowError,
            MAX_AB_FN,
            MAX_Tt7,
            _DESIGN_CLIP_TOL,
        )

        cyc = F404_CYCLE if cycle is None else cycle
        if type(cyc) is not F404CycleSpec:
            raise NotImplementedError(
                f"solver='rust' does not have a Rust builder for custom cycle {cyc.name!r}. "
                "Use solver='pycycle' or register a Rust builder."
            )

        design_bounds = cyc.design_bounds(inputs)
        od_bounds = cyc.od_bounds(inputs)

        # 1. DESIGN sizing point (strict=True per ADR-0015/0016).
        e_des, c_des = _build_f404_rust_program(
            self._cs,
            self._gas,
            self._atm,
            self._maps,
            inputs,
            size=None,
            wet=False,
            design_bounds=design_bounds,
            od_bounds=od_bounds,
        )
        sol_des = None
        last_err = None
        base_x0 = np.array(e_des.x0, dtype=float)
        alt_guesses = [
            base_x0,
            base_x0 * np.array([1.0, 0.85, 1.0, 1.0, 1.0, 1.02]),
            base_x0 * np.array([1.0, 1.25, 1.0, 0.95, 1.05, 1.03]),
            base_x0 * np.array([1.05, 0.70, 0.95, 1.05, 0.95, 1.01]),
        ]
        for idx, x_try in enumerate(alt_guesses):
            try:
                sol_des = e_des.solve(x0=None if idx == 0 else x_try, strict=True)
                break
            except self._cs.SolveError as err:
                last_err = err
                if getattr(err, "code", "") not in ("domain", "at_bound", "not_converged", "singular"):
                    raise self._map_design_error(err, stage="design") from err
        if sol_des is None:
            raise self._map_design_error(last_err, stage="design") from last_err

        des_vals = _extract_canonical(sol_des)
        des_check_vals = dict(des_vals)
        des_check_vals["FAR_core"] = sol_des["FAR"]
        if "W" in design_bounds:
            non_w = {k: v for k, v in design_bounds.items() if k != "W"}
            des_hits = (
                _check_saturated(des_check_vals, {"W": design_bounds["W"]}, tol_frac=BOUND_TOL_FRAC)
                + _check_saturated(des_check_vals, non_w, tol_frac=_DESIGN_CLIP_TOL)
            )
        else:
            des_hits = _check_saturated(des_check_vals, design_bounds, tol_frac=_DESIGN_CLIP_TOL)
        if des_hits:
            details = ", ".join(
                f"balance.{name} = {val:.4g} ({side} bound {bnd:g})"
                for name, val, side, bnd in des_hits
            )
            raise InfeasibleDesignError(
                f"DESIGN sizing infeasible: saturated balance state(s): {details}.",
                saturated=tuple(f"balance.{n}" for n, _, _, _ in des_hits),
            )

        sizes = self._size_state_from_design(c_des, sol_des)

        # 2. Build OD dry and wet programs.
        e_dry, _ = _build_f404_rust_program(
            self._cs,
            self._gas,
            self._atm,
            self._maps,
            inputs,
            size=sizes,
            wet=False,
            design_bounds=design_bounds,
            od_bounds=od_bounds,
        )
        e_wet, _ = _build_f404_rust_program(
            self._cs,
            self._gas,
            self._atm,
            self._maps,
            inputs,
            size=sizes,
            wet=True,
            design_bounds=design_bounds,
            od_bounds=od_bounds,
        )

        # 3. SLS dry-mil anchor (strict=False with flags recorded).
        try:
            sol_mil = e_dry.solve(
                alt=0.0,
                MN=STATIC_MN,
                dTs=0.0,
                T4=float(inputs.mil_Tt4),
                strict=False,
            )
        except self._cs.SolveError as err:
            raise self._map_design_error(err, stage="mil") from err

        mil_vals = _extract_canonical(sol_mil)
        tt6 = mil_vals["Tt6"]
        if inputs.max_Tt7 <= tt6:
            raise MaxTt7TooLowError(
                f"max_Tt7 must exceed the augmentor inlet temperature at SLS mil, "
                f"Tt6 = {tt6:.1f} R for this engine, got {inputs.max_Tt7}. At or below "
                f"Tt6 the afterburner stays dry and there is no max-AB point. The "
                f"default, MAX_Tt7 = {MAX_Tt7} R, makes {MAX_AB_FN:.0f} lbf at sea-level "
                f"static (SLS)."
            )

        # 4. SLS max-AB anchor (strict=False with flags recorded).
        try:
            sol_ab = e_wet.solve(
                alt=0.0,
                MN=STATIC_MN,
                dTs=0.0,
                T4=float(inputs.mil_Tt4),
                T7=float(inputs.max_Tt7),
                strict=False,
            )
        except self._cs.SolveError as err:
            raise self._map_design_error(err, stage="anchor") from err

        ab_vals = _extract_canonical(sol_ab)
        if verbose:
            print(_format_points({
                "DESIGN": (des_vals, sol_des),
                "SLS dry mil": (mil_vals, sol_mil),
                "SLS max AB": (ab_vals, sol_ab),
            }))
        anchor_state = {
            "sizes": sizes,
            "design_values": des_vals,
            "anchor_values": ab_vals,
            "design_off_map": tuple(sol_des.off_map),
            "mil_off_map": tuple(sol_mil.off_map),
            "anchor_off_map": tuple(sol_ab.off_map),
            "design_diagnostics": {
                "newton_iters": int(sol_des.iterations),
                "final_residual": float(sol_des.residual),
            },
            "e_design": e_des,
            "x_design": np.array(sol_des.x, copy=True),
            "e_dry": e_dry,
            "e_wet": e_wet,
            "x_dry": np.array(sol_mil.x, copy=True),
            "x_wet": np.array(sol_ab.x, copy=True),
        }
        return Engine(
            _prob=None,
            inputs=inputs,
            anchor=anchor_state,
            schedules=schedules,
            od_bounds=MappingProxyType(dict(od_bounds)),
            od_unchecked_lower=cyc.od_unchecked_lower,
            cycle=cyc,
            backend=self,
            mil_snapshot=MappingProxyType(mil_vals),
        )

    @staticmethod
    def _od_inputs(cmd, pt: Mapping[str, float]) -> dict[str, float]:
        """Off-design inputs of the traced program for one point."""
        od_in = {
            "alt": float(pt["alt"]),
            "MN": float(pt["MN"]),
            "dTs": float(pt["dTs"]),
            "T4": float(cmd.row_fields["T4_cmd"]),
        }
        if cmd.mode == "wet":
            od_in["T7"] = float(cmd.row_fields["T7_cmd"])
        return od_in

    @staticmethod
    def _resolve_points(engine, *, mode, mach, alt, dts, throttle, pla):
        """Validate sweep axes and return ``(mode or "pla", points)``."""
        cycle = engine.cycle
        if pla is not None:
            if throttle is not None:
                raise ValueError("throttle and pla are mutually exclusive")
            if mode is not None:
                raise ValueError("mode cannot be combined with pla; pla selects dry/wet automatically")
            if not cycle.supports_pla:
                raise ValueError(f"cycle {cycle.name!r} does not support PLA sweeps")
            mode, powers = "pla", axis(pla, "pla")
            for angle in powers:
                cycle.resolve_command(angle, engine.inputs, "pla", engine.schedules)
        else:
            if mode is None and len(cycle.modes) == 1:
                mode = cycle.modes[0]
            if mode not in cycle.modes:
                raise ValueError(f"mode must be one of {cycle.modes}, got {mode!r}")
            powers = axis(
                cycle.default_throttle(engine.inputs, mode) if throttle is None else throttle,
                "throttle",
            )
        return mode, build_snake_sweep(axis(alt, "alt"), axis(dts, "dts"), powers, axis(mach, "mach"))

    def _solve_od_one(
        self,
        engine,
        cmd,
        pt: Mapping[str, float],
        *,
        strict: bool = False,
    ) -> tuple[bool, dict[str, float], Optional[str], Optional[str], dict[str, Any], Any]:
        """Solve one ``build_snake_sweep()`` point at the resolved power command ``cmd``.

        Returns ``(ok, values, off_table, failure, diagnostics, solution)``.
        """
        mode = cmd.mode
        tt4, tt7 = cmd.row_fields["T4_cmd"], cmd.row_fields["T7_cmd"]
        state = engine.anchor
        eng = state["e_wet"] if mode == "wet" else state["e_dry"]
        x_start = state["x_wet"] if mode == "wet" else state["x_dry"]
        kwargs: dict[str, Any] = {**self._od_inputs(cmd, pt), "strict": strict}

        # Always start from fixed anchor/design guess (order-independent per ADR-0016 §2).
        try:
            sol = eng.solve(x0=x_start, **kwargs)
        except self._cs.SolveError:
            # Retry from the design-point guess if the anchor guess failed.
            try:
                sol = eng.solve(x0=eng.x0, **kwargs)
            except self._cs.SolveError as err:
                code = getattr(err, "code", None) or "SolveError"
                comp = getattr(err, "component", "") or ""
                var = getattr(err, "variable", "") or ""
                if mode == "wet":
                    try:
                        sol_d = state["e_dry"].solve(
                            x0=state["x_dry"],
                            **{k: v for k, v in kwargs.items() if k not in ("T7", "strict")},
                            strict=False,
                        )
                        if tt7 <= float(sol_d["mixer_duct.Tt"]):
                            return False, {}, None, "target", {
                                "newton_iters": getattr(err, "iterations", None),
                                "final_residual": float(getattr(err, "residual", math.nan)),
                                "bound_clipped": None,
                                "bridge_failed": False,
                            }, None
                    except self._cs.SolveError:
                        pass
                tag = f"{code}:{comp}.{var}" if (comp and var) else code
                return False, {}, None, tag, {
                    "newton_iters": getattr(err, "iterations", None),
                    "final_residual": float(getattr(err, "residual", math.nan)),
                    "bound_clipped": None,
                    "bridge_failed": False,
                }, None

        vals = _extract_canonical(sol)
        diag = {
            "newton_iters": int(sol.iterations),
            "final_residual": float(sol.residual),
            "bound_clipped": None,
            "bridge_failed": False,
        }
        hits = _check_saturated(
            vals, engine.od_bounds, unchecked_lower=engine.od_unchecked_lower
        )
        if hits:
            diag["bound_clipped"] = ",".join(f"balance.{h[0]}" for h in hits)
            return False, {}, None, f"bound:{hits[0][0]}", diag, sol

        if abs(vals["T4"] - tt4) > _TARGET_TOL_DEGR:
            return False, {}, None, "target", diag, sol
        if mode == "wet":
            if abs(vals["T7"] - tt7) > _TARGET_TOL_DEGR:
                return False, {}, None, "target", diag, sol
        if not (0.0 < vals["eta_burner"] <= 1.0):
            return False, {}, None, "eff_range", diag, sol
        if mode == "wet" and tt7 > vals["Tt6"]:
            if not (0.0 < vals["eta_ab"] <= 1.0):
                return False, {}, None, "eff_range", diag, sol

        return True, vals, _off_table_token(sol.off_map), None, diag, sol

    def sweep(
        self,
        engine,
        *,
        mode=None,
        mach=None,
        alt=None,
        dts=None,
        throttle=None,
        pla=None,
        out_dir=None,
        verbose=False,
        diagnostics=False,
        strict: bool = False,
    ) -> Deck:
        from f404.sweep_full_envelope import DEFAULT_ALTS, DEFAULT_DTS, DEFAULT_MACHS, write_deck_csv

        mach = DEFAULT_MACHS if mach is None else mach
        alt = DEFAULT_ALTS if alt is None else alt
        dts = DEFAULT_DTS if dts is None else dts

        cycle_mode, points = self._resolve_points(
            engine, mode=mode, mach=mach, alt=alt, dts=dts, throttle=throttle, pla=pla,
        )
        in_cols = engine.cycle.input_columns(cycle_mode)
        out_cols = list(_RUST_OD_OUTPUT_COLUMNS)
        diag_cols = list(DIAGNOSTIC_COLUMNS) if diagnostics else []
        all_cols = in_cols + out_cols + ["off_table", FAILURE_COLUMN] + diag_cols
        rows: dict[str, list[Any]] = {c: [] for c in all_cols}

        if verbose:
            print(f"Rust sweep matrix: {len(points)} points ({cycle_mode})")

        for pt in points:
            cmd = engine.cycle.resolve_command(pt["power"], engine.inputs, cycle_mode, engine.schedules)
            ok, vals, off_tok, fail_tag, diag, _sol = self._solve_od_one(engine, cmd, pt, strict=strict)
            if verbose and not ok:
                print(f"  FAIL alt={pt['alt']} dTs={pt['dTs']} MN={pt['MN']} {fail_tag}")
            rows["mode"].append(cmd.mode)
            rows["converged"].append(bool(ok))
            rows["alt"].append(float(pt["alt"]))
            rows["dTs"].append(float(pt["dTs"]))
            rows["MN"].append(float(pt["MN"]))
            if "PLA" in rows:
                rows["PLA"].append(float(cmd.row_fields["PLA"]))
            rows["T4_cmd"].append(float(cmd.row_fields["T4_cmd"]))
            rows["T7_cmd"].append(float(cmd.row_fields["T7_cmd"]))
            for c in out_cols:
                rows[c].append(float(vals[c]) if ok and c in vals else math.nan)
            rows["off_table"].append(off_tok if ok else None)
            rows[FAILURE_COLUMN].append(None if ok else fail_tag)
            for dc in diag_cols:
                rows[dc].append(diag[dc])

        deck = Deck(all_cols, rows)
        if out_dir is not None:
            write_deck_csv(deck, Path(out_dir) / f"cycle_deck_{cycle_mode}.csv")
        return deck

    def run_point(
        self,
        engine,
        *,
        mode=None,
        alt,
        mach,
        dts,
        throttle=None,
        pla=None,
        verbose=False,
        diagnostics=False,
        strict: bool = False,
    ) -> dict[str, Any]:
        if (throttle is None) == (pla is None):
            raise ValueError("pass exactly one of throttle or pla")
        deck = self.sweep(
            engine,
            mode=mode,
            mach=[mach],
            alt=[alt],
            dts=[dts],
            throttle=None if throttle is None else [throttle],
            pla=None if pla is None else [pla],
            verbose=verbose,
            diagnostics=diagnostics,
            strict=strict,
        )
        return deck[0]

    def evaluate_point(self, engine, point, outputs, wrt=None, *, derived=None) -> PointResult:
        derived = derived or {}
        state = engine.anchor
        columns = {**engine.cycle.od_columns, **F404_STUDIO_COLUMNS}
        scales = np.ones(len(outputs))
        shifts = np.zeros(len(outputs))
        for i, (name, units) in enumerate(outputs):
            if name in derived:
                if units is not None:
                    raise ValueError(f"units {units!r} cannot be specified for callable output {name!r}")
            elif name in columns:
                scales[i], shifts[i] = _unit_conversion(name, units)
            else:
                raise ValueError(
                    f"unknown output {name!r} with solver='rust', which has no OpenMDAO paths; "
                    f"supported: {sorted(columns)}"
                )

        cmd = pt = sol = None
        if point == "DESIGN":
            vals = state["design_values"]
        else:
            spec = {"mode": None, "throttle": None, "pla": None, **point}
            spec.pop("name", None)
            if (spec["throttle"] is None) == (spec["pla"] is None):
                raise ValueError("pass exactly one of throttle or pla")
            mode, (pt,) = self._resolve_points(engine, **spec)
            cmd = engine.cycle.resolve_command(pt["power"], engine.inputs, mode, engine.schedules)
            ok, vals, _off, failure, _diag, sol = self._solve_od_one(engine, cmd, pt)
            if not ok:
                nan = np.full(len(outputs), np.nan)
                return PointResult(nan, converged=False, failure=failure)

        named = MappingProxyType(vals)
        y = scales * [float(derived[n](named)) if n in derived else vals[n] for n, _ in outputs] + shifts
        if wrt is None:
            return PointResult(y)

        _check_field_names(engine.cycle, wrt)
        # Outputs absent at this point, such as eta_ab when dry, are NaN with NaN derivatives.
        is_derived = np.array([n in derived for n, _ in outputs], dtype=bool)
        J = np.full((len(outputs), len(wrt)), np.nan)
        J[is_derived] = 0.0
        e_pt = state["e_design"] if sol is None else state["e_wet" if cmd.mode == "wet" else "e_dry"]
        rows = [i for i, (n, _) in enumerate(outputs) if n not in derived and _RUST_VAR_MAP[n] in e_pt.names]
        of = [_RUST_VAR_MAP[outputs[i][0]] for i in rows]
        knots = {}
        if "mil_Tt4" in wrt:
            knots.update(self._gas_knot("Tt4", engine.inputs.mil_Tt4))
        if sol is None:
            J[rows] = self._design_totals(engine, of, wrt)
        else:
            slopes = np.array(
                [_command_slopes(engine, mode, pt["power"], name) for name in wrt]
            ).reshape(-1, 2)
            od_in = self._od_inputs(cmd, pt)
            J[rows] = self._od_totals(engine, e_pt, of, wrt, slopes, sol.x, od_in)
            for k, name in enumerate(("T4", "T7")):
                if name in od_in and slopes[:, k].any():
                    knots.update(self._gas_knot(f"T{name.lower()}", od_in[name]))
            knots.update(self._map_knots(sol))
        # Zero derivatives do not depend on the tables. Derived ones are differenced later, so keep them.
        if not (J[rows].any() or (wrt and is_derived.any())):
            knots = {}
        needs_fd = np.repeat(is_derived[:, None], len(wrt), axis=1)
        return PointResult(y, J=J * scales[:, None], needs_fd=needs_fd, linear_solves=1, knots=knots)

    @staticmethod
    def _design_totals(engine, of, wrt) -> np.ndarray:
        """``d(of)/d(wrt)`` at DESIGN; fields that DESIGN does not use have zero columns."""
        e_des, x_des = engine.anchor["e_design"], engine.anchor["x_design"]
        cols = [j for j, name in enumerate(wrt) if name in e_des.inputs]
        J = np.zeros((len(of), len(wrt)))
        if of and cols:
            J[:, cols] = e_des.totals(of, [wrt[j] for j in cols], x_des)[0]
        return J

    def _od_totals(self, engine, e_od, of, wrt, slopes, x_od, od_in) -> np.ndarray:
        """``d(of)/d(wrt)`` off design: direct, through the sizes, and through the power command."""
        e_des, x_des = engine.anchor["e_design"], engine.anchor["x_design"]
        cols = [j for j, name in enumerate(wrt) if name in e_des.inputs or name in e_od.inputs]
        commands = [name for name in ("T4", "T7") if name in od_in]
        J = np.zeros((len(of), len(wrt)))
        if of:
            totals = self._cs.through_design(
                e_des, e_od, of, [wrt[j] for j in cols] + [f"OD:{c}" for c in commands],
                x_des, x_od, None, od_in,
            )
            J[:, cols] = totals[:, : len(cols)]
            J += totals[:, len(cols):] @ slopes[:, : len(commands)].T
        return J

    def _gas_knot(self, label: str, t_degr: float) -> dict[str, float]:
        """The gas-table T line that a commanded temperature sits on, if its slopes differ."""
        grid = self._gas.t_axis()
        i = _interior_knot(grid, t_degr * 5.0 / 9.0)
        if i is None:
            return {}
        table = self._gas.values_flat().reshape(*self._gas.grid_sizes, -1)
        if not _slope_changes(grid, np.moveaxis(table, 2, 0), i):
            return {}
        return {f"gas table T at commanded {label}": float(grid[i] * 1.8)}

    def _map_knots(self, sol) -> dict[str, float]:
        """Component-map grid lines that an off-design solution sits on, if the slopes differ."""
        knots = {}
        for comp, map_name, *names in _MAP_AXES:
            cmap = self._maps[map_name]
            grids = (cmap.x, cmap.y)
            at = [sol[f"{comp}.{n}"] for n in names]
            for k, name in enumerate(names):
                i = _interior_knot(grids[k], at[k])
                if i is None:
                    continue
                other = grids[1 - k]
                j = int(np.clip(np.searchsorted(other, at[1 - k]) - 1, 0, len(other) - 2))
                w = (at[1 - k] - other[j]) / (other[j + 1] - other[j])
                z = np.moveaxis(cmap.z, k, 0)
                if _slope_changes(grids[k], (1.0 - w) * z[:, j] + w * z[:, j + 1], i):
                    knots[f"{comp} map {(cmap.x_name, cmap.y_name)[k]}"] = float(grids[k][i])
        return knots

    def design_values(self, engine, keys: Sequence[str]) -> dict[str, float]:
        dvals = engine.anchor["design_values"]
        return {k: float(dvals[k]) for k in keys}

    def mil_values(self, engine, keys: Sequence[str]) -> dict[str, float]:
        if engine.mil_snapshot is None:
            raise ValueError("Engine does not have a saved dry-mil snapshot")
        return {k: float(engine.mil_snapshot[k]) for k in keys}

    def anchor_values(self, engine, keys: Sequence[str]) -> dict[str, float]:
        avals = engine.anchor["anchor_values"]
        return {k: float(avals[k]) for k in keys}

    def get_prob(self, engine):
        raise AttributeError(
            "RustBackend does not expose an OpenMDAO Problem via Engine.prob; "
            "use engine.backend.design_values(), mil_values(), or anchor_values()."
        )

    def restore_anchor(self, engine) -> None:
        # RustBackend solves every point from fixed anchor/design guesses.
        return None

    def versions(self) -> dict[str, str]:
        return {"cycle_solver": self._cs.__version__, "gas_table": self.gas_table_sha256[:12]}


def get_backend(
    solver: str = "pycycle",
    *,
    data_dir: Optional[Union[str, Path]] = None,
    gas_table: Optional[Union[str, Path]] = None,
) -> SolverBackend:
    """Resolve and validate the requested solver backend (ADR-0016 §1)."""
    if solver not in SUPPORTED_SOLVERS:
        raise ValueError(f"solver must be one of {SUPPORTED_SOLVERS}, got {solver!r}")
    if solver == "pycycle":
        if data_dir is not None or gas_table is not None:
            raise ValueError("data_dir and gas_table cannot be passed when solver='pycycle'")
        return PyCycleBackend()
    return RustBackend(data_dir=data_dir, gas_table=gas_table)
