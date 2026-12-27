"""Tests for the bundled F404 gas table (ADR-0018)."""

import hashlib
import os
from pathlib import Path
import pickle
from types import SimpleNamespace

import numpy as np
import pytest

from conftest import needs_pycycle
from f404.gas_table import (
    F404_GAS_TABLE_KEYS,
    F404_GAS_TABLE_P_SLICE,
    F404_GAS_TABLE_PROPS,
    F404_GAS_TABLE_SHA256,
    F404_GAS_TABLE_SOURCE_SHA256,
    F404_GAS_TABLE_SOURCE_SIZE,
    F404_GAS_TABLE_T_SLICE,
    f404_gas_table_bounds,
    gas_table_sha256,
    load_f404_gas_table,
    out_of_table_pt,
)
from f404.sweep_utils import SweepRunner


def test_bundled_table_integrity():
    """Bundled air_jeta_f404.npz matches its documented shape, bounds, and SHA-256."""
    table = load_f404_gas_table()
    assert tuple(table.keys()) == F404_GAS_TABLE_KEYS
    assert table["FAR"].shape == (16,)
    assert table["P"].shape == (100,)
    assert table["T"].shape == (125,)
    for axis_name in ("FAR", "P", "T"):
        arr = table[axis_name]
        assert arr.dtype == np.float64
        assert not arr.flags.writeable
        assert np.all(np.isfinite(arr))
        assert np.all(np.diff(arr) > 0.0)
    for prop in F404_GAS_TABLE_PROPS:
        arr = table[prop]
        assert arr.shape == (16, 100, 125)
        assert arr.dtype == np.float64
        assert not arr.flags.writeable
        assert np.all(np.isfinite(arr))

    p_lo, p_hi, t_lo, t_hi = f404_gas_table_bounds()
    assert p_lo == pytest.approx(1000.0, rel=1e-12)
    assert p_hi == pytest.approx(6_422_325.422229369, rel=1e-12)
    assert t_lo == pytest.approx(146.48932049595845, rel=1e-12)
    assert t_hi == pytest.approx(2_823.593603095345, rel=1e-12)
    assert gas_table_sha256(table) == F404_GAS_TABLE_SHA256


@pytest.mark.skipif(
    not os.environ.get("F404_PR135_PKL"),
    reason="Set F404_PR135_PKL to verify the crop directly against PR #135 air_jetA.pkl",
)
def test_matches_pr135_source_slice():
    """Optional check confirming air_jeta_f404.npz is an exact slice of PR #135."""
    src_path = Path(os.environ["F404_PR135_PKL"])
    raw = src_path.read_bytes()
    assert len(raw) == F404_GAS_TABLE_SOURCE_SIZE
    assert hashlib.sha256(raw).hexdigest() == F404_GAS_TABLE_SOURCE_SHA256
    with src_path.open("rb") as fh:
        src = pickle.load(fh)

    table = load_f404_gas_table()
    p0, p1 = F404_GAS_TABLE_P_SLICE
    t0, t1 = F404_GAS_TABLE_T_SLICE
    assert np.array_equal(table["FAR"], np.asarray(src["FAR"], dtype=np.float64))
    assert np.array_equal(table["P"], np.asarray(src["P"][p0:p1], dtype=np.float64))
    assert np.array_equal(table["T"], np.asarray(src["T"][t0:t1], dtype=np.float64))
    for prop in F404_GAS_TABLE_PROPS:
        assert np.array_equal(
            table[prop],
            np.asarray(src[prop][:, p0:p1, t0:t1], dtype=np.float64),
        )


class _StubProblem:
    """Minimal Problem stub for testing the P/T range guard without solving."""

    def __init__(self, thermo_data, p_pa=101_325.0, t_k=300.0, overrides=None):
        self._overrides = dict(overrides or {})
        self._p_pa = p_pa
        self._t_k = t_k
        sub = SimpleNamespace(options={"thermo_data": thermo_data})
        self.model = SimpleNamespace(
            od_pt="OD",
            _get_subsystem=lambda _name: sub,
        )

    def run_model(self):
        return None

    def get_val(self, path, units=None):
        if path in self._overrides:
            return np.array([self._overrides[path]])
        if path.endswith(":P"):
            return np.array([self._p_pa])
        if path.endswith(":T"):
            return np.array([self._t_k])
        raise KeyError(path)

    def __getitem__(self, key):
        return np.array([1.0])


@needs_pycycle
def test_out_of_table_pt_guard_and_scope():
    """P/T guard flags out-of-crop stations on F404 and skips other tables."""
    f404_table = load_f404_gas_table()
    p_lo, p_hi, t_lo, t_hi = f404_gas_table_bounds()

    # In-bounds F404 subsystem passes.
    prob_ok = _StubProblem(f404_table, p_pa=101_325.0, t_k=1500.0)
    assert out_of_table_pt(prob_ok, "OD") is None

    # Out-of-bounds P (below lower bound) is flagged.
    prob_low_p = _StubProblem(f404_table, overrides={"OD.fc.Fl_O:stat:P": p_lo * 0.5})
    hit = out_of_table_pt(prob_low_p, "OD")
    assert hit is not None and hit[0] == "fc.Fl_O:stat:P" and hit[4] == "Pa"

    # Out-of-bounds T (above upper bound) is flagged and rejected by SweepRunner.
    prob_high_t = _StubProblem(
        f404_table, overrides={"OD.afterburner.Fl_O:tot:T": t_hi + 10.0}
    )
    hit_t = out_of_table_pt(prob_high_t, "OD")
    assert hit_t is not None and hit_t[0] == "afterburner.Fl_O:tot:T" and hit_t[4] == "K"

    runner = SweepRunner(prob_high_t, "OD", command=lambda _pt: None, bounds={})
    assert runner._run_point() == "table_range"

    # Custom CycleSpec using a different table is not checked against the F404 crop.
    prob_custom = _StubProblem(
        {"P": np.array([1.0, 1e7]), "T": np.array([100.0, 3500.0])},
        overrides={"OD.fc.Fl_O:stat:P": p_lo * 0.1, "OD.afterburner.Fl_O:tot:T": t_hi + 500.0},
    )
    assert out_of_table_pt(prob_custom, "OD") is None
    assert SweepRunner(prob_custom, "OD", command=lambda _pt: None, bounds={})._run_point() is None

    # A custom CycleSpec reusing load_f404_gas_table() without F404 station names
    # skips absent stations instead of raising KeyError.
    class _PartialStub(_StubProblem):
        def get_val(self, path, units=None):
            if "afterburner" in path or "mixer" in path:
                raise KeyError(path)
            return super().get_val(path, units=units)

    assert out_of_table_pt(_PartialStub(f404_table), "OD") is None


@needs_pycycle
@pytest.mark.slow
def test_table_matches_cea_between_points():
    """Bundled table agrees with pyCycle CEA within 0.5 J/(kg K) in S between knots.

    Samples off-grid midpoints across P in [10 kPa, 4 MPa], T in [220 K, 2,200 K],
    and FAR in [0, 0.05], including a low-FAR state where mixing entropy curves
    most sharply (ADR-0018, OpenMDAO/pyCycle#135).
    """
    import openmdao.api as om
    from pycycle.api import CEA_AIR_COMPOSITION, TAB_AIR_FUEL_COMPOSITION
    from pycycle.thermo.cea.species_data import janaf
    from pycycle.thermo.tabular.tabular_thermo import SetTotalTP
    from pycycle.thermo.thermo import Thermo

    table = load_f404_gas_table()
    far_ax, p_ax, t_ax = table["FAR"], table["P"], table["T"]

    def _mid(ax, target):
        idx = int(np.searchsorted(ax, target)) - 1
        idx = max(0, min(idx, len(ax) - 2))
        return 0.5 * (float(ax[idx]) + float(ax[idx + 1]))

    # (FAR, P_Pa, T_K) off-grid midpoints spanning P=[10 kPa, 4 MPa], T=[220, 2200 K], FAR=[0, 0.05]
    states = [
        (0.0, _mid(p_ax, 50_000.0), _mid(t_ax, 320.0)),
        (_mid(far_ax, 0.001), _mid(p_ax, 250_000.0), _mid(t_ax, 700.0)),
        (_mid(far_ax, 0.02), _mid(p_ax, 2_500_000.0), _mid(t_ax, 1_700.0)),
        (_mid(far_ax, 0.045), _mid(p_ax, 150_000.0), _mid(t_ax, 2_000.0)),
        (0.0, _mid(p_ax, 15_000.0), _mid(t_ax, 225.0)),
        (_mid(far_ax, 0.03), _mid(p_ax, 3_500_000.0), _mid(t_ax, 2_150.0)),
    ]

    for far, p_pa, t_k in states:
        assert 10_000.0 <= p_pa <= 4_000_000.0
        assert 220.0 <= t_k <= 2_200.0
        assert 0.0 <= far <= 0.05

    # Use ThermoAdd('CEA') + Thermo('total_TP', 'CEA') to match pyCycle's generator exactly.
    from pycycle.thermo.thermo import ThermoAdd

    prob = om.Problem(reports=False)
    mix = prob.model.add_subsystem(
        "mix",
        ThermoAdd(
            method="CEA",
            mix_mode="reactant",
            thermo_kwargs={
                "spec": janaf,
                "inflow_composition": CEA_AIR_COMPOSITION,
                "mix_composition": "Jet-A(g)",
            },
        ),
    )
    prob.model.add_subsystem(
        "cea",
        Thermo(
            mode="total_TP",
            fl_name="flow",
            method="CEA",
            thermo_kwargs={"spec": janaf, "composition": mix.output_port_data()},
        ),
    )
    prob.model.connect("mix.composition_out", "cea.composition")
    prob.model.add_subsystem(
        "tab",
        SetTotalTP(spec=table, composition=TAB_AIR_FUEL_COMPOSITION),
    )
    prob.setup()
    prob.set_solver_print(level=-1)
    prob.set_val("mix.Fl_I:stat:W", 1.0, units="kg/s")

    for far, p_pa, t_k in states:
        prob.set_val("mix.mix:ratio", far)
        prob.set_val("cea.T", t_k, units="degK")
        prob.set_val("cea.P", p_pa, units="Pa")
        prob.set_val("tab.composition", far)
        prob.set_val("tab.T", t_k, units="degK")
        prob.set_val("tab.P", p_pa, units="Pa")
        prob.run_model()
        s_cea = float(prob.get_val("cea.flow:S", units="J/kg/degK").item())
        s_tab = float(prob.get_val("tab.S", units="J/kg/degK").item())
        assert abs(s_tab - s_cea) < 0.5, (
            f"S error {s_tab - s_cea:+.3f} J/(kg K) >= 0.5 at FAR={far:.5f}, P={p_pa:.0f} Pa, T={t_k:.1f} K"
        )
