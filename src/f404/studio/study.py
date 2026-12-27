"""Parametric design studies, derived textbook metrics, and study serialization."""
from collections.abc import Mapping
from concurrent.futures import ProcessPoolExecutor
import itertools
import multiprocessing
import os
from pathlib import Path
import pickle

import yaml

from f404._constants import _scalar
from f404.backend import SUPPORTED_SOLVERS, _check_field_names, get_backend
from f404.cycle_spec import CycleSpec
from f404.deck import Deck
from f404.problems import F404_CYCLE, _validate_cycle_args
from f404.studio.session import ProblemSession, _check_derived
from f404.sweep_utils import DIAGNOSTIC_COLUMNS, FAILURE_COLUMN

# Standard gravitational conversion and mechanical equivalent of heat (US customary).
_GC_LBM_FT = 32.174049   # lbm·ft / (lbf·s^2)
_J_FT_LBF = 778.169262   # ft·lbf / Btu

# Single-process BLAS/OpenMP defaults enforced inside spawned worker pools so
# parallel OpenMDAO linear solves do not oversubscribe CPU cores.
_WORKER_THREAD_ENV = (
    'OMP_NUM_THREADS',
    'OPENBLAS_NUM_THREADS',
    'MKL_NUM_THREADS',
    'VECLIB_MAXIMUM_THREADS',
    'NUMEXPR_NUM_THREADS',
)

_WORKER_SESSION = None


def specific_thrust(outputs, pt=None):
    """Specific thrust ``Fn / W`` in ``lbf / (lbm/s)``.

    ``outputs`` is the mapping of named outputs a portable ``derived`` function
    receives. On pyCycle it can also be ``prob``, with a point name ``pt``.
    """
    if pt is None:
        fn, w = outputs['Fn'], outputs['W']
    else:
        fn = _scalar(outputs.get_val(f'{pt}.perf.Fn', units='lbf'))
        w = _scalar(outputs.get_val(f'{pt}.inlet.Fl_O:stat:W', units='lbm/s'))
    return float(fn / w) if w > 0.0 else float('nan')


def thermal_efficiency(outputs, pt=None, lhv=18400.0):
    """Overall jet thermal efficiency for the F404 (``mixed_nozz``).

    Takes the same arguments as ``specific_thrust()``.

    Computes nozzle exit kinetic-energy rate minus inlet ram kinetic-energy
    rate over fuel chemical power:

    ``eta_th = (0.5 * (W9 * V9^2 - W0 * V0^2)) / (gc * J * Wf * LHV)``

    At static conditions (``V0 ~= 0``) this stays well-defined, unlike
    propulsive power ``Fn * V0``. Uses the F404's ``mixed_nozz`` station name;
    other topologies should supply their own derived callable.
    """
    if pt is None:
        wf = outputs['Wf_core'] + outputs['Wf_ab']
        w0, w9, v9 = outputs['W'], outputs['W7'], outputs['V9']
        v0 = outputs['F_ram'] * _GC_LBM_FT / w0
    else:
        prob = outputs
        wf = _scalar(prob.get_val(f'{pt}.burner.Wfuel', units='lbm/s'))
        try:
            wf += _scalar(prob.get_val(f'{pt}.afterburner.Wfuel', units='lbm/s'))
        except KeyError:
            pass
        v0 = _scalar(prob.get_val(f'{pt}.fc.Fl_O:stat:V', units='ft/s'))
        w0 = _scalar(prob.get_val(f'{pt}.inlet.Fl_O:stat:W', units='lbm/s'))
        try:
            v9 = _scalar(prob.get_val(f'{pt}.mixed_nozz.Fl_O:stat:V', units='ft/s'))
            w9 = _scalar(prob.get_val(f'{pt}.mixed_nozz.Fl_O:stat:W', units='lbm/s'))
        except KeyError:
            return float('nan')
    if wf <= 0.0 or lhv <= 0.0:
        return float('nan')
    ke_rate = 0.5 * (w9 * v9 * v9 - w0 * v0 * v0) / (_GC_LBM_FT * _J_FT_LBF)
    return float(ke_rate / (wf * lhv))


def _init_worker(base_inputs, schedules, cycle, backend_args):
    global _WORKER_SESSION
    _WORKER_SESSION = ProblemSession(base_inputs, schedules=schedules, cycle=cycle, **backend_args)


def _run_worker_case(payload):
    case_id, inputs, schedules, input_row, raw_overrides, od_points, derived, diagnostics = payload
    return _WORKER_SESSION.solve_case(
        case_id, inputs, schedules, input_row,
        raw_overrides=raw_overrides, od_points=od_points,
        derived=derived, diagnostics=diagnostics,
    )


def _split_overrides(overrides, cycle, base_inputs, base_schedules):
    """Split a case override dict into ``(inputs, schedules, raw_overrides)``."""
    input_fields = set(cycle.inputs_model.model_fields)
    sched_fields = set(cycle.schedules_model.model_fields) if cycle.schedules_model else set()

    in_upd = {}
    sch_upd = {}
    raw_upd = {}
    for key, val in overrides.items():
        if key in input_fields:
            in_upd[key] = val
        elif key in sched_fields:
            sch_upd[key] = val
        elif isinstance(key, str) and '.' in key:
            raw_upd[key] = val
        else:
            raise ValueError(
                f"unknown study override key {key!r}: not a field of "
                f"{cycle.inputs_model.__name__}, schedule model, or raw OpenMDAO path"
            )

    new_inputs = base_inputs.model_copy(update=in_upd) if in_upd else base_inputs
    if cycle.schedules_model is None:
        new_schedules = None
    else:
        new_schedules = base_schedules.model_copy(update=sch_upd) if sch_upd else base_schedules
    # Revalidate via model_validate so strict type/range checks run on every case.
    new_inputs = cycle.inputs_model.model_validate(new_inputs)
    if new_schedules is not None:
        new_schedules = cycle.schedules_model.model_validate(new_schedules)
    return new_inputs, new_schedules, raw_upd


def _validate_od_point(spec):
    if not isinstance(spec, Mapping):
        raise TypeError(f"each od_points entry must be a mapping, got {type(spec).__name__}")
    for req in ('alt', 'mach', 'dts'):
        if req not in spec:
            raise ValueError(f"od_points entry missing required key {req!r}: {dict(spec)}")
    has_pla = spec.get('pla') is not None
    has_thr = spec.get('throttle') is not None
    if has_pla == has_thr:
        raise ValueError(
            f"od_points entry must pass exactly one of 'pla' or 'throttle': {dict(spec)}"
        )
    if has_pla and spec.get('mode') is not None:
        raise ValueError(
            f"od_points entry cannot combine 'mode' with 'pla': {dict(spec)}"
        )
    return dict(spec)


class DesignStudy:
    """Parametric sizing and design-to-off-design study over a ``CycleSpec``.

    Parameters
    ----------
    base : model or mapping, optional
        Base design inputs (defaults to ``cycle.inputs_model()``).
    vary : mapping, optional
        Full-factorial parameter grid ``{field: [v1, v2, ...]}``. Mutually
        exclusive with ``cases``.
    cases : sequence of mapping, optional
        Explicit list of override dicts. Mutually exclusive with ``vary``.
    od_points : sequence of mapping, optional
        Off-design points bridged after each converged sizing case. Each dict
        contains ``alt``, ``mach``, ``dts``, and either ``pla`` or ``mode`` +
        ``throttle`` (plus optional ``name``).
    cycle : CycleSpec, optional
        Cycle topology (defaults to ``F404_CYCLE``).
    schedules : model or mapping, optional
        Base off-design schedule (defaults to ``cycle.schedules_model()``).
    derived : mapping of str to callable, optional
        Extra scalar outputs, evaluated on DESIGN and every converged OD point.
        ``fn(outputs) -> float`` works on both solvers: ``outputs`` is a
        read-only mapping of the deck columns plus ``Ps3``, and any extra option
        must be keyword-only. On pyCycle, a function that accepts a second
        positional argument is called as ``fn(prob, pt)``. Must be top-level
        picklable callables when ``workers > 1``.
    diagnostics : bool, optional
        If True, record ``newton_iters``, ``final_residual``, ``bound_clipped``,
        and ``bridge_failed`` on every row.
    solver, data_dir, gas_table : optional
        Solver backend and its tables, as in ``design()``. Rust decks have an
        ``off_table`` column.
    """

    def __init__(self, base=None, *, vary=None, cases=None, od_points=None,
                 cycle: CycleSpec = F404_CYCLE, schedules=None,
                 derived=None, diagnostics=False,
                 solver='rust', data_dir=None, gas_table=None):
        if solver not in SUPPORTED_SOLVERS:
            raise ValueError(f"solver must be one of {SUPPORTED_SOLVERS}, got {solver!r}")
        if vary is not None and cases is not None:
            raise ValueError("pass at most one of vary or cases")

        self.cycle = cycle
        self.solver = solver
        self._gas_table_sha256 = None
        self._backend_args = {'solver': solver, 'data_dir': data_dir, 'gas_table': gas_table}
        self.base, self.schedules = _validate_cycle_args(cycle, base, schedules)

        self.od_points = tuple(_validate_od_point(p) for p in (od_points or ()))
        self.derived = dict(derived or {})
        for name, fn in self.derived.items():
            if not isinstance(name, str) or not name or not callable(fn):
                raise TypeError(f"derived[{name!r}] must map a non-empty string to a callable")
        _check_derived(self.derived, solver)
        self.diagnostics = bool(diagnostics)

        if vary is not None:
            if not isinstance(vary, Mapping) or not vary:
                raise ValueError("vary must be a non-empty mapping of parameter -> values")
            keys = list(vary.keys())
            value_lists = []
            for k in keys:
                vals = list(vary[k])
                if not vals:
                    raise ValueError(f"vary[{k!r}] must be non-empty")
                value_lists.append(vals)
            self.cases = tuple(dict(zip(keys, combo)) for combo in itertools.product(*value_lists))
            self._varied_keys = tuple(keys)
        elif cases is not None:
            self.cases = tuple(dict(c) for c in cases)
            if not self.cases:
                raise ValueError("cases must be non-empty")
            self._varied_keys = tuple(dict.fromkeys(k for c in self.cases for k in c))
        else:
            self.cases = ({},)
            self._varied_keys = ()

        # Pre-validate all override keys before starting any solve.
        self._resolved_cases = []
        for idx, overrides in enumerate(self.cases):
            new_in, new_sched, raw_upd = _split_overrides(
                overrides, cycle, self.base, self.schedules,
            )
            if solver == 'rust':
                _check_field_names(cycle, raw_upd)
            self._resolved_cases.append((idx, overrides, new_in, new_sched, raw_upd))

    def _input_row(self, overrides):
        input_fields = set(self.cycle.inputs_model.model_fields)
        sched_fields = (
            set(self.cycle.schedules_model.model_fields)
            if self.cycle.schedules_model else set()
        )
        row = {}
        for k in self._varied_keys:
            if k in overrides:
                val = overrides[k]
                row[f'in_{k}'] = val[0] if isinstance(val, tuple) and len(val) == 2 else val
            elif k in input_fields:
                row[f'in_{k}'] = getattr(self.base, k)
            elif k in sched_fields:
                row[f'in_{k}'] = getattr(self.schedules, k)
            else:
                row[f'in_{k}'] = None
        return row

    def run(self, workers=1):
        """Execute every case in the study and return a tidy ``Deck``."""
        if not isinstance(workers, int) or workers < 1:
            raise ValueError(f"workers must be a positive integer, got {workers!r}")

        if workers > 1:
            for name, fn in self.derived.items():
                try:
                    pickle.dumps(fn)
                except Exception as exc:
                    raise TypeError(
                        f"derived[{name!r}] must be a top-level picklable callable "
                        f"when workers > 1 ({type(exc).__name__}: {exc})"
                    ) from exc

        backend = get_backend(**self._backend_args)
        if self.solver == 'rust':
            self._gas_table_sha256 = backend.gas_table_sha256

        payloads = [
            (
                idx,
                new_in,
                new_sched,
                self._input_row(overrides),
                raw_upd,
                self.od_points,
                self.derived,
                self.diagnostics,
            )
            for idx, overrides, new_in, new_sched, raw_upd in self._resolved_cases
        ]

        all_rows = []
        if workers == 1:
            session = ProblemSession(
                self.base, schedules=self.schedules, cycle=self.cycle, _backend=backend,
            )
            for (idx, new_in, new_sched, in_row, raw_upd, od_pts, drv, diag) in payloads:
                all_rows.extend(session.solve_case(
                    idx, new_in, new_sched, in_row,
                    raw_overrides=raw_upd, od_points=od_pts,
                    derived=drv, diagnostics=diag,
                ))
        else:
            # Set single-threaded BLAS/OpenMP in the parent environment before
            # spawning children so they inherit the caps before NumPy/OpenMDAO
            # load inside each worker process.
            prev_env = {var: os.environ.get(var) for var in _WORKER_THREAD_ENV}
            try:
                for var in _WORKER_THREAD_ENV:
                    os.environ[var] = '1'
                ctx = multiprocessing.get_context('spawn')
                with ProcessPoolExecutor(
                    max_workers=workers,
                    mp_context=ctx,
                    initializer=_init_worker,
                    initargs=(self.base, self.schedules, self.cycle, self._backend_args),
                ) as pool:
                    for case_rows in pool.map(_run_worker_case, payloads):
                        all_rows.extend(case_rows)
            finally:
                for var, old in prev_env.items():
                    if old is None:
                        os.environ.pop(var, None)
                    else:
                        os.environ[var] = old

        in_cols = [f'in_{k}' for k in self._varied_keys]
        out_cols = list(dict.fromkeys([
            *self.cycle.design_columns,
            *self.cycle.od_columns,
            *self.derived,
        ]))
        cmd_cols = []
        for r in all_rows:
            for k in r:
                if k in ('alt', 'dTs', 'MN', 'PLA') or k.endswith('_cmd'):
                    if k not in cmd_cols:
                        cmd_cols.append(k)
        lead_cols = ['case', 'point', 'mode', 'converged'] + in_cols + cmd_cols
        tail_cols = [FAILURE_COLUMN] + (DIAGNOSTIC_COLUMNS if self.diagnostics else [])
        if self.solver == 'rust':
            tail_cols.insert(0, 'off_table')
        columns = lead_cols + [c for c in out_cols if c not in lead_cols] + tail_cols
        float_cols = set(out_cols) | set(cmd_cols) | set(in_cols)
        if self.diagnostics:
            float_cols.add('final_residual')
        return Deck.from_rows(all_rows, columns=columns, float_columns=float_cols)

    def resolved_config(self):
        """Return a JSON/YAML-serializable snapshot of this study definition."""
        payload = {
            'cycle': self.cycle.name,
            'base': self.base.model_dump(mode='json'),
            'cases': [dict(c) for c in self.cases],
            'od_points': [dict(p) for p in self.od_points],
            'derived': list(self.derived),
            'diagnostics': self.diagnostics,
            'solver': self.solver,   # not written for pycycle before v0.12.0
        }
        if self.solver == 'rust':
            payload['gas_table_sha256'] = self._gas_table_sha256   # None before run()
        if self.schedules is not None:
            payload['schedules'] = self.schedules.model_dump(mode='json')
        return payload


def save_study(study, deck, out_dir):
    """Write ``study_results.csv`` and ``study.resolved.yml`` into ``out_dir``."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / 'study_results.csv'
    yml_path = out_dir / 'study.resolved.yml'
    deck.to_csv(csv_path)
    yml_path.write_text(
        yaml.safe_dump(study.resolved_config(), sort_keys=False),
        encoding='utf-8',
    )
    return csv_path, yml_path
