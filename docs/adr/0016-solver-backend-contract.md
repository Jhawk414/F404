# ADR-0016: Solver backend contract for F404

**Status:** Proposed
**Date:** 2026-12-25
**Deciders:** @Jhawk414
**Issues:** Related: [#106](https://github.com/Jhawk414/F404/issues/106).
**Builds on:** [ADR-0005](0005-public-python-api.md), [ADR-0007](0007-f404-deck-format.md), [ADR-0009](0009-drop-pandas-core.md), [ADR-0010](0010-multi-topology-cycle-spec.md), [ADR-0011](0011-f404-studio.md), [ADR-0012](0012-calibration-fitter.md), [ADR-0015](0015-rust-cycle-solver.md).

## Context

Wave 1b landed the generic Rust cycle solver under `solver/` (`cycle-core`, `cycle-py`, and `cycle_solver` 0.1.0), verified against `om-pycycle` 4.4.1 on `simple_turbojet`. [ADR-0015](0015-rust-cycle-solver.md) keeps `pycycle` as the default solver until Wave 4 and requires a backend contract before Wave 2 adds the F404 Rust model.

Twelve files in `src/f404/` currently touch OpenMDAO or pyCycle state:

| Layer | Files | Current coupling |
|---|---|---|
| Backend (6) | `engine_model.py`, `mp_cycle.py`, `problems.py`, `sweep_utils.py`, `sweep_full_envelope.py`, `printer.py` | OpenMDAO `Problem`/`ExplicitComponent`, pyCycle elements, `BalanceComp`, unit conversions |
| Consumers (6) | `cycle_spec.py`, `cli.py`, `verify.py`, `studio/session.py`, `studio/sensitivities.py`, `studio/calibration.py` | `om.Problem` annotations and reads (`verify.py` reads `engine.prob` without importing OpenMDAO), `om.AnalysisError`, `openmdao.utils.units`, raw OpenMDAO path strings |

Four specific seams need an explicit contract before Wave 2b begins:

1. `Engine` exposes `prob: om.Problem` directly, and `verify.py` reads `engine.prob.get_val(...)`.
2. `CycleSpec` ([ADR-0010](0010-multi-topology-cycle-spec.md)), `f404.studio`, and `calibrate()` accept raw OpenMDAO paths.
3. `Deck._parse_csv_column()` in `src/f404/deck.py` parses empty CSV cells (`""`) as `None`, so an empty string cannot distinguish "checked and in-bounds" from "not checked" on round-trip.
4. `cycle_solver` is not installed by `uv sync` through Wave 3 and is not published on PyPI.

Matching pyCycle on the same gas table is **verification**, not **validation**. It confirms that the Rust backend reproduces pyCycle's equations and numerics; it does not prove that the model matches real F404 test data.

## Decision

### 1. Backend selection, lazy import, and gas table loading

Public entry points (`design()`, `run_point()`, `sweep()`, and `verify`) gain two keyword arguments while keeping `pycycle` as the default through Wave 3:

```python
solver: str = "pycycle"                          # "pycycle" | "rust"
gas_table: Optional[Union[str, Path]] = None     # path to .gtgas (or F404_GAS_TABLE)
```

- Any value of `solver` outside `("pycycle", "rust")` raises `ValueError`.
- **Lazy import.** Import `cycle_solver` only when `solver="rust"` is requested. `uv sync` and the default `pycycle` path stay pure Python with no Rust requirement through Wave 3.
- **Version check.** `RustBackend` requires `cycle_solver.__version__` in `>=0.1.0,<0.2.0` (matching the internal pre-1.0 contract). A missing package or incompatible version raises `ImportError` (missing) or `RuntimeError` (incompatible) with instructions to install either:
  1. a prebuilt wheel downloaded from the `solver_ci.yml` workflow artifact, or
  2. a local build from `solver/` using `maturin`.
  Errors never suggest `pip install cycle-solver` (that name is not published) and never fall back silently to `pycycle`.
- **Gas table resolution.** When `solver="rust"`, resolve `gas_table` from the explicit argument first, then the `F404_GAS_TABLE` environment variable. If neither is set or the file is missing, raise `FileNotFoundError` explaining how to generate `.gtgas` with `benchmarks/export_pycycle_data.py`. Never fall back silently to the small test-only fixture in `solver/tests/` or to `pycycle`.
- **Internal names stay isolated.** `solver/`, `cycle-core`, `cycle-py`, and `cycle_solver` remain replaceable internal names (`publish = false`). Error messages reference the workflow artifact or `solver/` build step rather than baking internal crate names into user-facing data formats.

### 2. `SolverBackend` protocol in `src/f404/backend.py`

Introduce a thin `SolverBackend` protocol in `src/f404/backend.py` with two implementations:

- `PyCycleBackend`: wraps the existing `mp_cycle.py` / `engine_model.py` / `problems.py` / `sweep_utils.py` / `sweep_full_envelope.py` flow with zero behavior change.
- `RustBackend`: lazily imports `cycle_solver`, owns the loaded `GasTable`, `AtmosphereTable`, and component maps, builds the traced F404 model, and executes design, off-design, and sweep solves.

Required backend-neutral operations:

| Operation | Purpose |
|---|---|
| `design(inputs, schedules, ...)` | Solve `DESIGN` sizing point (`strict=True`) and SLS dry-mil + max-AB anchors (`strict=False` with flags), returning `Engine`. |
| `run_point(engine, alt, MN, dTs, power, ...)` | Solve a single off-design point with automatic retry from the design-point guess when an initial guess fails. |
| `sweep(engine, grid, ...)` | Execute a deck sweep returning a `Deck` with the standard columns plus `off_table`. |
| `design_values(engine, keys)` | Return a dict of named `DESIGN` outputs in canonical F404 units. |
| `mil_values(engine, keys)` | Return a dict of named SLS dry-mil anchor outputs in canonical F404 units. |
| `anchor_values(engine, keys)` | Return a dict of named SLS max-AB anchor outputs in canonical F404 units. |
| `totals(engine, outputs, wrt, ...)` | Wave 3 contract: return exact Jacobians via Rust `totals()` / `through_design()`. |

`Engine` retains its frozen dataclass role and keeps `prob` as a `@property`:

- On a `PyCycleBackend` engine, `engine.prob` returns the underlying `om.Problem` for backwards compatibility.
- On a `RustBackend` engine, accessing `engine.prob` raises `AttributeError` explaining that `RustBackend` does not expose an OpenMDAO `Problem` and directing callers to `design_values()`, `mil_values()`, or `anchor_values()`.

`src/f404/verify.py` migrates off `engine.prob.get_val(...)` to `design_values()`, `mil_values()`, and `anchor_values()` so the same install check works unchanged on both backends.

### 3. Custom `cycle=` specs and raw OpenMDAO paths

- `CycleSpec` ([ADR-0010](0010-multi-topology-cycle-spec.md)) continues to drive `PyCycleBackend` without change.
- Passing a custom `cycle=` (`CycleSpec`) without a registered Rust builder when `solver="rust"` raises `NotImplementedError`. It never falls back silently to `pycycle`.
- Passing raw OpenMDAO path strings (for example containing `.` component-variable paths rather than registered solver-neutral names) to `f404.studio` or `calibrate()` on `RustBackend` raises `ValueError` listing the supported neutral key names.

### 4. Exception contract

Both backends map solver failures to the same `f404` exceptions and row tags:

| Condition | Design-time exception | Off-design representation |
|---|---|---|
| Physically infeasible inputs or `require()` violation | `InfeasibleDesignError` | Row `failure` tag + NaN numeric outputs |
| `max_Tt7` below dry-mil `Tt4` or infeasible AB anchor | `MaxTt7TooLowError` | Row `failure` tag + NaN numeric outputs |
| Newton iteration limit, singular Jacobian, or line-search failure | `DesignConvergenceError` | Row `failure` tag + NaN numeric outputs |
| Hard domain error (`P`/`T`/`h`/`S` outside gas table, `FAR > far_extrap_limit`, choked statics, altitude/MN/dTs limits) | Matching exception with structured details | Row `failure` tag + NaN numeric outputs |
| Soft extrapolation under `strict=True` | `DesignConvergenceError` (wrapping `off_map` details) | Row `failure` tag (`off_map`) |

When translating `cycle_solver.SolveError`, `RustBackend` preserves `.code`, `.component`, `.variable`, `.value`, `.lo`, `.hi`, `.reason`, `.iterations`, and `.residual` on the raised exception or structured failure detail. Never return a plausible-looking number from an unconverged or out-of-domain solve.

### 5. Lossless `Deck` `off_table` column

Because `Deck._parse_csv_column()` converts empty CSV cells (`""`) to `None`, converged rows use explicit non-empty tokens in the `off_table` column:

| `off_table` value | CSV cell | Meaning |
|---|---|---|
| `"none"` | `none` | Converged on Rust backend; all table lookups within bounds. |
| `";".join(flags)` | e.g. `ab.FAR;fan.Nc` | Converged on Rust backend under `strict=False`; listed axes/tables extrapolated within the soft band. |
| `"unchecked"` | `unchecked` | Converged on pyCycle backend (pyCycle does not report extrapolation). |
| `None` | `` (blank) | Row did not converge. |

Rules for consumers:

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
  - Expanded `DesignInputs` and off-design grid vs. pyCycle at `atol=1e-7` (`err_on_non_converge=True`, same gas table):
    - Defaults, plus one-at-a-time variations: `fn_target` (4000, 8000, 14000, 20000), `mil_Tt4` (2700, 2900, 3300), `max_Tt7` (3000, 3300, 3650, 3800), `fan_PR` (3.3, 3.7, 4.5, 4.9), `hpc_PR` (5.0, 5.8, 7.2, 8.0), `fan_eff` (0.84, 0.92), `hpc_eff` (0.82, 0.90), `hpt_eff` (0.84, 0.92), `lpt_eff` (0.85, 0.93), `HPX` (100, 250, 500), `hpc_cool1_frac_W` (0, 0.08), `bld3_cool3_frac_W` (0.05, 0.15), `LP_Nmech` (8000, 12000), `HP_Nmech` (12000, 16000), `ram_recovery` (0.95, 1.0), `bypass_duct_dPqP` and `mixer_duct_dPqP` (0, 0.04), `burner_eff_ref` (0.95, 1.0), `ab_eff_ref` (0.8, 1.0), `ab_eff_B` (0, 2).
    - ~48 seeded Latin hypercube samples over `fn_target` 6000-16000, `mil_Tt4` 2850-3250, `max_Tt7` 3200-3650, `fan_PR` 3.6-4.6, `hpc_PR` 5.6-7.4, `fan_eff` 0.86-0.92, `hpc_eff` 0.84-0.90, `hpt_eff` 0.86-0.92, `lpt_eff` 0.87-0.93, `HPX` 0-300, `hpc_cool1_frac_W` 0.03-0.07, `bld3_cool3_frac_W` 0.08-0.14.
    - Corner `fan_PR=4.6, hpc_PR=7.4` (pyCycle fails from a cold start; report what Rust does).
    - Off-design: ~6 designs (including `HPX=250`, a small engine, high PR, and low PR) at dry and wet, full and part power, 5,000, 15,000, 20,000, and 25,000 ft, hot and cold `dTs`.
    - Pass criteria: core columns, corrected flows and speeds, `size:*` scalars, `eta_burner`, `eta_ab`, `FAR_ab`, and `A8` match to `< 1e-6`. Report worst error per column with its point. List every point where only one solver converges. Explain any point where both converge to different roots without loosening tolerance. Never use an unconverged pyCycle point as a reference.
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
| Missing `cycle_solver` wheel | Raise `ImportError` pointing to CI wheel artifact or local `maturin build` | Silent fallback to `pycycle` | Hides broken environments and makes solver comparisons unreliable |
| Missing `cycle_solver` wheel | Same as above | Suggest `pip install cycle-solver` | Name is internal and unpublished on PyPI |
| `Engine.prob` on Rust | `@property` raising `AttributeError` | Return `None` or a fake shim object | `None` causes confusing downstream errors; a shim recreates OpenMDAO coupling |
| `Deck.off_table` tokens | Explicit `"none"` / flags / `"unchecked"` / `None` (blank) | Empty string `""` for in-bounds | `Deck._parse_csv_column()` collapses `""` to `None`, making in-bounds indistinguishable from unconverged |
| Custom `CycleSpec` on Rust | Raise `NotImplementedError` | Silent fallback to `pycycle` | Violates explicit backend selection |
| Dependency handling | Keep `uv sync` pure Python through Wave 3 | Require Rust or bundle wheel in Wave 2 | Breaks pure-Python contributors before the Wave 4 default switch |

## Trade-off Analysis

- **Small upfront protocol vs. faster Wave 2 coding:** Adding `src/f404/backend.py` and converting `verify.py` adds a thin abstraction layer now, but keeps Wave 3 (`f404.studio`, calibration) and Wave 4 (CLI, default flip) from rewriting `problems.py` callers twice.
- **Explicit `off_table` string tokens vs. extra boolean column:** Four unambiguous tokens (`"none"`, `";"`-joined flags, `"unchecked"`, blank/`None`) fit inside one column with exact CSV round-trips and keep legacy decks readable.
- **Expanded `DesignInputs` grid cost:** Running the full grid takes longer than `v0.11.0` replay alone, so CI runs a small subset while the full seeded grid runs on demand with its summary table and seed committed.

## Consequences

**Easier:**
- Callers can select `solver="rust"` without breaking `pycycle` users or `uv sync`.
- `verify.py` runs identically on both backends without reaching into OpenMDAO internals.
- `Deck` CSV files distinguish in-bounds, extrapolated, unchecked, and unconverged rows losslessly.
- Missing-wheel and missing-table failures give actionable errors with no silent fallback.

**Harder:**
- Both backends must maintain identical column names, exception semantics, and `off_table` token rules until `om-pycycle` becomes optional in Wave 4.
- Contributors running `solver="rust"` locally before Wave 4 must download a CI wheel artifact or build `solver/` with `maturin` and generate `.gtgas`.

## Action Items

1. [ ] Review and accept ADR-0016 (Wave 2a, this PR).
2. [ ] Open Wave 2b PR after acceptance: deferred PR #109 nits, generic components, `src/f404/backend.py`, `verify.py` migration, `benchmarks/n3_turbofan/`, `benchmarks/f404/` (`v0.11.0` + expanded `DesignInputs`/OD grid + totals + deliberate breakage), and `solver_ci.yml` wheel artifact upload and parity job.
3. [ ] Wave 3: move `f404.studio` and ADR-0012 calibration onto `SolverBackend`, and replace `openmdao.utils.units` in `src/f404/studio/sensitivities.py`.
4. [ ] Wave 4: CLI/sweeps/decks on Rust, flip default solver, embed `_cycle_core` in platform-specific `f404` wheels, and make `om-pycycle` optional (`f404[pycycle]`).
