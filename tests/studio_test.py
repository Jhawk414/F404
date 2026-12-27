"""Tests for ``f404.studio`` (ADR-0011, #46)."""
import importlib.util
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
import warnings

import numpy as np
import pytest
import yaml
from pydantic import PositiveFloat

from conftest import needs_pycycle, needs_rust
from f404 import Deck, DesignInputs, ODCommand, PlaSchedule, design, run_point, studio
from f404.backend import _UNITS, _command_slopes, _unit_conversion
from f404.config import Efficiency, PressureRatio, StrictModel
from f404.problems import F404_CYCLE
from f404.studio.sensitivities import _guarded_elasticity, _pla_derivatives_wrt_targets
from f404.studio.session import _bind_derived
from f404.sweep_utils import DIAGNOSTIC_COLUMNS, STATIC_MN, SweepRunner, _scalar


def _load_turbojet_cycle():
    path = Path(__file__).resolve().parents[1] / 'example_cycles' / 'simple_turbojet.py'
    spec = importlib.util.spec_from_file_location('_studio_example_tj', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Turbojet


def _make_turbojet_spec():
    pyc = pytest.importorskip('pycycle.api')
    Turbojet = _load_turbojet_cycle()

    class TJInputs(StrictModel):
        fn_target: PositiveFloat = 11800.0
        t4_target: PositiveFloat = 2370.0
        comp_PR: PressureRatio = 13.5
        comp_eff: Efficiency = 0.83
        turb_eff: Efficiency = 0.86
        Nmech: PositiveFloat = 8070.0

    class SingleODTJ(pyc.MPCycle):
        od_pt = 'OD'

        def setup(self):
            self.pyc_add_pnt('DESIGN', Turbojet())
            self.set_input_defaults('DESIGN.Nmech', 8070.0, units='rpm')
            self.set_input_defaults('DESIGN.inlet.MN', 0.60)
            self.set_input_defaults('DESIGN.comp.MN', 0.020)
            self.set_input_defaults('DESIGN.burner.MN', 0.020)
            self.set_input_defaults('DESIGN.turb.MN', 0.4)
            self.pyc_add_cycle_param('burner.dPqP', 0.03)
            self.pyc_add_cycle_param('nozz.Cv', 0.99)
            self.pyc_add_pnt(self.od_pt, Turbojet(design=False))
            self.pyc_use_default_des_od_conns()
            self.pyc_connect_des_od('nozz.Throat:stat:area', 'balance.rhs:W')
            super().setup()

    class TJSpec:
        name = 'simple_turbojet'
        inputs_model = TJInputs
        schedules_model = None
        modes = ('dry',)
        supports_pla = False
        design_input_paths = MappingProxyType({
            'fn_target': ('DESIGN.balance.Fn_target', 'lbf'),
            't4_target': ('DESIGN.balance.T4_target', 'degR'),
            'comp_PR': ('DESIGN.comp.PR', None),
            'comp_eff': ('DESIGN.comp.eff', None),
            'turb_eff': ('DESIGN.turb.eff', None),
            'Nmech': ('DESIGN.Nmech', 'rpm'),
        })
        od_columns = MappingProxyType({
            'Fn': ('perf.Fn', 'lbf'),
            'Fg': ('perf.Fg', 'lbf'),
            'TSFC': ('perf.TSFC', None),
            'W': ('balance.W', 'lbm/s'),
            'OPR': ('perf.OPR', None),
            'T4': ('burner.Fl_O:tot:T', 'degR'),
        })
        design_columns = od_columns
        od_unchecked_lower = frozenset()

        def design_bounds(self, inputs):
            return {}

        def od_bounds(self, inputs):
            return {'Nmech': (500.0, None)}

        def build_model(self, inputs, design_bounds, od_bounds):
            return SingleODTJ()

        def apply_design_inputs(self, prob, inputs, design_bounds):
            prob.set_val('DESIGN.fc.alt', 0.0, units='ft')
            prob.set_val('DESIGN.fc.MN', STATIC_MN)
            for field, (path, units) in self.design_input_paths.items():
                prob.set_val(path, getattr(inputs, field), units=units)
            prob['DESIGN.balance.FAR'] = 0.0175506829934
            prob['DESIGN.balance.W'] = 168.453135137
            prob['DESIGN.balance.turb_PR'] = 4.46138725662
            prob['DESIGN.fc.balance.Pt'] = 14.6955113159
            prob['DESIGN.fc.balance.Tt'] = 518.665288153

        def apply_od_inputs(self, prob, od_pt, inputs, od_bounds):
            prob.set_val(f'{od_pt}.fc.alt', 0.0, units='ft')
            prob.set_val(f'{od_pt}.fc.dTs', 0.0, units='degR')
            prob.set_val(f'{od_pt}.fc.MN', STATIC_MN)
            prob.set_val(f'{od_pt}.balance.Fn_target', inputs.fn_target, units='lbf')
            prob[f'{od_pt}.balance.W'] = 166.073
            prob[f'{od_pt}.balance.FAR'] = 0.01680
            prob[f'{od_pt}.balance.Nmech'] = 8197.38
            prob[f'{od_pt}.fc.balance.Pt'] = 14.6955
            prob[f'{od_pt}.fc.balance.Tt'] = 518.665
            prob[f'{od_pt}.turb.PR'] = 4.4614

        def prepare_anchor(self, prob, od_pt, inputs, *, verbose=False):
            return None

        def home(self, inputs, mode, schedules=None):
            return {'MN': STATIC_MN, 'alt': 0.0, 'dTs': 0.0, 'power': float(inputs.fn_target)}

        def default_throttle(self, inputs, mode):
            return [float(inputs.fn_target)]

        def bridge_threshold(self, inputs, mode, schedules=None):
            return {'alt': 5000.0, 'dTs': 30.0, 'power': 1500.0, 'MN': 0.25}

        def input_columns(self, mode):
            return ['mode', 'converged', 'alt', 'dTs', 'MN', 'Fn_cmd']

        def power_axis_meta(self, mode):
            return ('Fn', 'lbf')

        def resolve_command(self, power, inputs, mode, schedules=None):
            fn = float(power)
            return ODCommand(
                mode='dry',
                writes=(('balance.Fn_target', fn, 'lbf'),),
                targets=(('perf.Fn', fn, 'lbf', 10.0),),
                row_fields={'Fn_cmd': fn},
            )

    return TJSpec()


# ── Fast unit tests ───────────────────────────────────────────────────────────


def test_design_study_validation_errors():
    with pytest.raises(ValueError, match='at most one of vary or cases'):
        studio.DesignStudy(vary={'hpc_PR': [6.0]}, cases=[{'hpc_PR': 6.0}])
    with pytest.raises(ValueError, match='unknown study override key'):
        studio.DesignStudy(vary={'not_a_real_field': [1.0]})
    with pytest.raises(ValueError, match="exactly one of 'pla' or 'throttle'"):
        studio.DesignStudy(od_points=[{'alt': 0, 'mach': 0, 'dts': 0}])
    with pytest.raises(ValueError, match="cannot combine 'mode' with 'pla'"):
        studio.DesignStudy(od_points=[{'alt': 0, 'mach': 0, 'dts': 0, 'mode': 'dry', 'pla': 87}])
    with pytest.raises(ValueError, match='must be non-empty'):
        studio.DesignStudy(cases=[])


def test_design_study_rejects_unpicklable_derived_for_parallel():
    study = studio.DesignStudy(
        vary={'hpc_PR': [6.5]},
        derived={'bad': lambda outputs: 1.0},
    )
    with pytest.raises(TypeError, match='picklable'):
        study.run(workers=2)


def test_guarded_elasticity_and_pla_chain_rule():
    assert np.isnan(_guarded_elasticity(1.0, 10.0, 0.0))
    assert np.isnan(_guarded_elasticity(1.0, 0.0, 10.0))
    assert np.isnan(_guarded_elasticity(np.nan, 10.0, 10.0))
    assert _guarded_elasticity(2.0, 3.0, 6.0) == pytest.approx(1.0)

    sched = PlaSchedule()
    inputs = DesignInputs()
    assert _pla_derivatives_wrt_targets(sched, 31.0, inputs) == pytest.approx((0.0, 0.0))
    assert _pla_derivatives_wrt_targets(sched, 87.0, inputs) == pytest.approx((1.0, 0.0))
    assert _pla_derivatives_wrt_targets(sched, 90.0, inputs) == pytest.approx((1.0, 0.0))
    assert _pla_derivatives_wrt_targets(sched, 92.5, inputs) == pytest.approx((1.0, 0.0))
    assert _pla_derivatives_wrt_targets(sched, 130.0, inputs) == pytest.approx((1.0, 1.0))


def test_command_slopes_stay_in_the_schedule_segment():
    eng = SimpleNamespace(inputs=DesignInputs(), schedules=PlaSchedule(), cycle=F404_CYCLE)

    def slopes(mode, power, name):
        return pytest.approx(_command_slopes(eng, mode, power, name), rel=1e-5, abs=1e-6)

    mil_rate = (3100.0 - 2500.0) / (87.0 - 31.0)
    ab_rate = (DesignInputs().max_Tt7 - 1900.0) / (130.0 - 92.5)
    assert (-mil_rate, 0.0) == slopes('pla', 87.0, 'mil_pla')   # raising mil_pla only
    assert (0.0, 0.0) == slopes('pla', 90.0, 'mil_pla')
    assert (-mil_rate, 0.0) == slopes('pla', 31.0, 'idle_pla')   # lowering idle_pla only
    assert (0.0, -ab_rate) == slopes('pla', 92.5, 'min_ab_pla')
    assert (0.0, -ab_rate) == slopes('pla', 130.0, 'max_ab_pla')
    assert (1.0, 0.0) == slopes('pla', 130.0, 'mil_Tt4')
    # A fixed throttle holds its own command; wet points still fly mil_Tt4.
    assert (1.0, 0.0) == slopes('wet', 3400.0, 'mil_Tt4')
    assert (0.0, 0.0) == slopes('wet', 3400.0, 'max_Tt7')
    assert (0.0, 0.0) == slopes('dry', 2900.0, 'mil_Tt4')


def test_rust_unit_table_matches_openmdao():
    convert_units = pytest.importorskip('openmdao.utils.units').convert_units
    defaults = {'Fn': 'lbf', 'W': 'lbm/s', 'TSFC': 'lbm/h/lbf', 'Ps3': 'psi', 'T4': 'degR',
                'LP_Nmech': 'rpm', 'A8': 'inch**2', 'V9': 'ft/s'}
    for column, default in defaults.items():
        for units in (u for u, (dim, *_) in _UNITS.items() if dim == _UNITS[default][0]):
            scale, shift = _unit_conversion(column, units)
            assert scale * 1234.5 + shift == pytest.approx(convert_units(1234.5, default, units), rel=1e-8)
    with pytest.raises(ValueError, match="unknown units 'furlong'.*supported"):
        _unit_conversion('V9', 'furlong')
    with pytest.raises(ValueError, match='cannot convert'):
        _unit_conversion('Fn', 'psi')
    with pytest.raises(ValueError, match='cannot convert'):
        _unit_conversion('BPR', 'psi')


def _legacy_fn(prob, pt):
    return 1.0


def test_derived_functions_select_their_argument_form():
    assert _bind_derived(_legacy_fn, F404_CYCLE) is _legacy_fn
    assert _bind_derived(studio.thermal_efficiency, F404_CYCLE) is studio.thermal_efficiency
    assert _bind_derived(lambda out, *, k=2.0: out['Fn'] * k, F404_CYCLE).__name__ == 'call'

    # Rust checks before it looks for the solver or any data file.
    with pytest.raises(TypeError, match='one positional argument'):
        studio.DesignStudy(derived={'bad': _legacy_fn}, solver='rust')
    with pytest.raises(TypeError, match='one positional argument'):
        studio.calibrate(
            [{'name': 't', 'output': 'bad', 'value': 1.0, 'sigma': 1.0, 'station': 's',
              'source': 's', 'provenance': 'M-DIR'}],
            ['hpc_PR'], derived={'bad': _legacy_fn}, solver='rust',
        )
    with pytest.raises(ValueError, match='no OpenMDAO paths.*hpc_PR'):
        studio.DesignStudy(cases=[{'DESIGN.burner.dPqP': 0.08}], solver='rust')
    with pytest.raises(ValueError, match='solver must be one of'):
        studio.DesignStudy(solver='fortran')


def test_sweep_runner_diagnostics_opt_in_captures_before_rollback():
    om = pytest.importorskip('openmdao.api')
    class FakeRes:
        def get_norm(self):
            return 42.5

    class FakeLS:
        def __init__(self):
            self.options = {'maxiter': 0}

    class FakeNewton:
        def __init__(self):
            self.options = {'maxiter': 50}
            self.linesearch = FakeLS()
            self._iter_count = 7

    class FakeOutputs:
        def __init__(self):
            self.vec = np.zeros(1)

        def asarray(self):
            return self.vec

    class FakeSub:
        def __init__(self):
            self.nonlinear_solver = FakeNewton()
            self._residuals = FakeRes()
            self._outputs = FakeOutputs()

    class FakeProb:
        def __init__(self):
            self.sub = FakeSub()
            self.vals = {}
            self.model = type('M', (), {'od_pt': 'OD', '_get_subsystem': lambda _s, _p: self.sub})()

        def set_val(self, k, v, units=None):
            self.vals[k] = v

        def get_val(self, k, units=None):
            return np.array([self.vals[k]])

        def run_model(self):
            raise om.AnalysisError('failed')

    runner = SweepRunner(
        FakeProb(), od_pt='OD',
        command=lambda p: ODCommand(
            mode='dry', writes=(('balance.Fn_target', p, 'lbf'),),
            targets=(('perf.Fn', p, 'lbf', 10.0),),
            row_fields={'Fn_cmd': p},
        ),
        bounds={},
        od_columns={'Fn': ('perf.Fn', 'lbf'), 'Fg': ('perf.Fg', 'lbf'),
                    'TSFC': ('perf.TSFC', None), 'W': ('balance.W', 'lbm/s'),
                    'OPR': ('perf.OPR', None)},
        input_columns=['mode', 'converged', 'alt', 'dTs', 'MN', 'Fn_cmd'],
        verbose=False,
        diagnostics=True,
    )
    dk = runner.run_sweep([{'MN': STATIC_MN, 'alt': 0.0, 'dTs': 0.0, 'power': 10000.0}])
    for col in DIAGNOSTIC_COLUMNS:
        assert col in dk
    assert dk['newton_iters'][0] == 7
    assert dk['final_residual'][0] == pytest.approx(42.5)
    assert dk['bridge_failed'][0] == False  # noqa: E712


def test_save_study_writes_csv_and_resolved_yaml(tmp_path):
    study = studio.DesignStudy(vary={'hpc_PR': [6.0, 6.5]})
    dk = Deck.from_rows(
        [
            {'case': 0, 'point': 'DESIGN', 'mode': 'design', 'converged': True,
             'in_hpc_PR': 6.0, 'TSFC': 0.63, 'OPR': 24.6, 'failure': None},
            {'case': 1, 'point': 'DESIGN', 'mode': 'design', 'converged': True,
             'in_hpc_PR': 6.5, 'TSFC': 0.62, 'OPR': 26.65, 'failure': None},
        ],
    )
    csv_path, yml_path = studio.save_study(study, dk, tmp_path / 'out')
    reloaded = Deck.read_csv(csv_path)
    assert len(reloaded) == 2
    assert list(reloaded['in_hpc_PR']) == [6.0, 6.5]
    meta = yaml.safe_load(yml_path.read_text(encoding='utf-8'))
    assert meta['cycle'] == 'f404'
    assert meta['cases'] == [{'hpc_PR': 6.0}, {'hpc_PR': 6.5}]
    assert meta['solver'] == 'rust'
    assert studio.DesignStudy(solver='pycycle').resolved_config()['solver'] == 'pycycle'


def test_derived_metrics_on_solved_engine(engine):
    st = studio.specific_thrust(engine.prob, 'DESIGN')
    eta = studio.thermal_efficiency(engine.prob, 'DESIGN')
    fn = _scalar(engine.prob.get_val('DESIGN.perf.Fn', units='lbf'))
    w = _scalar(engine.prob.get_val('DESIGN.inlet.Fl_O:stat:W', units='lbm/s'))
    assert st == pytest.approx(fn / w)
    assert 0.1 < eta < 0.7


def test_plot_and_carpet_plot_with_agg_backend(tmp_path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    rows = []
    idx = 0
    for fpr in (3.5, 4.1, 4.7):
        for hpr in (5.5, 6.5, 7.5):
            rows.append({
                'case': idx, 'point': 'DESIGN', 'mode': 'design', 'converged': True,
                'in_fan_PR': fpr, 'in_hpc_PR': hpr, 'OPR': fpr * hpr,
                'TSFC': 0.7 - 0.003 * fpr * hpr, 'failure': None,
            })
            idx += 1
    dk = Deck.from_rows(rows)
    ax1 = studio.plot(dk, x='OPR', y='TSFC', save_path=tmp_path / 'line.png')
    ax2 = studio.carpet_plot(
        dk, 'in_fan_PR', 'in_hpc_PR', 'TSFC', save_path=tmp_path / 'carpet.png',
    )
    assert (tmp_path / 'line.png').is_file()
    assert (tmp_path / 'carpet.png').is_file()
    plt.close(ax1.figure)
    plt.close(ax2.figure)


def test_plot_missing_matplotlib_raises_helpful_error(monkeypatch):
    import sys

    plot_mod = sys.modules['f404.studio.plot']

    def _boom():
        raise ImportError('matplotlib is an optional dependency; install it with `pip install "f404[plot]"`')

    monkeypatch.setattr(plot_mod, '_require_matplotlib', _boom)
    dk = Deck.from_rows([{'converged': True, 'x': 1.0, 'y': 2.0}])
    with pytest.raises(ImportError, match=r'f404\[plot\]'):
        studio.plot(dk, 'x', 'y')


# ── Slow integration tests ────────────────────────────────────────────────────


@pytest.mark.slow
def test_design_study_worker_parity_and_in_prefix(solver_args):
    study = studio.DesignStudy(
        base=DesignInputs(),
        vary={'hpc_PR': [5.5, 7.5]},
        od_points=[
            {'name': 'cruise', 'mode': 'dry', 'alt': 5000.0, 'mach': 0.8, 'dts': 0.0, 'throttle': 2900.0},
        ],
        derived={'spec_fn': studio.specific_thrust, 'eta_th': studio.thermal_efficiency},
        diagnostics=True,
        **solver_args,
    )
    dk1 = study.run(workers=1)
    dk2 = study.run(workers=2)

    assert dk1.columns == dk2.columns
    assert 'in_hpc_PR' in dk1 and 'hpc_PR' in dk1
    assert len(dk1) == 4  # 2 cases x (DESIGN + cruise)
    assert bool(np.all(dk1['converged']))
    assert np.all(np.isfinite(dk1['spec_fn']))
    assert np.all(np.isfinite(dk1['eta_th']))
    for col in dk1.columns:
        c1, c2 = dk1[col], dk2[col]
        if isinstance(c1, np.ndarray) and np.issubdtype(c1.dtype, np.floating):
            np.testing.assert_array_equal(c1, c2)
        else:
            assert list(c1) == list(c2)


@pytest.mark.slow
def test_design_study_infeasible_case_and_pla_validation_failure(solver_args):
    study = studio.DesignStudy(
        cases=[
            {'hpc_PR': 6.5},
            {'hpc_PR': 6.5, 'idle_Tt4': 3200.0},   # above default mil_Tt4=3100 -> PLA validation fails
            {'hpc_PR': 6.5, 'max_Tt7': 1000.0},   # below Tt6 -> MaxTt7TooLowError (sizing fails)
        ],
        od_points=[{'name': 'mil', 'alt': 0.0, 'mach': STATIC_MN, 'dts': 0.0, 'pla': 87.0}],
        **solver_args,
    )
    dk = study.run(workers=1)
    # Case 0: DESIGN ok + mil ok; Case 1: DESIGN ok + mil failed (PLA); Case 2: DESIGN failed only
    assert len(dk) == 5
    case2 = dk[dk['case'] == 2]
    assert len(case2) == 1
    assert case2['point'][0] == 'DESIGN'
    assert case2['converged'][0] == False  # noqa: E712
    assert 'MaxTt7TooLowError' in case2['failure'][0]

    case1_mil = dk[(dk['case'] == 1) & np.array([p == 'mil' for p in dk['point']])]
    assert len(case1_mil) == 1
    assert case1_mil['converged'][0] == False  # noqa: E712
    assert 'ValueError' in case1_mil['failure'][0]


_SENS_DRY = {'name': 'dry_5k', 'mode': 'dry', 'alt': 5000.0, 'mach': 0.8, 'dts': 0.0, 'throttle': 2900.0}
_SENS_WET = {'name': 'wet_5k', 'mode': 'wet', 'alt': 5000.0, 'mach': 0.8, 'dts': 0.0, 'throttle': 3400.0}
_SENS_PLA = {'name': 'pla_max_ab', 'alt': 5000.0, 'mach': 0.8, 'dts': 0.0, 'pla': 130.0}


def _sens_row(sens, point, x_name, y_name):
    return sens[np.array([
        p == point and x == x_name and o == y_name
        for p, x, o in zip(sens['point'], sens['input'], sens['output'])
    ])][0]


@pytest.mark.slow
def test_sensitivities_cover_every_point_input_and_output(solver_engine):
    points = ['DESIGN', _SENS_DRY, _SENS_WET, _SENS_PLA]
    wrt = ['hpc_PR', 'mil_Tt4', 'max_Tt7', 'bld3_cool3_frac_W']
    of = ['Fn', 'TSFC', 'OPR', 'FAR_ab']
    sens = studio.sensitivities(solver_engine, wrt, of, points=points)
    assert len(sens) == len(points) * len(wrt) * len(of)
    assert bool(np.all(sens['converged']))

    # Dry FAR_ab is 0 -> elasticity must be NaN rather than inf/div-by-zero.
    dry_far_ab = sens[
        np.array([p == 'dry_5k' and o == 'FAR_ab' for p, o in zip(sens['point'], sens['output'])])
    ]
    assert np.all(np.isnan(dry_far_ab['elasticity']))

    # Fixed-throttle wet point does not depend on DesignInputs.max_Tt7.
    assert _sens_row(sens, 'wet_5k', 'max_Tt7', 'Fn')['dydx'] == 0.0


@pytest.mark.slow
def test_hpx_jacobian_matches_finite_differences_and_moves_od(solver_args):
    # Dry 2900 R converges well below Newton's atol. Near dry 3000 R and wet
    # 3500 R, OD stops just under atol=1e-5 (6.1e-6), which costs ~2-3e-3
    # relative in d(HP_Nmech)/dHPX.
    od = {'alt': 0.0, 'mach': 0.0, 'dts': 0.0}
    dry = {'name': 'dry', 'mode': 'dry', 'throttle': 2900.0, **od}
    wet = {'name': 'wet', 'mode': 'wet', 'throttle': 3500.0, **od}
    hpx = [0.0, 249.0, 250.0, 251.0]
    study = studio.DesignStudy(vary={'HPX': hpx}, od_points=[dry, wet], **solver_args).run(workers=4)
    assert bool(np.all(study['converged']))
    assert list(study['in_HPX']) == [x for x in hpx for _ in range(3)]

    eng = design(DesignInputs(HPX=250.0), **solver_args)
    for i, point in enumerate(['DESIGN', dry, wet]):
        of = ['TSFC', 'W', 'BPR']
        if point != 'DESIGN':   # thrust and spool speeds are DESIGN inputs
            of += ['Fn', 'LP_Nmech', 'HP_Nmech']
        jac = studio.jacobian(eng, ['HPX'], of, points=[point])
        none, minus, base, plus = (np.array([study[o][3 * case + i] for o in of]) for case in range(4))
        np.testing.assert_array_equal(jac.y, base)
        np.testing.assert_allclose(jac.J[:, 0], (plus - minus) / 2.0,
                                   rtol=3e-3 if point == wet else 1e-4)
        assert np.all(np.abs(base / none - 1.0) > 1e-6)   # exactly 0 before #60
        assert base[0] > none[0]   # extraction costs fuel at every point


@pytest.mark.slow
def test_derived_output_jacobian_stays_inside_the_hpx_bound(engine):
    # HPX = 0 sits on its lower bound: a central step would fail validation.
    # At the wet point a 1e-4 hp step returned the wrong sign.
    wet = {'mode': 'wet', 'alt': 5000.0, 'mach': 0.8, 'dts': 0.0, 'throttle': 3400.0}
    jac = studio.jacobian(engine, ['HPX'], ['tsfc_fd', 'TSFC'], points=['DESIGN', wet],
                          derived={'tsfc_fd': lambda p, pt: _scalar(p[f'{pt}.perf.TSFC'])})
    np.testing.assert_allclose(jac.J[[0, 2], 0], jac.J[[1, 3], 0], rtol=1e-3)
    # DESIGN TSFC rises with HPX; wet matches analytic sign and magnitude above.
    assert jac.J[0, 0] > 0.0 and jac.J[1, 0] > 0.0
    assert jac.J[2, 0] != 0.0


@pytest.mark.slow
def test_jacobian_marks_a_failed_od_point_as_nan(engine, monkeypatch):
    import sys

    monkeypatch.setattr(
        sys.modules['f404.studio.sensitivities'], 'run_point',
        lambda eng, **kwargs: {'converged': False, 'failure': 'forced'},
    )
    res = studio.jacobian(engine, ['hpc_PR'], ['Fn'], points=[_SENS_DRY])

    assert not res.converged.any()
    assert np.isnan(res.y).all() and np.isnan(res.J).all()


# Analytic totals vs central FD on smooth variables. Each OD case is solved
# after another point, so state carried over between points would show.
@pytest.mark.slow
@pytest.mark.parametrize(('points', 'checks'), [
    pytest.param(
        ['DESIGN'],
        [('hpc_PR', 'TSFC'), ('hpc_PR', 'OPR'), ('bld3_cool3_frac_W', 'TSFC')],
        id='design',
    ),
    pytest.param([_SENS_DRY, _SENS_WET], [('mil_Tt4', 'Fn')], id='wet'),
    pytest.param([_SENS_WET, _SENS_PLA], [('max_Tt7', 'Fn'), ('max_Tt7', 'TSFC')], id='pla_max_ab'),
])
def test_sensitivities_match_finite_differences(solver_engine, solver_args, points, checks):
    target = points[-1]
    label = 'DESIGN' if target == 'DESIGN' else target['name']
    wrt = list(dict.fromkeys(x for x, _ in checks))
    of = list(dict.fromkeys(y for _, y in checks))
    sens = studio.sensitivities(solver_engine, wrt, of, points=points)

    def solve(x_name, value):
        eng = design(DesignInputs().model_copy(update={x_name: value}), **solver_args)
        if target == 'DESIGN':
            jac = studio.jacobian(eng, [], ['TSFC', 'OPR'])
            return dict(zip(('TSFC', 'OPR'), jac.y))
        return run_point(eng, **{k: v for k, v in target.items() if k != 'name'})

    for x_name in wrt:
        x0 = getattr(DesignInputs(), x_name)
        h = max(abs(x0), 1.0) * 1e-4
        plus, minus = solve(x_name, x0 + h), solve(x_name, x0 - h)
        for y_name in (y for x, y in checks if x == x_name):
            dydx = _sens_row(sens, label, x_name, y_name)['dydx']
            fd = (plus[y_name] - minus[y_name]) / (2.0 * h)
            assert dydx == pytest.approx(fd, rel=1e-2, abs=1e-6), (x_name, y_name, dydx, fd)


@pytest.mark.slow
def test_design_study_raw_override_does_not_leak(engine):
    study = studio.DesignStudy(
        cases=[
            {'DESIGN.burner.dPqP': 0.08},
            {},
        ],
        solver='pycycle',
    )
    dk1 = study.run(workers=1)
    dk2 = study.run(workers=2)

    assert dk1['TSFC'][0] != pytest.approx(dk1['TSFC'][1], rel=1e-3)
    # The case after the override matches an independently built default engine.
    assert dk1['TSFC'][1] == _scalar(engine.prob.get_val('DESIGN.perf.TSFC'))
    for col in ('TSFC', 'W', 'BPR', 'OPR'):
        np.testing.assert_array_equal(dk1[col], dk2[col])


@needs_pycycle
@pytest.mark.slow
def test_design_study_fresh_problem_failure_diagnostics():
    study = studio.DesignStudy(
        cases=[{'fn_target': 11000.0, 'max_Tt7': 1000.0},
               {'fn_target': 25000.0, 'mil_Tt4': 2800.0, 'max_Tt7': 1000.0}],
        diagnostics=True,
        solver='pycycle',
    )
    dk = study.run(workers=1)
    assert dk['converged'][0] == False  # noqa: E712
    assert dk['converged'][1] == False  # noqa: E712
    assert 'MaxTt7TooLowError' in dk['failure'][0]
    assert 'MaxTt7TooLowError' in dk['failure'][1]
    assert dk['final_residual'][1] != dk['newton_iters'][1]
    assert np.isfinite(dk['final_residual'][1])


@pytest.mark.slow
def test_design_study_runs_on_second_topology():
    tj_spec = _make_turbojet_spec()
    study = studio.DesignStudy(
        vary={'comp_PR': [12.5, 13.5]},
        cycle=tj_spec,
        solver='pycycle',
        od_points=[{'name': 'part', 'alt': 0.0, 'mach': STATIC_MN, 'dts': 0.0, 'throttle': 10000.0}],
    )
    dk = study.run(workers=1)
    assert len(dk) == 4
    assert bool(np.all(dk['converged']))
    assert 'in_comp_PR' in dk and 'OPR' in dk


@needs_pycycle
@pytest.mark.slow
def test_problem_session_matches_fresh_design_bit_for_bit():
    from f404.studio.session import ProblemSession

    # Run fresh design() first so any failure separates cold-start vs session state.
    fresh = design(DesignInputs(hpc_PR=5.5), solver='pycycle')
    session = ProblemSession(DesignInputs(), solver='pycycle')
    # Dirty the session with the base case first, then re-solve hpc_PR=5.5.
    session.solve_engine(DesignInputs(hpc_PR=6.5))
    eng = session.solve_engine(DesignInputs(hpc_PR=5.5))

    for path in ('DESIGN.perf.Fn', 'DESIGN.perf.TSFC', 'OD.perf.Fn'):
        assert _scalar(eng.prob.get_val(path)) == _scalar(fresh.prob.get_val(path))


def _spec_fuel(outputs, *, hours=1.0):
    return outputs['TSFC'] * outputs['Fn'] * hours


@pytest.mark.slow
def test_portable_derived_and_ps3_outputs(solver_engine):
    points = ['DESIGN', _SENS_DRY]
    res = studio.jacobian(solver_engine, ['hpc_PR'], ['fuel', 'TSFC', 'Fn', 'Ps3'], points,
                          derived={'fuel': _spec_fuel})
    y, dy = res.y.reshape(2, 4), res.J[:, 0].reshape(2, 4)
    np.testing.assert_allclose(y[:, 0], y[:, 1] * y[:, 2])
    np.testing.assert_allclose(dy[:, 0], dy[:, 1] * y[:, 2] + y[:, 1] * dy[:, 2], rtol=1e-3)
    assert np.all((250.0 < y[:, 3]) & (y[:, 3] < 450.0)) and np.all(dy[:, 3] > 0.0)


# ── Rust backend only ─────────────────────────────────────────────────────────


@needs_rust
def test_rust_totals_match_central_differences_for_every_input():
    # Interior points: no map or gas-table grid line, and no schedule landmark.
    inputs, sched = DesignInputs(HPX=150.0), PlaSchedule()
    args = {'solver': 'rust'}
    flight = {'alt': 5000.0, 'mach': 0.5, 'dts': 5.0}
    points = ['DESIGN', {'mode': 'dry', 'throttle': 2950.0, **flight}, {'pla': 60.0, **flight},
              {'pla': 110.0, **flight}]
    of = ['Fn', 'TSFC', 'W', 'BPR', 'HP_Nmech', 'fan_SMW', 'Ps3']
    wrt = [*DesignInputs.model_fields, *PlaSchedule.model_fields]
    with warnings.catch_warnings():
        warnings.simplefilter('error', studio.TableKnotWarning)
        res = studio.jacobian(design(inputs, schedules=sched, **args), wrt, of, points)
    assert res.converged.all()

    fd = np.zeros_like(res.J)
    for j, name in enumerate(wrt):
        h = (1e-5 if name == 'HPX' else 1e-6) * max(abs(res.x[j]), 0.01)
        y = []
        for x in (res.x[j] + h, res.x[j] - h):
            i = inputs.model_copy(update={name: x}) if name in DesignInputs.model_fields else inputs
            s = sched.model_copy(update={name: x}) if name in PlaSchedule.model_fields else sched
            y.append(studio.jacobian(design(i, schedules=s, **args), [], of, points).y)
        fd[:, j] = (y[0] - y[1]) / (2.0 * h)
    row_scale = np.maximum(np.abs(fd * res.x).max(axis=1), 1e-6 * np.abs(res.y))
    assert np.max(np.abs((res.J - fd) * res.x) / row_scale[:, None]) < 2e-6


@needs_rust
def test_rust_warns_once_per_table_grid_line(rust_engine):
    def knots(engine, wrt, points, of=('Fn', 'W'), derived=None):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            studio.sensitivities(engine, wrt, of, points, derived=derived)
        return [str(w.message) for w in caught if w.category is studio.TableKnotWarning]

    # SLS mil sits on six map grid lines. The second point repeats them.
    sls_mil = {'mode': 'dry', 'alt': 0.0, 'mach': 0.0, 'dts': 0.0, 'throttle': 3100.0}
    messages = knots(rust_engine, ['hpc_PR'], [sls_mil, {**sls_mil, 'name': 'again'}])
    assert len(messages) == 6
    assert sum('fan map' in m for m in messages) == 2

    # Every call warns, including repeats from one line under Python's default filter.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('default')
        for _ in range(2):
            studio.sensitivities(rust_engine, ['hpc_PR'], ['Fn', 'W'], [sls_mil])
    assert [w.category for w in caught] == [studio.TableKnotWarning] * 12
    assert {w.filename for w in caught} == {__file__}

    # No warning when nothing requested depends on the tables.
    assert knots(rust_engine, [], [sls_mil]) == []
    assert knots(rust_engine, ['ab_eff_ref'], [sls_mil]) == []
    # A finite-differenced output spans the grid lines too.
    assert len(knots(rust_engine, ['hpc_PR'], [sls_mil], ['fuel'], {'fuel': _spec_fuel})) == 6

    # Pick an actual gas-table T grid line near 2900 R: it matters when the command moves with an input.
    from f404.gas_table import load_f404_gas_table

    t_axis_r = load_f404_gas_table()['T'] * (9.0 / 5.0)
    t_knot_r = float(t_axis_r[int(np.argmin(np.abs(t_axis_r - 2900.0)))])
    dry = {'mode': 'dry', 'alt': 5000.0, 'mach': 0.5, 'dts': 5.0, 'throttle': t_knot_r}
    assert knots(rust_engine, ['hpc_PR', 'mil_Tt4'], [dry]) == []
    cool = design(DesignInputs(mil_Tt4=t_knot_r), solver='rust')
    (message,) = knots(cool, ['mil_Tt4'], ['DESIGN'])
    assert 'gas table T at commanded Tt4 is on the grid line' in message
    assert knots(cool, ['hpc_PR'], ['DESIGN']) == []
    # A wet point flies mil_Tt4, so the same line is reported once, not twice.
    assert len(knots(cool, ['mil_Tt4'], [_SENS_WET])) == 1


@needs_rust
def test_rust_failed_point_and_rejected_names(rust_engine):
    too_cold = {'mode': 'dry', 'alt': 0.0, 'mach': 0.0, 'dts': 0.0, 'throttle': 900.0}
    res = studio.jacobian(rust_engine, ['hpc_PR'], ['Fn'], [too_cold])
    assert not res.converged.any()
    assert np.isnan(res.y).all() and np.isnan(res.J).all()

    with pytest.raises(ValueError, match="hpc.Fl_O:stat:P.*supported.*Ps3"):
        studio.jacobian(rust_engine, ['hpc_PR'], ['hpc.Fl_O:stat:P'])
    with pytest.raises(ValueError, match='DESIGN.burner.dPqP.*supported'):
        studio.jacobian(rust_engine, ['DESIGN.burner.dPqP'], ['Fn'])
    with pytest.raises(TypeError, match='one positional argument'):
        studio.jacobian(rust_engine, ['hpc_PR'], ['bad'], derived={'bad': _legacy_fn})


@needs_rust
def test_rust_study_deck_columns():
    study = studio.DesignStudy(
        cases=[{}, {'mil_Tt4': 2000.0}], diagnostics=True,
        od_points=[{'mode': 'dry', 'alt': 0.0, 'mach': 0.0, 'dts': 0.0, 'throttle': 3100.0}],
        solver='rust',
    )
    dk = study.run()
    assert list(dk['off_table']) == ['none', 'none', None]
    assert list(dk['converged']) == [True, True, False]
    assert dk['newton_iters'][0] > 0 and dk['final_residual'][0] < 1e-9
    assert dk['bound_clipped'][2].startswith('balance.')
    study._backend_args = None   # the hash comes from the run, not from reading the file again
    config = study.resolved_config()
    assert config['solver'] == 'rust' and len(config['gas_table_sha256']) == 64
