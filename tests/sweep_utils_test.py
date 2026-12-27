"""Unit tests for the sweep infrastructure.

Everything here runs without an ``om.Problem``: the grid builders are pure
functions, and ``SweepRunner``'s convergence guards only read scalars off the
problem, so a stub standing in for it exercises them in milliseconds. That
matters because those guards are the regression surface — they are what
distinguishes a real solution from a bound-clipped one that Newton is willing
to call converged.
"""
import re
from pathlib import Path
from types import SimpleNamespace

import math

import numpy as np
import pytest

pytest.importorskip('pycycle', reason='requires f404[pycycle]')

import openmdao.api as om

from f404 import sweep_utils as su
from f404.engine_model import BOUND_TOL_FRAC, OD_BALANCE_BOUNDS
from f404.sweep_utils import (
    DECK_COLUMNS,
    FAILURE_COLUMN,
    INPUT_COLUMNS,
    PLA_INPUT_COLUMNS,
    STATIC_MN,
    SWEEP_MAXITER,
    SweepConfigurationError,
    _TARGET_TOL_DEGR,
    SweepRunner,
    _scalar,
    build_snake_sweep,
    extract_od_results,
    generate_bridge_points,
)

OD = 'OD'

# A physically sensible mid-envelope OD state: every balance comfortably
# inside its bounds. Individual tests push one value at a time out of range.
CLEAN_STATE = {
    f'{OD}.balance.W':        144.18,
    f'{OD}.balance.BPR':      0.7528,
    f'{OD}.balance.FAR_core': 0.025,
    f'{OD}.balance.FAR_ab':   0.035,
    f'{OD}.balance.LP_Nmech': 10000.,
    f'{OD}.balance.HP_Nmech': 14000.,
}


class StubProblem:
    """Stand-in for ``om.Problem`` over the API ``SweepRunner`` and its guards use.

    ``SweepRunner._state_at_bounds`` indexes the problem directly and
    ``_target_met`` calls ``get_val``. A missing key raises rather than
    returning a default, so the two guards' different responses to an
    unreadable variable are exercised honestly: ``_state_at_bounds`` raises
    (fail closed on a drifted bounds table), ``_target_met`` rejects the
    point (fail closed on an unverifiable target).
    """

    def __init__(self, values, *, on_run=None):
        self._values = dict(values)
        self._on_run = on_run
        outputs = np.array([1.0, 2.0])
        solver = SimpleNamespace(
            options={'maxiter': 50, 'err_on_non_converge': True},
            linesearch=SimpleNamespace(options={'maxiter': 0}),
        )
        od = SimpleNamespace(
            _outputs=SimpleNamespace(asarray=lambda: outputs),
            nonlinear_solver=solver,
        )
        self.model = SimpleNamespace(_get_subsystem=lambda name: od)

    def __getitem__(self, key):
        return self._values[key]

    def get_val(self, key, units=None):
        return self._values[key]

    def set_val(self, key, val, units=None):
        self._values[key] = val

    def run_model(self):
        if self._on_run is not None:
            self._on_run(self)


def runner(values, afterburn=True, mil_Tt4=3100.):
    command = (lambda p: ('wet', mil_Tt4, p)) if afterburn else (lambda p: ('dry', p, 0.))
    return SweepRunner(StubProblem(values), od_pt=OD, command=command)


# ── build_snake_sweep ─────────────────────────────────────────────────────────

def test_snake_sweep_covers_the_full_grid():
    sweep = build_snake_sweep([0, 2500, 5000], [0., 10., -10.], [3100., 2900.])

    assert len(sweep) == 3 * 3 * 2
    assert {(p['alt'], p['dTs'], p['power']) for p in sweep} == {
        (alt, dTs, power)
        for alt in (0., 2500., 5000.)
        for dTs in (0., 10., -10.)
        for power in (3100., 2900.)
    }


def test_snake_sweep_orders_power_then_alt_then_dTs():
    sweep = build_snake_sweep([0, 2500], [0., 10.], [3100., 2900.])

    # Power is outermost: every 3100 point precedes every 2900 point.
    powers = [p['power'] for p in sweep]
    assert powers == [3100.] * 4 + [2900.] * 4
    # Altitude is next: it only advances once dTs is exhausted.
    assert [p['alt'] for p in sweep[:4]] == [0., 0., 2500., 2500.]


def test_snake_sweep_reverses_dTs_on_alternating_altitudes():
    # The whole point of the snake: consecutive points stay neighbours across
    # an altitude step instead of jumping the full dTs span, which is what
    # gives Newton a usable warm start.
    dTs_values = [0., 10., 20.]
    sweep = build_snake_sweep([0, 2500, 5000], dTs_values, [3100.])

    assert [p['dTs'] for p in sweep] == [0., 10., 20.,   # alt 0, ascending
                                         20., 10., 0.,   # alt 2500, reversed
                                         0., 10., 20.]   # alt 5000, ascending
    # The two points either side of each altitude change share a dTs.
    assert sweep[2]['dTs'] == sweep[3]['dTs']
    assert sweep[5]['dTs'] == sweep[6]['dTs']


def test_snake_sweep_defaults_to_static_mach_and_flies_mach_0_there():
    # Mach 0 gives NaN residuals in the flow solve.
    assert {p['MN'] for p in build_snake_sweep([0, 2500], [0., 10.], [3100.])} == {STATIC_MN}
    assert build_snake_sweep([0], [0], [3100], [0])[0]['MN'] == STATIC_MN
    # 0 and 0.001 are one point: --mach 0,0.002,0.001 must not solve it twice.
    assert [p['MN'] for p in build_snake_sweep([0], [0], [3100], [0., 0.001, 0.002])] \
        == [STATIC_MN, 0.002]


def test_snake_sweep_reverses_the_flight_block_on_alternating_machs():
    # Mach sits between power and altitude. Each Mach step walks the
    # altitude/dTs block back the way it came, so the points either side of
    # a Mach step share alt and dTs; a new power level restarts at the first
    # Mach.
    machs = [STATIC_MN, 0.2, 0.4]
    one = build_snake_sweep([0, 2500], [0., 10.], [3100.])
    sweep = build_snake_sweep([0, 2500], [0., 10.], [3100., 2900.], machs)

    flight = [(p['alt'], p['dTs']) for p in one]
    assert [(p['alt'], p['dTs']) for p in sweep[:12]] == flight + flight[::-1] + flight
    assert [p['MN'] for p in sweep[:12]] == [m for m in machs for _ in range(4)]
    assert sweep[12]['MN'] == STATIC_MN and sweep[12]['power'] == 2900.
    for a, b in zip(sweep[3:12:4], sweep[4:12:4]):
        assert (a['alt'], a['dTs']) == (b['alt'], b['dTs'])


def test_snake_sweep_does_not_mutate_the_caller_s_dTs_list():
    dTs_values = [0., 10., 20.]
    build_snake_sweep([0, 2500], dTs_values, [3100.])

    assert dTs_values == [0., 10., 20.]


def test_snake_sweep_coerces_grid_values_to_float():
    # numpy integer altitudes from np.arange() are the normal caller input;
    # they must not leak into the results dict as numpy scalars.
    point = build_snake_sweep([0], [0], [3100])[0]

    assert all(type(v) is float for v in point.values())


# ── generate_bridge_points ────────────────────────────────────────────────────

def test_bridge_points_interpolate_strictly_between_the_endpoints():
    pt_from = {'alt': 0., 'dTs': 0., 'power': 3800.}
    pt_to = {'alt': 2000., 'dTs': -50., 'power': 3800.}

    bridges = generate_bridge_points(pt_from, pt_to, n_steps=3)

    assert len(bridges) == 3
    assert [b['alt'] for b in bridges] == [500., 1000., 1500.]
    assert [b['dTs'] for b in bridges] == [-12.5, -25., -37.5]
    # power is constant across this jump, so it must not drift.
    assert [b['power'] for b in bridges] == [3800.] * 3
    assert pt_from not in bridges and pt_to not in bridges


def test_bridge_points_interpolate_flight_mach():
    bridges = generate_bridge_points({'MN': 0.95, 'alt': 0., 'dTs': 0., 'power': 2900.},
                                     {'MN': 0.001, 'alt': 0., 'dTs': 0., 'power': 2700.}, 1)

    assert bridges == [pytest.approx({'MN': 0.4755, 'alt': 0., 'dTs': 0., 'power': 2800.})]


def test_bridge_points_empty_when_no_steps_requested():
    pt = {'alt': 0., 'dTs': 0., 'power': 3100.}

    assert generate_bridge_points(pt, pt, n_steps=0) == []


# ── extract_od_results ────────────────────────────────────────────────────────

def _results_state(**overrides):
    # Every column the deck reads, at a distinct value, then the overrides.
    state = {f'{OD}.{spec[0]}': float(i)
             for i, spec in enumerate(DECK_COLUMNS.values()) if not callable(spec)}
    state.update({
        f'{OD}.fan.PR': 4.1, f'{OD}.hpc.PR': 6.5,
        f'{OD}.burner.Wfuel': 2.42, f'{OD}.afterburner.Wfuel': 4.1,
        f'{OD}.mixed_nozz.Throat:stat:area': 380.,
        f'{OD}.aug_ctrl.Tt7_cmd': 0.,
        f'{OD}.mixer_duct.Fl_O:tot:T': 1500.,
        f'{OD}.burner_eff.eta': 0.995,
        f'{OD}.ab_eff.eta': 0.90,
    })
    state.update(overrides)
    return state


def test_extract_od_results_derives_opr_from_the_two_compressors():
    # There is no LPC in the F404, so OPR is exactly fan PR x HPC PR.
    row = extract_od_results(StubProblem(_results_state()), OD)

    assert row['OPR'] == pytest.approx(4.1 * 6.5)


def test_extract_od_results_reports_fuel_flows_and_nozzle_throat():
    row = extract_od_results(StubProblem(_results_state()), OD)

    assert (row['Wf_core'], row['Wf_ab'], row['A8']) == (2.42, 4.1, 380.)


def test_extract_od_results_follows_the_deck_schema():
    row = extract_od_results(StubProblem(_results_state()), OD)

    assert list(row) == list(DECK_COLUMNS)
    assert all(type(v) is float for v in row.values())


@pytest.mark.parametrize('bad_eff', [0.0, -0.1, float('nan'), float('inf')])
def test_run_point_rejects_nonpositive_or_nonfinite_efficiency(bad_eff):
    state = _results_state(**CLEAN_STATE, **{
        f'{OD}.burner.Fl_O:tot:T': 3100.,
        f'{OD}.burner_eff.eta': bad_eff,
    })
    r = runner(state, afterburn=False)
    assert r._run_point(target=su._f404_command('dry', 3100., 0.)) == 'eff_range'


def test_wet_efficiency_check_rejects_bad_ab_eff_only_when_wet():
    state = _results_state(**CLEAN_STATE, **{
        f'{OD}.burner.Fl_O:tot:T': 3100.,
        f'{OD}.afterburner.Fl_O:tot:T': 3500.,
        f'{OD}.aug_ctrl.Tt7_cmd': 0.,
        f'{OD}.ab_eff.eta': -0.2,
    })
    assert runner(state, afterburn=False)._run_point(
        target=su._f404_command('dry', 3100., 0.)) is None
    state[f'{OD}.aug_ctrl.Tt7_cmd'] = 3500.
    assert runner(state, afterburn=True)._run_point(
        target=su._f404_command('wet', 3100., 3500.)) == 'eff_range'


def test_run_point_does_not_probe_f404_eff_paths_for_custom_spec():
    state = _results_state(**CLEAN_STATE, **{f'{OD}.burner.Fl_O:tot:T': 3100.})
    state.pop(f'{OD}.burner_eff.eta')
    state.pop(f'{OD}.ab_eff.eta')
    custom_cmd = su.ODCommand(
        mode='dry',
        writes=(),
        targets=(('burner.Fl_O:tot:T', 3100., 'degR', _TARGET_TOL_DEGR),),
        row_fields={'T4_cmd': 3100.},
    )
    r = SweepRunner(StubProblem(state), od_pt=OD, command=lambda p: custom_cmd,
                    od_columns={'eta_burner': ('unused', None)})
    assert r._run_point(target=custom_cmd) is None


def test_deck_leads_with_the_inputs_then_the_original_performance_columns():
    # Inputs first, so a failed point's row still says what was asked (#27).
    assert INPUT_COLUMNS == ['mode', 'converged', 'alt', 'dTs', 'MN',
                             'T4_cmd', 'T7_cmd']
    assert list(DECK_COLUMNS)[:19] == [
        'Fn', 'Fg', 'TSFC', 'W', 'BPR', 'FAR_core', 'FAR_ab',
        'OPR', 'fan_PR', 'hpc_PR', 'hpt_PR', 'lpt_PR', 'T4', 'T7',
        'LP_Nmech', 'HP_Nmech', 'Wf_core', 'Wf_ab', 'A8']


# ── SweepRunner._state_at_bounds ──────────────────────────────────────────────
# Regression net for the false-convergence class of bug: Newton reports
# success while a BalanceComp state sits clipped at a bound, which is a
# residual minimum but not a solution.

def test_clean_state_is_not_flagged_as_bound_saturated():
    assert runner(CLEAN_STATE)._state_at_bounds() is None


@pytest.mark.parametrize('state_var, value', [
    ('balance.W', 349.5),        # inlet flow pinned at the 350 lbm/s ceiling
    ('balance.W', 25.5),         # ...or at the 25 lbm/s floor
    ('balance.BPR', 3.99),       # bypass ratio clipped at 4.0
    ('balance.FAR_core', 0.0599),
    ('balance.FAR_ab', 0.0599),
    ('balance.LP_Nmech', 502.),  # stalled LP spool sitting on its 500 rpm floor
    ('balance.HP_Nmech', 502.),
])
def test_saturated_state_is_flagged(state_var, value):
    state = dict(CLEAN_STATE, **{f'{OD}.{state_var}': value})

    assert runner(state)._state_at_bounds() == state_var


@pytest.mark.parametrize('afterburn', [False, True])
def test_far_ab_on_its_zero_lower_bound_is_the_dry_solution(afterburn):
    # When dry, the FAR_ab root sits on its lower bound of exactly 0. That is
    # not saturation. A wet point pinned there misses its Tt7 target instead,
    # and _target_met catches it.
    state = dict(CLEAN_STATE, **{f'{OD}.balance.FAR_ab': 0.})

    assert runner(state, afterburn=afterburn)._state_at_bounds() is None


def test_an_unreadable_state_is_an_error_not_a_free_pass():
    # An unreadable balance state must fail loudly rather than quietly
    # skipping the saturation guard for that state.
    state = {k: v for k, v in CLEAN_STATE.items() if 'LP_Nmech' not in k}

    with pytest.raises(SweepConfigurationError, match='LP_Nmech'):
        runner(state)._state_at_bounds()


def test_the_unreadable_state_error_says_where_to_look():
    with pytest.raises(SweepConfigurationError) as excinfo:
        runner({})._state_at_bounds()

    message = str(excinfo.value)
    assert 'OD_BALANCE_BOUNDS' in message
    assert 'Engine.od_bounds' in message


def test_runner_uses_injected_bounds_over_module_globals():
    scaled = {**OD_BALANCE_BOUNDS, 'W': (7.95, 63.64)}
    small_idle = dict(CLEAN_STATE, **{f'{OD}.balance.W': 22.7})
    sr = SweepRunner(StubProblem(small_idle), od_pt=OD,
                     command=lambda p: ('dry', p, 0.), bounds=scaled)
    assert sr._state_at_bounds() is None

    clipped = dict(CLEAN_STATE, **{f'{OD}.balance.W': 63.5})
    sr_clipped = SweepRunner(StubProblem(clipped), od_pt=OD,
                             command=lambda p: ('dry', p, 0.), bounds=scaled)
    assert sr_clipped._state_at_bounds() == 'balance.W'

    dry_iter = dict(CLEAN_STATE, **{f'{OD}.balance.FAR_ab': 0.0})
    sr_iter = SweepRunner(StubProblem(dry_iter), od_pt=OD,
                          command=lambda p: ('dry', p, 0.),
                          unchecked_lower=iter(['FAR_ab']))
    assert sr_iter._state_at_bounds() is None
    assert sr_iter._state_at_bounds() is None


def test_bound_tolerance_is_a_fraction_of_the_bound_width():
    # W spans 25-350 lbm/s, so the 1% band is 3.25 lbm/s wide on both ends:
    # 28.5-346.0 is clean; 28.0 (floor) and 347.5 (ceiling) are saturated.
    width = OD_BALANCE_BOUNDS['W'][1] - OD_BALANCE_BOUNDS['W'][0]
    assert width * BOUND_TOL_FRAC == pytest.approx(3.25)

    assert runner(dict(CLEAN_STATE, **{f'{OD}.balance.W': 28.5}))._state_at_bounds() is None
    assert runner(dict(CLEAN_STATE, **{f'{OD}.balance.W': 28.0}))._state_at_bounds() == 'balance.W'
    assert runner(dict(CLEAN_STATE, **{f'{OD}.balance.W': 346.0}))._state_at_bounds() is None
    assert runner(dict(CLEAN_STATE, **{f'{OD}.balance.W': 347.5}))._state_at_bounds() == 'balance.W'


# ── SweepRunner._target_met ───────────────────────────────────────────────────
# Second guard against false convergence: Newton can land in a stalled basin
# whose residual is small but whose burner exit temperature is nowhere near
# what was asked for.

def test_dry_target_met_when_burner_exit_hits_the_commanded_tt4():
    state = {f'{OD}.burner.Fl_O:tot:T': 2900.}

    assert runner(state, afterburn=False)._target_met(('dry', 2900., 0.)) is True


def test_dry_target_missed_when_burner_exit_drifts_past_tolerance():
    state = {f'{OD}.burner.Fl_O:tot:T': 2900. - _TARGET_TOL_DEGR - 1.}

    assert runner(state, afterburn=False)._target_met(('dry', 2900., 0.)) is False


def test_wet_target_requires_both_core_and_augmentor_temperatures():
    # In wet mode the core is held at mil power while the augmentor is
    # throttled, so a drifted Tt4 invalidates the point even if T7 is on
    # target — the deck row would be labelled mil power but not be at it.
    on_target = {f'{OD}.burner.Fl_O:tot:T': 3100.,
                 f'{OD}.afterburner.Fl_O:tot:T': 3600.}
    core_drifted = dict(on_target, **{f'{OD}.burner.Fl_O:tot:T': 3050.})
    ab_drifted = dict(on_target, **{f'{OD}.afterburner.Fl_O:tot:T': 3500.})

    assert runner(on_target)._target_met(('wet', 3100., 3600.)) is True
    assert runner(core_drifted)._target_met(('wet', 3100., 3600.)) is False
    assert runner(ab_drifted)._target_met(('wet', 3100., 3600.)) is False


def test_target_not_met_when_temperature_is_unreadable():
    assert runner({}, afterburn=False)._target_met(('dry', 3100., 0.)) is False


def test_target_not_met_when_core_temperature_is_nan():
    state = {f'{OD}.burner.Fl_O:tot:T': float('nan')}
    assert runner(state, afterburn=False)._target_met(('dry', 3100., 0.)) is False


# ── Bridges ───────────────────────────────────────────────────────────────────

def test_a_bridge_that_does_not_converge_is_rolled_back():
    """The next point warm-starts from the last good state, not the bridge's.

    Partial progress used to be kept as the warm start. In the default sweep
    it never led to a converged point, so a bridge that runs out of
    iterations is now rolled back (ADR-0003). Every bridge here leaves a
    sane but unconverged state, as Newton does when it runs out of
    iterations, and raises only if ``err_on_non_converge`` is on, as Newton
    does. The real points solve normally.
    """
    solutions, warm_starts, n_bridges = [], [], 0
    state = _results_state(**CLEAN_STATE, **{f'{OD}.burner.Fl_O:tot:T': 3100.})
    prob = StubProblem(state)
    od_outputs = prob.model._get_subsystem(OD)._outputs
    sweep_runner = SweepRunner(prob, od_pt=OD, command=lambda p: ('dry', p, 0.),
                               power_label='Tt4', verbose=False)

    def on_run(p):
        nonlocal n_bridges
        if p.get_val(f'{OD}.fc.dTs', units='degR') in (0., 50.):
            warm_starts.append(od_outputs.asarray().copy())
            od_outputs.asarray()[:] += 1.0
            solutions.append(od_outputs.asarray().copy())
            return
        n_bridges += 1
        od_outputs.asarray()[:] *= 1.001      # partial progress
        if sweep_runner._od_newton().options['err_on_non_converge']:
            raise om.AnalysisError("Solver 'NL: Newton' on system 'OD' "
                                   "failed to converge in 20 iterations.")

    prob._on_run = on_run
    # dTs 0 → 50 exceeds the 30 R threshold, so bridges run in between.
    deck = sweep_runner.run_sweep(build_snake_sweep([0.], [0., 50.], [3100.]),
                                  bridge_threshold={'dTs': 30}, max_bridge_steps=2)

    assert deck['converged'].all() and n_bridges == 2
    # The dTs 50 point started exactly where the dTs 0 point converged.
    assert (warm_starts[1] == solutions[0]).all()


# ── End to end ────────────────────────────────────────────────────────────────

def dry_point(mp):
    """SweepRunner kwargs that drive the OD point dry."""
    return dict(od_pt=mp.od_pt, command=lambda p: ('dry', p, 0.), power_label='Tt4')


@pytest.mark.slow
def test_a_short_dry_sweep_converges_and_returns_a_deck_frame(engine):
    """Drives the real loop — solve, guard, extract, collect — on 3 points.

    Three points at conditions the deck already covers (SLS, dTs >= 0), so
    this asserts the machinery works, not that the hard corners converge —
    those are #3.
    """
    engine.restore_anchor()
    prob = engine.prob
    mp = prob.model
    prob.set_solver_print(level=-1)
    points = build_snake_sweep([0.], [0., 10., 20.], [3100.])

    sweep_runner = SweepRunner(prob, **dry_point(mp), verbose=False)
    deck = sweep_runner.run_sweep(points)

    assert deck['converged'].all(), "a nominal SLS sweep should fully converge"
    assert list(deck['dTs']) == [0., 10., 20.]
    assert list(deck['T4_cmd']) == [3100.] * 3
    assert all(m == 'dry' for m in deck['mode']) and (deck['T7_cmd'] == 0.).all()
    assert all(v is None for v in deck[FAILURE_COLUMN])
    # Every row carries the full schema, and the guards passed on each.
    assert list(deck.columns) == (INPUT_COLUMNS + list(extract_od_results(prob, mp.od_pt))
                                  + [FAILURE_COLUMN])
    assert np.max(np.abs(deck['T4'] - 3100.)) <= _TARGET_TOL_DEGR
    # design() leaves OD at max AB; a dry sweep puts the AB out.
    assert np.max(np.abs(deck['Wf_ab'])) < 1e-9
    assert np.max(np.abs(deck['T7'] - deck['Tt6'])) < 1e-3   # Newton tolerance, R
    # A hotter day thins the air, so the sized engine swallows less of it.
    assert np.all(np.diff(deck['W']) <= 0)
    assert np.all(np.diff(deck['Fn']) <= 0)


@pytest.mark.slow
def test_a_failed_point_is_recorded_and_does_not_abandon_the_sweep(engine, monkeypatch):
    """An unreachable power target gets a failed row, caps Newton, and lets later points recover.

    The failure is placed first (800 degR is below compressor discharge, so no
    solution exists) so the following 3100 R point only converges if rollback
    restored the anchor state. How the first point fails is platform-dependent:
    Newton may raise AnalysisError or DirectSolver may raise RuntimeError.
    """
    engine.restore_anchor()
    prob = engine.prob
    mp = prob.model
    prob.set_solver_print(level=-1)
    sweep_runner = SweepRunner(prob, **dry_point(mp), verbose=False)
    newton = sweep_runner._od_newton()
    real_run_model = prob.run_model
    iters_seen = []

    def tracked_run_model():
        try:
            real_run_model()
        finally:
            iters_seen.append(newton._iter_count)

    monkeypatch.setattr(prob, 'run_model', tracked_run_model)
    points = (build_snake_sweep([0.], [0.], [800.])
              + build_snake_sweep([0.], [0.], [3100.]))

    deck = sweep_runner.run_sweep(points)

    assert len(deck) == 2
    assert list(deck['converged']) == [False, True]
    assert list(deck['T4_cmd']) == [800., 3100.]
    row = deck[0]
    assert (row['alt'], row['dTs'], row['T4_cmd']) == (0., 0., 800.)
    assert all(math.isnan(row[c]) for c in DECK_COLUMNS)
    assert row[FAILURE_COLUMN]
    # It fails fast: the sweep caps OD Newton, not the model's default 50.
    assert newton.options['maxiter'] == SWEEP_MAXITER
    assert iters_seen and max(iters_seen) <= SWEEP_MAXITER


def test_an_unexpected_error_aborts_the_sweep_rather_than_failing_a_point():
    """Only solver failures are absorbed; everything else must surface.

    _run_point swallows AnalysisError and RuntimeError so that one hard
    corner can't cost a multi-hour sweep. That tolerance must not extend to
    the error types a mistake produces — a typo'd variable or a drifted
    bounds table reaching the caller as "264 points failed" would hide the
    cause completely.
    """
    def exploding_run_model(_):
        raise KeyError("OD.balance.typo")

    prob = StubProblem(CLEAN_STATE, on_run=exploding_run_model)
    sweep_runner = SweepRunner(prob, od_pt=OD, command=lambda p: ('dry', p, 0.),
                               verbose=False)

    with pytest.raises(KeyError, match='typo'):
        sweep_runner.run_sweep(build_snake_sweep([0.], [0.], [3100.]))


def test_a_drifted_bounds_table_aborts_the_sweep():
    # SweepConfigurationError is deliberately not a RuntimeError, so it
    # travels through _run_point's except clause instead of being recorded
    # as an ordinary failed point.
    prob = StubProblem(CLEAN_STATE)
    sweep_runner = SweepRunner(
        prob, od_pt=OD, command=lambda p: ('dry', p, 0.), verbose=False,
        bounds={**OD_BALANCE_BOUNDS, 'nonexistent': (0., 1.)},
    )

    with pytest.raises(SweepConfigurationError, match='balance.nonexistent'):
        sweep_runner.run_sweep(build_snake_sweep([0.], [0.], [3100.]))


def test_deck_nomenclature_matches_sweep_columns():
    text = (Path(__file__).parents[1] / 'deck' / 'nomenclature.md').read_text(encoding='utf-8')
    col_section = text.split('## Failure status column')[0]
    documented = re.findall(r'^\|\s*`([A-Za-z0-9_]+)`\s*\|', col_section, flags=re.M)
    assert documented == PLA_INPUT_COLUMNS + list(DECK_COLUMNS)
    assert f'`{FAILURE_COLUMN}`' in text
