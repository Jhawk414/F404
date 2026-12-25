"""F404 parity benchmark: Rust backend vs. committed v0.11.0 decks and pyCycle 4.4.1.

Covers (ADR-0015, ADR-0016 §7):
  1. Committed v0.11.0 decks (792 dry + 792 wet = 1,584 rows, incl. SMW)
  2. Expanded DesignInputs grid (defaults, 1-at-a-time, 48 seeded LHS, corner)
     at DESIGN, SLS dry mil, and SLS max AB vs. pyCycle (atol=1e-7, same table),
     including all size:* scalars, areas, burner/ab ref states, corrected flows/speeds
  3. Off-design grid across 6 designs, dry/wet, full/part power, 5k-25k ft, hot/cold dTs
     vs. pyCycle atol=1e-7 (< 1e-6 enforced)
  4. Total derivatives vs. OpenMDAO compute_totals() and central FD (incl. HPX)
  5. Deliberate model-equation breakage checks (bleed, mixer, AB loss, HPX,
     nozzle schedule, combustion efficiency) required to fail pyCycle parity

Run:
  python benchmarks/f404/benchmark.py --ci             # fast CI subset
  python benchmarks/f404/benchmark.py --write-summary  # full grid + summary markdown
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import time
from typing import Any
import warnings

import numpy as np

from f404 import DesignInputs, design, run_point, sweep
import f404.backend as f404_backend
from f404.compare_decks import read_deck
from f404.problems import F404_CYCLE, _build_problem

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "benchmarks" / ".cache"
DECK_DIR = REPO_ROOT / "deck"
SUMMARY_PATH = Path(__file__).with_name("parity_summary.md")

LHS_SEED = 20261225
LHS_SAMPLES = 48

STALL_MARGIN_COLS = frozenset({"fan_SMN", "hpc_SMN", "fan_SMW", "hpc_SMW", "fan_Rline", "hpc_Rline"})
EXEMPT_DECK_COLS = frozenset({"Ps9"})

# One-at-a-time DesignInputs sweeps (ADR-0016 §7).
OAT_GRID: dict[str, tuple[float, ...]] = {
    "fn_target": (4000.0, 8000.0, 14000.0, 20000.0),
    "mil_Tt4": (2700.0, 2900.0, 3300.0),
    "max_Tt7": (3000.0, 3300.0, 3650.0, 3800.0),
    "fan_PR": (3.3, 3.7, 4.5, 4.9),
    "hpc_PR": (5.0, 5.8, 7.2, 8.0),
    "fan_eff": (0.84, 0.92),
    "hpc_eff": (0.82, 0.90),
    "hpt_eff": (0.84, 0.92),
    "lpt_eff": (0.85, 0.93),
    "HPX": (100.0, 250.0, 500.0),
    "hpc_cool1_frac_W": (0.0, 0.08),
    "bld3_cool3_frac_W": (0.05, 0.15),
    "LP_Nmech": (8000.0, 12000.0),
    "HP_Nmech": (12000.0, 16000.0),
    "ram_recovery": (0.95, 1.0),
    "bypass_duct_dPqP": (0.0, 0.04),
    "mixer_duct_dPqP": (0.0, 0.04),
    "burner_eff_ref": (0.95, 1.0),
    "ab_eff_ref": (0.8, 1.0),
    "ab_eff_B": (0.0, 2.0),
}

LHS_RANGES: dict[str, tuple[float, float]] = {
    "fn_target": (6000.0, 16000.0),
    "mil_Tt4": (2850.0, 3250.0),
    "max_Tt7": (3200.0, 3650.0),
    "fan_PR": (3.6, 4.6),
    "hpc_PR": (5.6, 7.4),
    "fan_eff": (0.86, 0.92),
    "hpc_eff": (0.84, 0.90),
    "hpt_eff": (0.86, 0.92),
    "lpt_eff": (0.87, 0.93),
    "HPX": (0.0, 300.0),
    "hpc_cool1_frac_W": (0.03, 0.07),
    "bld3_cool3_frac_W": (0.08, 0.14),
}

OD_DESIGNS: tuple[tuple[str, DesignInputs], ...] = (
    ("default", DesignInputs()),
    ("hpx250", DesignInputs(HPX=250.0)),
    ("small_6k", DesignInputs(fn_target=6000.0)),
    ("high_pr", DesignInputs(fan_PR=4.4, hpc_PR=7.0)),
    ("low_pr", DesignInputs(fan_PR=3.6, hpc_PR=5.6)),
    ("hot_t4", DesignInputs(mil_Tt4=3250.0)),
)

# Full size:* scalar and reference-state coverage between pyCycle DESIGN and Rust size dict.
SIZE_MAP: tuple[tuple[str, str, str | None], ...] = (
    ("fan.s_PR", "DESIGN.fan.s_PR", None),
    ("fan.s_Wc", "DESIGN.fan.s_Wc", None),
    ("fan.s_eff", "DESIGN.fan.s_eff", None),
    ("fan.s_Nc", "DESIGN.fan.s_Nc", None),
    ("hpc.s_PR", "DESIGN.hpc.s_PR", None),
    ("hpc.s_Wc", "DESIGN.hpc.s_Wc", None),
    ("hpc.s_eff", "DESIGN.hpc.s_eff", None),
    ("hpc.s_Nc", "DESIGN.hpc.s_Nc", None),
    ("hpt.s_PR", "DESIGN.hpt.s_PR", None),
    ("hpt.s_Wp", "DESIGN.hpt.s_Wp", None),
    ("hpt.s_eff", "DESIGN.hpt.s_eff", None),
    ("hpt.s_Np", "DESIGN.hpt.s_Np", None),
    ("lpt.s_PR", "DESIGN.lpt.s_PR", None),
    ("lpt.s_Wp", "DESIGN.lpt.s_Wp", None),
    ("lpt.s_eff", "DESIGN.lpt.s_eff", None),
    ("lpt.s_Np", "DESIGN.lpt.s_Np", None),
    ("bypass_duct.area", "DESIGN.bypass_duct.Fl_O:stat:area", "inch**2"),
    ("mixer.area1", "DESIGN.mixer.Fl_I1_calc:stat:area", "inch**2"),
    ("mixer.area", "DESIGN.mixer.Fl_O:stat:area", "inch**2"),
    ("mixer_duct.area", "DESIGN.mixer_duct.Fl_O:stat:area", "inch**2"),
    ("A8", "DESIGN.mixed_nozz.Throat:stat:area", "inch**2"),
    ("burner.ref0", "DESIGN.bld3.Fl_O:stat:W", "lbm/s"),
    ("burner.ref1", "DESIGN.bld3.Fl_O:tot:P", "Pa"),
    ("burner.ref2", "DESIGN.bld3.Fl_O:tot:T", "K"),
    ("ab.ref0", "DESIGN.mixer_duct.Fl_O:stat:W", "lbm/s"),
    ("ab.ref1", "DESIGN.mixer_duct.Fl_O:tot:P", "Pa"),
    ("ab.ref2", "DESIGN.mixer_duct.Fl_O:tot:T", "K"),
)


def _lhs_samples(n: int, seed: int) -> list[dict[str, float]]:
    rng = np.random.default_rng(seed)
    keys = list(LHS_RANGES.keys())
    cols = {}
    for k in keys:
        lo, hi = LHS_RANGES[k]
        edges = np.linspace(0.0, 1.0, n + 1)
        u = rng.uniform(edges[:-1], edges[1:])
        rng.shuffle(u)
        cols[k] = lo + u * (hi - lo)
    return [{k: float(cols[k][i]) for k in keys} for i in range(n)]


def _rel_diff(a: float, b: float) -> float:
    if math.isnan(a) and math.isnan(b):
        return 0.0
    if not (math.isfinite(a) and math.isfinite(b)):
        return float("inf")
    denom = max(abs(b), 1e-12)
    return abs(a - b) / denom


def _solve_pycycle_tight(inputs: DesignInputs, *, atol: float = 1e-7):
    """Solve pyCycle F404 at tight tolerance with err_on_non_converge=True."""
    design_bounds = F404_CYCLE.design_bounds(inputs)
    od_bounds = F404_CYCLE.od_bounds(inputs)
    prob, od = _build_problem(F404_CYCLE, inputs, design_bounds, od_bounds)
    prob.set_solver_print(level=-1)
    for pt in ("DESIGN", od):
        nl = prob.model._get_subsystem(pt).nonlinear_solver
        nl.options["atol"] = atol
        nl.options["rtol"] = 1e-14
        nl.options["err_on_non_converge"] = True
        nl.options["maxiter"] = 60
    prob.run_model()
    mil_vals = {
        k: float(np.asarray(prob.get_val(f"{od}.{F404_CYCLE.od_columns[k][0]}", units=F404_CYCLE.od_columns[k][1])).item())
        for k in ("Fn", "TSFC", "W", "BPR", "A8", "T4", "T7", "Tt6", "FAR_core", "fan_Nc", "fan_Wc", "hpc_Nc", "hpc_Wc", "eta_burner")
    }
    dsn_vals = {
        k: float(np.asarray(prob.get_val(f"DESIGN.{F404_CYCLE.od_columns[k][0]}", units=F404_CYCLE.od_columns[k][1])).item())
        for k in ("Fn", "TSFC", "W", "BPR", "A8", "T4", "Tt6", "FAR_core", "fan_Nc", "fan_Wc", "hpc_Nc", "hpc_Wc")
    }
    size_vals = {
        rkey: float(np.asarray(prob.get_val(pkey, units=units)).item())
        for rkey, pkey, units in SIZE_MAP
    }
    prob.set_val(f"{od}.aug_ctrl.Tt7_cmd", inputs.max_Tt7, units="degR")
    prob.run_model()
    ab_vals = {
        k: float(np.asarray(prob.get_val(f"{od}.{F404_CYCLE.od_columns[k][0]}", units=F404_CYCLE.od_columns[k][1])).item())
        for k in ("Fn", "TSFC", "W", "BPR", "A8", "T4", "T7", "FAR_core", "FAR_ab", "fan_Nc", "fan_Wc", "hpc_Nc", "hpc_Wc", "eta_burner")
    }
    ab_vals["eta_ab"] = float(np.asarray(prob.get_val(f"{od}.ab_eff.eta")).item())
    return prob, od, dsn_vals, mil_vals, ab_vals, size_vals


def _check_v0110_decks(data_dir: Path) -> dict[str, Any]:
    eng = design(solver="rust", data_dir=data_dir)
    results = {}
    for mode in ("dry", "wet"):
        path = DECK_DIR / f"cycle_deck_{mode}.csv"
        if not path.is_file():
            continue
        base = read_deck(path)
        t0 = time.perf_counter()
        alts = sorted(set(float(v) for v in base["alt"]))
        dts = sorted(set(float(v) for v in base["dTs"]), key=lambda v: (0, v) if v >= 0 else (1, -v))
        machs = sorted(set(float(v) for v in base["MN"]))
        cmd_col = "T7_cmd" if mode == "wet" else "T4_cmd"
        throttles = sorted(set(float(v) for v in base[cmd_col]), reverse=True)
        rust_deck = sweep(eng, mode=mode, alt=alts, dts=dts, mach=machs, throttle=throttles)
        elapsed_ms = (time.perf_counter() - t0) * 1e3

        def _key(d, i):
            return (float(d["alt"][i]), float(d["dTs"][i]), float(d["MN"][i]), float(d["T4_cmd"][i]), float(d["T7_cmd"][i]))

        b_map = {_key(base, i): i for i in range(len(base))}
        r_map = {_key(rust_deck, i): i for i in range(len(rust_deck))}
        common = sorted(set(b_map) & set(r_map))
        worst_non_exempt = (0.0, "", None)
        worst_stall = (0.0, "", None)
        pyc_conv = rust_conv = 0
        only_pyc_rows: list[str] = []
        only_rust_rows: list[str] = []
        only_rust_extrap = 0
        for k in common:
            bi, ri = b_map[k], r_map[k]
            bp, rp = bool(base["converged"][bi]), bool(rust_deck["converged"][ri])
            if bp:
                pyc_conv += 1
            if rp:
                rust_conv += 1
            if bp and not rp:
                only_pyc_rows.append(f"alt={k[0]},dTs={k[1]},MN={k[2]},T4={k[3]},T7={k[4]}")
                continue
            if rp and not bp:
                ot = rust_deck["off_table"][ri]
                if ot not in (None, "none"):
                    only_rust_extrap += 1
                only_rust_rows.append(f"alt={k[0]},dTs={k[1]},MN={k[2]},T4={k[3]},T7={k[4]} ({ot})")
                continue
            if not bp:
                continue
            for col in base.columns:
                if col not in rust_deck or col in EXEMPT_DECK_COLS:
                    continue
                if col in ("mode", "converged", "alt", "dTs", "MN", "T4_cmd", "T7_cmd", "failure", "off_table"):
                    continue
                if base[col][bi] is None or rust_deck[col][ri] is None:
                    continue
                bv = float(base[col][bi])
                rv = float(rust_deck[col][ri])
                if not math.isfinite(bv) and not math.isfinite(rv):
                    continue
                if abs(bv) < 1e-9 and abs(rv) < 1e-9:
                    continue
                rel = _rel_diff(rv, bv)
                if col in STALL_MARGIN_COLS:
                    if rel > worst_stall[0]:
                        worst_stall = (rel, col, k)
                else:
                    if rel > worst_non_exempt[0]:
                        worst_non_exempt = (rel, col, k)
        results[mode] = {
            "rows": len(common),
            "elapsed_ms": elapsed_ms,
            "pyc_conv": pyc_conv,
            "rust_conv": rust_conv,
            "only_pyc": len(only_pyc_rows),
            "only_rust": len(only_rust_rows),
            "only_rust_extrap": only_rust_extrap,
            "only_pyc_rows": only_pyc_rows,
            "only_rust_rows": only_rust_rows,
            "worst_non_exempt": worst_non_exempt,
            "worst_stall": worst_stall,
        }
    return results


def _check_design_grid(data_dir: Path, *, ci: bool):
    cases: list[tuple[str, DesignInputs]] = [("default", DesignInputs())]
    if ci:
        for k, v in (
            ("fn_target", 8000.0),
            ("mil_Tt4", 2900.0),
            ("max_Tt7", 3300.0),
            ("fan_PR", 3.7),
            ("hpc_PR", 7.2),
            ("HPX", 250.0),
            ("burner_eff_ref", 0.95),
            ("ab_eff_ref", 0.8),
        ):
            cases.append((f"oat:{k}={v}", DesignInputs(**{k: v})))
    else:
        for k, vals in OAT_GRID.items():
            for v in vals:
                cases.append((f"oat:{k}={v}", DesignInputs(**{k: v})))
        for idx, sample in enumerate(_lhs_samples(LHS_SAMPLES, LHS_SEED)):
            cases.append((f"lhs:{idx}", DesignInputs(**sample)))
        cases.append(("corner:fan_PR=4.6,hpc_PR=7.4", DesignInputs(fan_PR=4.6, hpc_PR=7.4)))

    worst_by_col: dict[str, tuple[float, str]] = {}
    only_pyc: list[str] = []
    only_rust: list[str] = []

    for label, inp in cases:
        pyc_ok = rust_ok = False
        pyc_res = None
        eng = None
        pyc_err = rust_err = ""
        try:
            pyc_res = _solve_pycycle_tight(inp, atol=1e-7)
            pyc_ok = True
        except Exception as exc:
            pyc_err = type(exc).__name__
        try:
            eng = design(inp, solver="rust", data_dir=data_dir)
            rust_ok = True
        except Exception as exc:
            rust_err = type(exc).__name__

        if pyc_ok and not rust_ok:
            only_pyc.append(f"{label} (rust={rust_err})")
            continue
        if rust_ok and not pyc_ok:
            only_rust.append(f"{label} (pyc={pyc_err})")
            continue
        if not pyc_ok:
            continue

        _prob, _od, d_p, m_p, a_p, s_p = pyc_res
        for stage, p_vals, r_vals in (
            ("DESIGN", d_p, eng.backend.design_values(eng, tuple(d_p.keys()))),
            ("SLS_mil", m_p, eng.backend.mil_values(eng, tuple(m_p.keys()))),
            ("SLS_maxAB", a_p, eng.backend.anchor_values(eng, tuple(a_p.keys()))),
        ):
            for col, pv in p_vals.items():
                rv = r_vals[col]
                if abs(pv) < 1e-9 and abs(rv) < 1e-9:
                    continue
                rel = _rel_diff(rv, pv)
                key = f"{stage}.{col}"
                if key not in worst_by_col or rel > worst_by_col[key][0]:
                    worst_by_col[key] = (rel, label)

        r_sizes = eng.anchor["sizes"]
        for skey, pv in s_p.items():
            rv = float(r_sizes[skey])
            rel = _rel_diff(rv, pv)
            key = f"size:{skey}"
            if key not in worst_by_col or rel > worst_by_col[key][0]:
                worst_by_col[key] = (rel, label)

    return worst_by_col, only_pyc, only_rust, len(cases)


def _check_od_grid(data_dir: Path, *, ci: bool):
    designs = OD_DESIGNS[:1] if ci else OD_DESIGNS
    alts = (5000.0, 15000.0) if ci else (5000.0, 15000.0, 20000.0, 25000.0)
    dts_vals = (30.0, -30.0)
    cols = ("Fn", "TSFC", "W", "BPR", "A8", "T4", "T7", "FAR_ab", "eta_burner", "eta_ab")
    worst = (0.0, "")
    worst_by_col: dict[str, tuple[float, str]] = {}
    n_pts = 0
    only_pyc: list[str] = []
    only_rust: list[str] = []

    for label, inp in designs:
        try:
            eng_p = design(inp, solver="pycycle")
        except Exception as exc:
            print(f"  Skipping OD design {label}: pyCycle design failed ({type(exc).__name__})", flush=True)
            continue
        # Tighten pyCycle OD reference to atol=1e-7 per ADR-0016 §7.
        nl_od = eng_p.prob.model._get_subsystem(eng_p.prob.model.od_pt).nonlinear_solver
        nl_od.options["atol"] = 1e-7
        nl_od.options["rtol"] = 1e-14
        eng_r = design(inp, solver="rust", data_dir=data_dir)
        for mode in ("dry", "wet"):
            top = inp.max_Tt7 if mode == "wet" else inp.mil_Tt4
            throttles = (top,) if ci else (top, top - 200.0)
            for alt in alts:
                for dts in dts_vals:
                    for thr in throttles:
                        n_pts += 1
                        rp = run_point(eng_p, mode=mode, alt=alt, mach=0.8, dts=dts, throttle=thr)
                        rr = run_point(eng_r, mode=mode, alt=alt, mach=0.8, dts=dts, throttle=thr)
                        tag = f"{label}:{mode}:alt={alt}:dTs={dts}:thr={thr}"
                        if rp["converged"] and not rr["converged"]:
                            only_pyc.append(f"{tag} (rust={rr['failure']})")
                            continue
                        if rr["converged"] and not rp["converged"]:
                            only_rust.append(f"{tag} (pyc={rp['failure']})")
                            continue
                        if not rp["converged"]:
                            continue
                        for c in cols:
                            pv = float(rp[c])
                            rv = float(rr[c])
                            if math.isnan(pv) and math.isnan(rv):
                                continue
                            rel = _rel_diff(rv, pv)
                            if rel > worst[0]:
                                worst = (rel, f"{tag}:{c}")
                            if c not in worst_by_col or rel > worst_by_col[c][0]:
                                worst_by_col[c] = (rel, tag)
    return n_pts, worst, worst_by_col, only_pyc, only_rust


def _check_totals_and_breakage(data_dir: Path):
    """Compare F404 totals vs. OpenMDAO compute_totals() + FD, and verify 6 real model mutants fail parity."""
    inp = DesignInputs(HPX=150.0)
    eng_r = design(inp, solver="rust", data_dir=data_dir)
    of_rust = ["Fn", "TSFC", "W", "BPR", "nozz.PR", "burner.Tt"]
    of_pyc = ["perf.Fn", "perf.TSFC", "balance.W", "balance.BPR", "mixed_nozz.PR", "burner.Fl_O:tot:T"]
    wrt_base = ["alt", "MN", "dTs", "T4", "HPX"]

    totals_fd: dict[str, float] = {}
    totals_om: dict[str, float] = {}

    for name, eng_sub, base_in, is_wet in (
        ("dry", eng_r.anchor["e_dry"], {"alt": 5000.0, "MN": 0.5, "dTs": 5.0, "T4": 3050.0, "HPX": 150.0}, False),
        ("wet", eng_r.anchor["e_wet"], {"alt": 5000.0, "MN": 0.5, "dTs": 5.0, "T4": 3050.0, "T7": 3500.0, "HPX": 150.0}, True),
    ):
        wrt_cols = wrt_base + (["T7"] if is_wet else [])
        x0 = eng_sub.solve(strict=False, **base_in).x
        J_r = eng_sub.totals(of_rust, wrt_cols, x0, base_in)[0]

        fd_cols = []
        for w in wrt_cols:
            step = 1e-2 if w == "alt" else (1e-5 if w == "MN" else (1e-1 if w == "HPX" else 1e-3))
            ip, im = dict(base_in), dict(base_in)
            ip[w] += step
            im[w] -= step
            sp = eng_sub.solve(x0=x0, strict=False, **ip)
            sm = eng_sub.solve(x0=x0, strict=False, **im)
            fd_cols.append([(sp[o] - sm[o]) / (2.0 * step) for o in of_rust])
        J_fd = np.array(fd_cols, dtype=float).T
        scale_fd = np.maximum(np.max(np.abs(J_fd), axis=1, keepdims=True), 1e-9)
        totals_fd[name] = float(np.max(np.abs(J_r - J_fd) / scale_fd))

        prob, od = _build_problem(F404_CYCLE, inp, F404_CYCLE.design_bounds(inp), F404_CYCLE.od_bounds(inp))
        prob.set_solver_print(level=-1)
        prob.set_val(f"{od}.fc.alt", base_in["alt"], units="ft")
        prob.set_val(f"{od}.fc.MN", base_in["MN"])
        prob.set_val(f"{od}.fc.dTs", base_in["dTs"], units="degR")
        prob.set_val(f"{od}.balance.rhs:FAR_core", base_in["T4"], units="degR")
        prob.set_val(f"{od}.aug_ctrl.Tt7_cmd", base_in["T7"] if is_wet else 0.0, units="degR")
        prob.run_model()
        om_of = [f"{od}.{p}" for p in of_pyc]
        om_wrt = [f"{od}.fc.alt", f"{od}.fc.MN", f"{od}.fc.dTs", f"{od}.balance.rhs:FAR_core"]
        r_idx = [wrt_cols.index("alt"), wrt_cols.index("MN"), wrt_cols.index("dTs"), wrt_cols.index("T4")]
        if is_wet:
            om_wrt.append(f"{od}.aug_ctrl.Tt7_cmd")
            r_idx.append(wrt_cols.index("T7"))
        J_om_d = prob.compute_totals(of=om_of, wrt=om_wrt)
        J_om = np.array([[float(np.asarray(J_om_d[(o, w)]).ravel()[0]) for w in om_wrt] for o in om_of])
        scale_om = np.maximum(np.max(np.abs(J_om), axis=1, keepdims=True), 1e-9)
        totals_om[name] = float(np.max(np.abs(J_r[:, r_idx] - J_om) / scale_om))

    # Real model-equation breakage checks: patch the Rust builder source for
    # each of the 6 components and require pyCycle parity (< 1e-6) to fail.
    import inspect

    ref_inp = DesignInputs(HPX=150.0, burner_eff_ref=0.95, ab_eff_ref=0.85)
    _p, _od, p_dsn, p_mil, p_ab, _p_sz = _solve_pycycle_tight(ref_inp, atol=1e-7)
    orig_builder = f404_backend._build_f404_rust_program
    builder_src = inspect.getsource(orig_builder)

    def _patched_builder(old_text: str, new_text: str):
        assert old_text in builder_src, f"mutant target not found: {old_text!r}"
        ns = dict(f404_backend.__dict__)
        exec(compile(builder_src.replace(old_text, new_text, 1), "<mutant>", "exec"), ns)
        return ns["_build_f404_rust_program"]

    mutants: list[tuple[str, bool]] = []
    mutant_specs = (
        ("bleed", "cool3_frac = float(inputs.bld3_cool3_frac_W)", "cool3_frac = 0.0"),
        ("mixer", "mix_dp = float(inputs.mixer_duct_dPqP)", "mix_dp = 0.0"),
        ("AB loss", "loss_dry = q_dyn * AB_CD", "loss_dry = 0.0"),
        ("HPX", '(pt - hpx_hp) / (-ph) - 1.0', '(pt - 0.5 * hpx_hp) / (-ph) - 1.0'),
        ("nozzle schedule", "* (1.0 - loss_dry)\n                / (1.0 - loss)", ""),
        ("combustion eff", "eta_b = burner_eta_ref if des else _eta_comb(cs, f31, r3, burner_eta_ref, burner_b)", "eta_b = 0.5 + 0.5 * (burner_eta_ref if des else _eta_comb(cs, f31, r3, burner_eta_ref, burner_b))"),
    )
    for label, old_text, new_text in mutant_specs:
        try:
            f404_backend._build_f404_rust_program = _patched_builder(old_text, new_text)
            m_eng = design(ref_inp, solver="rust", data_dir=data_dir)
            r_dsn = m_eng.backend.design_values(m_eng, tuple(p_dsn.keys()))
            r_mil = m_eng.backend.mil_values(m_eng, tuple(p_mil.keys()))
            r_ab = m_eng.backend.anchor_values(m_eng, tuple(p_ab.keys()))
            worst = max(
                max(_rel_diff(r_dsn[k], p_dsn[k]) for k in p_dsn),
                max(_rel_diff(r_mil[k], p_mil[k]) for k in p_mil),
                max(_rel_diff(r_ab[k], p_ab[k]) for k in p_ab),
            )
            mutants.append((label, worst >= 1e-6))
        finally:
            f404_backend._build_f404_rust_program = orig_builder

    return totals_fd, totals_om, mutants


def _write_summary(deck_res, worst_grid, only_pyc, only_rust, n_cases, od_n, od_worst, od_worst_by_col, od_only_pyc, od_only_rust, totals_fd, totals_om, mutants):
    import platform
    import openmdao
    import pycycle

    lines = [
        "# F404 Parity Summary",
        "",
        f"Environment: `{platform.platform()}`, Python `{platform.python_version()}`, `om-pycycle=={pycycle.__version__}`, `openmdao=={openmdao.__version__}`, `air_jeta_full.gtgas` (`20 x 110 x 100`), 1 thread.",
        "",
        "Matching pyCycle on the same gas table is **verification**, not **validation**. It does not show that the model matches real F404 test data.",
        "",
        f"- LHS seed: `{LHS_SEED}` ({LHS_SAMPLES} samples)",
        f"- Total `DesignInputs` cases: `{n_cases}` (only pyCycle converged: `{len(only_pyc)}`, only Rust converged: `{len(only_rust)}`)",
        f"- Total OD grid points: `{od_n}` (worst rel diff: `{od_worst[0]:.2e}` at `{od_worst[1]}`; only pyCycle: `{len(od_only_pyc)}`, only Rust: `{len(od_only_rust)}`)",
        "",
        "## Committed v0.11.0 Decks",
        "",
        "| Mode | Rows | Rust time (ms) | Conv (pyC / Rust) | Only pyC | Only Rust (extrap) | Worst non-exempt | Worst stall/R-line |",
        "| --- | ---: | ---: | --- | ---: | ---: | --- | --- |",
    ]
    for mode, r in deck_res.items():
        lines.append(
            f"| {mode} | {r['rows']} | {r['elapsed_ms']:.1f} | {r['pyc_conv']} / {r['rust_conv']} | "
            f"{r['only_pyc']} | {r['only_rust']} ({r['only_rust_extrap']}) | "
            f"`{r['worst_non_exempt'][0]:.2e}` (`{r['worst_non_exempt'][1]}`) | "
            f"`{r['worst_stall'][0]:.2e}` (`{r['worst_stall'][1]}`) |"
        )
    lines += [
        "",
        "`Ps9` is exempt on committed deck comparisons (exact ambient in Rust vs. ~7 ppm Newton tolerance drift in pyCycle). `fan_SMW` and `hpc_SMW` are included in the stall-margin check. Tolerances: `< 3e-5` non-exempt, `< 1e-4` stall margins/R-line.",
        "",
        "## DesignInputs Grid (pyCycle `atol=1e-7`, worst rel diff per column)",
        "",
        "| Column | Worst rel diff | Case |",
        "| --- | ---: | --- |",
    ]
    for col, (err, lbl) in sorted(worst_grid.items(), key=lambda kv: -kv[1][0]):
        lines.append(f"| `{col}` | `{err:.2e}` | `{lbl}` |")
    lines += [
        "",
        "## Off-Design Grid (pyCycle `atol=1e-7`, worst rel diff per column)",
        "",
        "| Column | Worst rel diff | Point |",
        "| --- | ---: | --- |",
    ]
    for col, (err, lbl) in sorted(od_worst_by_col.items(), key=lambda kv: -kv[1][0]):
        lines.append(f"| `{col}` | `{err:.2e}` | `{lbl}` |")
    lines += [
        "",
        "## Single-solver convergence",
        "",
        "One-off probe observation: at 5,000 ft static, both solvers agree down to `dTs = -15 R`, pyCycle stops at `-17.5 R`, and Rust continues smoothly to `-40 R` (consistent with a pyCycle convergence limit rather than a second root). Most Rust-only deck rows carry `fan.NcMap` or `gas table FAR` extrapolation flags (see counts above).",
        "",
        f"- Design grid only pyCycle converged: {only_pyc or 'none'}",
        f"- Design grid only Rust converged: {only_rust or 'none'}",
        f"- OD grid only pyCycle converged ({len(od_only_pyc)}): {od_only_pyc or 'none'}",
        f"- OD grid only Rust converged ({len(od_only_rust)}): {od_only_rust or 'none'}",
    ]
    for mode, r in deck_res.items():
        if r["only_pyc_rows"]:
            lines.append(f"- Committed `{mode}` deck only pyCycle converged ({len(r['only_pyc_rows'])}): {r['only_pyc_rows']}")
        if r["only_rust_rows"]:
            lines.append(f"- Committed `{mode}` deck only Rust converged ({len(r['only_rust_rows'])}):")
            for row in r["only_rust_rows"]:
                lines.append(f"  - `{row}`")
    lines += [
        "",
        "## Totals (`HPX=150 hp`, interior point `alt=5000, MN=0.5, dTs=5, T4=3050`, wet `T7=3500`)",
        "",
        "| Point | Worst rel diff vs. central FD (incl. `HPX`) | Worst rel diff vs. OpenMDAO `compute_totals()` |",
        "| --- | ---: | ---: |",
    ]
    for k in ("dry", "wet"):
        lines.append(f"| {k} | `{totals_fd[k]:.2e}` | `{totals_om[k]:.2e}` |")
    lines += [
        "",
        "Known gap against ADR-0016 §7: `HPX` totals are verified against central FD on the fixed-size Rust model only, because `MPMixedFlowTurbofan` promotes `hp_shaft.HPX` across both `DESIGN` and `OD` in OpenMDAO.",
        "",
        "## Deliberate model-equation breakage checks (vs. pyCycle parity)",
        "",
        "| Component | Result |",
        "| --- | --- |",
    ]
    for label, caught in mutants:
        lines.append(f"| {label} | {'CAUGHT' if caught else 'MISSED'} |")
    SUMMARY_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote {SUMMARY_PATH}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=CACHE_DIR)
    parser.add_argument("--ci", action="store_true", help="Run fast CI subset")
    parser.add_argument("--write-summary", action="store_true", help="Write benchmarks/f404/parity_summary.md")
    args = parser.parse_args()

    print("== F404 v0.11.0 deck parity ==", flush=True)
    deck_res = _check_v0110_decks(args.data_dir) if not args.ci else {}
    for mode, r in deck_res.items():
        print(
            f"  {mode:3s}: rows={r['rows']}  time={r['elapsed_ms']:.1f} ms  "
            f"conv(pyc/rust)={r['pyc_conv']}/{r['rust_conv']}  only_pyc={r['only_pyc']}  "
            f"only_rust={r['only_rust']} (extrap={r['only_rust_extrap']})  "
            f"worst_non_exempt={r['worst_non_exempt'][0]:.2e} ({r['worst_non_exempt'][1]})  "
            f"worst_stall={r['worst_stall'][0]:.2e} ({r['worst_stall'][1]})",
            flush=True,
        )
        assert r["worst_non_exempt"][0] < 3e-5, f"{mode} non-exempt mismatch: {r['worst_non_exempt']}"
        assert r["worst_stall"][0] < 1e-4, f"{mode} stall margin mismatch: {r['worst_stall']}"

    print("\n== F404 DesignInputs grid parity (pyCycle atol=1e-7) ==", flush=True)
    worst_grid, only_pyc, only_rust, n_cases = _check_design_grid(args.data_dir, ci=args.ci)
    overall_worst = max(worst_grid.items(), key=lambda kv: kv[1][0])
    print(f"  Cases: {n_cases}  only_pyc={len(only_pyc)}  only_rust={len(only_rust)}  worst={overall_worst[1][0]:.2e} ({overall_worst[0]} @ {overall_worst[1][1]})", flush=True)
    if only_pyc:
        print("  Only pyCycle converged:", only_pyc, flush=True)
    if only_rust:
        print("  Only Rust converged:", only_rust, flush=True)
    assert not only_pyc, f"Rust failed where pyCycle converged: {only_pyc}"
    assert overall_worst[1][0] < 1e-6, f"Grid mismatch > 1e-6: {overall_worst}"

    print("\n== F404 Off-Design grid parity (pyCycle atol=1e-7) ==", flush=True)
    od_n, od_worst, od_worst_by_col, od_only_pyc, od_only_rust = _check_od_grid(args.data_dir, ci=args.ci)
    print(f"  Points: {od_n}  only_pyc={len(od_only_pyc)}  only_rust={len(od_only_rust)}  worst={od_worst[0]:.2e} ({od_worst[1]})", flush=True)
    assert not od_only_pyc, f"OD Rust failed where pyCycle converged: {od_only_pyc}"
    assert od_worst[0] < 1e-6, f"OD mismatch > 1e-6: {od_worst}"

    print("\n== Totals (FD + OpenMDAO compute_totals, HPX=150 hp) & deliberate breakage ==", flush=True)
    totals_fd, totals_om, mutants = _check_totals_and_breakage(args.data_dir)
    for k in ("dry", "wet"):
        print(f"  totals {k:3s}: vs_FD={totals_fd[k]:.2e}  vs_OM={totals_om[k]:.2e}", flush=True)
        assert totals_fd[k] < 1e-4, f"{k} totals FD mismatch: {totals_fd[k]:.2e}"
        assert totals_om[k] < 1e-6, f"{k} totals OM mismatch: {totals_om[k]:.2e}"
    for label, caught in mutants:
        print(f"  mutant {label}: {'CAUGHT' if caught else 'MISSED'}", flush=True)
        assert caught, f"mutant missed: {label}"

    if args.write_summary:
        _write_summary(deck_res, worst_grid, only_pyc, only_rust, n_cases, od_n, od_worst, od_worst_by_col, od_only_pyc, od_only_rust, totals_fd, totals_om, mutants)


if __name__ == "__main__":
    warnings.filterwarnings("ignore")
    main()
