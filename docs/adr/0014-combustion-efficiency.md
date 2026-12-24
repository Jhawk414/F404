# ADR-0014: Main-burner and afterburner combustion efficiency

**Status:** Accepted
**Date:** 2026-12-23
**Deciders:** @Jhawk414
**Issues:** [#35](https://github.com/Jhawk414/F404/issues/35). Related: [#8](https://github.com/Jhawk414/F404/issues/8), [#25](https://github.com/Jhawk414/F404/issues/25), [#33](https://github.com/Jhawk414/F404/issues/33), [#48](https://github.com/Jhawk414/F404/issues/48), [#60](https://github.com/Jhawk414/F404/issues/60).
**Builds on:** [ADR-0001](0001-single-engine-sizing.md), [ADR-0002](0002-single-od-topology.md), [ADR-0005](0005-public-python-api.md), [ADR-0008](0008-package-identity-and-pycycle-vendoring.md), [ADR-0012](0012-calibration-fitter.md), [ADR-0013](0013-hp-power-extraction.md).

## Context

`om-pycycle` 4.4.1's `Combustor` assumes complete (100%) combustion at every
operating point: `mix_fuel` adds all metered fuel to the gas composition and
releases its full heating value. Upstream
[`OpenMDAO/pyCycle#128`](https://github.com/OpenMDAO/pyCycle/pull/128) adds
`eff`, `LHV`, `Q_dot`, and `fuel_h`, but remains open and unreleased. Because
`main` depends on `om-pycycle>=4.4.1` (no vendored `pycycle/`, ADR-0008),
local patches to `pycycle/` are not an option.

Without combustion efficiency:
- Both main-burner and afterburner fuel flows are optimistic, increasingly so
  at altitude and part power where loading is higher.
- The `max_Tt7` calibration (17,700 lbf at SLS max AB) silently absorbs the
  missing afterburner inefficiency.
- The dry-mil TSFC gap (0.621 vs. 0.78–0.81 published) is slightly overstated,
  though most of that gap belongs to [#8](https://github.com/Jhawk414/F404/issues/8)
  and [#25](https://github.com/Jhawk414/F404/issues/25).

## Decision

1. **Add `CombustionEfficiency(om.ExplicitComponent)` in `src/f404/engine_model.py`**
   implementing Kurzke & Halliwell (2018), *Propulsion and Power*, pp. 524–525
   and 546–558 (DOI `10.1007/978-3-319-75979-1`):

   $$\frac{\Omega}{\Omega_{\text{ref}}} = \frac{W}{W_{\text{ref}}} \left(\frac{P_{t,\text{ref}}}{P_t}\right)^{1.8} \exp\!\left(\frac{T_{t,\text{ref}} - T_t}{540\text{ R}}\right), \qquad \eta = 1 - (1 - \eta_{\text{ref}})\left(\frac{\Omega}{\Omega_{\text{ref}}}\right)^B$$

   Combustor volume cancels in the ratio, so no geometry is required. Analytic
   partials are verified against complex step (`method='cs'`).

2. **Add an F404 combustor element (`EfficientCombustor`) using burned-fraction
   composition and conserved exit mass flow (Option B).**
   - `mix_fuel` burns `FAR_burned = eff * Fl_I:FAR`, so `composition_out`
     contains burned products only and total FAR stays near baseline values
     (within `AIR_JETA_TAB_SPEC`'s 0.05 table range).
   - `Wfuel = W_air_in * Fl_I:FAR` counts all metered fuel for `perf.Wfuel_*`
     and TSFC.
   - `Wout = W_in + Wfuel` conserves total mass flow into `out_stat.W` and
     downstream stations.
   - Unburned fuel enters the enthalpy balance at `fuel_h = 0.0 Btu/lbm`
     (`ht_out = W_in * ht_in / Wout`), consistent with `AIR_JETA_TAB_SPEC`.
   - The element exposes `eff` (default `1.0`) matching
     `OpenMDAO/pyCycle#128`'s input name and meaning so it can be swapped for
     upstream `pyc.Combustor` once released. `LHV` is omitted because the
     burned-fraction enthalpy balance under `AIR_JETA_TAB_SPEC` does not
     consume it (no ignored input).
   - `EfficientCombustor.setup()` raises `ValueError` for any
     `thermo_method != 'TABULAR'`, because `_BurnedFractionMix`'s
     `1 + sum(comp_in)` assumes tabular mass-ratio composition.

3. **Reference points and DESIGN wiring.**
   - Main burner: inlet `bld3.Fl_O`, reference `DESIGN.bld3.Fl_O` (connected
     DESIGN → OD like `a8_sched.A8_dsn`). At DESIGN, $\Omega \equiv
     \Omega_{\text{ref}}$, so `DESIGN.burner.eff` receives `burner_eff_ref`
     directly.
   - Afterburner: inlet `mixer_duct.Fl_O`, reference `DESIGN.mixer_duct.Fl_O`.
     Spike S3 showed `Omega_od / Omega_dsn = 0.9963` at SLS max AB, placing
     `eta_ab` within `+0.00033` of `ab_eff_ref`.

4. **Parameters in `DesignInputs` and `DESIGN_INPUT_PATHS`:**

   | Field | Default | Source / Status |
   |---|---|---|
   | `burner_eff_ref` | `0.995` | Kurzke & Halliwell (2018) main-burner reference |
   | `burner_eff_B` | `1.6` | Kurzke & Halliwell (2018) (range 1.34–1.94) |
   | `ab_eff_ref` | `0.90` | **Assumed** — no public F404 source (EJ200 fit is 0.975) |
   | `ab_eff_B` | `0.9` | EJ200 fit in Kurzke & Halliwell (2018) (TF30 estimates 1.4–2.1) |

   `AB_ETA` and `aug_ctrl.eta` remain the Rayleigh pressure-loss factor
   (ADR-0002) to avoid a naming clash.

5. **Keep `HPX = 0.0` hp (revisited per ADR-0013).**
   No sourced F404 power-extraction value was found, so `HPX` remains at its
   assumed default of `0.0` hp.

6. **Out-of-range efficiency handling and deck columns.**
   - No silent clamping. Converged points with non-finite or `<= 0` combustion
     efficiency (`burner.eff`, or `afterburner.eff` when wet) are rejected
     explicitly with failure tag `'eff_range'`.
   - `DECK_COLUMNS` adds `eta_burner` and `eta_ab`. On dry rows (`mode == 'dry'`
     or `DESIGN`), `eta_ab` is `NaN` (blank in CSV), and `compare_decks()`
     treats matching `NaN` in both decks as blank-in-both only for nullable
     columns (`_NULLABLE_COLUMNS = frozenset({'eta_ab'})`); blank non-nullable
     columns remain `invalid`.

7. **Omit Kurzke's EJ200 fuel-air correction.**
   That correction was read off an EJ200 chart rather than F404 data and is left
   out to keep the model thin and un-tuned.

## Options Considered

### Unburned-fuel thermo treatment

| Option | Total FAR at 20k ft / M0.8 max AB | `Fn` delta vs B | `TSFC` delta vs B | Assessment |
|---|---:|---:|---:|---|
| Option A: Metered composition + `CombustorLoss` (PR #128) | `0.05683` (past 0.05 limit) | `+0.18%` | `+1.14%` | Carries unburned fuel as equilibrium combustion products; stalls in `afterburner.out_stat` on study wet sweep |
| **Option B: Burned-fraction composition + conserved mass (chosen)** | **`0.05065`** (baseline) | baseline | baseline | Physically treats unburned fuel separately from burned products; keeps `AIR_JETA_TAB_SPEC` near its 0.05 limit; matches baseline convergence |

### Efficiency correlation

- **Constant `eff` per burner:** Rejected. Captures SLS ratings only and misses
  altitude/low-pressure efficiency drop-off.
- **King (NACA RM E57F26):** Rejected. The correlation is undefined at this
  model's afterburner inlet velocity (~812 ft/s), and its underlying rig data
  stop at 650 ft/s.
- **Kurzke & Halliwell (2018) loading correlation (chosen):** Single equation
  for both burners, geometry-free in ratio form, analytic partials, and matches
  baseline convergence.

## Spike Results (S1–S4)

Run as throwaway scripts outside the repo (Python 3.12, OpenMDAO 3.45.2,
`om-pycycle` 4.4.1):

- **S1 (Option A vs B):** Option A pushed total FAR to `0.0535–0.0568` across
  the tested corners (vs. `0.0486–0.0507` for Option B), differed from B by
  `0.10–0.18%` in `Fn` and `0.67–1.20%` in `TSFC`, and stalled in
  `OD.afterburner.out_stat` during the wet study sweep.
- **S2 (Convergence & dry root):** Option B matched baseline on the 36-point
  study grid (`35/36` dry, `32/36` wet; same `5000 ft / -20 R` failures). The
  SLS light-off walk kept `FAR_ab = 0.000e+00` dry and transitioned smoothly
  into wet.
- **S3 (AB reference state):** `DESIGN.mixer_duct.Fl_O` (`W=146.41`,
  `Pt=57.49`, `Tt=1502.26`) vs. SLS max-AB `OD.mixer_duct.Fl_O` (`W=146.32`,
  `Pt=57.54`, `Tt=1503.09`) gave `Omega_od / Omega_dsn = 0.9963` and
  `eta_ab = 0.90033` (diff `+0.00033`).
- **S4 (Sensitivity at SLS max AB, uncalibrated `Tt7 = 3607.68 R`):** Varying
  `ab_eff_ref` over `0.850 / 0.900 / 0.950 / 0.975` moved `TSFC` over
  `1.665 / 1.598 / 1.537 / 1.509` and `FAR_ab` over
  `0.0438 / 0.0414 / 0.0392 / 0.0382`. Varying `burner_eff_ref` from `1.000`
  to `0.995` moved SLS dry-mil `TSFC` from `0.6214` to `0.6244` (+0.48%).

## Valid Range and Consequences

- **Valid range:** `eta > 0` and finite, `Pt > 0`, `W > 0`, total FAR near
  `AIR_JETA_TAB_SPEC`'s 0.05 table limit. At lower `eta_ab` or high altitude,
  total FAR stays near today's values because only burned fuel enters the
  product composition, though `FAR_ab` itself rises toward its `0.06` upper
  bound.
- **Calibration:** `max_Tt7` is recalibrated to 17,700 lbf SLS max AB after
  this change. Efficiency is not tuned to match published TSFC; the remaining
  wet gap (~1.60 vs. 1.80–1.85 published) and dry gap (~0.624 vs. 0.78–0.81
  published) are reported honestly.
- **Revisit:** Swap `EfficientCombustor` for upstream `pyc.Combustor` once
  `OpenMDAO/pyCycle#128` is released, if upstream supports burned-fraction
  composition or `AIR_JETA_TAB_SPEC` is extended past 0.05 (tracked upstream in
  [`OpenMDAO/pyCycle#133`](https://github.com/OpenMDAO/pyCycle/issues/133)).
