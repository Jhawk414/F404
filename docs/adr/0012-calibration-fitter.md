# ADR-0012: Gradient-assisted least-squares calibration in `f404.studio`

**Status:** Accepted
**Date:** 2026-12-21. Amended 2026-12-26 ([#117](https://github.com/Jhawk414/F404/issues/117)): the step is solved inside the bounds.
**Deciders:** @Jhawk414
**Issues:** [#48](https://github.com/Jhawk414/F404/issues/48). Related: [#46](https://github.com/Jhawk414/F404/issues/46), [#35](https://github.com/Jhawk414/F404/issues/35), [#25](https://github.com/Jhawk414/F404/issues/25), [#8](https://github.com/Jhawk414/F404/issues/8).
**Builds on:** [ADR-0002](0002-single-od-topology.md), [ADR-0005](0005-public-python-api.md), [ADR-0006](0006-pla-definition.md), [ADR-0009](0009-deck-container-and-optional-pandas.md), [ADR-0010](0010-multi-topology-cycle-spec.md), [ADR-0011](0011-f404-studio.md).

## Context

`f404.studio` (`#46`, ADR-0011) provides `ProblemSession` (fast, history-free re-solves of a single `om.Problem` across `DESIGN` and `OD`) and `studio.jacobian()` (analytic OpenMDAO `compute_totals()` with central-FD fallback for non-OpenMDAO schedule inputs and custom derived callables). Calibration (`#48`) builds on those primitives to fit `DesignInputs` (and later `PlaSchedule` or raw OpenMDAO paths) to published engine performance targets across `DESIGN` and multiple off-design conditions.

Key constraints from the codebase and roadmap:

- The model keeps a single `OD` point (`ADR-0002`), so multi-condition Jacobians must be assembled sequentially outside OpenMDAO rather than inside a multi-OD `om.Problem`.
- Committed decks (`deck/`), default `DesignInputs`, and `f404 verify` baseline values must not move until combustion efficiency (`#35`) lands; the fitter itself must be verified on dry and synthetic problems first, while wet/max-AB targets remain documented and toggleable (`enabled: false`).
- Literature values mix provenance (`[M-DIR]`, `[M-SPEC]`, `[M-MOD]`, `[M-PLOT]`) and station definitions (e.g., `PS3` vs. `Pt3`, `T5` station ambiguity). The targets schema must make station, source, and provenance mandatory per entry.
- Design parameters span six orders of magnitude (e.g., duct `dPqP ~ 0.01` vs. `LP_Nmech ~ 10,000 rpm`), and some combinations are weakly identifiable from sparse test data.

## Decision

1. **Add `src/f404/studio/calibration.py` and re-export from `f404.studio`.**
   Public API: `CalibrationTarget`, `TargetCondition`, `ParameterSpec`, `CalibrationConfig`, `SVDReport`, `CalibrationResult`, `load_targets`, `calibrate`, and `save_calibration`.

2. **Solve scaled, weighted, regularized nonlinear least squares.**
   Over the set of converged enabled targets $\mathcal{C}$ and box-constrained parameters $l \le x \le u$:
   $$S(x) = \sum_{i \in \mathcal{C}} \left(\frac{y_i(x) - y_i^*}{\sigma_i}\right)^2 + \lambda \sum_{j=1}^{n} \left(\frac{x_j - x_{0,j}}{s_j}\right)^2$$
   Bounds $l, u$ are derived from Pydantic field constraints (`gt`, `ge`, `lt`, `le`) on `cycle.inputs_model` / `cycle.schedules_model`, intersected with optional `ParameterSpec` overrides. Characteristic scales $s_j = |x_{0,j}|$ (falling back to $1.0$ when $|x_{0,j}| \le 10^{-6}$, or explicit `ParameterSpec.scale`) keep regularization and damping dimensionless across mixed units.

3. **Use a bounded Levenberg-Marquardt loop on `ProblemSession`.**
   - In scaled coordinates $z = (x - x_0)/s$, each step solves
     $$\min_{l_z \le z + d \le u_z} \; \|J d + r\|^2 + \lambda \|z + d\|^2 + \mu \|d\|^2$$
     with `scipy.optimize.lsq_linear(method='bvls')`. The first version solved for the free variables without bounds and clipped the result, which can turn a downhill step uphill and made fits stall at a bound.
   - Trial evaluations skip `compute_totals()` (`compute_jacobian=False`) and are rejected cleanly—increasing $\mu$—if `DESIGN` raises `om.AnalysisError`/`RuntimeError`/`ValueError` (including `InfeasibleDesignError`, `DesignConvergenceError`, and schedule/Pydantic validation errors), if any previously converged target is lost, or if the objective does not decrease on the current converged set.
   - Non-converged OD points are excluded from the linear system rather than poisoning $J$, and reported in the residual `Deck`.
   - `gradient='analytic' | 'fd'` executes the exact same loop for apples-to-apples finite-difference verification and solve-cost accounting.
   - Imports SciPy, which OpenMDAO already requires, so nothing new is installed. `pyproject.toml` declares it.

4. **Enforce provenance and station metadata in a strict YAML targets schema.**
   `CalibrationConfig` uses `StrictModel` and `_UniqueKeyLoader` (matching `load_config()`). Each `CalibrationTarget` requires non-empty `station`, `source`, and `provenance` (`M-DIR`, `M-SPEC`, `M-MOD`, `M-PLOT`), plus `sigma > 0` and an `enabled: bool = True` flag so held wet/max-AB targets stay documented alongside active dry targets.

5. **Share per-point Jacobian evaluation and unit conversion in `src/f404/studio/sensitivities.py`.**
   Factor `_evaluate_point()` out of `jacobian()` to support point-relative OpenMDAO paths (e.g., `hpc.Fl_O:stat:P` for `PS3`), OpenMDAO `convert_units` scaling on both `y` and `J` rows, a `compute_jacobian=False` fast path for LM trial steps, and caller-provided `ProblemSession` reuse for FD fallback. Keep existing `jacobian()` and `sensitivities()` signatures unchanged.

6. **Report identifiability via full SVD of the dimensionless weighted data Jacobian.**
   Compute $J_{\text{scaled}} = \mathrm{diag}(1/\sigma)\,J_{\text{data}}\,\mathrm{diag}(s) = U \Sigma V^T$ (`np.linalg.svd(..., full_matrices=True)`). `SVDReport` records singular values, condition number, effective rank (relative to `svd_rtol`), and weak/null-space right singular vectors indicating parameter combinations the data cannot separate.

## Options Considered

- **Option A — Bounded LM on `ProblemSession` (chosen):** Clean handling of `DESIGN` exceptions, dropped OD points, cheap Jacobian-free trial steps, exact analytic-vs-FD parity, and nothing new to install.
- **Option B — `scipy.optimize.least_squares(method='trf')`:** Mature trust-region solver, but expects a fixed-length residual vector without mid-optimization drops of unconverged OD points, requires exception-to-penalty hacks for infeasible `DESIGN` steps, and complicates exact solve-cost comparison against the same FD loop.
- **Option C — Multi-OD `om.ScipyOptimizeDriver`:** Reopens ADR-0002's single-OD topology and couples optimization directly to `MPMixedFlowTurbofan`.

## Consequences

- `f404.studio.calibrate()` works across `F404_CYCLE` and any other `CycleSpec` topology.
- Dry calibration and synthetic recovery tests run without moving committed decks or baseline values; wet/max-AB targets can be enabled once `#35` lands.
- `studio.jacobian()` and `studio.calibrate()` share one derivative code path with consistent unit handling and `ProblemSession` state resets.
