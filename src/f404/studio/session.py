"""Reusable single-``Problem`` session with full DESIGN + OD state snapshots.

Supports bit-for-bit worker parity in ``DesignStudy`` (#46) and fast
history-free re-solves for calibration (#48) by snapshotting and restoring both
``DESIGN`` and ``OD`` output vectors, every ``PsResid._ps_guess_cache``, and
any raw OpenMDAO-path override touched during the session.
"""
import numpy as np
import openmdao.api as om
from pycycle.thermo.static_ps_resid import PsResid

from f404.cycle_spec import CycleSpec, extract_columns
from f404.problems import (
    F404_CYCLE,
    DesignConvergenceError,
    InfeasibleDesignError,
    _apply_raw_overrides,
    _build_problem,
    _solve_configured_problem,
    _validate_cycle_args,
)
from f404.sweep_full_envelope import run_point
from f404.sweep_utils import DIAGNOSTIC_COLUMNS, FAILURE_COLUMN, solver_diagnostics


def _subsystem_outputs(prob, name):
    return prob.model._get_subsystem(name)._outputs.asarray()


def _subsystem_ps_resids(prob, name):
    return list(prob.model._get_subsystem(name).system_iter(recurse=True, typ=PsResid))


def _capture_design_diagnostics(prob, design_bounds):
    """Capture Newton iterations, residual norm, and bound saturation on DESIGN."""
    diag = solver_diagnostics(prob, 'DESIGN', design_bounds)
    diag['bridge_failed'] = False
    return diag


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
    and OD output vectors, all ``PsResid._ps_guess_cache`` attributes, and any
    previously overridden raw OpenMDAO paths before re-solving, keeping every
    case bit-for-bit independent of call history.
    """

    def __init__(self, base_inputs=None, *, schedules=None, cycle: CycleSpec = F404_CYCLE):
        validated_inputs, validated_schedules = _validate_cycle_args(
            cycle, base_inputs, schedules,
        )
        self.cycle = cycle
        self.base_inputs = validated_inputs
        self.base_schedules = validated_schedules

        self._base_design_bounds = cycle.design_bounds(self.base_inputs)
        self._base_od_bounds = cycle.od_bounds(self.base_inputs)

        prob, od = _build_problem(
            cycle, self.base_inputs, self._base_design_bounds, self._base_od_bounds,
        )
        self.prob = prob
        self.od_pt = od
        self._base_od_maxiter = (
            prob.model._get_subsystem(self.od_pt).nonlinear_solver.options['maxiter']
        )
        # Snapshot DESIGN and OD right after the initial dry-mil solve, before
        # prepare_anchor() moves OD to wet max AB. Restoring wet max-AB thermo
        # states into a dry-mil re-solve (Tt7_cmd = 0) can stall OD.burner.out_stat.
        def _capture_base(p, od_name):
            self._design_snap = _subsystem_outputs(p, 'DESIGN').copy()
            self._od_snap = _subsystem_outputs(p, od_name).copy()
            self._design_ps_snap = tuple(
                np.copy(c._ps_guess_cache) for c in _subsystem_ps_resids(p, 'DESIGN')
            )
            self._od_ps_snap = tuple(
                np.copy(c._ps_guess_cache) for c in _subsystem_ps_resids(p, od_name)
            )

        _solve_configured_problem(
            prob, od, cycle, self.base_inputs, self.base_schedules,
            self._base_design_bounds, self._base_od_bounds,
            on_mil=_capture_base,
        )
        # Base values of any raw OpenMDAO paths modified on self.prob, restored
        # on every restore_base() so overrides never leak into later cases.
        self._raw_base_values = {}

    def restore_base(self):
        """Restore DESIGN/OD output vectors, ``PsResid`` caches, and raw overrides."""
        _subsystem_outputs(self.prob, 'DESIGN')[:] = self._design_snap
        _subsystem_outputs(self.prob, self.od_pt)[:] = self._od_snap
        for comp, cache in zip(_subsystem_ps_resids(self.prob, 'DESIGN'), self._design_ps_snap):
            comp._ps_guess_cache = np.copy(cache)
        for comp, cache in zip(_subsystem_ps_resids(self.prob, self.od_pt), self._od_ps_snap):
            comp._ps_guess_cache = np.copy(cache)
        for path, val in self._raw_base_values.items():
            self.prob.set_val(path, np.copy(val))
        od_newton = self.prob.model._get_subsystem(self.od_pt).nonlinear_solver
        od_newton.options['maxiter'] = self._base_od_maxiter
        ls = od_newton.linesearch
        if ls is not None and 'maxiter' in ls.options:
            ls.options['maxiter'] = 0

    def _try_solve_engine(self, inputs, schedules=None, *, raw_overrides=None,
                          capture_diagnostics=False):
        """Return ``(engine, None, None)`` on success or ``(None, exc, diag)`` on failure."""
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
            if raw_overrides:
                for path in raw_overrides:
                    if path not in self._raw_base_values:
                        self._raw_base_values[path] = np.copy(prob.get_val(path))
                _apply_raw_overrides(prob, raw_overrides)
        else:
            prob, od = _build_problem(
                cycle, validated_inputs, design_bounds, od_bounds,
                raw_overrides=raw_overrides,
            )

        try:
            engine = _solve_configured_problem(
                prob, od, cycle, validated_inputs, validated_schedules,
                design_bounds, od_bounds,
            )
        except (InfeasibleDesignError, DesignConvergenceError, om.AnalysisError, RuntimeError) as exc:
            diag = _capture_design_diagnostics(prob, design_bounds) if capture_diagnostics else None
            return None, exc, diag
        return engine, None, None

    def solve_engine(self, inputs, schedules=None, *, raw_overrides=None):
        """Size and anchor an ``Engine`` for ``inputs`` without cross-case history."""
        engine, exc, _diag = self._try_solve_engine(
            inputs, schedules, raw_overrides=raw_overrides,
        )
        if exc is not None:
            raise exc
        return engine

    def solve_case(self, case_id, inputs, schedules, input_row, *,
                   raw_overrides=None, od_points=(), derived=None, diagnostics=False):
        """Solve one study case (DESIGN plus optional OD points) and return row dicts."""
        derived = derived or {}
        cycle = self.cycle
        base_fields = {'case': case_id, **input_row}

        engine, exc, diag = self._try_solve_engine(
            inputs, schedules, raw_overrides=raw_overrides,
            capture_diagnostics=diagnostics,
        )
        if exc is not None:
            row = {
                **base_fields,
                'point': 'DESIGN',
                'mode': 'design',
                'converged': False,
                FAILURE_COLUMN: f"{type(exc).__name__}: {exc}",
            }
            if diagnostics:
                row.update(diag)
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
            except ValueError as err:
                row = {
                    **base_fields,
                    'point': pt_label,
                    'mode': spec.get('mode') or ('pla' if 'pla' in spec else 'dry'),
                    'converged': False,
                    FAILURE_COLUMN: f"{type(err).__name__}: {err}",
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
