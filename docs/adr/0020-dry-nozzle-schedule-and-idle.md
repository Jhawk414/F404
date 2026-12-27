# ADR-0020: Dry nozzle area schedule and flight idle

**Status:** Proposed
**Date:** 2026-12-26
**Deciders:** @Jhawk414
**Issues:** [#8](https://github.com/Jhawk414/F404/issues/8) (dry half), [#25](https://github.com/Jhawk414/F404/issues/25). Related: [#3](https://github.com/Jhawk414/F404/issues/3), [#83](https://github.com/Jhawk414/F404/issues/83), [#115](https://github.com/Jhawk414/F404/issues/115), [#116](https://github.com/Jhawk414/F404/issues/116).
**Builds on:** [ADR-0002](0002-single-od-topology.md), [ADR-0006](0006-pla-definition.md), [ADR-0014](0014-combustion-efficiency.md), [ADR-0016](0016-solver-backend-contract.md), [ADR-0017](0017-rust-studio-gradients.md).
**Amends:** ADR-0006 (`idle_Tt4` and the dry PLA ramp).

## Context

Dry off-design points hold A8 at the DESIGN throat. The F404 opens its nozzle toward idle, and PLA 31 in the model (Tt4 = 2500 R) still makes 53% of MIL thrust. Issues #8 and #25 ask for a dry A8 schedule and an idle that means something.

The spikes also found that both solvers force the throat to Mach 1 at all power settings: pyCycle through `nozzType='CD'`, Rust through the matching assumption. At sea level static the throat unchokes below about Tt4 = 2200 R, so today's idle answers would be wrong even with the right area. At Tt4 = 1500 R with a fixed nozzle, the forced-sonic throat gives 664 lbf where the unchoked one gives 973 lbf.

### What the engine does

PLA below is the GE engine scale of ADR-0006. The CF-18 and F-18 reports use an airframe scale (35 deg idle, 102 deg MIL). This ADR maps it linearly as `GE = 31 + (airframe - 35) * 56/67`, which is inferred from the two landmarks.

| Source | Kind | Dry nozzle or idle evidence |
|---|---|---|
| Test cell screen, 2017 (listed as MCAS Iwakuni in [open-engine-data](https://github.com/Jhawk414/open-engine-data/blob/main/engines/f404/README.md)) | Measured, ground | Nozzle reads 75.7% open at PLA 18.1 and at PLA 21.4. N2 65.0%, fuel 941 lbm/h |
| Hadzic et al. 2010, ASME GT2010-23402, Figs. 7 and 12 | Measured, ground | Nozzle about 76% open at airframe PLA 20 and 33, 16.5% at PLA 77 to 95, 25 to 29% at intermediate. Flight idle thrust per unit airflow about 16% of intermediate |
| NASA TM-4591, Fig. 6 (X-29A, about 19,750 ft) | Measured, flight, read from a plot | A8 about 249 to 254 in² at MIL, 248 at PLA 56, 377 near idle. The idle reading had not settled. The nozzle starts to open near PLA 45 |
| Frith 1985, ADA164562, Fig. 28 | Published schedule | Flat and open from PLA 14 to 31, closing until PLA 43 to 60, nearly flat to MIL |
| Yuhas and Ray 1992, NASA TM-104247 | Control description | Below MIL, A8 follows PLA alone. N2 follows PLA and T2.5 |
| Johnson 1990, NASA TM-4240 | GE model output | About 400 in² at PLA 31 against 220 to 235 at MIL |
| Ennix et al. 1993, NASA TM-4538 | Thrust and area calculated from flight measurements | 249 in² at part power and 264 at MIL on the ground |

The two ground measurements agree that the nozzle sits about 76% open at ground idle, far wider than at MIL. The idle-to-MIL area ratio is 1.50 in the X-29A record and 1.7 to 1.8 in the GE model.

**Limits of the data.** Percent open is not percent of maximum area, and no source gives the conversion. The X-29A ratio uses an idle point that was still moving. The test cell engine may be a -402; the variant is unconfirmed. Its load cell reads -2,053 lbf at idle. The nozzle pressure reading implies about 300 lbf, with a range of 220 to 520 lbf, so this ADR uses neither value as a target.

## Decision

### 1. Multiply the DESIGN throat area by an explicit factor of PLA

$$A_8 = A_{8,\text{design}} \, f(\text{PLA}) \, (\text{wet law of ADR-0002})$$

$$f = \begin{cases} f_{\text{idle}} & \text{PLA} \le 31 \\ f_{\text{idle}} + (1 - f_{\text{idle}})\dfrac{\text{PLA} - 31}{43 - 31} & 31 < \text{PLA} < 43 \\ 1 & \text{PLA} \ge 43 \end{cases}$$

with $f_{\text{idle}} = 1.5$. The factor is an input to the solve and adds no Newton unknown. It is exactly 1 at DESIGN, at MIL and through the afterburning range.

The model leaves out two measured details: the nozzle closes about 6% through cruise, and temperature control trims it at MIL. Closing A8 by 6% at Tt4 1900 to 2900 R moved thrust 0.5 to 1.9%, so neither is worth a parameter yet.

### 2. Let the off-design throat unchoke

Use `nozzType='CD_CV'` in pyCycle and `unchoked=True` in Rust for the off-design nozzle. DESIGN stays choked. The two solvers agreed within 7.4e-8 relative on 41 dry sea level static points from MIL to Tt4 = 1300 R and factors up to 1.5.

### 3. Define flight idle by thrust, through `idle_Tt4 = 1400 R`

PLA 31 is flight idle. The provisional `idle_Tt4` drops from 2500 to 1400 R, chosen to match measured thrust per unit airflow rather than N2. At sea level static:

| At PLA 31 | Today | Proposed | Measured |
|---|---:|---:|---|
| Fn (lbf) | 5,847 | 601 | none usable |
| Fn, % of MIL | 53 | 5.5 | |
| Thrust per airflow, % of MIL | 74 | 17 | about 16 (Hadzic, flight idle) |
| Core fuel, lbm/h | 3,298 | 944 | 941 (test cell, ground idle) |
| Core fuel, % of MIL | 48 | 13.7 | 10.6 (Hadzic, flight idle) |
| N2, % of MIL | 92 | 76.7 | 65.0 (test cell, ground idle) |

The near-exact match in absolute fuel flow is partly luck. The burner efficiency correlation falls to about 0.48 at this temperature, which raises model fuel flow.

N2 cannot define idle in this model. Neither A8 nor burner efficiency moves it below about 73% of MIL, and corrected N2 stays near 91% where Hadzic measured 88% at flight idle and 82% at ground idle. The real control does use N2, so a corrected-N2 command belongs with the recalibration and #83.

PLA below 31 stays rejected. Ground and flight idle share a nozzle position, but ground idle needs a core speed the model cannot reach. A static point at PLA 31 has the open nozzle seen on the ground.

### 4. Temperature sweeps keep the DESIGN throat

`--throttle` commands Tt4 with the factor at 1. Those sweeps carry no PLA, and holding A8 fixed keeps them useful for component studies.

## Evidence

All results below come from disposable spikes on the Rust solver unless they name pyCycle.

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
| RMS error, these and five other thrust points (some from GE model output) | | 0.252 | 0.059 |

Ramps to 1300 and 1600 R gave RMS errors of 0.075 and 0.045. The 1600 R ramp fits part power slightly better, but it makes idle thrust per airflow too high. None of these points lies below PLA 43, so they test the temperature ramp and say nothing about the opening.

### Effect of the opening at ground idle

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

**Cost: most flight idle points above about Mach 0.5 fail.** Opening the nozzle draws more bypass air than the model's bypass duct can pass, and the duct chokes. At Mach 0.8 the largest factor that solves at PLA 31 is 1.10 to 1.15. The sweep must report these points as failed. A spike that recalibrated DESIGN to BPR 0.335 still failed there. Larger ducts helped: lowering the duct DESIGN Mach from 0.446 to 0.28 raised the limit at Mach 0.8 to 1.6 or 1.7. That changes a DESIGN default and belongs with the recalibration.

The closed-first retry runs only when a point fails. It solves the same command at factor 1, then opens the nozzle in four fixed steps. It starts from the same anchor, so results stay independent of sweep order. Stepping down from MIL power instead lost points.

### Dry to wet

On 80 points up to Mach 0.95 and 20,000 ft, 76 solved. With the factor at 1, letting the throat unchoke moved MIL and max AB by at most 2.8e-14 relative. The step at light-off was at most 0.033%. The four failures are cold or standard-day 20,000 ft points where dry MIL already fails (#3).

### Derivatives

Rust derivatives of Fn, TSFC, W, BPR, N1, N2 and fan stall margin with respect to the factor matched central differences within 6.6e-8 at seven points, choked and unchoked. The slope of $f$ jumps at PLA 31 and 43. `_command_slopes` already takes one-sided differences at schedule landmarks.

## What the schedule cannot fix

| Mismatch | Model | Published or measured |
|---|---:|---:|
| MIL BPR | 0.74 | 0.34 |
| MIL TSFC (lbm/h/lbf) | 0.627 | 0.78 to 0.81 |
| Dry TSFC, 50 to 100% thrust | falls to 0.55 | flat, 0.85 to 0.89 |
| Lowest N2 at idle (% of MIL) | about 73 | 65 at ground idle |
| Idle turbine exit temperature (R) | about 950 | 1,293 at ground idle |
| Burner efficiency at Tt4 = 1400 R | 0.48 | none found |

A trial DESIGN fit reached BPR 0.335 and TSFC 0.763, but it needed several losses at their assumed limits. That is not good enough to adopt. Recalibration gets its own ADR and PR, covering duct areas, component efficiencies, burner efficiency at low load and low-speed maps.

## Options considered

| Option | Result |
|---|---|
| **Flat open to PLA 31, closed by PLA 43 (chosen)** | Matches the shape in Frith, Hadzic and TM-4591 |
| Open in proportion from MIL to idle | Rejected. Failed below PLA 57 to 62 at all conditions tried, and the data show a closed nozzle there |
| Schedule on Tt4 | Rejected. Yuhas and Ray describe PLA. Tt4 is a model command that the engine does not measure |
| Schedule on corrected N2 | Rejected. Model N2 is wrong at idle, and an output-driven area adds a feedback loop to the solve |
| Factor 1.75 at idle | Close to the GE model ratio. Lowers static idle thrust another 10% and solves 4/20 flight idle points. 1.5 is the measured ratio |
| Factor 1 by default | Solves 15/20 flight idle points but keeps the nozzle shut at ground idle, against both ground measurements |
| Limit the factor by Mach number | Rejected. No source shows the engine doing this. It would hide a duct sizing error |
| Recalibrate DESIGN in the same PR | Rejected. It moves all decks, and the trial fit did not remove the high-Mach limit |

## API, YAML and CLI

- `PlaSchedule` gains `idle_A8_factor: float = 1.5` (at least 1) and `A8_closed_pla: float = 43.0`, validated as `idle_pla < A8_closed_pla <= mil_pla`. `idle_Tt4` defaults to 1400.
- `PowerCommand` gains `A8_factor: float = 1.0` as its last field.
- YAML takes both fields under `schedules:`. A user who needs idle at high Mach can set `idle_A8_factor: 1.0`.
- No new CLI flag and no new deck column. `A8` already records the result.

## Implementation

- **Shared:** `PlaSchedule.resolve()` computes the factor. `_f404_command()` passes it on. Code that unpacks `PowerCommand` as three values changes with it.
- **pyCycle:** `NozzleSchedule` gets an `A8_factor` input with partial `A8 / A8_factor`. The OD nozzle becomes `CD_CV`.
- **Rust:** `_build_f404_rust_program` adds an `A8_factor` input that multiplies `a8_dsn` in the dry and wet laws, and sets `unchoked=True` off design. `_command_slopes` returns a third slope and `_od_totals` applies it. Exact derivatives come from the existing trace, so no Rust crate changes.
- **Retry:** `RustBackend` adds the closed-first retry. The pyCycle sweep keeps its own continuation, which the spikes did not test at idle.

## Decks, reference results and tests

- `deck/cycle_deck_dry.csv`, `deck/cycle_deck_wet.csv` and `verify_reference.json` should not move. The lowest converged nozzle PR is 2.05 dry and 3.08 wet, so no committed point unchokes. The PR regenerates and compares them, and commits no change if they match.
- PLA sweeps change below MIL. The repository has no committed PLA deck.
- The three ground idle calibration targets run at Tt4 = 1500 R and will move because the throat unchokes there. Their measured values stay. The recalibration revisits their operating condition.
- One existing test expects PLA 31 to converge at 20,000 ft and Mach 0.6. It will set `idle_A8_factor=1.0`, since it checks the low-airflow bound.
- New tests: schedule values and validation, cross-solver agreement at one unchoked open-nozzle point, one derivative check, and one closed-first retry.

## Acceptance criteria

1. DESIGN, SLS MIL, SLS max AB and both committed decks move by no more than 1e-9 relative on Rust and 1e-6 on pyCycle.
2. Rust and pyCycle agree within 1e-6 relative on Fn, W, N1, N2 and A8 for PLA 31, 37, 43, 60 and 87 at sea level static.
3. Rust solves all 408 ground grid points and at least 213/220 flight grid points at PLA 43 and up.
4. Flight idle points that fail carry a failure tag, and the PR lists them.
5. Derivatives with respect to `idle_A8_factor`, `A8_closed_pla` and `idle_Tt4` match finite differences within 1e-5 relative away from landmarks.
6. The PR reports the #3 corner points before and after.

## PR order

1. This ADR.
2. `feat/dry-nozzle-schedule`, after the Rust default solver merges and v0.12.0 ships: unchoked throat, then schedule and retry, then tests, then docs.
3. A separate recalibration ADR and PR. It should start with the bypass duct area.

## Consequences

- PLA sweeps reach a usable idle at ground and low-speed conditions, which #115 needs for throttle transients.
- PLA 31 results change by a factor of ten in thrust. Release notes must say so.
- High-speed idle becomes a visible gap where today's model returns a point that is not idle.
- Matching pyCycle verifies the implementation. The engine data comparison above is separate and remains approximate.
