"""Tests for ``f404.studio.calibration`` (ADR-0012, #48)."""
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import numpy as np
import pytest
import yaml
from pydantic import Field, PositiveFloat

from f404 import Deck, DesignInputs, design, studio
from f404.backend import PointResult
from f404.config import StrictModel
from f404.problems import InfeasibleDesignError
from f404.studio.calibration import (
    _bounded_step,
    _compute_svd_report,
    _resolve_parameter_bounds,
)
from studio_test import _make_turbojet_spec

REPO_ROOT = Path(__file__).resolve().parents[1]
TARGETS_YAML = REPO_ROOT / 'docs' / 'calibration' / 'f404_targets.yml'


def _make_target(**overrides):
    base = {
        'name': 't1',
        'output': 'Fn',
        'value': 10000.0,
        'sigma': 100.0,
        'units': 'lbf',
        'condition': 'DESIGN',
        'station': 'uninstalled net thrust',
        'source': 'synthetic unit test',
        'provenance': 'M-MOD',
    }
    base.update(overrides)
    return studio.CalibrationTarget(**base)


# ── Fast schema, bounds, SVD, and synthetic LM tests ──────────────────────────

def test_targets_yaml_loads_and_validates():
    cfg = studio.load_targets(TARGETS_YAML)
    assert len(cfg.targets) >= 8
    enabled = [t for t in cfg.targets if t.enabled]
    disabled = [t for t in cfg.targets if not t.enabled]
    assert len(enabled) >= 8
    assert any(t.name == 'sls_max_ab_fn' for t in disabled)
    assert all(t.station and t.source and t.provenance for t in cfg.targets)


def test_target_validation_errors(tmp_path):
    # Missing required provenance/station/source
    with pytest.raises(ValueError):
        studio.CalibrationTarget(
            name='bad', output='Fn', value=100.0, sigma=1.0,
            station='s', source='src',  # provenance missing
        )
    # Invalid provenance tag
    with pytest.raises(ValueError):
        _make_target(provenance='M-UNKNOWN')
    # Mutually exclusive pla + throttle/mode
    with pytest.raises(ValueError, match='mutually exclusive'):
        studio.TargetCondition(alt=0.0, mach=0.001, dts=0.0, mode='dry', throttle=2500.0, pla=87.0)
    # Duplicate target names
    with pytest.raises(ValueError, match='duplicate target name'):
        studio.CalibrationConfig(targets=[_make_target(name='dup'), _make_target(name='dup')])
    # Duplicate YAML keys rejected by _UniqueKeyLoader
    bad_yaml = tmp_path / 'bad.yml'
    bad_yaml.write_text(
        "regularization: 0.0\nregularization: 0.1\ntargets: []\n",
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='duplicate key'):
        studio.load_targets(bad_yaml)


def test_parameter_bound_resolution():
    class DummyInputs(StrictModel):
        pr: float = Field(default=4.0, gt=1.0)
        eff: float = Field(default=0.85, gt=0.0, le=1.0)

    class DummyCycle:
        inputs_model = DummyInputs
        schedules_model = None

    base = DummyInputs()
    lo_pr, hi_pr = _resolve_parameter_bounds(
        studio.ParameterSpec(name='pr', upper=6.0), base, None, DummyCycle(),
    )
    assert lo_pr > 1.0
    assert hi_pr == 6.0

    lo_e, hi_e = _resolve_parameter_bounds(
        studio.ParameterSpec(name='eff', lower=0.7), base, None, DummyCycle(),
    )
    assert lo_e == 0.7
    assert hi_e == 1.0

    with pytest.raises(ValueError, match='empty feasible bounds'):
        _resolve_parameter_bounds(
            studio.ParameterSpec(name='eff', lower=1.2), base, None, DummyCycle(),
        )


def test_svd_report_detects_null_space():
    # Rank-1 Jacobian over 2 parameters: x1 + 2*x2 is observable, 2*x1 - x2 is null.
    J = np.array([[1.0, 2.0], [2.0, 4.0], [3.0, 6.0]], dtype=np.float64)
    report = _compute_svd_report(J, ('a', 'b'), rtol=1e-3)
    assert report.effective_rank == 1
    assert np.isinf(report.condition_number) or report.condition_number > 1e12
    assert len(report.null_space) == 1
    sv, direction = report.null_space[0]
    assert sv < 1e-12
    # Null vector should be orthogonal to [1, 2]
    assert abs(direction['a'] + 2.0 * direction['b']) < 1e-12


def _patch_synthetic_session(monkeypatch, eval_fn, *, fail_if=None, drop_if=None):
    """Monkeypatch ``ProblemSession`` and ``_evaluate_point`` for fast LM unit tests."""

    class FakeInputs(StrictModel):
        a: float = Field(default=0.0, ge=-5.0, le=5.0)
        b: float = Field(default=0.0, ge=-5.0, le=5.0)

    class FakeCycle:
        name = 'fake'
        inputs_model = FakeInputs
        schedules_model = None
        design_input_paths = MappingProxyType({})
        od_columns = MappingProxyType({})
        design_columns = MappingProxyType({})

    class FakeEngine:
        def __init__(self, inputs):
            self.inputs = inputs
            self.schedules = None
            self.cycle = FakeCycle()

    class FakeSession:
        def __init__(self, base=None, *, schedules=None, cycle=None, **_solver):
            self.base_inputs = FakeInputs() if base is None else FakeInputs.model_validate(base)
            self.base_schedules = None
            self.cycle = cycle

        def solve_engine(self, inputs, schedules=None, *, raw_overrides=None):
            if fail_if is not None and fail_if(inputs):
                raise InfeasibleDesignError('synthetic infeasible step')
            return FakeEngine(inputs)

    def fake_evaluate_point(engine, param_names, output_items, pt_spec, **kwargs):
        a, b = float(engine.inputs.a), float(engine.inputs.b)
        if drop_if is not None and drop_if(a, b, pt_spec):
            n = len(output_items)
            return (
                np.full(n, np.nan),
                np.full((n, len(param_names)), np.nan) if kwargs.get('compute_jacobian') else None,
                False,
                'synthetic_drop',
                None,
            )
        y_vals, J_mat = eval_fn(a, b, output_items, pt_spec, param_names)
        return (
            np.asarray(y_vals, dtype=np.float64),
            np.asarray(J_mat, dtype=np.float64) if kwargs.get('compute_jacobian') else None,
            True,
            None,
            None,
        )

    monkeypatch.setattr(studio.calibration, 'ProblemSession', FakeSession)
    monkeypatch.setattr(studio.calibration, '_evaluate_point', fake_evaluate_point)
    return FakeInputs, FakeCycle()


def test_synthetic_lm_convergence_bounds_regularization_and_save(monkeypatch, tmp_path):
    # Target optimum at (a=2.0, b=1.0), then test box bound clamping b <= 0.5
    def eval_fn(a, b, output_items, _pt_spec, param_names):
        y = []
        J = []
        for out_name, _u in output_items:
            if out_name == 'y1':
                y.append(a + b * b)
                J.append([1.0, 2.0 * b])
            else:
                y.append(a - b)
                J.append([1.0, -1.0])
        return y, J

    FakeInputs, fake_cycle = _patch_synthetic_session(monkeypatch, eval_fn)
    targets = [
        _make_target(name='t1', output='y1', value=3.0, sigma=0.1, units=None),
        _make_target(name='t2', output='y2', value=1.0, sigma=0.1, units=None),
    ]
    res = studio.calibrate(
        targets, ['a', 'b'], base=FakeInputs(a=0.5, b=0.2), cycle=fake_cycle, solver='pycycle',
    )
    assert res.converged
    assert abs(res.x_final[0] - 2.0) < 1e-4
    assert abs(res.x_final[1] - 1.0) < 1e-4

    # With upper bound b <= 0.5, optimizer clamps b at 0.5
    res_bnd = studio.calibrate(
        targets,
        ['a', studio.ParameterSpec(name='b', upper=0.5)],
        base=FakeInputs(a=0.5, b=0.2),
        cycle=fake_cycle, solver='pycycle',
    )
    assert res_bnd.converged
    assert res_bnd.x_final[1] == pytest.approx(0.5, abs=1e-6)

    # Heavy regularization pulls solution toward prior x0=(0, 0)
    res_reg = studio.calibrate(
        targets,
        [studio.ParameterSpec(name='a', prior=0.0), studio.ParameterSpec(name='b', prior=0.0)],
        base=FakeInputs(a=0.5, b=0.2),
        cycle=fake_cycle, solver='pycycle',
        regularization=1000.0,
    )
    assert np.linalg.norm(res_reg.x_final) < 0.5

    # Summary and save_calibration round-trip
    text = res.summary()
    assert 'Calibration' in text
    assert 'SVD:' in text
    out_dir = studio.save_calibration(res, tmp_path / 'cal_out')
    assert (out_dir / 'calibrated_design.yml').is_file()
    assert (out_dir / 'residuals.csv').is_file()
    assert (out_dir / 'history.csv').is_file()
    assert (out_dir / 'summary.yml').is_file()
    saved_res = Deck.read_csv(out_dir / 'residuals.csv')
    assert len(saved_res) == 2
    saved_sum = yaml.safe_load((out_dir / 'summary.yml').read_text(encoding='utf-8'))
    assert saved_sum['converged'] is True


def test_bounded_step_goes_downhill_where_clipping_goes_uphill():
    # J^T J = [[2, 3], [3, 5]] and gradient (1, 1): the full step is (-2, 1).
    J = np.linalg.cholesky(np.array([[2.0, 3.0], [3.0, 5.0]])).T
    grad = np.array([1.0, 1.0])
    r = np.linalg.solve(J.T, grad)
    lo, hi = np.array([-0.5, -5.0]), np.array([5.0, 5.0])
    clipped = np.clip(np.linalg.solve(J.T @ J, -grad), lo, hi)
    assert grad @ clipped > 0.0

    step = _bounded_step(J, r, np.zeros(2), 0.0, 0.0, lo, hi)
    # With d0 held at -1/2, the best d1 is (3/2 - 1) / 5.
    np.testing.assert_allclose(step, [-0.5, 0.1], atol=1e-12)
    assert grad @ step < 0.0


def test_bounded_step_raises_when_the_solver_stops_early(monkeypatch):
    monkeypatch.setattr('f404.studio.calibration.lsq_linear',
                        lambda *a, **k: SimpleNamespace(success=False, message='iteration limit', x=np.zeros(1)))
    with pytest.raises(RuntimeError, match='did not converge: iteration limit'):
        _bounded_step(np.eye(1), np.ones(1), np.zeros(1), 0.0, 1.0, -np.ones(1), np.ones(1))


@pytest.mark.parametrize('damping', [
    {'damping_init': 0.0}, {'damping_init': -1.0}, {'damping_init': np.nan},
    {'damping_max': np.inf}, {'damping_init': 1.0, 'damping_max': 0.1},
])
def test_calibrate_rejects_bad_damping_before_solving(damping):
    with pytest.raises(ValueError, match='0 < damping_init <= damping_max'):
        studio.calibrate([], [], **damping)


def test_synthetic_lm_drops_unconverged_and_rejects_infeasible(monkeypatch):
    def eval_fn(a, b, output_items, _pt_spec, _param_names):
        return [a], [[1.0, 0.0]]

    # Drop the OD condition always, and mark a > 1.5 infeasible so damping rejects it.
    FakeInputs, fake_cycle = _patch_synthetic_session(
        monkeypatch,
        eval_fn,
        fail_if=lambda inp: inp.a > 1.5,
        drop_if=lambda _a, _b, pt: pt != 'DESIGN',
    )
    targets = [
        _make_target(name='dsn', output='y1', value=1.2, sigma=0.1, units=None, condition='DESIGN'),
        _make_target(
            name='bad_od', output='y1', value=5.0, sigma=0.1, units=None,
            condition=studio.TargetCondition(alt=0.0, mach=0.001, dts=0.0, mode='dry', throttle=2500.0),
        ),
    ]
    res = studio.calibrate(
        targets, ['a', 'b'], base=FakeInputs(a=0.5, b=0.0), cycle=fake_cycle, solver='pycycle',
    )
    assert res.x_final[0] <= 1.5
    assert abs(res.x_final[0] - 1.2) < 1e-3
    by_name = {r['target']: r for r in res.residuals.to_dicts()}
    assert by_name['dsn']['converged'] is True
    assert by_name['bad_od']['converged'] is False
    assert by_name['bad_od']['failure'] == 'synthetic_drop'


def test_lm_all_trials_rejected_reports_stall_not_converged(monkeypatch):
    def eval_fn(a, b, _output_items, _pt_spec, _param_names):
        return [a], [[1.0, 0.0]]

    FakeInputs, fake_cycle = _patch_synthetic_session(
        monkeypatch, eval_fn, fail_if=lambda inp: inp.a != 0.5,
    )
    targets = [_make_target(name='t1', output='y1', value=4.0, sigma=0.1, units=None)]
    res = studio.calibrate(
        targets, ['a', 'b'], base=FakeInputs(a=0.5, b=0.0), cycle=fake_cycle, solver='pycycle',
    )
    assert res.converged is False
    assert res.termination in ('stalled', 'damping_max')
    assert res.history['accepted'][-1] == False  # noqa: E712


def test_lm_rejects_trial_value_error(monkeypatch):
    def eval_fn(a, b, _output_items, _pt_spec, _param_names):
        return [a], [[1.0, 0.0]]

    class ValueErrSession:
        def __init__(self, base=None, *, schedules=None, cycle=None, **_solver):
            self.base_inputs = base
            self.base_schedules = None
            self.cycle = cycle

        def solve_engine(self, inputs, schedules=None, *, raw_overrides=None):
            if inputs.a > 1.2:
                raise ValueError('synthetic schedule violation')
            return type('Eng', (), {'inputs': inputs, 'schedules': None, 'cycle': self.cycle})()

    FakeInputs, fake_cycle = _patch_synthetic_session(monkeypatch, eval_fn)
    monkeypatch.setattr(studio.calibration, 'ProblemSession', ValueErrSession)
    targets = [_make_target(name='t1', output='y1', value=3.0, sigma=0.1, units=None)]
    res = studio.calibrate(
        targets, ['a', 'b'], base=FakeInputs(a=0.5, b=0.0), cycle=fake_cycle, solver='pycycle',
    )
    assert res.x_final[0] <= 1.2


def test_lm_compares_cost_on_common_target_set(monkeypatch):
    # At a=0.5: t1 converges (err=1.0), t2 fails.
    # At a>0.5: t1 improves (err=0.2), t2 recovers with huge residual (err=10.0) -> still ACCEPTED.
    def eval_fn(a, _b, _output_items, pt_spec, _param_names):
        if pt_spec == 'DESIGN':
            return [a], [[1.0, 0.0]]
        return [10.0], [[0.0, 0.0]]

    FakeInputs, fake_cycle = _patch_synthetic_session(
        monkeypatch, eval_fn, drop_if=lambda a, _b, pt: pt != 'DESIGN' and a <= 0.5,
    )
    od_cond = studio.TargetCondition(alt=0.0, mach=0.001, dts=0.0, mode='dry', throttle=2500.0)
    targets = [
        _make_target(name='t1', output='y1', value=1.5, sigma=0.1, units=None, condition='DESIGN'),
        _make_target(name='t2', output='y2', value=0.0, sigma=0.1, units=None, condition=od_cond),
    ]
    res = studio.calibrate(
        targets, ['a', 'b'], base=FakeInputs(a=0.5, b=0.0), cycle=fake_cycle, solver='pycycle', max_iter=1,
    )
    assert res.x_final[0] > 0.5
    by_name = {r['target']: r for r in res.residuals.to_dicts()}
    assert by_name['t1']['converged'] is True
    assert by_name['t2']['converged'] is True


def test_lm_swapped_converged_set_rejected(monkeypatch):
    # At a=0.5: t1 converges, t2 fails. At a!=0.5: t1 fails, t2 converges -> REJECTED.
    def eval_fn(a, _b, _output_items, pt_spec, _param_names):
        return ([a] if pt_spec == 'DESIGN' else [0.0]), [[1.0, 0.0]]

    FakeInputs, fake_cycle = _patch_synthetic_session(
        monkeypatch, eval_fn,
        drop_if=lambda a, _b, pt: (pt != 'DESIGN' and a == 0.5) or (pt == 'DESIGN' and a != 0.5),
    )
    od_cond = studio.TargetCondition(alt=0.0, mach=0.001, dts=0.0, mode='dry', throttle=2500.0)
    targets = [
        _make_target(name='t1', output='y1', value=2.0, sigma=0.1, units=None, condition='DESIGN'),
        _make_target(name='t2', output='y2', value=0.0, sigma=0.1, units=None, condition=od_cond),
    ]
    res = studio.calibrate(
        targets, ['a', 'b'], base=FakeInputs(a=0.5, b=0.0), cycle=fake_cycle, solver='pycycle',
    )
    assert res.converged is False
    assert res.x_final[0] == pytest.approx(0.5)


def test_lm_nan_jacobian_raises_descriptive_error(monkeypatch):
    def eval_fn(a, _b, _output_items, _pt_spec, _param_names):
        return [a], [[1.0, float('nan')]]

    FakeInputs, fake_cycle = _patch_synthetic_session(monkeypatch, eval_fn)
    targets = [_make_target(name='t_nan', output='y1', value=2.0, sigma=0.1, units=None)]
    with pytest.raises(RuntimeError, match="target 't_nan'.*parameter 'b'"):
        studio.calibrate(
            targets, ['a', 'b'], base=FakeInputs(a=0.5, b=0.0), cycle=fake_cycle, solver='pycycle',
        )


def test_raw_overrides_saved_and_callable_units_rejected(monkeypatch, tmp_path):
    # Raw path override preserved in CalibrationResult and calibrated_design.yml
    class FakeInputs(StrictModel):
        a: float = Field(default=0.0, ge=-5.0, le=5.0)

    class FakeCycle:
        name = 'fake'
        inputs_model = FakeInputs
        schedules_model = None
        design_input_paths = MappingProxyType({})
        od_columns = MappingProxyType({})
        design_columns = MappingProxyType({'OPR': lambda _p, _pt: 25.0})

    state = {'DESIGN.raw.p': 4.0}

    class FakeProb:
        def get_val(self, path):
            return np.array([state[path]])

    class FakeEngine:
        def __init__(self, inputs, raw=None):
            self.inputs = inputs
            self.schedules = None
            self.cycle = FakeCycle()
            self.prob = FakeProb()
            if raw:
                state.update(raw)

    class FakeSession:
        def __init__(self, base=None, *, schedules=None, cycle=None, **_solver):
            self.base_inputs = FakeInputs() if base is None else base
            self.base_schedules = None
            self.cycle = cycle

        def solve_engine(self, inputs, schedules=None, *, raw_overrides=None):
            return FakeEngine(inputs, raw_overrides)

    def fake_eval(engine, param_names, output_items, _pt_spec, **_kwargs):
        return (
            np.array([state['DESIGN.raw.p']]),
            np.array([[1.0]]) if _kwargs.get('compute_jacobian') else None,
            True,
            None,
            None,
        )

    monkeypatch.setattr(studio.calibration, 'ProblemSession', FakeSession)
    monkeypatch.setattr(studio.calibration, '_evaluate_point', fake_eval)

    targets = [_make_target(name='t_raw', output='y1', value=3.5, sigma=0.1, units=None)]
    res = studio.calibrate(
        targets,
        [studio.ParameterSpec(name='DESIGN.raw.p', lower=1.0, upper=10.0)],
        base=FakeInputs(),
        cycle=FakeCycle(),
        solver='pycycle',
    )
    assert res.converged
    assert res.raw_overrides == {'DESIGN.raw.p': pytest.approx(3.5, abs=1e-4)}
    out_dir = studio.save_calibration(res, tmp_path / 'raw_out')
    saved = yaml.safe_load((out_dir / 'calibrated_design.yml').read_text(encoding='utf-8'))
    assert saved['raw_overrides']['DESIGN.raw.p'] == pytest.approx(3.5, abs=1e-4)

    # Units on callable output rejected
    from f404.studio.sensitivities import _resolve_output_spec
    with pytest.raises(ValueError, match="callable output 'OPR'"):
        _resolve_output_spec(FakeCycle(), 'DESIGN', 'OPR', {}, target_units='psi')


def test_fd_column_one_sided_at_bound_and_preserves_raw_overrides():
    from f404.studio.sensitivities import _fd_column

    seen = []

    class FakeInputs(StrictModel):
        a: float = Field(default=1.0, le=1.0)

    class FakeCycle:
        inputs_model = FakeInputs
        schedules_model = None

    class FakeEngine:
        def __init__(self, inputs, raw):
            self.inputs = inputs
            self.schedules = None
            self.cycle = FakeCycle()
            self.backend = self
            r1 = (raw or {}).get('DESIGN.r1', 2.0)
            r2 = (raw or {}).get('DESIGN.r2', 3.0)
            self.vals = {
                'DESIGN.r1': r1,
                'DESIGN.r2': r2,
                'DESIGN.y': inputs.a * 10.0 + r1 * 5.0 + r2 * 7.0,
            }

        prob = property(lambda self: self)

        def get_val(self, path):
            return np.array([self.vals[path]])

        def evaluate_point(self, _engine, _point, outputs, **_kwargs):
            return PointResult(np.array([self.vals[name] for name, _units in outputs]))

    class FakeSession:
        def solve_engine(self, inputs, schedules=None, *, raw_overrides=None):
            seen.append((inputs.a, dict(raw_overrides or {})))
            return FakeEngine(inputs, raw_overrides)

    base_raw = {'DESIGN.r1': 2.0, 'DESIGN.r2': 3.0}
    base_eng = FakeEngine(FakeInputs(a=1.0), base_raw)
    outputs = [('DESIGN.y', None)]

    # One-sided backward difference at upper bound a=1.0 (reusing y0)
    col_a = _fd_column(
        FakeSession(), base_eng, 'a', outputs, 'DESIGN', 1e-3,
        base_raw_overrides=base_raw, param_bounds=(0.0, 1.0),
        y0=np.array([1.0 * 10.0 + 2.0 * 5.0 + 3.0 * 7.0]),
    )
    assert col_a[0] == pytest.approx(10.0, abs=1e-6)
    assert all(a <= 1.0 for a, _r in seen)

    # Perturbing DESIGN.r1 must preserve DESIGN.r2=3.0
    seen.clear()
    col_r1 = _fd_column(
        FakeSession(), base_eng, 'DESIGN.r1', outputs, 'DESIGN', 1e-3,
        base_raw_overrides=base_raw,
    )
    assert col_r1[0] == pytest.approx(5.0, abs=1e-6)
    assert all(r['DESIGN.r2'] == 3.0 for _a, r in seen)


def test_unknown_parameter_validated_before_solve(monkeypatch):
    def eval_fn(a, b, _output_items, _pt_spec, _param_names):
        return [a], [[1.0, 0.0]]

    FakeInputs, fake_cycle = _patch_synthetic_session(monkeypatch, eval_fn)
    targets = [_make_target(name='t1', output='y1', value=1.0, sigma=0.1, units=None)]
    with pytest.raises(ValueError, match="unknown calibration parameter 'nonexistent'"):
        studio.calibrate(targets, ['nonexistent'], base=FakeInputs(), cycle=fake_cycle, solver='pycycle')


def test_lm_ftol_after_rejected_trials_does_not_falsely_converge(monkeypatch):
    # At a=0.5, target is 1.5 (high grad_norm). Trial steps beyond a=0.5+1e-7
    # drop the OD target, so damping shrinks the step until a tiny accepted
    # step triggers rel_red <= ftol after rejections — must NOT report converged=True.
    def eval_fn(a, _b, _output_items, pt_spec, _param_names):
        if pt_spec == 'DESIGN':
            return [a], [[1.0, 0.0]]
        return [0.0], [[0.0, 0.0]]

    FakeInputs, fake_cycle = _patch_synthetic_session(
        monkeypatch, eval_fn, drop_if=lambda a, _b, pt: pt != 'DESIGN' and a > 0.5 + 1e-7,
    )
    od_cond = studio.TargetCondition(alt=0.0, mach=0.001, dts=0.0, mode='dry', throttle=2500.0)
    targets = [
        _make_target(name='t1', output='y1', value=1.5, sigma=0.1, units=None, condition='DESIGN'),
        _make_target(name='t2', output='y2', value=0.0, sigma=0.1, units=None, condition=od_cond),
    ]
    res = studio.calibrate(
        targets, ['a', 'b'], base=FakeInputs(a=0.5, b=0.0), cycle=fake_cycle, solver='pycycle',
        ftol=1e-4, xtol=1e-12, max_iter=5,
    )
    assert res.converged is False
    assert res.termination != 'ftol'


# ── Slow integration tests ────────────────────────────────────────────────────

def _recovery_problem(solver_args):
    """Targets generated at fan_PR=4.2, hpc_PR=6.2, and an off-truth start."""
    truth = DesignInputs(fan_PR=4.2, hpc_PR=6.2)
    eng_truth = design(truth, **solver_args)
    jac_t = studio.jacobian(
        eng_truth, ['fan_PR'], ['OPR', 'TSFC'],
        points=['DESIGN', {'name': 'dry_2900', 'mode': 'dry', 'alt': 0.0, 'mach': 0.001, 'dts': 0.0, 'throttle': 2900.0}],
    )
    y_map = {label: float(val) for label, val in zip(jac_t.row_labels, jac_t.y)}
    od_cond = studio.TargetCondition(
        name='dry_2900', alt=0.0, mach=0.001, dts=0.0, mode='dry', throttle=2900.0,
    )
    targets = [
        _make_target(name='dsn_opr', output='OPR', value=y_map[('DESIGN', 'OPR')], sigma=0.1, units=None),
        _make_target(name='dsn_tsfc', output='TSFC', value=y_map[('DESIGN', 'TSFC')], sigma=0.005, units='lbm/h/lbf'),
        _make_target(name='od_opr', output='OPR', value=y_map[('dry_2900', 'OPR')], sigma=0.1, units=None, condition=od_cond),
    ]
    start = DesignInputs(fan_PR=3.9, hpc_PR=6.6)
    return targets, start


@pytest.mark.slow
def test_f404_two_var_analytic_recovery(solver_args):
    targets, start = _recovery_problem(solver_args)
    res = studio.calibrate(targets, ['fan_PR', 'hpc_PR'], base=start, gradient='analytic', **solver_args)
    assert res.converged
    np.testing.assert_allclose(res.x_final, [4.2, 6.2], rtol=1e-4)


# A full FD fit is several times slower; one LM step on one parameter is enough
# to show both Jacobians lead to the same place. DESIGN and OD run separately
# so they can use different xdist workers.
@pytest.mark.slow
@pytest.mark.parametrize('rows', [slice(0, 2), slice(2, 3)], ids=['design', 'od'])
def test_f404_fd_step_matches_analytic(rows, solver_args):
    targets, start = _recovery_problem(solver_args)
    targets = targets[rows]
    one_an = studio.calibrate(
        targets, ['fan_PR'], base=start, gradient='analytic', max_iter=1, **solver_args,
    )
    one_fd = studio.calibrate(
        targets, ['fan_PR'], base=start, gradient='fd', fd_step=1e-4, max_iter=1,
        **solver_args,
    )
    assert not np.allclose(one_an.x_final, one_an.x_initial)
    np.testing.assert_allclose(one_fd.x_final, one_an.x_final, rtol=1e-4)
    assert (one_an.n_design_solves + one_an.n_od_solves) < (one_fd.n_design_solves + one_fd.n_od_solves)


@pytest.mark.slow
def test_f404_targets_file_end_to_end(tmp_path, solver_args):
    # No LM steps: rejected idle trials cost minutes, and the loop itself is
    # covered by the other calibration tests.
    res = studio.calibrate(TARGETS_YAML, max_iter=0, **solver_args)
    assert isinstance(res.inputs, DesignInputs)
    assert len(res.residuals) == 9
    by_name = {r['target']: r for r in res.residuals.to_dicts()}
    assert by_name['sls_max_ab_fn']['enabled'] is False
    assert by_name['sls_mil_fn']['provenance'] == 'M-SPEC'
    assert by_name['idle_n1']['provenance'] == 'M-DIR'
    assert len(res.svd.singular_values) > 0
    assert all(r['converged'] for r in by_name.values() if r['enabled'])
    out_dir = studio.save_calibration(res, tmp_path / 'f404_cal')
    assert (out_dir / 'calibrated_design.yml').is_file()
    summary = yaml.safe_load((out_dir / 'summary.yml').read_text(encoding='utf-8'))
    assert summary['solver'] == solver_args['solver']
    assert (summary['gas_table_sha256'] is None) == (summary['solver'] == 'pycycle')


@pytest.mark.slow
def test_calibration_multi_topology_simple_turbojet():
    tj_spec = _make_turbojet_spec()
    truth = tj_spec.inputs_model(comp_PR=14.0)
    sess = studio.ProblemSession(truth, cycle=tj_spec, solver='pycycle')
    eng = sess.solve_engine(truth)
    opr_target = float(eng.prob.get_val('DESIGN.perf.OPR').item())
    targets = [
        _make_target(name='tj_opr', output='OPR', value=opr_target, sigma=0.1, units=None),
    ]
    res = studio.calibrate(
        targets,
        ['comp_PR'],
        base=tj_spec.inputs_model(comp_PR=12.5),
        cycle=tj_spec,
        gradient='analytic',
        solver='pycycle',
    )
    assert res.converged
    assert abs(res.x_final[0] - 14.0) < 1e-3
