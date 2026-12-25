"""Simple turbojet benchmark: cycle_solver vs. pyCycle on the same gas table.

Outputs markdown tables suitable for the PR Proof of function section:
- Station and scalar parity at DESIGN, OD0, OD1, and additional off-design points
- Total derivatives vs. OpenMDAO compute_totals() and central finite differences
- Cold and warm solve timings with machine, thread count, and method stated
- Structured failure showcase (bad inputs, off-table, failed convergence)
"""

import argparse
import contextlib
import io
import math
import os
from pathlib import Path
import platform
import statistics
import sys
import time

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from cycle_solver import (  # noqa: E402
    SolveError,
    load_atmosphere,
    load_gas_table,
    load_maps,
    through_design,
)
from cycle_solver.examples import simple_turbojet as tj  # noqa: E402


def _build_pycycle_turbojet(points, *, gas_spec=None, pr_c=13.5):
    import openmdao.api as om
    import pycycle.api as pyc
    from example_cycles.simple_turbojet import Turbojet

    class MultiTurbojet(pyc.MPCycle):
        def setup(self):
            def make_tj(design):
                tj_grp = Turbojet(design=design)
                if gas_spec is not None:
                    tj_grp.options["thermo_data"] = gas_spec
                return tj_grp

            self.pyc_add_pnt("DESIGN", make_tj(True))
            self.set_input_defaults("DESIGN.Nmech", 8070.0, units="rpm")
            self.set_input_defaults("DESIGN.inlet.MN", 0.60)
            self.set_input_defaults("DESIGN.comp.MN", 0.020)
            self.set_input_defaults("DESIGN.burner.MN", 0.020)
            self.set_input_defaults("DESIGN.turb.MN", 0.4)
            self.pyc_add_cycle_param("burner.dPqP", 0.03)
            self.pyc_add_cycle_param("nozz.Cv", 0.99)

            for name, alt, mn, fn in points:
                self.pyc_add_pnt(name, make_tj(False))
                self.set_input_defaults(f"{name}.fc.MN", val=mn)
                self.set_input_defaults(f"{name}.fc.alt", alt, units="ft")
                self.set_input_defaults(f"{name}.balance.Fn_target", fn, units="lbf")

            self.pyc_use_default_des_od_conns()
            self.pyc_connect_des_od("nozz.Throat:stat:area", "balance.rhs:W")
            super().setup()

    prob = om.Problem()
    prob.model = MultiTurbojet()
    old_spec = pyc.AIR_JETA_TAB_SPEC
    try:
        if gas_spec is not None:
            pyc.AIR_JETA_TAB_SPEC = gas_spec
        prob.setup(check=False)
    finally:
        pyc.AIR_JETA_TAB_SPEC = old_spec

    prob.set_val("DESIGN.fc.alt", 0.0, units="ft")
    prob.set_val("DESIGN.fc.MN", 1e-6)
    prob.set_val("DESIGN.balance.Fn_target", 11800.0, units="lbf")
    prob.set_val("DESIGN.balance.T4_target", 2370.0, units="degR")
    prob.set_val("DESIGN.comp.PR", pr_c)
    prob.set_val("DESIGN.comp.eff", 0.83)
    prob.set_val("DESIGN.turb.eff", 0.86)
    prob["DESIGN.balance.FAR"] = 0.0175506829934
    prob["DESIGN.balance.W"] = 168.453135137
    prob["DESIGN.balance.turb_PR"] = 4.46138725662
    prob["DESIGN.fc.balance.Pt"] = 14.6955113159
    prob["DESIGN.fc.balance.Tt"] = 518.665288153

    for name, alt, mn, _fn in points:
        theta = max(1.0 - 6.87535e-6 * alt, 0.2)
        t_amb = 518.67 * theta
        p_amb = 14.696 * theta**5.2561
        tau_r = 1.0 + 0.2 * mn**2
        pt_est = p_amb * tau_r**3.5
        tt_est = t_amb * tau_r
        prob[f"{name}.balance.W"] = 166.073 * (pt_est / 15.703)
        prob[f"{name}.balance.FAR"] = 0.01680
        prob[f"{name}.balance.Nmech"] = 8197.38
        prob[f"{name}.fc.balance.Pt"] = pt_est
        prob[f"{name}.fc.balance.Tt"] = tt_est
        prob[f"{name}.turb.PR"] = 4.6690

    for pt in ["DESIGN"] + [p[0] for p in points]:
        nl = getattr(prob.model, pt).nonlinear_solver
        nl.options["atol"] = 1e-11
        nl.options["rtol"] = 1e-13
        nl.options["maxiter"] = 30
        nl.options["err_on_non_converge"] = True

    prob.set_solver_print(level=-1)
    with contextlib.redirect_stdout(io.StringIO()):
        prob.run_model()
    return prob


def _cpu_model() -> str:
    try:
        if platform.system() == "Darwin":
            import subprocess
            return subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
            ).strip()
        if platform.system() == "Linux":
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine()


def _rustc_version() -> str:
    import subprocess
    candidates = [
        ["rustc", "--version"],
        [str(REPO_ROOT / ".toolchains" / "cargo" / "bin" / "rustc"), "--version"],
    ]
    env = dict(os.environ)
    toolchain_dir = REPO_ROOT / ".toolchains"
    if toolchain_dir.is_dir():
        env["RUSTUP_HOME"] = str(toolchain_dir / "rustup")
        env["CARGO_HOME"] = str(toolchain_dir / "cargo")
    for cmd in candidates:
        try:
            return subprocess.check_output(cmd, env=env, text=True, stderr=subprocess.DEVNULL).strip()
        except Exception:
            continue
    return "unknown (wheel install)"


def _scalar(val):
    return float(np.asarray(val).ravel()[0])


def run_benchmark(data_dir: Path, *, coarse: bool = False) -> None:
    gas_file = data_dir / ("air_jeta_coarse.gtgas" if coarse else "air_jeta_full.gtgas")
    atm_file = data_dir / "atm_us1976.json"
    maps_file = data_dir / "turbojet_maps.json"
    if not gas_file.is_file():
        raise FileNotFoundError(
            f"{gas_file} missing. Run `python benchmarks/export_pycycle_data.py` first."
        )

    gas_spec = None
    if coarse:
        import pickle
        import pycycle
        with (Path(pycycle.__file__).parent / "thermo" / "tabular" / "air_jetA_coarse.pkl").open("rb") as fh:
            gas_spec = pickle.load(fh)

    points = [
        ("OD0", 0.0, 1e-6, 11000.0),
        ("OD1", 5000.0, 0.2, 8000.0),
        ("OD2", 15000.0, 0.5, 5000.0),
        ("OD3", 25000.0, 0.7, 3000.0),
    ]

    gas = load_gas_table(gas_file)
    atm = load_atmosphere(atm_file)
    maps = load_maps(maps_file)

    # air_jetA_coarse.pkl stops at 1 MPa, so lower PRc when running --coarse.
    pr_c = 8.0 if coarse else 13.5
    prob = _build_pycycle_turbojet(points, gas_spec=gas_spec, pr_c=pr_c)
    des, dc = tj.design(gas, atm, maps)
    sd = des.solve(strict=True, PRc=pr_c)
    od, _ = tj.offdesign(dc.sizes(sd), gas, atm, maps)

    sols = [("DESIGN", sd)]
    for name, alt, mn, fn in points:
        sols.append((name, od.solve(alt=alt, MN=mn, cmd=fn)))

    print(f"## Parity: cycle_solver vs pyCycle ({gas_file.name}, grid={gas.grid_sizes})\n")
    print("| Point | Alt (ft) | MN | Fn (lbf) | TSFC (pyCycle) | TSFC (Rust) | Worst rel diff | Metric | Iters | Off-map |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |")
    global_worst = (0.0, "", "")
    for name, s in sols:
        pairs = [
            ("Fn", s["Fn"], _scalar(prob[f"{name}.perf.Fn"])),
            ("TSFC", s["TSFC"], _scalar(prob[f"{name}.perf.TSFC"])),
            ("W", s["comp.W"], _scalar(prob[f"{name}.balance.W"])),
            ("A8", s["nozz.A8"], _scalar(prob[f"{name}.nozz.Throat:stat:area"])),
            ("SMN", s["comp.SMN"], _scalar(prob[f"{name}.comp.SMN"])),
            ("comp.Wc", s["comp.Wc"], _scalar(prob[f"{name}.comp.Wc"])),
            ("comp.Nc", s["comp.Nc"], _scalar(prob[f"{name}.comp.Nc"])),
            ("turb.Wp", s["turb.Wp"], _scalar(prob[f"{name}.turb.Wp"])),
            ("turb.Np", s["turb.Np"], _scalar(prob[f"{name}.turb.Np"])),
        ]
        for comp in ("comp", "burner", "turb"):
            pairs.append((f"{comp}.Tt", s[f"{comp}.Tt"], _scalar(prob[f"{name}.{comp}.Fl_O:tot:T"])))
            pairs.append((f"{comp}.Pt", s[f"{comp}.Pt"], _scalar(prob[f"{name}.{comp}.Fl_O:tot:P"])))
            pairs.append((f"{comp}.S", s[f"{comp}.S"], _scalar(prob[f"{name}.{comp}.Fl_O:tot:S"])))
        worst_val, worst_metric = max((abs(a / b - 1.0), m) for m, a, b in pairs)
        global_worst = max(global_worst, (worst_val, name, worst_metric))
        alt = _scalar(prob[f"{name}.fc.alt"])
        mn = _scalar(prob[f"{name}.fc.MN"])
        fn = s["Fn"]
        tsfc_pc = _scalar(prob[f"{name}.perf.TSFC"])
        flags = ", ".join(s.off_map) if s.off_map else "none"
        print(
            f"| {name} | {alt:.0f} | {mn:g} | {fn:.1f} | {tsfc_pc:.6f} | {s['TSFC']:.6f} "
            f"| {worst_val:.2e} | `{worst_metric}` | {s.iterations} | {flags} |"
        )
    print(
        f"\nWorst relative difference across all points: **{global_worst[0]:.2e}** "
        f"({global_worst[1]} `{global_worst[2]}`). Tolerance: `1e-6`.\n"
    )
    assert global_worst[0] < 1e-6, f"Parity failed: {global_worst}"

    # Total derivatives vs OpenMDAO compute_totals() + central FD
    print("## Total derivatives (OD1, through DESIGN)\n")
    wrt_map = {
        "Fn_target": "DESIGN.balance.Fn_target",
        "T4_target": "DESIGN.balance.T4_target",
        "PRc": "DESIGN.comp.PR",
        "eff_c": "DESIGN.comp.eff",
        "eff_t": "DESIGN.turb.eff",
        "N": "DESIGN.Nmech",
        "OD:alt": "OD1.fc.alt",
        "OD:MN": "OD1.fc.MN",
        "OD:dTs": "OD1.fc.dTs",
        "OD:cmd": "OD1.balance.Fn_target",
    }
    of_map = {
        "TSFC": "OD1.perf.TSFC",
        "W": "OD1.balance.W",
        "N": "OD1.balance.Nmech",
        "FAR": "OD1.balance.FAR",
        "comp.PR": "OD1.comp.PR",
        "comp.eff": "OD1.comp.eff",
        "turb.PR": "OD1.turb.PR",
        "Fg": "OD1.perf.Fg",
        "burner.Wfuel": "OD1.burner.Wfuel",
    }
    od1_inp = dict(alt=5000.0, MN=0.2, dTs=0.0, cmd=8000.0)
    od1_sol = dict(sols)["OD1"]
    des_inp = dict(PRc=pr_c)
    j_rust = through_design(
        des, od, list(of_map), list(wrt_map), sd.x, od1_sol.x, des_inp, od1_inp
    )
    t0 = time.perf_counter()
    j_om = prob.compute_totals(
        of=list(of_map.values()), wrt=list(wrt_map.values()), return_format="array"
    )
    t_om = (time.perf_counter() - t0) * 1e3
    x_scale = np.array([max(abs(_scalar(prob.get_val(v))), 1.0) for v in wrt_map.values()])
    row_max = np.abs(j_om * x_scale).max(axis=1, keepdims=True)
    rel_om = np.abs((j_rust - j_om) * x_scale) / row_max
    wi, wj = np.unravel_index(rel_om.argmax(), rel_om.shape)

    # Central FD check
    base_d = dict(zip(des.inputs, des.defaults))
    base_d["PRc"] = pr_c
    raw_vals = [_scalar(prob.get_val(v)) for v in wrt_map.values()]
    j_fd = np.zeros_like(j_rust)
    h = 1e-6
    for j, x0 in enumerate(raw_vals):
        step = h * max(abs(x0), 1.0)
        for sign in (1.0, -1.0):
            dv = dict(base_d)
            ov = dict(od1_inp)
            key = list(wrt_map.keys())[j]
            if key.startswith("OD:"):
                ov[key[3:]] = x0 + sign * step
            else:
                dv[key] = x0 + sign * step
            s_d = des.solve(**dv)
            sizes = {"size:" + k[5:]: s_d[k] for k in des.names if k.startswith("size:")}
            s_o = od.solve(x0=od1_sol.x, **ov, **sizes)
            y = np.array([s_o[k] for k in of_map])
            j_fd[:, j] += sign * y / (2.0 * step)
    rel_fd = np.abs((j_rust - j_fd) * x_scale) / row_max
    fi, fj = np.unravel_index(rel_fd.argmax(), rel_fd.shape)

    t_rust = []
    for _ in range(100):
        a = time.perf_counter()
        through_design(des, od, list(of_map), list(wrt_map), sd.x, od1_sol.x, des_inp, od1_inp)
        t_rust.append((time.perf_counter() - a) * 1e3)

    print("| Check | Size | Worst rel diff (vs row max) | Entry | Time |")
    print("| --- | --- | ---: | --- | ---: |")
    print(
        f"| vs OpenMDAO `compute_totals()` | {len(of_map)} x {len(wrt_map)} | {rel_om.max():.2e} "
        f"| `{list(of_map)[wi]} / {list(wrt_map)[wj]}` | {statistics.median(t_rust):.3f} ms (pyCycle: {t_om:.1f} ms) |"
    )
    print(
        f"| vs central finite difference (`h=1e-6`) | {len(of_map)} x {len(wrt_map)} | {rel_fd.max():.2e} "
        f"| `{list(of_map)[fi]} / {list(wrt_map)[fj]}` | n/a |"
    )
    print()
    assert rel_om.max() < 1e-8, f"Totals mismatch vs OpenMDAO: {rel_om.max():.2e}"

    # Timing: 3-point run (DESIGN + OD0 + OD1), 1 thread
    print("## Timing (3-point run: DESIGN + OD0 + OD1, 1 thread)\n")
    n_batch = 1000
    for label, warm in (("cold default guess", False), ("warm ±1% perturbed", True)):
        k = np.where(np.arange(n_batch) % 2, 1.01, 0.99) if warm else np.ones(n_batch)
        xd = sd.x if warm else None
        x0 = dict(sols)["OD0"].x if warm else None
        x1 = dict(sols)["OD1"].x if warm else None
        samples = []
        for _ in range(7):
            t0 = time.perf_counter()
            des.solve_many(dict(Fn_target=11800.0 * k), x0=xd, threads=1)
            od.solve_many(dict(cmd=11000.0 * k), x0=x0, threads=1)
            od.solve_many(dict(alt=5000.0, MN=0.2, cmd=8000.0 * k), x0=x1, threads=1)
            samples.append((time.perf_counter() - t0) / n_batch * 1e6)
        print(
            f"- {label}: median **{statistics.median(samples):.1f} us/3-pt**, "
            f"min **{min(samples):.1f} us/3-pt** (7 repeats x {n_batch} points, 1 thread)"
        )
    print(
        f"- Machine: {platform.system()} {platform.release()} ({platform.machine()}), "
        f"CPU: {_cpu_model()}, Python {platform.python_version()}, Rust: {_rustc_version()}\n"
    )

    # Failure showcase
    print("## Structured failure examples\n")
    print("| Case | Code | Component | Variable | Reason |")
    print("| --- | --- | --- | --- | --- |")
    cases = [
        ("NaN thrust target", lambda: des.solve(strict=True, Fn_target=math.nan)),
        ("Altitude above table", lambda: des.solve(strict=True, alt=200_000.0)),
        ("Compressor efficiency 1.2", lambda: des.solve(strict=True, eff_c=1.2)),
        ("Strict off-map (14,500 lbf)", lambda: od.solve(strict=True, cmd=14500.0)),
        ("Impossible thrust (40,000 lbf)", lambda: od.solve(strict=True, cmd=40_000.0)),
    ]
    for title, fn in cases:
        try:
            fn()
            raise AssertionError(f"{title} did not raise SolveError")
        except SolveError as err:
            print(f"| {title} | `{err.code}` | `{err.component}` | `{err.variable}` | {err.reason} |")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=REPO_ROOT / "benchmarks" / ".cache",
    )
    parser.add_argument("--coarse", action="store_true")
    args = parser.parse_args()
    os.environ.setdefault("OPENMDAO_REPORTS", "0")
    run_benchmark(args.data_dir, coarse=args.coarse)


if __name__ == "__main__":
    main()
