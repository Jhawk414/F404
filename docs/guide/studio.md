# Studio guide (`f404.studio`)

`f404.studio` runs parametric sizing studies, design-to-off-design trade
studies, carpet plots, and analytic sensitivities on top of the public API
(`Deck`, `CycleSpec`, `design`, `run_point`, `sweep`). Design decisions are in
[ADR-0011](https://github.com/Jhawk414/F404/blob/main/docs/adr/0011-f404-studio.md).

## Choosing a solver

Studies, gradients and calibration run on the bundled Rust solver, which takes
well under a second for the examples below. To use pyCycle, install
`f404[pycycle]` and pass `solver='pycycle'` to `DesignStudy`, `ProblemSession`,
`calibrate()` or `design()`. `jacobian()` and `sensitivities()` use the solver that
sized the engine.

```python
from f404 import studio

study = studio.DesignStudy(vary={'hpc_PR': [5.5, 6.5]}, solver='pycycle')
```

The Rust solver and its tables ship inside `f404`. `data_dir` (or
`F404_DATA_DIR`) replaces all three tables, and `gas_table` (or
`F404_GAS_TABLE`) replaces the gas table with another `.gtgas` file. A solver is
never swapped silently. Compared with pyCycle, the Rust solver:

- runs the F404 cycle only, and has no OpenMDAO paths. Name a deck column or
  `Ps3` instead; a raw path raises `ValueError` with the supported names.
- adds an `off_table` column to study decks.
- converts a fixed list of units and raises `ValueError` for any other.

Both solvers use the same equations and tables, so their agreement is
verification of the solver, not validation of the F404 model. Design decisions are in
[ADR-0017](https://github.com/Jhawk414/F404/blob/main/docs/adr/0017-rust-studio-gradients.md).

## Parametric sizing and design-to-OD studies

```python
from f404 import DesignInputs, studio

study = studio.DesignStudy(
    base=DesignInputs(),
    vary={'hpc_PR': [5.5, 6.0, 6.5, 7.0, 7.5]},
    od_points=[
        {'name': 'cruise', 'mode': 'dry', 'alt': 30_000, 'mach': 0.8, 'dts': 0, 'throttle': 2900},
        {'name': 'sls_max_ab', 'alt': 0, 'mach': 0.001, 'dts': 0, 'pla': 130},
    ],
    derived={
        'spec_fn': studio.specific_thrust,
        'eta_th': studio.thermal_efficiency,
    },
    diagnostics=True,
)
dk = study.run(workers=4)   # immutable f404.Deck; bit-for-bit identical to workers=1
studio.save_study(study, dk, 'studies/opr_trade')
```

- **Input columns** are prefixed with `in_` (for example `in_hpc_PR`,
  `in_idle_Tt4`) so they never collide with solved output columns (`hpc_PR`,
  `fan_PR`, `fan_eff`, `hpc_eff`, `LP_Nmech`, `HP_Nmech`).
- **`od_points`** entries take `alt`, `mach`, `dts`, and either `pla` or
  `mode` + `throttle` (mutually exclusive), plus an optional `name`.
- **Failures stay in the table:** infeasible or non-converging sizing cases
  emit one failed `DESIGN` row; per-case `PlaSchedule.validate_against()`
  errors emit a failed OD row.
- **`diagnostics=True`** adds `newton_iters`, `final_residual`,
  `bound_clipped`, and `bridge_failed` captured before solver rollback.
- **Parallel runs (`workers > 1`)** use `spawn`, set single-threaded BLAS/OpenMP
  environment variables in each worker, and reset both `DESIGN` and `OD`
  output vectors before every case. Any custom
  `derived` callable must be a top-level picklable function.
- **Built-in derived metrics:** `studio.specific_thrust` (`Fn / W`,
  `lbf/(lbm/s)`) and `studio.thermal_efficiency` (nozzle kinetic-energy rate
  over fuel chemical power, valid at static conditions).
- **Your own derived metrics** take one positional argument, a read-only mapping
  of the deck columns plus `Ps3`, on either solver:

  ```python
  def fuel_per_hour(outputs, *, hours=1.0):   # extra options must be keyword-only
      return outputs['TSFC'] * outputs['Fn'] * hours
  ```

  On pyCycle, a function that accepts a second positional argument, even an
  optional one, is called as `fn(prob, pt)`. On Rust, a function that requires
  two raises `TypeError` before any solve.
- **`save_study(study, dk, out_dir)`** writes `study_results.csv` and
  `study.resolved.yml`, which records the solver. In a file from before v0.12.0,
  no `solver` key means pyCycle.

## Plotting (optional `f404[plot]`)

`studio.plot()` and `studio.carpet_plot()` import `matplotlib` lazily. Install
it with `pip install "f404[plot]"` or `uv sync --extra plot` (`--extra all`
includes it):

```python
studio.plot(dk, x='OPR', y='TSFC', by='point', save_path='opr_vs_tsfc.png')

carpet = studio.DesignStudy(
    vary={'fan_PR': [3.5, 4.1, 4.7], 'hpc_PR': [5.5, 6.5, 7.5]},
).run(workers=4)
studio.carpet_plot(carpet, 'in_fan_PR', 'in_hpc_PR', 'TSFC',
                   point='DESIGN', save_path='carpet_tsfc.png')
```

## Analytic sensitivities and Jacobians

```python
from f404 import design, studio

eng = design()
points = [
    'DESIGN',
    {'name': 'wet_5k', 'mode': 'wet', 'alt': 5000, 'mach': 0.8, 'dts': 0, 'throttle': 3400},
]
sens = studio.sensitivities(eng, ['hpc_PR', 'mil_Tt4', 'max_Tt7'], ['Fn', 'TSFC', 'OPR'], points=points)
jac = studio.jacobian(eng, ['hpc_PR', 'mil_Tt4'], ['Fn', 'TSFC'], points=points)
```

On pyCycle, `studio.jacobian()` uses OpenMDAO `compute_totals()` for analytic paths
(summing `DESIGN` and `OD` `FAR_core` targets for `mil_Tt4` at wet OD, handling
`max_Tt7` at `OD.aug_ctrl.Tt7_cmd`, applying the `OPR` product rule and fixed-PLA
chain rule) and central finite differences for `PlaSchedule` fields or custom
derived callables, one-sided at a field's bound (such as the default `HPX = 0`).
On Rust, every named output is differentiated exactly with respect to every
`DesignInputs` and `PlaSchedule` field, through the `DESIGN` sizing; only derived
callables use finite differences. Non-converged OD points return `converged=False` and `NaN`
rows. `studio.sensitivities()` formats the result as a tidy `Deck` with raw
`dydx` and guarded normalized elasticity (`NaN` when `value_x == 0` or
`value_y == 0`). A finite-difference entry can be `NaN` at a converged point if
the perturbed solve fails there; try another `fd_step`.

**Derivatives on a table grid line.** The component maps and the gas table are
piecewise linear, so a derivative jumps where a point sits on a grid line. SLS mil
sits on six map lines, and 2900 R is a gas-table line. Rust returns the
derivative for the table cells the solver used and emits
`studio.TableKnotWarning` once per axis. Which side it reports is unspecified,
and pyCycle can report the other one. Move the point slightly (3099 R instead of
3100 R) if you need a unique value. The check covers off-design map coordinates and commanded
`Tt4`/`Tt7`; it does not cover other temperatures inside the engine.

## Gradient-assisted calibration (`#48`)

`studio.calibrate()` fits `DesignInputs` (and optionally `PlaSchedule` fields
or raw OpenMDAO paths) to weighted, provenance-tagged targets using a
Levenberg-Marquardt loop on `ProblemSession` that solves each step inside the
parameter bounds. Design decisions are in [ADR-0012](https://github.com/Jhawk414/F404/blob/main/docs/adr/0012-calibration-fitter.md).

```python
from f404 import studio

res = studio.calibrate('docs/calibration/f404_targets.yml', max_iter=10)
print(res.summary())
studio.save_calibration(res, 'studies/f404_cal')
```

- **Targets YAML (`studio.load_targets()`):** Every target requires `name`,
  `output`, `value`, `sigma`, `station`, `source`, and `provenance`
  (`M-DIR`, `M-SPEC`, `M-MOD`, or `M-PLOT`). Optional `enabled: false` keeps
  held targets documented (for example, `sls_max_ab_fn` in
  `docs/calibration/f404_targets.yml`, whose published rating differs from the model's
  max-AB calibration).
- **Units & paths:** Target `output` accepts deck column names (e.g. `Fn`,
  `OPR`, `LP_Nmech`), `Ps3` (HPC exit static pressure, psi), or, on pyCycle,
  point-relative OpenMDAO paths (e.g. `hpc.Fl_O:stat:P`). When `units` is
  specified, both values and analytic Jacobian rows are converted.
- **Bounds & regularization:** Box bounds come from Pydantic field constraints
  intersected with optional `ParameterSpec` overrides. `regularization` adds
  a dimensionless L2 penalty toward `prior` (defaulting to the initial value)
  scaled by characteristic parameter magnitude.
- **Identifiability (`res.svd`):** Full SVD of the dimensionless weighted data
  Jacobian reports singular values, condition number, effective rank, and
  weak/null-space directions.
- **Outputs:** `save_calibration()` writes `calibrated_design.yml`,
  `residuals.csv`, `history.csv`, and `summary.yml`, which records the solver and,
  on Rust, the SHA-256 of the gas table.
- **Verification mode:** Pass `gradient='fd'` to run the same LM loop with
  central finite differences instead of analytic totals.
- **Solver:** Pass `solver='pycycle'` to run the same fit on pyCycle.
  On `f404_targets.yml` both reach an objective of 513.634, but pyCycle stops as
  `stalled` instead of `ftol`. A8 is fixed, so the 1500 R idle point is close to
  the lowest power either can solve and trial steps can lose it.

## Other cycle topologies

These need pyCycle. Pass any `CycleSpec` (`ADR-0010`) to
`DesignStudy(..., cycle=my_spec, solver='pycycle')`, and
`studio.sensitivities(eng, ...)` and
`studio.calibrate(..., cycle=my_spec, solver='pycycle')` work from the spec.
