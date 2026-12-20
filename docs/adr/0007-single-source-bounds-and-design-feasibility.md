# ADR-0007: Single-source balance bounds, DESIGN feasibility diagnostics, and airflow guess seeding

**Status:** Accepted
**Date:** 2026-12-05
**Deciders:** @Jhawk414
**Issues:** [#57](https://github.com/Jhawk414/F404/issues/57). Unblocks `f404.studio` ([#46](https://github.com/Jhawk414/F404/issues/46)), gradient-assisted calibration ([#48](https://github.com/Jhawk414/F404/issues/48)), and raising the supersonic OD airflow ceiling ([#38](https://github.com/Jhawk414/F404/issues/38)). Builds on [ADR-0002](0002-single-od-topology.md) and [ADR-0005](0005-public-python-api.md).

## Context

Three coupled gaps affect engine sizing (`f404.design()`) and off-design bound checking:

1. **Duplicated OD balance bounds.** `SweepRunner._state_at_bounds()` in `src/f404/sweep_utils.py` checks OD solutions against a hand-maintained `_OD_BOUNDS` dict that mirrors the `BalanceComp.add_balance(lower=, upper=)` literals in `src/f404/engine_model.py`. A drift test (`test_od_bounds_table_matches_the_bounds_the_model_declares`) catches mismatches after the fact, but the duplication still exists ahead of `#38` (which needs to raise the OD `W` ceiling in one place).
2. **Unchecked and opaque DESIGN sizing failures.** `DESIGN` declares five balance states (`W`, `BPR`, `FAR_core`, `hpt_PR`, `lpt_PR`) with bounds in `engine_model.py`, but `design()` never checks them post-solve. A bound-clipped DESIGN solve can either return silently as "converged" or fail with an opaque `Solver 'NL: Newton' on system 'DESIGN' failed to converge in 50 iterations` that does not identify which balance clipped or what input range is feasible. Both `#46` (`f404.studio`) and `#48` (calibration) sweep across design space routinely and need a typed, catchable exception with structured failure detail.
3. **Fixed airflow guesses choke smaller engines in OD.** `problems.py` initializes `DESIGN.balance.W = 120.0` and `OD.balance.W = 100.0` regardless of `fn_target`. As noted in the `#58` review and the `anushka-tahiliani/robust-pycycle-engines` (AIAA 2026-4499) analysis on `#57`, sizing a smaller engine (e.g. `fn_target = 6000 lbf`, where DESIGN converges to `W = 78.8 lbm/s` and scales all station areas down proportionally) leaves `OD.balance.W = 100.0` above the choked flow of those smaller areas, causing `OD` to produce NaN on iteration 1.

Constraints:
- Default `DesignInputs()` must remain bit-for-bit identical: `f404 verify` passes with `0.0` relative difference, and the existing uncalibrated dry and wet cycle decks reproduce without change.
- Implementation must stay thin, fail-fast, and avoid private OpenMDAO internals where public APIs suffice (CI tests across multiple OpenMDAO 3.x releases).

## Decision

1. **Single-source declarative bounds tables in `engine_model.py`.**
   - Define `DESIGN_BALANCE_BOUNDS`, `OD_BALANCE_BOUNDS`, `OD_UNCHECKED_LOWER = frozenset({'FAR_ab'})`, and `BOUND_TOL_FRAC = 0.01` in `src/f404/engine_model.py`.
   - `MixedFlowTurbofan.setup()` reads `(lower, upper)` directly from the active table for every `balance.add_balance()` call.
   - Export a shared `saturated_balances(prob, pt, bounds, *, unchecked_lower=(), tol_frac=BOUND_TOL_FRAC)` helper from `engine_model.py` returning `[(name, value, side, bound), ...]` for every finite balance state within `tol_frac` of a checked bound.
   - Delete `_OD_BOUNDS`, `_BOUND_TOL_FRAC`, and `test_od_bounds_table_matches_the_bounds_the_model_declares` from `sweep_utils.py` and `tests/sweep_utils_test.py`. `SweepRunner._state_at_bounds()` delegates to `saturated_balances()` and preserves `SweepConfigurationError` on unreadable states and `balance.<name>` failure tags.

2. **Exported `InfeasibleDesignError` and `DesignConvergenceError`, plus post-solve DESIGN bound diagnostics.**
   - Define `InfeasibleDesignError(ValueError)` in `src/f404/problems.py` with a `.saturated: tuple[str, ...]` attribute (e.g. `('balance.W',)` or `('balance.BPR', 'balance.hpt_PR')`), and `DesignConvergenceError(om.AnalysisError)` for unbound DESIGN convergence failures. Export both from `f404/__init__.py`.
   - Make `MaxTt7TooLowError` a subclass of `InfeasibleDesignError` (preserving `ValueError` and `MaxTt7TooLowError` compatibility so `#46`/`#48` can catch `InfeasibleDesignError` once for every bound- or target-infeasible design).
   - In `problems._solve()`, inspect `DESIGN` both after `prob.run_model()` succeeds and inside `except (om.AnalysisError, RuntimeError)`:
     - Compute `design_ok = cause is None or _design_converged(prob)` up front so a downstream OD error after a valid near-bound `DESIGN` root never loosens `DESIGN`'s saturation threshold.
     - Converged `DESIGN` solves check `balance.W` at `BOUND_TOL_FRAC = 0.01` (matching OD's SLS `W` guard so every returned `Engine` can run its own `Engine.home()` anchor, rejecting e.g. `fn_target = 15,150 lbf` at `W = 199.0 lbm/s`) and the remaining DESIGN balances at `_DESIGN_CLIP_TOL = 1e-6` (accepting legitimate near-bound interior roots such as `mil_Tt4 = 2800 R` at `hpt_PR = 2.983` and `hpc_PR = 7.64` at `hpt_PR = 2.986` while still rejecting wall-clipped states).
     - Failed `DESIGN` solves check all `DESIGN` balances with `BOUND_TOL_FRAC = 0.01`. When `balance.W` is the sole saturated state and every other `DESIGN` residual closed (`_design_cycle_closed(prob)` checks all non-`balance.W` residuals in `DESIGN._residuals` against `atol`), compute specific thrust `Fn / W` and report the accepted thrust range inside `DESIGN_BALANCE_BOUNDS['W']` with its 1% margin (`(w_lo + tol) * Fn/W` to `(w_hi - tol) * Fn/W`, about `2,036–15,091 lbf` for the default cycle). Otherwise list every saturated balance state and omit the specific-thrust estimate.
     - When `prob.run_model()` fails with `om.AnalysisError` inside `DESIGN` and **no** DESIGN balance is saturated (e.g. cold-start basin NaN on `hpc_PR = 5.0`), raise `DesignConvergenceError(om.AnalysisError)` chained `from exc`. Callers can retry with a closer warm start, `except om.AnalysisError` keeps working, and the CLI keeps exit 1.
     - Private OpenMDAO lookups (`_get_subsystem`, `_residuals`, `_norm0`) in `_design_converged()` and `_design_cycle_closed()` are guarded with `AttributeError` fallbacks so an upstream OpenMDAO rename never masks the original `AnalysisError` or fabricates a thrust range.
     - Do **not** wrap `OD` `AnalysisError`s (when `DESIGN` converged cleanly), non-bound-saturated `RuntimeError`s, or programming/wiring exceptions (`KeyError`, `TypeError`, `AttributeError`).

3. **Scale initial `W` guesses against their calibration reference (`_W_GUESS_REF_FN = 11000.`).**
   - `_seed_w(base_guess, fn_target, bounds, *, interior_margin=False)` scales `120.0` (`DESIGN`) and `100.0` (`OD`) by `fn_target / _W_GUESS_REF_FN` (decoupled from `DRY_DSN_FN` so changing the default thrust target does not break scaling). DESIGN clamps with `interior_margin=True` (`2 * BOUND_TOL_FRAC * (hi - lo)`) so an extreme thrust target's initial seed never registers as bound saturation on an iteration-0 failure; OD clamps to hard bounds `(lo, hi)` so raising `OD_BALANCE_BOUNDS['W'][1]` in `#38` cannot push a small engine's lower seed above its sized airflow.
   - Keep shipped F404 balance bounds (`25–200 lbm/s` for `W`, `BPR` `0.25–0.80`, `hpt_PR` `1.001–3.0`, `lpt_PR` `1.001–3.5`) unchanged in `#57`; wider cycle bounds and thrust-scaled/configurable OD `W` bounds are tracked in [#77](https://github.com/Jhawk414/F404/issues/77) alongside [#38](https://github.com/Jhawk414/F404/issues/38). *(Superseded for OD `W` upper bound — raised to `350 lbm/s` in [#38](https://github.com/Jhawk414/F404/issues/38) / [PR #90](https://github.com/Jhawk414/F404/pull/90).)*

## Options Considered

### 1. Single-source balance bounds

#### Option 1A: Declarative tables in `engine_model.py` (Chosen)

| Dimension | Assessment |
|---|---|
| Complexity | Low (~35 lines total for both tables + shared helper) |
| Drift risk | Zero — `setup()` and saturation checks read the same dict |
| Testability | High — works directly with `StubProblem` in fast unit tests |
| OpenMDAO coupling | Zero — no reliance on private `_var_rel2meta` or version-sensitive metadata calls |

**Pros:** Readable, importable constants for `#38`, `#46`, `#48`; preserves fast `StubProblem` unit tests; no circular imports (`engine_model` -> `sweep_utils` -> `problems`).
**Cons:** Assumes balance bounds are static per point type (true today; if dynamic bounds are ever added, introspection can replace table lookup later).

#### Option 1B: Runtime `BalanceComp` introspection (`get_io_metadata()` / `_var_rel2meta`)

| Dimension | Assessment |
|---|---|
| Complexity | Medium (must inspect subsystem, unwrap length-1 arrays, still maintain external `FAR_ab` lower-bound exemption) |
| Drift risk | Zero, even under dynamic bounds |
| Testability | Lower — `StubProblem` must mock OpenMDAO metadata structures |
| OpenMDAO coupling | Medium — `get_io_metadata` signatures/keys vary across OpenMDAO 3.x releases |

**Pros:** Automatically reflects runtime-modified bounds.
**Cons:** Extra mocking in unit tests, OpenMDAO version sensitivity, and cannot inspect bounds without instantiating an `om.Problem`.

---

### 2. Airflow initial-guess seeding

#### Option 2A: Scale `DESIGN.balance.W` and `OD.balance.W` against `_W_GUESS_REF_FN` (Chosen)

| Dimension | Assessment |
|---|---|
| Complexity | Low (`_seed_w()` shared by `_apply_design_inputs` and `_apply_od_inputs`) |
| Default parity | Exact `0.000e+00` bit-for-bit (`fn_target == _W_GUESS_REF_FN`) |
| Solver execution | Standard single `prob.run_model()` (no `_auto_ivc` / `_transfer` orchestration) |
| Convergence coverage | 38/38 parity with two-stage seeding across Spikes 002–003 |

**Pros:** Bit-identical default engine (`verify` = `0.0`, existing dry/wet decks unchanged); standard `prob.run_model()` execution (private `_residuals` reads occur only in guarded diagnostic helpers on failure paths); trivial to mirror in `tests/conftest.py`.
**Cons:** Does not adjust `OD.balance.W` if a future cycle change alters specific thrust enough for `100 * scale` to exceed the sized inlet's choked flow (requires >65% higher specific thrust than default, not reachable inside current cycle bounds).

#### Option 2B: Two-stage solve (run `DESIGN` first, seed `OD.balance.W = DESIGN.balance.W`, then `prob.run_model()`)

| Dimension | Assessment |
|---|---|
| Complexity | Medium (requires running `_auto_ivc`, `_transfer('nonlinear', 'fwd')`, and `DESIGN.run_solve_nonlinear()` before `prob.run_model()`) |
| Default parity | `1.35e-9` relative drift on SLS dry mil (within `verify`'s `1e-6`, but no longer bit-identical) |
| OpenMDAO coupling | High — relies on private `_auto_ivc` and `_transfer('nonlinear', 'fwd')` |
| Convergence coverage | 38/38 (identical to Option 2A in Spikes 002–003) |

**Pros:** Always seeds `OD.balance.W` at the exact converged `DESIGN.balance.W` regardless of specific thrust, and skips `OD` entirely when `DESIGN` clips a bound.
**Cons:** Depends on private OpenMDAO internals that can break across CI's OpenMDAO matrix; introduces `1.35e-9` solver-path shift on default SLS dry mil; showed zero convergence gain over Option 2A across 38 test cases.

#### Option 2C: Two-stage solve seeding all matching OD states from DESIGN

| Dimension | Assessment |
|---|---|
| Complexity | Medium–High (same private internals as 2B plus 8 state copies) |
| Default parity | `1.36e-9` relative drift on SLS dry mil |
| Convergence coverage | 38/38 (identical to Option 2A and 2B) |

**Pros:** Theoretically better warm start for extreme off-nominal `BPR` / spool speed changes.
**Cons:** Same private-API risk and slight default drift as 2B, with no empirical convergence advantage over 2A.

---

### 3. DESIGN bound tolerance and error scope

#### Option 3A: OD-matched `1%` margin on converged DESIGN `W`, tight `1e-6` clipping on non-`W` DESIGN balances; split `InfeasibleDesignError(ValueError)` and `DesignConvergenceError(om.AnalysisError)` (Chosen)

| Dimension | Assessment |
|---|---|
| Interior non-`W` roots | Converged near-bound designs (`mil_Tt4 = 2800`, `hpc_PR = 7.64`) stay accepted |
| `W` / OD home consistency | Converged `DESIGN` `W` enforces the same 1% margin as OD (`fn_target = 15,150` rejected), so every returned `Engine` runs its own SLS `Engine.home()` anchor |
| Caller ergonomics | `#46`/`#48` distinguish bound hits (`InfeasibleDesignError`, exit 2) from retryable cold-start failures (`DesignConvergenceError`, exit 1) and OD failures (`om.AnalysisError`) |

**Pros:** Avoids rejecting valid converged cycles near non-OD bounds (`hpt_PR = 2.983` / `2.986`), guarantees every returned `Engine` clears OD's 1% `W` guard at SLS home with one self-consistent thrust range (`≈ 2,036–15,091 lbf`), and keeps cold-start basin misses (`hpc_PR = 5.0`, which converges via continuation) in the `AnalysisError` hierarchy so callers know to retry rather than discard the design.
**Cons:** Two exported design error types instead of one, and converged DESIGN `W` uses a wider margin (`1%`) than non-`W` DESIGN balances (`1e-6`).

#### Option 3B: Apply `BOUND_TOL_FRAC = 0.01` to converged DESIGN solves and wrap all DESIGN `AnalysisError`s in `InfeasibleDesignError`

**Pros:** Single error class and identical 1% margin on DESIGN and OD.
**Cons:** Regresses valid converged engines that `main` accepts (`mil_Tt4 = 2800` at `hpt_PR = 2.983`, `hpc_PR = 7.64` at `hpt_PR = 2.986`), produces conflicting hard-vs-usable limits in `W` messages, and misclassifies retryable cold-start basin failures (`hpc_PR = 5.0`) as infeasible designs.

## Spike Results

Four throwaway spikes were run on Python 3.9.6, OpenMDAO 3.39.0, NumPy 2.0.2 (macOS arm64).

### Spike 001: DESIGN failure modes across 22 inputs

| Case | Outcome | Iters | Saturated DESIGN states (`1%` tol) | `Fn / W` (lbf/(lbm/s)) | Key takeaway |
|---|---|---:|---|---:|---|
| Default (`11,000 lbf`) | Converged | 5 | None | 76.12 | Baseline (`W=144.50, BPR=0.753`) |
| `fn_target = 15,000` | Converged | 5 | None (`W=197.05`) | 76.12 | Cleanly inside 1% margin (`198.25`) |
| `fn_target = 15,100 / 15,200` | Converged | 5 | `W` (`198.36 / 199.68`) | 76.12 | Caught by post-solve DESIGN bound check (matches OD guard) |
| `fn_target = 15,500 / 25,000` | `AnalysisError` | 50 | `W=200.0` only | 76.12 | All other balances close (`ER=1.000, T4=3100`); `Fn/W` exact |
| `fn_target = 1,500 / 500` | `AnalysisError` | 50 | `W=25.0` only | 76.12 | All other balances close (`ER=1.000, T4=3100`); `Fn/W` exact |
| `mil_Tt4 = 2500 / 2200` | `AnalysisError` | 50 | `BPR=0.25`, `hpt_PR=3.0` | 76.85 / 84.54 | Cycle doesn't close (`ER=1.17 / 1.50`); multi-state report |
| `mil_Tt4 = 1800`, `hpt_eff = 0.5` | `AnalysisError` | 7 / 4 | `W=200`, `BPR=0.25`, `hpt_PR=3.0`, `lpt_PR=1.001` | `-0.03` / `0.05` | **Must gate `Fn/W` range on `W`-only saturation** |
| `mil_Tt4 = 4200` | `AnalysisError` | 50 | `BPR=0.80` | 88.99 | Single non-`W` bound hit |
| `fan_PR = 1.5` | `AnalysisError` | 50 | `W=200.0`, `BPR=0.80` | 38.44 | Multi-balance hit; omit `Fn/W` range |
| `hpc_PR = 8.0` | `AnalysisError` | 50 | `hpt_PR=3.0` | — | Single non-`W` bound hit |
| `hpc_PR = 12.0 / 5.0` | `AnalysisError` | 0 / 1 | None (NaN/inf residual) | — | Unbound DESIGN `AnalysisError`; raises `DesignConvergenceError` |

### Spikes 002 & 003: Airflow guess seeding (38 cases)

| Strategy | Converged (of 38) | `fn_target` `3k–14.8k` | Extreme `Tt4`/`PR`/spools | Default parity (`SLS dry mil`) | Private OM APIs |
|---|---:|---:|---:|---:|---|
| Baseline (fixed `W = 120 / 100`) | 10 | Fails at `3k, 4k, 6k` (OD NaN) | Same as A | `0.000e+00` | None |
| **Option 2A (`fn_target / 11000` scale)** | **17** | **All pass (`3k–14.8k`)** | **Matches B/C 100%** | **`0.000e+00`** | **None** |
| Option 2B (two-stage `OD.W = DESIGN.W`) | 17 | All pass | Matches A 100% | `1.351e-09` | `_auto_ivc`, `_transfer` |
| Option 2C (two-stage all OD states) | 17 | All pass | Matches A 100% | `1.361e-09` | `_auto_ivc`, `_transfer` |

*(All 21 failing cases across the 38-case stress matrix failed inside `DESIGN` on every strategy due to `BPR`/`hpt_PR`/`W` bounds or extreme cycle inputs; zero cases converged in 2B/2C while failing in 2A.)*

### Spike 004: `f404 verify` and `compute_totals()`

- Option 2A preserves `f404 verify` at `0.0` relative difference across all 21 checks and keeps `compute_totals()` intact for all 19 `DESIGN_INPUT_PATHS`.

## Trade-off Analysis

Option 1A + 2A + 3A keeps the runtime solve on standard `prob.run_model()` (limiting private OpenMDAO `_residuals` reads to `AttributeError`-guarded diagnostic helpers on failure paths) and preserves the default engine and existing uncalibrated decks bit for bit. The only theoretical trade-off is that `fn_target`-scaled `OD.balance.W` does not adapt to huge specific-thrust shifts (whereas two-stage seeding does); Spikes 002–003 showed that inside the physical `BPR`/`hpt_PR`/`lpt_PR` bounds of this cycle, no feasible design triggers that gap. If a future model change (e.g. `#60`, `#35`, or widened `#46` bounds) ever exposes an OD cold-start choke on a feasible DESIGN point, Option 2B can be reconsidered then without changing the public API or bounds tables.

## Consequences

- **Easier:** `#38` changes the OD `W` upper bound in one line (`OD_BALANCE_BOUNDS`) without shifting small-engine OD seeds; `#46` and `#48` catch `f404.InfeasibleDesignError` / `f404.DesignConvergenceError` and read `.saturated` directly; users running `f404 design --fn-target 15500` or `--mil-tt4 2500` get an actionable diagnosis and exit code 2; `design(DesignInputs(fn_target=2150..15000))` succeeds cleanly.
- **Harder / changed behavior:** Borderline `W` designs inside OD's 1% margin (e.g. `fn_target = 15,150 lbf` at `W = 199.0 lbm/s`) and wall-clipped non-`W` designs now raise `InfeasibleDesignError` at `design()` time rather than returning an engine whose SLS home point fails. Unbound `DESIGN` `AnalysisError`s raise `DesignConvergenceError` (an `om.AnalysisError` subclass, preserving CLI exit 1 and `except om.AnalysisError`).
- **To revisit:** Tracked in [#77](https://github.com/Jhawk414/F404/issues/77) (alongside [#38](https://github.com/Jhawk414/F404/issues/38)): widening non-`W` DESIGN cycle bounds (`BPR`, `hpt_PR`, `lpt_PR`) for non-F404 sizing studies and scaling or configuring OD `W` floor/ceiling bounds (e.g. a 3,500 lbf engine needs `W ≈ 23 lbm/s` at 20,000 ft / M0.6 / PLA 31, below the fixed 25 lbm/s OD floor).

## Action Items

1. [x] Add `DESIGN_BALANCE_BOUNDS`, `OD_BALANCE_BOUNDS`, `OD_UNCHECKED_LOWER`, `BOUND_TOL_FRAC`, and `saturated_balances()` to `src/f404/engine_model.py`, wiring `MixedFlowTurbofan.setup()` to read them directly.
2. [x] Remove `_OD_BOUNDS` and `_BOUND_TOL_FRAC` from `src/f404/sweep_utils.py`, delegate `SweepRunner._state_at_bounds()` to `saturated_balances()`, and remove the drift test in `tests/sweep_utils_test.py`.
3. [x] Add `InfeasibleDesignError` (with `MaxTt7TooLowError` subclassing it), export it from `f404/__init__.py`, scale `W` initial guesses in `problems.py`, and add post-solve DESIGN bound checking and `W` specific-thrust diagnosis.
4. [x] Add proportionate unit and slow tests across `engine_model_test.py`, `sweep_utils_test.py`, `problems_test.py`, and `cli_test.py`.
5. [x] Update `README.md`, `docs/architecture.md`, `docs/guide/python.md`, `docs/guide/cli.md`, `docs/improvements/IMPROVEMENTS.md`, `AGENTS/HANDOFF_05Dec26.md`, and bump `CITATION.cff` to `v0.5.0`.

## Addendum: #77 (Widened cycle bounds, thrust-scaled `W` bounds, and `Engine`-owned `od_bounds`)

Implemented for [#77](https://github.com/Jhawk414/F404/issues/77):

- **Widened non-`W` bounds:** `DESIGN_BALANCE_BOUNDS` widens `BPR` to `(0.05, 3.0)`, `hpt_PR` to `(1.001, 5.0)`, and `lpt_PR` to `(1.001, 6.0)`. `OD_BALANCE_BOUNDS` widens `BPR` to `(0.05, 4.0)` so off-F404 cycles with `BPR > 1.0` (e.g. `mil_Tt4 = 3400 R`, `fan_PR = 3.0` / `3.5`) solve cleanly in both `DESIGN` and `OD`. Default `f404 verify` remains `0.0` relative difference; on a 48-point dry slice against `main`, all 30 shared converged points remain numerically equivalent within `7e-11 lbf` roundoff, while 17 previously `BPR = 1.0`-limited points now converge.
- **Thrust-scaled `W` bounds and per-instance options:** `_scale_w_bounds()` scales `W` bounds in both `DESIGN_BALANCE_BOUNDS` and `OD_BALANCE_BOUNDS` by `fn_target / _W_GUESS_REF_FN` (preserving `(25.0, 200.0)` at `11,000 lbf` and raising `ValueError` on degenerate float bounds). `MixedFlowTurbofan` and `MPMixedFlowTurbofan` accept `balance_bounds` / `design_bounds` / `od_bounds` (`Mapping` or `None`) without runtime OpenMDAO metadata introspection.
- **Max-AB Armijo fallback:** `problems._solve()` retries the SLS max-AB solve once with `linesearch.options['maxiter'] = 5` (restoring dry-mil OD outputs and `PsResid` caches first, and resetting `maxiter = 0` in `finally`) if the fast `maxiter = 0` pass raises `om.AnalysisError` (needed for e.g. `fan_PR = 3.5`).
- **`Engine` ownership and `SweepRunner` seam:** `Engine` stores immutable `od_bounds` (`MappingProxyType`) and `od_unchecked_lower` (`frozenset`), and `sweep()` forwards them to `SweepRunner(..., bounds=..., unchecked_lower=...)`, removing `SweepRunner`'s hard dependency on module-global `OD_BALANCE_BOUNDS`.
