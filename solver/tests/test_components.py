"""Unit tests for Wave 2b generic cycle components and coupled tracing."""

from pathlib import Path

import pytest

from cycle_solver import (
    Cycle,
    Engine,
    load_atmosphere,
    load_gas_table,
    load_maps,
)
from cycle_solver.engine import DEGR, Var

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def tables():
    gas = load_gas_table(FIXTURES / "air_jeta_test_only.gtgas")
    atm = load_atmosphere(FIXTURES / "atm_us1976.json")
    maps = load_maps(FIXTURES / "turbojet_maps.json")
    return gas, atm, maps


def test_split_bleed_duct_exp_mn_and_coupled_scale(tables):
    gas, atm, maps = tables
    e = Engine("coupled", gas, atm)

    # Design point shares traced Var sizes directly with the off-design cycle.
    c_des = Cycle(e, None, design=True, prefix="des.")
    fc = c_des.flight(0.0, 1e-4, 0.0)
    W = e.unknown("W", 100.0, 10.0, 500.0)
    FAR = e.unknown("FAR", 0.015, 1e-4, 0.04)
    PRt = e.unknown("PRt", 2.5, 1.01, 6.0)
    BPR = e.input("BPR", 1.0)
    f2, _ram = c_des.inlet("inlet", fc, W, 1.0, MN=0.4)
    f_core, f_byp = c_des.split("splitter", f2, BPR, MN1=0.4, MN2=0.4)
    f_duct = c_des.duct("byp_duct", f_byp, 0.02, MN=0.35, expMN=2.0)
    f3, pc, bl = c_des.compressor(
        "comp",
        f_core,
        8000.0,
        maps["AXI5"],
        PR=e.const(3.0),
        eff=e.const(0.85),
        bleed={"cool": (0.05, 0.5)},
    )
    f3b, bld3 = c_des.bleed_out("bld3", f3, {"c3": 0.05})
    f4, _wf = c_des.burner("burner", f3b, FAR, dPqP=0.02, eff=0.99)
    f5, pt = c_des.turbine(
        "turb",
        f4,
        8000.0,
        maps["LPT2269"],
        PRt,
        eff=e.const(0.88),
        bleed=[(*bld3["c3"], 1.0), (*bl["cool"], 0.0)],
    )
    c_des.shaft("shaft", [pt], [pc], HPX=e.input("HPX", 50.0))
    e.residual("des.T4", f4.T / (2000.0 * DEGR) - 1.0)
    e.residual("des.W_fix", W / 100.0 - 1.0)

    # Second coupled point reads a traced Var scale from c_des.out directly.
    c_od = Cycle(e, c_des.out, design=False, prefix="od.")
    area_var = c_od.scale("inlet.area")
    assert isinstance(area_var, Var)
    e.scope = "od"
    e.name(shared_area=area_var)
    e.finish()
    sol = e.solve()
    assert abs(sol["od.shared_area"] - sol["des.inlet.area"]) < 1e-12
    assert sol["des.splitter.O1.W"] == pytest.approx(sol["des.splitter.O2.W"], rel=1e-9)
    assert f_duct is not None


def test_component_map_preserves_alpha_slice(tables):
    _gas, _atm, maps = tables
    assert maps["AXI5"].alpha_slice == 0
    assert maps["LPT2269"].alpha_slice == 0
