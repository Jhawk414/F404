# ADR-0020: Dry nozzle area schedule, flight idle and PLA as the primary power axis

**Status:** Accepted
**Date:** 2026-12-26
**Deciders:** @Jhawk414
**Issues:** [#8](https://github.com/Jhawk414/F404/issues/8) (dry half), [#25](https://github.com/Jhawk414/F404/issues/25). Related: [#3](https://github.com/Jhawk414/F404/issues/3), [#83](https://github.com/Jhawk414/F404/issues/83), [#115](https://github.com/Jhawk414/F404/issues/115), [#116](https://github.com/Jhawk414/F404/issues/116).
**Builds on:** [ADR-0002](0002-single-od-topology.md), [ADR-0006](0006-pla-definition.md), [ADR-0014](0014-combustion-efficiency.md), [ADR-0016](0016-solver-backend-contract.md), [ADR-0017](0017-rust-studio-gradients.md).
**Amends:** ADR-0002 (fixed dry throat, choked off-design nozzle and its reading of fan Rline) and ADR-0006 (`idle_Tt4`, the dry PLA ramp and the default sweep axis).

## Context

Dry off-design points hold A8 at the DESIGN throat. The F404 opens its nozzle toward idle, and PLA 31 in the model (Tt4 = 2500 R) still makes 53% of MIL thrust. Issues #8 and #25 ask for a dry A8 schedule and an idle that means something. Default sweeps still command Tt4 and Tt7, which no pilot or engine control sets directly.

The spikes also found that both solvers force the throat to Mach 1 at all power settings: pyCycle through `nozzType='CD'`, Rust through the matching assumption. At sea level static the throat unchokes below about Tt4 = 2200 R, so today's idle answers would be wrong even with the right area. At Tt4 = 1500 R with a fixed nozzle, the forced-sonic throat gives 664 lbf where the unchoked one gives 973 lbf.

### What the engine does

PLA below is the GE engine scale of ADR-0006. The CF-18 and F-18 reports use an airframe scale (35 deg idle, 102 deg MIL). This ADR maps it linearly as `GE = 31 + (airframe - 35) * 56/67`, which is inferred from the two landmarks.

| Source | Kind | Dry nozzle or idle evidence |
|---|---|---|
| Test cell screen, 2017 (listed as MCAS Iwakuni in [open-engine-data](https://github.com/Jhawk414/open-engine-data/blob/main/engines/f404/README.md)) | Measured, ground | Nozzle reads 75.7% open at PLA 18.1 and at PLA 21.4. N2 65.0%, fuel 941 lbm/h |
| Hadzic et al. 2010, ASME GT2010-23402, Figs. 7 and 12 | Measured, ground | Nozzle about 76% open at airframe PLA 20 and 33, 16.5% at PLA 77 to 95, 25 to 29% at intermediate. Flight idle thrust per unit airflow about 16% of intermediate |
| NASA TM-4591, Fig. 6 (X-29A, about 19,750 ft) | Measured, flight, read from a plot | A8 about 249 to 254 in² at MIL, 248 at PLA 56, 377 near idle. The idle reading had not settled. The nozzle starts to open near PLA 45 |
| Frith 1985, ADA164562, Fig. 28 | Published schedule | Sketch with no area scale. Open and flat at idle (about PLA 14 to 33), closed at loiter (43 to 60), partly open at cruise (66 to 81), closed again just before MIL. Temperature trim opens it from there |
| Yuhas and Ray 1992, NASA TM-104247 | Control description | Below MIL, A8 follows PLA alone. N2 follows PLA and T2.5 |
| Johnson 1990, NASA TM-4240, Figs. 9(e) and 10(e) | GE model output, flight | 400 in² at PLA 31 at 35,000 ft, at both Mach 0.2 and Mach 0.7. 220 to 235 in² at MIL |
| Ennix et al. 1993, NASA TM-4538 | Thrust and area calculated from flight measurements | 249 in² at part power and 264 at MIL on the ground |

The two ground measurements agree that the nozzle sits about 76% open at ground idle, far wider than at MIL. The idle-to-MIL area ratio is 1.50 in the X-29A record and 1.7 to 1.8 in the GE model.

**The real control uses more than PLA.** Johnson says the GE model schedules A8 on PLA, ambient pressure, fan speed, exhaust gas temperature and inlet temperature. Yuhas and Ray describe PLA alone below MIL, and fan speed and turbine exit temperature control at MIL and above. A PLA-only factor is therefore a simplification below MIL. The GE model's idle area does not change between Mach 0.2 and 0.7, which supports keeping the nozzle open at flight idle.

**Limits of the data.** Percent open is not percent of maximum area, and no source gives the conversion. The X-29A ratio uses an idle point that was still moving. The test cell engine may be a -402; the variant is unconfirmed. Its load cell reads -2,053 lbf at idle. The nozzle pressure reading implies about 300 lbf, with a range of 220 to 520 lbf, so this ADR uses neither value as a target.

## Decision

### 1. Multiply the DESIGN throat area by an explicit factor of PLA

$$A_8 = A_{8,\text{design}} \, f(\text{PLA}) \, (\text{wet law of ADR-0002})$$

$$f = \begin{cases} f_{\text{idle}} & \text{PLA} \le 31 \\ f_{\text{idle}} + (1 - f_{\text{idle}})\dfrac{\text{PLA} - 31}{43 - 31} & 31 < \text{PLA} < 43 \\ 1 & \text{PLA} \ge 43 \end{cases}$$

with $f_{\text{idle}} = 1.5$. PLA is the only input, a simplification of the five-input schedule Johnson describes. The factor is an input to the solve and adds no Newton unknown. It is exactly 1 at DESIGN, at MIL and through the afterburning range.

The factor stays at 1 from PLA 43 to MIL, which leaves out two details:

- **Cruise.** Frith's sketch opens the nozzle partway at cruise relative to loiter and the area just before MIL. The measured areas put part power slightly below MIL instead: 249 against 264 in² in Ennix, and 16.5% against 25 to 29% open in Hadzic. Temperature trim opening the nozzle at MIL could explain both, but no source confirms it. The sketch gives no size for the cruise opening. The measured gap is about 6% of area, and closing A8 by 6% at Tt4 1900 to 2900 R moved thrust by 0.5 to 1.9%.
- **Temperature trim at MIL.** The model fixes MIL area at DESIGN.

Neither is worth a parameter until the recalibration.

### 2. Let the off-design throat unchoke

Use `nozzType='CD_CV'` in pyCycle and `unchoked=True` in Rust for the off-design nozzle. DESIGN stays choked.

### 3. Report a choked bypass duct, and never close the nozzle to avoid it

Most idle points above about Mach 0.5 fail until the recalibration, because the open nozzle draws more bypass air than the model's duct can pass.

- A failed point keeps its commanded area and has blank outputs. Neither solver may reduce the factor to get an answer.
- When a point fails from the fixed anchor, both solvers retry it by solving at factor 1 and then opening the nozzle in four fixed steps. The retry counts only if it ends at the commanded area.
- Rust tags the point `bypass_choked` when it solves at factor 1 and an opening step then fails in the bypass duct.
- pyCycle rejects a converged point whose bypass duct Mach number is above 1 and gives it the same tag. Its other failures keep the solver's own tag, because pyCycle does not name the component that failed.

### 4. Define flight idle by thrust per unit airflow, with a provisional `idle_Tt4` of 1400 R

PLA 31 is flight idle. The provisional `idle_Tt4` drops from 2500 to 1400 R. At sea level static:

| At PLA 31 | Today | Proposed | Measured |
|---|---:|---:|---|
| Thrust per airflow, % of MIL | 74 | 17 | about 16 (Hadzic, flight idle) |
| Fn (lbf) | 5,847 | 601 | none usable |
| Fn, % of MIL | 53 | 5.5 | none usable |
| N2, % of MIL | 92 | 77 | 65 at ground idle (test cell) |

**1400 R against 1600 R.** Thrust per airflow decides it:

| `idle_Tt4` (R) | Thrust per airflow, % of MIL | Part-power RMS, measured or flight-derived (7 values) | Part-power RMS, GE model output (3 values) | RMS, all 10 |
|---:|---:|---:|---:|---:|
| 1300 | 14.3 | 0.041 | 0.122 | 0.075 |
| **1400** | **17.2** | **0.027** | **0.100** | **0.059** |
| 1500 | 20.4 | 0.025 | 0.078 | 0.048 |
| 1600 | 23.7 | 0.038 | 0.058 | 0.045 |

The measured idle value is about 16. The 1600 R ramp has the lowest overall RMS only because it fits the three GE model points better. It fits the engine data worse than 1400 R does.

**Fuel flow is not evidence for 1400 R.** The model gives 944 lbm/h at this point, using a burner efficiency of 0.48 that is not believable. At an assumed efficiency of 0.95 to 0.98 it would give about 465 to 480 lbm/h, or 7% of MIL. Hadzic measured 10.6% at flight idle. The test cell's 941 lbm/h is a ground idle value at PLA 18.1, so it is not a comparison for PLA 31. At the same assumed efficiency, 1600 R would give 10.5 to 10.8% of MIL. That agreement does not favor 1600 R: the model burns too little fuel per pound of thrust at MIL and at part power, so a correct idle should also read low.

The efficiency error also makes fuel flow rise as the lever comes back to idle: 956 lbm/h at PLA 37, 909 at PLA 33 and 944 at PLA 31. Throttle transients (#115) should not use fuel flow in this range until the recalibration.

N2 cannot define idle in this model. Neither A8 nor burner efficiency moves it below about 73% of MIL, and corrected N2 stays near 91% where Hadzic measured 88% at flight idle and 82% at ground idle. The real control does use N2, so a corrected-N2 command belongs with the recalibration and #83.

PLA below 31 stays rejected. Ground and flight idle share a nozzle position, but ground idle needs a core speed the model cannot reach. A static point at PLA 31 has the open nozzle seen on the ground.

### 5. `--throttle` keeps the DESIGN throat and becomes a component-study tool

Temperature sweeps hold the factor at 1. They serve component studies and solver comparisons, where a fixed area removes one variable. They do not represent the engine at low power, because their nozzle area differs from the one PLA commands. The CLI help, guides and docstrings will say so.

### 6. PLA is the primary power axis (amends ADR-0006)

`f404 sweep`, `sweep()` and `run.yml` sweep PLA by default, from 31 to 130, and write one deck that holds dry and wet points. Tt4 and Tt7 stay as solver targets and as the `T4_cmd` and `T7_cmd` deck columns.

**Default grid:** PLA 31, 43, 59, 73, 87, 92.5, 111 and 130. It holds each landmark, two points on the dry ramp and one on the afterburner ramp. With today's 198 flight conditions it gives 1,584 rows, the same as the two temperature decks together.

**Committed deck:** `deck/cycle_deck_pla.csv` replaces `cycle_deck_dry.csv` and `cycle_deck_wet.csv`. Failed points stay in it with their tags.

**Temperature sweeps** need an explicit `--throttle` and an explicit `--mode dry` or `--mode wet`. They are not deprecated and should stay that way for now. They cost little code, and component studies, solver parity and temperature-limited questions need them. Revisit that once a corrected-N2 command exists (#83).

New spikes and engine comparisons command PLA, not Tt4 or Tt7.

## Evidence

All results below come from disposable spikes on the Rust solver unless they name pyCycle. The spikes fed the solver the Tt4 and nozzle factor that PLA maps to.

### Part power against engine data

Values are ratios to MIL.

| Point | Data | Ramp to 2500 R (today) | Ramp to 1400 R |
|---|---:|---:|---:|
| Ennix, ground, airframe PLA 80, Fg | 0.571 | 0.843 | 0.569 |
| Ennix, ground, airframe PLA 87, Fg | 0.702 | 0.894 | 0.698 |
| Ennix, ground, airframe PLA 92, Fg | 0.840 | 0.932 | 0.799 |
| TM-4591, PLA 56, Fg | 0.348 | 0.739 | 0.368 |
| TM-4591, PLA 56, fuel | 0.333 | 0.683 | 0.310 |
| TM-4591, PLA 56, N2 | 0.869 | 0.956 | 0.874 |
| RMS error, all 10 values that solved | | 0.252 | 0.059 |

The other values are net thrust from TM-4591 and three GE model points from NASA TM-4140. A fourth, at 40,000 ft, does not solve at MIL. None of these points lies below PLA 43, so they test the temperature ramp and say nothing about the opening.

### Effect of the opening at sea level static

Tt4 = 1400 R, sea level static:

| Factor | Fn (lbf) | W (lbm/s) | N1 (%) | N2 (%) | Fan stall margin (%) | Nozzle PR |
|---:|---:|---:|---:|---:|---:|---:|
| 1.00 | 724 | 40.4 | 49.5 | 76.6 | 37.7 | 1.135 |
| 1.50 | 601 | 45.8 | 53.3 | 76.7 | 48.4 | 1.073 |
| 1.75 | 544 | 47.2 | 54.5 | 76.8 | 50.5 | 1.057 |
| 2.20 | 459 | 48.8 | 55.9 | 76.9 | 51.9 | 1.038 |

Opening the nozzle cuts idle thrust and moves the fan away from stall. ADR-0002 called the model's fan response opposite to the engine's. That reading was wrong: map Rline rises away from stall.

### Coverage

Each point starts from the fixed anchor, as production does. The ground grid is 0 to 5,000 ft, Mach 0 and 0.2, dTs -30 to +50 R. The flight grid is 0 to 30,000 ft and Mach 0 to 0.9.

| Configuration | Ground, all | Ground, PLA 31 | Flight, PLA 43 and up | Flight, PLA 31 |
|---|---:|---:|---:|---:|
| Today (2500 R, factor 1, choked) | 408/408 | 24/24 | 205/220 | 20/20 |
| 1400 R, factor 1 | 408/408 | 24/24 | 213/220 | 15/20 |
| 1400 R, factor 1.5 | 400/408 | 17/24 | 213/220 | 3/20 |
| **1400 R, factor 1.5, closed-first retry (chosen)** | **408/408** | **24/24** | **213/220** | **5/20** |

**Cost: most flight idle points above about Mach 0.5 fail.** At Mach 0.8 the largest factor that solves at PLA 31 is 1.10 to 1.25, depending on altitude and temperature. A spike that recalibrated DESIGN to BPR 0.335 still failed there. Larger ducts helped: lowering the duct DESIGN Mach from 0.446 to 0.28 raised the limit at Mach 0.8 to 1.6 or 1.7. That changes a DESIGN default and belongs with the recalibration.

The retry starts from the same anchor, so Rust results stay independent of sweep order. Stepping down from MIL power instead lost points.

On the proposed default PLA grid, Rust solves 1,491 of 1,584 points:

| PLA | 31 | 43 | 59 | 73 | 87 | 92.5 | 111 | 130 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Solved, of 198 | 113 | 198 | 198 | 198 | 196 | 196 | 196 | 196 |

The 85 failures at PLA 31 all stop in the bypass duct. At the largest opening that still solves, the duct Mach number is 0.96 to 1.01. By Mach number, PLA 31 solves 33, 33, 32, 15, 0 and 0 of 33 points at Mach 0, 0.2, 0.4, 0.6, 0.8 and 0.95.

### pyCycle at the new idle

pyCycle ran its own PLA sweep with the schedule and the unchoked nozzle, at default tolerance.

| Sea level static | pyCycle Fn (lbf) | A8 (in²) | Largest relative difference from Rust |
|---|---:|---:|---:|
| PLA 43 | 1,820.5 | 191.84 | 3.8e-8 |
| PLA 37 | 1,136.2 | 239.80 | 6.0e-7 |
| PLA 31 | 600.6 | 287.76 | 4.5e-8 |

The comparison covers Fn, W, BPR, TSFC, N1, N2 and A8. Two results set requirements for the implementation:

- **pyCycle needs the closed-first retry too.** A single point at PLA 37 failed from the anchor at sea level static, and its sweep lost PLA 31 at 5,000 ft on a +30 R day, static and at Mach 0.2. Opening from factor 1 in four steps solved these and one more low-speed idle point, within 5.4e-7 of Rust.
- **pyCycle can converge to a false answer.** At 5,000 ft, Mach 0.8 and PLA 37 it converged with the bypass duct at Mach 1.21, where Rust reports a choked duct. The flow cannot be supersonic at the exit of this duct, so the Mach check in decision 3 is required.

Separately, the two solvers agreed within 7.4e-8 on 41 sea level static points commanded in temperature, from MIL to Tt4 = 1300 R and factors up to 1.5.

### Dry to wet

On 80 points up to Mach 0.95 and 20,000 ft, 76 solved. With the factor at 1, letting the throat unchoke moved MIL and max AB by at most 2.8e-14 relative. The step at light-off was at most 0.033%. The four failures are cold or standard-day 20,000 ft points where dry MIL already fails (#3).

### Derivatives

Rust derivatives of Fn, TSFC, W, BPR, N1, N2 and fan stall margin with respect to the factor matched central differences within 6.6e-8 at seven points, choked and unchoked. The slope of $f$ jumps at PLA 31 and 43. ADR-0017 asks for one-sided slopes at schedule landmarks. `_command_slopes` does that at MIL and at the afterburner gate, but it does not know about PLA 43. There it would average the two sides and return a slope of 0.0208 per degree with respect to `A8_closed_pla`, where the closed segment's slope is 0.

## What the schedule cannot fix

| Mismatch | Model | Published or measured |
|---|---:|---:|
| MIL BPR | 0.74 | 0.34 |
| MIL TSFC (lbm/h/lbf) | 0.627 | 0.78 to 0.81 |
| Dry TSFC, 50 to 100% thrust | falls to 0.55 | flat, 0.85 to 0.89 |
| Lowest N2 at idle (% of MIL) | about 73 | 65 at ground idle |
| Idle turbine exit temperature (R) | about 950 | 1,293 at ground idle |
| Burner efficiency at Tt4 = 1400 R | 0.48 | none found |

A trial DESIGN fit reached BPR 0.335 and TSFC 0.763, but it needed several losses at their assumed limits. That is not good enough to adopt. Recalibration gets its own ADR and PR, in this order:

1. Bypass duct area, which causes the fast idle failures.
2. Burner efficiency at low load. The correlation gives 0.48 at PLA 31, which corrupts idle fuel flow.
3. BPR, component efficiencies and duct losses at DESIGN.
4. Low-speed maps and variable geometry, then a corrected-N2 idle command.

## Options considered

| Option | Result |
|---|---|
| **Flat open to PLA 31, closed by PLA 43 (chosen)** | Matches the idle opening and closing range in Frith, Hadzic and TM-4591. Leaves out the cruise opening Frith draws |
| Open in proportion from MIL to idle | Rejected. Failed below PLA 57 to 62 at all conditions tried, and the data show a closed nozzle there |
| Schedule on the five inputs Johnson lists | Rejected for now. The report gives no schedule values, and model fan speed and exhaust temperature are wrong at idle |
| Schedule on Tt4 | Rejected. Yuhas and Ray describe PLA. Tt4 is a model command that the engine does not measure |
| Schedule on corrected N2 | Rejected. Model N2 is wrong at idle, and an output-driven area adds a feedback loop to the solve |
| Factor 1.75 at idle | Close to the GE model ratio. Lowers static idle thrust another 10% and solves 4/20 flight idle points. 1.5 is the measured ratio |
| Factor 1 by default | Solves 15/20 flight idle points but keeps the nozzle shut at ground idle, against both ground measurements |
| Limit the factor by Mach number, or close the nozzle until a point solves | Rejected. The GE model holds 400 in² at both Mach numbers. It would hide a duct sizing error |
| Keep temperature as the default axis | Rejected. Its lowest dry point is about PLA 67 on the new ramp, and it leaves out the nozzle schedule |
| Add PLA 37 to the default grid | Rejected. It adds 198 rows inside a linear nozzle ramp. Users can still request it |
| Recalibrate DESIGN in the same PR | Rejected. It moves all decks, and the trial fit did not remove the high-Mach limit |

## Nozzle PR: changes

- `PlaSchedule` gains `idle_A8_factor: float = 1.5` (at least 1) and `A8_closed_pla: float = 43.0`, validated as `idle_pla < A8_closed_pla <= mil_pla`. `idle_Tt4` defaults to 1400.
- `PowerCommand` gains `A8_factor: float = 1.0` as its last field. Code that unpacks it as three values changes with it.
- YAML takes both fields under `schedules:`. Setting `idle_A8_factor: 1.0` closes the nozzle, by the user's choice.
- No new CLI flag and no new deck column. `A8` already records the result.
- **pyCycle:** `NozzleSchedule` gets an `A8_factor` input with partial `A8 / A8_factor`. The OD nozzle becomes `CD_CV`. The runner adds the closed-first retry and the bypass duct Mach check.
- **Rust:** `_build_f404_rust_program` adds an `A8_factor` input that multiplies `a8_dsn` in the dry and wet laws, and sets `unchoked=True` off design. `_command_slopes` returns a third slope, its `segment()` check gains `A8_closed_pla` (PLA 43 belongs to the closed segment), and `_od_totals` applies it. Exact derivatives come from the existing trace, so no Rust crate changes. `RustBackend` adds the retry and the tag.
- **Tests:** schedule values and validation, cross-solver agreement at one unchoked open-nozzle point, one derivative check, one closed-first retry, and one `bypass_choked` point per solver that keeps its commanded area. The existing low-airflow test at 20,000 ft, Mach 0.6 and PLA 31 sets `idle_A8_factor=1.0`.
- The three ground idle calibration targets run at Tt4 = 1500 R and will move because the throat unchokes there.

### Acceptance criteria

1. One-time regression check: DESIGN, SLS MIL, SLS max AB and the points in the two temperature decks move by no more than 1e-9 relative on Rust, and stay within the parity benchmark's limits on pyCycle. This catches coding errors in the nozzle change, since the factor is 1 and the throat is choked at those points. Preserving those decks is not a goal, and the next PR removes them.
2. With pyCycle at `atol=1e-7`, both solvers agree within 1e-6 relative on Fn, W, N1, N2 and A8 for PLA 31, 37, 43, 60 and 87 at sea level static. Single points and sweeps both solve.
3. Rust solves all 408 ground grid points and at least 213/220 flight grid points at PLA 43 and up.
4. Failed idle points keep a failure tag and the commanded area. The PR counts them by tag and by solver.
5. No converged point has a bypass duct Mach number above 1.
6. Derivatives with respect to `idle_A8_factor`, `A8_closed_pla` and `idle_Tt4` match finite differences within 1e-5 relative away from landmarks. At PLA 31 and 43 they match the one-sided value ADR-0017 defines, within its 1e-4 landmark limit.
7. The PR reports the #3 corner points before and after.

## PLA-primary PR: changes

| Area | Change |
|---|---|
| CLI | `f404 sweep` with no power flag runs the default PLA grid. `--throttle` requires `--mode dry` or `--mode wet`, and `--mode` requires `--throttle`. `--mode both` goes away, since one PLA deck covers both |
| YAML | `pla:` becomes optional and defaults to the grid. `throttle:` and `mode:` remain as an explicit pair. `run.yml` and the `--example-yaml` output use `pla:` |
| Python | `sweep()` with neither `pla` nor `throttle` uses the default grid. `mode` without `throttle` raises an error. `run_point()` still needs one of the two. A cycle without PLA support keeps its current temperature default |
| Outputs | The default run writes `cycle_deck_pla.csv` and `run_pla.resolved.yml`. A default sweep no longer writes `cycle_deck_full_envelope.csv` |
| Studio | Study points, sensitivities and calibration already accept PLA. Guides and examples switch to it. The wet calibration target moves to PLA 130. The three ground idle targets are turned off, because PLA 18.1 is outside the model's range |
| Tests | Default axis, grid, CLI, YAML and committed deck tests move to PLA. A smaller set keeps covering explicit temperature sweeps |
| Status page | Convergence by PLA and Mach, with failures counted by tag, from the committed deck |
| Benchmarks | The v0.11.0 parity benchmark stays on temperatures and keeps the two temperature decks beside it as frozen reference data. The studio benchmark uses PLA and keeps one temperature case per mode |
| Other docs | README, CLI, Python and studio guides, `docs/architecture.md`, the architecture diagram, `deck/nomenclature.md` and HANDOFF. ADR-0006 gets a pointer to this ADR |

This changes default behavior, so the PR lists it under backwards incompatibilities. Users who relied on the temperature defaults add `--mode` and `--throttle`.

### Acceptance criteria

1. The default CLI, Python and `run.yml` sweeps give the same rows.
2. Each of the 1,584 requested points has a row, and each failed row has a tag.
3. PLA 87 matches a dry temperature point at MIL Tt4, and PLA 130 matches a wet one at max Tt7, within solver tolerance.
4. The v0.11.0 parity benchmark still passes on temperatures.

## PR order

1. This ADR.
2. The Rust default solver, then the v0.12.0 release.
3. `feat/dry-nozzle-schedule`.
4. The PLA-primary PR.
5. The recalibration ADR and PR.

## Consequences

- PLA sweeps reach a usable idle at ground and low-speed conditions, which #115 needs for throttle transients.
- PLA 31 thrust falls by about a factor of ten at sea level static. Results at or near today's idle are not worth preserving, and release notes must announce the change.
- Fast flight idle becomes a labelled gap until recalibration. Today's model returns a point there that is not idle.
- Default sweeps follow the lever a pilot moves, and one deck runs from idle to max AB.
- Matching pyCycle verifies the implementation. The engine data comparison above is separate and remains approximate.
