# Studio guide (`f404.studio`)

`f404.studio` runs parametric sizing studies, design-to-off-design trade
studies, carpet plots, and analytic sensitivities on top of the public API
(`Deck`, `CycleSpec`, `design`, `run_point`, `sweep`). Design decisions are in
[ADR-0011](https://github.com/Jhawk414/F404/blob/main/docs/adr/0011-f404-studio.md).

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
  output vectors plus `PsResid._ps_guess_cache` before every case. Any custom
  `derived` callable must be a top-level picklable function.
- **Built-in derived metrics:** `studio.specific_thrust` (`Fn / W`,
  `lbf/(lbm/s)`) and `studio.thermal_efficiency` (nozzle kinetic-energy rate
  over fuel chemical power, valid at static conditions).
- **`save_study(study, dk, out_dir)`** writes `study_results.csv` and
  `study.resolved.yml`.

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

`studio.jacobian()` uses OpenMDAO `compute_totals()` for analytic paths
(summing `DESIGN` and `OD` `FAR_core` targets for `mil_Tt4` at wet OD, handling
`max_Tt7` at `OD.aug_ctrl.Tt7_cmd`, applying the `OPR` product rule and fixed-PLA
chain rule) and central finite differences for `PlaSchedule` fields or custom
derived callables, one-sided at a field's bound (such as the default `HPX = 0`).
Non-converged OD points return `converged=False` and `NaN`
rows. `studio.sensitivities()` formats the result as a tidy `Deck` with raw
`dydx` and guarded normalized elasticity (`NaN` when `value_x == 0` or
`value_y == 0`). A finite-difference entry can be `NaN` at a converged point if
the perturbed solve fails there; try another `fd_step`.

## Gradient-assisted calibration (`#48`)

`studio.calibrate()` fits `DesignInputs` (and optionally `PlaSchedule` fields
or raw OpenMDAO paths) to weighted, provenance-tagged targets using a
projected active-set Levenberg-Marquardt loop on `ProblemSession`. Design
decisions are in [ADR-0012](https://github.com/Jhawk414/F404/blob/main/docs/adr/0012-calibration-fitter.md).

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
  `docs/calibration/f404_targets.yml` pending `#35`).
- **Units & paths:** Target `output` accepts deck column names (e.g. `Fn`,
  `OPR`, `LP_Nmech`) or point-relative OpenMDAO paths (e.g. `hpc.Fl_O:stat:P`).
  When `units` is specified on a path output, both values and analytic Jacobian
  rows convert via OpenMDAO `convert_units`.
- **Bounds & regularization:** Box bounds come from Pydantic field constraints
  intersected with optional `ParameterSpec` overrides. `regularization` adds
  a dimensionless L2 penalty toward `prior` (defaulting to the initial value)
  scaled by characteristic parameter magnitude.
- **Identifiability (`res.svd`):** Full SVD of the dimensionless weighted data
  Jacobian reports singular values, condition number, effective rank, and
  weak/null-space directions.
- **Outputs:** `save_calibration()` writes `calibrated_design.yml`,
  `residuals.csv`, `history.csv`, and `summary.yml`.
- **Verification mode:** Pass `gradient='fd'` to run the same LM loop with
  central finite differences instead of analytic `compute_totals()`.

## Other cycle topologies

Pass any `CycleSpec` (`ADR-0010`) to `DesignStudy(..., cycle=my_spec)`, and
`studio.sensitivities(eng, ...)` and `studio.calibrate(..., cycle=my_spec)`
work automatically from the spec.
