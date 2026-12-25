"""Analytic Jacobian and sensitivity helpers for ``f404.studio`` and calibration (#48)."""
from collections.abc import Mapping
from dataclasses import dataclass
import math
import sys
import warnings

import numpy as np
from openmdao.utils.units import convert_units, valid_units

from f404.backend import PointResult, _check_field_names
from f404.deck import Deck
from f404.engine_model import _scalar
from f404.problems import F404CycleSpec, _zero_col
from f404.studio.session import (
    ProblemSession,
    _bind_derived,
    _check_derived,
    _od_point_label,
)
from f404.sweep_full_envelope import run_point
from f404.sweep_utils import F404_STUDIO_COLUMNS

_STRICT_BOUND_MARGIN = 1e-6


class TableKnotWarning(UserWarning):
    """A Rust derivative was taken on a table grid line, where the slope jumps.

    The result is exact for the table cells the solver used, but the two sides of
    the line give different derivatives and which side applies is unspecified.
    """


def _warn_table_knots(knots):
    """Warn once per table axis; ``knots`` maps axis -> ``(grid value, point label)``.

    Each call reports at the first frame outside ``f404.studio`` with its own registry.
    ``warnings.warn()`` would drop repeats of the same text from later calls.
    """
    frame = sys._getframe(1)
    while frame.f_back and frame.f_globals.get('__name__', '').startswith('f404.studio'):
        frame = frame.f_back
    registry = {}
    for name, (value, label) in knots.items():
        warnings.warn_explicit(
            f"derivatives at point {label!r} are one-sided: {name} is on the grid line {value:g}, "
            f"where the table slope changes",
            TableKnotWarning, frame.f_code.co_filename, frame.f_lineno,
            module=frame.f_globals.get('__name__', '<unknown>'), registry=registry,
        )


@dataclass(frozen=True)
class JacobianResult:
    """Stacked Jacobian returned by ``studio.jacobian()`` (reusable by ``#48``)."""

    J: np.ndarray
    y: np.ndarray
    x: np.ndarray
    converged: np.ndarray
    row_labels: tuple[tuple[str, str], ...]
    col_labels: tuple[str, ...]


def _resolve_input_value(engine, name):
    if name in engine.cycle.inputs_model.model_fields:
        return float(getattr(engine.inputs, name))
    if engine.schedules is not None and name in engine.cycle.schedules_model.model_fields:
        return float(getattr(engine.schedules, name))
    return _scalar(engine.prob.get_val(name))


def _field_bounds_from_model(model_cls, field_name):
    """Extract ``(lower, upper)`` from Pydantic field metadata on ``model_cls``."""
    info = model_cls.model_fields[field_name]
    lo = -math.inf
    hi = math.inf
    for meta in info.metadata:
        if getattr(meta, 'gt', None) is not None:
            val = float(meta.gt)
            lo = max(lo, val + _STRICT_BOUND_MARGIN * max(abs(val), 1.0))
        if getattr(meta, 'ge', None) is not None:
            lo = max(lo, float(meta.ge))
        if getattr(meta, 'lt', None) is not None:
            val = float(meta.lt)
            hi = min(hi, val - _STRICT_BOUND_MARGIN * max(abs(val), 1.0))
        if getattr(meta, 'le', None) is not None:
            hi = min(hi, float(meta.le))
    return lo, hi


def _field_model(cycle, name):
    """The inputs or schedules model that defines ``name``; ``None`` if neither does."""
    for model in (cycle.inputs_model, cycle.schedules_model):
        if model is not None and name in model.model_fields:
            return model
    return None


def _input_bounds(cycle, name):
    """``(lower, upper)`` of an inputs or schedules field; ``None`` if it is neither."""
    model = _field_model(cycle, name)
    return None if model is None else _field_bounds_from_model(model, name)


def _fd_scale(cycle, name):
    """Smallest magnitude an FD step is scaled by: the field's ``fd_scale``, or 1."""
    model = _field_model(cycle, name)
    extra = None if model is None else model.model_fields[name].json_schema_extra
    return extra.get('fd_scale', 1.0) if isinstance(extra, Mapping) else 1.0


def _resolve_output_spec(cycle, point_name, out_name, custom_outputs, target_units=None):
    """Resolve an output name or path to ``('callable', fn)`` or ``('path', (abs_path, read_units, default_units))``."""
    if target_units is not None and not valid_units(target_units):
        raise ValueError(f"invalid units {target_units!r} for output {out_name!r}")
    if out_name in custom_outputs:
        if target_units is not None:
            raise ValueError(
                f"units {target_units!r} cannot be specified for callable output {out_name!r}"
            )
        return ('callable', custom_outputs[out_name])
    cols = cycle.design_columns if point_name == 'DESIGN' else cycle.od_columns
    if isinstance(cycle, F404CycleSpec):
        cols = {**F404_STUDIO_COLUMNS, **cols}
    if out_name in cols:
        spec = cols[out_name]
        if callable(spec):
            if target_units is not None:
                raise ValueError(
                    f"units {target_units!r} cannot be specified for callable output {out_name!r}"
                )
            return ('callable', spec)
        rel_path, default_units = spec
        read_units = default_units if target_units is None else target_units
        return ('path', (f'{point_name}.{rel_path}', read_units, default_units))
    if '.' in out_name:
        if out_name.startswith('DESIGN.') or out_name.startswith(f'{point_name}.'):
            abs_path = out_name
        else:
            abs_path = f'{point_name}.{out_name}'
        return ('path', (abs_path, target_units, None))
    raise ValueError(f"unknown output {out_name!r} for point {point_name!r}")


def _read_output(prob, point_name, kind, spec):
    if kind == 'callable':
        return _scalar(spec(prob, point_name))
    path, read_units, _default_units = spec
    return _scalar(prob.get_val(path, units=read_units))


def _native_units(prob, abs_path, cache):
    """Look up an output's native OpenMDAO units, caching on ``cache``."""
    if abs_path in cache:
        return cache[abs_path]
    meta = prob.model.get_io_metadata(
        iotypes=('output',), metadata_keys=('units',), includes=(abs_path,),
    )
    units = None
    for key, info in meta.items():
        if key == abs_path or info.get('prom_name') == abs_path:
            units = info.get('units')
            break
    cache[abs_path] = units
    return units


def _derivative_unit_scale(prob, spec, units_cache):
    """Linear scale converting native-unit ``compute_totals()`` rows to ``read_units``."""
    abs_path, read_units, default_units = spec
    if read_units is None:
        return 1.0
    native = _native_units(prob, abs_path, units_cache)
    if native is None:
        native = default_units
    if native is None or native == read_units:
        return 1.0
    return float(convert_units(1.0, native, read_units) - convert_units(0.0, native, read_units))


def _guarded_elasticity(dydx, x, y):
    if not (math.isfinite(dydx) and math.isfinite(x) and math.isfinite(y)):
        return float('nan')
    if x == 0.0 or y == 0.0:
        return float('nan')
    return float(dydx * x / y)


def _pla_derivatives_wrt_targets(schedules, pla, inputs):
    """Derive ``(dTt4_cmd/dmil_Tt4, dTt7_cmd/dmax_Tt7)`` directly from ``resolve()``."""
    delta = 1.0
    base_cmd = schedules.resolve(pla, inputs)
    t4_cmd = schedules.resolve(pla, inputs.model_copy(update={'mil_Tt4': inputs.mil_Tt4 + delta}))
    t7_cmd = schedules.resolve(pla, inputs.model_copy(update={'max_Tt7': inputs.max_Tt7 + delta}))
    return (
        float((t4_cmd.Tt4_cmd - base_cmd.Tt4_cmd) / delta),
        float((t7_cmd.Tt7_cmd - base_cmd.Tt7_cmd) / delta),
    )


def _analytic_wrt_paths(cycle, point_spec, od_pt, in_name, inputs, schedules):
    """Return ``[(abs_path, scale), ...]`` contributing to total derivative wrt ``in_name``."""
    is_design = point_spec == 'DESIGN'
    is_f404 = isinstance(cycle, F404CycleSpec)

    if is_f404 and in_name == 'mil_Tt4':
        paths = [('DESIGN.balance.rhs:FAR_core', 1.0)]
        if not is_design:
            if 'pla' in point_spec and point_spec['pla'] is not None:
                dt4, _ = _pla_derivatives_wrt_targets(schedules, float(point_spec['pla']), inputs)
                if dt4 != 0.0:
                    paths.append((f'{od_pt}.balance.rhs:FAR_core', dt4))
            elif point_spec.get('mode') == 'wet':
                paths.append((f'{od_pt}.balance.rhs:FAR_core', 1.0))
        return paths

    if is_f404 and in_name == 'max_Tt7':
        if is_design:
            return []
        if 'pla' in point_spec and point_spec['pla'] is not None:
            _, dt7 = _pla_derivatives_wrt_targets(schedules, float(point_spec['pla']), inputs)
            return [(f'{od_pt}.aug_ctrl.Tt7_cmd', dt7)] if dt7 != 0.0 else []
        # At fixed-throttle OD points, throttle= holds Tt7_cmd directly;
        # changing DesignInputs.max_Tt7 does not move the solved point.
        return []

    if in_name in cycle.design_input_paths:
        path, _units = cycle.design_input_paths[in_name]
        return [(path, 1.0)]

    if '.' in in_name:
        return [(in_name, 1.0)]

    return None  # schedule field or unknown; caller uses central FD


def _fd_column(session, base_engine, in_name, output_items, point_spec, fd_step, *,
               custom_outputs=None, solve_counts=None, base_raw_overrides=None,
               param_bounds=None, y0=None):
    """Finite-difference column for one input at one point, reusing ``session``.

    Uses central differences in the interior and falls back to one-sided
    differences when ``x0 +/- h`` crosses ``param_bounds``. The step is
    ``fd_step * max(|x0|, fd_scale)``; a column is NaN if a perturbed solve fails.
    """
    cycle = base_engine.cycle
    in_fields = set(cycle.inputs_model.model_fields)
    sch_fields = (
        set(cycle.schedules_model.model_fields)
        if cycle.schedules_model is not None else set()
    )
    x0 = _resolve_input_value(base_engine, in_name)
    h = max(abs(x0), _fd_scale(cycle, in_name)) * fd_step
    base_raw = dict(base_raw_overrides) if base_raw_overrides else None

    def _eval_at(x_val):
        if in_name in in_fields:
            upd_in = base_engine.inputs.model_copy(update={in_name: x_val})
            upd_sch = base_engine.schedules
            raw = base_raw
        elif in_name in sch_fields:
            upd_in = base_engine.inputs
            upd_sch = base_engine.schedules.model_copy(update={in_name: x_val})
            raw = base_raw
        else:
            upd_in = base_engine.inputs
            upd_sch = base_engine.schedules
            raw = {**(base_raw or {}), in_name: x_val}

        if solve_counts is not None:
            solve_counts['design'] += 1
        eng = session.solve_engine(upd_in, upd_sch, raw_overrides=raw)
        if point_spec != 'DESIGN' and solve_counts is not None:
            solve_counts['od'] += 1
        res = eng.backend.evaluate_point(eng, point_spec, output_items, derived=custom_outputs)
        return res.y if res.converged else None

    lo, hi = param_bounds if param_bounds is not None else (-math.inf, math.inf)
    can_plus = x0 + h <= hi
    can_minus = x0 - h >= lo
    if can_plus and can_minus:
        y_plus = _eval_at(x0 + h)
        y_minus = _eval_at(x0 - h)
        if y_plus is None or y_minus is None:
            return np.full(len(output_items), np.nan, dtype=np.float64)
        return (y_plus - y_minus) / (2.0 * h)
    if can_plus:
        y_base = _eval_at(x0) if y0 is None else np.asarray(y0, dtype=np.float64)
        y_plus = _eval_at(x0 + h)
        if y_base is None or y_plus is None:
            return np.full(len(output_items), np.nan, dtype=np.float64)
        return (y_plus - y_base) / h
    if can_minus:
        y_base = _eval_at(x0) if y0 is None else np.asarray(y0, dtype=np.float64)
        y_minus = _eval_at(x0 - h)
        if y_base is None or y_minus is None:
            return np.full(len(output_items), np.nan, dtype=np.float64)
        return (y_base - y_minus) / h
    return np.full(len(output_items), np.nan, dtype=np.float64)


def _evaluate_pycycle_point(engine, pt_spec, output_items, inputs, derived) -> PointResult:
    """``PyCycleBackend.evaluate_point()``: ``run_point()`` plus ``compute_totals()``."""
    cycle = engine.cycle
    od_pt = engine.prob.model.od_pt
    custom = {name: _bind_derived(fn, cycle) for name, fn in derived.items()}
    n_out = len(output_items)
    pt_name = 'DESIGN' if pt_spec == 'DESIGN' else od_pt
    out_specs = [
        _resolve_output_spec(cycle, pt_name, o, custom, target_units=u)
        for o, u in output_items
    ]
    if pt_spec != 'DESIGN':
        row = run_point(engine, **{k: v for k, v in pt_spec.items() if k != 'name'})
        if not row.get('converged'):
            return PointResult(np.full(n_out, np.nan), converged=False, failure=row.get('failure'))
    prob = engine.prob
    y_pt = np.array(
        [_read_output(prob, pt_name, kind, spec) for kind, spec in out_specs],
        dtype=np.float64,
    )
    if inputs is None:
        return PointResult(y_pt)

    n_in = len(inputs)
    J_pt = np.zeros((n_out, n_in), dtype=np.float64)
    units_cache = {}
    # Schedule fields and callable outputs have no compute_totals() path: flag them for FD.
    of_paths = []
    opr_idx = []
    const_zero_idx = []
    fd_out_idx = []
    for i, ((out_name, _u), (kind, spec)) in enumerate(zip(output_items, out_specs)):
        if kind == 'path':
            of_paths.append(spec[0])
        elif out_name == 'OPR' and isinstance(cycle, F404CycleSpec):
            opr_idx.append(i)
            of_paths.extend([f'{pt_name}.fan.PR', f'{pt_name}.hpc.PR'])
        elif spec is _zero_col:
            const_zero_idx.append(i)
        else:
            fd_out_idx.append(i)
    of_paths = list(dict.fromkeys(of_paths))

    wrt_map = {}
    all_wrt_paths = []
    fd_in_idx = []
    for j, in_name in enumerate(inputs):
        paths = _analytic_wrt_paths(
            cycle, pt_spec, od_pt, in_name, engine.inputs, engine.schedules,
        )
        if paths is None:
            fd_in_idx.append(j)
        else:
            wrt_map[j] = paths
            for p, _scale in paths:
                if p not in all_wrt_paths:
                    all_wrt_paths.append(p)

    linear_solves = 0
    if of_paths and all_wrt_paths:
        linear_solves = 1
        totals = prob.compute_totals(of=of_paths, wrt=all_wrt_paths)
        row_scales = [
            _derivative_unit_scale(prob, spec, units_cache) if kind == 'path' else 1.0
            for kind, spec in out_specs
        ]
        for j, paths in wrt_map.items():
            for i, (kind, spec) in enumerate(out_specs):
                if kind == 'path':
                    val = 0.0
                    for wp, scale in paths:
                        val += scale * _scalar(totals[(spec[0], wp)])
                    J_pt[i, j] = val * row_scales[i]
                elif i in opr_idx:
                    fan_pr = _scalar(prob[f'{pt_name}.fan.PR'])
                    hpc_pr = _scalar(prob[f'{pt_name}.hpc.PR'])
                    val = 0.0
                    for wp, scale in paths:
                        dfan = _scalar(totals[(f'{pt_name}.fan.PR', wp)])
                        dhpc = _scalar(totals[(f'{pt_name}.hpc.PR', wp)])
                        val += scale * (hpc_pr * dfan + fan_pr * dhpc)
                    J_pt[i, j] = val

    needs_fd = np.zeros((n_out, n_in), dtype=bool)
    needs_fd[:, fd_in_idx] = True
    needs_fd[fd_out_idx, :] = True
    needs_fd[const_zero_idx, :] = False
    return PointResult(y_pt, J=J_pt, needs_fd=needs_fd, linear_solves=linear_solves)


def _evaluate_point(engine, inputs, output_items, pt_spec, *,
                    custom_outputs=None, fd_step=1e-4, fd_session=None,
                    compute_jacobian=True, gradient='analytic',
                    solve_counts=None, base_raw_overrides=None, param_bounds=None,
                    knots=None):
    """Evaluate outputs (and optionally total derivatives) at one DESIGN or OD point.

    The engine's backend supplies the values and analytic derivatives. Entries it
    cannot differentiate, or all of them with ``gradient='fd'``, come from
    finite differences on ``fd_session``.

    Parameters
    ----------
    output_items : sequence of ``(out_name, target_units)``
        Outputs to evaluate at ``pt_spec``.
    gradient : ``'analytic'`` or ``'fd'``
        Derivative mode when ``compute_jacobian=True``.
    knots : dict, optional
        Collects ``{table axis: (grid value, point label)}`` for ``TableKnotWarning``.

    Returns
    -------
    tuple
        ``(y_pt, J_pt, ok, failure_msg, fd_session)`` where ``J_pt`` is
        ``None`` when ``compute_jacobian=False``.
    """
    if gradient not in ('analytic', 'fd'):
        raise ValueError(f"gradient must be 'analytic' or 'fd', got {gradient!r}")
    if pt_spec != 'DESIGN':
        if not isinstance(pt_spec, Mapping):
            raise TypeError(f"point must be 'DESIGN' or a mapping, got {pt_spec!r}")
        if solve_counts is not None:
            solve_counts['od'] += 1

    analytic = compute_jacobian and gradient == 'analytic'
    res = engine.backend.evaluate_point(
        engine, pt_spec, output_items, inputs if analytic else None, derived=custom_outputs,
    )
    shape = (len(output_items), len(inputs))
    if not res.converged:
        J_nan = np.full(shape, np.nan, dtype=np.float64) if compute_jacobian else None
        return res.y, J_nan, False, res.failure, fd_session
    if not compute_jacobian:
        return res.y, None, True, None, fd_session

    if analytic:
        J_pt, needs_fd = res.J, res.needs_fd
        if solve_counts is not None:
            solve_counts['linear'] += res.linear_solves
        if knots is not None:
            label = 'DESIGN' if pt_spec == 'DESIGN' else _od_point_label(pt_spec, 0)
            for name, value in res.knots.items():
                knots.setdefault(name, (value, label))
    else:
        J_pt, needs_fd = np.zeros(shape, dtype=np.float64), np.ones(shape, dtype=bool)

    if needs_fd.any() and fd_session is None:
        fd_session = ProblemSession(
            engine.inputs, schedules=engine.schedules, cycle=engine.cycle, _backend=engine.backend,
        )
    for j in np.flatnonzero(needs_fd.any(axis=0)):
        rows = np.flatnonzero(needs_fd[:, j])
        J_pt[rows, j] = _fd_column(
            fd_session, engine, inputs[j], [output_items[i] for i in rows], pt_spec, fd_step,
            custom_outputs=custom_outputs, solve_counts=solve_counts,
            base_raw_overrides=base_raw_overrides,
            param_bounds=None if param_bounds is None else param_bounds[j], y0=res.y[rows],
        )
    return res.y, J_pt, True, None, fd_session


def jacobian(engine, inputs, outputs, points=('DESIGN',), *,
             derived=None, fd_step=1e-4) -> JacobianResult:
    """Compute stacked total derivatives ``dy/dx`` across DESIGN and OD points.

    Uses the backend that sized ``engine``. On pyCycle, analytic paths come from
    OpenMDAO ``compute_totals()`` (including F404's coupled ``mil_Tt4`` at wet OD,
    ``max_Tt7``, and the ``OPR`` product rule), and ``PlaSchedule`` fields from
    finite differences. On Rust, every named output is differentiated exactly with
    respect to every ``DesignInputs`` and ``PlaSchedule`` field, and a point on a
    table grid line emits ``TableKnotWarning``. Custom derived callables use
    central differences on both, one-sided at a field's bound (such as ``HPX = 0``).

    Non-converged OD points produce ``converged=False`` and ``NaN`` rows so
    calibration loops (#48) never ingest poisoned gradients. A finite-difference
    entry is also ``NaN``, with ``converged=True``, if only a perturbed solve failed.
    """
    inputs = list(inputs)
    outputs = list(outputs)
    output_items = [(o, None) for o in outputs]
    custom = dict(derived or {})
    points = list(points)
    _check_derived(custom, engine.backend.name)
    if engine.backend.name == 'rust':
        _check_field_names(engine.cycle, inputs)

    param_bounds = [_input_bounds(engine.cycle, name) for name in inputs]
    x_vec = np.array([_resolve_input_value(engine, name) for name in inputs], dtype=np.float64)
    row_labels = []
    y_rows = []
    J_rows = []
    conv_flags = []

    fd_session = None
    knots = {}
    for idx, pt_spec in enumerate(points):
        if pt_spec == 'DESIGN':
            pt_label = 'DESIGN'
        elif isinstance(pt_spec, Mapping):
            pt_label = _od_point_label(pt_spec, idx)
        else:
            raise TypeError(f"point must be 'DESIGN' or a mapping, got {pt_spec!r}")

        y_pt, J_pt, ok, _failure, fd_session = _evaluate_point(
            engine, inputs, output_items, pt_spec,
            custom_outputs=custom, fd_step=fd_step, fd_session=fd_session,
            compute_jacobian=True, gradient='analytic',
            param_bounds=param_bounds, knots=knots,
        )
        for o in outputs:
            row_labels.append((pt_label, o))
            conv_flags.append(ok)
        y_rows.extend(y_pt.tolist())
        J_rows.append(J_pt)

    _warn_table_knots(knots)
    J_mat = np.vstack(J_rows) if J_rows else np.zeros((0, len(inputs)), dtype=np.float64)
    return JacobianResult(
        J=J_mat,
        y=np.array(y_rows, dtype=np.float64),
        x=x_vec,
        converged=np.array(conv_flags, dtype=bool),
        row_labels=tuple(row_labels),
        col_labels=tuple(inputs),
    )


def sensitivities(engine, inputs, outputs, points=('DESIGN',), *,
                  derived=None, fd_step=1e-4) -> Deck:
    """Return a tidy ``Deck`` of ``dydx`` and guarded normalized elasticity."""
    res = jacobian(engine, inputs, outputs, points, derived=derived, fd_step=fd_step)
    rows = []
    for i, (pt_label, out_name) in enumerate(res.row_labels):
        y_val = float(res.y[i])
        ok = bool(res.converged[i])
        for j, in_name in enumerate(res.col_labels):
            x_val = float(res.x[j])
            dydx = float(res.J[i, j])
            rows.append({
                'point': pt_label,
                'input': in_name,
                'output': out_name,
                'converged': ok,
                'value_x': x_val,
                'value_y': y_val,
                'dydx': dydx,
                'elasticity': _guarded_elasticity(dydx, x_val, y_val),
            })
    cols = ['point', 'input', 'output', 'converged', 'value_x', 'value_y', 'dydx', 'elasticity']
    return Deck.from_rows(
        rows,
        columns=cols,
        float_columns={'value_x', 'value_y', 'dydx', 'elasticity'},
    )
