"""F404 studio parity benchmark: Rust gradients, studies and calibration vs. pyCycle 4.4.1.

Runs the ADR-0017 §6 checks through the public ``f404.studio`` API on the same
gas table:
  1. Totals of 12 outputs vs. OpenMDAO compute_totals() (atol=1e-7) and central
     differences of the Rust engine, for all DesignInputs and PlaSchedule fields
  2. Derivatives on table grid lines: left, right, Rust and pyCycle
  3. DesignStudy decks, and 1 vs. 4 workers
  4. Calibration: a synthetic fit, a DESIGN-only fit, and the full targets file

Matching pyCycle is verification, not validation.

Run:
  python benchmarks/f404/studio_benchmark.py --ci             # skips the two slow fits
  python benchmarks/f404/studio_benchmark.py --write-summary  # all fits + summary markdown
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
from pathlib import Path
import time
import warnings

import numpy as np

from f404 import DesignInputs, InfeasibleDesignError, PlaSchedule, design, run_point, studio
from f404.problems import DesignConvergenceError

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "benchmarks" / ".cache"
TARGETS = REPO_ROOT / "docs" / "calibration" / "f404_targets.yml"
SUMMARY_PATH = Path(__file__).with_name("studio_summary.md")

OUTPUTS = ("Fn", "TSFC", "W", "BPR", "fan_PR", "hpc_PR", "Tt5", "A8", "HP_Nmech", "hpc_Rline", "fan_SMN", "Pt3")
SIDE_OUTPUTS = ("Fn", "TSFC", "W", "BPR")
INPUT_FIELDS = tuple(DesignInputs.model_fields)
SCHEDULE_FIELDS = tuple(PlaSchedule.model_fields)
STUDIED = DesignInputs(HPX=150.0)

FLIGHT = {"alt": 5000.0, "mach": 0.5, "dts": 5.0}
SLS = {"alt": 0.0, "mach": 0.001, "dts": 0.0}
SLS_MIL = {"mode": "dry", "throttle": STUDIED.mil_Tt4, **SLS}
# label -> (point, limit vs. compute_totals(), limit vs. central differences)
POINTS = {
    "DESIGN": ("DESIGN", 1e-6, 1e-6),
    "dry 2900 R": ({"mode": "dry", "throttle": 2900.0, **FLIGHT}, 1e-6, 1e-6),
    "wet 3500 R": ({"mode": "wet", "throttle": 3500.0, **FLIGHT}, 1e-6, 1e-6),
    "PLA 60": ({"pla": 60.0, **FLIGHT}, 1e-6, 1e-6),
    "PLA 110": ({"pla": 110.0, **FLIGHT}, 1e-6, 1e-6),
    "SLS max AB": ({"mode": "wet", "throttle": STUDIED.max_Tt7, **SLS}, 1e-6, 1e-5),
}
LANDMARKS = (31.0, 87.0, 92.5, 130.0)


def _rust(inputs, data_dir, schedules=None):
    return design(inputs, schedules=schedules, solver="rust", data_dir=data_dir)


def _tight_pycycle(inputs):
    """A pyCycle engine with DESIGN and OD converged to atol=1e-7."""
    session = studio.ProblemSession(inputs, solver="pycycle")
    for name in ("DESIGN", session.od_pt):
        options = session.prob.model._get_subsystem(name).nonlinear_solver.options
        options["atol"], options["rtol"] = 1e-7, 1e-14
    return session.solve_engine(inputs)


def _values(inputs, schedules, points, data_dir):
    return studio.jacobian(_rust(inputs, data_dir, schedules), [], OUTPUTS, points).y


def _segment(sch, pla):
    return 0 if pla <= sch.mil_pla else 1 if pla < sch.min_ab_pla else 2


def _rust_fd(point, fields, data_dir):
    """Differences of the whole Rust engine; second-order one-sided where a step leaves the segment."""
    base = PlaSchedule()
    pla = None if point == "DESIGN" else point.get("pla")
    out = np.zeros((len(OUTPUTS), len(fields)))

    def at(name, x):
        inputs = STUDIED.model_copy(update={name: x}) if name in INPUT_FIELDS else STUDIED
        sch = base.model_copy(update={name: x}) if name in SCHEDULE_FIELDS else base
        if pla is not None and _segment(sch, pla) != _segment(base, pla):
            return None
        try:
            return _values(inputs, sch, [point], data_dir)
        except ValueError:  # outside the schedule's PLA range
            return None

    mid = _values(STUDIED, base, [point], data_dir)
    for j, name in enumerate(fields):
        x = getattr(STUDIED if name in INPUT_FIELDS else base, name)
        h = max(abs(x), 1e-2) * (1e-5 if name == "HPX" else 1e-6)
        hi, lo = at(name, x + h), at(name, x - h)
        if hi is not None and lo is not None:
            out[:, j] = (hi - lo) / (2.0 * h)
        else:
            sign, near = (1.0, hi) if hi is not None else (-1.0, lo)
            out[:, j] = sign * (4.0 * near - 3.0 * mid - at(name, x + 2.0 * sign * h)) / (2.0 * h)
    return out


def _worst(J, ref, x, y):
    """Worst difference relative to row scale, and worst elasticity of zero-derivative rows."""
    ref_e, diff_e = np.abs(ref * x / y[:, None]), np.abs((J - ref) * x / y[:, None])
    scale = ref_e.max(axis=1)
    zero = scale < 1e-6
    rel = (diff_e[~zero] / scale[~zero, None]).max(initial=0.0)
    return float(rel), float(np.abs(J * x / y[:, None])[zero].max(initial=0.0))


def check_totals(data_dir):
    rows = []
    eng_r, eng_p = _rust(STUDIED, data_dir), _tight_pycycle(STUDIED)
    for label, (point, tol_om, tol_fd) in POINTS.items():
        fields = INPUT_FIELDS + (SCHEDULE_FIELDS if point != "DESIGN" and "pla" in point else ())
        rust = studio.jacobian(eng_r, fields, OUTPUTS, [point])
        pyc = studio.jacobian(eng_p, INPUT_FIELDS, OUTPUTS, [point])
        assert rust.converged.all() and pyc.converged.all(), label
        n = len(INPUT_FIELDS)
        om, om_zero = _worst(rust.J[:, :n], pyc.J, rust.x[:n], rust.y)
        fd, fd_zero = _worst(rust.J, _rust_fd(point, fields, data_dir), rust.x, rust.y)
        assert om < tol_om and fd < tol_fd, (label, om, fd)
        assert max(om_zero, fd_zero) < 1e-6, (label, om_zero, fd_zero)
        rows.append((label, om, fd))
    for pla in LANDMARKS:
        point = {"pla": pla, **FLIGHT}
        rust = studio.jacobian(eng_r, SCHEDULE_FIELDS, OUTPUTS, [point])
        fd, zero = _worst(rust.J, _rust_fd(point, SCHEDULE_FIELDS, data_dir), rust.x, rust.y)
        assert fd < 1e-4 and zero < 1e-6, (pla, fd, zero)
        rows.append((f"PLA {pla:g} landmark, schedule fields", None, fd))
    return rows


def check_grid_lines(data_dir):
    """Elasticities to mil_Tt4 where the slope jumps. Reports the sides, and requires the warning."""
    from f404.gas_table import load_f404_gas_table

    t_axis_r = load_f404_gas_table()["T"] * (9.0 / 5.0)
    t_knot_r = float(t_axis_r[int(np.argmin(np.abs(t_axis_r - 2900.0)))])
    tables = {}
    for label, inputs, point, n_warnings in (
        ("SLS mil OD", STUDIED, SLS_MIL, 6),
        (f"DESIGN at mil_Tt4 = {t_knot_r:.2f} R", STUDIED.model_copy(update={"mil_Tt4": t_knot_r}), "DESIGN", 1),
    ):
        x = inputs.mil_Tt4
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            rust = studio.jacobian(_rust(inputs, data_dir), ["mil_Tt4"], SIDE_OUTPUTS, [point])
        found = [w for w in caught if w.category is studio.TableKnotWarning]
        assert len(found) == n_warnings, (label, [str(w.message) for w in found])
        pyc = studio.jacobian(_tight_pycycle(inputs), ["mil_Tt4"], SIDE_OUTPUTS, [point])
        h = 1e-6 * x
        y = {
            s: studio.jacobian(_rust(inputs.model_copy(update={"mil_Tt4": x + s * h}), data_dir), [], SIDE_OUTPUTS, [point]).y
            for s in (-1, 1)
        }
        tables[label] = [
            (out, *(float(d * x / rust.y[i]) for d in (
                (rust.y[i] - y[-1][i]) / h, (y[1][i] - rust.y[i]) / h, rust.J[i, 0], pyc.J[i, 0],
            )))
            for i, out in enumerate(SIDE_OUTPUTS)
        ]
    return tables


def check_study(data_dir):
    kwargs = dict(
        cases=[{}, {"hpc_PR": 5.5}, {"fan_PR": 4.4, "HPX": 150.0}, {"max_Tt7": 1000.0},
               {"mil_Tt4": 2000.0}, {"idle_Tt4": 3200.0}],
        od_points=[
            {"mode": "dry", "throttle": 2900.0, "alt": 5000.0, "mach": 0.8, "dts": 0.0},
            {"mode": "wet", "throttle": 3400.0, "alt": 15000.0, "mach": 0.8, "dts": 20.0},
            {"pla": 70.0, "alt": 5000.0, "mach": 0.4, "dts": 0.0},
        ],
        derived={"spec_fn": studio.specific_thrust, "eta_th": studio.thermal_efficiency},
    )
    t0 = time.perf_counter()
    pyc = studio.DesignStudy(**kwargs, solver="pycycle").run()
    t1 = time.perf_counter()
    study = studio.DesignStudy(**kwargs, solver="rust", data_dir=data_dir)
    rust = study.run()
    t2 = time.perf_counter()
    four = study.run(workers=4)
    assert all(repr(list(rust[c])) == repr(list(four[c])) for c in rust.columns), "workers=4 differs"

    # Committed-deck tolerances: 1e-4 for stall margins and R-lines, 3e-5 otherwise.
    worst = {"stall margins and R-lines": (0.0, ""), "all other outputs": (0.0, "")}
    assert list(pyc["converged"]) == list(rust["converged"])
    for a, b in zip(pyc["failure"], rust["failure"]):
        assert (a or "").split(":")[0] == (b or "").split(":")[0], (a, b)
    for col in pyc.columns:
        if col == "Ps9" or not np.issubdtype(np.asarray(pyc[col]).dtype, np.floating):
            continue
        a, b = np.asarray(pyc[col]), np.asarray(rust[col])
        assert np.array_equal(np.isnan(a), np.isnan(b)), col
        rel = np.nanmax(np.abs(a - b) / np.maximum(np.abs(a), 1e-9), initial=0.0)
        kind = "stall margins and R-lines" if "SM" in col or "Rline" in col else "all other outputs"
        worst[kind] = max(worst[kind], (float(rel), col))
    assert worst["stall margins and R-lines"][0] < 1e-4 and worst["all other outputs"][0] < 3e-5, worst
    return {"rows": len(rust), "converged": int(np.sum(rust["converged"])), "worst": worst,
            "pycycle_s": t1 - t0, "rust_s": t2 - t1}


def _fit_problem(case, data_dir):
    cfg = studio.load_targets(TARGETS)
    if case == "full":
        return dict(targets=cfg)
    if case == "design_only":
        targets = [t for t in cfg.targets if t.condition == "DESIGN"]
        return dict(targets=targets, parameters=cfg.parameters, regularization=cfg.regularization)
    truth = _rust(DesignInputs(fan_PR=4.2, hpc_PR=6.2, ab_eff_ref=0.88), data_dir)
    dry = {"mode": "dry", "throttle": 2900.0, **SLS}
    wet = {"mode": "wet", "throttle": 3400.0, "alt": 5000.0, "mach": 0.8, "dts": 0.0}
    targets = []
    for point, items in (("DESIGN", {"OPR": 0.1, "TSFC": 0.005}), (dry, {"OPR": 0.1, "Fn": 50.0}),
                         (wet, {"Fn": 50.0, "TSFC": 0.005})):
        y = studio.jacobian(truth, [], list(items), [point]).y
        targets += [
            dict(name=f"{len(targets) + k}_{out}", output=out, value=float(y[k]), sigma=sigma, condition=point,
                 station="s", source="synthetic", provenance="M-MOD")
            for k, (out, sigma) in enumerate(items.items())
        ]
    return dict(targets=targets, parameters=["fan_PR", "hpc_PR", "ab_eff_ref"],
                base=DesignInputs(fan_PR=3.9, hpc_PR=6.6, ab_eff_ref=0.93))


def run_fit(case, solver, gradient, data_dir):
    args = {"solver": solver, **({"data_dir": data_dir} if solver == "rust" else {})}
    return studio.calibrate(**_fit_problem(case, data_dir), gradient=gradient, **args)


def check_fits(case, rust, pyc, rust_fd, data_dir):
    """Compare fits; the full file is only required to agree up to where the paths split."""
    def rel(a, b):
        a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        return float(np.nanmax(np.abs(a - b) / np.maximum(np.abs(b), 1e-9)))

    cost_r, cost_p = np.asarray(rust.history["cost"]), np.asarray(pyc.history["cost"])
    out = {"fits": {"Rust": rust, "pyCycle": pyc}}
    if rust_fd is not None:
        out["fits"]["Rust, finite differences"] = rust_fd
        out["analytic vs. finite-difference parameters"] = rel(rust.x_final, rust_fd.x_final)
        assert out["analytic vs. finite-difference parameters"] < 1e-4, case
    out["starting objective"] = rel(cost_r[0], cost_p[0])
    out["objective after the first step"] = rel(cost_r[1], cost_p[1])
    assert max(out["starting objective"], out["objective after the first step"]) < 1e-4, (case, out)

    if case == "full":
        same = [k for k in range(min(len(cost_r), len(cost_p))) if rel(cost_r[k], cost_p[k]) < 1e-3]
        out["split"] = next(k for k in range(len(cost_r) + 1) if k not in same)
        idle = {"mode": "dry", "throttle": 1500.0, **SLS}
        cross = {}
        for at, fit in (("Rust", rust), ("pyCycle", pyc)):
            for solver, args in (("Rust", {"solver": "rust", "data_dir": data_dir}), ("pyCycle", {"solver": "pycycle"})):
                try:
                    row = run_point(design(fit.inputs, **args), **idle)
                    cross[at, solver] = "converges" if row["converged"] else f"fails (`{row['failure']}`)"
                except (InfeasibleDesignError, DesignConvergenceError) as exc:
                    cross[at, solver] = f"fails (`{type(exc).__name__}`)"
        out["idle"] = cross
        at_pyc = cost_p[-1]
        if "fails" not in cross["pyCycle", "Rust"]:
            again = studio.calibrate(studio.load_targets(TARGETS).targets, list(pyc.parameters), base=pyc.inputs,
                                     max_iter=0, regularization=0.0, solver="rust", data_dir=data_dir)
            out["data objective at pyCycle's final point"] = rel(again.history["data_cost"][-1], pyc.history["data_cost"][-1])
            assert out["data objective at pyCycle's final point"] < 1e-4, out
            # pyCycle's own value carries more solver error than the limit below (ADR-0017 section 6).
            at_pyc = again.history["data_cost"][-1] + pyc.history["reg_cost"][-1]
            out["Rust's final objective minus pyCycle's, both scored on Rust"] = float(cost_r[-1] / at_pyc - 1.0)
        assert cost_r[-1] <= at_pyc * (1.0 + 1e-6), (cost_r[-1], at_pyc)
        return out

    out["final parameters"] = rel(rust.x_final, pyc.x_final)
    out["final model values"] = rel(rust.residuals["model_value"], pyc.residuals["model_value"])
    out["singular values"] = rel(rust.svd.singular_values, pyc.svd.singular_values)
    assert rust.termination == pyc.termination or case == "synthetic", (rust.termination, pyc.termination)
    assert max(out["final parameters"], out["final model values"], out["singular values"]) < 1e-4, (case, out)
    if case == "synthetic":
        out["recovered parameters"] = max(rel(f.x_final, [4.2, 6.2, 0.88]) for f in (rust, pyc))
        assert out["recovered parameters"] < 1e-5, out
    else:
        out["final objective"] = rel(cost_r[-1], cost_p[-1])
    return out


def _write_summary(totals, sides, study, fits):
    import platform
    import openmdao
    import pycycle

    def num(v):
        return "n/a" if v is None else f"`{v:.1e}`"

    lines = [
        "# F404 Studio Parity Summary",
        "",
        f"Environment: `{platform.platform()}`, Python `{platform.python_version()}`, `om-pycycle=={pycycle.__version__}`, "
        f"`openmdao=={openmdao.__version__}`, `air_jeta_f404.gtgas` (`16 x 100 x 125`). Written by `studio_benchmark.py --write-summary`.",
        "",
        "Matching pyCycle on the same gas table is **verification**, not **validation**. Checks run in parallel, so treat "
        "the times as approximate.",
        "",
        f"## Totals (`HPX = 150 hp`, {len(OUTPUTS)} outputs, {len(INPUT_FIELDS)} `DesignInputs` fields)",
        "",
        "Worst difference relative to the largest input-scaled derivative of each output. PLA rows add the "
        f"{len(SCHEDULE_FIELDS)} `PlaSchedule` fields to the finite-difference column.",
        "",
        "| Point | vs. `compute_totals()` | vs. differences of the Rust engine |",
        "| --- | ---: | ---: |",
        *(f"| {label} | {num(om)} | {num(fd)} |" for label, om, fd in totals),
        "",
        "## Derivatives on table grid lines",
        "",
        "Elasticities with respect to `mil_Tt4`. The derivative is not unique here and Rust emits `TableKnotWarning`.",
    ]
    for label, rows in sides.items():
        lines += ["", f"**{label}**", "", "| Output | Step down | Step up | Rust | pyCycle |", "| --- | ---: | ---: | ---: | ---: |",
                  *(f"| `{o}` | {lo:+.4f} | {hi:+.4f} | {r:+.4f} | {p:+.4f} |" for o, lo, hi, r, p in rows)]
    lines += [
        "",
        "## `DesignStudy`",
        "",
        f"{study['rows']} rows, {study['converged']} converged on both solvers, with the same exception type or failure tag on the rest. "
        f"One worker: pyCycle {study['pycycle_s']:.1f} s, Rust {study['rust_s']:.3f} s. Rust with 1 and 4 workers is identical.",
        "",
        "| Columns | Worst relative difference |",
        "| --- | ---: |",
        *(f"| {kind} | {num(v)} (`{col}`) |" for kind, (v, col) in study["worst"].items()),
        "",
        "## Calibration",
        "",
        "| Fit | Solver | Result | Iterations | `DESIGN` / `OD` solves | Objective | Time (s) |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    names = {"synthetic": "Synthetic, 3 parameters", "design_only": "`DESIGN` targets, 8 parameters", "full": "Full targets file, 8 parameters"}
    for case, res in fits.items():
        for solver, f in res["fits"].items():
            lines.append(f"| {names[case]} | {solver} | `{f.termination}` | {f.n_iterations} | {f.n_design_solves} / {f.n_od_solves} | "
                         f"{f.history['cost'][-1]:.6g} | {f.wall_time_s:.2f} |")
    lines += ["", "Worst relative differences between the solvers:", "", "| Fit | Quantity | Difference |", "| --- | --- | ---: |"]
    for case, res in fits.items():
        lines += [f"| {names[case]} | {k} | {num(v)} |" for k, v in res.items() if isinstance(v, float)]
    if "full" in fits:
        res = fits["full"]
        first, last = sorted(res["fits"].items(), key=lambda kv: kv[1].n_iterations)
        if res["split"] < len(first[1].history["cost"]):
            path = f"until iteration {res['split']}, where the paths split"
        else:
            path = (f"through iteration {first[1].n_iterations}, where {first[0]} stops (`{first[1].termination}`). "
                    f"{last[0]} stops at iteration {last[1].n_iterations} (`{last[1].termination}`)")
        lines += [
            "",
            f"On the full file the objectives match {path}. The `sls_idle_1500` point is close to the lowest power either can solve:",
            "",
            *(f"- At {at}'s final parameters, the idle point {what} on {solver}." for (at, solver), what in res["idle"].items()),
        ]
    SUMMARY_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {SUMMARY_PATH.name}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=CACHE_DIR)
    parser.add_argument("--ci", action="store_true", help="skip the two slow fits")
    parser.add_argument("--write-summary", action="store_true", help=f"write {SUMMARY_PATH.name}")
    args = parser.parse_args()
    if args.ci and args.write_summary:
        parser.error("--write-summary needs the full run")

    cases = ("synthetic",) if args.ci else ("synthetic", "design_only", "full")
    with ProcessPoolExecutor(4, mp_context=multiprocessing.get_context("spawn")) as pool:
        jobs = {fn.__name__: pool.submit(fn, args.data_dir) for fn in (check_totals, check_grid_lines, check_study)}
        pyc = {case: pool.submit(run_fit, case, "pycycle", "analytic", args.data_dir) for case in reversed(cases)}
        # Rust fits run here so pool start-up does not count in their times.
        rust = {case: run_fit(case, "rust", "analytic", args.data_dir) for case in cases}
        rust_fd = {case: run_fit(case, "rust", "fd", args.data_dir) for case in cases if case != "full"}

        for label, om, fd in jobs["check_totals"].result():
            print(f"totals {label}: vs_OM={om if om is None else format(om, '.1e')} vs_FD={fd:.1e}", flush=True)
        for label, rows in jobs["check_grid_lines"].result().items():
            print(f"grid line {label}: (output, down, up, rust, pycycle) {[tuple([o] + [round(v, 4) for v in r]) for o, *r in rows]}", flush=True)
        study = jobs["check_study"].result()
        print("study", study, flush=True)
        fits = {}
        for case in cases:
            fits[case] = check_fits(case, rust[case], pyc[case].result(), rust_fd.get(case), args.data_dir)
            print(f"fit {case}:", {k: v for k, v in fits[case].items() if k != "fits"}, flush=True)
            for solver, f in fits[case]["fits"].items():
                print(f"  {solver}: {f.termination} iters={f.n_iterations} solves={f.n_design_solves}/{f.n_od_solves} "
                      f"cost={f.history['cost'][-1]:.6g} t={f.wall_time_s:.2f}s", flush=True)
    if args.write_summary:
        _write_summary(jobs["check_totals"].result(), jobs["check_grid_lines"].result(), study, fits)


if __name__ == "__main__":
    warnings.filterwarnings("ignore", module="openmdao")
    main()
