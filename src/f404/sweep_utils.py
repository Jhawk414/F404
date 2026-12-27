"""
Sweep utilities for F404 cycle deck generation.

Provides:
- build_snake_sweep(): Generates an ordered sweep matrix with snake-pattern traversal
- generate_bridge_points(): Creates intermediate points for smooth solver transitions
- extract_od_results(): Pulls key performance outputs from a converged OD solution
- SweepRunner: Orchestrates the full sweep loop with warm-starting and bridge points
"""
import logging
import math

import numpy as np

from f404._constants import (
    OD_BALANCE_BOUNDS,
    OD_UNCHECKED_LOWER,
    _pycycle_analysis_errors,
    _scalar,
)
from f404.cycle_spec import ODCommand, extract_columns
from f404.deck import Deck
from f404.gas_table import out_of_table_pt

log = logging.getLogger(__name__)


class SweepConfigurationError(Exception):
    """The sweep is wired wrong — as distinct from a point failing to converge.

    Deliberately not a RuntimeError: _run_point treats RuntimeError as a
    failed point and carries on, which is right for a singular Jacobian and
    wrong for a model that no longer matches the tables here.
    """

# Flight Mach for "static": 0 itself gives NaN residuals in the flow solve.
STATIC_MN = 0.001

# Burner/afterburner exit temperature must be within this many degR of the
# requested target for the run to count as a real solution.
_TARGET_TOL_DEGR = 5.0

# OD Newton iteration cap for every sweep solve (fast, safe, bridge). In the
# default sweep, converged attempts take at most 15 iterations and the rest
# run to any cap, so a higher one only makes failures slower (ADR-0003, #40).
# The model's own default (50) still applies to design()'s cold solve.
SWEEP_MAXITER = 20


def build_snake_sweep(alts, dTs_values, powers, machs=(STATIC_MN,)):
    """
    Build an ordered sweep matrix using a snake (boustrophedon) pattern.

    At each altitude, dTs is swept in alternating directions, and at each
    Mach the whole altitude/dTs block is, so that consecutive points are
    always neighbors — minimizing jumps that can cause Newton solver
    convergence issues. With one Mach this is the original order.

    Ordering (outermost → innermost):
        power → Mach → altitude (snake) → dTs (snake)

    Parameters
    ----------
    alts : array-like
        Altitudes in ft, sorted ascending.
    dTs_values : array-like
        Delta-ISA temperature offsets in degR, sorted ascending.
    powers : array-like
        Power levels (Tt4 in degR), ordered as desired (e.g. high → low).
    machs : array-like
        Flight Mach numbers, sorted ascending. Below ``STATIC_MN`` (0
        included) is flown at ``STATIC_MN``, once.

    Returns
    -------
    list of dict
        Each entry: {'MN': float, 'alt': float, 'dTs': float, 'power': float}
        Ordered for minimal inter-point jumps.
    """
    machs = list(dict.fromkeys(max(float(mn), STATIC_MN) for mn in machs))
    flight = []
    for i, mn in enumerate(machs):
        block = []
        for j, alt in enumerate(alts):
            # Reverse dTs direction on odd altitude indices (snake)
            dTs_ordered = dTs_values if (j % 2 == 0) else dTs_values[::-1]
            block += [(mn, alt, dTs) for dTs in dTs_ordered]
        flight += block if (i % 2 == 0) else block[::-1]
    return [{'MN': mn, 'alt': float(alt), 'dTs': float(dTs), 'power': float(power)}
            for power in powers for mn, alt, dTs in flight]


def generate_bridge_points(pt_from, pt_to, n_steps):
    """
    Linearly interpolate bridge points between two sweep conditions.

    Bridge points help the Newton solver transition across large jumps
    in altitude or temperature. Their results are discarded — they exist
    solely to provide a warm-start path.

    Parameters
    ----------
    pt_from : dict
        Starting point {'MN', 'alt', 'dTs', 'power'}.
    pt_to : dict
        Target point, with the same keys.
    n_steps : int
        Number of intermediate steps (not including from/to).

    Returns
    -------
    list of dict
        Intermediate points, excluding pt_from and pt_to.
    """
    return [{key: a + k / (n_steps + 1) * (pt_to[key] - a) for key, a in pt_from.items()}
            for k in range(1, n_steps + 1)]


# Leading deck columns: what was asked of each point, so a failed point still
# has a row (#27). T4_cmd/T7_cmd are the commanded burner and augmentor exit
# temperatures; T7_cmd 0 is dry. PLA sweeps insert PLA ahead of T4_cmd so
# temperature-driven decks stay byte-identical (ADR-0006).
INPUT_COLUMNS = ['mode', 'converged', 'alt', 'dTs', 'MN', 'T4_cmd', 'T7_cmd']
PLA_INPUT_COLUMNS = ['mode', 'converged', 'alt', 'dTs', 'MN', 'PLA', 'T4_cmd', 'T7_cmd']

def solver_diagnostics(prob, pt, bounds, unchecked_lower=()):
    """Capture Newton iterations, residual norm, and bound hits for subsystem ``pt``."""
    newton_iters = None
    final_residual = float('nan')
    try:
        sub = prob.model._get_subsystem(pt)
        iters = getattr(sub.nonlinear_solver, '_iter_count', None)
        newton_iters = None if iters is None else int(iters)
        if hasattr(sub, '_residuals'):
            final_residual = float(sub._residuals.get_norm())
    except (AttributeError, KeyError, ValueError, TypeError):
        pass
    try:
        from f404.engine_model import saturated_balances

        hits = saturated_balances(prob, pt, bounds, unchecked_lower=unchecked_lower)
        bound_clipped = ','.join(f'balance.{h[0]}' for h in hits) or None
    except (AttributeError, KeyError, ValueError, TypeError):
        bound_clipped = None
    return {
        'newton_iters': newton_iters,
        'final_residual': final_residual,
        'bound_clipped': bound_clipped,
    }


def _f404_opr(prob, pt):
    return _scalar(prob[f'{pt}.fan.PR'] * prob[f'{pt}.hpc.PR'])


def _is_wet_augmentor(prob, pt):
    cmd = _scalar(prob.get_val(f'{pt}.aug_ctrl.Tt7_cmd', units='degR'))
    t_in = _scalar(prob.get_val(f'{pt}.mixer_duct.Fl_O:tot:T', units='degR'))
    return cmd > t_in


def _f404_eta_ab(prob, pt):
    """Afterburner combustion efficiency when wet; NaN (blank in CSV) when dry."""
    return _scalar(prob[f'{pt}.ab_eff.eta']) if _is_wet_augmentor(prob, pt) else float('nan')


def _f404_command(mode, tt4, tt7, *, pla=None):
    """Build the F404 ``ODCommand`` for a resolved ``(mode, tt4, tt7)`` point."""
    targets = [('burner.Fl_O:tot:T', float(tt4), 'degR', _TARGET_TOL_DEGR)]
    positive_checks = [('burner_eff.eta', 'eff_range')]
    if mode == 'wet':
        targets.append(('afterburner.Fl_O:tot:T', float(tt7), 'degR', _TARGET_TOL_DEGR))
        positive_checks.append(('ab_eff.eta', 'eff_range'))
    row_fields = {'T4_cmd': float(tt4), 'T7_cmd': float(tt7)}
    if pla is not None:
        row_fields['PLA'] = float(pla)
    return ODCommand(
        mode=mode,
        writes=(
            ('balance.rhs:FAR_core', float(tt4), 'degR'),
            ('aug_ctrl.Tt7_cmd', float(tt7), 'degR'),
        ),
        targets=tuple(targets),
        row_fields=row_fields,
        positive_checks=tuple(positive_checks),
    )


# Deck output columns read straight off the OD point: name -> (path under the
# point, units) or a callable (prob, pt) -> float, blank on a failed point.
# The first block is the original performance schema, in its original order;
# the rest add the station data that downstream work reads: augmentor inlet
# (#33), compressor operating point and stall margin (#8), turbine exit
# temperatures (T5 is the F404's T5.6 control temperature), and the nozzle
# inlet and exit states a method-of-characteristics nozzle tool needs.
DECK_COLUMNS = {
    'Fn':       ('perf.Fn', 'lbf'),
    'Fg':       ('perf.Fg', 'lbf'),
    'TSFC':     ('perf.TSFC', None),
    'W':        ('balance.W', 'lbm/s'),
    'BPR':      ('balance.BPR', None),
    'FAR_core': ('balance.FAR_core', None),
    'FAR_ab':   ('balance.FAR_ab', None),
    'OPR':      _f404_opr,  # fan PR x HPC PR
    'fan_PR':   ('fan.PR', None),
    'hpc_PR':   ('hpc.PR', None),
    'hpt_PR':   ('hpt.PR', None),
    'lpt_PR':   ('lpt.PR', None),
    'T4':       ('burner.Fl_O:tot:T', 'degR'),
    'T7':       ('afterburner.Fl_O:tot:T', 'degR'),
    'LP_Nmech': ('balance.LP_Nmech', 'rpm'),
    'HP_Nmech': ('balance.HP_Nmech', 'rpm'),
    'Wf_core':  ('burner.Wfuel', 'lbm/s'),
    'Wf_ab':    ('afterburner.Wfuel', 'lbm/s'),
    'A8':       ('mixed_nozz.Throat:stat:area', 'inch**2'),

    'Ps_amb':   ('fc.Fl_O:stat:P', 'psi'),
    'F_ram':    ('inlet.F_ram', 'lbf'),
    'Tt2':      ('inlet.Fl_O:tot:T', 'degR'),
    'Pt2':      ('inlet.Fl_O:tot:P', 'psi'),
    'fan_Rline': ('fan.map.RlineMap', None),
    'fan_Nc':   ('fan.Nc', 'rpm'),
    'fan_Wc':   ('fan.Wc', 'lbm/s'),
    'fan_eff':  ('fan.eff', None),
    'fan_SMN':  ('fan.SMN', None),
    'fan_SMW':  ('fan.SMW', None),
    'hpc_Rline': ('hpc.map.RlineMap', None),
    'hpc_Nc':   ('hpc.Nc', 'rpm'),
    'hpc_Wc':   ('hpc.Wc', 'lbm/s'),
    'hpc_eff':  ('hpc.eff', None),
    'hpc_SMN':  ('hpc.SMN', None),
    'hpc_SMW':  ('hpc.SMW', None),
    'Tt3':      ('hpc.Fl_O:tot:T', 'degR'),
    'Pt3':      ('hpc.Fl_O:tot:P', 'psi'),
    'Tt45':     ('hpt.Fl_O:tot:T', 'degR'),
    'Tt5':      ('lpt.Fl_O:tot:T', 'degR'),
    'Pt5':      ('lpt.Fl_O:tot:P', 'psi'),
    'Tt6':      ('afterburner.Fl_I:tot:T', 'degR'),
    'Pt6':      ('afterburner.Fl_I:tot:P', 'psi'),
    'MN6':      ('afterburner.Fl_I:stat:MN', None),
    'ab_dPqP':  ('afterburner.dPqP', None),
    'eta_burner': ('burner_eff.eta', None),
    'eta_ab':   _f404_eta_ab,
    'Pt7':      ('afterburner.Fl_O:tot:P', 'psi'),
    'W7':       ('afterburner.Fl_O:stat:W', 'lbm/s'),
    'gamma7':   ('afterburner.Fl_O:tot:gamma', None),
    'R7':       ('afterburner.Fl_O:tot:R', 'ft*lbf/(lbm*degR)'),
    'nozz_PR':  ('mixed_nozz.PR', None),
    'A9':       ('mixed_nozz.Fl_O:stat:area', 'inch**2'),
    'MN9':      ('mixed_nozz.Fl_O:stat:MN', None),
    'Ps9':      ('mixed_nozz.Fl_O:stat:P', 'psi'),
    'V9':       ('mixed_nozz.Fl_O:stat:V', 'ft/s'),
}

# Extra F404 outputs for studio studies and calibration; not written to decks.
F404_STUDIO_COLUMNS = {
    'Ps3':      ('hpc.Fl_O:stat:P', 'psi'),
}

# Why a point failed: an exception name, 'bound:<state>' or 'target'. Last
# column, blank when converged.
FAILURE_COLUMN = 'failure'

# Optional per-point solver diagnostics emitted when SweepRunner(diagnostics=True).
DIAGNOSTIC_COLUMNS = ['newton_iters', 'final_residual', 'bound_clipped', 'bridge_failed']


def extract_od_results(prob, pt, columns=None):
    """
    Extract the deck row from a converged OD solution.

    Parameters
    ----------
    prob : openmdao.api.Problem
        The solved problem.
    pt : str
        Point name (e.g. 'OD').
    columns : mapping, optional
        Column spec mapping ``{name: (rel_path, units) | callable}``.
        Defaults to ``DECK_COLUMNS``.

    Returns
    -------
    dict
        Performance results, in ``columns`` order.
    """
    return extract_columns(prob, pt, DECK_COLUMNS if columns is None else columns)


def _normalize_command(result):
    """Accept either an ``ODCommand`` or a legacy ``(mode, tt4, tt7)`` tuple."""
    if isinstance(result, ODCommand):
        return result
    mode, tt4, tt7 = result
    return _f404_command(mode, tt4, tt7)


class SweepRunner:
    """
    Runs a sequential OD sweep on a configured, design-converged problem.

    The solver state from the previous point carries over to the next
    (warm-starting). When the jump between consecutive points exceeds
    a threshold, bridge points are automatically inserted and discarded.

    Parameters
    ----------
    prob : openmdao.api.Problem
        Problem with DESIGN already converged via prob.run_model().
    od_pt : str
        Name of the OD point to drive, e.g. ``mp.od_pt``.
    command : callable
        Maps a sweep point's ``power`` value to ``(mode, Tt4_cmd, Tt7_cmd)``.
    power_label : str
        Label printed in progress lines (e.g. ``'Tt4'``, ``'Tt7'``, ``'PLA'``).
    power_unit : str
        Unit printed after ``power_label`` (e.g. ``'R'`` or ``'deg'``).
    pla_column : bool
        If True, record ``PLA`` in each row using ``PLA_INPUT_COLUMNS``.
    verbose : bool
        Print a progress line per sweep and bridge point.
    bounds : mapping, optional
        OD balance bounds ``{name: (lower, upper)}``. Defaults to
        ``OD_BALANCE_BOUNDS``.
    unchecked_lower : iterable of str, optional
        Balance names whose lower bound is not treated as saturation.
        Defaults to ``OD_UNCHECKED_LOWER``.
    """

    def __init__(self, prob, od_pt, command, *, power_label='power',
                 power_unit='R', pla_column=False, verbose=True,
                 bounds=None, unchecked_lower=None,
                 od_columns=None, input_columns=None, diagnostics=False):
        self.prob = prob
        self.od_pt = od_pt
        self._command = command
        self._power_label = power_label
        self._power_unit = power_unit
        self._pla_column = pla_column
        self._print = print if verbose else (lambda *args, **kwargs: None)
        self._bounds = OD_BALANCE_BOUNDS if bounds is None else bounds
        self._unchecked_lower = (
            OD_UNCHECKED_LOWER if unchecked_lower is None else frozenset(unchecked_lower)
        )
        self._od_columns = DECK_COLUMNS if od_columns is None else od_columns
        self._input_columns = (
            (PLA_INPUT_COLUMNS if pla_column else INPUT_COLUMNS)
            if input_columns is None else list(input_columns)
        )
        self._diagnostics = bool(diagnostics)
        # Snapshot of the most recently converged OD state — used to restore a
        # clean warm-start before retrying a failed point with safe linesearch.
        self._last_good_state = None

    def _capture_diagnostics(self, *, bridge_failed=False):
        """Read Newton iteration count, residual norm, and bound hits before rollback."""
        diag = solver_diagnostics(
            self.prob, self.od_pt, self._bounds, unchecked_lower=self._unchecked_lower,
        )
        diag['bridge_failed'] = bool(bridge_failed)
        return diag

    def _od_newton(self):
        """Get the OD subsystem's Newton solver."""
        return self.prob.model._get_subsystem(self.od_pt).nonlinear_solver

    def _set_linesearch_mode(self, mode):
        """Toggle linesearch backtracking on the OD Newton.

        'fast' (maxiter=0): no Armijo backtracking — fast path.
        'safe' (maxiter=5): up to 5 Armijo backtracks — robust fallback for
                            points that fail with the fast linesearch.
        """
        ls = self._od_newton().linesearch
        if ls is not None and 'maxiter' in ls.options:
            ls.options['maxiter'] = 0 if mode == 'fast' else 5

    def _snapshot_state(self):
        """Capture the FULL OD output vector (all implicit Newton states).

        A previous version of this code snapshotted only a dozen named primary
        balance states (W, BPR, FAR_core, etc.).  That's insufficient: pyCycle
        has many nested implicit states inside its sub-components — every
        Nozzle/Mixer has a `staticMN.ps_resid` with an implicit Ps state, every
        compressor/turbine has internal map states, etc.  When Newton failed
        at a cold corner, those sub-Newton states were left at exploded values,
        and a partial restore of just the primary states left the model in an
        inconsistent state that immediately blew up gamma to non-physical
        values on the next run.

        Snapshotting `_outputs.asarray()` captures the entire OD subsystem's
        output vector, which contains every implicit Newton state in one shot.
        """
        od_group = self.prob.model._get_subsystem(self.od_pt)
        return od_group._outputs.asarray().copy()

    def _restore_state(self, snap):
        """Restore the full OD output vector captured by _snapshot_state."""
        od_group = self.prob.model._get_subsystem(self.od_pt)
        od_group._outputs.asarray()[:] = snap

    def _set_od_conditions(self, cond):
        """Set a sweep point's flight conditions and power level on the OD point.

        Returns an ``ODCommand``.
        """
        pt = self.od_pt
        self.prob.set_val(f'{pt}.fc.alt', cond['alt'], units='ft')
        self.prob.set_val(f'{pt}.fc.dTs', cond['dTs'], units='degR')
        self.prob.set_val(f'{pt}.fc.MN', cond['MN'])
        cmd = _normalize_command(self._command(cond['power']))
        for rel_path, value, units in cmd.writes:
            self.prob.set_val(f'{pt}.{rel_path}', value, units=units)
        return cmd

    def _state_at_bounds(self):
        """Return the first OD BalanceComp state at/near its bound, else None.

        Newton can satisfy `_iter_count < maxiter` while the state is clipped
        at a BalanceComp lower/upper bound — producing a residual minimum
        that's not a real solution. Bound saturation is the dead-giveaway.
        """
        try:
            from f404.engine_model import saturated_balances

            hits = saturated_balances(
                self.prob, self.od_pt, self._bounds,
                unchecked_lower=self._unchecked_lower,
            )
        except Exception as err:
            raise SweepConfigurationError(
                f"Cannot read OD balance state on '{self.od_pt}' while checking "
                f"for bound saturation ({type(err).__name__}: {err}). "
                f"Check OD_BALANCE_BOUNDS / Engine.od_bounds."
            ) from err
        return f'balance.{hits[0][0]}' if hits else None

    def _target_met(self, target):
        """Verify every post-solve target declared by ``target``.

        ``target`` is an ``ODCommand`` or legacy ``(mode, Tt4_cmd, Tt7_cmd)`` tuple.
        """
        pt = self.od_pt
        cmd = _normalize_command(target)
        for rel_path, expected, units, abs_tol in cmd.targets:
            try:
                val = _scalar(self.prob.get_val(f'{pt}.{rel_path}', units=units))
            except Exception:
                return False
            if not (abs(val - expected) <= abs_tol):
                return False
        return True

    def _run_bridge(self):
        """Run a bridge point; True if its state is a usable warm start.

        Bridges exist only to warm-start Newton toward the next real sweep
        point, so they skip the target check. A bridge that doesn't converge
        within the cap, or ends at a bound, returns False and the caller
        rolls it back. Partial progress used to be kept, but in the default
        sweep no point that converged had depended on it (ADR-0003).
        """
        try:
            self.prob.run_model()
        except (RuntimeError, *_pycycle_analysis_errors()) as err:
            log.warning("Bridge point failed (%s): %s", type(err).__name__, err)
            return False
        return not self._state_at_bounds()

    def _run_point(self, target=None):
        """Run the model. Return None if Newton actually converged, else why not.

        Three independent checks must pass:
          1. prob.run_model() didn't raise (Newton hit atol/rtol).
          2. No BalanceComp state is clipped at its lower/upper bound.
          3. The burner/AB exit temps match the requested power target.

        ``target`` may be None — in that case the target check is skipped.

        RuntimeError is caught alongside AnalysisError because a sufficiently
        degenerate point doesn't fail in Newton at all — it fails underneath
        it, in the linear solve, where DirectSolver raises RuntimeError for a
        singular or rank-deficient Jacobian. That is still just one bad point;
        letting it propagate would abandon an entire multi-hundred-point sweep
        over a corner the deck is expected to lose anyway.

        Only those two. Everything else propagates: a mistyped variable or a
        drifted bounds table raises KeyError, TypeError or
        SweepConfigurationError, none of which describe a point that merely
        failed to converge, and all of which should stop the run rather than
        be recorded as 264 unexplained failures.
        """
        try:
            self.prob.run_model()
        except (RuntimeError, *_pycycle_analysis_errors()) as err:
            # Warning, not debug: this is the only record that a point failed
            # for a reason other than "Newton ran out of iterations", and a
            # burst of them across every point is the signature of a real
            # problem rather than a hard corner.
            log.warning("Point failed (%s): %s", type(err).__name__, err)
            return type(err).__name__
        saturated = self._state_at_bounds()
        if saturated:
            return f'bound:{saturated}'
        if target is not None:
            if not self._target_met(target):
                return 'target'
            cmd = _normalize_command(target)
            for rel_path, failure_tag in cmd.positive_checks:
                val = _scalar(self.prob[f'{self.od_pt}.{rel_path}'])
                if not (math.isfinite(val) and val > 0.0):
                    return failure_tag
        if out_of_table_pt(self.prob, self.od_pt) is not None:
            return 'table_range'
        return None

    def run_sweep(self, sweep_points, bridge_threshold=None, max_bridge_steps=5,
                  start=None):
        """
        Execute the sweep, collecting results for each real (non-bridge) point.

        Parameters
        ----------
        sweep_points : list of dict
            Ordered sweep points from build_snake_sweep().
            Each dict has keys: 'MN', 'alt', 'dTs', 'power'.
        bridge_threshold : dict, optional
            Max allowed jump per variable before bridge points are inserted.
            Example: {'alt': 5000, 'dTs': 30, 'MN': 0.25}
            Defaults to {'alt': 5000, 'dTs': 30} if not provided.
        max_bridge_steps : int
            Number of intermediate bridge points when threshold is exceeded.
        start : dict, optional
            The condition the problem's current OD state was solved at, with
            the same keys as a sweep point. The first point is then bridged
            from it like any other; without it the first point is not.

        Returns
        -------
        Deck
            One row per sweep point, failed ones included: ``INPUT_COLUMNS``,
            then ``DECK_COLUMNS`` (blank where the point failed), then
            ``FAILURE_COLUMN``.
        """
        if bridge_threshold is None:
            bridge_threshold = {'alt': 5000, 'dTs': 30}

        self._od_newton().options['maxiter'] = SWEEP_MAXITER
        results = []
        prev_pt = start
        power_label, power_unit = self._power_label, self._power_unit
        n_total = len(sweep_points)

        if self._last_good_state is None:
            # Anchor the fallback on the state we were handed. The problem
            # arrives with OD converged at design conditions (see
            # problems.design), which is a
            # perfectly good warm start. Without this, a failure before the
            # first success has nothing to restore from, so the model stays in
            # whatever state Newton abandoned and every later point
            # warm-starts from it — one bad point at the head of the sweep
            # takes the entire deck with it.
            self._last_good_state = self._snapshot_state()

        for i, pt_cond in enumerate(sweep_points):
            bridge_failed = False
            # Check if bridge points are needed
            if prev_pt is not None:
                needs_bridge = any(abs(pt_cond[key] - prev_pt[key]) > limit
                                   for key, limit in bridge_threshold.items())
                if needs_bridge:
                    bridges = generate_bridge_points(prev_pt, pt_cond, max_bridge_steps)
                    for j, bp in enumerate(bridges, 1):
                        self._print(f"  [BRIDGE {j}/{len(bridges)}] alt={bp['alt']:6.0f} ft  "
                              f"dTs={bp['dTs']:+5.1f} R  MN={bp['MN']:.3f}  "
                              f"{power_label}={bp['power']:6.1f} {power_unit}")
                        self._set_od_conditions(bp)
                        bridge_ok = self._run_bridge()
                        if not bridge_ok:
                            bridge_failed = True
                            if self._last_good_state is not None:
                                # Hard failure (bound saturation / NaN) — restore
                                # so the next bridge doesn't inherit blown-up state.
                                self._restore_state(self._last_good_state)

            # Run the actual sweep point — fast linesearch first, fall back to
            # safe (Armijo backtracking) only if the fast attempt diverges.
            self._print(f"  [SWEEP  {i+1:3d}/{n_total}] alt={pt_cond['alt']:6.0f} ft  "
                  f"dTs={pt_cond['dTs']:+5.1f} R  MN={pt_cond['MN']:.3f}  "
                  f"{power_label}={pt_cond['power']:6.1f} {power_unit}", end="", flush=True)
            cmd = self._set_od_conditions(pt_cond)

            self._set_linesearch_mode('fast')
            failure = self._run_point(target=cmd)
            mode_used = 'fast'

            if failure:
                # Restore last known-good state (Newton may have left NaNs/junk
                # in the state vector) and retry with safe linesearch.
                if self._last_good_state is not None:
                    self._restore_state(self._last_good_state)
                self._set_od_conditions(pt_cond)
                self._set_linesearch_mode('safe')
                failure = self._run_point(target=cmd)
                self._set_linesearch_mode('fast')  # restore default for next point
                mode_used = 'safe'

            row = {'mode': cmd.mode,
                   'converged': failure is None, 'alt': pt_cond['alt'],
                   'dTs': pt_cond['dTs'], 'MN': pt_cond['MN'],
                   **cmd.row_fields, FAILURE_COLUMN: failure}
            if self._pla_column and 'PLA' not in row:
                row['PLA'] = pt_cond['power']
            if self._diagnostics:
                row.update(self._capture_diagnostics(bridge_failed=bridge_failed))
            results.append(row)
            if failure is None:
                row.update(extract_od_results(self.prob, self.od_pt, self._od_columns))
                self._last_good_state = self._snapshot_state()
                tag = "" if mode_used == 'fast' else " (safe)"
                self._print(f"  → converged{tag}")
            else:
                # Both attempts failed — restore last-good state so the next
                # sweep point doesn't warm-start from corrupted state and
                # cascade more false convergences.
                if self._last_good_state is not None:
                    self._restore_state(self._last_good_state)
                self._print(f"  → FAILED ({failure})")
                log.warning("Point did not converge: MN=%.3f alt=%.0f dTs=%.1f power=%.0f",
                            pt_cond['MN'], pt_cond['alt'], pt_cond['dTs'], pt_cond['power'])

            prev_pt = pt_cond

        input_cols = self._input_columns
        extra_cols = DIAGNOSTIC_COLUMNS if self._diagnostics else []
        float_cols = set(self._od_columns) | (set(input_cols) - {'mode', 'converged'})
        if self._diagnostics:
            float_cols.add('final_residual')
        deck = Deck.from_rows(
            results,
            columns=input_cols + list(self._od_columns) + [FAILURE_COLUMN] + extra_cols,
            float_columns=float_cols,
        )
        log.info("Sweep complete: %d / %d points converged",
                 int(np.sum(deck['converged'])), len(deck))
        return deck
