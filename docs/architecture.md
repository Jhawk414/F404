# Architecture

How the `f404` package is laid out, how the cycle model is wired, and how a call
moves through it. The cycle diagram is in the [README](../README.md). Decision
records are in [`adr/`](adr/).

## Repo layout

F404 application code lives in `src/f404/`. The optional `pycycle` library comes
from PyPI as `om-pycycle`, through the `f404[pycycle]` extra
([ADR-0008](adr/0008-package-identity-and-pycycle-vendoring.md),
[ADR-0019](adr/0019-rust-solver-packaging.md)).

```text
F404/
├── src/f404/                   # F404 application code
│   ├── backend.py              # RustBackend (default) and PyCycleBackend behind one SolverBackend contract; the F404 cycle for Rust
│   ├── engine_model.py         # pyCycle model: MixedFlowTurbofan cycle, single-source balance bounds, AugmentorControl, NozzleSchedule, CombustionEfficiency, EfficientCombustor
│   ├── mp_cycle.py             # pyCycle model: MPMixedFlowTurbofan, DESIGN (dry mil) feeding one OD point; augmentor-loss constants
│   ├── cycle_spec.py           # CycleSpec protocol, ODCommand, CORE_DECK_COLUMNS, validation, column extraction
│   ├── deck.py                 # immutable columnar Deck container (stdlib csv + numpy; optional pandas bridge)
│   ├── studio/                 # parametric sizing, design-to-OD studies, carpet plots, analytic jacobian/sensitivities
│   ├── problems.py             # F404_CYCLE, design() -> Engine: applies inputs, checks DESIGN feasibility, prepares anchor
│   ├── sweep_utils.py          # snake grid, deck columns; SweepRunner, the pyCycle sweep loop with bridge warm-starting
│   ├── sweep_full_envelope.py  # sweep(), run_point(), run_sweeps() CLI driver, deck CSV writer
│   ├── config.py               # Pydantic input models, YAML loading, range parsing
│   ├── cli.py                  # f404 command: YAML runs, design, sweep, compare, verify
│   ├── compare_decks.py        # column-by-column deck comparison behind f404 compare
│   ├── verify.py               # install check behind f404 verify (verify_reference.json holds the expected values)
│   └── printer.py              # pyCycle console tables for DESIGN and OD results
├── tests/                      # pytest suite, one <module>_test.py per module
├── deck/                       # pyCycle reference decks, column nomenclature.md
├── docs/                       # guides, ADRs, diagrams, planning notes, reference data
├── solver/                     # generic Rust cycle solver, compiled into the package as f404._solver (ADR-0015, ADR-0019)
├── benchmarks/                 # pyCycle parity benchmarks on shared gas tables (ADR-0015)
├── proofs/                     # optional Lean proofs of selected solver formulas; nothing depends on Lean
├── HANDOFF.md                  # session handoff notes
├── run.yml                     # default sweep configuration
├── example_cycles/             # upstream pyCycle examples; tests use two of them
└── pyproject.toml              # packaging and test configuration
```

Under `docs/`, `guide/` holds the user guides (mirrored read-only to the GitHub
wiki), `adr/` the decision records, and `improvements/` two unscheduled ideas
and an archived design note.
[`references/`](references/README.md) lists the general aerothermal methods the
model uses (keeping source PDFs in `pdf/` and Obsidian-compatible markdown
conversions, with figures, in `md/`). Published F404 performance data is
archived in
[`Jhawk414/open-engine-data`](https://github.com/Jhawk414/open-engine-data/tree/main/engines/f404).

## Modules and public API

![F404 architecture and public API](f404_architecture.svg)

Solid arrows are the default Rust path and dashed arrows the optional pyCycle
path. `f404 compare` and `f404 verify` are left off, as is `printer.py`, which
prints pyCycle's console tables for `verbose=True`. The package exports `CORE_DECK_COLUMNS`, `CycleSpec`, `Deck`,
`DesignConvergenceError`, `DesignInputs`, `Engine`, `F404_CYCLE`,
`InfeasibleDesignError`, `ODCommand`, `PlaSchedule`, `design`, `run_point`,
`studio`, `sweep` and `validate_cycle_spec`
([ADR-0005](adr/0005-public-python-api.md),
[ADR-0006](adr/0006-pla-definition.md),
[ADR-0007](adr/0007-single-source-bounds-and-design-feasibility.md),
[ADR-0009](adr/0009-deck-container-and-optional-pandas.md),
[ADR-0010](adr/0010-multi-topology-cycle-spec.md),
[ADR-0011](adr/0011-f404-studio.md)).

## Solver backends

`design()`, the studio and the CLI take `solver`, and the returned `Engine` keeps
that backend for every later call ([ADR-0016](adr/0016-solver-backend-contract.md)).

| | `rust` (default) | `pycycle` |
|---|---|---|
| Install | included in `f404` | `f404[pycycle]` |
| Cycles | F404 | F404 and any `CycleSpec` |
| Off-design points | each solved on its own, from the DESIGN and anchor states | warm-started from the last point, with bridges |
| `Engine.prob` and raw OpenMDAO paths | no | yes |

A backend that is missing or fails raises an error. `f404` never switches to the
other one. Both use the same equations, maps and gas table, and
[`benchmarks/`](../benchmarks/README.md) compares them. The sections below name
the pyCycle classes and paths. The Rust cycle in `backend.py` has the same
stations and laws.

## DESIGN and OD

`mp_cycle.py` instantiates `MixedFlowTurbofan` twice:

- with `design=True`: the DESIGN point, solved once to size the engine, with the
  afterburner as a duct;
- with `design=False`: `OD`, with the afterburner as a combustor.

It passes converged map scalars, station areas and the nozzle throat from
DESIGN into `OD`, so off-design calculations use the one sized engine geometry.
`aug_ctrl.Tt7_cmd` sets the mode. A dry sweep holds it at 0 and throttles Tt4.
A wet sweep holds Tt4 at mil and throttles Tt7.

## Cycle model

`MixedFlowTurbofan` in `engine_model.py` models the twin-spool, mixed-flow,
afterburning F404 turbofan.

- **Spools:** the fan and LP turbine share `lp_shaft` (10,000 rpm). The HP
  compressor and HP turbine share `hp_shaft` (14,000 rpm). The model has no
  stage counts. The real engine has a 3-stage fan, a 7-stage HP compressor and
  single-stage turbines.
- **Power extraction:** `DesignInputs.HPX` takes customer power off the HP shaft
  at DESIGN and every OD point. It defaults to 0 hp
  ([ADR-0013](adr/0013-hp-power-extraction.md)).
- **Cooling bleeds:** the HPC interstage bleed (`cool1`, 5.07% of HPC flow)
  cools the LPT. The compressor discharge bleed (`cool3`, 11.0%) cools the HPT.
- **Mixer and afterburner:** core and bypass flow mix in a confluent mixer, pass
  through the afterburner, then expand through a variable convergent-divergent
  nozzle (`mixed_nozz`). Off-design, the afterburner is always a combustor. A
  commanded Tt7 at or below its inlet temperature (0 included) is dry, with zero
  fuel. Its pressure loss is a flameholder drag loss (2.1%, dry and wet, also in
  the DESIGN sizing) plus a Rayleigh loss that grows with heat addition (6.6% in
  total at SLS max AB), after Kumar (1980) ([#33](https://github.com/Jhawk414/F404/issues/33)).
- **Combustion efficiency:** `CombustionEfficiency` implements the Kurzke &
  Halliwell (2018) loading correlation for both burners, and
  `EfficientCombustor` applies burned-fraction composition while counting all
  metered fuel in `Wfuel` and `Wout`
  ([ADR-0014](adr/0014-combustion-efficiency.md),
  [#35](https://github.com/Jhawk414/F404/issues/35)). `ab_eff_ref` defaults to
  0.90 (assumed).
- **One engine, two modes:** the engine is sized once, at SLS dry mil (11,000 lbf,
  Tt4 3100 R). Dry and wet run on one off-design point. Dry uses the DESIGN nozzle
  throat (A8). Wet opens A8 by choked-throat continuity, just enough to pass the
  hotter flow, which keeps the gas generator close to the dry state
  ([#8](https://github.com/Jhawk414/F404/issues/8), wet half). Max AB is Tt7
  3584.20 R, calibrated to 17,700 lbf at SLS on the `om-pycycle` 4.4.1 table
  (giving 17,691 lbf on the bundled finer gas table,
  [ADR-0018](adr/0018-finer-gas-table.md)). See
  [ADR-0001](adr/0001-single-engine-sizing.md) for the sizing and
  [ADR-0002](adr/0002-single-od-topology.md) for the single OD topology, the loss
  and the A8 law.

## Life of an `Engine`

`design()` sizes the engine once. `sweep()` and `run_point()` then reuse it,
starting every call from the SLS max-AB anchor so earlier calls don't steer
later ones ([#59](https://github.com/Jhawk414/F404/issues/59)). The diagram shows
the default Rust backend, which starts each off-design point from the stored
DESIGN and anchor states and so has nothing to restore. pyCycle restores its
anchor vector before each call, then warm-starts each point from the last.

![Engine lifecycle](f404_engine_lifecycle.svg)

## Editing the diagrams

`f404_architecture.html` and `f404_engine_lifecycle.html` are the sources. Each
`.svg` is exported from the `.html` of the same name, so edit the HTML and export
again. Never edit those SVGs by hand. Commit both files together. `f404_cycle.svg`
and `f404_cycle.png` are compiled from `f404_cycle.typ` with Typst.
