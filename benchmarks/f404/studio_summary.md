# F404 Studio Parity Summary

Environment: `macOS-27.0.1-arm64-arm-64bit`, Python `3.12.14`, `om-pycycle==4.4.1`, `openmdao==3.45.2`, `air_jeta_f404.gtgas` (`16 x 100 x 125`). Written by `studio_benchmark.py --write-summary`.

Matching pyCycle on the same gas table is **verification**, not **validation**. Checks run in parallel, so treat the times as approximate.

## Totals (`HPX = 150 hp`, 12 outputs, 25 `DesignInputs` fields)

Worst difference relative to the largest input-scaled derivative of each output. PLA rows add the 6 `PlaSchedule` fields to the finite-difference column.

| Point | vs. `compute_totals()` | vs. differences of the Rust engine |
| --- | ---: | ---: |
| DESIGN | `8.0e-09` | `3.9e-09` |
| dry 2900 R | `2.0e-07` | `3.4e-08` |
| wet 3500 R | `3.1e-08` | `1.1e-07` |
| PLA 60 | `6.6e-08` | `2.6e-08` |
| PLA 110 | `3.1e-08` | `8.1e-08` |
| SLS max AB | `2.2e-07` | `5.4e-06` |
| PLA 31 landmark, schedule fields | n/a | `8.5e-08` |
| PLA 87 landmark, schedule fields | n/a | `1.6e-06` |
| PLA 92.5 landmark, schedule fields | n/a | `2.8e-06` |
| PLA 130 landmark, schedule fields | n/a | `7.1e-06` |

## Derivatives on table grid lines

Elasticities with respect to `mil_Tt4`. The derivative is not unique here and Rust emits `TableKnotWarning`.

**SLS mil OD**

| Output | Step down | Step up | Rust | pyCycle |
| --- | ---: | ---: | ---: | ---: |
| `Fn` | -2.0444 | -2.5805 | -2.0545 | -2.5805 |
| `TSFC` | -0.8889 | -0.7641 | -0.8874 | -0.7641 |
| `W` | -0.8935 | -1.3027 | -0.9007 | -1.3027 |
| `BPR` | +6.1838 | +6.2200 | +6.1980 | +6.2200 |

**DESIGN at mil_Tt4 = 2866.59 R**

| Output | Step down | Step up | Rust | pyCycle |
| --- | ---: | ---: | ---: | ---: |
| `Fn` | -0.0000 | -0.0000 | -0.0000 | -0.0000 |
| `TSFC` | -0.2832 | -0.3619 | -0.2832 | -0.3619 |
| `W` | +0.1668 | +0.2049 | +0.1668 | +0.2049 |
| `BPR` | +9.1928 | +9.6356 | +9.1928 | +9.6356 |

## `DesignStudy`

18 rows, 15 converged on both solvers, with the same exception type or failure tag on the rest. One worker: pyCycle 44.3 s, Rust 0.061 s. Rust with 1 and 4 workers is identical.

| Columns | Worst relative difference |
| --- | ---: |
| stall margins and R-lines | `5.1e-05` (`fan_SMW`) |
| all other outputs | `8.6e-07` (`fan_PR`) |

## Calibration

| Fit | Solver | Result | Iterations | `DESIGN` / `OD` solves | Objective | Time (s) |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| Synthetic, 3 parameters | Rust | `xtol` | 5 | 5 / 18 | 2.63804e-10 | 0.04 |
| Synthetic, 3 parameters | pyCycle | `xtol` | 5 | 5 / 18 | 8.29693e-10 | 46.37 |
| Synthetic, 3 parameters | Rust, finite differences | `xtol` | 5 | 95 / 78 | 3.43289e-10 | 0.24 |
| `DESIGN` targets, 8 parameters | Rust | `ftol` | 4 | 5 / 0 | 24.9515 | 0.04 |
| `DESIGN` targets, 8 parameters | pyCycle | `ftol` | 4 | 5 / 0 | 24.9515 | 15.06 |
| `DESIGN` targets, 8 parameters | Rust, finite differences | `ftol` | 4 | 77 / 0 | 24.9515 | 0.17 |
| Full targets file, 8 parameters | Rust | `ftol` | 5 | 18 / 23 | 513.634 | 0.08 |
| Full targets file, 8 parameters | pyCycle | `stalled` | 3 | 18 / 20 | 513.634 | 210.60 |

Worst relative differences between the solvers:

| Fit | Quantity | Difference |
| --- | --- | ---: |
| Synthetic, 3 parameters | analytic vs. finite-difference parameters | `5.3e-09` |
| Synthetic, 3 parameters | starting objective | `4.7e-08` |
| Synthetic, 3 parameters | objective after the first step | `4.7e-08` |
| Synthetic, 3 parameters | final parameters | `1.1e-07` |
| Synthetic, 3 parameters | final model values | `6.6e-08` |
| Synthetic, 3 parameters | singular values | `1.2e-07` |
| Synthetic, 3 parameters | recovered parameters | `1.5e-07` |
| `DESIGN` targets, 8 parameters | analytic vs. finite-difference parameters | `3.1e-09` |
| `DESIGN` targets, 8 parameters | starting objective | `2.3e-10` |
| `DESIGN` targets, 8 parameters | objective after the first step | `2.7e-10` |
| `DESIGN` targets, 8 parameters | final parameters | `5.4e-11` |
| `DESIGN` targets, 8 parameters | final model values | `2.2e-11` |
| `DESIGN` targets, 8 parameters | singular values | `8.2e-11` |
| `DESIGN` targets, 8 parameters | final objective | `3.9e-10` |
| Full targets file, 8 parameters | starting objective | `8.6e-09` |
| Full targets file, 8 parameters | objective after the first step | `3.7e-07` |
| Full targets file, 8 parameters | data objective at pyCycle's final point | `9.0e-06` |

On the full file the objectives match through iteration 3, where pyCycle stops (`stalled`). Rust stops at iteration 5 (`ftol`). The `sls_idle_1500` point is close to the lowest power either can solve:

- At Rust's final parameters, the idle point converges on Rust.
- At Rust's final parameters, the idle point converges on pyCycle.
- At pyCycle's final parameters, the idle point converges on Rust.
- At pyCycle's final parameters, the idle point converges on pyCycle.
