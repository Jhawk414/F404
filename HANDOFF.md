# F404 handoff - 26 Dec 2026

Current state and next work only. Earlier session history is in
`git log --follow -- HANDOFF.md` and `git log --follow -- AGENTS/`; architecture decisions are in `docs/adr/`.

## Current model and verification

- One engine, sized at sea-level-static dry MIL: DESIGN Mach 0.001, thrust
  11,000 lbf, Tt4 3100 R. One `OD` point handles dry and wet operation.
- Max AB is Tt7 **3584.20 R**, calibrated to 17,700 lbf on the `om-pycycle`
  4.4.1 table with combustion efficiency
  ([ADR-0014](docs/adr/0014-combustion-efficiency.md)); on the bundled finer gas
  table ([ADR-0018](docs/adr/0018-finer-gas-table.md)) it gives **17,691.33 lbf**.
  Afterburner loss is Kumar flameholder drag plus Rayleigh heat-addition loss:
  2.1% cold, 6.6% at SLS max AB. DESIGN includes the cold loss.
- Dry A8 is the DESIGN throat. Wet A8 uses explicit choked-flow continuity,
  holding the gas generator near its dry state. Dry PLA/A8 scheduling is open.
- Default grids: 6 Mach levels, 3 altitudes, 11 temperature offsets, 4 power
  levels: **792 points per mode**. The committed decks are from pyCycle and converge
  **775/792** dry and **724/792** wet.
  [`docs/status.md`](docs/status.md) holds the per-Mach counts; decks are committed under `deck/`.
- Current local reference environment: Python 3.12.14, OpenMDAO 3.45.2,
  NumPy 2.5.5, `om-pycycle` 4.4.1. CI also tests Python 3.9 and other OpenMDAO
  releases; results can differ.
- The full local suite collects **525 tests (456 fast, 69 slow)**, some skipped unless `f404._solver` is built or without `f404[pycycle]`, covering
  sizing baselines, convergence regressions, PLA scheduling, CLI behavior, deck
  nomenclature, `Deck` immutability/CSV round-trips, multi-topology `CycleSpec`
  proofs, `f404.studio` studies/sensitivities/calibration, and validation. Fast PR CI runs serially and excludes tests
  marked `slow`; the full matrix runs in parallel (`pytest-xdist`,
  `-n auto --dist worksteal`, slow tests collected first, `--durations=25`,
  coverage on `ubuntu-latest` py3.12 only,
  traced with `COVERAGE_CORE=sysmon`) on `main`, manual dispatch, or the
  user-applied `full-ci` label. Markdown and `docs/` changes run no CI, except
  `deck/nomenclature.md` and `docs/calibration/`. **Agents must not add `full-ci`.**

Architecture records:

- [ADR-0001](docs/adr/0001-single-engine-sizing.md): one engine sized dry;
  its old two-OD topology is superseded by ADR-0002.
- [ADR-0002](docs/adr/0002-single-od-topology.md): single OD, Kumar loss,
  explicit wet A8 law.
- [ADR-0003](docs/adr/0003-fail-fast-sweep.md): 20-iteration sweep cap and
  rollback of unsuccessful bridges. Model/cold-solve default remains 50.
- [ADR-0004](docs/adr/0004-verify-install-check.md): `f404 verify`, 1e-6
  relative tolerance on a fixed solve path.
- [ADR-0005](docs/adr/0005-public-python-api.md): the public Python API.
- [ADR-0006](docs/adr/0006-pla-definition.md): GE engine-level PLA
  definition, provisional `PlaSchedule`, and unified PLA sweep axis.
- [ADR-0007](docs/adr/0007-single-source-bounds-and-design-feasibility.md):
  single-source balance bounds, `InfeasibleDesignError` /
  `DesignConvergenceError`, and thrust-scaled airflow initial guesses.
- [ADR-0008](docs/adr/0008-package-identity-and-pycycle-vendoring.md):
  `f404` package identity, PEP 621 `pyproject.toml` + `setuptools-scm`
  (`v*` tags), and `om-pycycle>=4.4.1` from PyPI in place of the vendored copy.
- [ADR-0009](docs/adr/0009-deck-container-and-optional-pandas.md):
  immutable columnar `Deck` container (`stdlib csv` + `numpy`) replacing
  required `pandas` (`f404[pandas]` optional extra).
- [ADR-0010](docs/adr/0010-multi-topology-cycle-spec.md):
  thin Python `CycleSpec` protocol, frozen `ODCommand` dataclass,
  `CORE_DECK_COLUMNS`, and `F404_CYCLE` default decoupling `Engine`,
  `design()`, `SweepRunner`, `sweep()`, `run_point()`, and `compare_decks()`
  from `MPMixedFlowTurbofan`.
- [ADR-0011](docs/adr/0011-f404-studio.md):
  `src/f404/studio/` package (`ProblemSession`, `DesignStudy`, `jacobian()`,
  `sensitivities()`, lazy `matplotlib` plotting), resolving all six `#46`
  gaps and preparing reusable infrastructure for calibration (`#48`).
- [ADR-0012](docs/adr/0012-calibration-fitter.md):
  `src/f404/studio/calibration.py` gradient-assisted weighted least-squares
  fitter (bounded LM on `ProblemSession`, strict provenance YAML
  targets schema, shared per-point Jacobian with unit conversion, and full SVD
  identifiability report).
- [ADR-0013](docs/adr/0013-hp-power-extraction.md): `DesignInputs.HPX`, one
  value at DESIGN and every OD point, defaulting to 0 hp.
- [ADR-0014](docs/adr/0014-combustion-efficiency.md): Kurzke & Halliwell (2018)
  combustion efficiency in both burners via `CombustionEfficiency` and
  `EfficientCombustor` (burned-fraction composition, `TABULAR`-only, PR #128
  `eff` input; `LHV` omitted), `eta_burner`/`eta_ab` deck columns (blank dry),
  and `ODCommand.positive_checks` `eff_range` guard.
- [ADR-0015](docs/adr/0015-rust-cycle-solver.md): five-wave plan to replace
  pyCycle/OpenMDAO as default with a pure-Rust core (`cycle-core`) and PyO3
  Python tracing API (`cycle-py`, `abi3-py39`). Wave 1b adds `solver/`,
  `benchmarks/simple_turbojet/`, and cross-platform CI (`solver_ci.yml`).
- [ADR-0016](docs/adr/0016-solver-backend-contract.md): `Accepted` solver
  backend contract (`SolverBackend` protocol, `PyCycleBackend`, `RustBackend`,
  lazy `cycle_solver` import, explicit missing-wheel/version/table errors,
  and `v0.11.0` parity gates).
- [ADR-0017](docs/adr/0017-rust-studio-gradients.md): `Accepted` design for
  gradients, `f404.studio` and calibration on Rust: `evaluate_point()`,
  `TableKnotWarning`, portable `derived` functions, the studio-only `Ps3`
  output, and the `at_bound` error code.
- [ADR-0018](docs/adr/0018-finer-gas-table.md): `Accepted` finer CEA gas table
  (`src/f404/air_jeta_f404.npz`, `16 x 100 x 125`, cropped from
  `OpenMDAO/pyCycle#135`), shared by pyCycle and Rust (`air_jeta_f404.gtgas`),
  with a pyCycle post-solve `P`/`T` range check (`OffTableError` / `table_range`).
- [ADR-0019](docs/adr/0019-rust-solver-packaging.md): one `cp39-abi3` wheel per
  platform with the Rust solver inside as `f404._solver`. All three PRs are done:
  optional pyCycle imports, wheel and tables, and Rust as the default.
- [ADR-0020](docs/adr/0020-dry-nozzle-schedule-and-idle.md): dry A8 opening
  scheduled on PLA, an unchoked off-design throat, a provisional 1400 R flight
  idle, and PLA as the default sweep axis. Not implemented yet; two PRs follow
  v0.12.0, then a recalibration ADR.

## Latest work

- **Rust is the default solver** (ADR-0019 PR 3): `design()`, the studio, the CLI
  and YAML runs use `solver='rust'`. OpenMDAO and `om-pycycle` moved to
  `f404[pycycle]`, which `Engine.prob`, raw OpenMDAO paths and custom `CycleSpec`
  cycles need. Neither solver falls back to the other. A run file with no `solver`
  key runs on Rust and prints a notice, because v0.11.0 snapshots have no key and
  pyCycle solved them. `run.yml` writes to `decks/`, so it cannot overwrite the
  pyCycle decks in `deck/` that the parity benchmark reads. Name the solver in any
  test or benchmark that needs pyCycle: an omitted one now compares Rust with itself.
  The gate results are in ADR-0019 section 8. The full `studio_benchmark.py` fails its last
  objective check by a `1.27e-06` gap against a `1e-6` limit, on `main` too, because of
  pyCycle's stopping tolerance. Decide how that check should score the two fits, then
  release v0.12.0.

- **Rust solver and tables in the f404 wheel** (ADR-0019 PR 2): `setuptools-rust`
  builds `solver/` into `f404._solver`, so `uv sync` needs Rust 1.100.1
  (`uv sync --no-install-project --extra all` skips it). The gas table is built in
  memory from `air_jeta_f404.npz` with `GasTable.from_arrays`, and
  `atm_us1976.json` and `f404_maps.json` are committed in `src/f404/`. After a
  change to `solver/Cargo.lock`, run `python solver/third_party_licenses.py`; CI
  fails if the file is stale.

- **Finer CEA gas table** (`#106`, [ADR-0018](docs/adr/0018-finer-gas-table.md)):
  Bundled `src/f404/air_jeta_f404.npz` (`7.47 MB`, `16 x 100 x 125`, cropped
  from `OpenMDAO/pyCycle#135` commit `45947075e6dc`, Apache 2.0 attribution in
  `NOTICE.txt`) and wired it through `thermo_data` in `engine_model.py`.
  `benchmarks/export_pycycle_data.py` exports `air_jeta_f404.gtgas` for
  `RustBackend` (`DEFAULT_GAS_TABLE_NAME = "air_jeta_f404.gtgas"`) while
  keeping `air_jeta_full.gtgas` for `simple_turbojet` and `n3_turbofan`. Added
  an F404-scoped post-solve `P`/`T` range guard on `PyCycleBackend`
  (`OffTableError` at `DESIGN`, `table_range` at `OD`). Regenerated
  `verify_reference.json`, both pyCycle decks (`775/792` dry, +3; `724/792`
  wet, +16; Rust unchanged at `790/792` dry and `784/792` wet), `docs/status.md`,
  `parity_summary.md`, and `studio_summary.md`. DESIGN `BPR` moved `0.7534` to
  `0.7426`, `TSFC` `0.6244` to `0.6267`, and SLS max-AB `Fn` `17,700` to
  `17,691.33 lbf` at unchanged `MAX_Tt7 = 3584.20 R`. Existing `F404_DATA_DIR`
  directories must rerun `benchmarks/export_pycycle_data.py`.

- **Lean proofs** ([`proofs/`](proofs/README.md)): Lean 4 proofs, over the real
  numbers, of the gas-table inversion and interpolation error, dual-number derivatives, converged-solve
  totals and the bounded fit step. They do not cover rounding, convergence or the
  code itself: if you change a formula named in a `proofs/` comment, change its
  Lean copy too. Nobody needs Lean to use or develop `f404`. `proofs_ci.yml`
  runs only when `proofs/` changes. `inversion_property.rs` samples the `f64`
  side of the inversion in Solver CI.

- **Gas table interpolation limit** (`#119`): `proofs/CycleProofs/Interpolation.lean` proves that a
  lookup is off by at most `(M_FAR h_FAR² + M_P h_P² + M_T h_T²) / 8` in one cell, given limits `M`
  on the second derivatives. `benchmarks/gas_table_limit.py` estimates those from CEA. In 100 cells
  of the F404 table no measured error is above its limit. The first FAR cell (0 to 0.00086) has no
  limit, because the second derivative of entropy grows without limit as FAR goes to zero.

- **Rust in the CLI** (first part of Wave 4): `f404 sweep`, `design` and `verify`
  take `--solver rust`, `--data-dir` and `--gas-table`, and YAML runs take the same
  settings as top-level keys. The Rust decks match the
  committed ones, and every point pyCycle converges also converges on Rust.

- **Bounded calibration step** (`#117`,
  [ADR-0012](docs/adr/0012-calibration-fitter.md) amended): `calibrate()` solves
  each step inside the parameter bounds instead of clipping it. The full targets
  file now ends on `ftol` at 517.355 on Rust, down from 564.947. Fits can end at
  a slightly higher objective than before: `DESIGN` targets only went from
  25.505 to 25.578.

- **Wave 3** ([ADR-0017](docs/adr/0017-rust-studio-gradients.md)):
  `DesignStudy`, `jacobian()`, `sensitivities()` and `calibrate()` run on
  `solver="rust"`.
  - `solver/` is now `0.3.0`. A
    balance pinned at its limit reports `at_bound` instead of `not_converged`.
  - `SolverBackend.evaluate_point()` returns values and derivatives for one
    point. All 25 `DesignInputs` and 6 `PlaSchedule` fields have exact
    derivatives on Rust, through the `DESIGN` sizing.
  - `sweep()` and `run_point()` no longer accept `engine=None`.
  - Parity results are in
    [`benchmarks/f404/studio_summary.md`](benchmarks/f404/studio_summary.md).
    Rebuild it with `python benchmarks/f404/studio_benchmark.py --write-summary`
    (several minutes, nearly all of it pyCycle).

- **Wave 2a & 2b** ([ADR-0016](docs/adr/0016-solver-backend-contract.md)):
  Added the selectable `solver="rust"` F404 backend.
  - `solver/` bumped to `0.2.0`: added the `far_extrap_limit` monotonicity
    check in `cycle-core/src/data.rs`, generic cycle components in
    `cycle_solver.components`, `Kind::Check` handling in `unused_inputs`, and
    `alpha_slice` preservation on `ComponentMap`.
  - Added `benchmarks/n3_turbofan/` (4 coupled points, `air_jeta_full.gtgas`
    vs. `om-pycycle==4.4.1`): Rust `1.26 ms` vs. pyCycle `6,946.6 ms` (5,527x),
    worst value rel diff `2.10e-08`, 9×6 totals `1.95e-07`.
  - Added `src/f404/backend.py` (`SolverBackend`, `PyCycleBackend`,
    `RustBackend`) wired into `problems.py`, `sweep_full_envelope.py`,
    `compare_decks.py`, and `verify.py`.
  - F404 parity ([`benchmarks/f404/parity_summary.md`](benchmarks/f404/parity_summary.md)):
    `v0.11.0` decks (1,584 rows) match at `1.51e-05` dry / `2.08e-05` wet
    (`4.13e-05` / `5.45e-05` stall margins) in `128.7–138.5 ms` dry and
    `175.9–192.5 ms` wet, `only_pyc=0`; 100-case `DesignInputs` grid
    (`atol=1e-7`, seed `20261225`) `only_pyc=0`, `only_rust=1`, worst
    `1.04e-07`; 192-point 6-design OD grid (`atol=1e-7`) `only_pyc=0`,
    `only_rust=22`, worst `6.31e-08`; dry/wet totals (`HPX=150 hp`) match
    within `8.09e-08` OM / `6.82e-08` FD; 6/6 source-patched equation breakage
    checks caught. Pure-Python `pytest tests -m "not slow"` (411 passed,
    2 skipped) and `f404 verify` (21/21 PASS, `0.0e+00`) are unchanged.
  - CI (`solver_ci.yml`) now uploads built wheels as artifacts and runs the
    parity job.

- **Wave 1b** ([ADR-0015](docs/adr/0015-rust-cycle-solver.md)): Added the
  generic, F404-free Rust workspace under `solver/` (`cycle-core` with
  `#![forbid(unsafe_code)]`, `cycle-py` PyO3 `abi3-py39`, `cycle_solver` Python
  API, and `simple_turbojet`), `.gtgas`/atmosphere/map loaders with
  `payload_sha256` verification, `benchmarks/simple_turbojet/` (`1.09e-09`
  worst parity vs. pyCycle on `AIR_JETA_TAB_SPEC`, `2.14e-11` vs.
  `compute_totals()`), and `solver_ci.yml`.

- **#35** ([ADR-0014](docs/adr/0014-combustion-efficiency.md)): Added main-burner
  and afterburner combustion efficiency (`burner_eff_ref=0.995`,
  `burner_eff_B=1.6`, `ab_eff_ref=0.90` assumed, `ab_eff_B=0.9`) using
  burned-fraction composition so total burned FAR stays at `<= 0.05039`
  (against `0.05484` metered). Kept `HPX=0.0` (no sourced F404 value).
  Recalibrated `MAX_Tt7` to `3584.20 R` (17,700 lbf SLS max AB). SLS dry-mil
  TSFC moved `0.6214 -> 0.6244` (+0.48%); SLS max-AB TSFC moved
  `1.4809 -> 1.5873` (+7.18%). Regenerated both decks (`772/792` dry, +1;
  `708/792` wet) and `verify_reference.json`.

- **#100** ([ADR-0008 addendum](docs/adr/0008-package-identity-and-pycycle-vendoring.md)):
  Deleted the vendored `pycycle/` and depend on `om-pycycle>=4.4.1`, which has
  every fix we carried, including `OpenMDAO/pyCycle#126`. Removed
  `Engine.ps_guesses` and the `_ps_guess_cache` snapshots. Results are unchanged
  within 1e-9; one more cold dry point converges. Also closes `#93`.
- **#91** (same PR): Regenerated both decks. 173 more points converge and none
  were lost; shared points agree within 1.1e-5 on Fn, TSFC, W and BPR.

- **#60** ([ADR-0013](docs/adr/0013-hp-power-extraction.md), PR #103): All four
  shaft balances now read `pwr_in_real` / `pwr_out_real`, so `hp_shaft.HPX` and
  `fracLoss` enter the cycle. Added `DesignInputs.HPX` (hp, at least 0). It
  defaults to 0, which keeps default results, `f404 verify` and the committed
  decks unchanged; 250 hp gives 17,629 lbf at SLS max AB. `studio.jacobian()`
  now takes one-sided differences at field bounds.

- **#48** ([ADR-0012](docs/adr/0012-calibration-fitter.md)): Added
  `src/f404/studio/calibration.py` (`CalibrationTarget`, `TargetCondition`,
  `ParameterSpec`, `CalibrationConfig`, `SVDReport`, `CalibrationResult`,
  `load_targets()`, `calibrate()`, `save_calibration()`), exported from
  `f404.studio`. Factored `_evaluate_point()` out of
  `src/f404/studio/sensitivities.py` with point-relative OpenMDAO paths,
  `convert_units` scaling on values and Jacobian rows, Jacobian-free trial
  evaluations, and `gradient='analytic' | 'fd'` solve-count tracking. Added
  `docs/calibration/f404_targets.yml` (SLS MIL + MCAS Iwakuni ground idle
  active; `sls_max_ab_fn` disabled pending `#35`), `tests/calibration_test.py`
  (15 fast + 3 slow tests), and calibration docs in `docs/guide/studio.md`.
  Committed decks, default `DesignInputs`, and `f404 verify` (`0.0` rel diff
  within `4.5e-14`) are untouched.

- **#46** ([ADR-0011](docs/adr/0011-f404-studio.md)): Added
  `src/f404/studio/` (`session.py`, `study.py`, `sensitivities.py`, `plot.py`,
  `__init__.py`) and exported `studio` from `f404`. Added optional
  `f404[plot]` (`matplotlib`) to `pyproject.toml`, opt-in
  `diagnostics=False` hook on `SweepRunner` / `sweep()` / `run_point()`,
  `in_<field>` input prefixes, bit-for-bit `workers=1` vs. `workers=4` parity
  via full `DESIGN`+`OD` output/`PsResid` snapshots, PLA support in
  `od_points`, matrix-level `studio.jacobian()` underneath
  `studio.sensitivities()`, built-in `specific_thrust` and
  `thermal_efficiency` helpers, `docs/guide/studio.md`, and
  `tests/studio_test.py`. Also folded in PR #94's optional comment-placement
  nit in `src/f404/sweep_utils.py`.

- **#82** ([ADR-0010](docs/adr/0010-multi-topology-cycle-spec.md)): Added
  `src/f404/cycle_spec.py` (`CORE_DECK_COLUMNS`, `ODCommand`, `CycleSpec`,
  `validate_cycle_spec()`, `extract_columns()`) and `F404_CYCLE` in
  `problems.py`. Decoupled `Engine`, `design()`, `SweepRunner`, `sweep()`,
  `run_point()`, and `compare_decks()` from `MPMixedFlowTurbofan`; guarded
  linesearch-less `NewtonSolver`s; derived `float_columns` from `input_cols`;
  added `F404_CYCLE.design_columns`; and proved the contract on
  `example_cycles/simple_turbojet.py` and
  `example_cycles/high_bypass_turbofan.py` in `tests/cycle_spec_test.py`.
  Also fixed NumPy 2.x `.item()` scalar assignments in the former vendored CEA
  (`#93` closed by `om-pycycle` 4.4.1 / `OpenMDAO/pyCycle#130`).
- **#86** (PR #89 + PR #92, [ADR-0009](docs/adr/0009-deck-container-and-optional-pandas.md)):
  Replaced required `pandas` with immutable columnar `f404.Deck` (`src/f404/deck.py`)
  and moved `pandas` to optional `f404[pandas]` (`deck.to_dataframe()`).
- **#38 (partial)** (PR #90): Raised `OD_BALANCE_BOUNDS['W']` from
  `(25., 200.)` to `(25., 350.)` lbm/s to unblock cold high-subsonic points.

- **Performance data spin-off:** Moved engine-specific F404 performance literature (`docs/unclassified_perf_data/`, 44 MB) to [Jhawk414/open-engine-data](https://github.com/Jhawk414/open-engine-data) ([`engines/f404/`](https://github.com/Jhawk414/open-engine-data/tree/main/engines/f404)) and updated repo/ADR/reference links to point there. General aerothermal methods (`docs/references/`) remain in `F404`.
- **#77** (design addendum in
  [ADR-0007](docs/adr/0007-single-source-bounds-and-design-feasibility.md)):
  Widened non-`W` cycle bounds (`DESIGN_BALANCE_BOUNDS`: `BPR` `0.05–3.0`,
  `hpt_PR` `1.001–5.0`, `lpt_PR` `1.001–6.0`; `OD_BALANCE_BOUNDS`: `BPR`
  `0.05–4.0`), scaled `DESIGN` and `OD` `W` bounds by `fn_target / 11000`,
  added `balance_bounds` / `design_bounds` / `od_bounds` options on
  `MixedFlowTurbofan` / `MPMixedFlowTurbofan`, added an Armijo `maxiter=5`
  fallback on SLS max AB in `problems._solve()`, and moved active `od_bounds`
  and `od_unchecked_lower` onto `Engine` so `SweepRunner` reads bounds from
  the engine rather than module globals. `f404 verify` remains `0.0` relative
  difference.
- [PR #81](https://github.com/Jhawk414/F404/pull/81) (`v0.5.1`) closes
  [#80](https://github.com/Jhawk414/F404/issues/80) (design:
  [ADR-0008](docs/adr/0008-package-identity-and-pycycle-vendoring.md)).
  Migrated distribution metadata from `setup.py` (`om-pycycle`) to PEP 621
  `pyproject.toml` under `name = "f404"` with `setuptools-scm` reading
  `v[0-9]*` tags (plus `.git_archival.txt` for tagged archives), pruned
  non-package repo assets via `MANIFEST.in` and `include-package-data = false`,
  exposed `f404.__version__`, deleted `setup.py`, and added `fetch-depth: 0`
  to CI checkouts.
- **Roadmap and backlog issues filed:** multi-topology cycle contract
  ([#82](https://github.com/Jhawk414/F404/issues/82)), off-design target modes
  ([#83](https://github.com/Jhawk414/F404/issues/83), `backlog`), cycle IDE and
  draft JSON cycle schema ([#79](https://github.com/Jhawk414/F404/issues/79),
  `backlog`), and read-only deck viewer
  ([#78](https://github.com/Jhawk414/F404/issues/78), `backlog`).
- [PR #76](https://github.com/Jhawk414/F404/pull/76) (`v0.5.0`) closes
  [#57](https://github.com/Jhawk414/F404/issues/57) (design:
  [ADR-0007](docs/adr/0007-single-source-bounds-and-design-feasibility.md)).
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
  [`deck/nomenclature.md`](deck/nomenclature.md) with a drift guard against
  `sweep_utils` columns.

## Earlier work

- **PLA schedule and unified PLA sweeps** ([PR #63](https://github.com/Jhawk414/F404/pull/63),
  [PR #67](https://github.com/Jhawk414/F404/pull/67); closes
  [#30](https://github.com/Jhawk414/F404/issues/30),
  [#64](https://github.com/Jhawk414/F404/issues/64),
  [#65](https://github.com/Jhawk414/F404/issues/65);
  [ADR-0006](docs/adr/0006-pla-definition.md)). Added frozen `PlaSchedule`
  on GE engine-level PLA (`31°` flight idle to `87°` MIL to `92.5°` AB gate to
  `130°` max AB; provisional `idle_Tt4 = 2500 R`, `min_ab_Tt7 = 1900 R`),
  attached via `design(inputs, *, schedules=PlaSchedule())`. `run_point(...,
  pla=...)`, `sweep(..., pla=...)`, and `f404 sweep --pla` run one descending
  pass from `Engine.home('pla')` and write `cycle_deck_pla.csv` with
  `PLA_INPUT_COLUMNS`; `pla` is mutually exclusive with `throttle` and `mode`.
- **History-free OD calls** ([PR #62](https://github.com/Jhawk414/F404/pull/62);
  closes [#59](https://github.com/Jhawk414/F404/issues/59)).
  `Engine.restore_anchor()` resets pyCycle's 18 OD `PsResid._ps_guess_cache`
  attributes alongside the output vector so calls stay bit-for-bit independent
  (needed for `#46` worker parity and `#48`). Reported upstream in
  [`OpenMDAO/pyCycle#125`](https://github.com/OpenMDAO/pyCycle/issues/125) and
  [`OpenMDAO/pyCycle#126`](https://github.com/OpenMDAO/pyCycle/pull/126).
- **Public Python API** ([PR #58](https://github.com/Jhawk414/F404/pull/58);
  closes [#47](https://github.com/Jhawk414/F404/issues/47),
  [#17](https://github.com/Jhawk414/F404/issues/17);
  [ADR-0005](docs/adr/0005-public-python-api.md);
  [`docs/guide/python.md`](docs/guide/python.md)). Exported `DesignInputs`,
  `Engine`, `design`, `run_point`, and `sweep`, with `problems.DESIGN_INPUT_PATHS`
  mapping each field to its model path and CLI commands routing through the same
  entry points. `run_point()` and `sweep()` restore the SLS max-AB anchor before
  every call and bridge from home via `SweepRunner.run_sweep(start=...)`.

## Next work

`#82`, `#46` (PR #95), `#48`, `#60`, `#35`, and PR #90 are done. The active path is:

**#8 + #25, measuring #3.**

- **#8 + #25 (A8 schedule and idle/part-power fit):** Run next using
  `f404.studio.calibrate()`. Reconcile `sls_max_ab_fn` (16,000 lbf Frith rating
  vs. 17,700 lbf model max-AB calibration), dry TSFC (~0.624 vs. 0.78–0.81),
  and wet TSFC (~1.59 vs. 1.80–1.85). Measure `#3` against the pre-change baseline.
- **Independent / parked:** `#99` cleans up the `DESIGN` Armijo retry from
  PR #98. `#38` covers supersonic inlet recovery and lifting `mach_axis`.
  Backlog issues
  `#78`, `#79`, and `#83` each wait for an ADR before code.

| Issue | Remaining scope |
|---|---|
| [#8](https://github.com/Jhawk414/F404/issues/8) + [#25](https://github.com/Jhawk414/F404/issues/25) | Dry A8 scheduling and idle/part-power calibration |
| [#3](https://github.com/Jhawk414/F404/issues/3) | Cold/high-Mach convergence; measure alongside calibration |
| [#99](https://github.com/Jhawk414/F404/issues/99) | `DESIGN` Armijo retry cleanup follow-up from PR #98 |
| [#38](https://github.com/Jhawk414/F404/issues/38) | Supersonic inlet recovery and lifting `mach_axis` (OD `W` bound raised to 350 lbm/s in PR #90) |
| [#79](https://github.com/Jhawk414/F404/issues/79) | *(backlog)* Cycle IDE and GUI-free declarative JSON cycle builder |
| [#78](https://github.com/Jhawk414/F404/issues/78) | *(backlog)* Read-only deck viewer over committed CSVs |
| [#83](https://github.com/Jhawk414/F404/issues/83) | *(backlog)* Selectable off-design target modes (`Wf`/`FAR`, `Fn`, `N1`/`N2`/`Nc`, bleed/`SM`) |

### PLA and calibration constraints

- Provisional PLA (`PlaSchedule`, ADR-0006) maps GE engine-level PLA
  (`31°` flight idle, `87°` MIL, `92.5°` AB gate, `130°` max AB) to `(Tt4, Tt7)`
  and preserves temperature-based `--throttle`. Ground idle (`18.1°`) is
  intentionally rejected until #25/#8 calibrate idle.
- Below MIL, the real engine schedules N2 and A8. Above MIL it schedules AB
  fuel, with A8 trimmed to a scheduled LPT-exit temperature (T5.6).
- Tune dry A8 and idle together. Opening A8 at fixed Tt4 raises BPR (OD
  BPR upper bound is 4.0 after `#77`, part-power BPR reaches ~1.2); the real
  engine commands N2 below MIL.
- Keep DESIGN/MIL as the minimum-A8 anchor. Prefer an explicit dry schedule
  multiplying `a8_sched.A8_dsn`, with no new Newton state; the wet factor then
  scales it continuously. Re-check max-AB calibration after any DESIGN change.
- Define idle from observed thrust or N2, rather than a Tt4 floor. Model BPR
  (~0.75 MIL, ~0.95 at 2500 R) is above published ~0.34; MIL TSFC ~0.624 is
  optimistic against published ~0.78–0.81. Compare operating conditions and
  station definitions before treating a literature value as a target.
- A minimum wet FAR_ab around 0.005–0.006 is reflected provisionally in
  `PlaSchedule.min_ab_Tt7 = 1900 R`, not enforced as a hard solver floor.
- PR #21's deck-interpolation GUI is deliberately parked pending PLA/calibration.
  Do not review/rebase it as part of the above tasks.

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
- Keep the machine awake with `caffeinate -i` for pyCycle sweeps (Rust takes under a second). Each mode takes
  roughly 30–35 minutes in the reference environment (10 dry and 17 wet on
  Python 3.12 / OpenMDAO 3.45.2); run modes in separate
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
- `docs/calibration/f404_targets.yml` reaches the same objective (517.355) on both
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
