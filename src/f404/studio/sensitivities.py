"""Analytic Jacobian and sensitivity helpers for ``f404.studio`` and calibration (#48)."""
from collections.abc import Mapping
from dataclasses import dataclass
import math

import numpy as np

from f404.deck import Deck
from f404.engine_model import _scalar
from f404.problems import F404CycleSpec
from f404.studio.session import ProblemSession, _od_point_label
from f404.sweep_full_envelope import run_point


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


def _resolve_output_spec(cycle, point_name, out_name, custom_outputs):
    if out_name in custom_outputs:
        return ('callable', custom_outputs[out_name])
    cols = cycle.design_columns if point_name == 'DESIGN' else cycle.od_columns
    if out_name in cols:
        spec = cols[out_name]
        if callable(spec):
            return ('callable', spec)
        rel_path, units = spec
        return ('path', (f'{point_name}.{rel_path}', units))
    if '.' in out_name:
        return ('path', (out_name, None))
    raise ValueError(f"unknown output {out_name!r} for point {point_name!r}")


def _read_output(prob, point_name, kind, spec):
    if kind == 'callable':
        return _scalar(spec(prob, point_name))
    path, units = spec
    return _scalar(prob.get_val(path, units=units))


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


def _fd_column(session, base_engine, in_name, output_specs, point_spec, fd_step):
    """Central finite-difference column for one input at one point, reusing ``session``."""
    cycle = base_engine.cycle
    in_fields = set(cycle.inputs_model.model_fields)
    sch_fields = (
        set(cycle.schedules_model.model_fields)
        if cycle.schedules_model is not None else set()
    )
    x0 = _resolve_input_value(base_engine, in_name)
    h = max(abs(x0), 1.0) * fd_step

    def _eval_at(x_val):
        if in_name in in_fields:
            upd_in = base_engine.inputs.model_copy(update={in_name: x_val})
            upd_sch = base_engine.schedules
            raw = None
        elif in_name in sch_fields:
            upd_in = base_engine.inputs
            upd_sch = base_engine.schedules.model_copy(update={in_name: x_val})
            raw = None
        else:
            upd_in = base_engine.inputs
            upd_sch = base_engine.schedules
            raw = {in_name: x_val}

        eng = session.solve_engine(upd_in, upd_sch, raw_overrides=raw)
        if point_spec == 'DESIGN':
            pt_name = 'DESIGN'
        else:
            rp_kw = {k: v for k, v in point_spec.items() if k != 'name'}
            row = run_point(eng, **rp_kw)
            if not row.get('converged'):
                return None
            pt_name = eng.prob.model.od_pt
        return np.array(
            [_read_output(eng.prob, pt_name, kind, spec) for kind, spec in output_specs],
            dtype=np.float64,
        )

    y_plus = _eval_at(x0 + h)
    y_minus = _eval_at(x0 - h)
    if y_plus is None or y_minus is None:
        return np.full(len(output_specs), np.nan, dtype=np.float64)
    return (y_plus - y_minus) / (2.0 * h)


def jacobian(engine, inputs, outputs, points=('DESIGN',), *,
             derived=None, fd_step=1e-4) -> JacobianResult:
    """Compute stacked total derivatives ``dy/dx`` across DESIGN and OD points.

    Uses OpenMDAO ``compute_totals()`` for analytic paths (including F404's
    coupled ``mil_Tt4`` at wet OD, ``max_Tt7``, and the ``OPR`` product rule),
    and central finite differences for ``PlaSchedule`` fields or custom derived
    callables. Non-converged OD points produce ``converged=False`` and ``NaN``
    rows so calibration loops (#48) never ingest poisoned gradients.
    """
    cycle = engine.cycle
    inputs = list(inputs)
    outputs = list(outputs)
    custom = dict(derived or {})
    points = list(points)

    x_vec = np.array([_resolve_input_value(engine, name) for name in inputs], dtype=np.float64)
    row_labels = []
    y_rows = []
    J_rows = []
    conv_flags = []

    od_pt = engine.prob.model.od_pt
    fd_session = None
    for idx, pt_spec in enumerate(points):
        if pt_spec == 'DESIGN':
            pt_label = 'DESIGN'
            pt_name = 'DESIGN'
            ok = True
        else:
            if not isinstance(pt_spec, Mapping):
                raise TypeError(f"point must be 'DESIGN' or a mapping, got {pt_spec!r}")
            pt_label = _od_point_label(pt_spec, idx)
            rp_kw = {k: v for k, v in pt_spec.items() if k != 'name'}
            row = run_point(engine, **rp_kw)
            ok = bool(row.get('converged'))
            pt_name = od_pt

        out_specs = [_resolve_output_spec(cycle, pt_name, o, custom) for o in outputs]
        for o in outputs:
            row_labels.append((pt_label, o))
            conv_flags.append(ok)

        if not ok:
            y_rows.extend([np.nan] * len(outputs))
            J_rows.append(np.full((len(outputs), len(inputs)), np.nan, dtype=np.float64))
            continue

        prob = engine.prob
        y_pt = np.array(
            [_read_output(prob, pt_name, kind, spec) for kind, spec in out_specs],
            dtype=np.float64,
        )
        y_rows.extend(y_pt.tolist())

        # Determine analytic paths needed for compute_totals().
        of_paths = []
        opr_idx = []
        const_zero_idx = []
        fd_out_idx = []
        for i, (out_name, (kind, spec)) in enumerate(zip(outputs, out_specs)):
            if kind == 'path':
                of_paths.append(spec[0])
            elif out_name == 'OPR' and isinstance(cycle, F404CycleSpec):
                opr_idx.append(i)
                of_paths.extend([f'{pt_name}.fan.PR', f'{pt_name}.hpc.PR'])
            elif (pt_name == 'DESIGN' and isinstance(cycle, F404CycleSpec)
                  and out_name in ('FAR_ab', 'Wf_ab')):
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

        J_pt = np.zeros((len(outputs), len(inputs)), dtype=np.float64)
        if of_paths and all_wrt_paths:
            totals = prob.compute_totals(of=of_paths, wrt=all_wrt_paths)
            for j, paths in wrt_map.items():
                for i, (out_name, (kind, spec)) in enumerate(zip(outputs, out_specs)):
                    if kind == 'path':
                        val = 0.0
                        for wp, scale in paths:
                            val += scale * _scalar(totals[(spec[0], wp)])
                        J_pt[i, j] = val
                    elif i in opr_idx:
                        fan_pr = _scalar(prob[f'{pt_name}.fan.PR'])
                        hpc_pr = _scalar(prob[f'{pt_name}.hpc.PR'])
                        val = 0.0
                        for wp, scale in paths:
                            dfan = _scalar(totals[(f'{pt_name}.fan.PR', wp)])
                            dhpc = _scalar(totals[(f'{pt_name}.hpc.PR', wp)])
                            val += scale * (hpc_pr * dfan + fan_pr * dhpc)
                        J_pt[i, j] = val

        # Fill FD entries for schedule inputs or non-OPR callable outputs.
        if fd_in_idx or fd_out_idx:
            if fd_session is None:
                fd_session = ProblemSession(
                    engine.inputs, schedules=engine.schedules, cycle=cycle,
                )
        for j in fd_in_idx:
            J_pt[:, j] = _fd_column(
                fd_session, engine, inputs[j], out_specs, pt_spec, fd_step,
            )
        for j in range(len(inputs)):
            if j in fd_in_idx or not fd_out_idx:
                continue
            col = _fd_column(
                fd_session, engine, inputs[j], [out_specs[i] for i in fd_out_idx],
                pt_spec, fd_step,
            )
            for k, i in enumerate(fd_out_idx):
                J_pt[i, j] = col[k]
        for i in const_zero_idx:
            J_pt[i, :] = 0.0

        J_rows.append(J_pt)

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
