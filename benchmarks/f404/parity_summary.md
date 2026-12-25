# F404 Parity Summary

Run on macOS arm64 (Apple M5), Python 3.12.14, Rust 1.100.1, `om-pycycle==4.4.1`, `openmdao==3.45.2`, `air_jeta_full.gtgas` (`20 x 110 x 100`), 1 thread.

Matching pyCycle on the same gas table is **verification**, not **validation**. It does not show that the model matches real F404 test data.

- LHS seed: `20261225` (48 samples)
- Total `DesignInputs` cases: `100` (only pyCycle converged: `0`, only Rust converged: `1`)
- Total OD grid points: `192` across 6 designs (only pyCycle converged: `0`, only Rust converged: `23`)

## Committed v0.11.0 Decks

| Mode | Rows | Rust time (ms) | Conv (pyCycle / Rust) | Only pyC | Only Rust | Worst non-exempt | Worst stall/R-line |
| --- | ---: | ---: | --- | ---: | ---: | --- | --- |
| dry | 792 | 114.2 | 772 / 790 | 0 | 18 | `1.51e-05` (`BPR`) | `3.30e-05` (`fan_SMN`) |
| wet | 792 | 141.3 | 708 / 784 | 0 | 76 | `2.08e-05` (`ab_dPqP`) | `5.23e-05` (`fan_SMN`) |

`Ps9` is exempt on committed deck comparisons (exact ambient in Rust vs. ~7 ppm Newton tolerance drift in pyCycle deck rows). Tolerances: `< 3e-5` non-exempt, `< 1e-4` stall margins/R-line.

## DesignInputs Grid (pyCycle `atol=1e-7`, 3 sizing points + `size:*`)

| Metric | Value |
| --- | --- |
| Total cases | 100 (default + 41 one-at-a-time + 48 seeded LHS + corner `fan_PR=4.6, hpc_PR=7.4`) |
| Only pyCycle converged | `0` |
| Only Rust converged | `1` (`corner:fan_PR=4.6,hpc_PR=7.4`, pyCycle failed cold start) |
| Worst rel diff (all columns, all 3 sizing points + `size:*`) | `1.04e-07` (`SLS_mil.BPR @ lhs:1`, tolerance `< 1e-6`) |

## Off-Design Grid (6 designs, dry/wet, full/part power, 5k-25k ft, `dTs=±30 R`)

Designs: `default`, `hpx250` (`HPX=250`), `small_6k` (`fn_target=6000`), `high_pr` (`fan_PR=4.4, hpc_PR=7.0`), `low_pr` (`fan_PR=3.6, hpc_PR=5.6`), `hot_t4` (`mil_Tt4=3250`).

| Metric | Value |
| --- | --- |
| Total points | 192 |
| Only pyCycle converged | `0` |
| Only Rust converged | `23` (pyCycle `AnalysisError` at 20,000-25,000 ft) |
| Worst rel diff (vs. pyCycle default sweep tolerance) | `5.29e-06` (`hpx250:dry:alt=25000.0:dTs=30.0:thr=3100.0:BPR`) |

Note: `high_pr` used `(4.4, 7.0)` for the OD comparison because pyCycle itself raised `DesignConvergenceError` from a cold start at `(4.5, 7.2)`.

## Totals (`HPX=150 hp`, interior point `alt=5000, MN=0.5, dTs=5, T4=3050`, wet `T7=3500`)

| Point | Worst rel diff vs. central FD (incl. `HPX`) | Worst rel diff vs. OpenMDAO `compute_totals()` |
| --- | ---: | ---: |
| dry | `2.27e-08` | `8.09e-08` |
| wet | `6.82e-08` | `4.17e-08` |

`HPX` is verified against central FD on the fixed-size Rust model because `MPMixedFlowTurbofan` promotes `hp_shaft.HPX` across both `DESIGN` and `OD` in OpenMDAO.

## Deliberate breakage checks

| Component | Result |
| --- | --- |
| bleed (`bld3_cool3_frac_W`) | CAUGHT |
| mixer (`mixer_duct_dPqP`) | CAUGHT |
| AB loss (`ab_eff_ref`) | CAUGHT |
| HPX (`HPX=250`) | CAUGHT |
| nozzle schedule (`max_Tt7`) | CAUGHT |
| combustion eff (`burner_eff_ref`) | CAUGHT |
