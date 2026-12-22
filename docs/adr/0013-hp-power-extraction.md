# ADR-0013: HP power extraction as a design input, defaulting to 0 hp

**Status:** Accepted
**Date:** 2026-12-21
**Deciders:** @Jhawk414
**Issues:** [#60](https://github.com/Jhawk414/F404/issues/60). Related: [#35](https://github.com/Jhawk414/F404/issues/35), [#91](https://github.com/Jhawk414/F404/issues/91), [#8](https://github.com/Jhawk414/F404/issues/8), [#25](https://github.com/Jhawk414/F404/issues/25).
**Builds on:** [ADR-0005](0005-public-python-api.md), [ADR-0011](0011-f404-studio.md), [ADR-0012](0012-calibration-fitter.md).

## Context

The model set `hp_shaft.HPX` to 250 hp, but all four shaft balances read
`pwr_in` / `pwr_out`. pyCycle's `Shaft` applies `HPX` and `fracLoss` only in
`pwr_in_real` / `pwr_out_real`, so the engine was sized, calibrated and swept
with no extraction. Upstream has the same defect in `mixedflow_turbofan.py`
([OpenMDAO/pyCycle#127](https://github.com/OpenMDAO/pyCycle/issues/127), open);
`high_bypass_turbofan.py` connects the `_real` outputs on both spools.

Once the balances read the `_real` outputs, the value matters. At 250 hp,
DESIGN TSFC rises 1.4%, BPR falls from 0.753 to 0.721, and SLS max-AB thrust
falls to 17,629 lbf, off the 17,700 lbf that `max_Tt7` is calibrated to.
Combustion efficiency (#35) will move the same outputs again.

## Decision

1. **Connect `pwr_in_real` / `pwr_out_real` on both spools, at DESIGN and OD.**
   The LP shaft has no extraction and `fracLoss` is 0, so its results don't
   change, but a later loss or extraction there will take effect.
2. **Add `DesignInputs.HPX`, in hp, with pyCycle's sign: positive is power taken
   off the HP shaft.** It must be at least 0. There is no upper bound; a value
   the cycle can't supply fails in the solve.
3. **Default to 0 hp.** This is what the calibration, `verify_reference.json`
   and the committed decks have always represented.
4. **Hold one value at DESIGN and every OD point,** as a cycle parameter like
   the duct losses and bleeds. One path gives the total derivative.

## Options considered

| Default | Assessment |
|---|---|
| **0 hp (chosen)** | Results match the previous model bit for bit. Baselines move once, after #35 |
| 250 hp | The value the model always declared, but has no F404 source. Moves `verify` and the test baselines now and again with #35, breaks the max-AB calibration, and leaves the committed decks disagreeing with the code until #91 |

| OD extraction | Assessment |
|---|---|
| **Same as DESIGN (chosen)** | No new inputs or states |
| Separate OD value or a schedule | More realistic at idle and altitude, where a fixed load is a larger share of core power. Waits for data to set it |

## Consequences

- `HPX` works in Python, the YAML `design:` block, `DesignStudy`,
  `sensitivities()` and `calibrate()`, and its Jacobian column is no longer zero.
- The default sits on its lower bound, so `jacobian()` now takes one-sided
  differences at field bounds, as `calibrate()` already did. Before, a central
  step went below 0 and failed validation. `HPX` also declares
  `fd_scale = 100` hp, so the default step is 0.01 hp; 1e-4 hp is lost in solver
  noise at some wet points.
- Normalized elasticity is `NaN` at the default, since `value_x` is 0; use `dydx`.
- Revisit the default when #35 lands and before #91 regenerates the decks. A
  nonzero default needs a sourced value and a new `max_Tt7` calibration.
