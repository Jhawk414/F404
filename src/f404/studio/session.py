"""Reusable single-``Problem`` session with full DESIGN + OD state snapshots.

Supports bit-for-bit worker parity in ``DesignStudy`` (#46) and fast
history-free re-solves for calibration (#48) by snapshotting and restoring both
``DESIGN`` and ``OD`` output vectors alongside every ``PsResid._ps_guess_cache``.
"""
from collections.abc import Mapping
from types import MappingProxyType

import numpy as np
import openmdao.api as om
from pycycle.thermo.static_ps_resid import PsResid

from f404.cycle_spec import CycleSpec, extract_columns, validate_cycle_spec
from f404.engine_model import saturated_balances
from f404.problems import (
    F404_CYCLE,
    DesignConvergenceError,
    Engine,
    InfeasibleDesignError,
    _check_design_feasibility,
    _od_outputs,
    _ps_resids,
)
from f404.sweep_full_envelope import run_point
from f404.sweep_utils import DIAGNOSTIC_COLUMNS, FAILURE_COLUMN


def _subsystem_outputs(prob, name):
    return prob.model._get_subsystem(name)._outputs.asarray()


def _subsystem_ps_resids(prob, name):
    return list(prob.model._get_subsystem(name).system_iter(recurse=True, typ=PsResid))


def _apply_raw_overrides(prob, raw_overrides):
    if not raw_overrides:
        return
    for path, value in raw_overrides.items():
        if isinstance(value, tuple) and len(value) == 2:
            val, units = value
            prob.set_val(path, val, units=units)
        else:
            prob.set_val(path, value)


def _capture_design_diagnostics(prob, design_bounds):
    """Capture Newton iterations, residual norm, and bound saturation on DESIGN."""
    newton_iters = None
    final_residual = float('nan')
    try:
        dsn = prob.model._get_subsystem('DESIGN')
        newton = dsn.nonlinear_solver
        iters = getattr(newton, '_iter_count', None)
        newton_iters = None if iters is None else int(iters)
        if hasattr(dsn, '_residuals'):
            final_residual = float(dsn._residuals.get_norm())
    except Exception:
        pass
    try:
        hits = saturated_balances(prob, 'DESIGN', design_bounds)
        bound_clipped = ','.join(f'balance.{h[0]}' for h in hits) or None
    except Exception:
        bound_clipped = None
    return {
        'newton_iters': newton_iters,
        'final_residual': final_residual,
        'bound_clipped': bound_clipped,
        'bridge_failed': False,
    }


def _od_point_label(spec, idx):
    if spec.get('name'):
        return str(spec['name'])
    mode = spec.get('mode')
    alt = spec['alt']
    mach = spec['mach']
    dts = spec['dts']
    if 'pla' in spec and spec['pla'] is not None:
        return f"pla:{spec['pla']:g}@{alt:g}ft/M{mach:g}/dTs{dts:+g}"
    return f"{mode}:{spec['throttle']:g}@{alt:g}ft/M{mach:g}/dTs{dts:+g}"


class ProblemSession:
    """Caches one solved ``om.Problem`` and resets both DESIGN and OD before each case.

    When a case changes balance bounds (for example ``fn_target`` scaling
    ``W`` bounds on F404), ``solve_engine()`` builds a fresh ``om.Problem`` so
    ``BalanceComp`` bounds stay exact. Otherwise it restores the base DESIGN
    and OD output vectors and all ``PsResid._ps_guess_cache`` attributes before
    re-solving, avoiding ``prob.setup()`` overhead while keeping every case
    bit-for-bit independent of call history.
    """

    def __init__(self, base_inputs=None, *, schedules=None, cycle: CycleSpec = F404_CYCLE):
        validate_cycle_spec(cycle)
        self.cycle = cycle
        raw_inputs = cycle.inputs_model() if base_inputs is None else base_inputs
        self.base_inputs = cycle.inputs_model.model_validate(raw_inputs)
        if cycle.schedules_model is None:
            if schedules is not None:
                raise ValueError(f"cycle {cycle.name!r} does not accept schedules")
            self.base_schedules = None
        else:
            raw_sched = cycle.schedules_model() if schedules is None else schedules
            self.base_schedules = cycle.schedules_model.model_validate(raw_sched)

        self._base_design_bounds = cycle.design_bounds(self.base_inputs)
        self._base_od_bounds = cycle.od_bounds(self.base_inputs)

        prob = om.Problem(reports=False)
        prob.model = mp = cycle.build_model(
            self.base_inputs, self._base_design_bounds, self._base_od_bounds,
        )
        prob.setup()
        self.prob = prob
        self.od_pt = mp.od_pt
        self._base_od_maxiter = (
            prob.model._get_subsystem(self.od_pt).nonlinear_solver.options['maxiter']
        )

        cycle.apply_design_inputs(prob, self.base_inputs, self._base_design_bounds)
        cycle.apply_od_inputs(prob, self.od_pt, self.base_inputs, self._base_od_bounds)
        prob.set_solver_print(level=-1)
        prob.run_model()
        _check_design_feasibility(prob, self.base_inputs, design_bounds=self._base_design_bounds)
        cycle.prepare_anchor(prob, self.od_pt, self.base_inputs, verbose=False)

        self._design_snap = _subsystem_outputs(prob, 'DESIGN').copy()
        self._od_snap = _subsystem_outputs(prob, self.od_pt).copy()
        self._design_ps_snap = tuple(
            np.copy(c._ps_guess_cache) for c in _subsystem_ps_resids(prob, 'DESIGN')
        )
        self._od_ps_snap = tuple(
            np.copy(c._ps_guess_cache) for c in _subsystem_ps_resids(prob, self.od_pt)
        )

    def restore_base(self):
        """Restore DESIGN and OD output vectors and all ``PsResid`` caches."""
        _subsystem_outputs(self.prob, 'DESIGN')[:] = self._design_snap
        _subsystem_outputs(self.prob, self.od_pt)[:] = self._od_snap
        for comp, cache in zip(_subsystem_ps_resids(self.prob, 'DESIGN'), self._design_ps_snap):
            comp._ps_guess_cache = np.copy(cache)
        for comp, cache in zip(_subsystem_ps_resids(self.prob, self.od_pt), self._od_ps_snap):
            comp._ps_guess_cache = np.copy(cache)
        od_newton = self.prob.model._get_subsystem(self.od_pt).nonlinear_solver
        od_newton.options['maxiter'] = self._base_od_maxiter
        ls = od_newton.linesearch
        if ls is not None and 'maxiter' in ls.options:
            ls.options['maxiter'] = 0

    def solve_engine(self, inputs, schedules=None, *, raw_overrides=None):
        """Size and anchor an ``Engine`` for ``inputs`` without cross-case history."""
        cycle = self.cycle
        validated_inputs = cycle.inputs_model.model_validate(inputs)
        if cycle.schedules_model is None:
            validated_schedules = None
        else:
            raw_sched = self.base_schedules if schedules is None else schedules
            validated_schedules = cycle.schedules_model.model_validate(raw_sched)

        design_bounds = cycle.design_bounds(validated_inputs)
        od_bounds = cycle.od_bounds(validated_inputs)

        if design_bounds == self._base_design_bounds and od_bounds == self._base_od_bounds:
            prob = self.prob
            od = self.od_pt
            self.restore_base()
            cycle.apply_design_inputs(prob, validated_inputs, design_bounds)
            cycle.apply_od_inputs(prob, od, validated_inputs, od_bounds)
            _apply_raw_overrides(prob, raw_overrides)
        else:
            prob = om.Problem(reports=False)
            prob.model = mp = cycle.build_model(validated_inputs, design_bounds, od_bounds)
            prob.setup()
            od = mp.od_pt
            cycle.apply_design_inputs(prob, validated_inputs, design_bounds)
            cycle.apply_od_inputs(prob, od, validated_inputs, od_bounds)
            _apply_raw_overrides(prob, raw_overrides)
            prob.set_solver_print(level=-1)

        try:
            prob.run_model()
        except (om.AnalysisError, RuntimeError) as exc:
            _check_design_feasibility(prob, validated_inputs, cause=exc, design_bounds=design_bounds)
            raise
        _check_design_feasibility(prob, validated_inputs, design_bounds=design_bounds)
        cycle.prepare_anchor(prob, od, validated_inputs, verbose=False)

        return Engine(
            prob,
            validated_inputs,
            _od_outputs(prob).copy(),
            tuple(np.copy(c._ps_guess_cache) for c in _ps_resids(prob)),
            validated_schedules,
            MappingProxyType(dict(od_bounds)),
            cycle.od_unchecked_lower,
            cycle,
        )

    def solve_case(self, case_id, inputs, schedules, input_row, *,
                   raw_overrides=None, od_points=(), derived=None, diagnostics=False):
        """Solve one study case (DESIGN plus optional OD points) and return row dicts."""
        derived = derived or {}
        cycle = self.cycle
        base_fields = {'case': case_id, **input_row}

        try:
            engine = self.solve_engine(inputs, schedules, raw_overrides=raw_overrides)
        except (InfeasibleDesignError, DesignConvergenceError, om.AnalysisError, RuntimeError) as exc:
            row = {
                **base_fields,
                'point': 'DESIGN',
                'mode': 'design',
                'converged': False,
                FAILURE_COLUMN: f"{type(exc).__name__}: {exc}",
            }
            if diagnostics:
                row.update(_capture_design_diagnostics(
                    self.prob, cycle.design_bounds(inputs),
                ))
            return [row]

        dsn_row = {
            **base_fields,
            'point': 'DESIGN',
            'mode': 'design',
            'converged': True,
            FAILURE_COLUMN: None,
        }
        dsn_row.update(extract_columns(engine.prob, 'DESIGN', cycle.design_columns))
        for name, fn in derived.items():
            dsn_row[name] = float(fn(engine.prob, 'DESIGN'))
        if diagnostics:
            dsn_row.update(_capture_design_diagnostics(
                engine.prob, cycle.design_bounds(engine.inputs),
            ))
        rows = [dsn_row]

        for idx, spec in enumerate(od_points):
            pt_label = _od_point_label(spec, idx)
            rp_kw = {k: v for k, v in spec.items() if k != 'name'}
            try:
                od_raw = run_point(engine, diagnostics=diagnostics, **rp_kw)
            except ValueError as exc:
                row = {
                    **base_fields,
                    'point': pt_label,
                    'mode': spec.get('mode') or ('pla' if 'pla' in spec else 'dry'),
                    'converged': False,
                    FAILURE_COLUMN: f"{type(exc).__name__}: {exc}",
                }
                if diagnostics:
                    row.update({c: (False if c == 'bridge_failed' else None)
                                for c in DIAGNOSTIC_COLUMNS})
                    row['final_residual'] = float('nan')
                rows.append(row)
                continue

            row = {**base_fields, 'point': pt_label, **od_raw}
            if od_raw.get('converged'):
                od_pt = engine.prob.model.od_pt
                for name, fn in derived.items():
                    row[name] = float(fn(engine.prob, od_pt))
            rows.append(row)
        return rows
