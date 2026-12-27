# Cycle Deck Nomenclature

Every cycle deck CSV (`cycle_deck_dry.csv`, `cycle_deck_wet.csv`, `cycle_deck_full_envelope.csv`, and `cycle_deck_pla.csv`) is written at full float64 precision by `write_deck_csv()` in [`src/f404/sweep_full_envelope.py`](../src/f404/sweep_full_envelope.py). Each requested operating point produces one row, converged or not. Failed rows retain their input columns and leave all output columns blank; filter converged points with `deck.converged()`, or `df[df.converged]` in pandas.

The column definitions live in [`src/f404/sweep_utils.py`](../src/f404/sweep_utils.py) (`INPUT_COLUMNS`, `PLA_INPUT_COLUMNS`, `DECK_COLUMNS`, and `FAILURE_COLUMN`).

## Input and control columns

Temperature-driven sweeps use `INPUT_COLUMNS`; PLA sweeps insert `PLA` between `MN` and `T4_cmd` (`PLA_INPUT_COLUMNS`).

| Column | Units | Notes | Description |
|---|---|---|---|
| `mode` | — | `'dry'` or `'wet'` | Commanded operating mode: `'wet'` for every wet-throttle row, and for PLA rows at or above `min_ab_pla` (`'dry'` otherwise) |
| `converged` | bool | `True` or `False` | `True` when Newton converged without bound saturation and met commanded exit temperatures |
| `alt` | ft | Input | Pressure altitude |
| `dTs` | degR | Input | Ambient temperature offset from ISA ($\Delta T_{\text{std}}$) |
| `MN` | — | Input | Flight Mach number (static points are flown at `0.001`) |
| `PLA` | deg | `cycle_deck_pla.csv` only | GE engine-level power lever angle; see [`PlaSchedule`](../docs/guide/python.md#plaschedule) for landmarks |
| `T4_cmd` | degR | Command | Commanded core burner exit total temperature (`OD.balance.rhs:FAR_core`) |
| `T7_cmd` | degR | Command | Commanded afterburner exit total temperature (`OD.aug_ctrl.Tt7_cmd`; `0.0` for dry points) |

## Output columns

Every column from `DECK_COLUMNS` appears in the order listed below, grouped here by subsystem for readability. Paths are relative to `OD.` on the solved OpenMDAO problem unless noted as derived.

### Overall performance

| Column | Units | OD Model Path | Description |
|---|---|---|---|
| `Fn` | lbf | `perf.Fn` | Uninstalled net thrust |
| `Fg` | lbf | `perf.Fg` | Gross nozzle thrust |
| `TSFC` | lbm/(h*lbf) | `perf.TSFC` | Thrust-specific fuel consumption based on net thrust |
| `W` | lbm/s | `balance.W` | Total engine inlet mass flow |
| `BPR` | — | `balance.BPR` | Bypass ratio (bypass-to-core mass flow ratio) |
| `FAR_core` | — | `balance.FAR_core` | Core combustor fuel-to-air ratio |
| `FAR_ab` | — | `balance.FAR_ab` | Afterburner fuel-to-air ratio (`0.0` when dry) |

### Pressure ratios

| Column | Units | OD Model Path | Description |
|---|---|---|---|
| `OPR` | — | `fan.PR * hpc.PR` (derived) | Overall compressor pressure ratio |
| `fan_PR` | — | `fan.PR` | Fan total pressure ratio |
| `hpc_PR` | — | `hpc.PR` | High-pressure compressor total pressure ratio |
| `hpt_PR` | — | `hpt.PR` | High-pressure turbine total pressure ratio |
| `lpt_PR` | — | `lpt.PR` | Low-pressure turbine total pressure ratio |

### Primary temperatures, spool speeds, fuel flows, and throat

| Column | Units | OD Model Path | Description |
|---|---|---|---|
| `T4` | degR | `burner.Fl_O:tot:T` | Solved core burner exit total temperature |
| `T7` | degR | `afterburner.Fl_O:tot:T` | Solved afterburner exit total temperature |
| `LP_Nmech` | rpm | `balance.LP_Nmech` | Low-pressure spool mechanical speed |
| `HP_Nmech` | rpm | `balance.HP_Nmech` | High-pressure spool mechanical speed |
| `Wf_core` | lbm/s | `burner.Wfuel` | Core combustor fuel mass flow |
| `Wf_ab` | lbm/s | `afterburner.Wfuel` | Afterburner fuel mass flow |
| `A8` | inch**2 | `mixed_nozz.Throat:stat:area` | Exhaust nozzle throat area |

### Ambient and inlet

| Column | Units | OD Model Path | Description |
|---|---|---|---|
| `Ps_amb` | psi | `fc.Fl_O:stat:P` | Ambient static pressure |
| `F_ram` | lbf | `inlet.F_ram` | Inlet ram drag |
| `Tt2` | degR | `inlet.Fl_O:tot:T` | Inlet exit / fan face total temperature (Station 2) |
| `Pt2` | psi | `inlet.Fl_O:tot:P` | Inlet exit / fan face total pressure (Station 2) |

### Fan operating point

| Column | Units | OD Model Path | Description |
|---|---|---|---|
| `fan_Rline` | — | `fan.map.RlineMap` | Fan compressor-map R-line coordinate |
| `fan_Nc` | rpm | `fan.Nc` | Fan corrected rotational speed |
| `fan_Wc` | lbm/s | `fan.Wc` | Fan corrected mass flow |
| `fan_eff` | — | `fan.eff` | Fan adiabatic efficiency |
| `fan_SMN` | % | `fan.SMN` | Fan stall margin at constant corrected speed |
| `fan_SMW` | % | `fan.SMW` | Fan stall margin at constant corrected mass flow |

### HPC operating point

| Column | Units | OD Model Path | Description |
|---|---|---|---|
| `hpc_Rline` | — | `hpc.map.RlineMap` | HPC compressor-map R-line coordinate |
| `hpc_Nc` | rpm | `hpc.Nc` | HPC corrected rotational speed |
| `hpc_Wc` | lbm/s | `hpc.Wc` | HPC corrected mass flow |
| `hpc_eff` | — | `hpc.eff` | HPC adiabatic efficiency |
| `hpc_SMN` | % | `hpc.SMN` | HPC stall margin at constant corrected speed |
| `hpc_SMW` | % | `hpc.SMW` | HPC stall margin at constant corrected mass flow |

### Core, turbine, and mixer exit stations

| Column | Units | OD Model Path | Description |
|---|---|---|---|
| `Tt3` | degR | `hpc.Fl_O:tot:T` | HPC exit total temperature (Station 3) |
| `Pt3` | psi | `hpc.Fl_O:tot:P` | HPC exit total pressure (Station 3) |
| `Tt45` | degR | `hpt.Fl_O:tot:T` | HPT exit / LPT inlet total temperature (Station 4.5) |
| `Tt5` | degR | `lpt.Fl_O:tot:T` | LPT exit total temperature (Station 5; corresponds to F404 T5.6) |
| `Pt5` | psi | `lpt.Fl_O:tot:P` | LPT exit total pressure (Station 5) |

### Afterburner and nozzle stations

| Column | Units | OD Model Path | Description |
|---|---|---|---|
| `Tt6` | degR | `afterburner.Fl_I:tot:T` | Afterburner inlet total temperature (Station 6) |
| `Pt6` | psi | `afterburner.Fl_I:tot:P` | Afterburner inlet total pressure (Station 6) |
| `MN6` | — | `afterburner.Fl_I:stat:MN` | Afterburner inlet Mach number (Station 6) |
| `ab_dPqP` | — | `afterburner.dPqP` | Afterburner total-pressure loss fraction ($\Delta P_t / P_t$: flameholder drag plus Rayleigh heat-addition loss) |
| `eta_burner` | — | `burner_eff.eta` | Main-burner combustion efficiency (Kurzke & Halliwell 2018 loading correlation, ADR-0014) |
| `eta_ab` | — | `ab_eff.eta` (wet only) | Afterburner combustion efficiency when wet; blank (`NaN`) on dry rows |
| `Pt7` | psi | `afterburner.Fl_O:tot:P` | Afterburner exit / nozzle inlet total pressure (Station 7) |
| `W7` | lbm/s | `afterburner.Fl_O:stat:W` | Afterburner exit total mass flow (Station 7) |
| `gamma7` | — | `afterburner.Fl_O:tot:gamma` | Afterburner exit ratio of specific heats ($\gamma_7$) |
| `R7` | ft*lbf/(lbm*degR) | `afterburner.Fl_O:tot:R` | Afterburner exit gas constant ($R_7$) |
| `nozz_PR` | — | `mixed_nozz.PR` | Nozzle total-to-ambient-static pressure ratio ($P_{t7} / P_{s,\text{amb}}$) |
| `A9` | inch**2 | `mixed_nozz.Fl_O:stat:area` | Nozzle exit area (Station 9) |
| `MN9` | — | `mixed_nozz.Fl_O:stat:MN` | Nozzle exit Mach number (Station 9) |
| `Ps9` | psi | `mixed_nozz.Fl_O:stat:P` | Nozzle exit static pressure (Station 9) |
| `V9` | ft/s | `mixed_nozz.Fl_O:stat:V` | Nozzle exit velocity (Station 9) |

## Failure status column

`failure` (`FAILURE_COLUMN`) is the last column in every deck CSV. Rust writes
`<code>:<variable>` for a solve that fails, for example
`not_converged:balance.nozzle area`. The committed decks are from pyCycle.

| Value | Meaning |
|---|---|
| *(blank)* | Point converged and satisfied all checks (`converged == True`) |
| `AnalysisError` | OpenMDAO Newton solver failed to converge within `SWEEP_MAXITER` iterations |
| `RuntimeError` | Linear solver encountered a singular or rank-deficient Jacobian |
| `bound:<state>` | A `BalanceComp` state saturated within `_BOUND_TOL_FRAC` of its bound width (or of the bound for half-bounded states; for example, `bound:balance.BPR`) |
| `target` | Solved `T4`, and on wet points also `T7`, missed its command by more than `_TARGET_TOL_DEGR` |
| `eff_range` | An active combustion efficiency (`eta_burner`, or `eta_ab` when wet) was non-finite or `<= 0` |
