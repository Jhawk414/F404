# ADR-0017: Gradients, studio, and calibration on the Rust backend

**Status:** Proposed
**Date:** 2026-12-25
**Deciders:** @Jhawk414
**Issues:** Related: [#8](https://github.com/Jhawk414/F404/issues/8), [#25](https://github.com/Jhawk414/F404/issues/25).
**Builds on:** [ADR-0006](0006-pla-definition.md), [ADR-0011](0011-f404-studio.md), [ADR-0012](0012-calibration-fitter.md), [ADR-0015](0015-rust-cycle-solver.md), [ADR-0016](0016-solver-backend-contract.md).

## Context

`solver="rust"` covers `design()`, `run_point()`, `sweep()`, and `verify` ([ADR-0016](0016-solver-backend-contract.md)). `f404.studio` and `calibrate()` still need an OpenMDAO `Problem`. Wave 3 moves them onto the backend boundary, with `pycycle` still the default and `uv sync` still pure Python.

Six gaps need a decision first:

1. An off-design output depends on a design input directly (`HPX`, duct losses) and through the `size:*` scalars that `DESIGN` passes to `OD` (25 dry, 28 wet).
2. Eleven `DesignInputs` fields are Python constants in the Rust trace, so the solver cannot differentiate with respect to them.
3. Component maps are piecewise linear. Their slopes jump at grid lines, and the SLS mil `OD` point lies on six of them.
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
- **Use one chain rule for power commands.** `mil_Tt4`, `max_Tt7`, and the `PlaSchedule` fields reach an `OD` point through `resolve_command()`. Multiply $dy/dT_{t4}$ and $dy/dT_{t7}$ by the derivatives of the resolved command, found by differencing `resolve_command()` alone with no engine solve. Each difference must stay in the same mode, so it becomes one-sided at a schedule landmark. A fixed `throttle` command does not move with `max_Tt7`, as on pyCycle.
- **Trace `fan_SMW` and `hpc_SMW`.** The stall line is a fixed 1-D table on both maps (strictly increasing in flow), so it can go in the trace and replace the Python post-processing.
- **Use finite differences only where no trace exists:** custom `derived` functions, and `gradient="fd"`. The existing `_fd_column()` bound handling applies: central inside the bounds, one-sided at a bound such as `HPX = 0`.
- **Differentiate the root that was returned.** Use the solution vector from the point's own solve, including after a retry. Unconverged points give `converged=False` and `NaN` rows, as today.

`SolverBackend` gains one method, which returns values and optional derivatives for one `DESIGN` or `OD` point. `studio.jacobian()` and `studio.sensitivities()` use the backend stored on the `Engine`.

### 2. Derivatives at map grid lines

At a grid line the derivative is not unique. Never raise, because SLS mil must work.

- Return the derivative for the map cell the solver used, which is the upper cell when the coordinate equals the grid line.
- Emit `MapKnotWarning`, a `UserWarning` subclass, when a solved map coordinate is within `1e-9` (relative) of an interior grid line **and** the map slopes on its two sides differ. Name the map axis and grid value.
- Emit each axis at most once per `jacobian()`, `sensitivities()`, or `calibrate()` call.

At a point on several grid lines, the solver picks a cell for each axis separately. The result is exact for that set of cells, but it need not equal the left or right derivative with respect to any single input. The documentation must say so.

Gas-table grid lines are not checked. The solution would have to land on one by coincidence, whereas SLS mil lands on map grid lines by construction: maps are scaled at their default coordinates.

### 3. Studio and calibration API

- `ProblemSession`, `DesignStudy`, and `calibrate()` accept `solver=`, `data_dir=`, and `gas_table=`, with the meaning and defaults from ADR-0016. They size engines, so they select the backend, as `design()` does. This extends ADR-0016 §1.
- On Rust, a session loads the tables once and calls `RustBackend.design()` for each case. Every solve starts from fixed guesses, so no state needs restoring. Worker processes receive paths and load their own tables.
- Rust study decks carry the `off_table` column. pyCycle study decks do not change.
- The Levenberg-Marquardt loop in ADR-0012 is shared and does not change.
- **`Ps3`** becomes a studio-only output (psi) on both backends, read from `hpc.Fl_O:stat:P` on pyCycle. The Rust trace sizes the HPC exit area at the same design Mach number, 0.2442. `f404_targets.yml` switches to `Ps3`. `Ps3` is not a deck column.
- Raw OpenMDAO paths keep working on pyCycle and raise `ValueError` on Rust, listing the supported names.
- **Units.** Rust converts with a small local table and raises `ValueError` for a unit it does not know. pyCycle keeps `openmdao.utils.units`, because raw paths can use any OpenMDAO unit. This narrows ADR-0016 §6, which planned to replace it for both.

### 4. `derived` functions

A `derived` function with one required positional argument receives a read-only `Mapping[str, float]` of named outputs: the `OD` deck columns plus `Ps3`, in deck units. It works on both backends. A function with two required arguments keeps receiving `(prob, pt)` on pyCycle and raises `TypeError` on Rust before any solve.

`specific_thrust` and `thermal_efficiency` accept both forms.

### 5. Structured pinned-bound error

Add `ErrorCode::AtBound` (`"at_bound"`) to `cycle-core`, carrying the variable, value, and bounds. It stays retryable from the default guess, like `not_converged`. `RustBackend` fills `InfeasibleDesignError.saturated` from the code instead of the message.

Callers that match `not_converged` see a new code, so `cycle_solver` moves to `0.3.0` and `RustBackend` requires `>=0.3.0,<0.4.0`. This replaces the range in ADR-0016 §1.

### 6. Verification

Every comparison uses the same gas table. "Relative to row scale" divides by the largest input-scaled derivative of that output.

| Check | Requirement |
|---|---|
| Totals away from grid lines: `DESIGN`, dry, wet, and PLA points, all inputs | `< 1e-6` relative to row scale vs. `compute_totals()` and vs. central differences |
| Totals at SLS mil | Report left, right, Rust, and pyCycle values for each output; require the warning |
| `DESIGN`-only F404 fit | Final parameters, residuals, objective, and SVD match pyCycle |
| Synthetic fit with `DESIGN`, dry, and wet targets | Same, and both recover the known parameters |
| Analytic and finite-difference fits on Rust | Final parameters match |
| Full `f404_targets.yml` | Start and first accepted step match. Report the iteration and cause where the paths split. Rust's final objective is no higher than pyCycle's |
| Existing pyCycle behavior | Full test suite passes; `f404 verify` and committed decks unchanged |

The last calibration row is a check on this file, not a general property. Two local fits that split at an unsolvable point can stop anywhere. Compare the objectives again at each solver's final point wherever the other solver converges there.

### 7. Out of scope

The dry A8 schedule and idle definition ([#8](https://github.com/Jhawk414/F404/issues/8), [#25](https://github.com/Jhawk414/F404/issues/25)) change the committed decks and stay out of Wave 3. So do CLI changes and the default-solver switch (Wave 4).

## Evidence

A throwaway study ran these on an Apple M5 with Python 3.12, `om-pycycle` 4.4.1, OpenMDAO 3.45.2, and `air_jeta_full.gtgas`. Some runs shared the machine, so treat the times as approximate. The code PR will measure them again.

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

**Calibration:**

| Fit | Solver | Iterations | `DESIGN` / `OD` solves | Objective | Time |
|---|---|---:|---:|---:|---:|
| `DESIGN` + dry + wet, synthetic, 3 parameters | Rust | 5 | 5 / 18 | `4.5e-16` | 0.03 s |
| | pyCycle | 5 | 5 / 18 | `4.0e-11` | 39.5 s |
| `DESIGN` targets only, 8 parameters | Rust | 13 | 35 / 0 | 25.505317 | 0.11 s |
| | pyCycle | 13 | 35 / 0 | 25.505317 | 86.7 s |
| Full `f404_targets.yml`, 8 parameters | Rust | 11 | 33 / 43 | 564.95 | 0.18 s |
| | pyCycle | 8 | 28 / 35 | 598.74 | 298 s |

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
| Schedule fields | Difference `resolve_command()` | Difference the whole engine | Adds solves and solver noise to a closed-form function |
| `derived` on Rust | Mapping of named outputs | Object that imitates `prob` | ADR-0016 rejects an OpenMDAO shim |
| Full-file parity | Start, first step, and objective check | Matching final parameters | The solvers lose the idle point at different steps |

## Consequences

**Easier:**
- Studies, sensitivities, and fits run on either solver through the same calls, and fits that took minutes take well under a second.
- Work on #8 and #25 can use the fast fitter. An A8 schedule parameter added as a traced input gets exact gradients from the same path.
- `derived` functions written against named outputs keep working when `om-pycycle` becomes optional in Wave 4.

**Harder:**
- Users see a warning at SLS mil, and the two solvers can report different derivatives there.
- Installed `cycle_solver` 0.2.x wheels must be rebuilt.
- Two unit-conversion paths exist until pyCycle becomes optional.

## Action Items

1. [ ] Review and accept this ADR (Wave 3a).
2. [ ] Wave 3b: `cycle_solver` 0.3.0, traced inputs and stall margins, the backend method, studio and calibration on Rust, `Ps3`, portable `derived` functions, and the verification above. Also remove the `engine is None` branches in `sweep()` and `run_point()`.
3. [ ] Wave 4: remove the remaining OpenMDAO imports from shared code.
