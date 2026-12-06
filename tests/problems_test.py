"""Tests for problem construction: fail-fast validation and golden baselines.

Input validation lives in ``DesignInputs`` (config_test.py). Most tests here
assert against a converged baseline, so that the solver work queued behind this suite
(#3, #8) has something to regress against.

Golden values are held to a 1e-4 relative tolerance: tight enough that any
real change to the cycle trips them, loose enough to survive last-digit
differences in BLAS/LAPACK across platforms.
"""
from types import SimpleNamespace

import openmdao.api as om
import pytest

import f404
from f404.engine_model import DESIGN_BALANCE_BOUNDS, OD_BALANCE_BOUNDS
from f404.mp_cycle import MPMixedFlowTurbofan
from f404.problems import (
    DRY_DSN_FN,
    DSN_MN,
    MAX_AB_FN,
    MAX_Tt7,
    MIL_Tt4,
    DESIGN_INPUT_PATHS,
    DesignInputs,
    InfeasibleDesignError,
    MaxTt7TooLowError,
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
    'perf.Fg': 11005.01451726,     # lbf
    'perf.TSFC': 0.62144387,
    'balance.W': 144.50217961,     # lbm/s
    'balance.BPR': 0.75287320,
    'balance.FAR_core': 0.02726330,
    'hpt.PR': 2.64068934,
    'lpt.PR': 2.44780953,
}
# The same engine at SLS max afterburner (OD at Tt7 = MAX_Tt7). Thrust is
# an output here, not a target.
MAX_AB = {
    'perf.Fg': 17705.02439903,     # lbf
    'perf.TSFC': 1.48094658,
    'balance.W': 144.41428112,     # lbm/s
    'balance.BPR': 0.75119816,
    'balance.FAR_core': 0.02726239,
    'balance.FAR_ab': 0.03726690,
    'a8_sched.A8': 331.39681755,   # in**2
    'afterburner.dPqP': 0.06600499,
}

# Lighting the afterburner moves the gas generator off dry mil by no more
# than this. The nozzle schedule's ideal-gas Γ(γ) leaves 0.24% BPR at SLS.
GAS_GENERATOR_REL = 3e-3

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
        design(DesignInputs(max_Tt7=1500.))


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
    # 6.6% at SLS max AB (#33).
    cold = _scalar(dry.get_val(f"{od}.afterburner.dPqP"))
    assert cold == pytest.approx(_scalar(dry.get_val(f"{od}.aug_ctrl.dPqP_dry")))
    assert cold == pytest.approx(0.021, abs=5e-4)
    assert _scalar(wet.get_val(f"{od}.afterburner.dPqP")) == pytest.approx(0.066, abs=5e-4)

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
    inputs = DesignInputs(**{f: getattr(defaults, f) * 0.99 for f in DESIGN_INPUT_PATHS})
    prob = om.Problem(reports=False)
    prob.model = MPMixedFlowTurbofan()
    prob.setup()
    _apply_design_inputs(prob, inputs)
    prob.final_setup()

    for field, (path, units) in DESIGN_INPUT_PATHS.items():
        assert _scalar(prob.get_val(path, units=units)) == getattr(inputs, field), field


@pytest.mark.slow
def test_every_design_input_moves_the_solved_engine(problem):
    # Landing on its path isn't enough: hp_shaft.HPX did, and the shaft
    # balances never read it (#60). One linear solve gives every field's
    # total derivative on outputs that DESIGN and OD sizing set.
    prob, _ = problem
    of = ['DESIGN.perf.TSFC', 'DESIGN.balance.W', 'DESIGN.balance.BPR',
          'OD.perf.Fn', 'OD.balance.LP_Nmech', 'OD.balance.HP_Nmech']
    totals = prob.compute_totals(of=of, wrt=[p for p, _ in DESIGN_INPUT_PATHS.values()])

    for field, (path, _) in DESIGN_INPUT_PATHS.items():
        assert any(abs(totals[o, path]).max() > 1e-6 for o in of), field


@pytest.mark.parametrize('inputs', [
    {'fan_eff': 1.05},
    DesignInputs().model_copy(update={'fan_eff': 1.05}),   # copy skips validation
])
def test_design_validates_its_inputs_before_building_anything(inputs):
    with pytest.raises(ValueError, match='fan_eff'):
        design(inputs)


@pytest.mark.slow
def test_design_allows_valid_temperature_only_engine_below_default_min_ab_tt7():
    # 1800 R sits above Tt6 (~1502 R) and below both MIL_Tt4 (3100 R) and the
    # default PlaSchedule.min_ab_Tt7 (1900 R), so it is a valid min-AB setting
    # that still burns augmentor fuel.
    eng = design(DesignInputs(max_Tt7=1800.0))
    od = eng.prob.model.od_pt
    assert eng.inputs.max_Tt7 == 1800.0
    assert _scalar(eng.prob.get_val(f'{od}.afterburner.Fl_O:tot:T', units='degR')) == pytest.approx(1800.0, abs=0.05)
    assert _scalar(eng.prob.get_val(f'{od}.balance.FAR_ab')) > 1e-3


@pytest.mark.slow
def test_a_lower_thrust_target_sizes_a_smaller_engine():
    # Confirms fn_target is actually wired to the sizing balance rather than
    # only being validated — the defaults alone can't show that.
    prob = design(DesignInputs(fn_target=DRY_DSN_FN * 0.8)).prob

    assert _scalar(prob.get_val('DESIGN.perf.Fn', units='lbf')) == pytest.approx(
        DRY_DSN_FN * 0.8, rel=1e-6)
    assert _scalar(prob.get_val('DESIGN.balance.W', units='lbm/s')) < \
        DRY_DESIGN['balance.W']
    # Mass flow scales with thrust; the cycle itself is unchanged.
    assert _scalar(prob.get_val('DESIGN.balance.BPR')) == pytest.approx(
        DRY_DESIGN['balance.BPR'], rel=REL)


# ── Airflow guess seeding and DESIGN feasibility diagnostics (#57) ────────────

class _DesignStub:
    """Minimal Problem stand-in for testing ``_check_design_feasibility``."""

    def __init__(self, values, *, res_norm=1e-10, atol=1e-5, rtol=1e-9, norm0=1.0):
        self._values = dict(values)
        dsn = SimpleNamespace(
            _residuals=SimpleNamespace(get_norm=lambda: res_norm),
            nonlinear_solver=SimpleNamespace(
                options={'atol': atol, 'rtol': rtol},
                _norm0=norm0,
            ),
        )
        self.model = SimpleNamespace(_get_subsystem=lambda name: dsn)

    def __getitem__(self, key):
        return self._values[key]

    def get_val(self, key, units=None):
        return self._values[key]


_CLEAN_DESIGN = {
    'DESIGN.balance.W': 144.5,
    'DESIGN.balance.BPR': 0.75,
    'DESIGN.balance.FAR_core': 0.027,
    'DESIGN.balance.hpt_PR': 2.64,
    'DESIGN.balance.lpt_PR': 2.45,
    'DESIGN.perf.Fn': 11000.0,
}


def test_infeasible_design_error_is_exported_and_parents_max_tt7_error():
    assert f404.InfeasibleDesignError is InfeasibleDesignError
    assert 'InfeasibleDesignError' in f404.__all__
    assert issubclass(InfeasibleDesignError, ValueError)
    assert issubclass(MaxTt7TooLowError, InfeasibleDesignError)
    assert MaxTt7TooLowError('too low').saturated == ()


def test_airflow_initial_guesses_scale_with_fn_target_and_preserve_default():
    prob = om.Problem(reports=False)
    prob.model = mp = MPMixedFlowTurbofan()
    prob.setup()

    default = DesignInputs()
    _apply_design_inputs(prob, default)
    _apply_od_inputs(prob, mp.od_pt, default.mil_Tt4, default.fn_target)
    assert _scalar(prob['DESIGN.balance.W']) == 120.0
    assert _scalar(prob[f'{mp.od_pt}.balance.W']) == 100.0

    small = DesignInputs(fn_target=6000.0)
    _apply_design_inputs(prob, small)
    _apply_od_inputs(prob, mp.od_pt, small.mil_Tt4, small.fn_target)
    assert _scalar(prob['DESIGN.balance.W']) == pytest.approx(120.0 * 6000.0 / DRY_DSN_FN)
    assert _scalar(prob[f'{mp.od_pt}.balance.W']) == pytest.approx(100.0 * 6000.0 / DRY_DSN_FN)

    huge = DesignInputs(fn_target=50000.0)
    _apply_design_inputs(prob, huge)
    _apply_od_inputs(prob, mp.od_pt, huge.mil_Tt4, huge.fn_target)
    assert _scalar(prob['DESIGN.balance.W']) == DESIGN_BALANCE_BOUNDS['W'][1]
    assert _scalar(prob[f'{mp.od_pt}.balance.W']) == OD_BALANCE_BOUNDS['W'][1]


@pytest.mark.parametrize('fn_target, w_val, fn_val, expected_word', [
    (15500.0, 200.0, 15224.7, 'too large'),
    (1500.0, 25.0, 1903.1, 'too small'),
])
def test_check_design_feasibility_reports_thrust_range_for_w_only_saturation(
        fn_target, w_val, fn_val, expected_word):
    stub = _DesignStub({**_CLEAN_DESIGN, 'DESIGN.balance.W': w_val, 'DESIGN.perf.Fn': fn_val})
    cause = om.AnalysisError('Newton failed')

    with pytest.raises(InfeasibleDesignError) as excinfo:
        _check_design_feasibility(stub, DesignInputs(fn_target=fn_target), cause=cause)

    err = excinfo.value
    assert err.saturated == ('balance.W',)
    assert err.__cause__ is cause
    msg = str(err)
    assert expected_word in msg
    assert 'usable range' in msg and 'specific thrust' in msg


def test_check_design_feasibility_omits_thrust_range_when_multiple_balances_saturate():
    stub = _DesignStub({
        **_CLEAN_DESIGN,
        'DESIGN.balance.W': 200.0,
        'DESIGN.balance.BPR': 0.25,
        'DESIGN.balance.hpt_PR': 3.0,
        'DESIGN.perf.Fn': 10.0,
    })

    with pytest.raises(InfeasibleDesignError) as excinfo:
        _check_design_feasibility(stub, DesignInputs(mil_Tt4=2500.0))

    err = excinfo.value
    assert err.saturated == ('balance.W', 'balance.BPR', 'balance.hpt_PR')
    assert 'specific thrust' not in str(err)


def test_check_design_feasibility_wraps_unbound_design_analysis_error_only():
    # Unbound DESIGN AnalysisError -> wrapped with saturated=().
    failed_design = _DesignStub(_CLEAN_DESIGN, res_norm=float('nan'))
    cause = om.AnalysisError("Solver 'NL: Newton' on system 'DESIGN': NaN")
    with pytest.raises(InfeasibleDesignError, match='no balance state at bounds') as excinfo:
        _check_design_feasibility(failed_design, DesignInputs(hpc_PR=12.0), cause=cause)
    assert excinfo.value.saturated == ()
    assert excinfo.value.__cause__ is cause

    # Converged DESIGN with OD AnalysisError -> returns so caller re-raises AnalysisError.
    converged_design = _DesignStub(_CLEAN_DESIGN, res_norm=1e-10)
    _check_design_feasibility(converged_design, DesignInputs(), cause=om.AnalysisError('OD failed'))

    # Unbound RuntimeError -> returns so wiring/singular-Jacobian RuntimeError propagates.
    _check_design_feasibility(failed_design, DesignInputs(), cause=RuntimeError('singular'))


@pytest.mark.slow
def test_smaller_thrust_target_sizes_cleanly_in_design_and_od():
    # Regression for #57 / #58 review: fixed OD.balance.W = 100 choked smaller
    # sized engines on iteration 1.
    eng = design(DesignInputs(fn_target=6000.0))
    assert _scalar(eng.prob.get_val('DESIGN.perf.Fn', units='lbf')) == pytest.approx(6000.0, rel=1e-6)
    assert _scalar(eng.prob.get_val('DESIGN.balance.W', units='lbm/s')) == pytest.approx(78.8, rel=1e-2)


@pytest.mark.slow
def test_infeasible_high_thrust_target_raises_with_feasible_range():
    with pytest.raises(InfeasibleDesignError, match=r'too large .*max ≈ .*usable range') as excinfo:
        design(DesignInputs(fn_target=15500.0))
    assert excinfo.value.saturated == ('balance.W',)


@pytest.mark.slow
def test_bound_clipped_converged_design_is_rejected():
    # 15,150 lbf converges in DESIGN at W ≈ 199 lbm/s, inside the 1% saturation
    # margin of the 200 lbm/s bound; design() rejects it rather than letting
    # OD sweeps fail on the first point.
    with pytest.raises(InfeasibleDesignError, match=r'balance\.W') as excinfo:
        design(DesignInputs(fn_target=15150.0))
    assert excinfo.value.saturated == ('balance.W',)


@pytest.mark.slow
def test_infeasible_low_mil_tt4_names_saturated_cycle_balances():
    with pytest.raises(InfeasibleDesignError, match=r'balance\.BPR.*balance\.hpt_PR') as excinfo:
        design(DesignInputs(mil_Tt4=2500.0))
    assert excinfo.value.saturated == ('balance.BPR', 'balance.hpt_PR')
