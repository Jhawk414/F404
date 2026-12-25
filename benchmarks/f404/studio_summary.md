# F404 Studio Parity Summary

Environment: `macOS-27.0.1-arm64-arm-64bit`, Python `3.12.14`, `om-pycycle==4.4.1`, `openmdao==3.45.2`, `air_jeta_full.gtgas`. Written by `studio_benchmark.py --write-summary`.

Matching pyCycle on the same gas table is **verification**, not **validation**. Checks run in parallel, so treat the times as approximate.

## Totals (`HPX = 150 hp`, 12 outputs, 25 `DesignInputs` fields)

Worst difference relative to the largest input-scaled derivative of each output. PLA rows add the 6 `PlaSchedule` fields to the finite-difference column.

| Point | vs. `compute_totals()` | vs. differences of the Rust engine |
| --- | ---: | ---: |
| DESIGN | `8.3e-09` | `1.3e-08` |
| dry 2900 R | `1.1e-07` | `1.7e-08` |
| wet 3500 R | `4.0e-08` | `3.5e-07` |
| PLA 60 | `2.0e-07` | `4.6e-08` |
| PLA 110 | `3.7e-08` | `1.2e-07` |
| SLS max AB | `1.6e-07` | `2.5e-06` |
| PLA 31 landmark, schedule fields | n/a | `2.1e-07` |
| PLA 87 landmark, schedule fields | n/a | `1.6e-06` |
| PLA 92.5 landmark, schedule fields | n/a | `4.3e-06` |
| PLA 130 landmark, schedule fields | n/a | `4.9e-06` |

## Derivatives on table grid lines

Elasticities with respect to `mil_Tt4`. The derivative is not unique here and Rust emits `TableKnotWarning`.

**SLS mil OD**

| Output | Step down | Step up | Rust | pyCycle |
| --- | ---: | ---: | ---: | ---: |
| `Fn` | -2.2783 | -2.8669 | -2.2851 | -2.8670 |
| `TSFC` | -1.1051 | -1.0057 | -1.1046 | -1.0057 |
| `W` | -0.9179 | -1.3373 | -0.9224 | -1.3374 |
| `BPR` | +7.2510 | +7.4610 | +7.2625 | +7.4607 |

**DESIGN at mil_Tt4 = 2900 R**

| Output | Step down | Step up | Rust | pyCycle |
| --- | ---: | ---: | ---: | ---: |
| `Fn` | +0.0000 | +0.0000 | -0.0000 | +0.0000 |
| `TSFC` | -0.2762 | -0.3461 | -0.2762 | -0.2762 |
| `W` | +0.1427 | +0.1751 | +0.1427 | +0.1427 |
| `BPR` | +8.2869 | +8.6440 | +8.2869 | +8.2869 |

## `DesignStudy`

18 rows, 15 converged on both solvers, with the same exception type or failure tag on the rest. One worker: pyCycle 51.0 s, Rust 0.078 s. Rust with 1 and 4 workers is identical.

| Columns | Worst relative difference |
| --- | ---: |
| stall margins and R-lines | `5.1e-05` (`fan_SMW`) |
| all other outputs | `7.6e-07` (`BPR`) |

## Calibration

| Fit | Solver | Result | Iterations | `DESIGN` / `OD` solves | Objective | Time (s) |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| Synthetic, 3 parameters | Rust | `ftol` | 4 | 5 / 18 | 4.61881e-19 | 0.05 |
| Synthetic, 3 parameters | pyCycle | `ftol` | 4 | 5 / 18 | 2.53321e-09 | 60.24 |
| Synthetic, 3 parameters | Rust, finite differences | `ftol` | 4 | 95 / 78 | 3.66954e-19 | 0.27 |
| `DESIGN` targets, 8 parameters | Rust | `stalled` | 13 | 35 / 0 | 25.5053 | 0.11 |
| `DESIGN` targets, 8 parameters | pyCycle | `stalled` | 13 | 35 / 0 | 25.5053 | 111.80 |
| `DESIGN` targets, 8 parameters | Rust, finite differences | `stalled` | 14 | 230 / 0 | 25.5054 | 0.58 |
| Full targets file, 8 parameters | Rust | `damping_max` | 11 | 33 / 43 | 564.947 | 0.13 |
| Full targets file, 8 parameters | pyCycle | `damping_max` | 8 | 28 / 35 | 598.744 | 368.64 |

Worst relative differences between the solvers:

| Fit | Quantity | Difference |
| --- | --- | ---: |
| Synthetic, 3 parameters | analytic vs. finite-difference parameters | `1.6e-13` |
| Synthetic, 3 parameters | starting objective | `2.8e-08` |
| Synthetic, 3 parameters | objective after the first step | `8.8e-05` |
| Synthetic, 3 parameters | final parameters | `9.0e-07` |
| Synthetic, 3 parameters | final model values | `3.0e-07` |
| Synthetic, 3 parameters | singular values | `1.5e-06` |
| Synthetic, 3 parameters | recovered parameters | `9.0e-07` |
| `DESIGN` targets, 8 parameters | analytic vs. finite-difference parameters | `7.4e-06` |
| `DESIGN` targets, 8 parameters | starting objective | `1.8e-10` |
| `DESIGN` targets, 8 parameters | objective after the first step | `1.6e-06` |
| `DESIGN` targets, 8 parameters | final parameters | `1.5e-11` |
| `DESIGN` targets, 8 parameters | final model values | `1.2e-11` |
| `DESIGN` targets, 8 parameters | singular values | `1.9e-11` |
| `DESIGN` targets, 8 parameters | final objective | `2.7e-10` |
| Full targets file, 8 parameters | starting objective | `4.6e-09` |
| Full targets file, 8 parameters | objective after the first step | `9.8e-08` |
| Full targets file, 8 parameters | data objective at pyCycle's final point | `6.3e-07` |

On the full file neither solver converges. The objectives match until iteration 2, where the paths split. The `sls_idle_1500` point decides which trial steps are accepted:

- At Rust's final parameters, the idle point converges on Rust.
- At Rust's final parameters, the idle point fails (`AnalysisError`) on pyCycle.
- At pyCycle's final parameters, the idle point converges on Rust.
- At pyCycle's final parameters, the idle point converges on pyCycle.
