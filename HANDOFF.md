# F404 handoff - 26 Dec 2026

Current state and next work only. Session history is in
`git log --follow -- HANDOFF.md` and `git log --follow -- AGENTS/`. Decisions are in
[`docs/adr/`](docs/adr/).

## Current state

- **Solver:** the bundled Rust solver is the default for the Python API, the studio,
  the CLI and YAML runs ([ADR-0019](docs/adr/0019-rust-solver-packaging.md)). pyCycle is
  the optional second solver (`f404[pycycle]`), the source of the equations, maps and
  gas properties, and the reference Rust is checked against. `Engine.prob`, raw OpenMDAO
  paths and custom `CycleSpec` cycles need it. Neither solver falls back to the other.
- **Engine:** one engine, sized at sea-level-static dry MIL: DESIGN Mach 0.001, thrust
  11,000 lbf, Tt4 3100 R. One `OD` point handles dry and wet operation.
- **Max AB:** Tt7 **3584.20 R**, calibrated to 17,700 lbf on the `om-pycycle` 4.4.1
  table with combustion efficiency ([ADR-0014](docs/adr/0014-combustion-efficiency.md)).
  On the bundled finer gas table ([ADR-0018](docs/adr/0018-finer-gas-table.md)) it gives
  **17,691.33 lbf**. Afterburner loss is Kumar flameholder drag plus Rayleigh
  heat-addition loss: 2.1% cold, 6.6% at SLS max AB. DESIGN includes the cold loss.
- **Nozzle:** dry A8 is the DESIGN throat. Wet A8 uses explicit choked-flow continuity,
  which holds the gas generator near its dry state. The dry schedule in
  [ADR-0020](docs/adr/0020-dry-nozzle-schedule-and-idle.md) is planned, not implemented.
- **Decks:** the default grids are 6 Mach levels, 3 altitudes, 11 temperature offsets and
  4 power levels, or **792 points per mode**. The committed decks are pyCycle temperature
  decks and converge **775/792** dry and **724/792** wet. Rust converges 790 and 784 on the
  same grids. [`docs/status.md`](docs/status.md) has the per-Mach counts.
- **Verification, not validation:** the solvers agree on the same gas table
  ([parity summary](benchmarks/f404/parity_summary.md)). The model has not been validated
  against public F404 data.
- **Reference environment:** Python 3.12.14, OpenMDAO 3.45.2, NumPy 2.5.5, `om-pycycle`
  4.4.1, Rust 1.100.1. CI also tests Python 3.9 and other OpenMDAO releases, where results
  can differ.
- **Tests:** the full suite collects **525 tests (456 fast, 69 slow)**. Some are
  skipped without `f404._solver` or `f404[pycycle]`. [`docs/testing.md`](docs/testing.md)
  says what CI runs and when. **Agents must not add the `full-ci` label.**

## Next work

In this order:

1. **Release v0.12.0**, the first release with Rust as the default. It is the last open
   item in Wave 4 of [ADR-0015](docs/adr/0015-rust-cycle-solver.md). Update the version and
   date in `CITATION.cff` before tagging.
2. **Nozzle PR** ([ADR-0020](docs/adr/0020-dry-nozzle-schedule-and-idle.md),
   [#8](https://github.com/Jhawk414/F404/issues/8),
   [#25](https://github.com/Jhawk414/F404/issues/25)): schedule dry A8 on PLA, let the
   off-design throat unchoke, and set a provisional 1400 R flight idle. Report the
   [#3](https://github.com/Jhawk414/F404/issues/3) corner points before and after.
3. **PLA-first PR** (ADR-0020): make PLA the default sweep axis and replace the two
   committed temperature decks with one PLA deck.
4. **Fan speed limit** ([#116](https://github.com/Jhawk414/F404/issues/116)): add the
   published limit.
5. **Recalibration**, with its own ADR. ADR-0020 gives the order: bypass duct area, burner
   efficiency at low load, then BPR, component efficiencies and duct losses at DESIGN, then
   low-speed maps and variable geometry.
6. **50,000 ft deck** ([#116](https://github.com/Jhawk414/F404/issues/116)): extend the dry
   deck with the limit and the recalibrated engine.

Not scheduled:

| Issue | Scope |
|---|---|
| [#38](https://github.com/Jhawk414/F404/issues/38) | Supersonic inlet recovery and lifting `mach_axis` |
| [#99](https://github.com/Jhawk414/F404/issues/99) | `DESIGN` Armijo retry cleanup on pyCycle |
| [#107](https://github.com/Jhawk414/F404/issues/107) | `FAR_ab` is per unit of air, but the gas table reads it as per unit of total flow |
| [#115](https://github.com/Jhawk414/F404/issues/115) | Dry transients |
| [#78](https://github.com/Jhawk414/F404/issues/78), [#79](https://github.com/Jhawk414/F404/issues/79), [#83](https://github.com/Jhawk414/F404/issues/83) | Backlog: deck viewer, cycle builder and off-design target modes. Each needs an ADR before code |

### PLA and calibration constraints

- `PlaSchedule` ([ADR-0006](docs/adr/0006-pla-definition.md)) maps GE engine-level PLA
  (31 deg flight idle, 87 deg MIL, 92.5 deg AB gate, 130 deg max AB) to `(Tt4, Tt7)`. PLA
  below 31, ground idle included, is rejected and stays rejected under ADR-0020.
- Below MIL, the real engine schedules N2 and A8. Above MIL it schedules AB fuel, with A8
  trimmed to a scheduled LPT-exit temperature (T5.6).
- Keep DESIGN and MIL as the minimum-A8 anchor. Re-check the max-AB calibration after any
  DESIGN change.
- Model BPR (0.74 at MIL, 0.92 at 2500 R) is above the published 0.34 or so. MIL TSFC (0.627)
  is optimistic against the published 0.78 to 0.81. Compare operating conditions and
  station definitions before treating a literature value as a target.
- `sls_max_ab_fn` is off in `docs/calibration/f404_targets.yml`. Its 16,000 lbf published
  rating and the model's 17,700 lbf calibration are not reconciled.
- `PlaSchedule.min_ab_Tt7 = 1900 R` stands in for a minimum wet `FAR_ab` of 0.005 to 0.006.
  The solver does not enforce that floor.
- PR #21's deck-interpolation GUI is parked until the calibration work is done.

## Data and references

Start at [`engines/f404/README.md`](https://github.com/Jhawk414/open-engine-data/blob/main/engines/f404/README.md) in [Jhawk414/open-engine-data](https://github.com/Jhawk414/open-engine-data).
Search its *Cross-Study Multi-Condition Reference Map* and *Research Selection
Guide*, then read only the relevant paper. The collection is large; delegate
PDF searches when available.

- Provenance tags matter: `[M-DIR]` measured, `[M-SPEC]` manufacturer rating,
  `[M-MOD]` GE/model-derived, `[M-PLOT]` chart reading. Published thrust is
  generally uninstalled. Do not mix test conditions or station definitions.
- Sourced A8 anchors: ~400 in² flight idle (Johnson GE model), 232–249 in² MIL
  (TM-4140/TM-4538), 420 in² max AB at 30k ft/M1.2 (TM-4140 measured). A9/A8
  is 1.24–1.49 (TM-4538). The old “215 in² at IRP” has no verified source.
- MCAS Iwakuni 2017 telemetry, merged in PR #44, anchors ground idle at PLA
  18.1°, N1 4089 rpm, N2 10933 rpm, PS3 36.2 psia, A8 75.7% open. T5 444°C
  has an unverified station label. Relevant to #25 and dry #8; see the report
  indexed in the performance-data README for provenance and uncertainties.
- [`docs/references/README.md`](docs/references/README.md) holds general
  aerothermal methods separately from F404 validation data. Kumar (1980) is
  the augmentor-loss source; `[M-THY]` denotes analytic results.

## Standing gotchas

**Environment and process**

- Do not use `golden` or `goldens` in commit messages, docstrings, or PR
  descriptions: the current decks have not been formally calibrated against the
  full published F404 data. Prefer "existing deck", "uncalibrated deck", or
  "baseline values".
- `gh` defaults to upstream `OpenMDAO/pyCycle` in this checkout. Always pass
  `--repo Jhawk414/F404`. Older issue bodies use `src/F404_pycycle/` and stale
  convergence counts; use current code and decks.
- Re-run `uv sync --locked --extra all` after pulling dependency changes.
  Use `uv lock --upgrade` when intentionally updating the locked versions.
  Before upgrading a non-editable F404 0.9.0 or older, run `pip uninstall f404`:
  it owns `pycycle/` files that the upgrade would delete from `om-pycycle`.
- `design()` and `sweep()` are quiet by default; the CLI passes
  `verbose=True`. Exercise printing paths when changing them. `printer.py` passes `file` because pyCycle helpers bind
  stdout at import, otherwise defeating `capsys`.
- Keep the machine awake with `caffeinate -i` for pyCycle sweeps (Rust takes under a
  second). The last dry sweep took 11.4 minutes and the wet one 18.3. Run the modes in
  separate processes. OS thread count alone does not measure useful solver parallelism. Do
  not change thread caps without measuring.
- Name the solver in any test or benchmark that needs pyCycle. An omitted one compares
  Rust with itself.
- `run.yml` writes to `decks/`, so it cannot overwrite the pyCycle decks in `deck/` that the
  parity benchmark reads. A run file with no `solver` key runs on Rust and prints a notice,
  because pyCycle solved v0.11.0 snapshots and they have no key.
- After a change to `solver/Cargo.lock`, run `python solver/third_party_licenses.py`. CI
  fails if the licence file is stale.
- After a change to the bundled gas table, rerun `benchmarks/export_pycycle_data.py` for any
  `F404_DATA_DIR` directory.
- [`proofs/`](proofs/README.md) proves selected solver formulas over the real numbers. The
  proofs do not cover the code, rounding, convergence or the real engine. If you change a
  formula named in a `proofs/` comment, change its Lean copy too.

**Model and solver**

- One `OD` point: `engine.prob.model.od_pt`. Removed names include `OD_dry`,
  `OD_wet`, `od_pts`, `frozen_pts`, `a8_ctrl`, `_OD_WET_BOUNDS`, `_OD_BOUNDS`,
  `build_problem` and `run_mode_sweep`.
- `SweepRunner` seeds its last-good state from the problem it receives
  (normally SLS max AB). `sweep()` and `run_point()` pass `start=` (static,
  0 ft, dTs 0, the mode's top power), so a first point away from home is
  bridged; the default grids start at home and get no bridge. Traversal order
  still matters inside a sweep.
- `restore_anchor()` resets the OD output vector, so `--mode both` equals the
  single-mode decks ([#59](https://github.com/Jhawk414/F404/issues/59)). This
  relies on `om-pycycle` 4.4.1+; older `PsResid` kept a guess outside the vectors.
- Treat an `Engine` as immutable: change the design through `design()`.
  Setting a design value on `engine.prob` leaves `inputs` and `anchor` stale.
- `HPX` defaults to 0, its lower bound, so its normalized elasticity is `NaN`;
  read `dydx`. Give it a `ParameterSpec.scale` (about 250) in `calibrate()`.
- Dry SLS near Tt4 3000 R stops with an OD residual just under Newton's 1e-5
  `atol`, which puts up to 3e-3 relative error in analytic totals there.
- SLS mil sits on six map grid lines, where each derivative has two sides.
  `studio.TableKnotWarning` marks it on Rust. Do not pin a side in a test.
- `docs/calibration/f404_targets.yml` reaches the same objective (513.634) on both
  solvers. Rust ends on `ftol` and pyCycle on `stalled`. A8 is fixed, so the
  1500 R idle point is near the lowest power either can solve, and trial steps
  can lose it (`#8`/`#25`).
- `run_point()` reaches a point by a different path than the deck or
  `f404 verify`, so it agrees with them only to the solver-path floor
  (about 3e-6, above verify's 1e-6). Compare it to the deck at about 1e-5, and
  take any `run_point()`-based reference from `run_point()` itself.
- Sweeps leave OD Newton capped at 20. Before raising that cap after a model
  change, re-measure iteration histories and consider ADR-0003's stall
  detection alternative. Known failed bridges roll back to the last good state.
- The two wet points lost on the pre-#37 throttle grid were replayed at caps
  20 and 50: one stalled at residual 1.76e7; the other started with NaN.
  They are warm-start/convergence problems, not slow convergers.
- In the committed decks every failure is at cold conditions (dTs of
  -20 R or colder, Mach 0.4 or below): dry MIL fails at 17 conditions, and wet
  fails at 17 conditions at every Tt7. All dry part-power points converge.
- At `fn_target = 3,500 lbf`, `sweep(..., pla=[87, 59, 31])` and
  `run_point(..., mode='dry', throttle=2500)` reach `20,000 ft / M0.6 / idle`
  (`W = 22.67 lbm/s`), whereas a direct single-point `run_point(..., pla=31)`
  still fails on its 5-step bridge from SLS max AB (`pla=130`).
- Use `_scalar()` for OpenMDAO length-1 arrays. Bare `float(array)` can be
  caught by broad failure guards and silently mark every point unconverged.
  Keep NumPy's scalar-deprecation-as-error filter scoped to `f404.*`; unscoped
  it also fails pyCycle. `ruff NPY201` does not catch this conversion.

**CLI, decks, and tests**

- Detailed usage belongs in `docs/guide/cli.md`; the README keeps a short quickstart.
  The guide mirrors read-only to the GitHub wiki; edit the repo copy.
- Negative-start ranges are joined to their flags before argparse, including
  abbreviations. Add any new range flag to `_RANGE_FLAGS` in `cli.py`.
- Validation and bound-infeasible `DESIGN` solves (`InfeasibleDesignError`,
  `MaxTt7TooLowError`) exit 2; unbound `DESIGN` convergence failures
  (`DesignConvergenceError`) and off-design non-converging solves exit 1.
  There is no CLI wet-throttle floor beyond positivity: the physical floor is
  the solved augmentor inlet temperature, and a missed target is a failed row.
- Decks are full float64 CSVs: `INPUT_COLUMNS` + `DECK_COLUMNS` + `failure`,
  one row per request. Failed outputs are blank. Filter `deck.converged()`
  (or `deck.to_dataframe()` with `f404[pandas]`, ADR-0009).
  `f404 compare --changed-only` is the normal numeric regression proof;
  SHA-256 equality also proves identical row order/failures/formatting.
- Decks older than 18 Oct were rounded; regenerate for precision comparisons.
  GitHub's raw-text display of current ~650 KB CSVs is its size limit.
- Tests are `tests/<module>_test.py`. Connection assertions match path prefix
  and suffix because promoted OpenMDAO paths can change internally.
- Known unrelated gap: a CSV without the required deck command/temperature
  columns can still produce a bare `KeyError` in `f404 compare`. It remains
  outside this run-config change; deck-boundary validation belongs separately.
