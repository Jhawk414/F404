"""Gradient-assisted weighted least-squares calibration for ``f404.studio`` (#48).

See ``docs/adr/0012-calibration-fitter.md`` for the mathematical formulation,
projected active-set Levenberg-Marquardt solver, and provenance schema.
"""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import math
from pathlib import Path
import time
from typing import Annotated, Literal, Optional, Union

import numpy as np
import openmdao.api as om
from pydantic import Field, PositiveFloat, StringConstraints, model_validator
import yaml

from f404.config import StrictModel, _UniqueKeyLoader
from f404.cycle_spec import CycleSpec
from f404.deck import Deck
from f404.problems import (
    F404_CYCLE,
    DesignConvergenceError,
    InfeasibleDesignError,
)
from f404.studio.sensitivities import (
    _evaluate_point,
    _resolve_input_value,
)
from f404.studio.session import ProblemSession, _od_point_label
from f404.sweep_utils import STATIC_MN

Provenance = Literal['M-DIR', 'M-SPEC', 'M-MOD', 'M-PLOT']
_STRICT_BOUND_MARGIN = 1e-6
_MIN_CHAR_SCALE = 1e-6

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TargetCondition(StrictModel):
    """Off-design flight and power condition for a calibration target."""

    alt: float = 0.0
    mach: float = Field(default=STATIC_MN, ge=0.0, lt=1.0)
    dts: float = 0.0
    mode: Optional[Literal['dry', 'wet']] = None
    throttle: Optional[PositiveFloat] = None
    pla: Optional[PositiveFloat] = None
    name: Optional[str] = None

    @model_validator(mode='after')
    def _check_power_command(self):
        if self.pla is not None:
            if self.mode is not None or self.throttle is not None:
                raise ValueError(
                    "pla is mutually exclusive with mode and throttle"
                )
        else:
            if self.mode is None or self.throttle is None:
                raise ValueError(
                    "specify either pla or both mode and throttle"
                )
        return self

    def to_point_spec(self) -> dict:
        """Return a mapping compatible with ``run_point()`` and ``_evaluate_point()``."""
        spec = {
            'alt': float(self.alt),
            'mach': float(self.mach),
            'dts': float(self.dts),
        }
        if self.pla is not None:
            spec['pla'] = float(self.pla)
        else:
            spec['mode'] = self.mode
            spec['throttle'] = float(self.throttle)
        if self.name is not None:
            spec['name'] = self.name
        return spec

    def condition_key(self) -> tuple:
        """Canonical hashable key for grouping targets at the same solved point."""
        mach = max(float(self.mach), STATIC_MN)
        if self.pla is not None:
            return ('pla', float(self.alt), mach, float(self.dts), float(self.pla))
        return (self.mode, float(self.alt), mach, float(self.dts), float(self.throttle))


class CalibrationTarget(StrictModel):
    """One published or measured engine performance target with provenance."""

    name: NonEmptyStr
    output: NonEmptyStr
    value: float
    sigma: PositiveFloat
    units: Optional[str] = None
    condition: Union[Literal['DESIGN'], TargetCondition] = 'DESIGN'
    station: NonEmptyStr
    source: NonEmptyStr
    provenance: Provenance
    enabled: bool = True
    notes: Optional[str] = None


class ParameterSpec(StrictModel):
    """One calibration knob with optional bound, prior, and scale overrides."""

    name: NonEmptyStr
    lower: Optional[float] = None
    upper: Optional[float] = None
    prior: Optional[float] = None
    scale: Optional[PositiveFloat] = None

    @model_validator(mode='after')
    def _check_bounds(self):
        if self.lower is not None and self.upper is not None and self.lower >= self.upper:
            raise ValueError(
                f"parameter {self.name!r}: lower ({self.lower}) must be below upper ({self.upper})"
            )
        return self


class CalibrationConfig(StrictModel):
    """Validated YAML schema for a calibration targets file."""

    description: Optional[str] = None
    targets: list[CalibrationTarget] = Field(min_length=1)
    parameters: Optional[list[Union[str, ParameterSpec]]] = None
    regularization: float = Field(default=0.0, ge=0.0)

    @model_validator(mode='after')
    def _check_unique_names(self):
        seen = set()
        for t in self.targets:
            if t.name in seen:
                raise ValueError(f"duplicate target name {t.name!r}")
            seen.add(t.name)
        return self


def load_targets(path) -> CalibrationConfig:
    """Read and validate a YAML calibration targets file."""
    path = Path(path)
    try:
        with path.open(encoding='utf-8') as stream:
            raw = yaml.load(stream, Loader=_UniqueKeyLoader)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"cannot read calibration targets file {path}: {exc}") from exc
    return CalibrationConfig.model_validate(raw)


@dataclass(frozen=True)
class SVDReport:
    """Singular-value identifiability report of the scaled weighted Jacobian."""

    singular_values: np.ndarray
    condition_number: float
    effective_rank: int
    parameter_names: tuple[str, ...]
    V_t: np.ndarray
    rtol: float
    null_space: tuple[tuple[float, dict[str, float]], ...]


@dataclass(frozen=True)
class CalibrationResult:
    """Outcome of ``studio.calibrate()``."""

    inputs: object
    schedules: object
    initial_inputs: object
    initial_schedules: object
    parameters: tuple[str, ...]
    x_initial: np.ndarray
    x_final: np.ndarray
    residuals: Deck
    svd: SVDReport
    history: Deck
    converged: bool
    termination: str
    n_iterations: int
    n_design_solves: int
    n_od_solves: int
    n_linear_solves: int
    wall_time_s: float
    gradient_mode: str
    raw_overrides: Optional[dict[str, float]] = None

    def summary(self) -> str:
        """Return a concise human-readable summary of the calibration run."""
        lines = [
            f"Calibration {'converged' if self.converged else 'stopped'}: {self.termination}",
            f"  gradient={self.gradient_mode}, iters={self.n_iterations}, "
            f"design_solves={self.n_design_solves}, od_solves={self.n_od_solves}, "
            f"linear_solves={self.n_linear_solves}, wall_time={self.wall_time_s:.2f}s",
            "  Parameters (initial -> final):",
        ]
        for name, x0, xf in zip(self.parameters, self.x_initial, self.x_final):
            lines.append(f"    {name:24s}: {x0:.6g} -> {xf:.6g}")
        sv = self.svd.singular_values
        sv_str = ', '.join(f'{s:.3g}' for s in sv)
        lines.append(
            f"  SVD: rank={self.svd.effective_rank}/{len(self.parameters)}, "
            f"cond={self.svd.condition_number:.3g}, sv=[{sv_str}]"
        )
        lines.append("  Residuals:")
        for row in self.residuals.to_dicts():
            status = 'disabled' if not row['enabled'] else ('ok' if row['converged'] else 'fail')
            lines.append(
                f"    {row['target']:20s} [{status:8s}] target={row['target_value']:.6g} "
                f"model={row['model_value']:.6g} w_resid={row['weighted_residual']:+.3g}"
            )
        return '\n'.join(lines)


def _normalize_parameters(parameters) -> list[ParameterSpec]:
    specs = []
    seen = set()
    for item in parameters:
        if isinstance(item, str):
            spec = ParameterSpec(name=item)
        elif isinstance(item, ParameterSpec):
            spec = item
        elif isinstance(item, Mapping):
            spec = ParameterSpec.model_validate(item)
        else:
            raise TypeError(f"parameter must be str, ParameterSpec, or mapping, got {item!r}")
        if spec.name in seen:
            raise ValueError(f"duplicate parameter name {spec.name!r}")
        seen.add(spec.name)
        specs.append(spec)
    if not specs:
        raise ValueError("at least one calibration parameter is required")
    return specs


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


def _resolve_parameter_bounds(spec: ParameterSpec, base_inputs, base_schedules, cycle: CycleSpec):
    """Resolve ``(lower, upper)`` by intersecting model constraints with ``spec``."""
    lo, hi = -math.inf, math.inf
    if spec.name in cycle.inputs_model.model_fields:
        lo, hi = _field_bounds_from_model(cycle.inputs_model, spec.name)
    elif (base_schedules is not None and cycle.schedules_model is not None
          and spec.name in cycle.schedules_model.model_fields):
        lo, hi = _field_bounds_from_model(cycle.schedules_model, spec.name)
    elif '.' not in spec.name:
        raise ValueError(f"unknown calibration parameter {spec.name!r}")

    if spec.lower is not None:
        lo = max(lo, float(spec.lower))
    if spec.upper is not None:
        hi = min(hi, float(spec.upper))
    if lo >= hi:
        raise ValueError(
            f"parameter {spec.name!r} has empty feasible bounds [{lo!r}, {hi!r}]"
        )
    return lo, hi


def _apply_params(base_inputs, base_schedules, cycle: CycleSpec, names, x_vec):
    """Return ``(inputs, schedules, raw_overrides)`` with ``names`` set to ``x_vec``."""
    in_fields = set(cycle.inputs_model.model_fields)
    sch_fields = (
        set(cycle.schedules_model.model_fields)
        if cycle.schedules_model is not None else set()
    )
    in_upd = {}
    sch_upd = {}
    raw = {}
    for name, val in zip(names, x_vec):
        fval = float(val)
        if name in in_fields:
            in_upd[name] = fval
        elif name in sch_fields:
            sch_upd[name] = fval
        else:
            raw[name] = fval
    upd_in = base_inputs.model_copy(update=in_upd) if in_upd else base_inputs
    upd_sch = base_schedules.model_copy(update=sch_upd) if sch_upd else base_schedules
    return upd_in, upd_sch, (raw or None)


def _compute_svd_report(J_scaled: np.ndarray, param_names: Sequence[str], rtol: float = 1e-3) -> SVDReport:
    """Compute full SVD identifiability diagnostics on finite ``J_scaled``."""
    n = len(param_names)
    if J_scaled.size == 0:
        sv = np.zeros(0, dtype=np.float64)
        V_t = np.eye(n, dtype=np.float64)
        null_space = tuple(
            (0.0, {name: float(V_t[k, j]) for j, name in enumerate(param_names)})
            for k in range(n)
        )
        return SVDReport(
            singular_values=sv,
            condition_number=math.inf,
            effective_rank=0,
            parameter_names=tuple(param_names),
            V_t=V_t,
            rtol=float(rtol),
            null_space=null_space,
        )

    _U, sv, V_t = np.linalg.svd(J_scaled, full_matrices=True)
    s_max = float(sv[0]) if len(sv) else 0.0
    threshold = rtol * s_max
    eff_rank = int(np.sum(sv > threshold)) if s_max > 0.0 else 0
    if len(sv) == n and sv[-1] > 0.0 and s_max > 0.0:
        cond = float(s_max / sv[-1])
    else:
        cond = math.inf

    null_entries = []
    for k in range(eff_rank, n):
        s_val = float(sv[k]) if k < len(sv) else 0.0
        direction = {name: float(V_t[k, j]) for j, name in enumerate(param_names)}
        null_entries.append((s_val, direction))

    return SVDReport(
        singular_values=sv,
        condition_number=cond,
        effective_rank=eff_rank,
        parameter_names=tuple(param_names),
        V_t=V_t,
        rtol=float(rtol),
        null_space=tuple(null_entries),
    )


def _group_targets_by_condition(targets: Sequence[CalibrationTarget]):
    """Group enabled targets by unique condition, preserving first-seen order."""
    groups = {}
    order = []
    for idx, t in enumerate(targets):
        if not t.enabled:
            continue
        if t.condition == 'DESIGN':
            key = ('DESIGN',)
            pt_spec = 'DESIGN'
            label = 'DESIGN'
        else:
            key = t.condition.condition_key()
            pt_spec = t.condition.to_point_spec()
            label = _od_point_label(pt_spec, idx)
        if key not in groups:
            groups[key] = {'pt_spec': pt_spec, 'label': label, 'items': []}
            order.append(key)
        groups[key]['items'].append((idx, t))
    return [groups[k] for k in order]


def _objective(y, target_vals, sigmas, conv_mask, x, x0, scales, reg):
    """Return ``(total_cost, data_cost, reg_cost, weighted_resid_conv)``."""
    r_data = (y[conv_mask] - target_vals[conv_mask]) / sigmas[conv_mask]
    data_cost = float(np.dot(r_data, r_data))
    z = (x - x0) / scales
    reg_cost = float(reg * np.dot(z, z))
    return data_cost + reg_cost, data_cost, reg_cost, r_data


def _active_bounds_and_grad_norm(grad, z, z_lo, z_hi):
    """Return ``(active_mask, projected_grad_inf_norm)`` for box bounds."""
    active = ((z <= z_lo + 1e-12) & (grad > 0.0)) | (
        (z >= z_hi - 1e-12) & (grad < 0.0)
    )
    proj = grad.copy()
    proj[active] = 0.0
    gnorm = float(np.max(np.abs(proj))) if proj.size else 0.0
    return active, gnorm


def _check_finite_jacobian(J_curr, conv_curr, target_list, param_names):
    """Raise ``RuntimeError`` naming the target and parameter for any non-finite Jacobian entry."""
    for i in np.flatnonzero(conv_curr):
        row = J_curr[i, :]
        bad = np.flatnonzero(~np.isfinite(row))
        if bad.size:
            t = target_list[int(i)]
            cond = 'DESIGN' if t.condition == 'DESIGN' else _od_point_label(t.condition.to_point_spec(), int(i))
            j = int(bad[0])
            raise RuntimeError(
                f"non-finite Jacobian entry ({row[j]}) for target {t.name!r} "
                f"({cond}) wrt parameter {param_names[j]!r}"
            )


def _evaluate_groups_on_engine(engine, param_names, groups, n_targets, *,
                               custom_outputs, compute_jacobian, gradient,
                               fd_step, fd_session, units_cache, solve_counts,
                               base_raw_overrides=None, param_bounds=None):
    """Evaluate grouped targets (and optionally their Jacobian) on an already-solved engine."""
    y_all = np.full(n_targets, np.nan, dtype=np.float64)
    conv_all = np.zeros(n_targets, dtype=bool)
    failures = [None] * n_targets
    J_all = (
        np.full((n_targets, len(param_names)), np.nan, dtype=np.float64)
        if compute_jacobian else None
    )

    for grp in groups:
        output_items = [(t.output, t.units) for _idx, t in grp['items']]
        y_pt, J_pt, ok, failure_msg, fd_session = _evaluate_point(
            engine, param_names, output_items, grp['pt_spec'],
            custom_outputs=custom_outputs, fd_step=fd_step,
            fd_session=fd_session, compute_jacobian=compute_jacobian,
            gradient=gradient, units_cache=units_cache, solve_counts=solve_counts,
            base_raw_overrides=base_raw_overrides, param_bounds=param_bounds,
        )
        for local_i, (global_idx, _t) in enumerate(grp['items']):
            y_all[global_idx] = y_pt[local_i]
            conv_all[global_idx] = ok
            failures[global_idx] = failure_msg
            if compute_jacobian:
                J_all[global_idx, :] = J_pt[local_i, :]

    return y_all, J_all, conv_all, failures, fd_session


def _evaluate_all_groups(session, base_inputs, base_schedules, cycle, param_names, x_vec,
                         groups, n_targets, *, custom_outputs, compute_jacobian,
                         gradient, fd_step, fd_session, units_cache, solve_counts,
                         param_bounds=None):
    """Solve DESIGN once and evaluate each grouped OD condition once."""
    upd_in, upd_sch, raw = _apply_params(base_inputs, base_schedules, cycle, param_names, x_vec)
    solve_counts['design'] += 1
    engine = session.solve_engine(upd_in, upd_sch, raw_overrides=raw)
    y_all, J_all, conv_all, failures, fd_session = _evaluate_groups_on_engine(
        engine, param_names, groups, n_targets,
        custom_outputs=custom_outputs, compute_jacobian=compute_jacobian,
        gradient=gradient, fd_step=fd_step, fd_session=fd_session,
        units_cache=units_cache, solve_counts=solve_counts,
        base_raw_overrides=raw, param_bounds=param_bounds,
    )
    return engine, y_all, J_all, conv_all, failures, fd_session


def _scaled_jacobian_and_grad(J_curr, conv_curr, r_data, sigmas, scales, z_curr, reg, z_lo, z_hi):
    """Return ``(J_scaled, grad, active_mask, projected_grad_norm)`` for converged rows."""
    J_scaled = (J_curr[conv_curr, :] / sigmas[conv_curr, None]) * scales[None, :]
    grad = J_scaled.T @ r_data + reg * z_curr
    active, gnorm = _active_bounds_and_grad_norm(grad, z_curr, z_lo, z_hi)
    return J_scaled, grad, active, gnorm


def calibrate(targets, parameters=None, *, base=None, schedules=None,
              cycle: CycleSpec = F404_CYCLE, regularization=None,
              max_iter: int = 25, ftol: float = 1e-6, xtol: float = 1e-6,
              gtol: float = 1e-6, damping_init: float = 1e-2,
              damping_max: float = 1e8, gradient: str = 'analytic',
              fd_step: float = 1e-4, derived=None,
              svd_rtol: float = 1e-3) -> CalibrationResult:
    """Fit cycle parameters to weighted targets via projected Levenberg-Marquardt.

    Minimizes::

        sum_i ((y_i(x) - y_i*) / sigma_i)^2 + regularization * sum_j ((x_j - x0_j) / s_j)^2

    over converged enabled targets ``i`` and box bounds ``l <= x <= u``.
    Non-converged OD points are excluded from each step rather than poisoning
    the Jacobian, and trial steps that fail ``DESIGN`` or lose converged
    targets are rejected by increasing damping.
    """
    t_start = time.perf_counter()
    if gradient not in ('analytic', 'fd'):
        raise ValueError(f"gradient must be 'analytic' or 'fd', got {gradient!r}")
    if max_iter < 0:
        raise ValueError(f"max_iter must be non-negative, got {max_iter}")

    if isinstance(targets, (str, Path)):
        cfg = load_targets(targets)
    elif isinstance(targets, CalibrationConfig):
        cfg = targets
    else:
        cfg = CalibrationConfig(targets=list(targets))

    target_list = list(cfg.targets)
    if parameters is None:
        parameters = cfg.parameters
    if regularization is None:
        regularization = cfg.regularization

    reg = float(regularization)
    if reg < 0.0 or not math.isfinite(reg):
        raise ValueError(f"regularization must be finite and >= 0, got {regularization!r}")
    if parameters is None:
        raise ValueError("parameters must be provided either directly or in the targets file")

    param_specs = _normalize_parameters(parameters)
    param_names = tuple(p.name for p in param_specs)

    session = ProblemSession(base, schedules=schedules, cycle=cycle)
    base_inputs = session.base_inputs
    base_schedules = session.base_schedules

    # Validate parameter names and resolve bounds before running any DESIGN solve.
    bounds = [_resolve_parameter_bounds(p, base_inputs, base_schedules, cycle) for p in param_specs]
    x_lo = np.array([b[0] for b in bounds], dtype=np.float64)
    x_hi = np.array([b[1] for b in bounds], dtype=np.float64)

    groups = _group_targets_by_condition(target_list)
    if not groups:
        raise ValueError("at least one target must have enabled=True")

    n_targets = len(target_list)
    n_params = len(param_specs)
    target_vals = np.array([float(t.value) for t in target_list], dtype=np.float64)
    sigmas = np.array([float(t.sigma) for t in target_list], dtype=np.float64)
    custom_outputs = dict(derived or {})
    units_cache = {}
    solve_counts = {'design': 0, 'od': 0, 'linear': 0}
    fd_session = None

    # Solve initial DESIGN once and reuse it for both initial x lookup and group eval.
    solve_counts['design'] += 1
    engine_curr = session.solve_engine(base_inputs, base_schedules)
    x_init = np.array(
        [_resolve_input_value(engine_curr, p.name) for p in param_specs],
        dtype=np.float64,
    )
    x0 = np.array(
        [x_init[j] if p.prior is None else float(p.prior) for j, p in enumerate(param_specs)],
        dtype=np.float64,
    )
    scales = np.array(
        [
            float(p.scale) if p.scale is not None
            else (abs(x0[j]) if abs(x0[j]) > _MIN_CHAR_SCALE else 1.0)
            for j, p in enumerate(param_specs)
        ],
        dtype=np.float64,
    )
    for j, name in enumerate(param_names):
        if not (x_lo[j] <= x_init[j] <= x_hi[j]):
            raise ValueError(
                f"initial value for {name!r} ({x_init[j]:g}) is outside bounds "
                f"[{x_lo[j]:g}, {x_hi[j]:g}]"
            )
    z_lo = (x_lo - x0) / scales
    z_hi = (x_hi - x0) / scales

    x_curr = x_init.copy()
    _init_in, _init_sch, raw_curr = _apply_params(
        base_inputs, base_schedules, cycle, param_names, x_curr,
    )
    y_curr, J_curr, conv_curr, fail_curr, fd_session = _evaluate_groups_on_engine(
        engine_curr, param_names, groups, n_targets,
        custom_outputs=custom_outputs, compute_jacobian=True,
        gradient=gradient, fd_step=fd_step, fd_session=fd_session,
        units_cache=units_cache, solve_counts=solve_counts,
        base_raw_overrides=raw_curr, param_bounds=bounds,
    )
    y_initial = y_curr.copy()

    if not np.any(conv_curr):
        raise RuntimeError("no enabled calibration target converged at the initial point")
    _check_finite_jacobian(J_curr, conv_curr, target_list, param_names)

    cost, data_cost, reg_cost, r_data = _objective(
        y_curr, target_vals, sigmas, conv_curr, x_curr, x0, scales, reg,
    )
    z_curr = (x_curr - x0) / scales
    J_scaled, grad, active, gnorm = _scaled_jacobian_and_grad(
        J_curr, conv_curr, r_data, sigmas, scales, z_curr, reg, z_lo, z_hi,
    )

    mu = float(damping_init)
    history_rows = [{
        'iter': 0,
        'cost': cost,
        'data_cost': data_cost,
        'reg_cost': reg_cost,
        'n_converged': int(np.sum(conv_curr)),
        'grad_norm': gnorm,
        'step_norm': 0.0,
        'damping': mu,
        'accepted': True,
    }]

    converged = False
    termination = 'max_iter'
    n_iter = 0

    for it in range(1, max_iter + 1):
        if gnorm <= gtol:
            converged = True
            termination = 'gtol'
            break

        free = ~active
        if not np.any(free):
            converged = True
            termination = 'active_bounds'
            break

        n_iter = it
        accepted = False
        step_rejected = False
        step_norm = 0.0

        while mu <= damping_max:
            J_f = J_scaled[:, free]
            g_f = grad[free]
            A_f = J_f.T @ J_f + (reg + mu) * np.eye(int(np.sum(free)), dtype=np.float64)
            dz_f, *_ = np.linalg.lstsq(A_f, -g_f, rcond=None)
            dz = np.zeros(n_params, dtype=np.float64)
            dz[free] = dz_f
            z_trial = np.clip(z_curr + dz, z_lo, z_hi)
            actual_dz = z_trial - z_curr
            step_norm = float(np.linalg.norm(actual_dz))
            if step_norm <= xtol * max(1.0, float(np.linalg.norm(z_curr))):
                if step_rejected:
                    converged = False
                    termination = 'stalled'
                else:
                    converged = True
                    termination = 'xtol'
                break

            x_trial = np.clip(x_curr + actual_dz * scales, x_lo, x_hi)
            try:
                eng_t, y_t, _J_t, conv_t, _fail_t, fd_session = _evaluate_all_groups(
                    session, base_inputs, base_schedules, cycle, param_names, x_trial,
                    groups, n_targets, custom_outputs=custom_outputs,
                    compute_jacobian=False, gradient=gradient, fd_step=fd_step,
                    fd_session=fd_session, units_cache=units_cache, solve_counts=solve_counts,
                    param_bounds=bounds,
                )
            except (
                InfeasibleDesignError,
                DesignConvergenceError,
                om.AnalysisError,
                RuntimeError,
                ValueError,
            ):
                step_rejected = True
                mu *= 5.0
                continue

            # Require the current converged set to remain a subset of the trial set,
            # and compare cost strictly on the current set so recovering a new target
            # cannot penalize a step that improved existing targets.
            if not np.all(conv_t[conv_curr]):
                step_rejected = True
                mu *= 5.0
                continue

            cost_cmp, _data_cmp, _reg_cmp, _r_cmp = _objective(
                y_t, target_vals, sigmas, conv_curr, x_trial, x0, scales, reg,
            )
            if math.isfinite(cost_cmp) and cost_cmp < cost:
                rel_red = (cost - cost_cmp) / max(cost, 1.0)
                x_curr = x_trial
                z_curr = (x_curr - x0) / scales
                engine_curr = eng_t
                mu = max(mu / 3.0, 1e-8)
                accepted = True

                # Reuse the already-solved accepted engine for the next Jacobian.
                _upd_in, _upd_sch, raw_curr = _apply_params(
                    base_inputs, base_schedules, cycle, param_names, x_curr,
                )
                y_curr, J_curr, conv_curr, fail_curr, fd_session = _evaluate_groups_on_engine(
                    engine_curr, param_names, groups, n_targets,
                    custom_outputs=custom_outputs, compute_jacobian=True,
                    gradient=gradient, fd_step=fd_step, fd_session=fd_session,
                    units_cache=units_cache, solve_counts=solve_counts,
                    base_raw_overrides=raw_curr, param_bounds=bounds,
                )
                _check_finite_jacobian(J_curr, conv_curr, target_list, param_names)
                cost, data_cost, reg_cost, r_data = _objective(
                    y_curr, target_vals, sigmas, conv_curr, x_curr, x0, scales, reg,
                )
                J_scaled, grad, active, gnorm = _scaled_jacobian_and_grad(
                    J_curr, conv_curr, r_data, sigmas, scales, z_curr, reg, z_lo, z_hi,
                )

                history_rows.append({
                    'iter': it,
                    'cost': cost,
                    'data_cost': data_cost,
                    'reg_cost': reg_cost,
                    'n_converged': int(np.sum(conv_curr)),
                    'grad_norm': gnorm,
                    'step_norm': step_norm,
                    'damping': mu,
                    'accepted': True,
                })
                if rel_red <= ftol:
                    converged = True
                    termination = 'ftol'
                break

            step_rejected = True
            mu *= 5.0

        if termination in ('xtol', 'ftol'):
            break
        if not accepted:
            history_rows.append({
                'iter': it,
                'cost': cost,
                'data_cost': data_cost,
                'reg_cost': reg_cost,
                'n_converged': int(np.sum(conv_curr)),
                'grad_norm': gnorm,
                'step_norm': step_norm,
                'damping': mu,
                'accepted': False,
            })
            if termination != 'stalled':
                termination = 'damping_max'
            break

    svd = _compute_svd_report(J_scaled, param_names, rtol=svd_rtol)

    # Build residual Deck including disabled targets.
    res_rows = []
    for i, t in enumerate(target_list):
        if t.condition == 'DESIGN':
            cond_label = 'DESIGN'
        else:
            cond_label = _od_point_label(t.condition.to_point_spec(), i)
        y0_i = float(y_initial[i])
        yf_i = float(y_curr[i])
        tv_i = float(t.value)
        if t.enabled and conv_curr[i] and math.isfinite(yf_i):
            resid = yf_i - tv_i
            w_resid = resid / float(t.sigma)
            rel_err = resid / tv_i if tv_i != 0.0 else float('nan')
        else:
            resid = float('nan')
            w_resid = float('nan')
            rel_err = float('nan')
        res_rows.append({
            'target': t.name,
            'condition': cond_label,
            'output': t.output,
            'units': t.units or '',
            'station': t.station,
            'source': t.source,
            'provenance': t.provenance,
            'enabled': bool(t.enabled),
            'converged': bool(conv_curr[i]) if t.enabled else False,
            'target_value': tv_i,
            'sigma': float(t.sigma),
            'initial_value': y0_i,
            'model_value': yf_i,
            'residual': resid,
            'weighted_residual': w_resid,
            'rel_error': rel_err,
            'failure': fail_curr[i] or '',
        })
    res_cols = [
        'target', 'condition', 'output', 'units', 'station', 'source', 'provenance',
        'enabled', 'converged', 'target_value', 'sigma', 'initial_value', 'model_value',
        'residual', 'weighted_residual', 'rel_error', 'failure',
    ]
    residuals = Deck.from_rows(
        res_rows,
        columns=res_cols,
        float_columns={
            'target_value', 'sigma', 'initial_value', 'model_value',
            'residual', 'weighted_residual', 'rel_error',
        },
    )
    hist_cols = [
        'iter', 'cost', 'data_cost', 'reg_cost', 'n_converged',
        'grad_norm', 'step_norm', 'damping', 'accepted',
    ]
    history = Deck.from_rows(
        history_rows,
        columns=hist_cols,
        float_columns={'cost', 'data_cost', 'reg_cost', 'grad_norm', 'step_norm', 'damping'},
    )

    final_in, final_sch, final_raw = _apply_params(
        base_inputs, base_schedules, cycle, param_names, x_curr,
    )
    return CalibrationResult(
        inputs=final_in,
        schedules=final_sch,
        initial_inputs=base_inputs,
        initial_schedules=base_schedules,
        parameters=param_names,
        x_initial=x_init,
        x_final=x_curr,
        residuals=residuals,
        svd=svd,
        history=history,
        converged=converged,
        termination=termination,
        n_iterations=n_iter,
        n_design_solves=solve_counts['design'],
        n_od_solves=solve_counts['od'],
        n_linear_solves=solve_counts['linear'],
        wall_time_s=time.perf_counter() - t_start,
        gradient_mode=gradient,
        raw_overrides=final_raw,
    )


def save_calibration(result: CalibrationResult, out_dir) -> Path:
    """Write ``calibrated_design.yml``, ``residuals.csv``, ``history.csv``, and ``summary.yml``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    design_payload = {'design': result.inputs.model_dump(mode='json')}
    if result.schedules is not None:
        design_payload['schedules'] = result.schedules.model_dump(mode='json')
    if result.raw_overrides:
        design_payload['raw_overrides'] = {k: float(v) for k, v in result.raw_overrides.items()}
    (out / 'calibrated_design.yml').write_text(
        yaml.safe_dump(design_payload, sort_keys=False), encoding='utf-8',
    )

    result.residuals.to_csv(out / 'residuals.csv')
    result.history.to_csv(out / 'history.csv')

    summary_payload = {
        'converged': bool(result.converged),
        'termination': result.termination,
        'gradient_mode': result.gradient_mode,
        'n_iterations': int(result.n_iterations),
        'n_design_solves': int(result.n_design_solves),
        'n_od_solves': int(result.n_od_solves),
        'n_linear_solves': int(result.n_linear_solves),
        'wall_time_s': float(result.wall_time_s),
        'parameters': {
            name: {'initial': float(x0), 'final': float(xf)}
            for name, x0, xf in zip(result.parameters, result.x_initial, result.x_final)
        },
        'svd': {
            'singular_values': [float(s) for s in result.svd.singular_values],
            'condition_number': (
                float(result.svd.condition_number)
                if math.isfinite(result.svd.condition_number) else None
            ),
            'effective_rank': int(result.svd.effective_rank),
            'rtol': float(result.svd.rtol),
            'null_space': [
                {'singular_value': float(sv), 'direction': {k: float(v) for k, v in d.items()}}
                for sv, d in result.svd.null_space
            ],
        },
    }
    (out / 'summary.yml').write_text(
        yaml.safe_dump(summary_payload, sort_keys=False), encoding='utf-8',
    )
    return out
