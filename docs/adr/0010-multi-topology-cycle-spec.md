# ADR-0010: Multi-topology `CycleSpec` contract

**Status:** Accepted. Amended by [ADR-0019](0019-rust-solver-packaging.md): custom cycles need `solver='pycycle'` and `f404[pycycle]`.
**Date:** 2026-12-20
**Deciders:** @Jhawk414
**Issues:** [#82](https://github.com/Jhawk414/F404/issues/82).
**Amends:** [ADR-0005](0005-public-python-api.md), [ADR-0006](0006-pla-definition.md).

## Context

`design()`, `run_point()`, `sweep()`, `Engine`, `SweepRunner`, and `DECK_COLUMNS` were all written against `MPMixedFlowTurbofan`. That coupling showed up in four places:

1. `DesignInputs` (`src/f404/config.py`) and `DESIGN_INPUT_PATHS` (`src/f404/problems.py`) hard-coded F404 component paths.
2. `Engine.home()` and `PlaSchedule` assumed a dry/wet afterburning engine anchored at sea-level static (SLS) max afterburner.
3. `SweepRunner` wrote `balance.rhs:FAR_core` and `aug_ctrl.Tt7_cmd` directly in `_set_od_conditions()` and checked `burner` and `afterburner` exit temperatures in `_target_met()`.
4. `DECK_COLUMNS` and `extract_od_results()` (`src/f404/sweep_utils.py`) read fixed F404 station paths (`fan`, `hpc`, `mixer`, `afterburner`, `mixed_nozz`).

Two upcoming milestones need a single cycle-agnostic boundary:

- **`f404.studio` ([#46](https://github.com/Jhawk414/F404/issues/46)):** Parametric sizing, design-to-off-design bridging, and `compute_totals()` sensitivities should work against one contract rather than being rewritten later.
- **Declarative JSON cycle files ([#79](https://github.com/Jhawk414/F404/issues/79)):** A future GUI-free JSON loader should produce an object that plugs directly into `design()`, `sweep()`, `run_point()`, and `f404.studio` without adding topology branches to the solver or sweep runner.

## Decision

1. **Introduce a thin Python `CycleSpec` protocol (`src/f404/cycle_spec.py`).**
   - Define `@runtime_checkable class CycleSpec(Protocol)` supplying:
     - Metadata and validation models: `name`, `inputs_model` (a Pydantic `BaseModel` subclass), `schedules_model` (optional Pydantic `BaseModel` subclass), `modes`, `supports_pla`.
     - Declarative path and column tables: `design_input_paths`, `od_columns`, `design_columns`, `od_unchecked_lower`.
     - Solver and sweep hooks: `design_bounds()`, `od_bounds()`, `build_model()`, `apply_design_inputs()`, `apply_od_inputs()`, `prepare_anchor()`, `home()`, `default_throttle()`, `bridge_threshold()`, `input_columns()`, `power_axis_meta()`, `resolve_command()`.
   - Keep `CycleSpec` itself a Python `Protocol`, not a Pydantic `BaseModel`, because it carries methods and derived-column callables. Validate structural invariants up front in `validate_cycle_spec(spec)`.
   - Keep Pydantic strict validation on user-facing data (`cycle.inputs_model` and `cycle.schedules_model`). When `#79` lands, the JSON cycle schema can be a Pydantic `StrictModel` whose loader returns an adapter implementing `CycleSpec`.

2. **Represent off-design commands with a frozen `ODCommand` dataclass.**
   - `ODCommand` holds `mode`, `writes` (`(rel_path, value, units)` tuples under `od_pt`), `targets` (`(rel_path, expected, units, abs_tol)` tuples under `od_pt`), and `row_fields` (command columns recorded in the deck, such as `T4_cmd`/`T7_cmd` or `Fn_cmd`).
   - `SweepRunner._set_od_conditions()` applies `writes`; `_target_met()` checks `targets`; `run_sweep()` records `mode`, `converged`, `alt`, `dTs`, `MN`, `row_fields`, optional `PLA`, extracted columns, and `failure`.
   - Keeping `ODCommand` a frozen dataclass avoids per-point Pydantic overhead inside `SweepRunner`'s inner loop while mapping cleanly to declarative JSON definitions (`#79`) and future OD target modes (`#83`).
   - Guard `SweepRunner._set_linesearch_mode()` when `newton.linesearch` is `None` or lacks `'maxiter'`, so topologies with a bare `NewtonSolver` (such as `example_cycles/simple_turbojet.py`) run cleanly.
   - Derive numeric `float_columns` in `SweepRunner.run_sweep()` from `self._od_columns` and `input_cols` rather than hard-coding F404 column names.

3. **Require a shared core deck schema.**
   - Define `CORE_DECK_COLUMNS = ('Fn', 'Fg', 'TSFC', 'W', 'OPR')`. `validate_cycle_spec()` requires every core column to be present in `od_columns`.
   - Each entry in `od_columns` and `design_columns` is either `(rel_path, units)` or a callable `(prob, pt) -> float`.
   - `F404_CYCLE.design_columns` defines `DESIGN`-point mappings (including promoted `LP_Nmech`/`HP_Nmech` and `FAR_ab = Wf_ab = 0.0`), removing a blocker for `f404.studio` (`#46`).

4. **Preserve F404 as the default cycle with zero behavior change.**
   - Export `F404_CYCLE` (`F404CycleSpec`) from `f404` and use it as the default `cycle=` parameter in `design()` and the default `cycle` field on `Engine`.
   - Keep `DECK_COLUMNS`, `INPUT_COLUMNS`, `PLA_INPUT_COLUMNS`, `DESIGN_INPUT_PATHS`, `f404 verify`, and legacy 3-tuple command support in `SweepRunner` intact.
   - Allow omitting `mode` in `sweep()` / `run_point()` when `len(engine.cycle.modes) == 1`; F404 (`('dry', 'wet')`) still requires `mode='dry'` or `'wet'` when `pla` is not given.
   - In `_check_design_feasibility()`, emit the specific-thrust range hint only when `'W'` is the sole saturated `DESIGN` balance, `inputs` defines `fn_target`, and `DESIGN.perf.Fn` exists; otherwise fall back to the generic saturated-balance message.
   - Generalize `compare_decks.match_key(deck)` to match non-F404 `*_cmd` columns (`['mode', 'alt', 'dTs', 'MN', *cmd_cols]`) while keeping F404 throttle, PLA, and pre-`#27` deck behavior unchanged.
   - Defer CLI `--cycle` and `run.yml` `cycle:` selection until a second first-party cycle ships inside the `f404` package.

5. **Prove the contract on two upstream example topologies without modifying vendored code.**
   - Add single-OD `CycleSpec` adapters in `tests/cycle_spec_test.py` wrapping `example_cycles/simple_turbojet.py` (single spool, thrust-driven OD, bare `NewtonSolver`) and `example_cycles/high_bypass_turbofan.py` (cruise design at 35,000 ft / M0.8, CEA thermo, splitter, unmixed dual nozzles, `T4`-driven OD).

## Options Considered

- **Option A — Thin Python `CycleSpec` protocol + `ODCommand` dataclass (chosen):** Small surface area, zero runtime overhead in `SweepRunner`, keeps Pydantic validation on data models, unblocks `#46` immediately, and gives `#79` a clear target interface.
- **Option B — Build the GUI-free JSON loader from `#79` first:** Couples `#46` to JSON topology schema design decisions that are intentionally deferred.
- **Option C — Make `CycleSpec` a Pydantic `BaseModel`:** Requires `arbitrary_types_allowed=True` for methods and callables with little validation benefit beyond `validate_cycle_spec()`.

## Consequences

- `design()`, `run_point()`, `sweep()`, `Engine`, `SweepRunner`, and `compare_decks()` work for arbitrary single-OD pyCycle topologies while keeping `f404 verify` at `0.0` relative difference and committed F404 decks unchanged.
- `f404.studio` (`#46`) can build directly on `Deck` (`#86`) and `CycleSpec` (`#82`) without reaching into `MPMixedFlowTurbofan` or `problems.py` internals.
- Any future JSON cycle loader (`#79`) only needs to validate its JSON schema with Pydantic and return an object satisfying `CycleSpec`.
