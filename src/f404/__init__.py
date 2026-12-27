"""F404 mixed-flow turbofan cycle model.

Application code for the GE F404 cycle deck, derived from NASA Glenn's pyCycle.
Runs on the bundled Rust solver, or on pyCycle itself with ``f404[pycycle]``.

The public Python API (docs/guide/python.md, docs/adr/0005-public-python-api.md)::

    from f404 import DesignInputs, design, run_point, sweep
"""
from importlib.metadata import PackageNotFoundError, version

from f404.config import DesignInputs, PlaSchedule
from f404.cycle_spec import (
    CORE_DECK_COLUMNS,
    CycleSpec,
    ODCommand,
    validate_cycle_spec,
)
from f404.deck import Deck
from f404.problems import (
    F404_CYCLE,
    AnchorConvergenceError,
    DesignConvergenceError,
    Engine,
    InfeasibleDesignError,
    OffTableError,
    design,
)
from f404.sweep_full_envelope import run_point, sweep

try:
    __version__ = version('f404')
except PackageNotFoundError:
    # Running directly from a source checkout (via pytest pythonpath) without
    # an installed distribution.
    __version__ = '0.0.0.dev0'


def __getattr__(name):
    if name == 'studio':
        import importlib
        return importlib.import_module('f404.studio')
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    'AnchorConvergenceError', 'CORE_DECK_COLUMNS', 'CycleSpec', 'Deck',
    'DesignConvergenceError', 'DesignInputs', 'Engine', 'F404_CYCLE',
    'InfeasibleDesignError', 'ODCommand', 'OffTableError', 'PlaSchedule',
    'design', 'run_point', 'studio', 'sweep', 'validate_cycle_spec',
]
