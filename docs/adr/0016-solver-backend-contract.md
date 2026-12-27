# ADR-0016: Solver backend contract for F404

**Status:** Accepted. Amended by [ADR-0019](0019-rust-solver-packaging.md): `solver` defaults to `"rust"`, which ships in `f404` as `f404._solver`, and pyCycle needs `f404[pycycle]`.
**Date:** 2026-12-25
**Deciders:** @Jhawk414
**Issues:** Related: [#106](https://github.com/Jhawk414/F404/issues/106).
**Builds on:** [ADR-0005](0005-public-python-api.md), [ADR-0007](0007-single-source-bounds-and-design-feasibility.md), [ADR-0009](0009-deck-container-and-optional-pandas.md), [ADR-0010](0010-multi-topology-cycle-spec.md), [ADR-0011](0011-f404-studio.md), [ADR-0012](0012-calibration-fitter.md), [ADR-0015](0015-rust-cycle-solver.md).

## Context

Wave 1b landed the generic Rust cycle solver under `solver/` (`cycle-core`, `cycle-py`, and `cycle_solver` 0.1.0), verified against `om-pycycle` 4.4.1 on `simple_turbojet`. [ADR-0015](0015-rust-cycle-solver.md) keeps `pycycle` as the default solver until Wave 4 and requires a backend contract before Wave 2 adds the F404 Rust model.

Twelve files in `src/f404/` currently touch OpenMDAO or pyCycle state:

| Layer | Files | Current coupling |
|---|---|---|
| Backend (6) | `engine_model.py`, `mp_cycle.py`, `problems.py`, `sweep_utils.py`, `sweep_full_envelope.py`, `printer.py` | OpenMDAO `Problem`/`ExplicitComponent`, pyCycle elements, `BalanceComp`, unit conversions |
| Consumers (6) | `cycle_spec.py`, `cli.py`, `verify.py`, `studio/session.py`, `studio/sensitivities.py`, `studio/calibration.py` | `om.Problem` annotations and reads (`verify.py` reads `engine.prob` without importing OpenMDAO), `om.AnalysisError`, `openmdao.utils.units`, raw OpenMDAO path strings |

Four specific seams need an explicit contract before Wave 2b begins:

1. `Engine` exposes `prob: om.Problem` directly, and `verify.py` reads `engine.prob.get_val(...)` (capturing dry-mil via the `on_mil` callback before max AB overwrites the OD outputs).
2. `CycleSpec` ([ADR-0010](0010-multi-topology-cycle-spec.md)), `f404.studio`, and `calibrate()` accept raw OpenMDAO paths.
3. `Deck._parse_csv_column()` in `src/f404/deck.py` parses empty CSV cells (`""`) as `None`, so an empty string cannot distinguish "checked and in-bounds" from "not checked" on round-trip.
4. `cycle_solver` is not installed by `uv sync` through Wave 3 and is not published on PyPI.

Matching pyCycle on the same gas table is **verification**, not **validation**. It confirms that the Rust backend reproduces pyCycle's equations and numerics; it does not prove that the model matches real F404 test data.

## Decision

### 1. Backend selection, lazy import, and data loading

Only `design()` and `verify` select the solver backend and table data. `run_point()` and `sweep()` take an `Engine` and always use the backend and tables stored on that `Engine`, so a caller cannot mix a Rust engine with `solver="pycycle"` or a different gas table:

```python
solver: str = "pycycle"                          # "pycycle" | "rust"
data_dir: Optional[Union[str, Path]] = None      # directory with .gtgas, atmosphere, and maps (or F404_DATA_DIR)
gas_table: Optional[Union[str, Path]] = None     # optional .gtgas override (or F404_GAS_TABLE)
```

- Any value of `solver` outside `("pycycle", "rust")` raises `ValueError`.
- Passing `data_dir` or `gas_table` arguments when `solver="pycycle"` raises `ValueError`. Exported `F404_DATA_DIR` and `F404_GAS_TABLE` environment variables are ignored when `solver="pycycle"` so they never break the default solver.
- **Lazy import.** Import `cycle_solver` only when `solver="rust"` is requested. `uv sync` and the default `pycycle` path stay pure Python with no Rust requirement through Wave 3.
- **Version check.** Wave 2b bumps `cycle_solver` to `0.2.0` when adding bleeds, mixer, splitter, and multi-point tracing. `RustBackend` requires `cycle_solver.__version__` in `>=0.2.0,<0.3.0`, rejecting Wave 1b `0.1.0` wheels immediately. A missing package or incompatible version raises `ImportError` (missing) or `RuntimeError` (incompatible) with instructions to install either:
  1. a prebuilt wheel downloaded from the `solver_ci.yml` workflow artifact, or
  2. a local build from `solver/` using `maturin`.
  Errors never suggest `pip install cycle-solver` (that name is not published) and never fall back silently to `pycycle`.
- **Data directory and gas table resolution.** When `solver="rust"`, resolve `data_dir` from the explicit argument first, then `F404_DATA_DIR`. That directory supplies these exact filenames (never selected by globbing):
  - `air_jeta_full.gtgas` (default gas table; overridable alone via `gas_table` or `F404_GAS_TABLE` for [#106](https://github.com/Jhawk414/F404/issues/106) table comparisons; `air_jeta_coarse.gtgas` is never chosen automatically),
  - `atm_us1976.json`, and
  - `f404_maps.json` containing the component maps required for F404 (`AXI5`, `HPCMap`, `HPTMap`, `LPTMap`).
  `benchmarks/export_pycycle_data.py` currently writes `air_jeta_full.gtgas`, `air_jeta_coarse.gtgas`, `atm_us1976.json`, and `turbojet_maps.json` (`AXI5` and `LPT2269`); Wave 2b extends it to write `f404_maps.json`. Because `benchmarks/` is excluded from the root wheel and sdist, missing-file `FileNotFoundError` messages state that running `benchmarks/export_pycycle_data.py` requires a repository checkout. Never fall back silently to the small test-only fixture in `solver/tests/` or to `pycycle`.
- **Gas table monotonicity check in extrapolation band.** Because `FAR` extrapolation past `far_table_max` uses a negative weight, monotonicity at the tabulated grid points alone does not guarantee monotonicity up to `far_extrap_limit`. Wave 2b adds a `.gtgas` loader check verifying that `h` and `S` also strictly increase with `T` at `FAR = far_extrap_limit`.
- **Internal names stay isolated.** `solver/`, `cycle-core`, `cycle-py`, and `cycle_solver` remain replaceable internal names (`publish = false`). Error messages reference the workflow artifact or `solver/` build step rather than baking internal crate names into user-facing data formats.

### 2. `SolverBackend` protocol, `Engine` shape, and root determinism

Introduce a thin `SolverBackend` protocol in `src/f404/backend.py` with two implementations:

- `PyCycleBackend`: wraps the existing `mp_cycle.py` / `engine_model.py` / `problems.py` / `sweep_utils.py` / `sweep_full_envelope.py` flow with zero behavior change.
- `RustBackend`: lazily imports `cycle_solver`, owns the loaded `GasTable`, `AtmosphereTable`, and component maps, builds the traced F404 model, and executes design, off-design, and sweep solves.

Required Wave 2b protocol operations (`totals()` / `through_design()` are Wave 3 scope and intentionally deferred until `f404.studio` and calibration call them):

| Operation | Purpose |
|---|---|
| `design(inputs, schedules, ...)` | Solve `DESIGN` sizing point (`strict=True`) and SLS dry-mil + max-AB anchors (`strict=False` with flags), saving the dry-mil snapshot and returning `Engine`. |
| `run_point(engine, *, mode=None, alt, mach, dts, throttle=None, pla=None, ...)` | Solve a single off-design point with automatic retry from the design-point guess when an initial guess fails. |
| `sweep(engine, grid, ...)` | Execute a deck sweep returning a `Deck` with the standard columns (plus `off_table` on Rust decks). |
| `design_values(engine, keys)` | Return a dict of named `DESIGN` outputs in canonical F404 units. |
| `mil_values(engine, keys)` | Return a dict of named SLS dry-mil anchor outputs in canonical F404 units (from the snapshot saved by `design()`). |
| `anchor_values(engine, keys)` | Return a dict of named SLS max-AB anchor outputs in canonical F404 units. |

**Root determinism and order independence:**

- Off-map points can have multiple Newton roots. `run_point()` must not depend on earlier calls on the same `Engine` (matching `Engine`'s immutability promise). Each call starts from the fixed anchor/design guess (with automatic retry from the design-point guess).
- `sweep()` must be deterministic and independent of thread count. Warm-start chains run in a fixed deterministic order using thread-independent block sizing.

**`Engine` fields:**

Python dataclasses cannot define a field and a `@property` with the same name. `Engine` becomes a frozen dataclass backed by `backend: SolverBackend` (defaulting to `PyCycleBackend` for existing callers/stubs):

- `_prob: Optional[om.Problem]` (pyCycle only; `None` on Rust). Existing test stubs constructing `Engine(prob=...)` migrate in Wave 2b to `Engine(_prob=...)` or a small `Engine.from_pycycle(...)` helper.
- `prob` as a `@property`: returns `_prob` on `PyCycleBackend`, and raises `AttributeError` on `RustBackend` directing callers to `design_values()`, `mil_values()`, or `anchor_values()`.
- `anchor`: opaque backend-specific anchor state (`np.ndarray` for pyCycle, Rust solution vector for Rust).
- `mil_snapshot: Optional[Mapping[str, float]] = None`: dry-mil outputs saved during `design()` before the SLS max-AB anchor overwrites the OD point, so `mil_values()` reads stored state on both backends without needing the `on_mil` callback.
- `inputs`, `schedules`, `od_bounds`, `od_unchecked_lower`, `cycle`, `backend`.

`src/f404/verify.py` migrates off `engine.prob.get_val(...)` and `on_mil` to `design_values()`, `mil_values()`, and `anchor_values()`.

### 3. Custom `cycle=` specs and raw OpenMDAO paths

- `CycleSpec` ([ADR-0010](0010-multi-topology-cycle-spec.md)) continues to drive `PyCycleBackend` without change.
- Passing a custom `cycle=` (`CycleSpec`) without a registered Rust builder when `solver="rust"` raises `NotImplementedError`. It never falls back silently to `pycycle`.
- Passing raw OpenMDAO path strings (for example containing `.` component-variable paths rather than registered solver-neutral names) to `f404.studio` or `calibrate()` on `RustBackend` raises `ValueError` listing the supported neutral key names.

### 4. Exception contract and post-solve failure tags

Both backends enforce the same feasibility, bounds, and target checks and map failures to the same `f404` exceptions and row tags:

| Condition | Design-time exception | Off-design representation |
|---|---|---|
| Physically infeasible inputs rejected before solve, a violated limit in a converged solution, or a balance pinned at its bound | `InfeasibleDesignError` | Row `failure` tag + NaN numeric outputs |
| `max_Tt7 <= Tt6` (augmentor inlet total temperature at SLS dry mil, ~1,502 R by default; not `Tt4`) | `MaxTt7TooLowError` (subclass of `InfeasibleDesignError`) | Row `failure` tag + NaN numeric outputs |
| Soft extrapolation under `strict=True` | `OffTableError` (subclass of `InfeasibleDesignError` and `ValueError`, not `DesignConvergenceError`, so `studio/session.py` catches it without telling callers to retry with a closer guess) | Row `failure` tag (`off_map`) |
| Converged pyCycle station `P` or `T` outside `air_jeta_f404.npz` bounds (ADR-0018; Rust hits a domain error during Newton iteration and raises `DesignConvergenceError`, exit 1) | `OffTableError` (CLI exit 2; pyCycle has already converged) | Row `failure` tag (`table_range`) |
| `DESIGN` Newton iteration limit, singular Jacobian, line-search failure, or hard domain error raised during Newton iteration (`P`/`T`/`h`/`S` outside gas table, `FAR > far_extrap_limit`, choked statics) | `DesignConvergenceError` (preserves `SolveError` fields) | Row `failure` tag + NaN numeric outputs |
| SLS dry-mil or max-AB anchor failure after a converged `DESIGN` | `AnchorConvergenceError` (subclass of `DesignConvergenceError`, replacing bare `om.AnalysisError` on `RustBackend`) | N/A |
| Converged OD balance state at a bound | N/A | `bound:<state>` |
| OD burner or afterburner exit temperature misses target | N/A | `target` |
| OD `positive_checks` violation (e.g., `burner_eff.eta`, `ab_eff.eta`) | N/A | `eff_range` (or check's declared tag) |

- **`DesignConvergenceError` base class:** Keeps `om.AnalysisError` as its base through Wave 3 (preserving existing test assertions while OpenMDAO is required). In Wave 4, when `om-pycycle` becomes optional, its base flips to `RuntimeError`.
- When translating `cycle_solver.SolveError`, `RustBackend` preserves `.code`, `.component`, `.variable`, `.value`, `.lo`, `.hi`, `.reason`, `.iterations`, and `.residual` on the raised exception or structured failure detail. Never return a plausible-looking number from an unconverged or out-of-domain solve.
- `RustBackend` runs the same post-solve `bound:<state>`, `target`, and `positive_checks` checks as `PyCycleBackend` so Rust never reports a row as converged that pyCycle rejects.

### 5. Lossless `Deck` `off_table` column

Because `Deck._parse_csv_column()` converts empty CSV cells (`""`) to `None`, converged rows on Rust decks use explicit non-empty tokens in the `off_table` column:

| `off_table` value | CSV cell | Meaning |
|---|---|---|
| `"none"` | `none` | Converged on Rust backend; all table lookups within bounds. |
| `";".join(flags)` | e.g. `ab.FAR;fan.Nc` | Converged on Rust backend under `strict=False`; listed axes/tables extrapolated within the soft band. |
| `"unchecked"` | `unchecked` | Optional explicit token when comparing decks (pyCycle does not report extrapolation). |
| `None` | `` (blank) | Row did not converge. |

To keep zero behavior change on `pycycle` decks through Wave 3:

- `PyCycleBackend` does **not** add an `off_table` column to its decks; a missing `off_table` column is treated as `"unchecked"`.
- `RustBackend` always writes the `off_table` column with the explicit tokens above.
- `compare_decks.py` treats `off_table` as metadata, excluded from numeric relative-difference checks.
- Legacy decks saved without an `off_table` column continue to load cleanly.
- `DESIGN` runs with `strict=True`; the SLS max-AB anchor, `run_point()`, and `sweep()` default to `strict=False` with flags recorded, matching [ADR-0015](0015-rust-cycle-solver.md).

### 6. Unit conversion cleanup (Wave 3 prep)

Before `om-pycycle` becomes optional in Wave 4, replace `openmdao.utils.units` in `src/f404/studio/sensitivities.py` with a minimal local unit-conversion table covering only the units used by F404. No new runtime dependency is introduced.

### 7. Wave 2b implementation, parity grid, and CI scope

Wave 2b implements this contract after ADR-0016 is accepted:

- **Deferred PR #109 nits (3):** check `Kind::Check` in `unused_inputs`, document `chain=True` / `block=n` behavior in `solve_many()`, and preserve `alpha_slice` on `ComponentMap`.
- **Generic components in `solver/`:** `split`, `bleed_out`, compressor/turbine bleeds, polytropic sizing (`poly`), schedule lookups, confluent `mixer`, `duct` with `expMN`, and multi-point coupled `Engine` tracing.
- **NASA N+3 benchmark (`benchmarks/n3_turbofan/`):** `N3_MDP_verif` (4 coupled points, 35 unknowns). Exit criterion: `< 1e-6` relative error on values and total derivatives vs. `om-pycycle` on the same gas table.
- **F404 benchmark (`benchmarks/f404/`):**
  - `v0.11.0` decks (792 dry + 792 wet = 1,584 rows): `< 3e-5` on non-exempt columns, `< 1e-4` on stall margins and R-line, `Ps9` exempt.
  - Expanded `DesignInputs` and off-design grid vs. pyCycle at `atol=1e-7` (`err_on_non_converge=True`, same gas table). Each grid design is compared at `DESIGN`, `SLS mil`, and `SLS max AB`:
    - Defaults, plus one-at-a-time variations: `fn_target` (4000, 8000, 14000, 20000), `mil_Tt4` (2700, 2900, 3300), `max_Tt7` (3000, 3300, 3650, 3800), `fan_PR` (3.3, 3.7, 4.5, 4.9), `hpc_PR` (5.0, 5.8, 7.2, 8.0), `fan_eff` (0.84, 0.92), `hpc_eff` (0.82, 0.90), `hpt_eff` (0.84, 0.92), `lpt_eff` (0.85, 0.93), `HPX` (100, 250, 500), `hpc_cool1_frac_W` (0, 0.08), `bld3_cool3_frac_W` (0.05, 0.15), `LP_Nmech` (8000, 12000), `HP_Nmech` (12000, 16000), `ram_recovery` (0.95, 1.0), `bypass_duct_dPqP` and `mixer_duct_dPqP` (0, 0.04), `burner_eff_ref` (0.95, 1.0), `ab_eff_ref` (0.8, 1.0), `ab_eff_B` (0, 2).
    - ~48 seeded Latin hypercube samples over `fn_target` 6000-16000, `mil_Tt4` 2850-3250, `max_Tt7` 3200-3650, `fan_PR` 3.6-4.6, `hpc_PR` 5.6-7.4, `fan_eff` 0.86-0.92, `hpc_eff` 0.84-0.90, `hpt_eff` 0.86-0.92, `lpt_eff` 0.87-0.93, `HPX` 0-300, `hpc_cool1_frac_W` 0.03-0.07, `bld3_cool3_frac_W` 0.08-0.14.
    - Corner `fan_PR=4.6, hpc_PR=7.4` (pyCycle fails from a cold start; report what Rust does).
    - Off-design: ~6 designs (including `HPX=250`, a small engine, high PR, and low PR) at dry and wet, full and part power, 5,000, 15,000, 20,000, and 25,000 ft, hot and cold `dTs`.
    - **Exit criteria:** Rust converges wherever pyCycle does. Core columns, corrected flows and speeds, `size:*` scalars, `eta_burner`, `eta_ab`, `FAR_ab`, and `A8` match to `< 1e-6`. Report worst error per column with its point. List every point where only one solver converges. Explain any point where both converge to different roots without loosening tolerance. Never use an unconverged pyCycle point as a reference.
    - Total derivatives vs. `compute_totals()` and central finite differences at one dry and one wet point, including `HPX`.
    - Deliberate breakage checks confirming the benchmark fails when each new component is broken: bleed, mixer, AB loss, HPX, nozzle schedule, and combustion efficiency.
    - Small subset runs in CI; full grid runs on demand; commit the summary table and random seed.
- **CI workflow updates:**
  - Add `actions/upload-artifact` to `.github/workflows/solver_ci.yml` so built wheels are downloadable as referenced in the missing-wheel error message.
  - Keep existing F404 tests passing without `cycle_solver` installed.
  - Run the F404 parity subset job with the built wheel installed.

## Options Considered

| Decision area | Chosen option | Rejected alternative | Why rejected |
|---|---|---|---|
| Missing `cycle_solver` wheel | Raise `ImportError` pointing to CI wheel artifact or local `maturin build` | Silent fallback to `pycycle` or `pip install cycle-solver` | Fallback hides broken environments; `cycle-solver` is unpublished |
| Backend selection site | `design()` and `verify` only; stored on `Engine` | Also accept `solver=` / `gas_table=` on `run_point()` / `sweep()` | Lets callers contradict the engine that was already sized |
| `Engine.prob` on Rust | `@property` raising `AttributeError` | Return `None` or a fake shim object | `None` causes confusing downstream errors; a shim recreates OpenMDAO coupling |
| `Deck.off_table` on pyCycle decks | Omit column on pyCycle; treat missing as `"unchecked"` | Write `off_table="unchecked"` to pyCycle decks | Changes existing pyCycle deck output and breaks "zero behavior change" |
| Strict `off_map` exception | `OffTableError(InfeasibleDesignError)` | Wrap in `DesignConvergenceError` | Tells callers to retry with a closer guess, which cannot fix an out-of-table lookup |
| Dependency handling | Keep `uv sync` pure Python through Wave 3 | Require Rust or bundle wheel in Wave 2 | Breaks pure-Python contributors before the Wave 4 default switch |

## Trade-off Analysis

- **Small upfront protocol vs. faster Wave 2 coding:** Adding `src/f404/backend.py` and converting `verify.py` adds a thin abstraction layer now, but keeps Wave 3 (`f404.studio`, calibration) and Wave 4 (CLI, default flip) from rewriting `problems.py` callers twice.
- **Explicit `off_table` string tokens on Rust only:** Preserves zero behavior change on `pycycle` decks while keeping Rust deck CSV round-trips lossless across in-bounds, extrapolated, and unconverged rows.
- **Expanded `DesignInputs` grid cost:** Running the full grid takes longer than `v0.11.0` replay alone, so CI runs a small subset while the full seeded grid runs on demand with its summary table and seed committed.

## Consequences

**Easier:**
- Callers select `solver="rust"` once at `design()` time without breaking `pycycle` users or `uv sync`.
- `verify.py` runs identically on both backends without reaching into OpenMDAO internals or callbacks.
- `Deck` CSV files distinguish in-bounds, extrapolated, unchecked, and unconverged rows losslessly.
- Missing-wheel and missing-data failures give actionable errors with no silent fallback.

**Harder:**
- Both backends must maintain identical column names, post-solve checks, exception semantics, and root determinism until `om-pycycle` becomes optional in Wave 4.
- Contributors running `solver="rust"` locally before Wave 4 must download a CI wheel artifact or build `solver/` with `maturin` and generate data files from a checkout.

## Action Items

1. [ ] Review and accept ADR-0016 (Wave 2a, this PR).
2. [ ] Open Wave 2b PR after acceptance: bump `cycle_solver` to `0.2.0`, add `far_extrap_limit` monotonicity check, extend `benchmarks/export_pycycle_data.py` to write `f404_maps.json` (`AXI5`/`HPCMap`/`HPTMap`/`LPTMap`), fix 3 deferred PR #109 nits, add generic components, `src/f404/backend.py`, `Engine` + `verify.py` migration, `benchmarks/n3_turbofan/`, `benchmarks/f404/` (`v0.11.0` + expanded `DesignInputs`/OD grid + totals + deliberate breakage), and `solver_ci.yml` wheel artifact upload and parity job.
3. [ ] Wave 3: move `f404.studio` and ADR-0012 calibration onto `SolverBackend`, add `totals()` / `through_design()` to the protocol, and replace `openmdao.utils.units` in `src/f404/studio/sensitivities.py`.
4. [ ] Wave 4: CLI/sweeps/decks on Rust, flip default solver, switch `DesignConvergenceError` base from `om.AnalysisError` to `RuntimeError`, embed `_cycle_core` in platform-specific `f404` wheels, and make `om-pycycle` optional (`f404[pycycle]`).
