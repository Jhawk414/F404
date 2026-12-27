# ADR-0018: Finer CEA gas table for F404

**Status:** Accepted
**Date:** 2026-12-26
**Deciders:** @Jhawk414
**Issues:** [#106](https://github.com/Jhawk414/F404/issues/106). Related: [#116](https://github.com/Jhawk414/F404/issues/116).
**Builds on:** [ADR-0004](0004-verify-install-check.md), [ADR-0008](0008-package-identity-and-pycycle-vendoring.md), [ADR-0014](0014-combustion-efficiency.md), [ADR-0015](0015-rust-cycle-solver.md), [ADR-0016](0016-solver-backend-contract.md).

## Context

`om-pycycle` 4.4.1 ships `AIR_JETA_TAB_SPEC` (`20 x 110 x 100` in FAR, P, and T), where pressure points sit 16% apart and temperature points sit 34.3 K apart linearly. Linear interpolation between grid points introduces entropy errors up to about 3.36 J/(kg K), shifting F404 DESIGN bypass ratio by 1.44% and TSFC by 0.36% relative to a finer CEA grid ([#106](https://github.com/Jhawk414/F404/issues/106)).

Upstream [`OpenMDAO/pyCycle#135`](https://github.com/OpenMDAO/pyCycle/pull/135) regenerates `air_jetA.pkl` with pyCycle's CEA solver on a `16 x 183 x 150` grid (FAR `0` to `0.05` with tighter spacing near `0`, log-spaced P from `1 Pa` to `10 MPa`, log-spaced T from `100 K` to `3,500 K`), cutting the largest core-range entropy error from `3.36` to `0.36 J/(kg K)`. PR #135 remains open awaiting maintainer CI approval and a future PyPI release, and `om-pycycle` took about a year between 4.4.0 and 4.4.1 (ADR-0008). In addition, ADR-0015 Wave 4 makes Rust the default solver and `om-pycycle` optional, so `f404` needs its own gas table permanently rather than relying on `om-pycycle` to supply one.

Extending FAR past `0.05` is out of scope here and tracked upstream in [`OpenMDAO/pyCycle#133`](https://github.com/OpenMDAO/pyCycle/issues/133).

## Decision

1. **Reuse the exact PR #135 table without regenerating it.**
   - Source: `pycycle/thermo/tabular/air_jetA.pkl` at commit `45947075e6dc0970825ee3b2689adcdd0d141af4` in [`OpenMDAO/pyCycle#135`](https://github.com/OpenMDAO/pyCycle/pull/135).
   - Verified source size: `24,598,581` bytes.
   - Verified source SHA-256: `4e0578c2b13d5196c030e7c3aedee10224c9afb52fb24dddcabca11378390281`.
   - License: Apache License 2.0 (NASA Glenn Research Center pyCycle).
   - Record the source, Apache 2.0 license, and the fact that the file is a cropped copy in `NOTICE.txt` (shipped in the wheel via `license-files` in `pyproject.toml`) and in `src/f404/gas_table.py`, not only in this ADR.
   - Do not copy `tab_thermo_data_generator.py` into this repository; link to PR #135 instead.

2. **Ship one long-lived, P/T-cropped `.npz` file for both solvers (Option c, `crop_med`).**
   - Crop PR #135 along P and T using exact array slices (no re-interpolation):
     - `FAR`: slice `[0:16]` (all 16 points, `0.0` to `0.05`)
     - `P`: slice `[78:178]` (100 points, `1,000.0 Pa` to `6,422,325.422229 Pa`)
     - `T`: slice `[16:141]` (125 points, `146.489320 K` to `2,823.593603 K`)
   - Canonical little-endian `<f8` array SHA-256 across `("FAR", "P", "T", "h", "S", "gamma", "Cp", "Cv", "rho", "R")`: `57ea44d438199fe3f573e928d6bf2bac65c17c0e4ab29d421a1122c8f0c345be`.
   - Commit the compressed archive (`np.savez_compressed`, `7.47 MB`) once at `src/f404/air_jeta_f404.npz` (never `.pkl`, to avoid arbitrary code execution on load), declared in `[tool.setuptools.package-data]`. Every subsequent rewrite of this file adds ~7.5 MB to git history, so keep it stable.
   - Load `src/f404/air_jeta_f404.npz` once via `importlib.resources` in `src/f404/gas_table.py` and pass it through the existing `thermo_data` option in `src/f404/engine_model.py`.
   - Keep a fast unit test that checks the shipped `.npz` keys, shapes, axis ranges, monotonicity, and canonical array SHA-256 (and verifies the slice directly against the PR #135 `.pkl` when a path to it is provided).
   - Add a slow test comparing `air_jeta_f404.npz` against pyCycle's CEA solver at off-grid states between knots across `P` in `10 kPa` to `4 MPa`, `T` in `220 K` to `2,200 K`, and `FAR` in `0` to `0.05`, asserting entropy error `< 0.5 J/(kg K)`.

3. **Keep `src/f404/air_jeta_f404.npz` permanently; verify upstream once PR #135 releases.**
   - Because Wave 4 makes `om-pycycle` optional (ADR-0015), `f404` owns this table long-term.
   - Do not commit a second copy for Rust. For now, `benchmarks/export_pycycle_data.py` converts `src/f404/air_jeta_f404.npz` to `.gtgas` inside the git-ignored `benchmarks/.cache/`. Wave 4 decides how the table is packaged inside the standalone Rust-default wheel.
   - When `om-pycycle` publishes a PyPI release containing PR #135, check that its table still matches our cropped slice on `[0:16, 78:178, 16:141]`, rather than deleting `air_jeta_f404.npz`.

4. **Avoid `.gtgas` filename clashes between F404 and upstream benchmarks.**
   - `benchmarks/export_pycycle_data.py` keeps writing `air_jeta_full.gtgas` from `om-pycycle` 4.4.1 (`AIR_JETA_TAB_SPEC`) so `benchmarks/simple_turbojet/` and `benchmarks/n3_turbofan/` continue comparing Rust against upstream pyCycle's named table.
   - `benchmarks/export_pycycle_data.py` adds `air_jeta_f404.gtgas`, exported from `src/f404/air_jeta_f404.npz`.
   - Update `DEFAULT_GAS_TABLE_NAME` in `src/f404/backend.py` from `"air_jeta_full.gtgas"` to `"air_jeta_f404.gtgas"`, along with `tests/conftest.py` (`has_rust_and_data`), the `design()` docstring in `src/f404/problems.py`, and the summary headers written by `benchmarks/f404/benchmark.py` and `benchmarks/f404/studio_benchmark.py`. Anyone with an existing `benchmarks/.cache/` directory must rerun `benchmarks/export_pycycle_data.py`.

5. **Guard out-of-crop P and T lookups on `PyCycleBackend` for cycles using `air_jeta_f404.npz`.**
   - Rust raises a hard domain error (`SolveError`, mapped to `DesignConvergenceError`, CLI exit 1) whenever a station `P` or `T` leaves the table during Newton iteration.
   - pyCycle's tabular lookup sets `extrapolate=True` on OpenMDAO's `slinear` metamodel, so it silently extrapolates past the crop without error.
   - Add a post-solve `P`/`T` range check on `PyCycleBackend` that applies only to cycles using `air_jeta_f404.npz` (so custom `CycleSpec` engines that choose their own table are never rejected against the F404 crop) and reads `[P_min, P_max]` and `[T_min, T_max]` from the loaded table rather than hard-coding them.
   - At `DESIGN`, raise `OffTableError` (CLI exit 2) if a converged station falls outside the table's `P` or `T` bounds. This differs from Rust's `DesignConvergenceError` (exit 1), which is acceptable because pyCycle has already converged to an out-of-bounds state by the time the check runs (recorded in ADR-0016's exception table). At `OD`, tag the row failure as `table_range` and document `table_range` in `docs/guide/cli.md`.

6. **Keep `MAX_Tt7 = 3584.20 R` and update `MAX_AB_FN` without loosening tolerances.**
   - Moving to the finer table shifts SLS max-AB `Fn` from `17,700.01 lbf` to `17,691.33 lbf` (`-8.68 lbf`, `-0.05%`). Keep `MAX_Tt7 = 3584.20 R`; recalibration belongs with [#8](https://github.com/Jhawk414/F404/issues/8) and [#25](https://github.com/Jhawk414/F404/issues/25).
   - Update `MAX_AB_FN` in `src/f404/problems.py` from `17700.` to `17691.33`, keeping all assertion tolerances (`REL` in `tests/problems_test.py`, `1e-6` in `verify.py`) unchanged.
   - Reword the `MAX_AB_FN` comment and the "calibrated to 17,700 lbf" text in `src/f404/config.py`, `README.md`, `docs/architecture.md`, `docs/guide/python.md`, and `HANDOFF.md` to state that `MAX_Tt7` was calibrated to `17,700 lbf` on the 4.4.1 table and gives `17,691 lbf` (`17,691.33 lbf`) on this table. Leave historical records (such as ADR-0014 and earlier calibration entries) unchanged. Update `tests/problems_test.py` and `tests/cli_test.py` (`test_design_on_rust_prints_all_three_points`) to the new value.

7. **Regenerate committed decks with `pycycle` (still default).**
   - Regenerate `deck/cycle_deck_dry.csv`, `deck/cycle_deck_wet.csv`, `src/f404/verify_reference.json`, `docs/status.md`, and the benchmark summaries using `solver="pycycle"` for the decks and `verify_reference.json`. Report the change in converged points per mode and before/after values for DESIGN, SLS dry mil, and SLS max AB.

## Options Considered

| Option | File in repo | Wheel size | Load time (Py / Rust) | Convergence & parity | Trade-off |
|---|---|---|---|---|---|
| **a. Wait for `om-pycycle` release** | None | `0.11 MB` | `1.2 ms` (pkl) | Unchanged | Blocks `#106` on an open PR and PyPI release schedule; still needs a repo table once Wave 4 makes `om-pycycle` optional |
| **b. Ship full PR #135 `.npz`** (`16 x 183 x 150`) | `16.65 MB` | `16.69 MB` | `32.8 ms` / `46.4 ms` | `790/792` dry, `784/792` wet (Rust) | Adds `16.65 MB` to the ~75 MB repo pack (~22%) and more than doubles the wheel size compared to `crop_med` for unused P/T extremes |
| **c. Ship cropped PR #135 `.npz` (`crop_med`, `16 x 100 x 125`, chosen)** | `7.47 MB` | `7.55 MB` | `15.1 ms` / `20.8 ms` | Identical to full in Rust (`0.00e+00`) and within `7.64e-10` in pyCycle | Cuts file and wheel cost by 55% (~10% of the ~75 MB repo pack) while preserving exact lookups across the F404 envelope |

### Crop bounds selection

Spike testing compared three crops against the full PR #135 table:

- `crop_tight` (`16 x 95 x 118`, `1,557 Pa` to `6.42 MPa`, `161.2` to `2,628.5 K`, `6.63 MB`): bit-identical in Rust, but produced a `1.22e-06` wet difference in pyCycle when an intermediate Newton iterate crossed `2,600 K`.
- `crop_med` (`16 x 100 x 125`, `1,000 Pa` to `6.42 MPa`, `146.5` to `2,823.6 K`, `7.47 MB`, chosen): bit-identical (`0.00e+00`) in Rust across all 1,584 default deck points (`790/792` dry, `784/792` wet), all 1,728 points on a 0 to 50,000 ft grid (`644/864` dry, `582/864` wet), and all 51 OAT `DesignInputs` cases. In pyCycle, on the 16 of 25 dry and 7 of 12 wet points that converged up to 30,000 ft, it lost zero points and matched the full table to `6.34e-14` dry and `7.64e-10` wet.
- `crop_wide` (`16 x 111 x 137`, `492 Pa` to `8.38 MPa`, `118.2` to `3,033.1 K`, `9.27 MB`): `+1.80 MB` larger than `crop_med` with no convergence or accuracy benefit.

## Effect on Committed Values

Moving from `om-pycycle` 4.4.1's table to `air_jeta_f404.npz` shifts committed outputs:

| Point / Metric | Before (`4.4.1`) | After (`air_jeta_f404.npz`) | Delta |
|---|---:|---:|---:|
| DESIGN `BPR` | `0.753387` | `0.742575` | `-1.44%` |
| DESIGN `TSFC` | `0.624413` | `0.626654` | `+0.36%` |
| DESIGN `W` (lbm/s) | `144.5003` | `144.2164` | `-0.20%` |
| SLS max-AB `Fn` (lbf) | `17,700.01` | `17,691.33` | `-8.68 lbf (-0.05%)` |
| SLS max-AB `TSFC` | `1.587255` | `1.586777` | `-0.03%` |

Matching pyCycle on the same table is verification, not validation. The slow CEA test compares `air_jeta_f404.npz` directly against pyCycle's CEA solver at off-grid states between knots.

## Consequences

**Easier:**
- F404 reduces the 1.44% BPR and 0.36% TSFC interpolation bias (up to `0.36 J/(kg K)` core-range entropy error remains) and owns a stable table ahead of Wave 4 making `om-pycycle` optional.
- Both pyCycle and Rust backends share one committed source file (`src/f404/air_jeta_f404.npz`) with distinct `.gtgas` export names (`air_jeta_f404.gtgas` vs `air_jeta_full.gtgas`) so upstream turbojet and N+3 benchmarks stay isolated.
- Loading `.npz` avoids unpickling binary data in production code, and the post-solve `P`/`T` check prevents pyCycle from silently extrapolating outside the crop on F404 cycles.

**Harder:**
- The `7.47 MB` `.npz` file lives permanently in git history (~10% of the ~75 MB repo pack) and grows the wheel from `108 KB` to `7.55 MB`.
- Custom `DesignInputs` or flight conditions that put a converged station outside `1,000 Pa` to `6.42 MPa` or `146.5` to `2,823.6 K` are rejected on both solvers (`DesignConvergenceError` / exit 1 in Rust, `OffTableError` / exit 2 at DESIGN or `table_range` at OD in pyCycle) instead of being covered by the full `1 Pa` to `10 MPa` / `100` to `3,500 K` grid.
