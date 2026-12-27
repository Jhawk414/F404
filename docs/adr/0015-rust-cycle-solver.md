# ADR-0015: Rust cycle solver and multi-wave migration plan

**Status:** Accepted. Waves 1 to 4 are done except the v0.12.0 release: Rust is the default solver ([ADR-0019](0019-rust-solver-packaging.md)).
**Date:** 2026-12-25
**Deciders:** @Jhawk414
**Issues:** Related: [#106](https://github.com/Jhawk414/F404/issues/106).
**Builds on:** [ADR-0005](0005-public-python-api.md), [ADR-0008](0008-package-identity-and-pycycle-vendoring.md), [ADR-0010](0010-multi-topology-cycle-spec.md), [ADR-0011](0011-f404-studio.md), [ADR-0012](0012-calibration-fitter.md), [ADR-0014](0014-combustion-efficiency.md).

## Context

`f404` runs on `om-pycycle` 4.4.1 and OpenMDAO ([ADR-0008](0008-package-identity-and-pycycle-vendoring.md)). That dependency costs most of our wall-clock time on sweeps, studies, and calibration:

- On the committed 792-point F404 decks (`v0.11.0`), `om-pycycle` takes 10.5 min dry and 17.7 min wet (logged run on a shared machine with retries; ~545 ms/point on 48 easy points in a like-for-like run).
- Profiling pyCycle's `simple_turbojet` 3-point model (338 ms total) puts only 2% of self time in element equations. Gas table lookups take 25%, Jacobian assembly 23%, data movement and scaling 16%, other framework work 15%, and linear algebra 12%. Nested solvers inside each flow station drive most of that cost.
- Eleven files under `src/f404/` import OpenMDAO or pyCycle directly, `verify.py` reads `engine.prob` without importing OpenMDAO, and `CycleSpec` ([ADR-0010](0010-multi-topology-cycle-spec.md)) uses OpenMDAO paths.

At the same time, every feature already shipped in `f404` must remain intact when the migration finishes:

- `f404.studio` parametric studies, sessions, sensitivities, and plots ([ADR-0011](0011-f404-studio.md)).
- The weighted least-squares calibration fitter ([ADR-0012](0012-calibration-fitter.md)).
- The CLI (`design`, `sweep`, `verify`, `compare`, and YAML runs).
- A public API that people and agents can use for design studies without a compiler.
- Exact gradients of any output with respect to any input.
- Structured, fail-fast errors for bad inputs, off-table lookups, and unconverged solves.

A local feasibility study (24 Dec 2026, Apple M5, `om-pycycle` 4.4.1 on `AIR_JETA_TAB_SPEC`, Rust 1.100.1) tested replacing OpenMDAO's nested solves with a single flat Newton loop over a traced op tape with dual-number automatic differentiation. That study reproduces the committed v0.11.0 F404 decks and pyCycle's tabular example cycles, including NASA's N+3 geared turbofan, at 5,000x to 17,000x higher speed. The feasibility numbers used in this ADR are recorded inline below.

Matching pyCycle on the same gas table is **verification**, not **validation**. It shows that the new solver reproduces pyCycle's equations and numerics; it does not show that the F404 model matches real engine test data.

## Decision

### 1. Solver architecture and API language

Build a pure Rust numerical core (`cycle-core`) paired with a Python tracing and component API (`cycle_solver`) exposed through PyO3 and `maturin` (`cycle-py`, `abi3-py39`).

- **One-pass trace, flat Newton solve.** Components, engine topologies, and control schedules are plain Python functions that record arithmetic, table lookups, static-state inversions, and limit checks into a flat op list (`Program`). Rust executes that list with either `f64` or forward-mode dual numbers (`Dual<N>`), assembling an exact Jacobian and solving all balances in one damped Newton loop with partial-pivoted LU factorization. Ops that no balance depends on (such as station statics and stall margin) run once after convergence.
- **Exact total derivatives.** For any converged cycle satisfying $R(x, u) = 0$, the implicit function theorem gives:

  $$\frac{dy}{du} = y_u - y_x R_x^{-1} R_u$$

  `Program` plans chunked dual-number sweeps (16 lanes when seeds fit in one pass, otherwise 8 lanes running only ops reachable from each chunk's seeds). One extra factorization and back-substitution yield gradients of any named outputs with respect to any inputs, including flight conditions, component sizes, and tunable schedule parameters. `through_design()` chains sizing sensitivities into off-design points.
- **No compiler required to define engines.** Users and agents write new components, cycles, and schedules in Python. Python `if` branching on a traced scalar raises `TypeError` immediately because a trace freezes branches; schedules use `maximum()` or 1-D lookup tables instead.
- **Production hardening over the feasibility prototype:**
  - `#![forbid(unsafe_code)]` in `cycle-core`. Use safe typed scratch buffers for `Dual<N>` instead of raw pointer casts.
  - No global mutable table singleton. Each `Program` owns `Arc<GasTable>` and `Arc<AtmosphereTable>`, so one process can compare two gas tables side by side (needed for [#106](https://github.com/Jhawk414/F404/issues/106)).
  - PyO3 maps `cycle_core::SolveError` directly to Python `SolveError(RuntimeError)` with unbounded strings and typed attributes (`.code`, `.component`, `.variable`, `.value`, `.lo`, `.hi`, `.reason`, `.iterations`, `.residual`).
  - `Program::finish()` checks residual/unknown counts, valid variable indices, and dead inputs.
  - Every component declares physical limits with `require()` so invalid values (such as compressor efficiency 1.2) fail immediately.
  - Off-design solves automatically retry from the design-point guess if an initial/warm-start guess fails to converge.
  - `transient.rs` (adaptive TR-BDF2) is deferred to Wave 5 so Wave 1 stays small.

#### Off-table and extrapolation policy

Separate hard domain errors from the soft extrapolation band:

- **Hard domain errors (always raise `SolveError`):** `P`, `T`, `h`, or `S` outside the gas table; altitude outside the atmosphere table; `MN` outside `[0, 5]`; `dTs` outside `[-200, 200] R`; non-positive flow area; choked subsonic statics; any component `require()` violation; and `FAR > far_extrap_limit` (default `0.068`, stored in the `.gtgas` header).
- **Soft extrapolation band:** component map axes outside their tabulated bounds, and `FAR` in `(far_table_max, far_extrap_limit]` (for `AIR_JETA_TAB_SPEC`, `(0.05, 0.068]`).

Behavior inside the soft extrapolation band is controlled by `strict: bool`:

- `strict=True`: raises `SolveError(code="off_map")` naming the component, axis/variable, value, and table bounds.
- `strict=False`: linearly extrapolates within the soft band and sets structured off-table flags (bitmask in Rust, decoded axis/table names on `Solution.off_map`).

API and `Deck` defaults:

- The **DESIGN sizing point** runs with `strict=True`. The **SLS max-AB anchor** solved inside `design()` uses the off-design policy (`strict=False` with flags recorded), because the default engine reaches `FAR = 0.0499` at SLS max AB and small perturbations (`max_Tt7 = 3600–3650 R`, `FAR = 0.0503–0.0513`) would otherwise fail sizing and calibration studies.
- `run_point()` and `sweep()` default to `strict=False` (covering the 32 off-table rows in the `v0.11.0` decks: 31 wet rows past `FAR = 0.05` and 1 dry row off the fan speed map) and record flagged axes/tables in an `off_table` column (semicolon-separated names, empty when in-bounds on Rust decks). Because pyCycle does not report extrapolation, ADR-0016 must distinguish "not checked" on pyCycle decks from "in-bounds" on Rust decks. `strict=True` is opt-in for callers that forbid extrapolation.
- Wave 1b tests both modes: `strict=True` raising `SolveError(code="off_map")`, and `strict=False` converging with populated `off_map` flags.

### 2. Boundary with `src/f404/`

Eleven files in `src/f404/` import OpenMDAO or pyCycle directly, and `verify.py` reads `engine.prob` without importing OpenMDAO (12 files touching OpenMDAO state total):

| Layer | Files | Current coupling |
|---|---|---|
| pyCycle backend (6) | `engine_model.py`, `mp_cycle.py`, `problems.py`, `sweep_utils.py`, `sweep_full_envelope.py`, `printer.py` | OpenMDAO `Problem`/`ExplicitComponent`, pyCycle elements, `BalanceComp`, unit conversions |
| Consumers / orchestration (6) | `cycle_spec.py`, `cli.py`, `verify.py`, `studio/session.py`, `studio/sensitivities.py`, `studio/calibration.py` | `om.Problem` annotations/reads (`verify.py` reads `engine.prob`), `om.AnalysisError`, `openmdao.utils.units`, raw OpenMDAO path strings |

Wave 1 leaves all twelve files untouched. Before Wave 2 opens, a follow-up **ADR-0016 (Solver Backend Contract)** will specify:

- What `solver="rust"` does when given a custom `cycle=` (`CycleSpec` without a Rust builder raises a clear error and never falls back silently to pyCycle).
- How consumers and `verify.py` read outputs without `engine.prob` (not exposed on the Rust backend).
- How raw OpenMDAO paths passed to `f404.studio` or `calibrate()` are rejected on the Rust backend in favor of solver-neutral names.
- How `CycleSpec` ([ADR-0010](0010-multi-topology-cycle-spec.md)) continues to drive the pyCycle comparison backend unchanged.
- How `off_table` distinguishes "not checked" (pyCycle decks, which do not report extrapolation) from "in-bounds" (Rust decks).
- Moving unit conversion out of `openmdao.utils.units` before `om-pycycle` becomes optional in Wave 4.

### 3. Crate layout, packaging, wheels, platforms, and CI

Place the solver under `solver/` as a standalone workspace with internal, replaceable names:

- Folder: `solver/`
- Rust workspace crates: `cycle-core` and `cycle-py` (both set `publish = false`)
- Python import package: `cycle_solver`

Keep these names out of data file formats and error messages, and define them in as few places as practical. Do not publish or reserve any package name on PyPI or crates.io.

```text
solver/
├── Cargo.toml
├── Cargo.lock
├── rust-toolchain.toml         # Pinned Rust 1.100.1
├── pyproject.toml              # maturin build config, abi3-py39, own version
├── LICENSE-APACHE              # Apache 2.0 + notice for pyCycle-derived equations
├── crates/
│   ├── cycle-core/             # Pure Rust, #![forbid(unsafe_code)]
│   └── cycle-py/               # Thin PyO3 bindings (abi3-py39, extension-module)
├── python/cycle_solver/        # Tracer, generic components, table loaders, examples
└── tests/                      # Unit, parity, derivative, and fail-fast tests
```

Packaging, install path, and platform policy:

- **Wave 1 isolation.** `solver/` owns its own `pyproject.toml`, lock file, version, `rust-toolchain.toml`, and license/attribution files. Leave root `pyproject.toml` and `uv.lock` untouched until Wave 4. The only root packaging change allowed in Wave 1b is adding `prune solver` and `prune benchmarks` to `MANIFEST.in` so `setuptools-scm` does not pull them into the F404 sdist; Wave 1b verifies neither the root sdist nor the root wheel contains `solver/` or `benchmarks/`.
- **Install path across waves.**
  - Wave 1b: standalone `solver/` package built locally with `maturin` or installed from CI wheel artifacts; root `f404` stays pure Python and `uv sync` does not require Rust.
  - Waves 2–3: prebuilt `cycle_solver` wheels from CI artifacts (or local editable build with Rust for contributors); `f404` remains installable without Rust using the default `pycycle` backend.
  - Wave 4 (default switch): ship a **platform-specific `f404` wheel** embedding the compiled extension inside `f404` via `maturin` (`abi3-py39`, no second PyPI name needed). End users install with `pip install f404` and need no Rust compiler; source builds (`uv sync` on `main`) require Rust from Wave 4 onward.
- **Wheels and Python versions.** Build `abi3-py39` wheels with `maturin` and PyO3 so one wheel per OS/arch covers Python 3.9 and up (`f404`'s declared `requires-python = ">=3.9"`). Prebuilt wheels mean end users never need a Rust compiler.
- **Supported platforms.** Linux (`x86_64`, `aarch64`), macOS (`arm64`, `x86_64`), and Windows (`x86_64`). Windows builds were only cross-compiled in the feasibility study, so Wave 1b CI must build, install into a clean venv without Rust, and test wheels natively on Linux, macOS, and Windows.
- **Local toolchain hygiene.** Pin Rust `1.100.1` in `solver/rust-toolchain.toml`. Contributors without a system Rust install can place a local toolchain in `.toolchains/` (`RUSTUP_HOME`, `CARGO_HOME`, `--no-modify-path`). Add `.toolchains/` and `target/` to `.gitignore` before installing, and delete `.toolchains/` when a worktree is removed.
- **CI workflow split.** Add `.github/workflows/solver_ci.yml` running `cargo test --workspace`, `maturin build --release`, and clean-venv wheel tests on `ubuntu-latest`, `macos-latest`, and `windows-latest` (including a Python 3.9 install check on Linux). Update `.github/workflows/f404_test_workflow.yml` path filters to exclude `'!solver/**'` and `'!benchmarks/**'` so solver-only PRs skip the existing F404 test workflow while mixed PRs run both. Once `solver="rust"` exists in Wave 2, add an F404 backend parity job to `solver_ci.yml` so a solver-only PR cannot break the F404 backend untested.

Rust dependency justification (kept intentionally minimal):

| Crate | Workspace member | Why it is needed |
|---|---|---|
| `serde` | `cycle-core` | Typed deserialization for gas-table metadata header, atmosphere splines, and component maps |
| `serde_json` | `cycle-core` | JSON parsing for metadata header, atmosphere files, and map files |
| `sha2` | `cycle-core` | Pure-Rust SHA-256 verification of `.gtgas` payload bytes on load (`#![forbid(unsafe_code)]`) |
| `pyo3` (`abi3-py39`, `extension-module`) | `cycle-py` | Python extension module and typed `SolveError` mapping |
| `numpy` | `cycle-py` | Zero-copy 2-D/3-D NumPy arrays for `solve_many()` and `totals()` |

### 4. Gas table, atmosphere, and component map storage

Load all thermodynamic tables and maps from files. Never hard-code grid dimensions (`OpenMDAO/pyCycle#135` proposes a finer grid, tracked in [#106](https://github.com/Jhawk414/F404/issues/106)).

- **Gas table (`.gtgas`).** Versioned binary format, independent of solver package names:
  1. Magic bytes: `GTGA` (4 bytes).
  2. Format version: little-endian `u32`.
  3. Header length: little-endian `u32`.
  4. UTF-8 JSON header containing: source library name and pinned version (for example `om-pycycle` `4.4.1`), `source_sha256` (hex digest of the source data), `payload_sha256` (hex digest of the raw binary payload bytes), grid sizes `(n_far, n_p, n_t)`, ordered property names (`["h", "S", "gamma", "Cp", "Cv", "rho", "R"]`), units metadata, `far_extrap_limit`, and Apache 2.0 attribution string.
  5. Payload: little-endian `f64` arrays for `FAR`, `P`, `T`, followed by flattened `[n_far][n_p][n_t][n_props]` values.
  - Conversion from `om-pycycle` preserves `float64` values bit-for-bit; Wave 1b tests round-trip equality.
  - Loader verifies `payload_sha256` against the raw payload bytes and validates exact byte length, strictly increasing axes, finite values, and supported format version. A corrupted or modified finite `f64` fails to load.
  - Table semantics match pyCycle 4.4.1 / OpenMDAO `slinear` trilinear interpolation (Apache 2.0). Temperature inversions for `h(T)` and `S(T)` are exact because the tables are piecewise linear.
- **Atmosphere table (`.json`).** Versioned JSON schema holding `US1976` altitude knots and piecewise-cubic coefficients (`T_c`, `P_c`) so the Rust core does not depend on SciPy at runtime. Validated on load for finite values and consistent knot/segment counts.
- **Component maps (`.json`).** Versioned JSON schema holding map type (`compressor` or `turbine`), defaults, named axes (`NcMap`/`RlineMap` or `NpMap`/`PRmap`), 2-D tables (`WcMap`/`effMap`/`PRmap` or `WpMap`/`effMap`), optional `RlineStall`, and Apache 2.0 attribution. Validated on load for monotonic axes, finite values, and matching array shapes.
- **Do not commit the 12.3 MB full table.** Generate `.gtgas` from pinned `om-pycycle` `4.4.1` for benchmarks.
- **Test-only fixture policy.** A small synthetic or cut-down fixture (<50 KB) may be committed for Rust unit tests and clean-wheel smoke tests only. Label it as test-only, carry Apache 2.0 attribution if cut from pyCycle, never fall back to it silently (missing table raises an error explaining how to generate one), and never cite it for accuracy claims. All accuracy claims must run both solvers on the full table.
- **Coarse table check in CI.** `om-pycycle` 4.4.1 also ships a 505 KB `air_jetA_coarse.pkl` (`15 x 30 x 20`). Wave 1b/2 CI may use it as a second same-table check alongside the synthetic fixture.

### 5. pyCycle retention, `benchmarks/`, and default-switch gate

Keep `om-pycycle` as a comparison solver in a dedicated `benchmarks/` directory at the repository root. Every benchmark runs both solvers on the exact same gas table, records machine/thread/method details, and preserves pyCycle's Apache 2.0 attribution.

Benchmark progression:

1. `benchmarks/simple_turbojet/` (Wave 1b): `DESIGN`, `OD0`, `OD1`, and additional off-design points, total derivatives vs. `compute_totals()` plus central finite differences, timings, and structured failure showcase.
2. `benchmarks/n3_turbofan/` (Wave 2): NASA N+3 geared turbofan (4 coupled points, 35 unknowns), giving the same NPSS-anchored reference topology used in the pyCycle journal paper.
3. `benchmarks/f404/` (Wave 2): F404 dry and wet parity against the committed `v0.11.0` decks (1,584 rows).
4. Remaining tabular `example_cycles/` (Wave 5): `electric_propulsor`, `ab_turbojet`, `single_spool_turboshaft`, `multi_spool_turboshaft`, `hbtf`, and `mixedflow_turbofan`.

The production table is `AIR_JETA_TAB_SPEC` from pinned `om-pycycle==4.4.1` until [#106](https://github.com/Jhawk414/F404/issues/106) and `OpenMDAO/pyCycle#135` land.

Default-switch gate (must pass before Wave 4 flips the default solver to Rust):

- N+3 matches pyCycle on the same gas table to `< 1e-6` relative error; totals match `compute_totals()` to `< 1e-6`.
- F404 dry and wet parity passes against both the `v0.11.0` baseline (verified in Wave 2) and the current `main` F404 model and gas table at switch time (covering [#8](https://github.com/Jhawk414/F404/issues/8), [#25](https://github.com/Jhawk414/F404/issues/25), and any `OpenMDAO/pyCycle#135` table update):
  - **Committed deck comparison:** `< 3e-5` relative error on non-exempt columns (deck Newton tolerance produces up to `1.4e-5` on `Fn` and `BPR` across 202 of 1,480 rows, and `2.1e-5` on `ab_dPqP`), `< 1e-4` on stall margins and R-line, with `Ps9` exempt (exact ambient in Rust vs. ~7 ppm tolerance drift in pyCycle deck rows).
  - **Tight-tolerance pyCycle comparison (`atol=1e-7`, `rtol` effectively off, same gas table):** `< 1e-6` relative error on core columns (typical `~1e-8`). pyCycle dry residuals stall near `1e-8` at `atol=1e-11`, whereas `atol=1e-7` converges across tested points and agrees with Rust to `~1e-10`.
- Automatic design-point retry converges wherever pyCycle converges across a sampled set of `DesignInputs`.
- Full `f404.studio`, ADR-0012 calibration, CLI (`design`, `sweep`, `verify`, `compare`, YAML runs), and deck tests pass on the Rust backend.
- Clean wheels build, install without Rust, and pass tests on Linux, macOS, and Windows.
- `om-pycycle` remains installable as an optional extra (`f404[pycycle]`).

### 6. Five-wave roadmap and exit criteria

| Wave | Scope | Exit criteria |
|---|---|---|
| **Wave 1a (this PR)** | ADR-0015 (`docs/adr/0015-rust-cycle-solver.md`, status `Proposed`), docs-only PR. | ADR reviewed and accepted before Wave 1b opens. |
| **Wave 1b** | `solver/` (`cycle-core`, `cycle-py`, `cycle_solver`), `.gtgas`/atmosphere/map loaders with `payload_sha256` verification, `simple_turbojet` end-to-end (design, OD, exact totals, structured errors, `strict=True`/`False`), `benchmarks/simple_turbojet/`, `solver_ci.yml`, `prune solver` and `prune benchmarks` in `MANIFEST.in`, `.gitignore` + `solver/rust-toolchain.toml`. | Turbojet matches pyCycle on same gas table (`< 1e-6`, target `~1e-9`); totals match `compute_totals()` (`< 1e-8`) and central FD; `strict=True` raises `SolveError(code="off_map")` and `strict=False` sets `off_map` flags; all bad-input/unconverged cases raise structured errors; clean wheel installs and passes on Linux/macOS/Windows without Rust; root sdist/wheel exclude `solver/` and `benchmarks/`; existing F404 tests and `f404 verify` pass unchanged. |
| **Wave 2** | Prerequisite: **ADR-0016 (Solver Backend Contract)**. `benchmarks/n3_turbofan/` (4 coupled points, 35 unknowns); F404 design and OD (dry and wet: `EfficientCombustor`, Kumar AB loss, HPX, bleeds, mixer, variable nozzle) behind selectable `solver="rust"`; automatic design-point retry; F404 parity job in `solver_ci.yml`; `benchmarks/f404/` against `v0.11.0` decks and tight-tolerance pyCycle. | ADR-0016 accepted; N+3 matches pyCycle (`< 1e-6`) and totals (`< 1e-6`); F404 matches all 1,480 converged `v0.11.0` deck rows (`< 3e-5` non-exempt columns, `< 1e-4` stall margins/R-line, `Ps9` exempt) and tight-tolerance pyCycle (`atol=1e-7`, `< 1e-6` core columns); Rust converges wherever pyCycle converges on a sampled `DesignInputs` grid; `pycycle` stays default with zero behavior change. |
| **Wave 3** | Solver-agnostic backend boundary across `src/f404/` (including `verify.py`); `f404.studio` (`DesignStudy`, session replacement, `jacobian()` via Rust `totals()`/`through_design()`, ADR-0012 calibration fitter) running natively on Rust. | `tests/studio_test.py` and `tests/calibration_test.py` pass on Rust; Jacobians and calibration fits match pyCycle baseline; OpenMDAO/pyCycle imports live only in the pyCycle backend. |
| **Wave 4** | CLI (`design`, `sweep`, `verify`, `compare`, YAML runs) with `--solver rust\|pycycle`; multithreaded sweeps and deck generation; platform-specific `f404` wheel embedding `_cycle_core` (`abi3-py39`); **flip default solver to Rust**; make `om-pycycle` optional (`f404[pycycle]`); finalize full gas-table shipping choice. | `f404 verify` passes on Rust default; parity gate passes against both `v0.11.0` and current `main` model/table; full dry/wet decks regenerate in `< 1 s`; CLI/sweep/deck tests pass without `om-pycycle` installed; cross-platform wheels verified on Linux/macOS/Windows. |
| **Wave 5** | Remaining 6 tabular `example_cycles/` benchmarks; second first-party engine topology; throttle transients (adaptive TR-BDF2); finer CEA gas table ([#106](https://github.com/Jhawk414/F404/issues/106) / `OpenMDAO/pyCycle#135`). | All 7 tabular `example_cycles/` pass parity benchmarks; transients match SciPy `Radau` and energy conservation; second topology works end-to-end; finer table verified under [#106](https://github.com/Jhawk414/F404/issues/106). |

## Feasibility Study Evidence (Inline Record)

All numbers below come from a local study run on an Apple M5 (macOS), Python 3.12, `om-pycycle` 4.4.1 on `AIR_JETA_TAB_SPEC`, and Rust 1.100.1.

### Turbojet 3-point benchmark (`DESIGN`, `OD0`, `OD1`, cold guesses)

Worst relative error vs. pyCycle on station values was `1.1e-9` for every compiled and Python baseline.

| Solver | Cold 3-point time | Warm 3-point time | Notes |
|---|---:|---:|---|
| pyCycle 4.4.1 | 338 ms | n/a | Includes per-iteration static states and stall margins |
| Plain Python (flat Newton) | 12.2 ms | n/a | 28x faster than pyCycle before compilation |
| Python + Numba | 149 us | n/a | 6.6 s first-use JIT compile |
| C (complex step) | 89 us | 56 us | 2x cost for complex-step derivatives |
| Composed Python on C++ core | 47 us | n/a | 2 us overhead over pure C++ |
| C++ | 45 us | 30 us | Template dual numbers |
| Rust | 44 us | 27 us | Generic `Dual<N>` |

### F404 `v0.11.0` decks (792 points dry, 792 points wet)

| Metric | Dry | Wet |
|---|---:|---:|
| pyCycle (logged run, shared machine + retries) | 10.5 min | 17.7 min |
| Rust composed core, 1 thread | 85 ms | 85 ms |
| Rust composed core, 10 threads | 14 ms | 14 ms |
| Points converged (pyCycle / Rust) | 772 / 790 | 708 / 784 |
| Worst relative diff vs. deck (stall margin; typical `~1e-8`) | `4.1e-5` | `5.5e-5` |

All 1,480 points converged in the committed `v0.11.0` decks matched. `Ps9` was excluded from the diff because some pyCycle deck rows sit 7 ppm from ambient due to looser tolerances, while the new solver sets `Ps9` equal to ambient by definition. Of 94 extra points converged by the new solver, 8 lie inside every table and 86 are flagged as extrapolated. Thirty-one wet rows converged by pyCycle exceed the table's 0.05 FAR limit (known from [ADR-0014](0014-combustion-efficiency.md) and `OpenMDAO/pyCycle#133`); the new solver flags each one. Ten of the 1,584 deck points did not converge in the study.

### Example cycles and NASA N+3 (same gas table, 1 thread)

| Engine | Points | Values | Worst diff | pyCycle | New solver | Speedup |
|---|---:|---:|---:|---:|---:|---:|
| `electric_propulsor` | 2 | 72 | `1.1e-9` | 0.33 s | 0.04 ms | 8,500x |
| `ab_turbojet` | 11 | 840 | `4.2e-9` | 5.4 s | 0.33 ms | 17,000x |
| `single_spool_turboshaft` | 3 | 220 | `5.9e-7` | 1.4 s | 0.13 ms | 10,000x |
| `multi_spool_turboshaft` | 2 | 352 | `5.9e-7` | 1.4 s | 0.14 ms | 9,800x |
| `hbtf` | 3 | 538 | `7.9e-7` | 2.7 s | 0.28 ms | 9,600x |
| `mixedflow_turbofan` | 2 | 387 | `1.1e-9` | 1.6 s | 0.23 ms | 6,800x |
| NASA N+3 (`N3_MDP_verif`) | 4 coupled | 752 | `2.3e-7` | 5.7 s | 1.1 ms | 5,200x |

The two `wet_*` examples require water in the gas, which `AIR_JETA_TAB_SPEC` cannot represent.

### Total derivatives vs. OpenMDAO `compute_totals()`

| Check | Size | Worst diff (rel. to row max) | pyCycle | New solver |
|---|---:|---:|---:|---:|
| Turbojet | 9 x 10 | `7e-11` | 36 ms | 0.04 ms |
| F404 max AB | 14 x 12 | `1.1e-9` | 111 ms | 0.12 ms |
| NASA N+3 (4 coupled points) | 9 x 6 | `2.3e-7` | 168 ms | 0.28 ms |

Gradients of 14 F404 outputs with respect to 5 flight and throttle inputs over a 792-point deck took 23 ms on one thread. Wrapping the solver in a thin OpenMDAO `ExplicitComponent` for a coupled single-engine aircraft sizing optimization matched pyCycle's 79 SLSQP iterations and optimum to `4e-9` in 0.11 s instead of 28.9 s.

### Gas table resolution vs. CEA

`AIR_JETA_TAB_SPEC` pressure points sit 16% apart; linear interpolation in pressure introduces up to 0.5% error in pressure terms. Comparing pyCycle tabular mode against pyCycle CEA mode:

| Engine | Shipped table | 8x finer table |
|---|---:|---:|
| NASA N+3 | 5.0% | 0.03% |
| `hbtf` | 2.0% | 0.03% |
| `mixedflow_turbofan` | 0.7% | 0.02% |
| `multi_spool_turboshaft` (small net thrust) | 14% | 0.26% |

On the F404, refining the table shifted bypass ratio by 1.0–1.5%, stall margin by up to 0.9%, and thrust/TSFC by up to 0.4%. Addressing grid spacing belongs to [#106](https://github.com/Jhawk414/F404/issues/106) and `OpenMDAO/pyCycle#135`, not Wave 1.

### Transients (Wave 5 reference)

On an F404 chop-and-slam mission (600 s, assumed spool inertias LP = 3.5, HP = 1.5 slug·ft²), adaptive TR-BDF2 ran in 14 ms (0.16% thrust error) or 33 ms (0.03% thrust error), versus 614 ms for a fixed 0.05 s step. Energy balance matched the integral of net shaft power to 2 ppm, and turbojet transients matched SciPy `Radau` to `9.6e-8`.

### Reproducing the baseline numbers in Wave 1b+

1. Install a local Rust 1.100.1 toolchain under `.toolchains/` (`RUSTUP_HOME`, `CARGO_HOME`, `--no-modify-path`) and Python 3.12 with `om-pycycle==4.4.1`.
2. Export `AIR_JETA_TAB_SPEC`, US1976 atmosphere splines, and component maps from installed `om-pycycle` into `.gtgas` and `.json` using `benchmarks/export_pycycle_data.py`.
3. Run `benchmarks/simple_turbojet/benchmark.py` (Wave 1b), `benchmarks/n3_turbofan/benchmark.py` (Wave 2), and `benchmarks/f404/benchmark.py` (Wave 2) to regenerate parity, derivative, timing, and error tables on the same gas table.

## Options Considered

### API language and binding

| Option | Clean wheel build | Incremental build | Call overhead | User needs compiler? | Impact on `f404.studio` / CLI |
|---|---:|---:|---:|---|---|
| **A: Rust core + Python tracer via PyO3/maturin (`abi3-py39`) (chosen)** | 10.9 s | 2.3 s | 25 ns | No (prebuilt wheel) | Preserves Python API, `f404.studio`, ADR-0012, and OpenMDAO coupling |
| B: Pure Rust API | ~3–5 s | ~1–2 s | 0 ns | Yes (to define new engines) | Requires rewriting `f404.studio`, calibration, CLI, and plotting or maintaining two APIs |
| C: Rust `cdylib` C ABI + `ctypes`/`cffi` | 0.6–0.7 s | 0.6–0.7 s | 50–60 ns | No (prebuilt wheel) | Loses PyO3 type safety, direct `SolveError` mapping, and zero-copy NumPy; needs manual FFI marshalling |

Because one engine design takes 11–18 us, 25 ns vs. 60 ns call overhead is irrelevant. Option A keeps Python authoring friction low for users and agents while confining performance-critical numerics and safety checks to Rust.

### Core implementation language

| Dimension | Rust | C++ | C | Python + Numba |
|---|---|---|---|---|
| Cold / warm 3-pt turbojet | 44 / 27 us | 45 / 30 us | 89 / 56 us | 149 us (6.6 s JIT) |
| Exact derivatives | Generic `Dual<N>` | Templates | Complex step (2x time) | Limited AD ergonomics |
| Array bounds violation | Stops with message | Wrong answer | Wrong answer | Raises |
| Pointer to moved memory | Will not compile | Wrong answer | Undefined behavior | N/A |
| Ignored error result | Compiler warning | Silent | Silent | N/A |
| Forgotten struct field | Will not compile | Prints NaN | Prints NaN | N/A |
| Toolchain size | ~473 MB | System compiler | System compiler | pip wheel |

Four newcomer mistakes were tested in the study: Rust blocked two at compile time, warned on one, and stopped the fourth at runtime. C and C++ compiled all four without warnings.

### Full gas-table distribution (Wave 4 decision)

Wave 4 will pick one strategy once `om-pycycle` becomes optional. This ADR records the options without locking Wave 4 prematurely:

| Option | Install UX | Repo bloat | Wheel size | Offline support | Integrity |
|---|---|---|---|---|---|
| Bundle `.gtgas` inside main wheel | Single `pip install` | None if built in CI | +10.8 MB zlib-9 (~12.3 MB raw; xz ~8.8 MB). Proposed `#135` table is ~25 MB raw (~17 MB in a wheel) | Yes | Signed in wheel |
| Separate optional data wheel | `pip install f404[data]` or auto-dep | None | Main wheel stays <300 KB | Yes | Signed in wheel |
| GitHub Release asset downloaded on demand | First-run fetch | None | Main wheel stays <300 KB | After cache | Verified by SHA-256 |
| Local generator requiring `om-pycycle` | Two-step setup | None | Smallest | Only if `om-pycycle` installed | Verified by SHA-256 |

## Trade-off Analysis

- **PyO3 build cost vs. FFI safety:** Clean PyO3 builds take ~11 s (2.3 s incremental) vs. ~0.7 s for `ctypes`/`cffi`. That cost is paid only by CI and solver contributors, not wheel users, and eliminates raw pointer FFI, manual buffer lifetimes, and fixed-length C error string truncation.
- **Rust core vs. community-maintained pyCycle:** Moving off pyCycle as default brings in-house maintenance responsibility for thermo lookups, component equations, and Newton robustness. Keeping `om-pycycle` as an optional comparison backend and maintaining `benchmarks/` catches numerical regressions automatically.
- **Newton initial-guess sensitivity:** From random guesses, the study's flat Newton solver was less forgiving than pyCycle (turbojet 82% vs. 100%, F404 35% without fallback, N+3 283/300 vs. 16/16). Retrying from the design-point guess recovered 100% of sampled F404 ±25% failures, and using turbine exit pressure over ambient instead of turbine PR raised N+3 ±5% success from 58% to 100%. Automatic retry from the design-point guess is therefore a solver requirement, tested across sampled `DesignInputs` in Wave 2.

## Why Rust over C, C++ or a mix (2026-12-26)

The study behind this ADR timed C, C++ and Rust against each other on the turbojet only, and C++ against Rust on the F404 as well. This section closes that gap with a local feasibility study of all three languages on ten engine cases, for design studies and for off-design sweeps.

On one thread, C++ was fastest on 36 of 39 workloads. Rust took 6% longer in the median and at most 8%. C took 3% longer in the median and at most 7%. The tables below show 21 of the 39 workloads. The other 18 are design plus one off-design point, and sweeps that start each point from the last one, for each engine except N+3. These figures compare the study's cores. The solver F404 ships takes 14 to 19% longer than the study's C++ core. We keep Rust for its safety checks and tooling, and accept that cost.

### How it was kept fair

- Each language has a general solver core behind the same C interface. All three run the same operation list, traced once per engine in Python, with the same limits, derivative passes, Newton steps, tolerance and thread scheduling.
- C++ uses templates for the derivatives and Rust uses generics. C has derivative rules written by hand for each operation. The study's earlier C core used complex step, which doubled the cost of its derivatives.
- All three force the gas table lookups inline. Before that change, Rust trailed by 10 to 13%.
- Compilers and flags: Apple clang 21.0.0 with `-O3 -ffp-contract=off` for C (`gnu11`) and C++ (`c++17`), and rustc 1.100.1 (LLVM 23.1.5) with `opt-level = 3`, `lto = true` and `codegen-units = 1`. Each core is one compilation unit for the default CPU target. `rustc` never fuses a multiply and an add, so contraction is off in C and C++. Turning it on changed their times by -4% to +2% on the four engines tried.
- Before timing, all three gave bit-identical answers with the same Newton steps and the same failed points on each workload. They match pyCycle on the same gas table within `7.9e-7` on the seven example engines, `2.3e-7` on N+3, and `4.1e-5` dry and `5.5e-5` wet on the F404 `v0.11.0` decks (stall margin).
- Hardware: Apple M5 (4 performance and 6 efficiency cores), macOS 27.0.1. Times are medians of 30 repeats from two runs, with the language order rotated. They cover the solve only, on points that converge in all three.

### Design studies

500 random variants of pressure ratios, efficiencies, turbine temperature and thrust or power, each from the same baseline guess. Microseconds per point. N+3 solves its four points together, so it appears only here. The two F404 rows solve the same design.

| Engine | Converged | Newton steps | C, 1 thread | C++, 1 thread | Rust, 1 thread | C, 10 threads | C++, 10 threads | Rust, 10 threads |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `simple_turbojet` | 500/500 | 3.40 | 5.09 | 4.86 | 5.01 | 0.89 | 0.84 | 0.84 |
| `electric_propulsor` | 500/500 | 1.00 | 2.79 | 2.79 | 2.94 | 0.58 | 0.58 | 0.59 |
| `ab_turbojet` | 500/500 | 3.48 | 11.9 | 11.4 | 11.8 | 1.88 | 1.79 | 1.82 |
| `single_spool_turboshaft` | 500/500 | 3.69 | 10.0 | 9.59 | 9.98 | 1.59 | 1.48 | 1.53 |
| `multi_spool_turboshaft` | 500/500 | 3.88 | 27.1 | 26.2 | 27.5 | 4.20 | 4.08 | 4.26 |
| `hbtf` | 500/500 | 3.74 | 33.7 | 32.7 | 34.6 | 5.12 | 4.97 | 5.18 |
| `mixedflow_turbofan` | 500/500 | 3.62 | 40.2 | 39.8 | 41.6 | 6.17 | 6.12 | 6.35 |
| F404 dry | 500/500 | 3.74 | 32.3 | 32.0 | 33.5 | 4.95 | 4.93 | 5.10 |
| F404 wet | 500/500 | 3.74 | 32.4 | 32.0 | 33.5 | 4.94 | 4.94 | 5.10 |
| NASA N+3 (4 coupled points) | 500/500 | 4.00 | 563 | 546 | 584 | 83.3 | 81.1 | 86.1 |

### Off-design sweeps

208 to 240 flight and power points per engine, each from the design-point guess, plus the 792-point F404 `v0.11.0` decks. Microseconds per point.

| Engine | Converged | Newton steps | C, 1 thread | C++, 1 thread | Rust, 1 thread | C, 10 threads | C++, 10 threads | Rust, 10 threads |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `simple_turbojet` | 240/240 | 4.62 | 15.0 | 14.3 | 15.2 | 2.65 | 2.57 | 2.64 |
| `electric_propulsor` | 216/216 | 4.51 | 14.0 | 13.7 | 14.5 | 2.39 | 2.40 | 2.45 |
| `ab_turbojet` | 219/240 | 4.58 | 15.3 | 14.3 | 14.8 | 2.49 | 2.41 | 2.39 |
| `single_spool_turboshaft` | 208/216 | 5.00 | 25.8 | 29.4 | 26.7 | 4.28 | 8.89 | 4.45 |
| `multi_spool_turboshaft` | 197/216 | 5.95 | 67.3 | 67.8 | 69.1 | 10.9 | 11.9 | 11.2 |
| `hbtf` | 216/216 | 5.07 | 67.5 | 66.2 | 70.2 | 11.0 | 10.9 | 11.4 |
| `mixedflow_turbofan` | 209/216 | 4.87 | 89.8 | 87.1 | 93.1 | 14.4 | 14.0 | 14.9 |
| F404 dry | 235/240 | 5.29 | 90.5 | 88.2 | 94.8 | 15.2 | 14.7 | 15.8 |
| F404 dry v0.11.0 deck | 790/792 | 5.32 | 92.2 | 89.6 | 96.4 | 13.5 | 13.2 | 14.1 |
| F404 wet | 215/240 | 5.01 | 86.2 | 83.5 | 90.3 | 13.6 | 13.3 | 14.1 |
| F404 wet v0.11.0 deck | 784/792 | 4.60 | 79.8 | 77.4 | 83.7 | 11.8 | 11.6 | 12.4 |

- The points missing from the Converged column failed in each language.
- C++ is slowest on the single-spool sweep because that core throws an exception when a trial Newton step leaves the gas table, 0.27 times per point there. C and Rust return an error instead. C++ with return codes should avoid the cost, but that was not built.
- Design points are faster than off-design points. A design point takes 1.0 to 3.9 Newton steps and a cold off-design point 4.5 to 5.9. The off-design point takes 1.3 to 4.9 times as long in Rust on one thread. Starting each point from the last one still leaves it 1.1 to 3.9 times as long.

### The solver F404 ships

The solver in `solver/` was timed separately on the same inputs and gas table. It has safety checks the study's cores lack, and takes 10 to 13% longer than the study's Rust core, and 14 to 19% longer than its C++ core, on the turbojet and F404 on one thread. The gap to C++ includes those checks as well as the language, and the study did not time them separately. Its N+3 model has 42 unknowns against the study's 35, so those times do not compare. Microseconds per point:

| Engine | Workload | Converged | Newton steps | 1 thread | 10 threads |
|---|---|---:|---:|---:|---:|
| `simple_turbojet` | Design study | 500/500 | 3.40 | 5.52 | 1.02 |
| `simple_turbojet` | Sweep from the design-point guess | 240/240 | 4.62 | 16.8 | 2.94 |
| `simple_turbojet` | Sweep from the last point | 240/240 | 2.83 | 11.1 | 2.68 |
| F404 | Design study | 500/500 | 3.73 | 37.8 | 5.98 |
| F404 dry | Sweep from the design-point guess | 235/240 | 5.29 | 104.4 | 17.5 |
| F404 dry | Sweep from the last point | 235/240 | 4.27 | 82.4 | 18.1 |
| F404 dry | v0.11.0 deck | 790/792 | 5.33 | 106.2 | 15.7 |
| F404 wet | Sweep from the design-point guess | 215/240 | 5.01 | 99.2 | 15.7 |
| F404 wet | Sweep from the last point | 215/240 | 4.32 | 87.2 | 20.2 |
| F404 wet | v0.11.0 deck | 784/792 | 4.60 | 92.1 | 14.0 |
| NASA N+3 (4 coupled points) | Design study | 500/500 | 4.58 | 811 | 118.8 |

### Reasons for Rust

- **Memory safety:** `cycle-core` forbids unsafe code (`#![forbid(unsafe_code)]`), so the compiler rejects use of freed or moved memory, and an out-of-range index stops the solve instead of returning a wrong number. In a trial build, removing the bounds checks saved 3% at most.
- **Typed errors:** a failed solve is a value that the caller has to handle. It reaches Python as a `SolveError` with a code, component and variable.
- **Derivatives:** one generic `Dual<N>` covers each lane width. C needs a hand-written derivative rule for each operation. C++ templates match Rust here.
- **Toolchain:** Cargo and a pinned Rust version build the same source on Linux, macOS and Windows. C and C++ would use a different compiler on each.
- **Mistakes:** the original study wrote four typical newcomer mistakes in each language. Rust stopped two at compile time, warned on one and stopped one at run time. C and C++, built with `-Wall -Wextra`, gave no warnings. Sanitizers and checked access in C and C++ would narrow this gap.

### What Rust costs

- 6% more solve time than C++ in the median between the study's cores, and 14 to 19% more for the shipped solver with its extra checks. The 792-point dry deck takes about 84 ms on the shipped solver and 71 ms on the study's C++ core, on one thread.
- A clean wheel build takes 10.9 s, against 1.8 s for C++ with nanobind and 2.5 s with pybind11.
- Contributors to `solver/` need Rust. Wheel users do not.

### Why not a mix

A mix of languages was not measured. The most it could save is the 8% at which Rust trails C++ in the worst single-thread case, and only if the whole solve loop moved. It would add a second toolchain on each platform and an unsafe boundary between the languages, inside the solve loop that `cycle-core` keeps free of unsafe code.

### Not tested

Linux, Windows, x86 and GCC timings, address sanitizer, and Miri. C and C++ builds that trap on undefined behavior and array bounds ran each engine without a trap. pyCycle was not rerun over these sweeps.

## Consequences

**Easier:**
- Sweeps, parametric studies, calibration fits, and coupled optimizations run orders of magnitude faster while keeping exact gradients.
- Users and agents add engines, components, and control schedules in Python with no compiler required.
- Bad inputs, off-table lookups, and unconverged solves raise typed, structured `SolveError` exceptions.
- Dynamic `.gtgas` headers prepare the solver for finer CEA gas tables ([#106](https://github.com/Jhawk414/F404/issues/106)).

**Harder:**
- Contributors editing `solver/` need a Rust toolchain (1.100.1) and CI must build wheels across three operating systems.
- Production solver maintenance stays in-house instead of relying solely on upstream pyCycle releases.
- Forward-mode AD scales with the number of inputs (one 8- or 16-wide pass per chunk); reverse-mode AD would only be worth adding if models grow to hundreds of inputs.

**Known limits and items to revisit:**
- **Windows runtime:** Cross-compiled only in the feasibility study. Wave 1b CI must build, install, and test Windows wheels natively.
- **Unconverged F404 points:** Ten of the 1,584 `v0.11.0` deck points did not converge in the study. Above 30,000 ft, fixed `Tt4 = 3100 R` drives the fan off its map; capping by $\theta_2 = T_{t2} / 518.67\text{ R}$ raised a 5,544-point envelope grid to 98.9% converged, all inside tables. The real F404 throttle schedule above 30,000 ft remains an open modeling decision.
- **Gas table spacing:** Up to 5.0% difference vs. CEA on N+3, 14% on `multi_spool_turboshaft` (small net thrust), and 1.0–1.5% BPR shift on F404. Tracked separately in [#106](https://github.com/Jhawk414/F404/issues/106) and `OpenMDAO/pyCycle#135`.
- **Spool inertias:** Transient study numbers used assumed inertias (LP = 3.5, HP = 1.5 slug·ft²). Sourced values are needed before Wave 5 transients represent real hardware response.

## Action Items

1. [x] Review and accept this ADR (Wave 1a, this PR).
2. [x] Open Wave 1b PR: `solver/` (`cycle-core`, `cycle-py`, `cycle_solver`, `solver/rust-toolchain.toml`), `.gtgas`/atmosphere/map loaders with `payload_sha256` verification, `simple_turbojet` (`strict=True` and `strict=False`), `benchmarks/simple_turbojet/`, `.github/workflows/solver_ci.yml`, `f404_test_workflow.yml` path excludes, `prune solver` and `prune benchmarks` in `MANIFEST.in`, and `.gitignore` entries.
3. [x] Write and accept **ADR-0016 (Solver Backend Contract)** before Wave 2 opens.
4. [x] Wave 2: `benchmarks/n3_turbofan/` and selectable `solver="rust"` F404 dry/wet backend with `benchmarks/f404/`, automatic design-point retry, and `DesignInputs` convergence check.
5. [x] Wave 3: solver-agnostic boundary in `src/f404/` (including `verify.py`), `f404.studio`, and ADR-0012 calibration on Rust.
6. [x] Wave 4: CLI/sweeps/decks on Rust, platform-specific `f404` wheel embedding `_cycle_core`, flip default solver, make `om-pycycle` optional (`f404[pycycle]`), pick gas-table distribution option.
   - [ ] Release v0.12.0, the only Wave 4 item left.
7. [ ] Wave 5: remaining 6 tabular `example_cycles/` benchmarks, second first-party topology, TR-BDF2 transients, finer CEA gas table ([#106](https://github.com/Jhawk414/F404/issues/106), done in [ADR-0018](0018-finer-gas-table.md)).
