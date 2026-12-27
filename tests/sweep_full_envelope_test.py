"""Tests for the OD drivers (sweep, run_point, run_sweeps) and the deck writer.

`write_deck_csv` is the single exit point for every deck (dry, wet,
combined). It writes full float64 precision so that deck-to-deck comparisons
(spike studies, PR proof) measure the model, not the rounding.
"""
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip('pycycle', reason='requires f404[pycycle]')

from f404 import sweep_full_envelope as sfe, sweep_utils as su
from f404.config import DesignInputs, PlaSchedule
from f404.deck import Deck
from f404.problems import Engine, design
from f404.sweep_full_envelope import (
    DEFAULT_ALTS,
    DEFAULT_DRY_POWERS,
    DEFAULT_DTS,
    DEFAULT_MACHS,
    DEFAULT_WET_POWERS,
    run_point,
    run_sweeps,
    sweep,
    write_deck_csv,
)

# Argument checks run before anything reads the solved problem.
UNSOLVED = Engine(_prob=None, inputs=DesignInputs(), anchor=None, schedules=PlaSchedule())

ROW = {
    'mode': 'wet', 'converged': True,
    'alt': 2500.0, 'dTs': -10.0, 'MN': 0.001,
    'T4_cmd': 3100.0, 'T7_cmd': 3598.35,
    'Fn': 10999.999999964, 'Fg': 11050.034232431, 'TSFC': 0.6200833312,
    'W': 144.1824854712, 'BPR': 0.7528120845,
    'FAR_core': 0.0272629812, 'FAR_ab': 4.4e-18,
    'T4': 3100.0000000012, 'A8': 381.2345678,
}


def test_every_value_round_trips_bit_identically(tmp_path):
    path = tmp_path / 'deck.csv'
    write_deck_csv(Deck.from_rows([ROW]), path)

    reread = Deck.read_csv(path)[0]
    for column, original in ROW.items():
        assert reread[column] == original, f"{column} lost precision"


def test_column_order_is_preserved_and_no_index_is_written(tmp_path):
    path = tmp_path / 'deck.csv'
    write_deck_csv(Deck.from_rows([ROW]), path)

    header = path.read_text().splitlines()[0].split(',')
    assert header == list(ROW)


def test_writing_does_not_mutate_the_caller_s_deck(tmp_path):
    # The combined deck is written from a concat of the per-mode Decks.
    deck = Deck.from_rows([ROW])

    write_deck_csv(deck, tmp_path / 'deck.csv')

    assert deck['W'].dtype == np.float64
    assert deck['W'][0] == ROW['W']


# ── Driver ────────────────────────────────────────────────────────────────────

def test_default_grid_is_the_committed_envelope():
    # The committed decks were generated from this grid. Changing it silently
    # changes every deck, so it is pinned here rather than inferred.
    assert DEFAULT_MACHS == [0.001, 0.2, 0.4, 0.6, 0.8, 0.95]
    assert list(DEFAULT_ALTS) == [0, 2500, 5000]
    assert DEFAULT_DTS == [0., 10., 20., 30., 40., 50.,
                           -10., -20., -30., -40., -50.]
    assert DEFAULT_DRY_POWERS == [3100., 2900., 2700., 2500.]
    assert DEFAULT_WET_POWERS == pytest.approx([3584.20, 3384.20, 3184.20, 2984.20])


@pytest.mark.parametrize('call', [
    lambda: run_sweeps('hot'),
    lambda: sweep(UNSOLVED, mode='both'),
    lambda: run_point(UNSOLVED, mode='both', alt=0, mach=0, dts=0, throttle=3100),
])
def test_unknown_mode_is_rejected_before_any_work(call):
    with pytest.raises(ValueError, match="mode must be"):
        call()


@pytest.mark.parametrize('call, match', [
    (lambda: sweep(UNSOLVED, pla=[87], throttle=[3100]), 'mutually exclusive'),
    (lambda: sweep(UNSOLVED, mode='dry', pla=[87]), 'mode cannot be combined'),
    (lambda: run_point(UNSOLVED, alt=0, mach=0, dts=0), 'exactly one of throttle or pla'),
    (lambda: run_point(UNSOLVED, mode='dry', alt=0, mach=0, dts=0, throttle=3100, pla=87),
     'exactly one of throttle or pla'),
    (lambda: run_sweeps('dry', pla=[87]), 'mode cannot be combined'),
    (lambda: run_sweeps(pla=[87], dry_powers=[3100]), 'cannot be combined with pla'),
    (lambda: run_sweeps(pla=[87], wet_powers=[3600]), 'cannot be combined with pla'),
])
def test_pla_argument_conflicts_fail_fast(call, match):
    with pytest.raises(ValueError, match=match):
        call()


@pytest.mark.parametrize('schedules, match', [
    (PlaSchedule(idle_Tt4=3100.0), 'idle_Tt4'),
    (PlaSchedule(min_ab_Tt7=3700.0), 'min_ab_Tt7'),
])
def test_pla_sweep_validates_schedule_temperatures_before_solving(schedules, match):
    stub = Engine(_prob=None, inputs=DesignInputs(), anchor=None,
                  schedules=schedules)
    with pytest.raises(ValueError, match=match):
        sweep(stub, pla=[87.0])


def test_run_sweeps_rejects_bad_args_before_creating_out_dir(tmp_path):
    target = tmp_path / 'should_not_exist'
    with pytest.raises(ValueError):
        run_sweeps('dry', pla=[87], out_dir=target)
    with pytest.raises(ValueError):
        run_sweeps('hot', out_dir=target)
    assert not target.exists()


def _stub_sweep_runner(monkeypatch, handler):
    """Build a minimal stub Engine and intercept SweepRunner.run_sweep."""
    prob = SimpleNamespace(model=SimpleNamespace(od_pt='OD'),
                           set_solver_print=lambda **kw: None)
    stub_engine = Engine(_prob=prob, inputs=DesignInputs(mil_Tt4=3000.),
                         anchor=None, schedules=PlaSchedule())
    monkeypatch.setattr(Engine, 'restore_anchor', lambda self: None)

    class FakeRunner:
        def __init__(self, *args, **kwargs):
            pass

        def run_sweep(self, points, **kwargs):
            return handler(points, kwargs)

    monkeypatch.setattr(sfe, 'SweepRunner', FakeRunner)
    return stub_engine


def test_default_dry_throttle_runs_down_from_the_engines_mil_tt4(monkeypatch):
    captured = {}

    def record(points, kwargs):
        captured['points'] = points
        return Deck((), {})

    stub_engine = _stub_sweep_runner(monkeypatch, record)
    sweep(stub_engine, mode='dry', mach=0, alt=0, dts=0)

    assert [p['power'] for p in captured['points']] == [3000., 2800., 2600., 2400.]


def test_sweep_forwards_engine_od_bounds_to_sweep_runner(monkeypatch):
    captured = {}
    custom_bounds = {'W': (7.95, 63.64)}
    custom_unchecked = frozenset({'FAR_ab'})
    prob = SimpleNamespace(model=SimpleNamespace(od_pt='OD'),
                           set_solver_print=lambda **kw: None)
    stub_engine = Engine(
        _prob=prob, inputs=DesignInputs(), anchor=None,
        schedules=PlaSchedule(), od_bounds=custom_bounds,
        od_unchecked_lower=custom_unchecked,
    )
    monkeypatch.setattr(Engine, 'restore_anchor', lambda self: None)

    class CapturingRunner:
        def __init__(self, *args, **kwargs):
            captured['bounds'] = kwargs.get('bounds')
            captured['unchecked_lower'] = kwargs.get('unchecked_lower')

        def run_sweep(self, points, **kwargs):
            return Deck((), {})

    monkeypatch.setattr(sfe, 'SweepRunner', CapturingRunner)
    sweep(stub_engine, mode='dry', mach=0, alt=0, dts=0)

    assert captured['bounds'] is custom_bounds
    assert captured['unchecked_lower'] is custom_unchecked


def test_run_point_returns_a_failed_point_as_a_row(monkeypatch):
    def fail_row(points, kwargs):
        pt = points[0]
        return Deck.from_rows([{
            'mode': 'dry', 'converged': False, 'alt': pt['alt'], 'dTs': pt['dTs'],
            'MN': pt['MN'], 'T4_cmd': pt['power'], 'T7_cmd': 0.0,
            'Fn': float('nan'), 'failure': 'AnalysisError',
        }])

    stub_engine = _stub_sweep_runner(monkeypatch, fail_row)
    row = run_point(stub_engine, mode='dry', alt=0, mach=0, dts=0, throttle=800)

    assert (row['converged'], row['MN']) == (False, 0.001)
    assert row['failure'] == 'AnalysisError' and math.isnan(row['Fn'])


@pytest.mark.slow
@pytest.mark.parametrize('mode, power', [('dry', 3100.), ('wet', 3608.)])
def test_sweep_writes_a_deck_for_the_requested_grid(engine, tmp_path, mode, power):
    df = sweep(engine, mode=mode, mach=[0.2], alt=[0.], dts=[0.], throttle=[power],
               out_dir=tmp_path)

    deck = Deck.read_csv(tmp_path / f'cycle_deck_{mode}.csv')
    assert len(df) == len(deck) == 1
    assert deck['converged'][0]
    assert deck['mode'][0] == mode
    assert (deck['alt'][0], deck['MN'][0]) == (0.0, 0.2)


@pytest.mark.slow
def test_a_sweep_holds_the_temperatures_the_engine_was_built_with(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # An engine built with custom targets and handed in via engine= must keep
    # its own mil Tt4 in the wet sweep, not the module default (3100 R).
    engine = design(DesignInputs(mil_Tt4=3000.), solver='pycycle')

    wet = sweep(engine, mode='wet', mach=0, alt=0, dts=0, throttle=3608.)

    assert wet['T4'][0] == pytest.approx(3000., abs=0.01)
    assert list(tmp_path.iterdir()) == []   # no out_dir, nothing written


DECK = Path(__file__).parents[1] / 'deck' / 'cycle_deck_dry.csv'


@pytest.mark.slow
def test_run_point_reproduces_a_deck_row(engine):
    # A cold, fast, part-power corner the deck reaches through ~600 converged
    # neighbours; run_point reaches it from the SLS anchor alone.
    deck = Deck.read_csv(DECK)
    expected = [
        r for r in deck
        if (r['alt'], r['MN'], r['dTs'], r['T4_cmd']) == (5000., 0.8, -30., 2700.)
    ][0]

    row = run_point(engine, mode='dry', alt=5000, mach=0.8, dts=-30, throttle=2700)

    assert row['converged']
    for column in ('Fn', 'TSFC', 'W', 'BPR'):
        assert row[column] == pytest.approx(expected[column], rel=1e-5)


@pytest.mark.slow
def test_a_dry_sweep_does_not_steer_a_later_wet_sweep(engine):
    # pyCycle's Ps guess caches live outside the model's vectors; before
    # restore_anchor() reset them, a dry SLS solve moved the wet one (#59).
    # Take `alone` from a fresh design() so the baseline cannot share a
    # dry-polluted cache left by an earlier test on this worker.
    grid = dict(mach=0.001, alt=0, dts=0)
    alone = sweep(design(solver='pycycle'), mode='wet', throttle=engine.inputs.max_Tt7, **grid)
    sweep(engine, mode='dry', throttle=engine.inputs.mil_Tt4, **grid)

    repeated = sweep(engine, mode='wet', throttle=engine.inputs.max_Tt7, **grid)
    assert repeated.columns == alone.columns
    for col in alone.columns:
        if alone.is_numeric(col):
            assert np.array_equal(repeated[col], alone[col], equal_nan=True)
        else:
            assert list(repeated[col]) == list(alone[col])


@pytest.mark.slow
def test_both_modes_sweep_one_problem_and_survive_a_failed_point(tmp_path, monkeypatch):
    # --mode both sizes once and sweeps dry then wet on the same problem. The
    # dry grid ends on an unreachable point (800 R is below compressor
    # delivery), so the wet sweep only produces a row if the failure didn't
    # leave the shared OD point broken: each mode restarts from the SLS state.
    # Skip bridges and tighten the Newton cap so the deliberately unreachable
    # 800 R point fails fast on all platforms; SWEEP_MAXITER=20 is covered in
    # sweep_utils_test.py.
    monkeypatch.setattr(sfe, 'MAX_BRIDGE_STEPS', 0)
    monkeypatch.setattr(su, 'SWEEP_MAXITER', 5)
    results = run_sweeps('both', alts=[0.], dTs_vals=[0.],
                         dry_powers=[3100., 800.], wet_powers=[3584.2],
                         machs=[0.001], out_dir=tmp_path, solver='pycycle')

    # Converged plus failed rows are the whole attempted grid (#27).
    assert list(results['dry']['converged']) == [True, False]
    assert list(results['wet']['T7'].round()) == [3584.]
    assert results['dry']['W'][0] == pytest.approx(
        results['wet']['W'][0], rel=1e-3)
    combined = Deck.read_csv(tmp_path / 'cycle_deck_full_envelope.csv')
    assert list(combined['mode']) == ['dry', 'dry', 'wet']
    # On disk a failed row keeps its inputs, reads back NaN outputs and says why.
    failed = Deck.read_csv(tmp_path / 'cycle_deck_dry.csv')[1]
    assert (failed['converged'], failed['T4_cmd']) == (False, 800.)
    assert all(math.isnan(failed[c]) for c in ('Fn', 'W', 'T4', 'V9'))
    assert failed['failure'] in ('AnalysisError', 'RuntimeError', 'target') \
        or failed['failure'].startswith('bound:')


@pytest.mark.slow
def test_pla_sweep_spans_wet_and_dry_in_one_pass(engine, tmp_path):
    df = sweep(engine, mach=[0.001], alt=[0.0], dts=[0.0],
               pla=[130.0, 92.5, 87.0, 31.0], out_dir=tmp_path)

    assert (tmp_path / 'cycle_deck_pla.csv').is_file()
    assert 'PLA' in df.columns
    assert list(df['converged']) == [True] * 4
    assert list(df['mode']) == ['wet', 'wet', 'dry', 'dry']
    # Both wet points burn fuel, including 92.5 deg (1900 R, below core Tt4).
    assert all(r['Wf_ab'] > 0 for r in df if r['mode'] == 'wet')
    # Thrust descends monotonically from max AB to flight idle
    assert list(df['Fn']) == sorted(df['Fn'], reverse=True)
    # Landmarks match temperature-driven run_point within the solver-path floor (ADR-0005)
    mil = run_point(engine, mode='dry', alt=0, mach=0, dts=0, throttle=engine.inputs.mil_Tt4)
    assert [r for r in df if r['PLA'] == 87.0][0]['Fn'] == pytest.approx(mil['Fn'], rel=1e-5)
    pla_max = run_point(engine, alt=0, mach=0, dts=0, pla=130.0)
    assert pla_max['Fn'] == pytest.approx([r for r in df if r['PLA'] == 130.0][0]['Fn'], rel=1e-5)
    assert pla_max['PLA'] == 130.0 and pla_max['mode'] == 'wet'


@pytest.mark.slow
def test_cold_high_subsonic_point_clears_od_airflow_ceiling(engine):
    # Regression for #38: previously failed with bound:balance.W against the
    # 200 lbm/s OD ceiling on cold high-subsonic days.
    row = run_point(engine, mode='dry', alt=0, mach=0.95, dts=-50, throttle=3100)
    assert row['converged'] is True
    assert row['failure'] is None
    assert row['W'] > 200.0
