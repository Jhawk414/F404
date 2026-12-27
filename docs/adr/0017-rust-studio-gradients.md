# ADR-0017: Gradients, studio, and calibration on the Rust backend

**Status:** Accepted. Amended by [ADR-0019](0019-rust-solver-packaging.md): the studio defaults to `solver="rust"`.
**Date:** 2026-12-25
**Deciders:** @Jhawk414
**Issues:** Related: [#8](https://github.com/Jhawk414/F404/issues/8), [#25](https://github.com/Jhawk414/F404/issues/25).
**Builds on:** [ADR-0006](0006-pla-definition.md), [ADR-0011](0011-f404-studio.md), [ADR-0012](0012-calibration-fitter.md), [ADR-0015](0015-rust-cycle-solver.md), [ADR-0016](0016-solver-backend-contract.md).

## Context

`solver="rust"` covers `design()`, `run_point()`, `sweep()`, and `verify` ([ADR-0016](0016-solver-backend-contract.md)). `f404.studio` and `calibrate()` still need an OpenMDAO `Problem`. Wave 3 moves them onto the backend boundary, with `pycycle` still the default and `uv sync` still pure Python.

Six gaps need a decision first:

1. An off-design output depends on a design input directly (`HPX`, duct losses) and through the `size:*` scalars that `DESIGN` passes to `OD` (24 dry, 27 wet).
2. Eleven `DesignInputs` fields are Python constants in the Rust trace, so the solver cannot differentiate with respect to them.
3. Component maps and the gas table are piecewise linear. Their slopes jump at grid lines. The SLS mil `OD` point lies on six map grid lines, and `Tt4 = 2900 R`, a default dry throttle level, is a gas-table temperature node.
4. `docs/calibration/f404_targets.yml` reads HPC discharge static pressure through the OpenMDAO path `hpc.Fl_O:stat:P`, which ADR-0016 rejects on Rust.
5. `derived` functions receive `(prob, pt)`, and Rust has no `prob`.
6. `RustBackend` finds a pinned balance by searching the error text.

Matching pyCycle on the same gas table is **verification**, not **validation** against a real F404.

## Decision

### 1. Total derivatives through `DESIGN`

Solve `DESIGN`, then `OD`, and chain their derivatives. For a design input $u$ and sizes $s$:

$$\frac{dy_{\text{OD}}}{du} = \frac{\partial y_{\text{OD}}}{\partial u} + \frac{\partial y_{\text{OD}}}{\partial s}\frac{ds}{du}$$

Each term is already a total derivative of its own converged point, from the implicit function theorem in `Program::totals()`. `cycle_solver.through_design()` implements this chain, so no new solver math is needed.

- **Trace every `DesignInputs` field as an input where it is used.** This covers the 24 fields in `DESIGN_INPUT_PATHS`. `max_Tt7` enters only as an off-design command.
- **Use one chain rule for power commands.** `mil_Tt4`, `max_Tt7`, and the `PlaSchedule` fields reach an `OD` point through `resolve_command()`. Multiply $dy/dT_{t4}$ and $dy/dT_{t7}$ by the derivatives of the resolved command, found by differencing `resolve_command()` alone with no engine solve. `resolve()` has three linear segments: idle to MIL, the flat part up to the afterburner gate, and the gate to max AB. Each difference must stay in the segment `resolve()` picks for the unperturbed point. At a landmark it is therefore one-sided, on that segment's side. For example, at `PLA = mil_pla` the idle-to-MIL segment applies, and raising `mil_pla` stays on it. A fixed `throttle` command does not move with `max_Tt7`, as on pyCycle.
- **Trace `fan_SMW` and `hpc_SMW`.** The stall line is a fixed table on both maps, strictly increasing in flow. Trace it with the 2-D map lookup, which extrapolates linearly, with off-map flagging turned off. Do not use `Engine.schedule()`: it raises outside its table, and points that converge today would fail.
- **Use finite differences only where no trace exists:** custom `derived` functions, and `gradient="fd"`. The existing `_fd_column()` bound handling applies: central inside the bounds, one-sided at a bound such as `HPX = 0`.
- **Differentiate the root that was returned.** Use the solution vector from the point's own solve, including after a retry. Unconverged points give `converged=False` and `NaN` rows, as today.

`SolverBackend` gains one method, which returns values and optional derivatives for one `DESIGN` or `OD` point. `studio.jacobian()` and `studio.sensitivities()` use the backend stored on the `Engine`.

### 2. Derivatives at table grid lines

At a grid line the derivative is not unique. Never raise, because SLS mil must work.

- Return the derivative for the table cells the solver used.
- Emit `TableKnotWarning`, a `UserWarning` subclass, when a coordinate is within `1e-9` (relative) of an interior grid line **and** the table slopes on its two sides differ. Name the axis and grid value.
- Emit each axis at most once per `jacobian()`, `sensitivities()`, or `calibrate()` call.

The check covers two kinds of coordinate:

- **Off-design map coordinates.** `DESIGN` map coordinates are fixed at the map defaults. No derivative passes through them, so they are not checked.
- **Commanded `Tt4` and `Tt7` against the gas-table temperature axis**, at `DESIGN` and `OD`, when the command moves with a requested input. Users pick these values, and round numbers can be nodes. A fixed `throttle` moves with no input, so it does not warn.

Other gas-table coordinates are solved values that would reach a node only by coincidence. They are not checked, and the documentation must say so.

**The side is unspecified.** Rounding can put a coordinate just below its grid line, so a tiny change in the starting guess can change the side. At a point on several grid lines, each axis gets its own side. The result is exact for that set of cells, but it need not equal the left or right derivative with respect to any single input. Tests must accept either side and must not pin a value there.

### 3. Studio and calibration API

- `ProblemSession`, `DesignStudy`, and `calibrate()` accept `solver=`, `data_dir=`, and `gas_table=`, with the meaning and defaults from ADR-0016. They size engines, so they select the backend, as `design()` does. This extends ADR-0016 §1.
- On Rust, a session loads the tables once and calls `RustBackend.design()` for each case. Every solve starts from fixed guesses, so no state needs restoring. Worker processes receive paths and load their own tables.
- Rust study decks carry the `off_table` column. pyCycle study decks do not change.
- The Levenberg-Marquardt loop in ADR-0012 is shared and does not change.
- **`Ps3`** becomes a studio-only output (psi) on both backends, read from `hpc.Fl_O:stat:P` on pyCycle. The Rust trace sizes the HPC exit area at the same design Mach number, 0.2442. `f404_targets.yml` switches to `Ps3`. `Ps3` belongs to the F404 cycle only, because a custom `CycleSpec` may have no `hpc` element. It is not a deck column.
- Raw OpenMDAO paths keep working on pyCycle and raise `ValueError` on Rust, listing the supported names.
- **Units.** Rust converts with a small local table and raises `ValueError` for a unit it does not know. pyCycle keeps `openmdao.utils.units`, because raw paths can use any OpenMDAO unit. This narrows ADR-0016 §6, which planned to replace it for both.

### 4. `derived` functions

A portable `derived` function takes one positional argument: a read-only `Mapping[str, float]` of named outputs. These are the `OD` deck columns plus `Ps3`, in deck units. Extra options must be keyword-only.

- **pyCycle:** a function that accepts a second positional argument, required or optional, receives `(prob, pt)` as it does today. Any other function receives the mapping.
- **Rust:** a function that can be called with one positional argument receives the mapping. A function that requires two raises `TypeError` before any solve.

`specific_thrust` and `thermal_efficiency` make `pt` optional and accept both forms, so their pyCycle results do not change.

### 5. Structured pinned-bound error

Add `ErrorCode::AtBound` (`"at_bound"`) to `cycle-core`, carrying the variable, value, and bounds. It stays retryable from the default guess, like `not_converged`. `RustBackend` fills `InfeasibleDesignError.saturated` from the code instead of the message, and adds `at_bound` to the codes that trigger its alternate `DESIGN` guesses.

Callers that match `not_converged` see a new code, so `cycle_solver` moves to `0.3.0` and `RustBackend` requires `>=0.3.0,<0.4.0`. This replaces the range in ADR-0016 §1. The `failure` tag on affected Rust off-design rows changes from `not_converged:...` to `at_bound:...`.

### 6. Verification

Every comparison uses the same gas table. "Relative to row scale" divides by the largest input-scaled derivative of that output. For totals, pyCycle runs with `atol = 1e-7` on `DESIGN` and `OD`. Its default `1e-5` alone causes differences of up to `2.6e-05`. Central differences step each input by `1e-6` relative (`1e-5` for `HPX`).

| Check | Requirement |
|---|---|
| Totals at `DESIGN`, interior dry and wet, and PLA points, all `DesignInputs` fields | `< 1e-6` relative to row scale vs. `compute_totals()` and vs. central differences |
| Totals at SLS max AB | `< 1e-6` vs. `compute_totals()`; `< 1e-5` vs. central differences |
| `PlaSchedule` fields | vs. differences of the Rust engine (`compute_totals()` does not cover them): `< 1e-6` inside a segment, `< 1e-4` at landmarks, where the one-sided check has larger truncation error |
| Outputs whose true derivative is zero, such as dry `A8` vs. `PlaSchedule` fields | Elasticity below `1e-6` in absolute value, because row scale would divide noise by noise |
| Totals at SLS mil and at `mil_Tt4 = 2900 R` | Report left, right, Rust, and pyCycle values for each output; require the warning, not a side |
| Traced stall margins | The same `v0.11.0` deck rows converge, and `fan_SMW` and `hpc_SMW` match the current values to `1e-9` |
| `DesignStudy` | Rust matches pyCycle on a small sizing and off-design study within the ADR-0015 tolerances; `workers=1` and `workers=4` are identical |
| Existing studio and calibration tests | Tests that use only the public API and named outputs also run on Rust. Tests of raw paths, `engine.prob`, or custom cycles stay on pyCycle |
| `DESIGN`-only F404 fit | Final parameters, residuals, objective, and SVD match pyCycle |
| Synthetic fit with `DESIGN`, dry, and wet targets | Same, and both recover the known parameters |
| Analytic and finite-difference fits on Rust | Final parameters match |
| Full `f404_targets.yml` | Start and first accepted step match. Report the iteration and cause where the paths split. Rust's final objective is no higher than pyCycle's, with both final points scored on Rust (amended by [ADR-0019](0019-rust-solver-packaging.md) section 8) |
| Existing pyCycle behavior | Full test suite passes; `f404 verify` and committed decks unchanged |

The last calibration row is a check on this file, not a general property. Two local fits that split at an unsolvable point can stop anywhere. Compare the objectives again at each solver's final point wherever the other solver converges there.

### 7. Amendments to ADR-0015

ADR-0015 lists two Wave 3 exit criteria that this ADR changes:

- **Test files.** `tests/studio_test.py` and `tests/calibration_test.py` were to pass on Rust in full. Some of their tests exercise raw OpenMDAO paths, `engine.prob`, or custom cycles, which ADR-0016 rejects on Rust. The table above says which ones must run there.
- **Imports.** OpenMDAO and pyCycle imports were to live only in the pyCycle backend. That moves to Wave 4. Until then `DesignConvergenceError` inherits from `om.AnalysisError` (ADR-0016 §4), so shared code needs OpenMDAO installed anyway.

### 8. Out of scope

The dry A8 schedule and idle definition ([#8](https://github.com/Jhawk414/F404/issues/8), [#25](https://github.com/Jhawk414/F404/issues/25)) change the committed decks and stay out of Wave 3. So do CLI changes and the default-solver switch (Wave 4).

## Evidence

A throwaway study ran these on an Apple M5 with Python 3.12, `om-pycycle` 4.4.1, OpenMDAO 3.45.2, and `air_jeta_full.gtgas`. The totals and SLS mil tables use `HPX = 150 hp`; the fits start from the default 0 hp. pyCycle ran at `atol = 1e-7` on `OD` for the totals table. Some runs shared the machine, so treat the times as approximate. The code PR will measure them again.

**Totals for 12 outputs and 24 design inputs (`HPX = 150 hp`), worst difference relative to row scale:**

| Point | Rust vs. central FD | Rust vs. `compute_totals()` |
|---|---:|---:|
| Dry, 5,000 ft, M 0.5, `Tt4 = 2900 R` | `1.7e-08` | `1.1e-07` |
| Wet, 5,000 ft, M 0.5, `Tt7 = 3500 R` | `3.5e-07` | `4.0e-08` |
| SLS max AB | `2.5e-06` | `1.6e-07` |

At SLS max AB, pyCycle's totals differ from the same finite differences by the same `2.5e-06`. The finite differences are therefore the likely source.

**SLS mil.** The point lies on six grid lines whose slopes all change: fan `NcMap = 1.0` and `RlineMap = 2.0`, and `NpMap = 100` and `PRmap = 6.0` on both turbines. Elasticities with respect to `mil_Tt4` at a fixed `Tt4 = 3100 R` command:

| Output | Rust | `compute_totals()` | FD, step up | FD, step down |
|---|---:|---:|---:|---:|
| `Fn` | -2.285 | -2.867 | -2.867 | -2.278 |
| `TSFC` | -1.105 | -1.006 | -1.006 | -1.105 |
| `W` | -0.922 | -1.337 | -1.337 | -0.918 |
| `BPR` | +7.263 | +7.461 | +7.461 | +7.251 |
| `fan_PR` | -1.588 | -2.047 | -2.047 | -1.584 |

pyCycle lands on one side and Rust close to the other. At `Tt4 = 3099 R`, Rust matches central differences to `2.4e-07`.

**Gas-table node.** `DESIGN` elasticities to `mil_Tt4` on Rust, by one-sided difference at default inputs:

| `mil_Tt4` | `W`, step down / up | `TSFC`, step down / up |
|---|---:|---:|
| 2900 R (node) | 0.142 / 0.174 | -0.276 / -0.346 |
| 2890 R | 0.195 / 0.195 | -0.392 / -0.392 |

**Traced stall margins.** With the 2-D map lookup, the same 790 dry and 784 wet `v0.11.0` deck rows converge. `fan_SMW` and `hpc_SMW` match the current values to `1.4e-14`, and `Fn` and `W` are identical.

**Calibration:**

| Fit | Solver | Iterations | `DESIGN` / `OD` solves | Objective | Time |
|---|---|---:|---:|---:|---:|
| `DESIGN` + dry + wet, synthetic, 3 parameters | Rust | 5 | 5 / 18 | `4.5e-16` | 0.03 s |
| | pyCycle | 5 | 5 / 18 | `4.0e-11` | 39.5 s |
| `DESIGN` targets only, 8 parameters | Rust | 13 | 35 / 0 | 25.505317 | 0.11 s |
| | pyCycle | 13 | 35 / 0 | 25.505317 | 86.7 s |
| Full `f404_targets.yml`, 8 parameters | Rust | 11 | 33 / 43 | 564.95 | 0.18 s |
| | pyCycle | 8 | 28 / 35 | 598.74 | 298 s |

- These fits predate the bounded step ([ADR-0012](0012-calibration-fitter.md), amended for [#117](https://github.com/Jhawk414/F404/issues/117)). The [benchmark summary](../../benchmarks/f404/studio_summary.md) has the current results.
- The synthetic fits recover the known parameters to better than `4e-08` relative.
- The `DESIGN`-only fits stop as `stalled` on both solvers, at the same parameters to the 9 digits printed.
- **The full file converges on neither solver.** Both stop on `damping_max`. They match at the start (singular values to `1.4e-09`) and through iteration 1 (objective 740.366), then split at iteration 2.
- The cause is the `sls_idle_1500` point. A8 is fixed, so nozzle pressure ratio falls to 1.061 at `Tt4 = 1500 R`. Lowering `Tt4` further on the default engine, pyCycle fails by 1450 R and Rust by 1400 R. Trial steps that lose the point are rejected, and the solvers lose it at different steps.
- At pyCycle's final point, the two solvers' objectives agree to `6.3e-07` relative. At Rust's final point, pyCycle does not converge the idle point, so that objective cannot be cross-checked.

## Options Considered

| Decision | Chosen | Rejected | Why |
|---|---|---|---|
| `DESIGN -> OD` totals | Chain two converged points | One coupled `DESIGN` + `OD` solve | Gives the same derivative with a larger Jacobian and a new trace for each mode |
| Derivative at a grid line | Solver's own cell, with a warning | Raise, or return `NaN` | Breaks SLS mil and any fit that uses it |
| | | Average of the two sides | Matches neither side of the model |
| | | Smooth the maps | Changes results and breaks parity |
| Stall-line lookup | 2-D map lookup | 1-D `Engine.schedule()` | Raises outside its table and loses points that converge today |
| Schedule fields | Difference `resolve_command()` | Difference the whole engine | Adds solves and solver noise to a closed-form function |
| `derived` on Rust | Mapping of named outputs | Object that imitates `prob` | ADR-0016 rejects an OpenMDAO shim |
| Full-file parity | Start, first step, and objective check | Matching final parameters | The solvers lose the idle point at different steps |

## Consequences

**Easier:**
- Studies, sensitivities, and fits run on either solver through the same calls, and fits that took minutes take well under a second.
- Work on #8 and #25 can use the fast fitter. An A8 schedule parameter added as a traced input gets exact gradients from the same path.
- `derived` functions written against named outputs keep working when `om-pycycle` becomes optional in Wave 4.

**Harder:**
- Users see a warning at SLS mil and at commanded temperatures on a gas-table node, and the two solvers can report different derivatives there.
- Installed `cycle_solver` 0.2.x wheels must be rebuilt.
- Two unit-conversion paths exist until pyCycle becomes optional.

## Action Items

1. [x] Review and accept this ADR (Wave 3a).
2. [x] Wave 3b: `cycle_solver` 0.3.0, traced inputs and stall margins, the backend method, studio and calibration on Rust, `Ps3`, portable `derived` functions, and the verification above. Also remove the `engine is None` branches in `sweep()` and `run_point()`.
3. [ ] Wave 4: remove the remaining OpenMDAO imports from shared code.
