# F404 Parity Summary

Matching pyCycle on the same gas table is **verification**, not **validation**. It does not show that the model matches real F404 test data.

- LHS seed: `20261225` (48 samples)
- Total `DesignInputs` cases: `100` (only pyCycle converged: `0`, only Rust converged: `1`)
- Total OD grid points: `192` (worst rel diff: `6.31e-08` at `high_pr:dry:alt=5000.0:dTs=30.0:thr=2900.0:Fn`; only pyCycle: `0`, only Rust: `22`)

## Committed v0.11.0 Decks

| Mode | Rows | Rust time (ms) | Conv (pyC / Rust) | Only pyC | Only Rust (extrap) | Worst non-exempt | Worst stall/R-line |
| --- | ---: | ---: | --- | ---: | ---: | --- | --- |
| dry | 792 | 138.5 | 772 / 790 | 0 | 18 (16) | `1.51e-05` (`BPR`) | `4.13e-05` (`fan_SMW`) |
| wet | 792 | 192.5 | 708 / 784 | 0 | 76 (70) | `2.08e-05` (`ab_dPqP`) | `5.45e-05` (`fan_SMW`) |

`Ps9` is exempt on committed deck comparisons (exact ambient in Rust vs. ~7 ppm Newton tolerance drift in pyCycle). `fan_SMW` and `hpc_SMW` are included in the stall-margin check. Tolerances: `< 3e-5` non-exempt, `< 1e-4` stall margins/R-line.

## DesignInputs Grid (pyCycle `atol=1e-7`, worst rel diff per column)

| Column | Worst rel diff | Case |
| --- | ---: | --- |
| `SLS_mil.BPR` | `1.04e-07` | `lhs:1` |
| `SLS_maxAB.BPR` | `9.84e-08` | `lhs:24` |
| `DESIGN.BPR` | `8.03e-08` | `lhs:1` |
| `size:bypass_duct.area` | `6.74e-08` | `lhs:1` |
| `SLS_maxAB.A8` | `6.61e-08` | `oat:ram_recovery=0.95` |
| `SLS_maxAB.Fn` | `4.87e-08` | `lhs:24` |
| `SLS_maxAB.hpc_Wc` | `4.13e-08` | `lhs:24` |
| `SLS_maxAB.W` | `3.52e-08` | `lhs:24` |
| `SLS_maxAB.fan_Wc` | `3.52e-08` | `lhs:24` |
| `size:lpt.s_Wp` | `3.32e-08` | `lhs:46` |
| `size:lpt.s_PR` | `3.11e-08` | `oat:HPX=500.0` |
| `size:hpt.s_PR` | `2.84e-08` | `oat:HPX=500.0` |
| `SLS_mil.hpc_Wc` | `2.02e-08` | `lhs:46` |
| `SLS_mil.TSFC` | `1.84e-08` | `lhs:46` |
| `SLS_mil.A8` | `1.80e-08` | `lhs:42` |
| `SLS_maxAB.FAR_core` | `1.75e-08` | `lhs:24` |
| `SLS_maxAB.fan_Nc` | `1.75e-08` | `lhs:24` |
| `size:mixer.area1` | `1.69e-08` | `lhs:46` |
| `DESIGN.TSFC` | `1.68e-08` | `lhs:46` |
| `DESIGN.hpc_Wc` | `1.68e-08` | `lhs:46` |
| `size:hpc.s_Wc` | `1.68e-08` | `lhs:46` |
| `size:burner.ref0` | `1.68e-08` | `lhs:46` |
| `size:hpt.s_Wp` | `1.68e-08` | `lhs:46` |
| `SLS_maxAB.TSFC` | `1.63e-08` | `lhs:24` |
| `SLS_mil.T7` | `1.26e-08` | `lhs:22` |
| `SLS_mil.Tt6` | `1.26e-08` | `lhs:22` |
| `SLS_mil.fan_Wc` | `1.01e-08` | `lhs:1` |
| `SLS_mil.W` | `1.01e-08` | `lhs:1` |
| `SLS_maxAB.eta_ab` | `9.99e-09` | `oat:ram_recovery=0.95` |
| `DESIGN.Tt6` | `9.58e-09` | `lhs:46` |
| `size:ab.ref2` | `9.58e-09` | `lhs:46` |
| `SLS_maxAB.hpc_Nc` | `9.19e-09` | `lhs:24` |
| `SLS_maxAB.FAR_ab` | `8.85e-09` | `lhs:24` |
| `SLS_mil.Fn` | `7.84e-09` | `lhs:42` |
| `DESIGN.fan_Wc` | `5.19e-09` | `lhs:22` |
| `size:fan.s_Wc` | `5.19e-09` | `lhs:22` |
| `DESIGN.W` | `5.19e-09` | `lhs:22` |
| `size:ab.ref0` | `4.91e-09` | `lhs:22` |
| `SLS_mil.fan_Nc` | `4.24e-09` | `lhs:4` |
| `SLS_mil.hpc_Nc` | `3.69e-09` | `lhs:32` |
| `SLS_mil.T4` | `3.14e-09` | `lhs:42` |
| `SLS_mil.FAR_core` | `2.69e-09` | `lhs:42` |
| `SLS_maxAB.T4` | `2.48e-09` | `lhs:38` |
| `SLS_maxAB.T7` | `2.32e-09` | `lhs:24` |
| `size:lpt.s_Np` | `1.79e-09` | `lhs:46` |
| `DESIGN.A8` | `8.77e-10` | `lhs:46` |
| `size:A8` | `8.77e-10` | `lhs:46` |
| `SLS_maxAB.eta_burner` | `7.98e-10` | `lhs:24` |
| `size:ab.ref1` | `7.86e-10` | `lhs:11` |
| `size:mixer_duct.area` | `7.27e-10` | `lhs:1` |
| `size:mixer.area` | `7.25e-10` | `lhs:46` |
| `DESIGN.Fn` | `5.06e-10` | `lhs:23` |
| `SLS_mil.eta_burner` | `4.87e-10` | `lhs:32` |
| `DESIGN.FAR_core` | `9.40e-13` | `lhs:0` |
| `size:burner.ref2` | `1.94e-13` | `oat:hpc_PR=8.0` |
| `size:hpc.s_Nc` | `3.80e-14` | `oat:fan_PR=3.3` |
| `DESIGN.hpc_Nc` | `3.80e-14` | `oat:fan_PR=3.3` |
| `size:burner.ref1` | `5.63e-15` | `lhs:3` |
| `size:hpt.s_Np` | `3.50e-16` | `lhs:44` |
| `DESIGN.T4` | `1.57e-16` | `lhs:33` |
| `DESIGN.fan_Nc` | `0.00e+00` | `default` |
| `size:fan.s_PR` | `0.00e+00` | `default` |
| `size:fan.s_eff` | `0.00e+00` | `default` |
| `size:fan.s_Nc` | `0.00e+00` | `default` |
| `size:hpc.s_PR` | `0.00e+00` | `default` |
| `size:hpc.s_eff` | `0.00e+00` | `default` |
| `size:hpt.s_eff` | `0.00e+00` | `default` |
| `size:lpt.s_eff` | `0.00e+00` | `default` |

## Single-solver convergence

Note on Rust-only points: at 5,000 ft static, both solvers agree down to `dTs = -15 R`, pyCycle stops at `-17.5 R`, and Rust continues smoothly to `-40 R` (consistent with a pyCycle convergence limit rather than a second root). Most Rust-only deck rows carry `fan.NcMap` or `gas table FAR` extrapolation flags (see counts above).

- Design grid only pyCycle converged: none
- Design grid only Rust converged: ['corner:fan_PR=4.6,hpc_PR=7.4 (pyc=AnalysisError)']
- OD grid only pyCycle converged (0): none
- OD grid only Rust converged (22): ['default:dry:alt=20000.0:dTs=30.0:thr=3100.0 (pyc=AnalysisError)', 'default:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'default:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'default:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'hpx250:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'hpx250:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'hpx250:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'small_6k:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'small_6k:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'small_6k:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'high_pr:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'high_pr:dry:alt=25000.0:dTs=30.0:thr=2900.0 (pyc=AnalysisError)', 'high_pr:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'high_pr:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'high_pr:wet:alt=25000.0:dTs=30.0:thr=3584.2 (pyc=AnalysisError)', 'low_pr:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'low_pr:wet:alt=20000.0:dTs=30.0:thr=3384.2 (pyc=AnalysisError)', 'low_pr:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'low_pr:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'hot_t4:dry:alt=20000.0:dTs=-30.0:thr=3250.0 (pyc=AnalysisError)', 'hot_t4:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'hot_t4:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)']

## Totals (`HPX=150 hp`, interior point `alt=5000, MN=0.5, dTs=5, T4=3050`, wet `T7=3500`)

| Point | Worst rel diff vs. central FD (incl. `HPX`) | Worst rel diff vs. OpenMDAO `compute_totals()` |
| --- | ---: | ---: |
| dry | `2.27e-08` | `8.09e-08` |
| wet | `6.82e-08` | `4.17e-08` |

Known gap against ADR-0016 §7: `HPX` totals are verified against central FD on the fixed-size Rust model only, because `MPMixedFlowTurbofan` promotes `hp_shaft.HPX` across both `DESIGN` and `OD` in OpenMDAO.

## Deliberate model-equation breakage checks (vs. pyCycle parity)

| Component | Result |
| --- | --- |
| bleed | CAUGHT |
| mixer | CAUGHT |
| AB loss | CAUGHT |
| HPX | CAUGHT |
| nozzle schedule | CAUGHT |
| combustion eff | CAUGHT |
