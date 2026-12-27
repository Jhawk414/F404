"""Pure-Python cycle constants and helpers shared by both solver backends.

Kept free of OpenMDAO and pyCycle imports so ``import f404`` and the Rust
backend work without ``f404[pycycle]`` installed (ADR-0019).
"""

from __future__ import annotations

import sys

import numpy as np

# BalanceComp state bounds: single source of truth for MixedFlowTurbofan setup
# and post-solve saturation checks (ADR-0007, #57).
DESIGN_BALANCE_BOUNDS = {
    'W':        (25.,   200.),
    'BPR':      (0.05,  3.0),
    'FAR_core': (1e-4,  None),
    'hpt_PR':   (1.001, 5.0),
    'lpt_PR':   (1.001, 6.0),
}

OD_BALANCE_BOUNDS = {
    # 350 lbm/s leaves >50% headroom above the cold M0.95 peak (~230.4 dry,
    # ~230.6 wet lbm/s; #38). saturated_balances() sizes its 1% band from the
    # full width, giving guards at 25-28.25 and 346.75-350 lbm/s.
    'W':        (25.,   350.),
    'BPR':      (0.05,  4.0),
    'FAR_core': (1e-4,  0.06),
    # Lower bound 0 is the dry solution, not saturation; a wet point pinned
    # there misses its Tt7 target and fails _target_met instead.
    'FAR_ab':   (0.,    0.06),
    'LP_Nmech': (500.,  None),
    'HP_Nmech': (500.,  None),
}

OD_UNCHECKED_LOWER = frozenset({'FAR_ab'})

# Fraction of bound width within which a state is considered saturated.
BOUND_TOL_FRAC = 0.01

# Augmentor pressure loss, dPqP = q * (AB_CD + AB_ETA * (Tt7/Tt6 - 1)), with q
# the dynamic head over Pt at the flameholder approach Mach AB_K_M * MN6
# (Kumar 1980, Eq. 13; #33). See docs/adr/0002-single-od-topology.md.
AB_K_M = 0.5
AB_CD = 0.65
AB_ETA = 1.0
DUCT_MN = 0.4463
HPC_MN = 0.2442  # DESIGN HPC exit Mach; sizes the area behind Ps3


def _scalar(value) -> float:
    """Collapse an OpenMDAO length-1 array or scalar to a plain Python float."""
    return float(np.asarray(value).item())


def _pycycle_analysis_errors() -> tuple[type[BaseException], ...]:
    """Return ``(openmdao.api.AnalysisError,)`` if OpenMDAO is loaded, else ``()``."""
    om = sys.modules.get('openmdao.api')
    if om is not None and hasattr(om, 'AnalysisError'):
        return (om.AnalysisError,)
    exc_mod = sys.modules.get('openmdao.core.analysis_error')
    if exc_mod is not None and hasattr(exc_mod, 'AnalysisError'):
        return (exc_mod.AnalysisError,)
    return ()
