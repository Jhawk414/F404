# F404 Parity Summary

Environment: `macOS-27.0.1-arm64-arm-64bit`, Python `3.12.14`, `om-pycycle==4.4.1`, `openmdao==3.45.2`, `air_jeta_f404.gtgas` (`16 x 100 x 125`), 1 thread.

Matching pyCycle on the same gas table is **verification**, not **validation**. It does not show that the model matches real F404 test data.

- LHS seed: `20261225` (48 samples)
- Total `DesignInputs` cases: `100` (only pyCycle converged: `0`, only Rust converged: `0`)
- Total OD grid points: `192` (worst rel diff: `4.25e-08` at `hpx250:dry:alt=5000.0:dTs=-30.0:thr=3100.0:BPR`; only pyCycle: `0`, only Rust: `18`)

## Committed Decks

| Mode | Rows | Rust time (ms) | Conv (pyC / Rust) | Only pyC | Only Rust (extrap) | Worst non-exempt | Worst stall/R-line |
| --- | ---: | ---: | --- | ---: | ---: | --- | --- |
| dry | 792 | 129.2 | 775 / 790 | 0 | 15 (15) | `1.93e-05` (`Fn`) | `4.20e-05` (`hpc_SMW`) |
| wet | 792 | 181.4 | 724 / 784 | 0 | 60 (60) | `1.61e-05` (`BPR`) | `5.84e-05` (`fan_SMW`) |

`Ps9` is exempt on committed deck comparisons (exact ambient in Rust vs. ~7 ppm Newton tolerance drift in pyCycle). `fan_SMW` and `hpc_SMW` are included in the stall-margin check. Tolerances: `< 3e-5` non-exempt, `< 1e-4` stall margins/R-line.

## DesignInputs Grid (pyCycle `atol=1e-7`, worst rel diff per column)

| Column | Worst rel diff | Case |
| --- | ---: | --- |
| `SLS_mil.BPR` | `1.01e-07` | `lhs:1` |
| `DESIGN.BPR` | `8.08e-08` | `lhs:1` |
| `SLS_maxAB.BPR` | `7.99e-08` | `lhs:1` |
| `size:bypass_duct.area` | `6.78e-08` | `lhs:1` |
| `SLS_maxAB.A8` | `5.51e-08` | `oat:hpc_eff=0.82` |
| `SLS_maxAB.Fn` | `3.21e-08` | `oat:hpc_PR=8.0` |
| `size:lpt.s_Wp` | `3.18e-08` | `oat:HPX=500.0` |
| `SLS_maxAB.hpc_Wc` | `3.01e-08` | `lhs:23` |
| `size:lpt.s_PR` | `2.98e-08` | `oat:HPX=500.0` |
| `size:hpt.s_PR` | `2.73e-08` | `oat:HPX=500.0` |
| `SLS_maxAB.W` | `2.36e-08` | `oat:hpc_PR=8.0` |
| `SLS_maxAB.fan_Wc` | `2.36e-08` | `oat:hpc_PR=8.0` |
| `SLS_maxAB.TSFC` | `1.90e-08` | `oat:hpc_eff=0.82` |
| `SLS_mil.TSFC` | `1.86e-08` | `lhs:46` |
| `SLS_mil.hpc_Wc` | `1.71e-08` | `oat:HPX=500.0` |
| `DESIGN.TSFC` | `1.63e-08` | `oat:HPX=500.0` |
| `size:hpt.s_Wp` | `1.63e-08` | `oat:HPX=500.0` |
| `size:burner.ref0` | `1.63e-08` | `oat:HPX=500.0` |
| `DESIGN.hpc_Wc` | `1.63e-08` | `oat:HPX=500.0` |
| `size:hpc.s_Wc` | `1.63e-08` | `oat:HPX=500.0` |
| `size:mixer.area1` | `1.62e-08` | `oat:HPX=500.0` |
| `SLS_mil.Tt6` | `1.26e-08` | `oat:HPX=500.0` |
| `SLS_mil.T7` | `1.26e-08` | `oat:HPX=500.0` |
| `SLS_maxAB.fan_Nc` | `1.25e-08` | `lhs:23` |
| `SLS_mil.A8` | `1.24e-08` | `lhs:38` |
| `SLS_maxAB.FAR_ab` | `1.23e-08` | `oat:hpc_eff=0.82` |
| `SLS_maxAB.eta_ab` | `1.20e-08` | `oat:hpc_eff=0.82` |
| `SLS_maxAB.FAR_core` | `1.17e-08` | `oat:hpc_PR=8.0` |
| `SLS_mil.Fn` | `1.04e-08` | `lhs:25` |
| `SLS_mil.fan_Wc` | `9.64e-09` | `lhs:46` |
| `SLS_mil.W` | `9.64e-09` | `lhs:46` |
| `size:ab.ref2` | `9.61e-09` | `oat:HPX=500.0` |
| `DESIGN.Tt6` | `9.61e-09` | `oat:HPX=500.0` |
| `SLS_maxAB.hpc_Nc` | `5.65e-09` | `oat:hpc_PR=8.0` |
| `size:fan.s_Wc` | `5.44e-09` | `lhs:46` |
| `DESIGN.fan_Wc` | `5.44e-09` | `lhs:46` |
| `DESIGN.W` | `5.44e-09` | `lhs:46` |
| `size:ab.ref0` | `5.15e-09` | `lhs:46` |
| `SLS_mil.fan_Nc` | `4.46e-09` | `lhs:10` |
| `SLS_mil.hpc_Nc` | `2.49e-09` | `oat:fan_PR=3.3` |
| `SLS_maxAB.T4` | `2.32e-09` | `lhs:0` |
| `size:lpt.s_Np` | `1.79e-09` | `lhs:46` |
| `SLS_mil.FAR_core` | `1.48e-09` | `oat:hpc_PR=8.0` |
| `SLS_maxAB.T7` | `1.46e-09` | `lhs:11` |
| `SLS_mil.T4` | `1.39e-09` | `oat:fan_PR=3.3` |
| `size:mixer.area` | `8.49e-10` | `lhs:0` |
| `size:ab.ref1` | `7.67e-10` | `oat:HPX=500.0` |
| `SLS_maxAB.eta_burner` | `6.01e-10` | `lhs:23` |
| `size:mixer_duct.area` | `5.58e-10` | `lhs:46` |
| `DESIGN.A8` | `4.62e-10` | `lhs:46` |
| `size:A8` | `4.62e-10` | `lhs:46` |
| `SLS_mil.eta_burner` | `4.42e-10` | `oat:burner_eff_ref=0.95` |
| `DESIGN.Fn` | `4.35e-10` | `lhs:23` |
| `size:burner.ref2` | `2.05e-12` | `lhs:24` |
| `DESIGN.FAR_core` | `1.81e-12` | `lhs:26` |
| `size:hpc.s_Nc` | `6.83e-13` | `oat:fan_eff=0.84` |
| `DESIGN.hpc_Nc` | `6.83e-13` | `oat:fan_eff=0.84` |
| `size:burner.ref1` | `1.83e-15` | `lhs:46` |
| `DESIGN.fan_Nc` | `3.64e-16` | `default` |
| `size:fan.s_Nc` | `3.64e-16` | `default` |
| `size:hpt.s_Np` | `3.50e-16` | `lhs:44` |
| `DESIGN.T4` | `1.59e-16` | `lhs:20` |
| `size:fan.s_PR` | `0.00e+00` | `default` |
| `size:fan.s_eff` | `0.00e+00` | `default` |
| `size:hpc.s_PR` | `0.00e+00` | `default` |
| `size:hpc.s_eff` | `0.00e+00` | `default` |
| `size:hpt.s_eff` | `0.00e+00` | `default` |
| `size:lpt.s_eff` | `0.00e+00` | `default` |

## Off-Design Grid (pyCycle `atol=1e-7`, worst rel diff per column)

| Column | Worst rel diff | Point |
| --- | ---: | --- |
| `BPR` | `4.25e-08` | `hpx250:dry:alt=5000.0:dTs=-30.0:thr=3100.0` |
| `Fn` | `2.93e-08` | `low_pr:dry:alt=5000.0:dTs=-30.0:thr=2900.0` |
| `W` | `2.00e-08` | `hpx250:dry:alt=25000.0:dTs=30.0:thr=2900.0` |
| `TSFC` | `1.52e-08` | `hpx250:dry:alt=25000.0:dTs=30.0:thr=2900.0` |
| `A8` | `9.82e-09` | `small_6k:dry:alt=5000.0:dTs=30.0:thr=3100.0` |
| `T7` | `8.73e-09` | `hpx250:dry:alt=5000.0:dTs=-30.0:thr=3100.0` |
| `FAR_ab` | `5.12e-09` | `small_6k:wet:alt=15000.0:dTs=30.0:thr=3384.2` |
| `T4` | `4.24e-09` | `default:wet:alt=15000.0:dTs=30.0:thr=3384.2` |
| `eta_ab` | `2.82e-09` | `hpx250:wet:alt=25000.0:dTs=30.0:thr=3584.2` |
| `eta_burner` | `1.09e-09` | `hpx250:dry:alt=25000.0:dTs=30.0:thr=2900.0` |

## Single-solver convergence

One-off probe observation: at 5,000 ft static, both solvers agree down to `dTs = -15 R`, pyCycle stops at `-17.5 R`, and Rust continues smoothly to `-40 R` (consistent with a pyCycle convergence limit rather than a second root). Most Rust-only deck rows carry `fan.NcMap` or `gas table FAR` extrapolation flags (see counts above).

- Design grid only pyCycle converged: none
- Design grid only Rust converged: none
- OD grid only pyCycle converged (0): none
- OD grid only Rust converged (18): ['default:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'default:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'default:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'hpx250:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'hpx250:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'hpx250:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'small_6k:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'small_6k:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'small_6k:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'high_pr:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'high_pr:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'high_pr:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'low_pr:dry:alt=20000.0:dTs=-30.0:thr=3100.0 (pyc=AnalysisError)', 'low_pr:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'low_pr:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)', 'hot_t4:dry:alt=20000.0:dTs=-30.0:thr=3250.0 (pyc=AnalysisError)', 'hot_t4:wet:alt=20000.0:dTs=-30.0:thr=3584.2 (pyc=AnalysisError)', 'hot_t4:wet:alt=20000.0:dTs=-30.0:thr=3384.2 (pyc=AnalysisError)']
- Committed `dry` deck only Rust converged (15):
  - `alt=0.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=0.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=0.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=0.0 (fan.NcMap;fan.RlineMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=2500.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=2500.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=2500.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=5000.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.4,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=5000.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=0.0 (fan.NcMap)`
  - `alt=5000.0,dTs=-30.0,MN=0.2,T4=3100.0,T7=0.0 (fan.NcMap)`
- Committed `wet` deck only Rust converged (60):
  - `alt=0.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=0.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=0.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=0.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=0.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=0.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=0.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=0.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=0.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=0.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=0.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=0.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=2500.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=2984.2 (fan.NcMap;fan.RlineMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=3184.2 (fan.NcMap;fan.RlineMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=3384.2 (fan.NcMap;fan.RlineMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.001,T4=3100.0,T7=3584.2 (fan.NcMap;fan.RlineMap;gas table FAR)`
  - `alt=2500.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.2,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=2500.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=2500.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=2500.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=2500.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=2500.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=5000.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-50.0,MN=0.4,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=5000.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.001,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=5000.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.2,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=5000.0,dTs=-40.0,MN=0.4,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.4,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.4,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-40.0,MN=0.4,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=5000.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-30.0,MN=0.001,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`
  - `alt=5000.0,dTs=-30.0,MN=0.2,T4=3100.0,T7=2984.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-30.0,MN=0.2,T4=3100.0,T7=3184.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-30.0,MN=0.2,T4=3100.0,T7=3384.2 (fan.NcMap)`
  - `alt=5000.0,dTs=-30.0,MN=0.2,T4=3100.0,T7=3584.2 (fan.NcMap;gas table FAR)`

## Totals (`HPX=150 hp`, interior point `alt=5000, MN=0.5, dTs=5, T4=3050`, wet `T7=3500`)

| Point | Worst rel diff vs. central FD (incl. `HPX`) | Worst rel diff vs. OpenMDAO `compute_totals()` |
| --- | ---: | ---: |
| dry | `4.55e-08` | `5.86e-08` |
| wet | `5.96e-09` | `2.59e-08` |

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
