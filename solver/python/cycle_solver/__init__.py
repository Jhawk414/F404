"""Generic gas-turbine cycle solver with Python tracing and a Rust core."""

from cycle_solver._cycle_core import AtmosphereTable, GasTable, SolveError
from cycle_solver.components import Cycle
from cycle_solver.engine import (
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
from cycle_solver.tables import (
    ComponentMap,
    load_atmosphere,
    load_gas_table,
    load_maps,
    write_gtgas,
)

__version__ = "0.2.0"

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
