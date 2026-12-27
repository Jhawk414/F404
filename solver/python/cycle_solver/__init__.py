"""Generic gas-turbine cycle solver with Python tracing and a Rust core."""

from ._cycle_core import AtmosphereTable, GasTable, SolveError
from .components import Cycle
from .engine import (
    Engine,
    Flow,
    Solution,
    Static,
    Var,
    exp,
    log,
    maximum,
    sqrt,
    through_design,
)
from .tables import (
    ComponentMap,
    load_atmosphere,
    load_gas_table,
    load_maps,
    write_gtgas,
)

__version__ = "0.3.0"

__all__ = [
    "AtmosphereTable",
    "ComponentMap",
    "Cycle",
    "Engine",
    "Flow",
    "GasTable",
    "Solution",
    "SolveError",
    "Static",
    "Var",
    "__version__",
    "exp",
    "load_atmosphere",
    "load_gas_table",
    "load_maps",
    "log",
    "maximum",
    "sqrt",
    "through_design",
    "write_gtgas",
]
