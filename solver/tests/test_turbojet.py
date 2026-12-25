"""End-to-end tests for simple_turbojet using the test-only fixture.

Note: accuracy claims against pyCycle use the full AIR_JETA_TAB_SPEC table in
``benchmarks/simple_turbojet/benchmark.py``, not this subsampled fixture.
"""

import math
from pathlib import Path

import numpy as np
import pytest

from cycle_solver import (
    Engine,
    SolveError,
    load_atmosphere,
    load_gas_table,
    load_maps,
    through_design,
)
from cycle_solver.examples import simple_turbojet as tj

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(scope="module")
def turbojet():
    gas = load_gas_table(FIXTURES / "air_jeta_test_only.gtgas")
    atm = load_atmosphere(FIXTURES / "atm_us1976.json")
    maps = load_maps(FIXTURES / "turbojet_maps.json")
    des, dc = tj.design(gas, atm, maps)
    sd = des.solve(strict=True)
    od, _ = tj.offdesign(dc.sizes(sd), gas, atm, maps)
    return des, sd, od, gas, atm, maps


def test_design_and_offdesign_solve(turbojet):
    _des, sd, od, *_ = turbojet
    assert sd.off_map == []
    assert abs(sd["Fn"] - 11800.0) < 1e-6
    assert abs(sd["burner.Tt"] - 2370.0) < 1e-6

    s0 = od.solve(cmd=11000.0)
    assert abs(s0["Fn"] - 11000.0) < 1e-6
    s1 = od.solve(alt=5000.0, MN=0.2, cmd=8000.0)
    assert abs(s1["Fn"] - 8000.0) < 1e-6
    assert s1.residual < 1e-9


def test_totals_and_through_design_match_finite_difference(turbojet):
    des, sd, od, *_ = turbojet
    inp = dict(alt=5000.0, MN=0.2, dTs=0.0, cmd=8000.0)
    so = od.solve(**inp)
    of = ["Fn", "TSFC", "W", "comp.PR", "turb.PR"]
    wrt = ["Fn_target", "T4_target", "PRc", "eff_c", "eff_t", "OD:alt", "OD:MN", "OD:cmd"]
    jac = through_design(des, od, of, wrt, sd.x, so.x, None, inp)

    base_d = dict(zip(des.inputs, des.defaults))
    vals = [
        base_d["Fn_target"],
        base_d["T4_target"],
        base_d["PRc"],
        base_d["eff_c"],
        base_d["eff_t"],
        inp["alt"],
        inp["MN"],
        inp["cmd"],
    ]
    h = 1e-6
    fd = np.zeros_like(jac)
    for j, x0 in enumerate(vals):
        step = h * max(abs(x0), 1.0)
        for sign in (1.0, -1.0):
            dv = dict(base_d)
            ov = dict(inp)
            key = wrt[j]
            if key.startswith("OD:"):
                ov[key[3:]] = x0 + sign * step
            else:
                dv[key] = x0 + sign * step
            s_d = des.solve(**dv)
            sizes = {
                "size:" + k[5:]: s_d[k]
                for k in des.names
                if k.startswith("size:")
            }
            s_o = od.solve(x0=so.x, **ov, **sizes)
            y = np.array([s_o[name] for name in of])
            fd[:, j] += sign * y / (2.0 * step)

    x_scale = np.array([max(abs(v), 1.0) for v in vals])
    row_max = np.abs(fd * x_scale).max(axis=1, keepdims=True)
    rel = np.abs((jac - fd) * x_scale) / row_max
    assert rel.max() < 1e-5, f"max rel diff {rel.max():.2e}\n{rel}"


def test_off_map_strict_vs_flagged(turbojet):
    _des, _sd, od, *_ = turbojet
    # High thrust pushes the compressor past its speed map boundary.
    with pytest.raises(SolveError) as exc:
        od.solve(alt=0.0, MN=1e-6, dTs=0.0, cmd=14500.0, strict=True)
    assert exc.value.code == "off_map"
    assert exc.value.component == "comp"
    assert exc.value.variable

    flagged = od.solve(alt=0.0, MN=1e-6, dTs=0.0, cmd=14500.0, strict=False)
    assert len(flagged.off_map) > 0


@pytest.mark.parametrize(
    "label,target,kwargs,expected_codes",
    [
        ("nan_thrust", "des", dict(Fn_target=math.nan), {"bad_input"}),
        ("inf_alt", "des", dict(alt=math.inf), {"bad_input"}),
        ("alt_above_table", "des", dict(alt=200_000.0), {"bad_input"}),
        ("negative_mach", "des", dict(MN=-0.1), {"bad_input"}),
        ("eff_above_one", "des", dict(eff_c=1.2), {"domain"}),
        ("pr_below_one", "des", dict(PRc=0.9), {"domain"}),
        ("t4_too_hot", "des", dict(T4_target=6000.0), {"domain", "not_converged"}),
        ("t4_below_comp_exit", "des", dict(T4_target=900.0), {"domain", "not_converged"}),
        ("impossible_thrust", "od", dict(cmd=40_000.0), {"domain", "not_converged", "singular"}),
        ("zero_thrust", "od", dict(cmd=0.0), {"domain", "not_converged", "singular"}),
        ("negative_thrust", "od", dict(cmd=-500.0), {"domain", "not_converged", "singular"}),
        ("bad_dts", "od", dict(dTs=500.0), {"bad_input"}),
    ],
)
def test_bad_inputs_raise_structured_errors(turbojet, label, target, kwargs, expected_codes):
    des, _sd, od, *_ = turbojet
    eng = des if target == "des" else od
    with pytest.raises(SolveError) as exc:
        eng.solve(strict=True, **kwargs)
    err = exc.value
    assert err.code in expected_codes, f"{label}: got {err.code} ({err})"
    assert err.component
    assert err.variable
    assert err.reason


def test_python_api_guardrails(turbojet):
    _des, sd, od, gas, atm, _maps = turbojet
    with pytest.raises(KeyError, match="unknown input"):
        od.solve(altt=0.0)
    with pytest.raises(KeyError, match="close names"):
        _ = sd["comp.Tt3"]
    with pytest.raises(TypeError, match="truth value"):
        e = Engine("guard", gas, atm)
        a = e.input("a", 1.0)
        _ = bool(a > 0.0)
