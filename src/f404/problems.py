"""Sizing the F404: ``design()`` turns ``DesignInputs`` into a solved ``Engine``.

``design()`` wires an ``MPMixedFlowTurbofan`` into a Problem, applies the
design inputs and the initial guesses that get Newton into the right basin,
and solves the DESIGN point (which sizes the engine at dry mil) plus the one
OD point at sea-level static, first at mil power and then at max afterburner.
One engine and one OD topology serve both modes — see
``docs/adr/0001-single-engine-sizing.md`` and ``0002-single-od-topology.md``;
the public API is ``docs/adr/0005-public-python-api.md``.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import math
from types import MappingProxyType
from typing import TYPE_CHECKING, Mapping, Optional

import numpy as np

from f404._constants import (
    BOUND_TOL_FRAC,
    DESIGN_BALANCE_BOUNDS,
    OD_BALANCE_BOUNDS,
    OD_UNCHECKED_LOWER,
    _pycycle_analysis_errors,
    _scalar,
)
from f404.config import (  # noqa: F401 (targets re-exported)
    DRY_DSN_FN, MAX_Tt7, MIL_Tt4, DesignInputs, PlaSchedule,
)
from f404.cycle_spec import (
    CycleSpec,
    ODCommand,
    validate_cycle_spec,
)
from f404.gas_table import out_of_table_pt
from f404.sweep_utils import (
    DECK_COLUMNS,
    INPUT_COLUMNS,
    PLA_INPUT_COLUMNS,
    STATIC_MN,
    _f404_command,
)

if TYPE_CHECKING:
    import openmdao.api as om

MAX_AB_FN = 17691.33  # lbf; SLS max AB at MAX_Tt7 (calibrated to 17,700 lbf on 4.4.1, ADR-0018)

# ── Design-point conditions and component performance ─────────────────────────
DSN_ALT = 0.0   # ft  — sea level static
DSN_MN  = STATIC_MN   # Mach — the sweeps' static Mach, so DESIGN and OD agree (#37)

# MN 0.25 bridges only the jump back to static at each new power level.
_F404_BRIDGE_THRESHOLD = {'alt': 2000, 'dTs': 30, 'power': 100, 'MN': 0.25}


def _zero_col(_prob, _pt):
    return 0.0


def _nan_col(_prob, _pt):
    return float('nan')


def _dsn_eta_burner(prob, _pt):
    return _scalar(prob['burner_eff_ref'])


def _build_f404_design_columns(od_cols):
    cols = dict(od_cols)
    cols['LP_Nmech'] = ('LP_Nmech', 'rpm')
    cols['HP_Nmech'] = ('HP_Nmech', 'rpm')
    cols['FAR_ab'] = _zero_col
    cols['Wf_ab'] = _zero_col
    cols['eta_burner'] = _dsn_eta_burner
    cols['eta_ab'] = _nan_col
    return MappingProxyType(cols)


def default_throttle(top):
    """Four levels down from ``top`` (mil Tt4 or max-AB Tt7), 200 R apart."""
    return [top - 200. * k for k in range(4)]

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


class DesignConvergenceError(RuntimeError):
    """DESIGN Newton failed to converge without saturating any balance bound.

    Subclasses ``RuntimeError`` (changed from ``openmdao.api.AnalysisError``
    in Wave 4 so ``f404`` can run without OpenMDAO; ADR-0016, ADR-0019).
    """


class OffTableError(InfeasibleDesignError):
    """Strict-mode lookup fell outside a gas table or component map bound.

    A subclass of ``InfeasibleDesignError`` (and ``ValueError``) rather than
    ``DesignConvergenceError`` because retrying with a closer guess cannot fix
    an out-of-table lookup.
    """


class AnchorConvergenceError(DesignConvergenceError):
    """SLS dry-mil or max-AB anchor solve failed after a converged ``DESIGN``."""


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
    'HPX':                     ('hp_shaft.HPX', 'hp'),
    'burner_eff_ref':          ('burner_eff_ref', None),
    'burner_eff_B':            ('OD.burner_eff.B', None),
    'ab_eff_ref':              ('OD.ab_eff.eta_ref', None),
    'ab_eff_B':                ('OD.ab_eff.B', None),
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
    from f404.engine_model import saturated_balances

    design_ok = cause is None or _design_converged(prob)
    if design_ok:
        if 'W' in design_bounds:
            non_w = {k: v for k, v in design_bounds.items() if k != 'W'}
            hits = (
                saturated_balances(prob, 'DESIGN', {'W': design_bounds['W']},
                                   tol_frac=BOUND_TOL_FRAC)
                + saturated_balances(prob, 'DESIGN', non_w, tol_frac=_DESIGN_CLIP_TOL)
            )
        else:
            hits = saturated_balances(prob, 'DESIGN', design_bounds, tol_frac=_DESIGN_CLIP_TOL)
    else:
        hits = saturated_balances(prob, 'DESIGN', design_bounds, tol_frac=BOUND_TOL_FRAC)

    if not hits:
        if isinstance(cause, _pycycle_analysis_errors()) and not design_ok:
            raise DesignConvergenceError(
                f"DESIGN did not converge (no balance state at bounds; "
                f"cold-start guess may be outside Newton's basin): {cause}"
            ) from cause
        return

    err_cause = None if design_ok else cause
    saturated = tuple(f'balance.{name}' for name, _, _, _ in hits)
    if (len(hits) == 1 and hits[0][0] == 'W' and hasattr(inputs, 'fn_target')
            and _design_cycle_closed(prob)):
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


_F404_OD_COLUMNS = MappingProxyType(DECK_COLUMNS)
_F404_DESIGN_COLUMNS = _build_f404_design_columns(_F404_OD_COLUMNS)


class F404CycleSpec:
    """Default ``CycleSpec`` for the GE F404 mixed-flow afterburning turbofan."""

    name = 'f404'
    inputs_model = DesignInputs
    schedules_model = PlaSchedule
    modes = ('dry', 'wet')
    supports_pla = True
    design_input_paths = MappingProxyType(dict(DESIGN_INPUT_PATHS))
    od_columns = _F404_OD_COLUMNS
    design_columns = _F404_DESIGN_COLUMNS
    od_unchecked_lower = OD_UNCHECKED_LOWER

    def design_bounds(self, inputs):
        return _scale_w_bounds(DESIGN_BALANCE_BOUNDS, inputs.fn_target)

    def od_bounds(self, inputs):
        return _scale_w_bounds(OD_BALANCE_BOUNDS, inputs.fn_target)

    def build_model(self, inputs, design_bounds, od_bounds):
        from f404.mp_cycle import MPMixedFlowTurbofan

        return MPMixedFlowTurbofan(
            design_bounds=design_bounds, od_bounds=od_bounds,
        )

    def apply_design_inputs(self, prob, inputs, design_bounds):
        _apply_design_inputs(prob, inputs, design_bounds)

    def apply_od_inputs(self, prob, od_pt, inputs, od_bounds):
        _apply_od_inputs(prob, od_pt, inputs, od_bounds)
        prob.set_val(od_pt + '.aug_ctrl.Tt7_cmd', 0., units='degR')   # dry

    def prepare_anchor(self, prob, od_pt, inputs, *, verbose=False):
        _check_max_Tt7_is_wet(prob, od_pt, inputs.max_Tt7)

        dry_outputs = _od_outputs(prob).copy()

        # Go wet, warm-started from dry mil.
        prob.set_val(od_pt + '.aug_ctrl.Tt7_cmd', inputs.max_Tt7, units='degR')
        if verbose:
            print("=" * 60)
            print("Running OD at SLS max AB...")
            print("=" * 60)
        import openmdao.api as om

        try:
            prob.run_model()
        except om.AnalysisError:
            _od_outputs(prob)[:] = dry_outputs
            od_ls = prob.model._get_subsystem(od_pt).nonlinear_solver.linesearch
            od_ls.options['maxiter'] = 5
            try:
                prob.run_model()
            finally:
                od_ls.options['maxiter'] = 0

    def home(self, inputs, mode, schedules=None):
        if mode == 'pla':
            power = schedules.max_ab_pla
        else:
            power = inputs.mil_Tt4 if mode == 'dry' else inputs.max_Tt7
        return {'MN': DSN_MN, 'alt': DSN_ALT, 'dTs': 0., 'power': power}

    def default_throttle(self, inputs, mode):
        top = inputs.mil_Tt4 if mode == 'dry' else inputs.max_Tt7
        return default_throttle(top)

    def bridge_threshold(self, inputs, mode, schedules=None):
        if mode == 'pla':
            dry_slope = (inputs.mil_Tt4 - schedules.idle_Tt4) / (schedules.mil_pla - schedules.idle_pla)
            wet_slope = (inputs.max_Tt7 - schedules.min_ab_Tt7) / (schedules.max_ab_pla - schedules.min_ab_pla)
            return {**_F404_BRIDGE_THRESHOLD, 'power': _F404_BRIDGE_THRESHOLD['power'] / max(dry_slope, wet_slope)}
        return dict(_F404_BRIDGE_THRESHOLD)

    def input_columns(self, mode):
        return list(PLA_INPUT_COLUMNS if mode == 'pla' else INPUT_COLUMNS)

    def power_axis_meta(self, mode):
        if mode == 'pla':
            return ('PLA', 'deg')
        return ('Tt7', 'R') if mode == 'wet' else ('Tt4', 'R')

    def resolve_command(self, power, inputs, mode, schedules=None):
        if mode == 'pla':
            cmd_mode, tt4, tt7 = schedules.resolve(power, inputs)
            return _f404_command(cmd_mode, tt4, tt7, pla=power)
        if mode == 'wet':
            return _f404_command('wet', inputs.mil_Tt4, power)
        return _f404_command('dry', power, 0.0)


F404_CYCLE = F404CycleSpec()


def _default_pycycle_backend():
    # An Engine built without a backend wraps an OpenMDAO Problem, whatever design() defaults to.
    from f404.backend import PyCycleBackend
    return PyCycleBackend()


@dataclass(frozen=True, eq=False)
class Engine:
    """A sized cycle engine, returned by ``design()`` and passed to ``sweep()``.

    Treat an Engine as immutable: change the design through ``design()``.
    Setting a design value on ``prob`` would leave ``inputs`` and ``anchor``
    stale.
    """
    _prob: Optional[om.Problem]
    inputs: object
    anchor: object
    schedules: object
    od_bounds: Mapping[str, tuple[Optional[float], Optional[float]]] = field(
        default_factory=lambda: MappingProxyType(dict(OD_BALANCE_BOUNDS)),
        repr=False,
    )
    od_unchecked_lower: frozenset[str] = field(
        default_factory=lambda: OD_UNCHECKED_LOWER,
        repr=False,
    )
    cycle: CycleSpec = field(default_factory=lambda: F404_CYCLE, repr=False)
    backend: object = field(default_factory=_default_pycycle_backend, repr=False)
    mil_snapshot: Optional[Mapping[str, float]] = field(default=None, repr=False)

    @property
    def prob(self) -> om.Problem:
        """Underlying OpenMDAO ``Problem`` (pyCycle backend only)."""
        return self.backend.get_prob(self)

    def restore_anchor(self):
        """Put the OD point back to SLS max AB, where ``design()`` left it.

        Restores the OD outputs; OD inputs are re-set per point. After any
        ``run_point()`` or ``sweep()``, OD Newton's ``maxiter`` stays at
        ``SWEEP_MAXITER`` (20).
        """
        return self.backend.restore_anchor(self)

    def home(self, mode):
        """The anchor's flight condition, as a sweep point at ``mode``'s top
        power (delegated to ``self.cycle.home``)."""
        return self.cycle.home(self.inputs, mode, self.schedules)


def _subsystem_outputs(prob, name):
    """A subsystem's full output vector as a mutable view."""
    return prob.model._get_subsystem(name)._outputs.asarray()


def _od_outputs(prob):
    """The OD point's full output vector: every implicit Newton state, as a view."""
    return _subsystem_outputs(prob, prob.model.od_pt)


def _validate_cycle_args(cycle, inputs, schedules):
    """Validate ``cycle``, ``inputs``, and ``schedules`` through the cycle's models."""
    validate_cycle_spec(cycle)
    raw_inputs = cycle.inputs_model() if inputs is None else inputs
    validated_inputs = cycle.inputs_model.model_validate(raw_inputs)
    if cycle.schedules_model is None:
        if schedules is not None:
            raise ValueError(f"cycle {cycle.name!r} does not accept schedules")
        validated_schedules = None
    else:
        raw_schedules = cycle.schedules_model() if schedules is None else schedules
        validated_schedules = cycle.schedules_model.model_validate(raw_schedules)
    return validated_inputs, validated_schedules


def _apply_raw_overrides(prob, raw_overrides):
    """Apply raw OpenMDAO-path overrides ``{path: val | (val, units)}``."""
    if not raw_overrides:
        return
    for path, value in raw_overrides.items():
        if isinstance(value, tuple) and len(value) == 2:
            val, units = value
            prob.set_val(path, val, units=units)
        else:
            prob.set_val(path, value)


def _build_problem(cycle, inputs, design_bounds, od_bounds, *, raw_overrides=None):
    """Build, setup, and populate a fresh ``om.Problem`` for ``cycle``."""
    import openmdao.api as om

    prob = om.Problem(reports=False)
    prob.model = mp = cycle.build_model(inputs, design_bounds, od_bounds)
    prob.setup()
    od = mp.od_pt
    cycle.apply_design_inputs(prob, inputs, design_bounds)
    cycle.apply_od_inputs(prob, od, inputs, od_bounds)
    _apply_raw_overrides(prob, raw_overrides)
    return prob, od


def _solve_configured_problem(prob, od, cycle, inputs, schedules, design_bounds, od_bounds,
                              *, verbose=False):
    """Run DESIGN, check feasibility, prepare the OD anchor, and wrap in ``Engine``."""
    import openmdao.api as om

    prob.set_solver_print(level=-1)
    if verbose:
        prob.set_solver_print(level=2, depth=1)
        print("=" * 60)
        print("Running DESIGN (dry mil) + OD at SLS mil...")
        print("=" * 60)
    if prob.model._get_subsystem('DESIGN')._outputs is None:
        prob.final_setup()
    dsn_init = _subsystem_outputs(prob, 'DESIGN').copy()
    od_init = _subsystem_outputs(prob, od).copy()
    try:
        prob.run_model()
    except om.AnalysisError as first_exc:
        # Retry with Armijo backtracking (matching prepare_anchor and SweepRunner)
        # when an undamped initial Newton step overshoots into NaN/non-convergence.
        dsn_ls = getattr(prob.model._get_subsystem('DESIGN').nonlinear_solver, 'linesearch', None)
        od_ls = getattr(prob.model._get_subsystem(od).nonlinear_solver, 'linesearch', None)
        msg = str(first_exc)
        if (
            ('inf' in msg or 'NaN' in msg)
            and dsn_ls is not None
            and 'maxiter' in dsn_ls.options
            and dsn_ls.options['maxiter'] == 0
        ):
            _subsystem_outputs(prob, 'DESIGN')[:] = dsn_init
            _subsystem_outputs(prob, od)[:] = od_init
            dsn_ls.options['maxiter'] = 5
            od_ls_prev = od_ls.options['maxiter'] if (od_ls is not None and 'maxiter' in od_ls.options) else None
            if od_ls_prev is not None:
                od_ls.options['maxiter'] = 5
            try:
                prob.run_model()
            except (om.AnalysisError, RuntimeError) as exc:
                _check_design_feasibility(prob, inputs, cause=exc, design_bounds=design_bounds)
                raise
            finally:
                dsn_ls.options['maxiter'] = 0
                if od_ls_prev is not None:
                    od_ls.options['maxiter'] = od_ls_prev
        else:
            _check_design_feasibility(prob, inputs, cause=first_exc, design_bounds=design_bounds)
            raise
    except RuntimeError as exc:
        _check_design_feasibility(prob, inputs, cause=exc, design_bounds=design_bounds)
        raise
    _check_design_feasibility(prob, inputs, design_bounds=design_bounds)
    oob = out_of_table_pt(prob, 'DESIGN')
    if oob is not None:
        var, val, lo, hi, units = oob
        raise OffTableError(
            f"DESIGN {var} = {val:.4g} {units} is outside the F404 gas table "
            f"[{lo:.4g}, {hi:.4g}] {units} (ADR-0018)."
        )
    if verbose and isinstance(cycle, F404CycleSpec):
        from f404.printer import page_viewer

        page_viewer(prob, 'DESIGN', afterburn=False)
        page_viewer(prob, od)
    mil_snapshot = None
    if isinstance(cycle, F404CycleSpec):
        mil_snapshot = MappingProxyType({
            col: _scalar(prob.get_val(f'{od}.{spec[0]}', units=spec[1]))
            if isinstance(spec, tuple) else _scalar(spec(prob, od))
            for col, spec in cycle.od_columns.items()
        })

    cycle.prepare_anchor(prob, od, inputs, verbose=verbose)
    oob_od = out_of_table_pt(prob, od)
    if oob_od is not None:
        var, val, lo, hi, units = oob_od
        raise OffTableError(
            f"{od} {var} = {val:.4g} {units} is outside the F404 gas table "
            f"[{lo:.4g}, {hi:.4g}] {units} (ADR-0018)."
        )
    if verbose and isinstance(cycle, F404CycleSpec):
        from f404.printer import page_viewer

        page_viewer(prob, od)
    return Engine(
        _prob=prob, inputs=inputs, anchor=_od_outputs(prob).copy(),
        schedules=schedules, od_bounds=MappingProxyType(dict(od_bounds)),
        od_unchecked_lower=cycle.od_unchecked_lower, cycle=cycle,
        mil_snapshot=mil_snapshot,
    )


def design(inputs=None, *, schedules=None, cycle=F404_CYCLE, verbose=False,
           solver='rust', data_dir=None, gas_table=None):
    """Size the engine and solve OD at its anchor condition.

    Parameters
    ----------
    inputs : DesignInputs or cycle.inputs_model or mapping, optional
        Design inputs; a mapping is validated with ``cycle.inputs_model``.
        Defaults to ``cycle.inputs_model()`` (the calibrated F404 for the
        default cycle).
    schedules : PlaSchedule or cycle.schedules_model or mapping, optional
        Off-design schedule attached to the returned ``Engine``. Required to
        be ``None`` when ``cycle.schedules_model`` is ``None``.
    cycle : CycleSpec, optional
        Cycle topology specification (defaults to ``F404_CYCLE``).
    verbose : bool
        Print Newton iterations and the DESIGN/OD result tables.
    solver : {'rust', 'pycycle'}, optional
        Solver backend (default ``'rust'``; ADR-0016). ``'pycycle'`` needs
        ``f404[pycycle]``, and is the only one with ``Engine.prob`` and custom cycles.
    data_dir : path-like, optional
        Directory holding ``air_jeta_f404.gtgas``, ``atm_us1976.json``, and
        ``f404_maps.json`` when ``solver='rust'`` (defaults to ``F404_DATA_DIR``,
        else the packaged tables).
    gas_table : path-like, optional
        Optional ``.gtgas`` override when ``solver='rust'`` (defaults to
        ``F404_GAS_TABLE``).

    Returns
    -------
    Engine
        Left at the cycle's OD anchor state.

    Raises
    ------
    pydantic.ValidationError
        ``inputs`` or ``schedules`` is invalid or has an unknown field.
    InfeasibleDesignError
        DESIGN saturated a balance bound, or a post-DESIGN anchor check failed
        (for F404, ``MaxTt7TooLowError`` when ``inputs.max_Tt7`` is at or below
        the SLS-mil augmentor inlet temperature).
    OffTableError
        Strict-mode lookup fell outside a gas table or component map bound.
    DesignConvergenceError
        DESIGN did not converge without saturating any balance bound.
    AnchorConvergenceError
        SLS dry-mil or max-AB anchor failed after a converged DESIGN.
    openmdao.api.AnalysisError
        OD did not converge after a feasible DESIGN solve on pyCycle.
    """
    from f404.backend import get_backend

    backend = get_backend(solver, data_dir=data_dir, gas_table=gas_table)
    validated_inputs, validated_schedules = _validate_cycle_args(cycle, inputs, schedules)
    return backend.design(
        validated_inputs, schedules=validated_schedules, cycle=cycle, verbose=verbose,
    )


def _solve_pycycle(inputs, verbose, schedules, *, cycle=F404_CYCLE):
    """Internal pyCycle ``design()`` implementation (used by ``PyCycleBackend``)."""
    design_bounds = cycle.design_bounds(inputs)
    od_bounds = cycle.od_bounds(inputs)
    prob, od = _build_problem(cycle, inputs, design_bounds, od_bounds)
    return _solve_configured_problem(
        prob, od, cycle, inputs, schedules, design_bounds, od_bounds,
        verbose=verbose,
    )


def _solve(inputs, verbose, schedules, *, cycle=F404_CYCLE,
           solver='rust', data_dir=None, gas_table=None):
    """Internal ``design()`` wrapper dispatching through ``get_backend()``."""
    from f404.backend import get_backend

    backend = get_backend(solver, data_dir=data_dir, gas_table=gas_table)
    return backend.design(
        inputs, schedules=schedules, cycle=cycle, verbose=verbose,
    )
