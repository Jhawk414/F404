"""Reusable single-``Problem`` session with full DESIGN + OD state snapshots.

Supports bit-for-bit worker parity in ``DesignStudy`` (#46) and fast
history-free re-solves for calibration (#48) by snapshotting and restoring both
``DESIGN`` and ``OD`` output vectors and any raw OpenMDAO-path override touched
during the session. ``solver='rust'`` keeps no solver state between cases, so its
session only holds the loaded tables.
"""
import inspect
from types import MappingProxyType

import numpy as np

from f404._constants import _pycycle_analysis_errors
from f404.backend import PYCYCLE_HINT, _check_field_names, _off_table_token, get_backend
from f404.cycle_spec import CycleSpec, extract_columns
from f404.problems import (
    F404_CYCLE,
    DesignConvergenceError,
    F404CycleSpec,
    InfeasibleDesignError,
    _apply_raw_overrides,
    _build_problem,
    _solve_configured_problem,
    _validate_cycle_args,
)
from f404.sweep_full_envelope import run_point
from f404.sweep_utils import (
    DIAGNOSTIC_COLUMNS,
    F404_STUDIO_COLUMNS,
    FAILURE_COLUMN,
    solver_diagnostics,
)


def _subsystem_outputs(prob, name):
    return prob.model._get_subsystem(name)._outputs.asarray()


def _capture_design_diagnostics(prob, design_bounds):
    """Capture Newton iterations, residual norm, and bound saturation on DESIGN."""
    diag = solver_diagnostics(prob, 'DESIGN', design_bounds)
    diag['bridge_failed'] = False
    return diag


def _accepts(fn, n_args):
    """Whether ``fn`` can be called with ``n_args`` positional arguments; ``None`` if unknown."""
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):   # some builtins expose no signature
        return None
    try:
        signature.bind(*[None] * n_args)
    except TypeError:
        return False
    return True


def _check_derived(derived, solver):
    """Reject ``derived`` functions that ``solver`` cannot call, before any solve."""
    for name, fn in derived.items():
        if solver == 'rust' and _accepts(fn, 1) is False:
            raise TypeError(
                f"derived[{name!r}] must take one positional argument with solver='rust': a "
                f"read-only mapping of named outputs. For (prob, pt), {PYCYCLE_HINT}."
            )


def _bind_derived(fn, cycle):
    """Return ``fn`` as a ``(prob, pt)`` callable for the pyCycle backend (ADR-0017 §4)."""
    if _accepts(fn, 2) is not False:
        return fn

    def call(prob, pt):
        cols = cycle.design_columns if pt == 'DESIGN' else cycle.od_columns
        if isinstance(cycle, F404CycleSpec):
            cols = {**cols, **F404_STUDIO_COLUMNS}
        return fn(MappingProxyType(extract_columns(prob, pt, cols)))

    return call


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
    ``BalanceComp`` bounds stay exact. Otherwise it restores the pristine
    post-``final_setup()`` DESIGN and OD output vectors and any previously
    overridden raw OpenMDAO paths before re-solving, keeping every case bit-for-bit identical
    to a fresh ``design()`` call while skipping ``prob.setup()``.

    ``solver``, ``data_dir`` and ``gas_table`` select the backend, as in
    ``design()``. With ``solver='rust'`` the session loads the tables once and
    sizes each case from fixed guesses; it has no ``prob``.
    """

    def __init__(self, base_inputs=None, *, schedules=None, cycle: CycleSpec = F404_CYCLE,
                 solver='rust', data_dir=None, gas_table=None, _backend=None):
        self.backend = _backend or get_backend(solver, data_dir=data_dir, gas_table=gas_table)
        validated_inputs, validated_schedules = _validate_cycle_args(
            cycle, base_inputs, schedules,
        )
        self.cycle = cycle
        self.base_inputs = validated_inputs
        self.base_schedules = validated_schedules
        if self.backend.name == 'rust':
            return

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
        # Snapshot DESIGN and OD right after prob.final_setup(), before any
        # solve. Restoring solved thermo outputs alongside cold-start balance
        # guesses from apply_design_inputs() leaves DESIGN in a hybrid state
        # that can diverge on iteration 1; a post-final_setup() snapshot matches
        # a fresh design() call bit-for-bit while skipping prob.setup().
        prob.final_setup()
        self._design_snap = _subsystem_outputs(prob, 'DESIGN').copy()
        self._od_snap = _subsystem_outputs(prob, od).copy()
        # Base values of any raw OpenMDAO paths modified on self.prob, restored
        # on every restore_base() so overrides never leak into later cases.
        self._raw_base_values = {}

    def restore_base(self):
        """Restore DESIGN/OD output vectors and raw overrides."""
        _subsystem_outputs(self.prob, 'DESIGN')[:] = self._design_snap
        _subsystem_outputs(self.prob, self.od_pt)[:] = self._od_snap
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

        if self.backend.name == 'rust':
            _check_field_names(cycle, raw_overrides or ())
            try:
                engine = self.backend.design(
                    validated_inputs, schedules=validated_schedules, cycle=cycle,
                )
            except (InfeasibleDesignError, DesignConvergenceError) as exc:
                return None, exc, {
                    'newton_iters': getattr(exc, 'iterations', None),
                    'final_residual': float(getattr(exc, 'residual', np.nan)),
                    'bound_clipped': ','.join(getattr(exc, 'saturated', ())) or None,
                    'bridge_failed': False,
                }
            return engine, None, None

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
        except (InfeasibleDesignError, DesignConvergenceError, RuntimeError, *_pycycle_analysis_errors()) as exc:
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

    def _design_row(self, engine, diagnostics):
        """Output columns of a converged DESIGN point."""
        cycle = self.cycle
        if self.backend.name == 'rust':
            row = self.backend.design_values(engine, tuple(cycle.design_columns))
            row['off_table'] = _off_table_token(engine.anchor['design_off_map'])
            if diagnostics:
                row.update(engine.anchor['design_diagnostics'], bound_clipped=None, bridge_failed=False)
            return row
        row = extract_columns(engine.prob, 'DESIGN', cycle.design_columns)
        if diagnostics:
            row.update(_capture_design_diagnostics(engine.prob, cycle.design_bounds(engine.inputs)))
        return row

    def _derived_values(self, engine, point, derived):
        """``derived`` outputs at ``point``, which the engine has just solved."""
        if not derived:
            return {}
        if self.backend.name == 'rust':
            res = self.backend.evaluate_point(engine, point, [(n, None) for n in derived], derived=derived)
            return dict(zip(derived, res.y.tolist()))
        pt = 'DESIGN' if point == 'DESIGN' else engine.prob.model.od_pt
        return {n: float(_bind_derived(fn, self.cycle)(engine.prob, pt)) for n, fn in derived.items()}

    def solve_case(self, case_id, inputs, schedules, input_row, *,
                   raw_overrides=None, od_points=(), derived=None, diagnostics=False):
        """Solve one study case (DESIGN plus optional OD points) and return row dicts."""
        derived = derived or {}
        _check_derived(derived, self.backend.name)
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
        dsn_row.update(self._design_row(engine, diagnostics))
        dsn_row.update(self._derived_values(engine, 'DESIGN', derived))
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
                row.update(self._derived_values(engine, spec, derived))
            rows.append(row)
        return rows
