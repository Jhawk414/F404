"""Multi-topology cycle contract decoupling the API and sweep runner from F404.

Defines the thin Python ``CycleSpec`` protocol, the frozen ``ODCommand``
dataclass, the required ``CORE_DECK_COLUMNS``, structural validation via
``validate_cycle_spec()``, and column extraction via ``extract_columns()``.
See ``docs/adr/0010-multi-topology-cycle-spec.md``.
"""
from __future__ import annotations
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional, Protocol, Union, runtime_checkable

from pydantic import BaseModel

from f404._constants import _scalar

if TYPE_CHECKING:
    import openmdao.api as om

# Output columns every cycle topology must provide in ``od_columns``.
CORE_DECK_COLUMNS = ('Fn', 'Fg', 'TSFC', 'W', 'OPR')

ColumnSpec = Union[tuple[str, Optional[str]], Callable[["om.Problem", str], float]]


@dataclass(frozen=True)
class ODCommand:
    """Declarative description of one off-design power command.

    Attributes
    ----------
    mode : str
        Operating regime label recorded in the deck's ``mode`` column.
    writes : tuple of (rel_path, value, units)
        Inputs written under ``od_pt`` before solving the point.
    targets : tuple of (rel_path, expected, units, abs_tol)
        Post-solve target checks verified under ``od_pt``; each read value
        must satisfy ``abs(val - expected) <= abs_tol``.
    row_fields : Mapping[str, float]
        Command values recorded in the deck row (for example ``T4_cmd`` and
        ``T7_cmd``, or ``Fn_cmd``).
    positive_checks : tuple of (rel_path, failure_tag), optional
        Post-solve checks under ``od_pt`` that must be finite and strictly
        positive; failing a check records ``failure_tag``.
    """

    mode: str
    writes: tuple[tuple[str, float, Optional[str]], ...]
    targets: tuple[tuple[str, float, Optional[str], float], ...]
    row_fields: Mapping[str, float]
    positive_checks: tuple[tuple[str, str], ...] = ()


@runtime_checkable
class CycleSpec(Protocol):
    """Protocol implemented by a cycle topology plugged into ``design()`` and ``sweep()``."""

    name: str
    inputs_model: type[BaseModel]
    schedules_model: Optional[type[BaseModel]]
    modes: tuple[str, ...]
    supports_pla: bool
    design_input_paths: Mapping[str, tuple[str, Optional[str]]]
    od_columns: Mapping[str, ColumnSpec]
    design_columns: Mapping[str, ColumnSpec]
    od_unchecked_lower: frozenset[str]

    def design_bounds(self, inputs: Any) -> dict[str, tuple[Optional[float], Optional[float]]]: ...
    def od_bounds(self, inputs: Any) -> dict[str, tuple[Optional[float], Optional[float]]]: ...
    def build_model(self, inputs: Any, design_bounds: Mapping, od_bounds: Mapping) -> Any: ...
    def apply_design_inputs(self, prob: om.Problem, inputs: Any, design_bounds: Mapping) -> None: ...
    def apply_od_inputs(self, prob: om.Problem, od_pt: str, inputs: Any, od_bounds: Mapping) -> None: ...
    def prepare_anchor(self, prob: om.Problem, od_pt: str, inputs: Any, *, verbose: bool = False) -> None: ...
    def home(self, inputs: Any, mode: str, schedules: Any = None) -> dict[str, float]: ...
    def default_throttle(self, inputs: Any, mode: str) -> list[float]: ...
    def bridge_threshold(self, inputs: Any, mode: str, schedules: Any = None) -> dict[str, float]: ...
    def input_columns(self, mode: str) -> list[str]: ...
    def power_axis_meta(self, mode: str) -> tuple[str, str]: ...
    def resolve_command(self, power: float, inputs: Any, mode: str, schedules: Any = None) -> ODCommand: ...


def _validate_columns(label: str, columns: Any) -> None:
    if not isinstance(columns, Mapping):
        raise TypeError(f"{label} must be a mapping, got {type(columns).__name__}")
    for name, spec in columns.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"{label} column names must be non-empty strings, got {name!r}")
        if callable(spec):
            continue
        if (isinstance(spec, tuple) and len(spec) == 2
                and isinstance(spec[0], str) and spec[0]
                and (spec[1] is None or isinstance(spec[1], str))):
            continue
        raise TypeError(
            f"{label}[{name!r}] must be a (rel_path, units) tuple or callable, got {spec!r}"
        )


def validate_cycle_spec(spec: Any) -> None:
    """Validate structural invariants of a ``CycleSpec`` object."""
    if not isinstance(spec, CycleSpec):
        raise TypeError(
            f"cycle must implement CycleSpec protocol, got {type(spec).__name__}"
        )
    if not isinstance(spec.name, str) or not spec.name:
        raise ValueError(f"cycle.name must be a non-empty string, got {spec.name!r}")
    if not (isinstance(spec.inputs_model, type) and issubclass(spec.inputs_model, BaseModel)):
        raise TypeError(
            f"cycle.inputs_model must be a Pydantic BaseModel subclass, "
            f"got {spec.inputs_model!r}"
        )
    if spec.schedules_model is not None and not (
        isinstance(spec.schedules_model, type) and issubclass(spec.schedules_model, BaseModel)
    ):
        raise TypeError(
            f"cycle.schedules_model must be None or a Pydantic BaseModel subclass, "
            f"got {spec.schedules_model!r}"
        )
    if (not isinstance(spec.modes, tuple) or not spec.modes
            or not all(isinstance(m, str) and m for m in spec.modes)):
        raise ValueError(f"cycle.modes must be a non-empty tuple of strings, got {spec.modes!r}")
    if not isinstance(spec.supports_pla, bool):
        raise TypeError(f"cycle.supports_pla must be a bool, got {spec.supports_pla!r}")
    if not isinstance(spec.od_unchecked_lower, frozenset):
        raise TypeError(
            f"cycle.od_unchecked_lower must be a frozenset, got {type(spec.od_unchecked_lower).__name__}"
        )
    _validate_columns('cycle.od_columns', spec.od_columns)
    _validate_columns('cycle.design_columns', spec.design_columns)
    missing_core = [col for col in CORE_DECK_COLUMNS if col not in spec.od_columns]
    if missing_core:
        raise ValueError(
            f"cycle.od_columns is missing required core column(s): {missing_core}"
        )


def extract_columns(prob: om.Problem, pt: str, columns: Mapping[str, ColumnSpec]) -> dict[str, float]:
    """Extract ``{name: float}`` from point ``pt`` using a column-spec mapping."""
    row: dict[str, float] = {}
    for name, spec in columns.items():
        if callable(spec):
            row[name] = _scalar(spec(prob, pt))
        else:
            path, units = spec
            row[name] = _scalar(prob.get_val(f'{pt}.{path}', units=units))
    return row
