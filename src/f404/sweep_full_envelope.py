"""
Off-design runs of a sized engine: one point, one mode, or the full deck.

The engine is sized once (DESIGN at SLS dry mil, ``problems.design()``) and
every OD run below starts from its SLS max-AB anchor on the one OD point.

Dry mode
--------
  - afterburner dry (Tt7 command 0); ``throttle`` is the Tt4 target (degR)

Wet mode
--------
  - FAR_ab balance drives T7 to target; ``throttle`` is Tt7 (degR)
  - Tt4 is held at the engine's mil_Tt4
  - A8 is set by the nozzle schedule (gas generator held where dry put it)
  - Thrust is an output, not a target

Usage (see f404.cli for the full flag set):
    f404 sweep                       # both modes, default grid
    f404 sweep --mode dry            # dry sweep only
    f404 sweep --mode wet --alt 0,10000,1000 --out decks/run1
"""
import logging
import time
import warnings
from pathlib import Path

import numpy as np
from openmdao.utils.om_warnings import SolverWarning

from f404.config import DesignInputs, PlaSchedule, axis
from f404.deck import Deck
from f404.problems import F404_CYCLE, MAX_Tt7, MIL_Tt4, default_throttle, design
from f404.sweep_utils import build_snake_sweep, STATIC_MN, SweepRunner

# ── Default sweep grid (shared by both modes) ────────────────────────────────
# Static to high subsonic; the inlet's fixed ram recovery is subsonic only.
DEFAULT_MACHS = [STATIC_MN, 0.2, 0.4, 0.6, 0.8, 0.95]
# Crawl-walk-run scope: low altitudes.
DEFAULT_ALTS = [0., 2500., 5000.]              # ft — 3 pts
# dTs ordering: anchor at 0 (matches OD verification), walk hot first
# (+10..+50), then jump to cold side (-10..-50). Bridge logic handles
# the +50 → -10 jump within each alt level.
DEFAULT_DTS = [0., 10., 20., 30., 40., 50.,
               -10., -20., -30., -40., -50.]   # 11 pts, hot-first



# The default engine's grids: Tt4 3100 -> 2500 R, Tt7 3584.20 -> 2984.20 R.
DEFAULT_DRY_POWERS = default_throttle(MIL_Tt4)   # Tt4, degR
DEFAULT_WET_POWERS = default_throttle(MAX_Tt7)   # Tt7, degR

MAX_BRIDGE_STEPS = 5

def write_deck_csv(deck, path):
    """Write a cycle-deck ``Deck`` to CSV at full float64 precision.

    The single writer for every deck (dry, wet, combined). Every float is
    written as its shortest round-trip repr, so a re-read deck is bit-identical
    to the solve. Deck-to-deck comparisons (spikes, PR proof) then measure the
    model rather than the rounding.
    """
    deck.to_csv(path)


def configure_runtime():
    """Quiet the expected solver noise and set up logging.

    Called from main() rather than at import so that importing this module
    (tests, other drivers) doesn't reconfigure the host's logging or warnings.
    """
    warnings.filterwarnings('ignore', category=RuntimeWarning)
    warnings.filterwarnings('ignore', category=SolverWarning)

    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')


def sweep(engine, *, mode=None, mach=DEFAULT_MACHS, alt=DEFAULT_ALTS, dts=DEFAULT_DTS,
          throttle=None, pla=None, out_dir=None, verbose=False, diagnostics=False):
    """Sweep a sized engine over flight conditions and throttle or PLA.

    Parameters
    ----------
    engine : Engine
        From ``design()``. Always uses the backend and tables stored on ``engine``.
    mode : str, optional
        One of ``engine.cycle.modes`` when sweeping ``throttle`` (may be
        omitted for single-mode cycles); must be None when sweeping ``pla``.
    mach, alt, dts, throttle, pla : list of float, float, or range string
        The axes, validated as for the CLI and YAML (``config.axis``):
        Mach ascending, alt ascending, dts non-negative ascending then negative
        descending, throttle/pla descending.
    out_dir : path-like, optional
        Write ``cycle_deck_<mode>.csv`` (or ``cycle_deck_pla.csv`` for PLA) here.
    verbose : bool
        Print progress lines.
    diagnostics : bool
        Include solver diagnostic columns (``newton_iters``, ``final_residual``,
        ``bound_clipped``, ``bridge_failed``).

    Returns
    -------
    Deck
        One row per point, failed ones included.
    """
    if engine is None:
        from f404.backend import PyCycleBackend
        return PyCycleBackend().sweep(
            engine, mode=mode, mach=mach, alt=alt, dts=dts, throttle=throttle,
            pla=pla, out_dir=out_dir, verbose=verbose, diagnostics=diagnostics,
        )
    return engine.backend.sweep(
        engine, mode=mode, mach=mach, alt=alt, dts=dts, throttle=throttle,
        pla=pla, out_dir=out_dir, verbose=verbose, diagnostics=diagnostics,
    )


def _sweep_pycycle(engine, *, mode=None, mach=DEFAULT_MACHS, alt=DEFAULT_ALTS, dts=DEFAULT_DTS,
                   throttle=None, pla=None, out_dir=None, verbose=False, diagnostics=False):
    """Internal pyCycle ``sweep()`` implementation."""
    """Sweep a sized engine over flight conditions and throttle or PLA.

    Parameters
    ----------
    engine : Engine
        From ``design()``. Restored to its anchor state first, so earlier
        calls don't steer the result. Afterwards ``engine.prob`` is solved at
        the last point only if that point converged.
    mode : str, optional
        One of ``engine.cycle.modes`` when sweeping ``throttle`` (may be
        omitted for single-mode cycles); must be None when sweeping ``pla``.
    mach, alt, dts, throttle, pla : list of float, float, or range string
        The axes, validated as for the CLI and YAML (``config.axis``):
        Mach ascending, alt ascending, dts hot then cold, throttle/pla descending.
        ``throttle`` and ``pla`` are mutually exclusive. ``throttle`` defaults
        to ``engine.cycle.default_throttle(engine.inputs, mode)``. ``pla`` is
        GE engine-level PLA in deg (ADR-0006) on cycles with ``supports_pla``.
    out_dir : path-like, optional
        Write ``cycle_deck_<mode>.csv`` (or ``cycle_deck_pla.csv`` for PLA)
        here; nothing is written if None.
    verbose : bool
        Print a line per point.

    Returns
    -------
    Deck
        One row per point, failed ones included:
        ``engine.cycle.input_columns(mode)``, then ``engine.cycle.od_columns``
        (blank where the point failed), then ``failure``.
    """
    if pla is not None:
        if throttle is not None:
            raise ValueError("throttle and pla are mutually exclusive")
        if mode is not None:
            raise ValueError("mode cannot be combined with pla; pla selects dry/wet automatically")
        cycle = engine.cycle
        if not cycle.supports_pla:
            raise ValueError(f"cycle {cycle.name!r} does not support PLA sweeps")
        pla_vals = axis(pla, 'pla')
        for angle in pla_vals:
            cycle.resolve_command(angle, engine.inputs, 'pla', engine.schedules)
        cycle_mode = 'pla'
        home = engine.home(cycle_mode)
        points = build_snake_sweep(
            axis(alt, 'alt'), axis(dts, 'dts'), pla_vals, axis(mach, 'mach'))
        label, deck_name = 'PLA', 'cycle_deck_pla.csv'
        pla_column = True
    else:
        cycle = F404_CYCLE if engine is None else engine.cycle
        if mode is None and len(cycle.modes) == 1:
            mode = cycle.modes[0]
        if mode not in cycle.modes:
            raise ValueError(f"mode must be one of {cycle.modes}, got {mode!r}")
        cycle_mode = mode
        # The anchor's condition at this mode's top power. The default grids
        # start here, so their first point needs no bridge.
        home = engine.home(cycle_mode)
        powers = cycle.default_throttle(engine.inputs, cycle_mode) if throttle is None else throttle
        points = build_snake_sweep(
            axis(alt, 'alt'), axis(dts, 'dts'),
            axis(powers, 'throttle'),
            axis(mach, 'mach'))
        label, deck_name = cycle_mode.capitalize(), f'cycle_deck_{cycle_mode}.csv'
        pla_column = False

    power_label, power_unit = cycle.power_axis_meta(cycle_mode)
    threshold = cycle.bridge_threshold(engine.inputs, cycle_mode, engine.schedules)
    runner_kw = {
        'command': lambda p: cycle.resolve_command(p, engine.inputs, cycle_mode, engine.schedules),
        'power_label': power_label,
        'power_unit': power_unit,
        'pla_column': pla_column,
        'od_columns': cycle.od_columns,
        'input_columns': cycle.input_columns(cycle_mode),
    }

    if verbose:
        print(f"\n{label} sweep matrix: {len(points)} points")

    engine.restore_anchor()
    prob = engine.prob
    prob.set_solver_print(level=-1)
    runner = SweepRunner(
        prob, od_pt=prob.model.od_pt, verbose=verbose,
        bounds=engine.od_bounds, unchecked_lower=engine.od_unchecked_lower,
        diagnostics=diagnostics,
        **runner_kw,
    )
    deck = runner.run_sweep(points, bridge_threshold=threshold,
                            max_bridge_steps=MAX_BRIDGE_STEPS, start=home)
    if out_dir is not None:
        write_deck_csv(deck, Path(out_dir) / deck_name)
    return deck


def run_point(engine, *, mode=None, alt, mach, dts, throttle=None, pla=None,
              verbose=False, diagnostics=False):
    """Solve one OD condition of a sized engine and return its deck row.

    The point is reached from the engine's anchor state through bridge
    points, as a sweep reaches its first point, so the result doesn't depend
    on earlier calls. Pass either ``throttle`` (with ``mode`` from
    ``engine.cycle.modes``, optional for single-mode cycles) or ``pla``
    (mode inferred from ``engine.schedules``); ``mach`` 0 is flown at 0.001.

    Returns
    -------
    dict
        ``engine.cycle.input_columns(mode)`` + ``engine.cycle.od_columns`` +
        ``failure``. A point that fails is returned with ``converged`` False
        and NaN outputs, not raised. When it converged, ``engine.prob`` is left
        solved at it, so it can be read or differentiated; when it failed, it
        is not.
    """
    if (throttle is None) == (pla is None):
        raise ValueError("pass exactly one of throttle or pla")
    if engine is None:
        from f404.backend import PyCycleBackend
        return PyCycleBackend().run_point(
            engine, mode=mode, alt=alt, mach=mach, dts=dts, throttle=throttle,
            pla=pla, verbose=verbose, diagnostics=diagnostics,
        )
    return engine.backend.run_point(
        engine, mode=mode, alt=alt, mach=mach, dts=dts, throttle=throttle,
        pla=pla, verbose=verbose, diagnostics=diagnostics,
    )


def run_sweeps(mode=None, alts=DEFAULT_ALTS, dTs_vals=DEFAULT_DTS,
               dry_powers=None, wet_powers=None,
               machs=DEFAULT_MACHS, out_dir='.', inputs=DesignInputs(),
               pla=None, schedules=PlaSchedule()):
    """Size the engine from ``inputs``, run dry/wet or PLA sweeps, and write
    the decks: the driver behind ``f404 sweep`` and YAML runs.

    With ``pla`` set (mutually exclusive with ``mode``), runs one unified PLA
    sweep and writes ``cycle_deck_pla.csv``. Otherwise ``mode`` is ``'dry'``,
    ``'wet'`` or ``'both'``; ``'both'`` also writes ``cycle_deck_full_envelope.csv``.
    Returns ``{name: Deck}`` for the sweeps that ran.
    """
    if pla is not None:
        if mode is not None:
            raise ValueError("mode cannot be combined with pla; pla selects dry/wet automatically")
        if dry_powers is not None or wet_powers is not None:
            raise ValueError("dry_powers/wet_powers cannot be combined with pla")
    elif mode not in ('dry', 'wet', 'both'):
        raise ValueError(f"mode must be 'dry', 'wet' or 'both', got {mode!r}")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    st_total = time.time()
    engine = design(inputs, schedules=schedules, verbose=True)
    if pla is not None:
        deck = sweep(engine, mach=machs, alt=alts, dts=dTs_vals,
                     pla=pla, out_dir=out_dir, verbose=True)
        print(f"\nSweep complete in {time.time() - st_total:.1f}s")
        print(f"  PLA: {int(np.sum(deck['converged']))} / {len(deck)} converged "
              f"→ {out_dir / 'cycle_deck_pla.csv'}")
        return {'pla': deck}

    results = {}
    for m, powers in (('dry', dry_powers), ('wet', wet_powers)):
        if mode in (m, 'both'):
            results[m] = sweep(engine, mode=m, mach=machs, alt=alts, dts=dTs_vals,
                               throttle=powers, out_dir=out_dir, verbose=True)

    if mode == 'both':
        deck_all = Deck.concat([results['dry'], results['wet']])
        write_deck_csv(deck_all, out_dir / 'cycle_deck_full_envelope.csv')

    print(f"\nSweep complete in {time.time() - st_total:.1f}s")
    for m, deck in results.items():
        print(f"  {m.capitalize()}: {int(np.sum(deck['converged']))} / {len(deck)} converged "
              f"→ {out_dir / f'cycle_deck_{m}.csv'}")
    if mode == 'both':
        print(f"  Combined: {len(deck_all)} rows "
              f"→ {out_dir / 'cycle_deck_full_envelope.csv'}")
    return results


if __name__ == "__main__":
    # Kept so `python -m f404.sweep_full_envelope [--mode ...]` still
    # works; it is the same as `f404 sweep`.
    import sys
    from f404.cli import main
    sys.exit(main(['sweep', *sys.argv[1:]]))
