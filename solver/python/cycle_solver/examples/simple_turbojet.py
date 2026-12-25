"""Simple single-spool turbojet matching pyCycle ``example_cycles/simple_turbojet.py``.

Component equations and maps follow NASA Glenn pyCycle 4.4.1 (Apache License 2.0).
"""

from typing import Dict, Tuple

from cycle_solver.components import Cycle
from cycle_solver.engine import DEGR, FT, GC, Engine, Flow


def _core(c: Cycle, W, N, FAR, PRt, fc, maps, *, Rline=None):
    f2, ram = c.inlet("inlet", fc, W, 1.0)
    if c.design:
        comp_kw = dict(PR=c.e.input("PRc", 13.5), eff=c.e.input("eff_c", 0.83))
    else:
        comp_kw = dict(Rline=Rline, W_from_map=W is None)
    f3, pc = c.compressor("comp", f2, N, maps["AXI5"], **comp_kw)
    f4, wf = c.burner("burner", f3, FAR, dPqP=0.03)
    f5, pt = c.turbine(
        "turb",
        f4,
        N,
        maps["LPT2269"],
        PRt,
        eff=c.e.input("eff_t", 0.86) if c.design else None,
    )
    Fg, A8 = c.nozzle("nozz", f5, fc[0], Cv=0.99)
    return f2, f3, f4, f5, pc, pt, wf, Fg, A8, ram


def _perf(e: Engine, f2: Flow, f3: Flow, Fg, ram, wf):
    e.scope = e.title
    Fn = Fg - ram
    e.name(Fn=Fn, Fg=Fg, OPR=f3.P / f2.P, Wfuel=wf, TSFC=wf * 3600.0 / Fn)
    return Fn


def design(gas, atm, maps) -> Tuple[Engine, Cycle]:
    """Build the simple turbojet DESIGN (sizing) engine."""
    e = Engine("design", gas, atm)
    c = Cycle(e, None, design=True)
    alt = e.input("alt", 0.0)
    mn = e.input("MN", 1e-6)
    dts = e.input("dTs", 0.0)
    Fn_target = e.input("Fn_target", 11800.0)
    T4_target = e.input("T4_target", 2370.0)
    N = e.input("N", 8070.0)

    W = e.unknown("W", 168.453135137, 1.0, 1e4)
    FAR = e.unknown("FAR", 0.0175506829934, 1e-4, 0.05)
    PRt = e.unknown("PRt", 4.46138725662, 1.001, 8.0)

    f2, f3, f4, _f5, pc, pt, wf, Fg, A8, ram = _core(
        c, W, N, FAR, PRt, e.flight(alt, mn, dts), maps
    )
    c.scale("A8", lambda: A8)
    Fn = _perf(e, f2, f3, Fg, ram, wf)
    e.residual("thrust", Fn / Fn_target - 1.0)
    e.residual("T4", f4.T / (T4_target * DEGR) - 1.0)
    e.residual("shaft power", pt / (-pc) - 1.0)
    return e.finish(), c


def offdesign(
    size: Dict[str, float],
    gas,
    atm,
    maps,
    *,
    throttle: str = "Fn",
) -> Tuple[Engine, Cycle]:
    """Build the simple turbojet off-design engine for a sized ``size`` dict."""
    if throttle not in ("Fn", "T4", "Wf"):
        raise ValueError(f"unsupported throttle mode {throttle!r}")
    e = Engine("od", gas, atm)
    c = Cycle(e, size, design=False)
    alt = e.input("alt", 0.0)
    mn = e.input("MN", 1e-6)
    dts = e.input("dTs", 0.0)
    cmd = e.input("cmd", 11000.0)

    N = e.unknown("N", 8197.38, 100.0, 2e4)
    Rline = e.unknown("Rline", 2.0, -20.0, 40.0)
    FAR = e.unknown("FAR", 0.0168, 0.0, 0.068, 1e-3)
    PRt = e.unknown("PRt", 4.669, 1.0001, 20.0)

    fc = e.flight(alt, mn, dts)
    e.scope = "comp"
    f2 = Flow(None, e.const(0.0), fc[4], fc[3], fc[2], fc[5])
    f3, pc = c.compressor("comp", f2, N, maps["AXI5"], Rline=Rline, W_from_map=True)
    f4, wf = c.burner("burner", f3, FAR, dPqP=0.03)
    f5, pt = c.turbine("turb", f4, N, maps["LPT2269"], PRt)
    Fg, A8 = c.nozzle("nozz", f5, fc[0], Cv=0.99)
    Fn = _perf(e, f2, f3, Fg, f2.W * (fc[1] / FT) / GC, wf)
    e.name(W=f2.W)

    e.residual("throat area", A8 / c.scale("A8") - 1.0)
    e.scope = "shaft"
    if throttle == "Fn":
        e.residual("throttle", Fn / cmd - 1.0)
    elif throttle == "T4":
        e.residual("throttle", f4.T / (cmd * DEGR) - 1.0)
    else:
        e.residual("throttle", wf - cmd)
    e.residual("shaft power", pt / (-pc) - 1.0)
    return e.finish(), c
