"""Tests for problem construction: fail-fast validation and golden baselines.

Input validation lives in ``DesignInputs`` (config_test.py). Most tests here
assert against a converged baseline, so that the solver work queued behind this suite
(#3, #8) has something to regress against.

Golden values are held to a 1e-4 relative tolerance: tight enough that any
real change to the cycle trips them, loose enough to survive last-digit
differences in BLAS/LAPACK across platforms.
"""
from types import SimpleNamespace

import pytest

pytest.importorskip('pycycle', reason='requires f404[pycycle]')

import openmdao.api as om

import f404
from f404 import problems as problems_mod
from f404.engine_model import DESIGN_BALANCE_BOUNDS, OD_BALANCE_BOUNDS
from f404.mp_cycle import MPMixedFlowTurbofan
from f404.problems import (
    DRY_DSN_FN,
    DSN_MN,
    MAX_AB_FN,
    MAX_Tt7,
    MIL_Tt4,
    DESIGN_INPUT_PATHS,
    DesignConvergenceError,
    DesignInputs,
    InfeasibleDesignError,
    MaxTt7TooLowError,
    _W_GUESS_REF_FN,
    _apply_design_inputs,
    _apply_od_inputs,
    _check_design_feasibility,
    design,
)
from f404.sweep_utils import STATIC_MN, _scalar

REL = 1e-4

# Converged DESIGN-point baseline, SLS (0 ft, MN 0.001), dry mil.
# Fn is the balance target, not a result; the rest fall out of the cycle.
DRY_DESIGN = {
    'perf.Fg': 11005.00468688,     # lbf
    'perf.TSFC': 0.62665375,
    'balance.W': 144.21641921,     # lbm/s
    'balance.BPR': 0.74257524,
    'balance.FAR_core': 0.02738450,
    'hpt.PR': 2.64608144,
    'lpt.PR': 2.44282146,
}
# The same engine at SLS max afterburner (OD at Tt7 = MAX_Tt7). Thrust is
# an output here, not a target.
MAX_AB = {
    'perf.Fg': 17696.33425247,     # lbf
    'perf.TSFC': 1.58677656,
    'balance.W': 144.22820724,     # lbm/s
    'balance.BPR': 0.74300274,
    'balance.FAR_core': 0.02738490,
    'balance.FAR_ab': 0.04078924,
    'a8_sched.A8': 330.80708075,   # in**2
    'afterburner.dPqP': 0.06554629,
}

# Lighting the afterburner moves the gas generator off dry mil by no more
# than this. The nozzle schedule's ideal-gas Γ(γ) leaves ~0.32% fan Rline
# shift at SLS max AB (with burned-fraction unburned AB mass flow).
GAS_GENERATOR_REL = 4e-3

# Mechanical spool speeds the engine is sized at (mp_cycle.py input defaults).
DSN_LP_NMECH = 10000.  # rpm
DSN_HP_NMECH = 14000.  # rpm


def assert_matches_baseline(prob, point, baseline):
    for var, expected in baseline.items():
        actual = _scalar(prob.get_val(f'{point}.{var}'))
        assert actual == pytest.approx(expected, rel=REL), (
            f"{point}.{var} drifted: {actual:.8f} vs baseline {expected:.8f}"
        )


# ── Max-AB target ─────────────────────────────────────────────────────────────

@pytest.mark.slow
def test_max_ab_target_at_or_below_the_augmentor_inlet_is_rejected():
    # The OD point reads any Tt7 command at or below Tt6 (~1502 R at SLS mil)
    # as dry. design() promises max AB, so it must raise rather than
    # hand back a dry engine with no error.
    with pytest.raises(MaxTt7TooLowError, match=r'max_Tt7 must exceed .* Tt6 = 150\d\.\d R'):
        design(DesignInputs(max_Tt7=1500.), solver='pycycle')


def test_design_is_sized_at_the_sweeps_static_mach():
    # #37: sizing at MN 0.01 while the sweeps' static runs at 0.001 left SLS
    # dry mil making 11,045 lbf against the 11,000 lbf target.
    assert DSN_MN == STATIC_MN


# ── DESIGN (dry mil) baseline ─────────────────────────────────────────────────

@pytest.mark.slow
def test_design_point_baseline(problem):
    """DESIGN meets thrust, burner exit temperature, mixer ER, and golden values."""
    prob, _ = problem

    assert _scalar(prob.get_val('DESIGN.perf.Fn', units='lbf')) == pytest.approx(
        DRY_DSN_FN, rel=1e-6)
    assert_matches_baseline(prob, 'DESIGN', DRY_DESIGN)
    assert _scalar(prob.get_val('DESIGN.burner.Fl_O:tot:T', units='degR')) == \
        pytest.approx(MIL_Tt4, rel=1e-6)
    # The DESIGN BPR balance drives mixer.ER (core Pt / bypass Pt) to 1.0;
    # BPR itself is whatever the thermodynamics require to get there. An ER
    # off 1.0 means that balance did not actually close.
    assert _scalar(prob.get_val('DESIGN.mixer.ER')) == pytest.approx(1.0, rel=1e-6)


# ── Off-design consistency ────────────────────────────────────────────────────

@pytest.mark.slow
def test_dry_off_design_reproduces_the_design_point(dry_mil):
    """OD, dry at design conditions, must recover the design solve, spool speeds,
    and nozzle throat.

    Both points are set to the same altitude, Mach and power targets, so any
    disagreement means the design-to-off-design handoff — map scalars, station
    areas and the augmentor loss wired in mp_cycle.py — is dropping something.
    """
    prob, mp = dry_mil
    pt = mp.od_pt

    for var in ('perf.Fn', 'perf.TSFC', 'balance.W', 'balance.BPR',
                'balance.FAR_core', 'afterburner.dPqP',
                'mixed_nozz.Throat:stat:area'):
        dsn = _scalar(prob.get_val(f'DESIGN.{var}'))
        off_design = _scalar(prob.get_val(f"{pt}.{var}"))
        assert off_design == pytest.approx(dsn, rel=REL), (
            f"{var}: OD {off_design:.8f} != DESIGN {dsn:.8f} at identical "
            f"conditions"
        )
    # LP/HP Nmech are fixed inputs at DESIGN and solved-for states at OD, so
    # recovering them is an independent check on the shaft power balances.
    assert _scalar(prob.get_val(f'{pt}.balance.LP_Nmech', units='rpm')) == \
        pytest.approx(DSN_LP_NMECH, rel=REL)
    assert _scalar(prob.get_val(f'{pt}.balance.HP_Nmech', units='rpm')) == \
        pytest.approx(DSN_HP_NMECH, rel=REL)
    assert _scalar(prob.get_val(f"{pt}.a8_sched.A8")) == pytest.approx(
        _scalar(prob.get_val('DESIGN.mixed_nozz.Throat:stat:area')), rel=1e-6)


# ── Max afterburner baseline ──────────────────────────────────────────────────

@pytest.mark.slow
def test_max_afterburner_baseline(problem):
    """SLS max AB hits the calibrated wet thrust, golden outputs, Tt7, and open throat."""
    prob, mp = problem
    od = mp.od_pt

    # MAX_Tt7 is chosen, given the augmentor loss, so that the dry-sized
    # engine makes the F404's SLS max-AB thrust; at 3800 R it overshoots (#2).
    assert _scalar(prob.get_val(f"{od}.perf.Fn", units='lbf')) == \
        pytest.approx(MAX_AB_FN, rel=REL)
    assert_matches_baseline(prob, od, MAX_AB)
    # BalanceComp normalises the residual by rhs, so Newton's atol (1e-5)
    # allows ~0.04 R at 3600 R. The warm start from dry mil lands closer.
    assert _scalar(prob.get_val(f"{od}.afterburner.Fl_O:tot:T",
                                units='degR')) == pytest.approx(MAX_Tt7, abs=0.01)
    # Hot augmented flow needs a bigger nozzle to pass the same gas-generator
    # flow: about 1.7x the DESIGN throat at max AB.
    assert _scalar(prob.get_val(f'{od}.mixed_nozz.Throat:stat:area')) > \
        1.5 * _scalar(prob.get_val('DESIGN.mixed_nozz.Throat:stat:area'))


@pytest.mark.slow
def test_wet_vs_dry_augmentor_and_gas_generator(problem, dry_mil):
    """Compare SLS max AB against SLS dry mil: augmentor loss, gas-generator
    invariance, augmentor fuel flow, and TSFC jump."""
    (wet, mp), (dry, _) = problem, dry_mil
    od = mp.od_pt

    # About 2.1% cold at the design augmentor inlet (also in DESIGN), about
    # 6.5% at SLS max AB (#33, recalibrated to 3584.20 R in #35).
    cold = _scalar(dry.get_val(f"{od}.afterburner.dPqP"))
    assert cold == pytest.approx(_scalar(dry.get_val(f"{od}.aug_ctrl.dPqP_dry")))
    assert cold == pytest.approx(0.021, abs=5e-4)
    assert _scalar(wet.get_val(f"{od}.afterburner.dPqP")) == pytest.approx(0.0655, abs=5e-4)

    # The nozzle schedule's job (#8, wet half): the F404 holds N1 and T5.6
    # through the AB range, so the fan and core should not see light-off.
    for var in ('balance.W', 'balance.BPR', 'balance.LP_Nmech',
                'balance.HP_Nmech', 'fan.map.RlineMap',
                'mixer_duct.Fl_O:tot:P'):
        assert _scalar(wet.get_val(f'{od}.{var}')) == pytest.approx(
            _scalar(dry.get_val(f'{od}.{var}')), rel=GAS_GENERATOR_REL), var

    assert _scalar(wet.get_val(f"{od}.balance.FAR_ab")) > 0.
    # When dry, the balance root sits on its zero lower bound.
    assert _scalar(dry.get_val(f"{od}.balance.FAR_ab")) == \
        pytest.approx(0., abs=1e-12)

    # Coarse physical sanity check independent of golden numbers.
    dry_tsfc = _scalar(dry.get_val(f"{od}.perf.TSFC"))
    wet_tsfc = _scalar(wet.get_val(f"{od}.perf.TSFC"))
    assert wet_tsfc > 2 * dry_tsfc


# ── Off-nominal sizing ────────────────────────────────────────────────────────

def test_every_design_input_reaches_the_model():
    # Each field must land on its model path, not stop at the config object
    # (#47). max_Tt7 is the OD max-AB command, set by design() after the dry solve.
    assert set(DESIGN_INPUT_PATHS) == set(DesignInputs.model_fields) - {'max_Tt7'}
    defaults = DesignInputs()
    inputs = DesignInputs(**{f: getattr(defaults, f) * 0.99 for f in DESIGN_INPUT_PATHS} | {'HPX': 250.})
    prob = om.Problem(reports=False)
    prob.model = MPMixedFlowTurbofan()
    prob.setup()
    _apply_design_inputs(prob, inputs)
    prob.final_setup()

    for field, (path, units) in DESIGN_INPUT_PATHS.items():
        assert _scalar(prob.get_val(path, units=units)) == getattr(inputs, field), field


@pytest.mark.slow
def test_every_design_input_moves_the_solved_engine(problem):
    # Landing on its path isn't enough: hp_shaft.HPX once did while the shaft
    # balances never read it (#60). One linear solve gives every field's
    # total derivative on outputs that DESIGN and OD sizing set.
    prob, _ = problem
    of = ['DESIGN.perf.TSFC', 'DESIGN.balance.W', 'DESIGN.balance.BPR',
          'OD.perf.Fn', 'OD.balance.LP_Nmech', 'OD.balance.HP_Nmech']
    totals = prob.compute_totals(of=of, wrt=[p for p, _ in DESIGN_INPUT_PATHS.values()])

    for field, (path, _) in DESIGN_INPUT_PATHS.items():
        assert any(abs(totals[o, path]).max() > 1e-6 for o in of), field


@pytest.mark.slow
def test_hp_power_extraction_loads_the_hp_spool(problem):
    base, _ = problem
    prob = design(DesignInputs(HPX=250.), solver='pycycle').prob

    def ratio(path):
        return _scalar(prob.get_val(path)) / _scalar(base.get_val(path))

    for pt in ('DESIGN', 'OD'):
        # The HPT carries the compressor plus the extraction; the LP spool has none.
        assert _scalar(prob.get_val(f'{pt}.hp_shaft.pwr_in', units='hp')) == pytest.approx(
            250. - _scalar(prob.get_val(f'{pt}.hp_shaft.pwr_out', units='hp')), rel=1e-6)
        assert _scalar(prob.get_val(f'{pt}.lp_shaft.pwr_net', units='hp')) == pytest.approx(0., abs=0.1)
    # At fixed thrust and Tt4 the core grows, so BPR falls and dry fuel rises.
    assert ratio('DESIGN.balance.hpt_PR') > 1.01
    assert ratio('DESIGN.balance.BPR') < 0.97
    assert ratio('DESIGN.burner.Wfuel') > 1.01
    # At fixed Tt4 and Tt7, the re-sized engine makes less max-AB thrust.
    assert ratio('OD.perf.Fn') < 0.997


@pytest.mark.parametrize('inputs', [
    {'fan_eff': 1.05},
    DesignInputs().model_copy(update={'fan_eff': 1.05}),   # copy skips validation
])
def test_design_validates_its_inputs_before_building_anything(inputs):
    with pytest.raises(ValueError, match='fan_eff'):
        design(inputs, solver='pycycle')


@pytest.mark.slow
def test_design_allows_valid_temperature_only_engine_below_default_min_ab_tt7():
    # 1800 R sits above Tt6 (~1502 R) and below both MIL_Tt4 (3100 R) and the
    # default PlaSchedule.min_ab_Tt7 (1900 R), so it is a valid min-AB setting
    # that still burns augmentor fuel.
    eng = design(DesignInputs(max_Tt7=1800.0), solver='pycycle')
    od = eng.prob.model.od_pt
    assert eng.inputs.max_Tt7 == 1800.0
    assert _scalar(eng.prob.get_val(f'{od}.afterburner.Fl_O:tot:T', units='degR')) == pytest.approx(1800.0, abs=0.05)
    assert _scalar(eng.prob.get_val(f'{od}.balance.FAR_ab')) > 1e-3


@pytest.mark.slow
def test_a_lower_thrust_target_sizes_a_smaller_engine():
    # Confirms fn_target is wired to the sizing balance and scaled OD W guesses
    # keep smaller engines (W ≈ 78.8 lbm/s < 100 lbm/s) from choking in OD (#57).
    prob = design(DesignInputs(fn_target=6000.0), solver='pycycle').prob

    assert _scalar(prob.get_val('DESIGN.perf.Fn', units='lbf')) == pytest.approx(
        6000.0, rel=1e-6)
    assert _scalar(prob.get_val('DESIGN.balance.W', units='lbm/s')) == pytest.approx(
        78.8, rel=1e-2)
    # Mass flow scales with thrust; the cycle itself is unchanged.
    assert _scalar(prob.get_val('DESIGN.balance.BPR')) == pytest.approx(
        DRY_DESIGN['balance.BPR'], rel=REL)


# ── Airflow guess seeding and DESIGN feasibility diagnostics (#57) ────────────

class _DesignStub:
    """Minimal Problem stand-in for testing guess seeding and DESIGN diagnostics."""

    def __init__(self, values=(), *, res_norm=1e-10, residuals=None):
        self._values = dict(values)
        res_map = {'balance.BPR': 0.0, 'balance.FAR_core': 0.0} if residuals is None else residuals
        res = SimpleNamespace(get_norm=lambda: res_norm, items=res_map.items)
        dsn = SimpleNamespace(
            _residuals=res,
            nonlinear_solver=SimpleNamespace(
                options={'atol': 1e-5, 'rtol': 1e-9},
                _norm0=1.0,
            ),
        )
        self.model = SimpleNamespace(_get_subsystem=lambda name: dsn)

    def __getitem__(self, key):
        return self._values[key]

    def __setitem__(self, key, value):
        self._values[key] = value

    def get_val(self, key, units=None):
        return self._values[key]

    def set_val(self, key, value, units=None):
        self._values[key] = value


_CLEAN_DESIGN = {
    'DESIGN.balance.W': 144.5,
    'DESIGN.balance.BPR': 0.75,
    'DESIGN.balance.FAR_core': 0.027,
    'DESIGN.balance.hpt_PR': 2.64,
    'DESIGN.balance.lpt_PR': 2.45,
    'DESIGN.perf.Fn': 11000.0,
}


def test_design_errors_are_exported_with_distinct_contracts():
    assert f404.InfeasibleDesignError is InfeasibleDesignError
    assert f404.DesignConvergenceError is DesignConvergenceError
    assert {'InfeasibleDesignError', 'DesignConvergenceError'} <= set(f404.__all__)
    assert issubclass(InfeasibleDesignError, ValueError)
    assert issubclass(MaxTt7TooLowError, InfeasibleDesignError)
    assert issubclass(DesignConvergenceError, RuntimeError)
    assert not issubclass(DesignConvergenceError, om.AnalysisError)
    assert not issubclass(DesignConvergenceError, ValueError)
    assert MaxTt7TooLowError('too low').saturated == ()


def test_airflow_initial_guesses_scale_from_calibration_reference(monkeypatch):
    prob = _DesignStub()

    default = DesignInputs()
    _apply_design_inputs(prob, default)
    _apply_od_inputs(prob, 'OD', default)
    assert prob['DESIGN.balance.W'] == 120.0
    assert prob['OD.balance.W'] == 100.0

    # Changing DRY_DSN_FN must not break scaling back to the 11,000 lbf seed calibration.
    monkeypatch.setattr(problems_mod, 'DRY_DSN_FN', 4000.0)
    small = DesignInputs(fn_target=4000.0)
    _apply_design_inputs(prob, small)
    _apply_od_inputs(prob, 'OD', small)
    assert prob['DESIGN.balance.W'] == pytest.approx(120.0 * 4000.0 / _W_GUESS_REF_FN)
    assert prob['OD.balance.W'] == pytest.approx(100.0 * 4000.0 / _W_GUESS_REF_FN)

    # Extreme thrust targets clamp DESIGN inside the interior (not onto the wall),
    # while OD clamps to hard bounds so raising OD_BALANCE_BOUNDS['W'][1] (#38)
    # cannot push a small engine's lower seed above its sized airflow.
    huge = DesignInputs(fn_target=50000.0)
    _apply_design_inputs(prob, huge)
    _apply_od_inputs(prob, 'OD', huge)
    assert prob['DESIGN.balance.W'] < DESIGN_BALANCE_BOUNDS['W'][1]
    assert prob['OD.balance.W'] == OD_BALANCE_BOUNDS['W'][1]

    tiny = DesignInputs(fn_target=2150.0)
    _apply_od_inputs(prob, 'OD', tiny)
    seed_200 = prob['OD.balance.W']
    monkeypatch.setitem(problems_mod.OD_BALANCE_BOUNDS, 'W', (25.0, 300.0))
    _apply_od_inputs(prob, 'OD', tiny)
    assert prob['OD.balance.W'] == seed_200 == 25.0


def test_check_design_feasibility_accepts_interior_non_w_roots_and_guards_w_margin():
    # Legitimate interior non-W root within 1% of hpt_PR=5.0 passes on a converged
    # solve, even when a downstream OD error fires in the same run_model() call.
    near_bound = _DesignStub({**_CLEAN_DESIGN, 'DESIGN.balance.hpt_PR': 4.98}, res_norm=1e-10)
    _check_design_feasibility(near_bound, DesignInputs())
    _check_design_feasibility(near_bound, DesignInputs(), cause=om.AnalysisError('OD failed'))

    # A non-W state pinned flat on the wall still raises.
    clipped_hpt = _DesignStub({**_CLEAN_DESIGN, 'DESIGN.balance.hpt_PR': 5.0})
    with pytest.raises(InfeasibleDesignError) as excinfo:
        _check_design_feasibility(clipped_hpt, DesignInputs())
    assert excinfo.value.saturated == ('balance.hpt_PR',)

    # Converged DESIGN W inside OD's 1% margin raises so Engine.home() never fails on W.
    near_w = _DesignStub({**_CLEAN_DESIGN, 'DESIGN.balance.W': 199.0, 'DESIGN.perf.Fn': 15150.0})
    with pytest.raises(InfeasibleDesignError, match=r'balance\.W') as excinfo:
        _check_design_feasibility(near_w, DesignInputs(fn_target=15150.0))
    assert excinfo.value.saturated == ('balance.W',)


@pytest.mark.parametrize('fn_target, w_val, fn_val, side', [
    (15500.0, 200.0, 15224.7, 'upper'),
    (1500.0, 25.0, 1903.1, 'lower'),
])
def test_check_design_feasibility_reports_thrust_range_for_closed_w_only_saturation(
        fn_target, w_val, fn_val, side):
    stub = _DesignStub(
        {**_CLEAN_DESIGN, 'DESIGN.balance.W': w_val, 'DESIGN.perf.Fn': fn_val},
        res_norm=0.02,
        residuals={'balance.W': -0.02, 'balance.BPR': 1e-15},
    )
    cause = om.AnalysisError('Newton failed')

    with pytest.raises(InfeasibleDesignError) as excinfo:
        _check_design_feasibility(stub, DesignInputs(fn_target=fn_target), cause=cause)

    err = excinfo.value
    assert err.saturated == ('balance.W',)
    assert err.__cause__ is cause
    msg = str(err)
    assert side in msg and 'specific thrust' in msg and 'Fn/W ≈' in msg


def test_check_design_feasibility_omits_thrust_range_when_cycle_unclosed_or_multi_hit():
    # Unclosed non-W residual with only W at bound must NOT fabricate a thrust range.
    unclosed = _DesignStub(
        {**_CLEAN_DESIGN, 'DESIGN.balance.W': 200.0, 'DESIGN.perf.Fn': 11720.0},
        res_norm=1e3,
        residuals={'balance.W': -0.2, 'balance.BPR': 0.44},
    )
    with pytest.raises(InfeasibleDesignError) as excinfo:
        _check_design_feasibility(unclosed, DesignInputs(fn_target=20000.0),
                                  cause=om.AnalysisError('NaN at iter 0'))
    assert excinfo.value.saturated == ('balance.W',)
    assert 'specific thrust' not in str(excinfo.value)

    multi = _DesignStub(
        {**_CLEAN_DESIGN, 'DESIGN.balance.W': 200.0, 'DESIGN.balance.BPR': 0.05,
         'DESIGN.balance.hpt_PR': 5.0, 'DESIGN.perf.Fn': 10.0},
        res_norm=1.0,
    )
    with pytest.raises(InfeasibleDesignError) as excinfo:
        _check_design_feasibility(multi, DesignInputs(mil_Tt4=2500.0), cause=om.AnalysisError('failed'))
    assert excinfo.value.saturated == ('balance.W', 'balance.BPR', 'balance.hpt_PR')
    assert 'specific thrust' not in str(excinfo.value)


def test_check_design_feasibility_splits_convergence_error_and_preserves_other_errors():
    # Unbound DESIGN AnalysisError -> DesignConvergenceError (AnalysisError subclass).
    failed_design = _DesignStub(_CLEAN_DESIGN, res_norm=float('nan'))
    cause = om.AnalysisError("Solver 'NL: Newton' on system 'DESIGN': NaN")
    with pytest.raises(DesignConvergenceError, match='no balance state at bounds') as excinfo:
        _check_design_feasibility(failed_design, DesignInputs(hpc_PR=5.0), cause=cause)
    assert excinfo.value.__cause__ is cause

    # Converged DESIGN with OD AnalysisError -> returns so caller re-raises AnalysisError.
    converged_design = _DesignStub(_CLEAN_DESIGN, res_norm=1e-10)
    _check_design_feasibility(converged_design, DesignInputs(), cause=om.AnalysisError('OD failed'))

    # Unbound RuntimeError -> returns so wiring/singular-Jacobian RuntimeError propagates.
    _check_design_feasibility(failed_design, DesignInputs(), cause=RuntimeError('singular'))

    # Missing private OpenMDAO attributes -> falls back to letting original cause propagate.
    broken_model = _DesignStub(_CLEAN_DESIGN)
    broken_model.model = SimpleNamespace()
    _check_design_feasibility(broken_model, DesignInputs(), cause=cause)


def test_scale_w_bounds_scales_proportionally_and_fails_fast_on_degenerate_range():
    from f404.problems import Engine, PlaSchedule, _scale_w_bounds

    default_scaled = _scale_w_bounds(OD_BALANCE_BOUNDS, 11000.0)
    assert default_scaled['W'] == OD_BALANCE_BOUNDS['W']

    small = _scale_w_bounds(OD_BALANCE_BOUNDS, 3500.0)
    assert small['W'] == pytest.approx(
        (25.0 * 3500.0 / 11000.0, 350.0 * 3500.0 / 11000.0)
    )

    with pytest.raises(ValueError, match='invalid scaled W bounds'):
        _scale_w_bounds(OD_BALANCE_BOUNDS, 1e-320)

    eng = Engine(_prob=None, inputs=DesignInputs(), anchor=None,
                 schedules=PlaSchedule())
    with pytest.raises(TypeError):
        eng.od_bounds['W'] = (1.0, 2.0)


@pytest.mark.slow
def test_near_bound_converged_design_is_accepted():
    # Regression for #76 review: mil_Tt4=2800 converges with hpt_PR ≈ 2.983
    # and must not be rejected as saturated.
    eng = design(DesignInputs(mil_Tt4=2800.0), solver='pycycle')
    assert _scalar(eng.prob.get_val('DESIGN.perf.Fn', units='lbf')) == pytest.approx(DRY_DSN_FN, rel=1e-6)
    assert 2.95 < _scalar(eng.prob.get_val('DESIGN.balance.hpt_PR')) < 3.0


@pytest.mark.slow
def test_infeasible_low_specific_thrust_design_reports_w_range():
    # fan_PR=2.5 lowers specific thrust enough that 11,000 lbf saturates the
    # 200 lbm/s DESIGN W ceiling while the rest of the cycle closes cleanly.
    with pytest.raises(InfeasibleDesignError, match=r'specific thrust.*Fn/W ≈') as excinfo:
        design(DesignInputs(fan_PR=2.5), solver='pycycle')
    assert excinfo.value.saturated == ('balance.W',)


@pytest.mark.slow
def test_infeasible_low_tt4_design_raises_with_accurate_saturated():
    with pytest.raises(InfeasibleDesignError) as excinfo:
        design(DesignInputs(mil_Tt4=2200.0), solver='pycycle')
    assert excinfo.value.saturated == ('balance.BPR',)


@pytest.mark.slow
@pytest.mark.parametrize('kwargs', [
    {'mil_Tt4': 3400.0},
    {'fan_PR': 3.0},
    {'fan_PR': 3.5},
    # mil_Tt4=2700 exercises both hpt_PR > 3.0 (3.13) and BPR < 0.25 (0.21);
    # hpc_PR=8.0 sits near a platform-dependent cold-start iter-0 NaN edge.
    {'mil_Tt4': 2700.0},
])
def test_widened_off_f404_cycles_converge_design_and_od(kwargs):
    from f404.sweep_full_envelope import run_point

    eng = design(DesignInputs(**kwargs), solver='pycycle')
    tt4 = kwargs.get('mil_Tt4', 3100.0)
    row = run_point(eng, mode='dry', alt=10000, mach=0.6, dts=0, throttle=tt4 - 200)
    assert row['converged']


@pytest.mark.slow
def test_a_failed_max_ab_solve_retries_with_a_linesearch(monkeypatch):
    real_run_model = om.Problem.run_model
    wet_linesearch_maxiters = []

    def fail_first_wet_solve(prob, *args, **kwargs):
        od = prob.model.od_pt
        if _scalar(prob.get_val(f'{od}.aug_ctrl.Tt7_cmd')) > 0.0:
            linesearch = prob.model._get_subsystem(od).nonlinear_solver.linesearch
            wet_linesearch_maxiters.append(linesearch.options['maxiter'])
            if len(wet_linesearch_maxiters) == 1:
                raise om.AnalysisError('forced')
        return real_run_model(prob, *args, **kwargs)

    monkeypatch.setattr(om.Problem, 'run_model', fail_first_wet_solve)
    retried = design(solver='pycycle')

    assert wet_linesearch_maxiters == [0, 5]
    od = retried.prob.model.od_pt
    assert retried.prob.model._get_subsystem(od).nonlinear_solver.linesearch.options['maxiter'] == 0
    assert _scalar(retried.prob.get_val(f'{od}.perf.Fn', units='lbf')) == pytest.approx(
        MAX_AB_FN, rel=REL,
    )


@pytest.mark.slow
def test_scaled_w_bounds_support_a_small_engine():
    from f404.sweep_full_envelope import run_point, sweep

    small = design(DesignInputs(fn_target=3500.0), solver='pycycle')
    assert _scalar(small.prob['DESIGN.balance.W']) == pytest.approx(45.98, rel=1e-2)
    assert small.od_bounds['W'][0] < 10.0
    idle = run_point(small, mode='dry', alt=20000, mach=0.6, dts=0, throttle=2500)
    assert idle['converged'] and idle['W'] < 25.0
    pla_deck = sweep(small, alt=[0, 10000, 20000], mach=0.6, dts=0, pla=[87, 59, 31])
    pla_idle = [
        r for r in pla_deck
        if r['alt'] == 20000 and r['PLA'] == 31
    ][0]
    assert pla_idle['converged'] and pla_idle['W'] < 25.0


@pytest.mark.slow
def test_scaled_w_bounds_support_a_large_engine():
    from f404.sweep_full_envelope import run_point

    large = design(DesignInputs(fn_target=25000.0), solver='pycycle')
    assert _scalar(large.prob['DESIGN.balance.W']) > 200.0
    sls = run_point(large, mode='dry', alt=0, mach=0, dts=0, throttle=3100)
    assert sls['converged'] and sls['W'] > 200.0


@pytest.mark.slow
def test_early_newton_failure_distinguishes_convergence_error_and_omits_bogus_range(monkeypatch):
    # Cap DESIGN at one Newton iteration instead of relying on a cold-start NaN
    # like hpc_PR=5.0, whose iter-1 basin edge differs between macOS Accelerate
    # and Linux OpenBLAS. Exercises the real OpenMDAO Problem, _design_converged,
    # and _design_cycle_closed without platform-dependent solver luck.
    orig_setup = om.Problem.setup

    def _cap_design_maxiter(self, *args, **kwargs):
        result = orig_setup(self, *args, **kwargs)
        self.model.DESIGN.nonlinear_solver.options['maxiter'] = 1
        return result

    monkeypatch.setattr(om.Problem, 'setup', _cap_design_maxiter)

    # Unbound DESIGN failure raises DesignConvergenceError (not InfeasibleDesignError).
    with pytest.raises(DesignConvergenceError):
        design(DesignInputs(), solver='pycycle')

    # W-only bound hit with unclosed non-W residuals omits the specific-thrust range.
    monkeypatch.setitem(problems_mod.DESIGN_BALANCE_BOUNDS, 'W', (25.0, 130.0))
    with pytest.raises(InfeasibleDesignError) as excinfo:
        design(DesignInputs(), solver='pycycle')
    assert excinfo.value.saturated == ('balance.W',)
    assert 'specific thrust' not in str(excinfo.value)
