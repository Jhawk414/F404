# ADR-0019: Packaging the Rust solver inside `f404`

**Status:** Accepted. All three PRs are done. Section 8 has the gate results.
**Date:** 2026-12-26
**Deciders:** @Jhawk414
**Builds on:** [ADR-0008](0008-package-identity-and-pycycle-vendoring.md), [ADR-0015](0015-rust-cycle-solver.md), [ADR-0016](0016-solver-backend-contract.md), [ADR-0017](0017-rust-studio-gradients.md), [ADR-0018](0018-finer-gas-table.md).
**Amends:** [ADR-0015](0015-rust-cycle-solver.md) section 3 (root build backend changed from `maturin` to `setuptools-rust`).

## Context

`f404` ships as a pure-Python package built with `setuptools` and `setuptools-scm`, with `openmdao` and `om-pycycle` as required dependencies. The Rust cycle solver under `solver/` (`cycle-core`, `cycle-py`, and `cycle_solver` 0.3.0) builds as a separate `maturin` wheel available only as a CI artifact or local build, and requires `F404_DATA_DIR` or `--data-dir` to locate its gas table, atmosphere spline, and turbomachinery maps.

PR #120 wired `--solver rust`, `--data-dir`, and `--gas-table` into `f404 sweep`, `design`, and `verify`, while leaving `pycycle` as the default. [ADR-0015](0015-rust-cycle-solver.md) set the Wave 4 target: one platform-specific `f404` wheel containing the compiled Rust extension (`abi3-py39`), no second PyPI package name, no compiler required for wheel users, and `om-pycycle` moved to an optional extra `f404[pycycle]`. [ADR-0018](0018-finer-gas-table.md) commits one permanent cropped gas table at `src/f404/air_jeta_f404.npz` (7.47 MB) and leaves packaging that table for Rust to this ADR.

Before a follow-up PR flips the default solver to Rust for `v0.12.0`, this ADR settles nine packaging and boundary decisions: build backend, internal module layout, table loading, optional `om-pycycle` imports, cross-platform CI, contributor workflow, wheel distribution, the default-switch checklist, and Phase 2 PR order.

## Decision

### 1. Build backend: `setuptools-rust` over `maturin` (amends ADR-0015 section 3)

Keep `setuptools.build_meta` and `setuptools-scm` for the root `f404` package, and add `setuptools-rust>=1.10` to `[build-system].requires` to compile `solver/crates/cycle-py/Cargo.toml`.

- **Why not `maturin` for the root package:** `f404` derives its version from `v[0-9]*` git tags via `setuptools-scm` (ignoring upstream pyCycle's bare `1.0` to `4.4.0` tags) and preserves release versions in GitHub source archives via `.git_archival.txt` ([ADR-0008](0008-package-identity-and-pycycle-vendoring.md)). `maturin` reads `dynamic = ["version"]` from `Cargo.toml`, not from git tags or `setuptools-scm`. Moving the root package to `maturin` would force manual version bumps in `Cargo.toml` on every release or a custom version-sync script that breaks local `uv build` and `.git_archival.txt`.
- **What `setuptools-rust` keeps working unchanged:** `[tool.setuptools_scm]`, `[tool.setuptools.package-data]`, `MANIFEST.in`, `[project.scripts]` (`f404 = "f404.cli:main"`), and PEP 639 `license-files` (`LICENSE.txt`, `NOTICE.txt`, `THIRD_PARTY_LICENSES.txt`). No `setup.py` is needed: `[[tool.setuptools-rust.ext-modules]]` lives in `pyproject.toml`.
- **`cp39-abi3` wheel tag:** Setting `py-limited-api = true` in `[[tool.setuptools-rust.ext-modules]]` compiles `_cycle_core.abi3.so`, but `bdist_wheel` still emits a Python-version-specific tag (`cp312-cp312`) unless `bdist_wheel` also receives `py_limited_api = cp39`. Add a two-line `setup.cfg` with `[bdist_wheel]\npy_limited_api = cp39` so every build produces a `cp39-abi3` wheel without triggering setuptools' experimental warning on `[tool.distutils]` in `pyproject.toml`.
- **Source distribution (`sdist`):** Update `MANIFEST.in` to include `solver/Cargo.toml`, `solver/Cargo.lock`, `solver/crates/**`, `solver/python/cycle_solver/**`, and `solver/LICENSE-APACHE`, while pruning `solver/target`, `solver/tests`, `benchmarks`, `proofs`, `deck`, `docs`, `tests`, and `.toolchains`. This keeps the sdist buildable from source without leaking test or benchmark trees.
- **Third-party Rust crate licenses:** The compiled `_cycle_core` extension statically links 45 third-party crates from `solver/Cargo.lock` (all permissive: 38 `MIT OR Apache-2.0` / `MIT/Apache-2.0`, 3 `MIT`, 1 `BSD-2-Clause`, 1 `Unlicense OR MIT`, 1 `Apache-2.0 WITH LLVM-exception`, 1 `(MIT OR Apache-2.0) AND Unicode-3.0`). Commit a generated `THIRD_PARTY_LICENSES.txt` (or append a generated section to `NOTICE.txt`) from `solver/Cargo.lock`, include it in `[project].license-files`, and check it in CI so wheel builds stay in sync with `solver/Cargo.lock`.
- **Standalone `solver/`:** Keep `solver/pyproject.toml` on `maturin` so standalone `solver/` builds and tests remain independent.

| Dimension | `setuptools` + `setuptools-scm` + `setuptools-rust` (chosen) | `maturin` |
|---|---|---|
| `v*` git-tag versioning | Native via `setuptools-scm` and `.git_archival.txt` | Reads `Cargo.toml` version; no `setuptools-scm` |
| `package-data` & `MANIFEST.in` | Unchanged | Replaced by `[tool.maturin] include/exclude` |
| `f404` console script | Unchanged (`[project.scripts]`) | Supported (`[project.scripts]`) |
| `cp39-abi3` wheel tag | `py-limited-api = true` + `setup.cfg` `[bdist_wheel]` | Automatic from Cargo `abi3-py39` feature |
| Cross-platform wheels | `cibuildwheel` + `rustup` targets | `maturin-action` |

### 2. Where the solver lives inside `f404`

Embed the Python tracing layer and compiled extension as a private subpackage `f404._solver`, with the compiled binary at `f404._solver._cycle_core`.

- Convert the 9 intra-package imports across 5 files in `solver/python/cycle_solver/` (`__init__.py`, `engine.py`, `components.py`, `tables.py`, `examples/simple_turbojet.py`) from `cycle_solver.*` to relative imports (`._cycle_core`, `.engine`, `.components`, `.tables`).
- Map `"f404._solver" = "solver/python/cycle_solver"` in `[tool.setuptools.package-dir]`, add `"f404._solver"` to `[tool.setuptools].packages`, and set `target = "f404._solver._cycle_core"` in `[[tool.setuptools-rust.ext-modules]]`.
- **Single top-level namespace:** `top_level.txt` contains only `f404`. Installing `f404` does not place a second top-level `cycle_solver` package in `site-packages`, keeping internal solver names replaceable ([ADR-0015](0015-rust-cycle-solver.md) section 3) and avoiding top-level collisions ([ADR-0008](0008-package-identity-and-pycycle-vendoring.md)).
- **Standalone `solver/` stays buildable and testable:** Because PyO3 exports the leaf symbol `PyInit__cycle_core` regardless of parent package, `cargo test --manifest-path solver/Cargo.toml --workspace`, `maturin build` from `solver/`, and `pytest -c solver/pyproject.toml solver/tests` still work with no Rust changes.
- **No external wheel version check in `f404`:** `src/f404/backend.py` imports `f404._solver` instead of looking up a separate `cycle_solver` distribution.

#### Separation between `f404._solver` and standalone `cycle_solver`

Because `f404._solver` and the standalone `cycle_solver` wheel are compiled as separate Python extension modules, their `GasTable`, `AtmosphereTable`, and `SolveError` classes are distinct Python types and must not be mixed across calls.

| Consumer | Imports | How CI installs it |
|---|---|---|
| `src/f404/backend.py` | `f404._solver` | Built into the `f404` wheel or editable install |
| `tests/conftest.py` (`has_rust_and_data`, `needs_rust`) | `f404._solver` (updated in PR 2; checks bundled extension and tables rather than `cycle_solver` and `benchmarks/.cache`) | `f404` wheel / editable install |
| `tests/backend_test.py`, `tests/cli_test.py`, `tests/verify_test.py`, `tests/studio_test.py`, `tests/calibration_test.py` | `f404` / `f404._solver` | `f404` wheel / editable install |
| `benchmarks/f404/benchmark.py`, `benchmarks/f404/studio_benchmark.py` | `f404` (via `solver="rust"`) | `f404` wheel / editable install |
| `solver/tests/` | `cycle_solver` | Standalone `maturin` wheel built from `solver/` in `solver_ci.yml` |
| `benchmarks/simple_turbojet/benchmark.py`, `benchmarks/n3_turbofan/benchmark.py` | `cycle_solver` | Standalone `maturin` wheel built from `solver/` in `solver_ci.yml` |
| `benchmarks/export_pycycle_data.py` | `cycle_solver.tables` | Standalone `maturin` wheel built from `solver/` in `solver_ci.yml` |

### 3. Tables: in-memory gas table from `.npz` and committed JSON files

Rust needs three data inputs from an installed wheel without `om-pycycle` or `F404_DATA_DIR`: the gas table, the US 1976 atmosphere spline, and the four F404 turbomachinery maps. Put all three files in `src/f404/` alongside `verify_reference.json`.

- **Gas table: load in memory from `src/f404/air_jeta_f404.npz`.**
  - Add `GasTable::from_arrays(...)` in `cycle-core` and expose `GasTable.from_arrays(...)` in `cycle-py`. It accepts the `FAR`, `P`, `T`, and stacked property arrays from `load_f404_gas_table()`, computes `payload_sha256` from the little-endian `<f8` bytes, and runs the same `GasTable::validate_and_build` checks used by `from_file` (strictly increasing axes, finite values, SI units, and `h(T)`/`S(T)` monotonicity through `far_extrap_limit`).
  - Do not commit a second copy of the gas table and do not ship a `.gtgas` file inside the wheel.
  - Keep `GasTable.from_file` and the `.gtgas` format intact for `--gas-table` overrides, `F404_GAS_TABLE`, and `benchmarks/`.
- **Atmosphere and component maps: commit the two small JSON files alongside the `.npz`.**
  - Commit `src/f404/atm_us1976.json` (16,810 bytes) and `src/f404/f404_maps.json` (11,786 bytes) in `src/f404/`, in the same folder as `src/f404/air_jeta_f404.npz` and `src/f404/verify_reference.json` (28.6 KB total).
  - Declare all four in `[tool.setuptools.package-data]`: `f404 = ["verify_reference.json", "air_jeta_f404.npz", "atm_us1976.json", "f404_maps.json"]`. Record the NASA Glenn pyCycle 4.4.1 provenance and Apache 2.0 license of both JSON files in `NOTICE.txt`.
  - Committing these two static files removes any need for `om-pycycle` during wheel builds or runtime.
- **Overrides, run snapshots, and `f404 verify` versions:**
  - When `data_dir` / `F404_DATA_DIR` is omitted, `RustBackend` builds the gas table from the packaged `air_jeta_f404.npz` and loads `atm_us1976.json` and `f404_maps.json` via `importlib.resources`.
  - Passing `--gas-table` / `F404_GAS_TABLE` overrides only the gas table (accepting a `.gtgas` path).
  - Passing `--data-dir` / `F404_DATA_DIR` overrides all three files from that directory (`air_jeta_f404.gtgas`, `atm_us1976.json`, `f404_maps.json`), preserving existing benchmark and custom-table workflows.
  - **`cli.py` resolved snapshots (`run_*.resolved.yml`):** `_load_backend()` currently writes `data_dir` and `gas_table` from `backend.atm_path` and `backend.gas_path` into every Rust run snapshot. With packaged tables, `_load_backend()` records neither path when packaged defaults are used; it writes `data_dir` and/or `gas_table` only when the user (CLI flag or YAML key) or environment (`F404_DATA_DIR` / `F404_GAS_TABLE`) supplied them. A supplied `data_dir` also records the gas table loaded from it, so `F404_GAS_TABLE` cannot replace that table on a rerun. A snapshot created with packaged defaults omits those paths and reruns cleanly against the packaged tables.
  - **`f404 verify` version header:** Keep `gas_table` (the 12-character `payload_sha256` prefix computed by both `from_file` and `from_arrays`) in `RustBackend.versions()` and `f404 verify` output.

| Gas table option | Extra repo bytes | Wheel size (with ADR-0018 `.npz`) | Read-only / container safe | Implementation cost |
|---|---:|---:|---|---|
| **In memory from `.npz` via `from_arrays` (chosen)** | 0 | ~8.1 MB | Yes (no disk writes) | ~30 lines of Rust in `cycle-core`/`cycle-py` |
| Checksummed `.gtgas` cache file on disk | 0 | ~8.1 MB | Needs writable cache dir and atomic lock | Cache path, locking, stale-file handling |
| Ship `.gtgas` in wheel alongside `.npz` | 0 (built in CI) | ~18 to 23 MB | Yes | Build-time export step + double table size |

### 4. Making `om-pycycle` optional

In PR 3 (when the default solver flips to Rust), move `openmdao>=3.17.0` and `om-pycycle>=4.4.1` from `[project].dependencies` to `[project.optional-dependencies]`:

```toml
pycycle = [
    "openmdao>=3.17.0",
    "om-pycycle>=4.4.1",
]
all = ["f404[test,pandas,plot,pycycle]"]
```

Keep `scipy` in required `[project].dependencies` because `f404.studio.calibration.calibrate()` imports `scipy.optimize` on both backends.

An AST audit of `src/f404/` (including `src/f404/gas_table.py` from ADR-0018) found direct `openmdao` or `pycycle` imports in 12 files. Today, `import f404` fails without OpenMDAO because `f404/__init__.py` imports `config.py`, which imports `STATIC_MN` from `sweep_utils.py`, which imports `openmdao.api` at line 14.

#### Pure-Python constants and helpers extracted from pyCycle modules

Move these OpenMDAO-free definitions into `src/f404/_constants.py` (re-exported by `engine_model.py` and `mp_cycle.py` for existing callers):

- From `engine_model.py`: `BOUND_TOL_FRAC`, `DESIGN_BALANCE_BOUNDS`, `OD_BALANCE_BOUNDS`, `OD_UNCHECKED_LOWER`, `_scalar`. Leave `saturated_balances()` in `engine_model.py`: it takes an OpenMDAO `Problem` and is pyCycle-only (`backend.py` already has `_check_saturated()` for Rust).
- From `mp_cycle.py`: `AB_CD`, `AB_ETA`, `AB_K_M`, `DUCT_MN`, `HPC_MN`.

#### File-by-file import boundary

| Module | Current OpenMDAO/pyCycle coupling | Action | What `backend.py` still imports from it |
|---|---|---|---|
| `engine_model.py` | OpenMDAO + pyCycle top-level imports | Loaded only inside `PyCycleBackend` / `_build_problem`; keeps `saturated_balances()` | Nothing (reads `BOUND_TOL_FRAC` from `_constants.py`) |
| `mp_cycle.py` | `import pycycle.api as pyc` | Loaded only inside `PyCycleBackend` / `_build_problem` | Nothing (reads `AB_*`, `DUCT_MN`, `HPC_MN` from `_constants.py`) |
| `printer.py` | `import pycycle.api as pyc` | Loaded only inside `_solve_pycycle` | Nothing |
| `gas_table.py` (ADR-0018) | None (stdlib + `numpy` only; `uses_f404_gas_table()` and `out_of_table_pt()` duck-type `prob` for `PyCycleBackend`) | No import change needed | `load_f404_gas_table` (used by `RustBackend` default loader) |
| `cycle_spec.py` | `import openmdao.api as om` for type annotations and `ColumnSpec` | Guard import under `TYPE_CHECKING` with `from __future__ import annotations`, and quote `"om.Problem"` in `ColumnSpec` | Nothing directly (used via `problems.py`) |
| `problems.py` | `import openmdao.api as om`; `DesignConvergenceError(om.AnalysisError)`; imports `MPMixedFlowTurbofan`, `page_viewer`, and `saturated_balances` | Flip `DesignConvergenceError` base to `RuntimeError` ([ADR-0016](0016-solver-backend-contract.md) section 4); lazy-import `openmdao`, `mp_cycle`, `printer`, and `saturated_balances` inside pyCycle-only functions | `Engine`, `F404CycleSpec`, `F404_CYCLE`, exceptions, `MAX_AB_FN`, `MAX_Tt7`, `_DESIGN_CLIP_TOL` |
| `sweep_utils.py` | `import openmdao.api as om` (used only in `SweepRunner`) | Move `openmdao` and `saturated_balances` imports inside `SweepRunner`; import bounds/`_scalar` from `_constants.py` | `DECK_COLUMNS`, `DIAGNOSTIC_COLUMNS`, `F404_STUDIO_COLUMNS`, `FAILURE_COLUMN`, `STATIC_MN`, `_TARGET_TOL_DEGR`, `build_snake_sweep` |
| `sweep_full_envelope.py` | `from openmdao.utils.om_warnings import SolverWarning` | Guard `SolverWarning` import inside `configure_runtime()` and `_sweep_pycycle()` | `DEFAULT_ALTS`, `DEFAULT_DTS`, `DEFAULT_MACHS`, `write_deck_csv` |
| `cli.py` | `import openmdao.api as om` (used only in two `except` clauses) | Catch `DesignConvergenceError` plus a lazy `_pycycle_analysis_errors()` helper | Nothing |
| `verify.py` | `import openmdao` inside `versions()` | Report `openmdao` in `versions()` only when installed, alongside `backend.versions()` | Nothing |
| `studio/session.py` | `import openmdao.api as om` (line 209 `except`) | Catch `_pycycle_analysis_errors()` lazily when `openmdao` is loaded | Nothing |
| `studio/calibration.py` | `import openmdao.api as om` (line 626 `except`) | Catch `_pycycle_analysis_errors()` lazily when `openmdao` is loaded | Nothing |
| `studio/sensitivities.py` | `from openmdao.utils.units import convert_units, valid_units` | Replace with shared local unit-conversion table consolidated from `backend.py` ([ADR-0016](0016-solver-backend-contract.md) section 6) | `_evaluate_pycycle_point` (lazy inside `PyCycleBackend`) |

#### Breaking change: `DesignConvergenceError` base class and `except` clause audit

Flipping `DesignConvergenceError` from `openmdao.api.AnalysisError` to `RuntimeError` ([ADR-0016](0016-solver-backend-contract.md) section 4) is a **breaking change** for downstream callers that catch `om.AnalysisError` instead of `f404.DesignConvergenceError`. Document this in the `v0.12.0` release notes.

Audit of every `except RuntimeError` and `except om.AnalysisError` in `src/f404/`:

| Location | Current `except` clause | Effect of `DesignConvergenceError(RuntimeError)` |
|---|---|---|
| `problems.py:418` (`prepare_anchor`) | `except om.AnalysisError:` | PyCycle-only; catches OpenMDAO's own error, unaffected |
| `problems.py:578, 598, 608` (`_solve_configured_problem`) | `except om.AnalysisError` (578) before `except RuntimeError` (608); `(om.AnalysisError, RuntimeError)` in Armijo retry (598) | Safe: `_check_design_feasibility()` raises `DesignConvergenceError` inside the handler body, so the sibling `except RuntimeError` at line 608 cannot intercept it |
| `sweep_utils.py:462, 492` (`SweepRunner`) | `except (om.AnalysisError, RuntimeError)` | PyCycle-only; both handled identically |
| `cli.py:250` (`_load_backend`) | `except (ImportError, OSError, RuntimeError, ValueError)` | Runs before any solve; never sees `DesignConvergenceError` |
| `cli.py:355` (`_solve_or_exit`) | `except ValueError` (exit 2), then `except om.AnalysisError` (exit 1) | Must change to `except (DesignConvergenceError, *_pycycle_analysis_errors())` so `DesignConvergenceError` and `AnchorConvergenceError` keep exit code 1 |
| `cli.py:381` (`_run_verify_command`) | `except (om.AnalysisError, InfeasibleDesignError)` (exit 1) | Must change to `except (DesignConvergenceError, InfeasibleDesignError, *_pycycle_analysis_errors())` so exit code stays 1 |
| `studio/session.py:175, 209` | Line 175: `(InfeasibleDesignError, DesignConvergenceError)`; line 209: `(InfeasibleDesignError, DesignConvergenceError, om.AnalysisError, RuntimeError)` | Already lists `DesignConvergenceError` explicitly; replace `om.AnalysisError` with `*_pycycle_analysis_errors()` |
| `studio/calibration.py:626` | `except (om.AnalysisError, RuntimeError, ValueError)` | Already catches `RuntimeError`; replace `om.AnalysisError` with `*_pycycle_analysis_errors()` |

PR 1 adds CLI tests verifying that exit codes stay unchanged on both backends (exit 2 for `InfeasibleDesignError`, `MaxTt7TooLowError`, `OffTableError`, and `ValueError`; exit 1 for `DesignConvergenceError` and `AnchorConvergenceError`).

#### Missing-pyCycle error

When a caller requests `solver="pycycle"` without `openmdao` or `pycycle` installed, `PyCycleBackend` checks imports on entry and raises `ImportError`:

```text
solver='pycycle' requires the optional pyCycle backend, which is not installed.
Install it with: pip install "f404[pycycle]" (or uv sync --extra pycycle).
```

It never falls back silently to Rust.

### 5. Platforms and CI

Build five `cp39-abi3` wheels per release (one wheel per OS/arch covers Python 3.9 and up):

| Target | Runner | Build method | Runtime test |
|---|---|---|---|
| Linux `x86_64` (`manylinux`) | `ubuntu-latest` | `cibuildwheel` (native) | Clean venv (py3.9 + py3.12, no Rust, no `om-pycycle`) |
| Linux `aarch64` (`manylinux`) | `ubuntu-24.04-arm` | `cibuildwheel` (native) | Clean venv (py3.12, no Rust, no `om-pycycle`) |
| macOS `arm64` | `macos-15` (`macos-latest`) | `cibuildwheel` (native) | Clean venv (py3.12, no Rust, no `om-pycycle`) |
| macOS `x86_64` | `macos-15` (`macos-latest`) | Cross-compile (`x86_64-apple-darwin` target via `rustup`) | Smoke-test under Rosetta if available; build-checked on every release |
| Windows `x86_64` | `windows-latest` | `cibuildwheel` (native) | Clean venv (py3.12, no Rust, no `om-pycycle`) |

GitHub retired `macos-14` on November 2, 2026; use `macos-15` (or `macos-latest`).

**Handling macOS runner shortages:** GitHub's macOS runner pool often cancels queued jobs after 15 minutes with `"The job was not acquired by Runner"`. Increasing `timeout-minutes` does not fix this because `timeout-minutes` starts only after a runner acquires the job.

- **PR fast gate (`ubuntu-latest` only):** Do not block ordinary PRs on macOS or Windows runners. Build the Linux `x86_64` `cp39-abi3` wheel with cached `~/.cargo` and `solver/target/`, install it in a clean venv without Rust or `om-pycycle` (in PR 2 via `--no-deps` plus the non-pyCycle dependencies; in PR 3 via plain `pip install`), and run `f404 verify` plus the fast test suite. Run a companion step with `f404[pycycle]` for pyCycle and parity checks.
- **Full 5-platform wheel matrix (`wheels.yml`):** Run on push to `main`, on `v*` release tags, on `workflow_dispatch`, and on PRs carrying the `full-ci` label. Cross-compile `x86_64` macOS on `macos-15` rather than waiting for Intel macOS runners.
- **Release policy and fallback:** A release is not published until all five wheels exist. If a macOS job is cancelled during runner acquisition, rerun the failed job by hand. If GitHub's macOS runner pool stays unavailable, build both macOS wheels on a maintainer's Mac (`python -m build --wheel` for `arm64`, and `CARGO_BUILD_TARGET=x86_64-apple-darwin` with `ARCHFLAGS="-arch x86_64"` for `x86_64`), verify the arm64 wheel in a clean venv, and upload both wheels alongside the CI-built Linux and Windows wheels to the draft GitHub Release with `SHA256SUMS.txt`.
- **Update the `packaging-check` job in `solver_ci.yml`:** Rename and update `"Root sdist/wheel excludes solver, benchmarks and proofs"` in PR 2 so it verifies:
  - **sdist:** *contains* `solver/Cargo.toml`, `solver/Cargo.lock`, `solver/crates/`, and `solver/python/cycle_solver/`, and *excludes* `benchmarks/`, `proofs/`, `solver/target/`, `solver/tests/`, `deck/`, `docs/`, and `tests/`.
  - **wheel:** *contains* `f404/_solver/_cycle_core.*`, `f404/_solver/*.py`, and the license notice files, and *excludes* `benchmarks/`, `proofs/`, top-level `solver/`, and top-level `cycle_solver/`.
- Keep standalone `cargo test --manifest-path solver/Cargo.toml --workspace` and standalone `maturin` `cycle_solver` tests running in `solver_ci.yml` whenever `solver/` changes.

### 6. Contributor workflow

Once PR 2 adds `setuptools-rust` to root `pyproject.toml`, `uv sync` compiles `_cycle_core` as part of editable installation and requires Rust `1.100.1`.

- **`uv.lock`:** Continues to lock only Python dependencies (`numpy`, `scipy`, `rich`, `pydantic`, `PyYAML`, and extras `pycycle`, `test`, `pandas`, `plot`). Rust crate versions stay locked in `solver/Cargo.lock`.
- **Fast CI job:** Adds `dtolnay/rust-toolchain` pinned to `1.100.1` and caches `~/.cargo` and `solver/target/` keyed on `solver/Cargo.lock`.
- **Contributors editing Rust or running the Rust backend from a checkout:** Install Rust `1.100.1` globally or locally inside `.toolchains/` (`RUSTUP_HOME`, `CARGO_HOME`, `--no-modify-path`) and run `uv sync --extra all`. An editable install exposes `f404._solver` alongside `src/f404/`. (A non-editable wheel install does not work as an escape hatch when editing `src/f404/`, because `pythonpath = ["src"]` loads `src/f404/` first, where `f404._solver` does not exist.)
- **Escape hatch for Python-only contributors (pyCycle / non-solver edits without Rust):** Run `uv sync --no-install-project --extra all` to install all Python dependencies without invoking `cargo`, then run `pytest` against `src/` via `pythonpath = ["src"]`. Under `--no-install-project`:
  - `tests/cli_test.py::test_package_metadata_declares_f404_identity_and_version` skips its `importlib.metadata` assertions because `f404` is not installed (`f404.__version__` falls back to `'0.0.0.dev0'`).
  - Tests marked `needs_rust` skip because `f404._solver` is not built.
  - The `f404` console script is not installed on `PATH`; tests invoke `f404.cli.main()` directly.

### 7. Distribution: GitHub Releases for `v0.12.0`, PyPI later

Publish the five `cp39-abi3` wheels, the source tarball, and a `SHA256SUMS.txt` file as **GitHub Release assets** starting with `v0.12.0`. Do not publish to PyPI or reserve names yet.

| Criterion | GitHub Releases (chosen for `v0.12.0`) | PyPI (follow-up option) |
|---|---|---|
| Install command | `pip install <release-wheel-url>` or `pip install --find-links <release-url> f404` | `pip install f404` |
| Account / publishing setup | None beyond existing GitHub Actions `GITHUB_TOKEN` | PyPI account + Trusted Publishing OIDC setup |
| Size limits | 2 GB per asset (~8.1 MB per wheel, ~41 MB per release) | 100 MB per file, 10 GB project quota (fits well within both limits) |
| Migration effort later | None: the same wheel and sdist artifacts upload to PyPI unchanged | Adds one publish job to the tag workflow |

GitHub Releases lets `v0.12.0` ship prebuilt wheels with no external account setup. Moving to PyPI later requires only adding a Trusted Publishing upload job to the release workflow.

### 8. Default-switch gate checklist

[ADR-0015](0015-rust-cycle-solver.md) section 5 defines the gate required before flipping the default solver from `pycycle` to `rust`. Issues `#8` and `#25` do not block the switch: the gate applies to the model and gas table on `main` at switch time (including [ADR-0018](0018-finer-gas-table.md) once merged). A second first-party engine topology belongs to Wave 5.

Results from 2026-12-26 on macOS arm64, Python 3.12.14, `om-pycycle` 4.4.1 and OpenMDAO 3.45.2, on the ADR-0018 table unless a row says otherwise.

| Gate item | Verification command / test | Result |
|---|---|---|
| N+3 matches pyCycle (`< 1e-6` values and totals, same table) | `python benchmarks/n3_turbofan/benchmark.py` | **Pass**: `2.10e-08` values, `1.95e-07` totals |
| F404 `v0.11.0` deck parity (`< 3e-5` non-exempt, `< 1e-4` stall/R-line, `Ps9` exempt) | The deck check in `benchmarks/f404/benchmark.py`, on the `v0.11.0` decks and their 4.4.1 table | **Pass**: `1.51e-05` dry / `2.08e-05` wet non-exempt; `4.13e-05` / `5.45e-05` stall margins; `only_pyc=0` |
| F404 current-`main` model & ADR-0018 table parity (decks + tight `atol=1e-7` `< 1e-6`) | `python benchmarks/f404/benchmark.py`, its checks run as separate parts | **Pass**: decks `1.93e-05` dry / `1.61e-05` wet non-exempt, `4.20e-05` / `5.84e-05` stall margins, `only_pyc=0`; `1.01e-07` `DesignInputs` grid; `4.25e-08` OD grid |
| Design-point retry converges wherever pyCycle converges on sampled `DesignInputs` | `python benchmarks/f404/benchmark.py` (100-case grid, seed `20261225`) | **Pass**: `only_pyc=0`, `only_rust=0` |
| `f404.studio`, calibration, CLI, and deck tests pass on Rust | `pytest tests/studio_test.py tests/calibration_test.py tests/cli_test.py tests/verify_test.py tests/backend_test.py -k rust` and `python benchmarks/f404/studio_benchmark.py` | **Pass**: 33 tests, and the full benchmark with the changed fit check below. The tests also pass without `om-pycycle` |
| Clean `cp39-abi3` wheels build, install without Rust or `om-pycycle`, and pass `f404 verify` on Linux, macOS, and Windows | `wheels.yml` + clean-venv `f404 verify` | **Partial**: Linux `x86_64`, Linux `aarch64` and Windows passed on `main` after PR 2; macOS `arm64` passed locally on Python 3.9 and 3.12 with this change. macOS `x86_64` builds locally but has not been run |
| `om-pycycle` remains installable as `f404[pycycle]` and passes pyCycle tests | `uv sync --extra pycycle --extra test && pytest tests -m "not slow"` | **Pass**: 455 passed, 1 skipped; slow tests 69 passed. `f404 verify --solver pycycle` 21/21 from the wheel |

**A changed studio benchmark check.** On the full `f404_targets.yml` fit, Rust's final objective may be at most `1e-6` (relative) above pyCycle's. The check used to compare the values each solver reported: `513.634210` on Rust and `513.633558` on pyCycle, a gap of `1.27e-06`, so it failed, on `main` too. pyCycle's figure carries error from its own stopping tolerance (`atol=1e-5`):

| Data objective at pyCycle's final point | Value |
|---|---|
| Rust | `513.631815` |
| pyCycle, fresh solve, `atol=1e-5` | `513.631635` |
| pyCycle, fresh solve, `atol=1e-7` | `513.631815` |

The check now scores both final points on Rust and keeps the `1e-6` limit (amends [ADR-0017](0017-rust-studio-gradients.md) section 6). The objective is `513.634210` at Rust's final point and `513.634377` at pyCycle's, so Rust's is lower by `3.2e-07`. If Rust cannot solve pyCycle's final point, the check compares the reported values as before. The gas table is not the cause of the old gap: with pyCycle at `atol=1e-7`, the solvers agree within `1.5e-08` at the points compared on either table. `studio_summary.md` was not regenerated.

Matching pyCycle on the same gas table is verification, not validation.

### 9. Phase 2 PR order

Implement Phase 2 only after this ADR is accepted and [ADR-0018](0018-finer-gas-table.md) merges to `main`, split into three targeted PRs:

1. **PR 1 (`refactor/optional-pycycle-boundary`):** Extract `src/f404/_constants.py` (leaving `saturated_balances()` in `engine_model.py`), consolidate local unit conversion, flip `DesignConvergenceError` base to `RuntimeError`, update `cli.py` exit-code handling, lazy-import OpenMDAO/pyCycle across the 12 modules, add the missing-`pycycle` `ImportError`, and add blocked-import and CLI exit-code tests. Keep `pycycle` as default and keep `openmdao`/`om-pycycle` in required `[project].dependencies`.
2. **PR 2 (`feat/rust-wheel-and-tables`):** Add `GasTable.from_arrays` to `cycle-core`/`cycle-py`, switch `solver/python/cycle_solver/` to relative imports, commit `src/f404/atm_us1976.json` and `src/f404/f404_maps.json` alongside `src/f404/air_jeta_f404.npz` with `NOTICE.txt` and `THIRD_PARTY_LICENSES.txt` attribution, switch root packaging to `setuptools-rust` + `setup.cfg` (`cp39-abi3`), load packaged tables by default in `RustBackend`, update `cli.py` resolved-snapshot table paths so packaged defaults are omitted, update `tests/conftest.py` to check `f404._solver`, update the `packaging-check` job in `solver_ci.yml`, and add the 5-platform wheel workflow. **Keep `pycycle` as default and keep `openmdao`/`om-pycycle` as required dependencies** so a plain install still works on `f404 design`; test Rust without `openmdao`/`om-pycycle` in CI by installing the wheel with `--no-deps` plus the non-pyCycle dependencies.
3. **PR 3 (`feat/rust-default-solver`):** Flip default `solver` from `"pycycle"` to `"rust"` across the Python API, CLI, YAML config, and `f404.studio`; move `openmdao` and `om-pycycle` from required dependencies to `f404[pycycle]`; verify every checklist item in section 8 against the merged ADR-0018 table; update `README.md`, `docs/architecture.md`, `docs/guide/`, and `HANDOFF.md`.

## Spike Evidence

All measurements below were collected on macOS arm64 (Apple Silicon), Python 3.12.14, Rust 1.100.1, `setuptools` 84.2.1, `setuptools-scm` 10.3.4, and `setuptools-rust` 1.14.0. Because [ADR-0018](0018-finer-gas-table.md) had not yet merged to `main`, the spike packaged the current `om-pycycle==4.4.1` `air_jeta_full.gtgas` table (12.32 MB raw) alongside `atm_us1976.json` (16.8 KB) and `f404_maps.json` (11.8 KB).

### What was measured

- **Tag-derived version and sdist-to-wheel build:** `python -m build --no-isolation` built the sdist first (`f404-0.11.1.dev78+g5fc140b.d20261226.tar.gz`, 81 entries, excluding `benchmarks/`, `proofs/`, `deck/`, `docs/`, `solver/target/`, and Python `tests/`), unpacked it, and compiled the wheel from the sdist.
- **`abi3` tag finding:** With `py-limited-api = true` in `[[tool.setuptools-rust.ext-modules]]` alone, `setuptools-rust` compiled `f404/_solver/_cycle_core.abi3.so` (1,117,600 bytes uncompressed), but `bdist_wheel` tagged the wheel `cp312-cp312-macosx_11_0_arm64.whl`. Adding `py_limited_api = "cp39"` for `bdist_wheel` produced `f404-0.11.1.dev78+g5fc140b.d20261226-cp39-abi3-macosx_11_0_arm64.whl` (with a warning that `[tool.distutils]` in `pyproject.toml` is experimental, which `setup.cfg` avoids).
- **Measured artifact sizes:**
  - Without gas table: wheel `598,660` bytes (~585 KB), sdist `430,637` bytes (~421 KB).
  - With `air_jeta_full.gtgas` (12.32 MB raw) + both JSON files: wheel `11,447,886` bytes (~10.9 MB), sdist `11,281,755` bytes (~10.8 MB).
  - `top_level.txt` contained only `f404`; `entry_points.txt` registered `f404 = f404.cli:main`.
- **Clean-venv Rust `design()` (no Rust on `PATH`, no `openmdao`, no `om-pycycle`, no `F404_DATA_DIR`):**
  - `shutil.which("cargo")` returned `None`; `f404.__version__` reported `0.11.1.dev78+g5fc140b.d20261226`.
  - `f404.design(solver="rust")` solved `DESIGN`, `SLS dry mil`, and `SLS max AB` from the packaged tables. All 21 quantities in `verify_reference.json` passed within `1e-6` relative tolerance; worst relative difference was `1.44e-08` (`SLS dry mil BPR`).
- **Blocked-import audit:**
  - On unmodified `main`, blocking `openmdao` and `pycycle` failed `import f404` at `__init__.py:12 -> config.py:12 -> sweep_utils.py:14`.
  - Removing top-level `openmdao` from `cycle_spec.py` under `TYPE_CHECKING` failed at runtime with `NameError: name 'om' is not defined` on the module-level `ColumnSpec` alias (`cycle_spec.py:23`), proving `om.Problem` must be quoted there.
  - Invoking the installed `f404 --help` console script in the clean venv failed at `cli.py:9` (`import openmdao.api as om`), confirming the CLI import cleanup listed in section 4.
- **Standalone `solver/` tests:** After converting the 9 imports in `solver/python/cycle_solver/` to relative imports, `cargo test --manifest-path solver/Cargo.toml --workspace` passed (11 unit tests and 1 property test).

### What was not tested in the spike (expected behavior for Phase 2)

- `GasTable.from_arrays` loading ADR-0018's `air_jeta_f404.npz` (expected final wheel size ~8.1 MB: 7.47 MB `.npz` + ~0.58 MB Python and extension + 28.6 KB JSON).
- Native Linux (`x86_64`, `aarch64`), Windows (`x86_64`), and cross-compiled macOS (`x86_64`) builds via `cibuildwheel`.
- Installing the `cp39-abi3` wheel on Python 3.9 to verify ABI3 backwards compatibility end to end.
- Full `f404.studio` and `calibrate()` runs in a venv without `openmdao` or `om-pycycle`.

## Consequences

**Easier:**
- Users install one platform wheel and run the Rust solver with no compiler, no `om-pycycle`, and no `F404_DATA_DIR`.
- Tag-derived versioning (`setuptools-scm` + `.git_archival.txt`), `package-data`, and `f404` CLI entry points stay intact without a `setup.py`.
- `site-packages` keeps a single top-level `f404` namespace while `solver/` remains buildable and testable on its own.
- PRs no longer block on macOS runner queues; full 5-platform wheels build on `main`, `full-ci`, and release tags.

**Harder:**
- `uv sync` on `main` requires Rust `1.100.1` once PR 2 merges; Python-only contributors working on pyCycle or non-solver code use `uv sync --no-install-project --extra all`.
- Changing `DesignConvergenceError`'s base from `om.AnalysisError` to `RuntimeError` breaks downstream callers that catch `om.AnalysisError` instead of `DesignConvergenceError`.
- Maintaining `setup.cfg` (2 lines for `py_limited_api = cp39`) alongside `pyproject.toml` is required until `setuptools` stabilizes `[tool.distutils]` or adds a non-experimental `bdist_wheel` table.
- Committing `atm_us1976.json` and `f404_maps.json` adds 28.6 KB to the repository and requires updating them if upstream maps ever change.
