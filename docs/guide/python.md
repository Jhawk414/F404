# Python guide

Size the engine and run it at off-design (OD) conditions from Python, without
the CLI. The `f404` command is built on these same functions, so they produce
the same numbers. Design decisions are in
[ADR-0005](https://github.com/Jhawk414/F404/blob/main/docs/adr/0005-public-python-api.md).

```python
from f404 import (
    DesignConvergenceError, DesignInputs, InfeasibleDesignError,
    PlaSchedule, design, run_point, sweep,
)

eng = design(DesignInputs(hpc_PR=7.0, hpc_cool1_frac_W=0.04))
row = run_point(eng, mode='dry', alt=5000, mach=0.8, dts=-30, throttle=2700)
pla_row = run_point(eng, alt=0, mach=0, dts=0, pla=87)
row['Fn'], row['TSFC'], row['converged']

dry = sweep(eng, mode='dry', mach=[0.001, 0.4, 0.8], alt=[0, 5000], dts=0)
full = sweep(eng, mach=[0.001, 0.4], alt=0, dts=0, pla=[130, 92.5, 87, 31])
dry.converged().to_csv('my_deck.csv')
```

## `DesignInputs`

Everything that sizes the engine at sea-level-static (SLS) dry mil. Every
field has a default; together they are the calibrated F404. Set only what
you want to change.

| Field | Default | Meaning |
|---|---|---|
| `fn_target` | 11000 | SLS dry mil thrust, lbf; sets the airflow |
| `mil_Tt4` | 3100 | Core burner exit temperature at mil, R |
| `max_Tt7` | 3584.20 | Afterburner exit temperature at max AB, R |
| `fan_PR`, `hpc_PR` | 4.1, 6.5 | Design pressure ratios |
| `fan_eff`, `hpc_eff`, `hpt_eff`, `lpt_eff` | 0.8948, 0.8707, 0.8888, 0.8996 | Design efficiencies |
| `LP_Nmech`, `HP_Nmech` | 10000, 14000 | Design spool speeds, rpm |
| `ram_recovery` | 0.999 | Inlet total-pressure recovery |
| `inlet_duct_dPqP`, `splitter_core_duct_dPqP`, `hpt_duct_dPqP`, `lpt_duct_dPqP`, `bypass_duct_dPqP`, `mixer_duct_dPqP` | 0.0107, 0.0048, 0.0051, 0.0107, 0.015, 0.0107 | Duct total-pressure loss fractions |
| `hpc_cool1_frac_W` | 0.050708 | HPC bleed to the LPT, fraction of HPC flow |
| `bld3_cool3_frac_W` | 0.11 | HPC exit bleed to the HPT, fraction of HPC flow |
| `HPX` | 0 | Customer power taken off the HP shaft, hp, at DESIGN and every OD point |
| `burner_eff_ref`, `burner_eff_B` | 0.995, 1.6 | Main-burner combustion efficiency reference and loading exponent ([ADR-0014](https://github.com/Jhawk414/F404/blob/main/docs/adr/0014-combustion-efficiency.md)) |
| `ab_eff_ref`, `ab_eff_B` | 0.90, 0.9 | Afterburner combustion efficiency reference (assumed) and loading exponent |

Validation happens when the model is built, before any solve. Pressure
ratios must exceed 1, efficiencies and `ram_recovery` lie in (0, 1], loss and
bleed fractions in [0, 1), `HPX` is at least 0, and the targets must be
positive. Unknown fields,
NaN, inf and strings are rejected. A `pydantic.ValidationError` (a
`ValueError`) names every bad field at once. The model is frozen: build a new
one to change a value.

`max_Tt7` may be below `mil_Tt4`; it must exceed the SLS-mil augmentor inlet
temperature (about 1507 R), which `design()` checks after the dry solve. Its
default was calibrated to 17,700 lbf on the `om-pycycle` 4.4.1 table and gives
17,691 lbf on the bundled finer gas table
([ADR-0018](https://github.com/Jhawk414/F404/blob/main/docs/adr/0018-finer-gas-table.md))
for the default engine only. A re-sized engine's max AB is uncalibrated. That
includes a nonzero `HPX`: 250 hp makes 17,629 lbf on the 4.4.1 table
([ADR-0013](https://github.com/Jhawk414/F404/blob/main/docs/adr/0013-hp-power-extraction.md)).

Most field names are the model path with `.` and `:` replaced by `_`.
`f404.problems.DESIGN_INPUT_PATHS` maps each field to its path and units, for
`prob.get_val()` or `compute_totals()`. `mil_Tt4` maps to its DESIGN target
only. Wet OD points also hold `OD.balance.rhs:FAR_core` at `mil_Tt4`, so a
wet-point total with respect to `mil_Tt4` is the sum over both paths.

## `PlaSchedule`

Provisional GE engine-level PLA-to-temperature schedule
([ADR-0006](https://github.com/Jhawk414/F404/blob/main/docs/adr/0006-pla-definition.md)),
sibling to `DesignInputs`:

| Field | Default | Meaning |
|---|---|---|
| `idle_pla` | `31.0` | Flight idle angle, deg (lowest PLA accepted) |
| `mil_pla` | `87.0` | Intermediate / MIL angle, deg |
| `min_ab_pla` | `92.5` | Afterburner light-off gate, deg (`mil_pla..min_ab_pla` holds dry MIL) |
| `max_ab_pla` | `130.0` | Maximum afterburner angle, deg |
| `idle_Tt4` | `2500.0` | Provisional dry `Tt4` at `idle_pla`, R |
| `min_ab_Tt7` | `1900.0` | Provisional wet `Tt7` at `min_ab_pla`, R (`FAR_ab` ≈ 0.006) |

`PlaSchedule.resolve(pla, inputs)` validates schedule temperatures against
`inputs` (`idle_Tt4 < mil_Tt4`, `min_ab_Tt7 < max_Tt7`), rejects non-finite or
out-of-range PLA values, and returns `PowerCommand(mode, Tt4_cmd, Tt7_cmd)`.
Angles below `idle_pla`, including ground idle at `18.1°`, are rejected because
the model cannot reach ground-idle core speed. A dry nozzle schedule and a lower
`idle_Tt4` are planned in
[ADR-0020](https://github.com/Jhawk414/F404/blob/main/docs/adr/0020-dry-nozzle-schedule-and-idle.md).

## `design(inputs=None, *, schedules=None, cycle=F404_CYCLE, verbose=False, solver='rust', data_dir=None, gas_table=None)`

Sizes the engine, solves OD at the cycle's anchor condition (SLS dry mil and
then SLS max AB for F404), and returns an `Engine`. `run_point()` and `sweep()`
use the solver that sized it.

`solver='rust'` is bundled. `solver='pycycle'` runs NASA's pyCycle and needs
the `pycycle` extra (`uv sync --extra pycycle`). Use it for `eng.prob`, raw OpenMDAO paths and your
own `CycleSpec`; on Rust, each raises an error that says so. A solver that is
missing raises `ImportError`, and `f404` never switches to the other one.
`data_dir` and `gas_table` replace the packaged Rust tables
([CLI guide](cli.md#choosing-the-solver)).

- `eng.prob` (pyCycle only): the solved `openmdao.api.Problem`; the OD point is
  `eng.prob.model.od_pt` (`'OD'`).
- `eng.inputs`: the validated `cycle.inputs_model` instance (`DesignInputs`
  for F404).
- `eng.schedules`: the validated `cycle.schedules_model` instance
  (`PlaSchedule` for F404), or `None` when `cycle.schedules_model` is `None`.
- `eng.cycle`: the `CycleSpec` used to build and drive the engine
  (`F404_CYCLE` by default).
- `eng.od_bounds` and `eng.od_unchecked_lower`: immutable mapping of the
  engine's active off-design `BalanceComp` bounds (with `W` scaled by
  `fn_target / 11000`, `25–350 lbm/s` at the default sizing) and the set of
  states whose lower bound is not treated as saturation (`{'FAR_ab'}`).
- `eng.anchor`: the state every OD call starts from. On pyCycle it is the OD
  output vector at SLS max AB, and `eng.restore_anchor()` puts it back. After an
  OD call pyCycle's OD Newton solver keeps the sweeps' 20-iteration cap;
  `design()` uses 50.

`verbose=True` prints the result tables, and Newton iterations on pyCycle, as
`f404 design` does. `design()` distinguishes bound-infeasible inputs from
solver convergence failures
([ADR-0007](https://github.com/Jhawk414/F404/blob/main/docs/adr/0007-single-source-bounds-and-design-feasibility.md)):

- `InfeasibleDesignError` (a `ValueError` subclass exported from `f404`):
  raised when `DESIGN` saturates a balance bound (`1%` margin on `balance.W`
  to match OD's SLS guard and `1e-6` wall-clipping on non-`W` balances for
  converged solves; `1%` on all DESIGN balances for failed solves).
  `err.saturated` lists every saturated balance state (for example
  `('balance.W',)` or `('balance.BPR', 'balance.hpt_PR')`). When `balance.W`
  is the sole saturated state and every other `DESIGN` residual closed, the
  message reports the specific-thrust range required to clear the scaled
  `DESIGN` `W` bounds.
- `f404.problems.MaxTt7TooLowError` (subclass of `InfeasibleDesignError`):
  raised when `max_Tt7` is at or below the SLS-mil augmentor inlet temperature.
- `DesignConvergenceError` (a `RuntimeError` subclass exported from `f404`): raised when `DESIGN` fails to converge with no balance at
  bounds (e.g. cold-start basin miss), signaling a failure worth retrying with
  a closer warm start.
- `f404.AnchorConvergenceError` (a `DesignConvergenceError` subclass): raised when
  an SLS anchor fails to converge after a feasible `DESIGN` solve. pyCycle can
  raise `openmdao.api.AnalysisError` here instead.

Treat an `Engine` as fixed. To change the design, call `design()` again;
setting a design value on `eng.prob` directly leaves `inputs` and `anchor`
stale.

## `run_point(engine, *, mode=None, alt, mach, dts, throttle=None, pla=None, verbose=False)`

Solves one OD condition and returns its deck row as a dict. Pass either
`throttle` (with `mode='dry'` or `'wet'`) or `pla` (mode inferred from
`engine.schedules`; `mode` must be omitted):

- `mode`: `'dry'` (afterburner off; `throttle` is Tt4, R) or `'wet'`
  (`throttle` is Tt7, R; Tt4 held at the engine's `mil_Tt4`).
- `pla`: GE engine-level power lever angle, deg (`31..130` by default); adds
  `'PLA'` to the returned dict (`PLA_INPUT_COLUMNS`).
- `alt` ft, `mach` below 1 (0 is flown at 0.001), `dts` R off ISA.

On pyCycle, every call restores the anchor and bridges from SLS to the point, as a
sweep reaches its first point. Rust solves the point on its own. Either way,
earlier calls don't steer the result: the same
call gives the same row bit for bit, whatever ran before. A
point that fails is returned, not raised: `converged` is False, the outputs
are NaN, and `failure` says why. On pyCycle, when the point converged, `eng.prob`
is left solved there, so you can read any other variable or call
`eng.prob.compute_totals()`. After a failure it is not at a solution.

The keys are the deck columns: `INPUT_COLUMNS` (or `PLA_INPUT_COLUMNS` for
`pla=`), `DECK_COLUMNS` and `failure` from `f404.sweep_utils`. `DECK_COLUMNS`
maps each output to its OD model path and units.

## `sweep(engine, *, mode=None, mach, alt, dts, throttle=None, pla=None, out_dir=None, verbose=False)`

Sweeps over a grid and returns a `Deck` (`f404.Deck`), one row per point with
failed points included, in the same columns as the committed decks (plus `PLA`
for PLA sweeps). Call `deck.converged()` to filter converged rows, or
`deck.to_dataframe()` when `f404[pandas]` is installed.

- Each axis takes a number, a list, or a `'min,max,step'` range string, with
  the same rules as the YAML run file: Mach and altitude ascending; dts
  non-negative ascending, then negative descending; throttle and pla
  descending. An out-of-order list raises `ValueError`; a range string is put in
  order for you.
- `throttle` and `pla` are mutually exclusive. With `throttle` (or both
  omitted), `mode` must be `'dry'` or `'wet'` for F404 (single-mode cycles may
  omit `mode`), and `throttle` defaults to `cycle.default_throttle()` (for
  F404, four levels 200 R apart down from `mil_Tt4` or `max_Tt7`).
- With `pla`, `mode` must be omitted: the sweep runs one continuous descending
  pass across wet and dry from the SLS max-AB anchor (`engine.home('pla')`).
- `mach`, `alt` and `dts` default to the committed grid.
- `out_dir` writes `cycle_deck_<mode>.csv` (or `cycle_deck_pla.csv` for PLA)
  there; by default nothing is written.

The sweep visits points in snake order (throttle, then Mach, altitude and
dts), as the CLI does. pyCycle warm-starts each from the last and bridges large
jumps. Every sweep starts from the anchor, so two calls with the same arguments give the
same deck, bit for bit.

## Multiple cycle topologies (`CycleSpec`)

`design()`, `run_point()`, `sweep()`, `Engine`, and `SweepRunner` are
decoupled from `MPMixedFlowTurbofan` through the `CycleSpec` protocol
([ADR-0010](https://github.com/Jhawk414/F404/blob/main/docs/adr/0010-multi-topology-cycle-spec.md)).
The package exports `CORE_DECK_COLUMNS`, `CycleSpec`, `F404_CYCLE`,
`ODCommand`, and `validate_cycle_spec()`.

A `CycleSpec` supplies Pydantic `inputs_model` (and optional
`schedules_model`), `modes`, `supports_pla`, `design_input_paths`,
`od_columns` (including `CORE_DECK_COLUMNS = ('Fn', 'Fg', 'TSFC', 'W',
'OPR')`), `design_columns`, `od_unchecked_lower`, and the solver/sweep hooks
(`build_model`, `apply_design_inputs`, `apply_od_inputs`, `prepare_anchor`,
`home`, `default_throttle`, `bridge_threshold`, `input_columns`,
`power_axis_meta`, `resolve_command`). Only pyCycle runs custom cycles, so pass
`cycle=my_spec, solver='pycycle'` to `design()`; `run_point()` and `sweep()` read
`engine.cycle` automatically. For parametric sizing, design-to-OD studies,
carpet plots, and analytic sensitivities, see the
[Studio guide](https://github.com/Jhawk414/F404/blob/main/docs/guide/studio.md).

## Performance and parallel use

On Rust, `design()` takes milliseconds once the tables are loaded, and a point well
under one. On pyCycle, `design()` takes about 3 s and a point 1 to 4 s. A pyCycle
`Engine` owns one OpenMDAO Problem and isn't thread-safe, so use processes for
parallel studies, one engine per process.
