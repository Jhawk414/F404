# F404 handoff — 06 Dec 2026

Current state and next work only. Earlier session history is in
`git log --follow -- AGENTS/`; architecture decisions are in `docs/adr/`.

## Current model and verification

- One engine, sized at sea-level-static dry MIL: DESIGN Mach 0.001, thrust
  11,000 lbf, Tt4 3100 R. One `OD` point handles dry and wet operation.
- Max AB is Tt7 **3607.68 R**, calibrated to 17,700 lbf. Afterburner loss is
  Kumar flameholder drag plus Rayleigh heat-addition loss: 2.1% cold, 6.6% at
  SLS max AB. DESIGN includes the cold loss.
- Dry A8 is the DESIGN throat. Wet A8 uses explicit choked-flow continuity,
  holding the gas generator near its dry state. Dry PLA/A8 scheduling is open.
- Default grids: 6 Mach levels, 3 altitudes, 11 temperature offsets, 4 power
  levels: **792 points per mode**. Dry **643/792**, wet **663/792** converge.
  [`docs/status.md`](../docs/status.md) holds the per-Mach counts; decks are committed under `deck/`.
- Current local reference environment: Python 3.9.6, OpenMDAO 3.39.0,
  NumPy 2.0.2. CI also tests newer OpenMDAO releases; results can differ.
- The full local suite collects **367 tests (343 fast, 24 slow)**, covering
  sizing baselines, convergence regressions, PLA scheduling, CLI behavior, deck
  nomenclature, and validation. Fast PR CI runs serially and excludes tests
  marked `slow`; the full matrix runs in parallel (`pytest-xdist`,
  `-n auto --dist worksteal`, slow tests collected first, `--durations=25`,
  coverage on `ubuntu-latest` py3.12 only) on `main`, manual dispatch, or the
  user-applied `full-ci` label. **Agents must not add `full-ci`.**

Architecture records:

- [ADR-0001](../docs/adr/0001-single-engine-sizing.md): one engine sized dry;
  its old two-OD topology is superseded by ADR-0002.
- [ADR-0002](../docs/adr/0002-single-od-topology.md): single OD, Kumar loss,
  explicit wet A8 law.
- [ADR-0003](../docs/adr/0003-fail-fast-sweep.md): 20-iteration sweep cap and
  rollback of unsuccessful bridges. Model/cold-solve default remains 50.
- [ADR-0004](../docs/adr/0004-verify-install-check.md): `f404 verify`, 1e-6
  relative tolerance on a fixed solve path.
- [ADR-0005](../docs/adr/0005-public-python-api.md): the public Python API.
- [ADR-0006](../docs/adr/0006-pla-definition.md): GE engine-level PLA
  definition, provisional `PlaSchedule`, and unified PLA sweep axis.
- [ADR-0007](../docs/adr/0007-single-source-bounds-and-design-feasibility.md):
  single-source balance bounds, `InfeasibleDesignError` /
  `DesignConvergenceError`, and thrust-scaled airflow initial guesses.
- [ADR-0008](../docs/adr/0008-package-identity-and-pycycle-vendoring.md):
  `f404` package identity, PEP 621 `pyproject.toml` + `setuptools-scm`
  (`v*` tags), and keeping vendored `pycycle/` until upstream releases
  `OpenMDAO/pyCycle#117`.

## Latest work

- **Packaging migration (`v0.5.1` pending merge)** closes
  [#80](https://github.com/Jhawk414/F404/issues/80) (design:
  [ADR-0008](../docs/adr/0008-package-identity-and-pycycle-vendoring.md)).
  Migrated distribution metadata from `setup.py` (`om-pycycle`) to PEP 621
  `pyproject.toml` under `name = "f404"` with `setuptools-scm` reading
  `v[0-9]*` tags (plus `.git_archival.txt` for tagged archives), pruned
  non-package repo assets via `MANIFEST.in` and `include-package-data = false`,
  exposed `f404.__version__`, deleted `setup.py`, and added `fetch-depth: 0`
  to CI checkouts. Keeps vendoring `pycycle/` at repo root until upstream
  `om-pycycle` publishes a PyPI release `> 4.4.0` with `#117`.
- [PR #76](https://github.com/Jhawk414/F404/pull/76) (`v0.5.0`) closes
  [#57](https://github.com/Jhawk414/F404/issues/57) (design:
  [ADR-0007](../docs/adr/0007-single-source-bounds-and-design-feasibility.md)).
  Unified DESIGN and OD `BalanceComp` bounds into `DESIGN_BALANCE_BOUNDS` and
  `OD_BALANCE_BOUNDS` in `engine_model.py` (deleting `sweep_utils._OD_BOUNDS`
  and its drift test), shared `_scalar()` and `saturated_balances()`, scaled
  DESIGN/OD `balance.W` initial guesses against `_W_GUESS_REF_FN = 11000` lbf
  (interior-clamped for DESIGN, hard-bound clamped for OD so raising the OD
  ceiling in `#38` does not push small-engine seeds up; keeping default
  `f404 verify` at `0.0` relative difference), and exported
  `InfeasibleDesignError` (with `MaxTt7TooLowError` subclassing it, OD-matched
  `1%` margin on converged DESIGN `W`, `1e-6` wall-clipping on non-`W` DESIGN
  balances, and residual-gated `DESIGN_BALANCE_BOUNDS` thrust range on closed
  `W`-only saturation) and `DesignConvergenceError(om.AnalysisError)` (for
  retryable unbound DESIGN convergence failures). Wider non-F404 cycle bounds
  and thrust-scaled OD `W` bounds are tracked in
  [#77](https://github.com/Jhawk414/F404/issues/77).
- [PR #75](https://github.com/Jhawk414/F404/pull/75) closes
  [#72](https://github.com/Jhawk414/F404/issues/72). Pruned, shrunk, and
  consolidated the slowest tests across `sweep_full_envelope_test.py`,
  `cli_test.py`, `sweep_utils_test.py`, `problems_test.py`, and `conftest.py`,
  cutting local `-n 4` summed CPU time from ~202 s to ~52 s (serial ~3 min to
  ~51 s) and `full-ci` test wall time by ~60–80% while keeping 98% line
  coverage and every baseline and convergence guard.
- [PR #74](https://github.com/Jhawk414/F404/pull/74) fixes
  [#69](https://github.com/Jhawk414/F404/issues/69). Quoted ranges keep their
  exact upper endpoint so a PLA below the afterburner gate stays dry.
- [PR #71](https://github.com/Jhawk414/F404/pull/71) added `pytest-xdist`
  (`>=3.2.1`) to test extras and parallelized the full CI job (`-n auto --dist
  worksteal`), sorting `slow` tests first, isolating each worker's
  `OPENMDAO_WORKDIR` (`gwN`), printing `--durations=25`, limiting coverage to
  `ubuntu-latest` py3.12, and moving `tests/printer_test.py` to an unsolved
  problem (dropping its `slow` marker). Follow-up test pruning is tracked in
  [#72](https://github.com/Jhawk414/F404/issues/72).
- [PR #68](https://github.com/Jhawk414/F404/pull/68) (`v0.4.1`) added
  [`deck/nomenclature.md`](../deck/nomenclature.md) with a drift guard against
  `sweep_utils` columns.

## Earlier work: PLA follow-up (#64, #65) and PLA definition (#30)

[PR #67](https://github.com/Jhawk414/F404/pull/67) closes
[#64](https://github.com/Jhawk414/F404/issues/64) and
[#65](https://github.com/Jhawk414/F404/issues/65), following
[PR #63](https://github.com/Jhawk414/F404/pull/63)
([#30](https://github.com/Jhawk414/F404/issues/30); design:
[ADR-0006](../docs/adr/0006-pla-definition.md)); #64 and #65 tightened
`PlaSchedule.resolve()` validation, preserved exact range-start precision
in `expand_range()`, documented `compare_decks` exact `PLA` key matching, and
cleaned up the PLA validation tests.

- `PlaSchedule` (`config.py`, exported from `f404`) is a frozen `StrictModel`
  sibling to `DesignInputs` (ADR-0005). Standardized on GE engine-level PLA
  (`31°` flight idle → `87°` MIL → `92.5°` AB light-off gate → `130°` max AB;
  Ennix `TM-4538`'s `35°`/`102°` is the F-18 cockpit convention).
- Provisional defaults anchored by two spikes: `idle_Tt4 = 2500 R` (SLS dry
  fails below `2400 R` as BPR clips `1.0`) and `min_ab_Tt7 = 1900 R`
  (`FAR_ab ≈ 0.006`, 16/16 converged across hot/fast corners). Angles below
  `31°` (including `18.1°` ground idle) are intentionally rejected until #25/#8
  calibrate idle with dry A8 opening.
- `design(inputs, *, schedules=PlaSchedule())` attaches `schedules` to `Engine`.
  `run_point(..., pla=...)`, `sweep(..., pla=...)`, and `f404 sweep --pla` run
  one descending pass from `Engine.home('pla')` (`130°` SLS max AB), writing
  `cycle_deck_pla.csv` + `run_pla.resolved.yml` with `PLA_INPUT_COLUMNS`.
  `pla` is mutually exclusive with `throttle` and `mode`. Existing `--throttle`
  decks, `f404 verify`, and sizing baselines are unchanged.

## Earlier work: history-free OD calls (#59)

[PR #62](https://github.com/Jhawk414/F404/pull/62) closes
[#59](https://github.com/Jhawk414/F404/issues/59). The state that leaked from a
dry sweep into a later wet one was pyCycle's `PsResid._ps_guess_cache` (18 in
OD), not solver objects. `restore_anchor()` now resets it, so `run_point()` and
`sweep()` are bit-for-bit independent of earlier calls, which #46's
`workers=1`/`workers=4` parity and #48 rely on. Single-mode decks are unchanged.
The same cache bug was reported upstream in
[`OpenMDAO/pyCycle#125`](https://github.com/OpenMDAO/pyCycle/issues/125), with
a fix in
[`OpenMDAO/pyCycle#126`](https://github.com/OpenMDAO/pyCycle/pull/126) (ready for
review).

## Earlier work: public Python API (#47, #17)

[PR #58](https://github.com/Jhawk414/F404/pull/58) closes
[#47](https://github.com/Jhawk414/F404/issues/47) and
[#17](https://github.com/Jhawk414/F404/issues/17) (narrowed to Pydantic at
user-input boundaries). Design: [ADR-0005](../docs/adr/0005-public-python-api.md);
usage: [`docs/guide/python.md`](../docs/guide/python.md).

- `from f404 import DesignInputs, Engine, design, run_point, sweep`.
  `DesignInputs` (`config.py`) is a frozen, strict model of every sizing
  input, with field names following model paths, and is the only home of
  the defaults (`mp_cycle.py` reads them). `problems.DESIGN_INPUT_PATHS` maps
  each field to its path, for `compute_totals(wrt=...)` and the studio.
- `design()` replaced `build_problem()` and returns `Engine(prob, inputs,
  anchor, ps_guesses)`; construct it only through `design()`. `run_point()`/`sweep()` restore the SLS max-AB anchor before every
  call, then bridge from home with the existing 5-step bridge
  (`SweepRunner.run_sweep(start=...)`). A spike found it reaches all 81
  in-envelope deck points tried, within about 3.6e-6 of the deck.
- The CLI routes through these. `run.yml` may carry an optional `design:`
  block; resolved snapshots now record the full design inputs.
- `_validate_design_targets()` is gone: `DesignInputs` owns validation. Bounds
  and DESIGN feasibility diagnostics moved to
  [#57](https://github.com/Jhawk414/F404/issues/57).
- Existing decks, sizing baselines, and `f404 verify` are unchanged (verify:
  max relative difference 0.0; deck SHA-256 proof in the PR).

## Earlier work: `f404 verify` and YAML runs

- `f404 verify [--json]` ([#53](https://github.com/Jhawk414/F404/issues/53),
  [ADR-0004](../docs/adr/0004-verify-install-check.md)) solves DESIGN, SLS dry
  mil and SLS max AB and makes 21 checks against `verify_reference.json` at
  relative 1e-6, in about 3 s; the fast PR job runs it. It reads dry mil
  through `problems._solve(on_mil=...)`. A PR that deliberately moves results
  regenerates the reference from `f404 verify --json` and says why.
- `f404 run.yml` and `--example-yaml` ([PR #45](https://github.com/Jhawk414/F404/pull/45))
  validate sweep axes with the same rules as CLI flags; the schema, axis order
  and snapshot rules are in the [CLI guide](../docs/guide/cli.md#yaml-run-configuration).
  Deck writing and comparison keep plain validation rather than Pydantic.

## Next work

**#46 phases 1–3 → #48 → #60 + #35 → #8 + #25, measuring #3.**
[#38](https://github.com/Jhawk414/F404/issues/38) is ready to update
`OD_BALANCE_BOUNDS['W']` in `engine_model.py` and is otherwise independent.

- **#46 phases 1–3:** uses Tt4/Tt7 `throttle` (and provisional `pla`), so it
  does not wait for calibration; `#57` is landed (`InfeasibleDesignError` +
  `.saturated` + scaled `W` guesses ready for Phase 1). Settle the six gaps
  from the 29 Nov comment before Phase 1.
- **#48 → #60 + #35 → #8 + #25:** build and verify the fitter first (`#48`),
  then land the two physics changes (`#60` HPX shaft balance, `#35` combustion
  efficiency) before running the `#8 + #25` fits so the uncalibrated decks move
  once before the first baseline fit and `HPX` has a nonzero Jacobian.

| Issue | Remaining scope |
|---|---|
| [#46](https://github.com/Jhawk414/F404/issues/46) | `f404.studio` on the public API: design sweeps, design→OD bridging (uses Tt4/Tt7 `throttle` and provisional `pla`, so it does not wait for calibration), analytic sensitivities. Resolve the six 29 Nov comment gaps during planning (worker parity + `DESIGN` `PsResid` caches, `DESIGN` extractor + input-column prefix, PLA support, `compute_totals()` traps, BLAS thread caps + `spawn` picklability, opt-in failure diagnostics) |
| [#48](https://github.com/Jhawk414/F404/issues/48) | Gradient-assisted least-squares calibration to a targets file; studio sub-issue, tested without moving existing decks |
| [#60](https://github.com/Jhawk414/F404/issues/60) | Shaft balances ignore `hp_shaft.HPX`. Fixing it applies the 250 hp extraction, moves the existing decks and baselines, and should land before the baseline `#8`/`#25` fit so `HPX` is active in the Jacobian; re-add `HPX` to `DesignInputs` then |
| [#35](https://github.com/Jhawk414/F404/issues/35) | Combustion efficiency in both burners; land before wet calibration and recalibrate max AB afterward |
| [#8](https://github.com/Jhawk414/F404/issues/8) + [#25](https://github.com/Jhawk414/F404/issues/25) | Dry A8 scheduling and idle/part-power calibration, together, run with #48 after #60 + #35 |
| [#3](https://github.com/Jhawk414/F404/issues/3) | Cold/high-Mach convergence; capture baseline before model changes and measure alongside calibration |
| [#38](https://github.com/Jhawk414/F404/issues/38) | Supersonic inlet recovery and OD airflow ceiling (`OD_BALANCE_BOUNDS['W']` in `engine_model.py`; independent) |
| [#77](https://github.com/Jhawk414/F404/issues/77) | Wider non-F404 DESIGN cycle bounds and thrust-scaled/configurable OD `W` floor/ceiling (for `#46` generic sizing) |

### PLA and calibration constraints

- Provisional PLA (`PlaSchedule`, ADR-0006) maps GE engine-level PLA
  (`31°` flight idle, `87°` MIL, `92.5°` AB gate, `130°` max AB) to `(Tt4, Tt7)`
  and preserves temperature-based `--throttle`. Ground idle (`18.1°`) is
  intentionally rejected until #25/#8 calibrate idle.
- Below MIL, the real engine schedules N2 and A8. Above MIL it schedules AB
  fuel, with A8 trimmed to a scheduled LPT-exit temperature (T5.6).
- Tune dry A8 and idle together. Opening A8 at fixed Tt4 raises BPR, already
  near its 1.0 bound at part power; the real engine commands N2 below MIL.
- Keep DESIGN/MIL as the minimum-A8 anchor. Prefer an explicit dry schedule
  multiplying `a8_sched.A8_dsn`, with no new Newton state; the wet factor then
  scales it continuously. Re-check max-AB calibration after any DESIGN change.
- Define idle from observed thrust or N2, rather than a Tt4 floor. Model BPR
  (~0.75 MIL, ~0.95 at 2500 R) is above published ~0.34; MIL TSFC ~0.621 is
  optimistic against published ~0.78–0.81. Compare operating conditions and
  station definitions before treating a literature value as a target.
- A minimum wet FAR_ab around 0.005–0.006 is reflected provisionally in
  `PlaSchedule.min_ab_Tt7 = 1900 R`, not enforced as a hard solver floor.
- PR #21's deck-interpolation GUI is deliberately parked pending PLA/calibration.
  Do not review/rebase it as part of the above tasks.

## Data and references

Start at [`docs/unclassified_perf_data/README.md`](../docs/unclassified_perf_data/README.md).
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
- [`docs/references/README.md`](../docs/references/README.md) holds general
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
- Re-run `pip install -e ".[all]"` after pulling package/dependency changes
  (existing checkouts upgrading past `#80` must run `pip uninstall om-pycycle`
  once first). A stale non-editable pyCycle install once shadowed the
  checkout; use a dedicated virtual environment if upstream `om-pycycle` is
  used elsewhere, since installing/uninstalling `om-pycycle` in the same venv
  overwrites/deletes the shared `pycycle/` files on disk.
- `design()` and `sweep()` are quiet by default; the CLI passes
  `verbose=True`. Exercise printing paths when changing them. `printer.py` passes `file` because pyCycle helpers bind
  stdout at import, otherwise defeating `capsys`.
- Keep the machine awake with `caffeinate -i` for sweeps. Each mode takes
  roughly 30–35 minutes in the reference environment; run modes in separate
  processes for parallel proof. OS thread count alone does not measure useful
  solver parallelism. Do not change thread caps without measuring.

**Model and solver**

- One `OD` point: `engine.prob.model.od_pt`. Removed names include `OD_dry`,
  `OD_wet`, `od_pts`, `frozen_pts`, `a8_ctrl`, `_OD_WET_BOUNDS`, `_OD_BOUNDS`,
  `build_problem` and `run_mode_sweep`.
- `SweepRunner` seeds its last-good state from the problem it receives
  (normally SLS max AB). `sweep()` and `run_point()` pass `start=` (static,
  0 ft, dTs 0, the mode's top power), so a first point away from home is
  bridged; the default grids start at home and get no bridge. Traversal order
  still matters inside a sweep.
- pyCycle's `PsResid` keeps its last Ps guess in `_ps_guess_cache`, a Python
  attribute outside the model's vectors. `Engine.ps_guesses` records the OD
  caches at the anchor and `restore_anchor()` resets them, so `--mode both`
  equals the single-mode decks ([#59](https://github.com/Jhawk414/F404/issues/59)).
  Any new snapshot/restore of OD state (studio warm starts, bridges) must
  carry these caches too, or results depend on call history.
- Treat an `Engine` as immutable: change the design through `design()`.
  Setting a design value on `engine.prob` leaves `inputs` and `anchor` stale.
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
- Dry low-power failures grow with Mach as BPR reaches 1.0. Wet cold-corner
  failures mostly follow dry MIL failures. One cold M0.95 point reaches the
  200 lbm/s OD airflow ceiling (#38).
- Use `_scalar()` for OpenMDAO length-1 arrays. Bare `float(array)` can be
  caught by broad failure guards and silently mark every point unconverged.
  Keep NumPy's scalar-deprecation-as-error filter scoped to `f404.*`; unscoped
  it also fails vendored pyCycle. `ruff NPY201` does not catch this conversion.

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
  one row per request. Failed outputs are blank. Filter `df[df.converged]`.
  `f404 compare --changed-only` is the normal numeric regression proof;
  SHA-256 equality also proves identical row order/failures/formatting.
- Decks older than 18 Oct were rounded; regenerate for precision comparisons.
  GitHub's raw-text display of current ~650 KB CSVs is its size limit.
- Tests are `tests/<module>_test.py`. Connection assertions match path prefix
  and suffix because promoted OpenMDAO paths can change internally.
- Known unrelated gap: a CSV without the required deck command/temperature
  columns can still produce a bare `KeyError` in `f404 compare`. It remains
  outside this run-config change; deck-boundary validation belongs separately.
