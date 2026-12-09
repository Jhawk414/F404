"""Sizing the F404: ``design()`` turns ``DesignInputs`` into a solved ``Engine``.

``design()`` wires an ``MPMixedFlowTurbofan`` into a Problem, applies the
design inputs and the initial guesses that get Newton into the right basin,
and solves the DESIGN point (which sizes the engine at dry mil) plus the one
OD point at sea-level static, first at mil power and then at max afterburner.
One engine and one OD topology serve both modes — see
``docs/adr/0001-single-engine-sizing.md`` and ``0002-single-od-topology.md``;
the public API is ``docs/adr/0005-public-python-api.md``.
"""
from dataclasses import dataclass, field
import math
from types import MappingProxyType
from typing import Mapping, Optional

import numpy as np
import openmdao.api as om
from pycycle.thermo.static_ps_resid import PsResid

from f404.config import (  # noqa: F401 (targets re-exported)
    DRY_DSN_FN, MAX_Tt7, MIL_Tt4, DesignInputs, PlaSchedule,
)
from f404.engine_model import (
    BOUND_TOL_FRAC,
    DESIGN_BALANCE_BOUNDS,
    OD_BALANCE_BOUNDS,
    OD_UNCHECKED_LOWER,
    _scalar,
    saturated_balances,
)
from f404.mp_cycle import MPMixedFlowTurbofan
from f404.printer import page_viewer
from f404.sweep_utils import STATIC_MN

MAX_AB_FN = 17700.  # lbf — SLS max AB of the default engine; MAX_Tt7 is calibrated to it

# ── Design-point conditions and component performance ─────────────────────────
DSN_ALT = 0.0   # ft  — sea level static
DSN_MN  = STATIC_MN   # Mach — the sweeps' static Mach, so DESIGN and OD agree (#37)

# Tight clipping tolerance for converged non-W DESIGN balances: catches states
# pinned flat against a hard wall (within Newton atol) without rejecting valid
# interior roots near a bound. DESIGN balance.W uses BOUND_TOL_FRAC so every
# returned Engine also clears OD's 1% W guard at its SLS home point (ADR-0007).
_DESIGN_CLIP_TOL = 1e-6

# Reference thrust for the 120 / 100 lbm/s airflow initial guesses, kept
# independent of DRY_DSN_FN so changing the default thrust target doesn't
# break scaling (ADR-0007).
_W_GUESS_REF_FN = 11000.  # lbf
_DSN_W_GUESS = 120.0      # lbm/s at _W_GUESS_REF_FN
_OD_W_GUESS  = 100.0      # lbm/s at _W_GUESS_REF_FN


def _scale_w_bounds(base_bounds, fn_target):
    """Return a copy of ``base_bounds`` with ``W`` scaled by ``fn_target``."""
    scale = fn_target / _W_GUESS_REF_FN
    w_lo, w_hi = base_bounds['W']
    lo, hi = w_lo * scale, w_hi * scale
    if not (math.isfinite(lo) and math.isfinite(hi) and 0.0 < lo < hi):
        raise ValueError(
            f"fn_target ({fn_target:g} lbf) produces invalid scaled W bounds ({lo!r}, {hi!r})"
        )
    return {**base_bounds, 'W': (lo, hi)}


def _seed_w(base_guess, fn_target, bounds, *, interior_margin=False):
    """Scale an airflow seed by thrust and clamp within ``bounds``.

    DESIGN uses ``interior_margin=True`` so an extreme thrust target's initial
    seed never looks saturated on an iteration-0 failure; OD clamps to hard
    bounds so raising the OD ceiling (#38) cannot push small-engine seeds up.
    """
    lo, hi = bounds
    margin = 2.0 * BOUND_TOL_FRAC * (hi - lo) if interior_margin else 0.0
    return float(np.clip(base_guess * fn_target / _W_GUESS_REF_FN, lo + margin, hi - margin))


class InfeasibleDesignError(ValueError):
    """DESIGN sizing saturated a balance bound or violated a post-solve target.

    A ``ValueError`` subclass so CLI callers exit 2 while Python callers
    (parametric sweeps, calibration) can distinguish bound-infeasible inputs
    from cold-start solver failures (``DesignConvergenceError``) and inspect
    ``saturated`` (tuple of saturated ``balance.<name>`` paths).
    """

    def __init__(self, message, *, saturated=()):
        super().__init__(message)
        self.saturated = tuple(saturated)


class DesignConvergenceError(om.AnalysisError):
    """DESIGN Newton failed to converge without saturating any balance bound.

    An ``openmdao.api.AnalysisError`` subclass, so existing ``AnalysisError``
    handlers catch it and the CLI exits 1. Callers can retry with a closer
    warm start or continuation rather than treating the design as infeasible.
    """


class MaxTt7TooLowError(InfeasibleDesignError):
    """``max_Tt7`` is at or below the augmentor inlet temperature at SLS mil.

    The afterburner would stay dry, so there is no max-AB point to solve. A
    subclass of ``InfeasibleDesignError`` (and ``ValueError``), so callers
    catching either still do.
    """


# DesignInputs field -> (model path, units). max_Tt7 is absent: it is the OD
# afterburner command at the max-AB anchor, not a DESIGN input. mil_Tt4 maps
# to its DESIGN target only; wet OD points also hold OD.balance.rhs:FAR_core
# at mil_Tt4, so a wet-point total with respect to mil_Tt4 needs both paths.
DESIGN_INPUT_PATHS = {
    'fn_target':  ('DESIGN.balance.rhs:W', 'lbf'),
    'mil_Tt4':    ('DESIGN.balance.rhs:FAR_core', 'degR'),
    'fan_PR':     ('DESIGN.fan.PR', None),
    'fan_eff':    ('DESIGN.fan.eff', None),
    'hpc_PR':     ('DESIGN.hpc.PR', None),
    'hpc_eff':    ('DESIGN.hpc.eff', None),
    'hpt_eff':    ('DESIGN.hpt.eff', None),
    'lpt_eff':    ('DESIGN.lpt.eff', None),
    'LP_Nmech':   ('DESIGN.LP_Nmech', 'rpm'),
    'HP_Nmech':   ('DESIGN.HP_Nmech', 'rpm'),
    'ram_recovery':            ('inlet.ram_recovery', None),
    'inlet_duct_dPqP':         ('inlet_duct.dPqP', None),
    'splitter_core_duct_dPqP': ('splitter_core_duct.dPqP', None),
    'hpt_duct_dPqP':           ('hpt_duct.dPqP', None),
    'lpt_duct_dPqP':           ('lpt_duct.dPqP', None),
    'bypass_duct_dPqP':        ('bypass_duct.dPqP', None),
    'mixer_duct_dPqP':         ('mixer_duct.dPqP', None),
    'hpc_cool1_frac_W':        ('hpc.cool1:frac_W', None),
    'bld3_cool3_frac_W':       ('bld3.cool3:frac_W', None),
}


def _apply_design_inputs(prob, inputs, design_bounds=DESIGN_BALANCE_BOUNDS):
    """Set the DESIGN flight condition, every design input, and initial guesses."""
    prob.set_val('DESIGN.fc.alt', DSN_ALT, units='ft')
    prob.set_val('DESIGN.fc.MN', DSN_MN)
    for field, (path, units) in DESIGN_INPUT_PATHS.items():
        prob.set_val(path, getattr(inputs, field), units=units)

    prob['DESIGN.fc.balance.Pt']    = 5.3
    prob['DESIGN.fc.balance.Tt']    = 450.
    prob['DESIGN.balance.W']        = _seed_w(
        _DSN_W_GUESS, inputs.fn_target, design_bounds['W'], interior_margin=True
    )
    prob['DESIGN.balance.BPR']      = 0.65
    prob['DESIGN.balance.FAR_core'] = 0.025
    prob['DESIGN.balance.hpt_PR']   = 2.5506
    prob['DESIGN.balance.lpt_PR']   = 2.5    # core exit P ≈ bypass exit P (ER≈1)
    prob['DESIGN.mixer.balance.P_tot'] = 55.  # ≈ bypass total P


def _apply_od_inputs(prob, pt, inputs, od_bounds=OD_BALANCE_BOUNDS):
    """Set OD flight conditions at the design point, plus initial guesses.

    The conditions have to be in place before the first ``run_model()``: it
    solves DESIGN and OD together, so an unset OD target (``rhs:FAR_core``
    defaults to 0 degR) diverges immediately. Scaling ``balance.W`` against
    ``_W_GUESS_REF_FN`` keeps the initial guess below the choked flow of
    smaller sized engines (ADR-0007). The sweep overwrites all of these per
    point.
    """
    prob.set_val(pt + '.fc.alt', DSN_ALT, units='ft')
    prob.set_val(pt + '.fc.MN', DSN_MN)
    prob.set_val(pt + '.fc.dTs', 0.0, units='degR')
    prob.set_val(pt + '.balance.rhs:FAR_core', inputs.mil_Tt4, units='degR')

    prob[pt + '.fc.balance.Pt']    = 14.7
    prob[pt + '.fc.balance.Tt']    = 519.
    prob[pt + '.balance.FAR_core'] = 0.025
    prob[pt + '.balance.BPR']      = 0.35
    prob[pt + '.balance.W']        = _seed_w(_OD_W_GUESS, inputs.fn_target, od_bounds['W'])
    prob[pt + '.balance.HP_Nmech'] = 15000.
    prob[pt + '.balance.LP_Nmech'] = 10000.
    prob[pt + '.mixer.balance.P_tot'] = 55.
    prob[pt + '.hpt.PR']           = 2.523
    prob[pt + '.lpt.PR']           = 2.401
    prob[pt + '.fan.map.RlineMap'] = 2.0
    prob[pt + '.hpc.map.RlineMap'] = 2.0


def _design_converged(prob):
    """True if DESIGN's Newton residual meets its atol or rtol tolerance.

    Falls back to True if private OpenMDAO solver attributes change in a future
    release so the original ``AnalysisError`` propagates instead of an
    ``AttributeError``.
    """
    try:
        dsn = prob.model._get_subsystem('DESIGN')
        norm = float(dsn._residuals.get_norm())
        if not math.isfinite(norm):
            return False
        solver = dsn.nonlinear_solver
        atol = solver.options['atol']
        rtol = solver.options['rtol']
        norm0 = getattr(solver, '_norm0', 0.0)
    except AttributeError:
        return True
    return norm <= atol or (norm0 > 0.0 and norm / norm0 <= rtol)


def _design_cycle_closed(prob):
    """True if every DESIGN residual other than ``balance.W`` meets ``atol``."""
    try:
        dsn = prob.model._get_subsystem('DESIGN')
        atol = dsn.nonlinear_solver.options['atol']
        for name, vec in dsn._residuals.items():
            if name == 'balance.W':
                continue
            arr = np.asarray(vec)
            if not np.all(np.isfinite(arr)) or float(np.max(np.abs(arr))) > atol:
                return False
    except (AttributeError, ValueError):
        return False
    return True


def _check_design_feasibility(prob, inputs, cause=None, *, design_bounds=DESIGN_BALANCE_BOUNDS):
    """Diagnose a bound-clipped or failed DESIGN solve.

    Converged DESIGN solves check ``balance.W`` at ``BOUND_TOL_FRAC`` (so every
    returned Engine clears OD's 1% ``W`` guard at its SLS home point) and the
    remaining DESIGN balances at ``_DESIGN_CLIP_TOL`` (accepting legitimate
    near-bound interior roots while rejecting wall-clipped states). Failed
    DESIGN solves check all DESIGN balances at ``BOUND_TOL_FRAC``; when
    ``balance.W`` is the sole saturated state and every other DESIGN residual
    closed, the message reports the thrust range accepted by
    ``design_bounds['W']``. An unbound DESIGN ``AnalysisError`` raises
    ``DesignConvergenceError`` (an ``AnalysisError`` subclass); OD
    ``AnalysisError``s (after a converged DESIGN solve) and unbound
    ``RuntimeError``s propagate unchanged.
    """
    design_ok = cause is None or _design_converged(prob)
    if design_ok:
        non_w = {k: v for k, v in design_bounds.items() if k != 'W'}
        hits = (
            saturated_balances(prob, 'DESIGN', {'W': design_bounds['W']},
                               tol_frac=BOUND_TOL_FRAC)
            + saturated_balances(prob, 'DESIGN', non_w, tol_frac=_DESIGN_CLIP_TOL)
        )
    else:
        hits = saturated_balances(prob, 'DESIGN', design_bounds, tol_frac=BOUND_TOL_FRAC)

    if not hits:
        if isinstance(cause, om.AnalysisError) and not design_ok:
            raise DesignConvergenceError(
                f"DESIGN did not converge (no balance state at bounds; "
                f"cold-start guess may be outside Newton's basin): {cause}"
            ) from cause
        return

    err_cause = None if design_ok else cause
    saturated = tuple(f'balance.{name}' for name, _, _, _ in hits)
    if len(hits) == 1 and hits[0][0] == 'W' and _design_cycle_closed(prob):
        _, w, side, _ = hits[0]
        fn = _scalar(prob.get_val('DESIGN.perf.Fn', units='lbf'))
        if math.isfinite(fn) and fn > 0.0 and w > 0.0:
            spec_fn = fn / w
            w_lo, w_hi = design_bounds['W']
            tol = BOUND_TOL_FRAC * (w_hi - w_lo)
            spec_min = inputs.fn_target / (w_hi - tol)
            spec_max = inputs.fn_target / (w_lo + tol)
            raise InfeasibleDesignError(
                f"DESIGN sizing infeasible: balance.W = {w:.4g} lbm/s saturated "
                f"its {side} bound ({w_lo:g}-{w_hi:g} lbm/s, "
                f"{BOUND_TOL_FRAC:g} margin). Because W bounds scale with fn_target, "
                f"clearing this wall at this thrust requires specific thrust "
                f"Fn/W ≈ {spec_min:.1f}-{spec_max:.1f} lbf/(lbm/s) "
                f"(current {spec_fn:.1f} lbf/(lbm/s)).",
                saturated=saturated,
            ) from err_cause

    details = ', '.join(
        f"balance.{name} = {val:.4g} ({side} bound {bound:g})"
        for name, val, side, bound in hits
    )
    suffix = f" ({err_cause})" if err_cause is not None else ""
    raise InfeasibleDesignError(
        f"DESIGN sizing infeasible: saturated balance state(s): {details}.{suffix}",
        saturated=saturated,
    ) from err_cause


def _check_max_Tt7_is_wet(prob, od, max_Tt7):
    """Reject a max-AB target the solved dry engine would treat as dry.

    The OD point reads any Tt7 command at or below the augmentor inlet
    temperature (Tt6) as dry, which a sweep relies on. Here it would return a
    dry engine as "max AB", with no error, so the target is checked against
    the Tt6 that the dry-mil solve just produced.
    """
    tt6 = _scalar(prob.get_val(od + '.mixer_duct.Fl_O:tot:T', units='degR'))
    if max_Tt7 <= tt6:
        raise MaxTt7TooLowError(
            f"max_Tt7 must exceed the augmentor inlet temperature at SLS mil, "
            f"Tt6 = {tt6:.1f} R for this engine, got {max_Tt7}. At or below "
            f"Tt6 the afterburner stays dry and there is no max-AB point. The "
            f"default, MAX_Tt7 = {MAX_Tt7} R, makes {MAX_AB_FN:.0f} lbf at sea-level "
            f"static (SLS)."
        )


@dataclass(frozen=True, eq=False)
class Engine:
    """A sized engine, as ``design()`` returns it.

    ``prob`` is the solved Problem; its OD point is ``prob.model.od_pt``.
    ``anchor`` is the OD output vector at SLS max AB; ``ps_guesses`` holds
    the OD static-pressure guess caches there. ``run_point()`` and
    ``sweep()`` restore both before every call, so earlier calls don't steer
    them.

    Treat an Engine as immutable: change the design through ``design()``.
    Setting a design value on ``prob`` would leave ``inputs`` and ``anchor``
    stale.
    """
    prob: om.Problem
    inputs: DesignInputs
    anchor: np.ndarray
    ps_guesses: tuple = field(repr=False)
    schedules: PlaSchedule
    od_bounds: Mapping[str, tuple[Optional[float], Optional[float]]] = field(
        default_factory=lambda: MappingProxyType(dict(OD_BALANCE_BOUNDS)),
        repr=False,
    )
    od_unchecked_lower: frozenset[str] = field(
        default_factory=lambda: OD_UNCHECKED_LOWER,
        repr=False,
    )

    def restore_anchor(self):
        """Put the OD point back to SLS max AB, where ``design()`` left it.

        Restores the OD outputs and the static-pressure guess caches; OD
        inputs are re-set per point. After any ``run_point()`` or
        ``sweep()``, OD Newton's ``maxiter`` stays at ``SWEEP_MAXITER`` (20).
        """
        _od_outputs(self.prob)[:] = self.anchor
        for comp, cache in zip(_ps_resids(self.prob), self.ps_guesses):
            comp._ps_guess_cache = np.copy(cache)

    def home(self, mode):
        """The anchor's flight condition, as a sweep point at ``mode``'s top
        power: ``mil_Tt4`` dry, ``max_Tt7`` wet, or ``max_ab_pla`` for PLA."""
        if mode == 'pla':
            power = self.schedules.max_ab_pla
        else:
            power = self.inputs.mil_Tt4 if mode == 'dry' else self.inputs.max_Tt7
        return {'MN': DSN_MN, 'alt': DSN_ALT, 'dTs': 0., 'power': power}


def _od_outputs(prob):
    """The OD point's full output vector: every implicit Newton state, as a view."""
    return prob.model._get_subsystem(prob.model.od_pt)._outputs.asarray()


def _ps_resids(prob):
    """The OD point's static-pressure solvers.

    Each keeps its last Ps guess as a Python attribute and re-seeds Ps only
    when a new guess differs from it, so that cache steers the next solve
    from outside the model's vectors (#59).
    """
    od = prob.model._get_subsystem(prob.model.od_pt)
    return list(od.system_iter(recurse=True, typ=PsResid))


def design(inputs=DesignInputs(), *, schedules=PlaSchedule(), verbose=False):
    """Size the engine and solve OD at SLS dry mil, then SLS max AB.

    Parameters
    ----------
    inputs : DesignInputs or mapping
        Design inputs; a mapping is validated as ``DesignInputs`` first.
        The defaults are the calibrated F404.
    schedules : PlaSchedule or mapping
        Off-design PLA schedule attached to the returned ``Engine``.
    verbose : bool
        Print Newton iterations and the DESIGN/OD result tables.

    Returns
    -------
    Engine
        Left at SLS max AB.

    Raises
    ------
    pydantic.ValidationError
        ``inputs`` or ``schedules`` is invalid or has an unknown field.
    InfeasibleDesignError
        DESIGN saturated a balance bound, or ``inputs.max_Tt7`` is at or below
        the SLS-mil augmentor inlet temperature (~1500 R, raised as
        ``MaxTt7TooLowError``).
    DesignConvergenceError
        DESIGN did not converge without saturating any balance bound (a
        subclass of ``openmdao.api.AnalysisError``).
    openmdao.api.AnalysisError
        OD did not converge after a feasible DESIGN solve.
    """
    validated_inputs = DesignInputs.model_validate(inputs)
    validated_schedules = PlaSchedule.model_validate(schedules)
    return _solve(validated_inputs, verbose, validated_schedules)


def _solve(inputs, verbose, schedules, on_mil=None):
    """``design()``, plus ``on_mil(prob, od_pt)`` called once OD has converged
    at SLS mil, to read that point before max AB overwrites it (``verify``)."""
    design_bounds = _scale_w_bounds(DESIGN_BALANCE_BOUNDS, inputs.fn_target)
    od_bounds = _scale_w_bounds(OD_BALANCE_BOUNDS, inputs.fn_target)

    prob = om.Problem(reports=False)
    prob.model = mp = MPMixedFlowTurbofan(
        design_bounds=design_bounds, od_bounds=od_bounds,
    )
    prob.setup()

    od = mp.od_pt
    _apply_design_inputs(prob, inputs, design_bounds)
    _apply_od_inputs(prob, od, inputs, od_bounds)
    prob.set_val(od + '.aug_ctrl.Tt7_cmd', 0., units='degR')   # dry

    prob.set_solver_print(level=-1)
    if verbose:
        prob.set_solver_print(level=2, depth=1)
        print("=" * 60)
        print("Running DESIGN (dry mil) + OD at SLS mil...")
        print("=" * 60)
    try:
        prob.run_model()
    except (om.AnalysisError, RuntimeError) as exc:
        _check_design_feasibility(prob, inputs, cause=exc, design_bounds=design_bounds)
        raise
    _check_design_feasibility(prob, inputs, design_bounds=design_bounds)
    if verbose:
        page_viewer(prob, 'DESIGN', afterburn=False)
        page_viewer(prob, od)
    if on_mil is not None:
        on_mil(prob, od)

    _check_max_Tt7_is_wet(prob, od, inputs.max_Tt7)

    dry_outputs = _od_outputs(prob).copy()
    dry_ps = tuple(np.copy(c._ps_guess_cache) for c in _ps_resids(prob))

    # Go wet, warm-started from dry mil.
    prob.set_val(od + '.aug_ctrl.Tt7_cmd', inputs.max_Tt7, units='degR')
    if verbose:
        print("=" * 60)
        print("Running OD at SLS max AB...")
        print("=" * 60)
    try:
        prob.run_model()
    except om.AnalysisError:
        _od_outputs(prob)[:] = dry_outputs
        for comp, cache in zip(_ps_resids(prob), dry_ps):
            comp._ps_guess_cache = np.copy(cache)
        od_ls = prob.model._get_subsystem(od).nonlinear_solver.linesearch
        od_ls.options['maxiter'] = 5
        try:
            prob.run_model()
        finally:
            od_ls.options['maxiter'] = 0
    if verbose:
        page_viewer(prob, od)
    return Engine(
        prob, inputs, _od_outputs(prob).copy(),
        tuple(np.copy(c._ps_guess_cache) for c in _ps_resids(prob)),
        schedules, MappingProxyType(dict(od_bounds)), OD_UNCHECKED_LOWER,
    )
