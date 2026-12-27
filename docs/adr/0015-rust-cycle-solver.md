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

1. [ ] Review and accept this ADR (Wave 1a, this PR).
2. [ ] Open Wave 1b PR: `solver/` (`cycle-core`, `cycle-py`, `cycle_solver`, `solver/rust-toolchain.toml`), `.gtgas`/atmosphere/map loaders with `payload_sha256` verification, `simple_turbojet` (`strict=True` and `strict=False`), `benchmarks/simple_turbojet/`, `.github/workflows/solver_ci.yml`, `f404_test_workflow.yml` path excludes, `prune solver` and `prune benchmarks` in `MANIFEST.in`, and `.gitignore` entries.
3. [ ] Write and accept **ADR-0016 (Solver Backend Contract)** before Wave 2 opens.
4. [ ] Wave 2: `benchmarks/n3_turbofan/` and selectable `solver="rust"` F404 dry/wet backend with `benchmarks/f404/`, automatic design-point retry, and `DesignInputs` convergence check.
5. [ ] Wave 3: solver-agnostic boundary in `src/f404/` (including `verify.py`), `f404.studio`, and ADR-0012 calibration on Rust.
6. [ ] Wave 4: CLI/sweeps/decks on Rust, platform-specific `f404` wheel embedding `_cycle_core`, flip default solver, make `om-pycycle` optional (`f404[pycycle]`), pick gas-table distribution option.
7. [ ] Wave 5: remaining 6 tabular `example_cycles/` benchmarks, second first-party topology, TR-BDF2 transients, finer CEA gas table ([#106](https://github.com/Jhawk414/F404/issues/106)).
