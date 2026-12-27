[![Status: In Development](https://img.shields.io/badge/status-in%20development-orange.svg)](docs/status.md)
[![Last Commit](https://img.shields.io/github/last-commit/Jhawk414/F404?logo=github)](https://github.com/Jhawk414/F404/commits/main)
[![Open Issues](https://img.shields.io/github/issues/Jhawk414/F404?logo=github)](https://github.com/Jhawk414/F404/issues)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE.txt)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24072855.svg)](https://doi.org/10.5281/zenodo.24072855)

# F404

A GE F404 twin-spool, low-bypass, mixed-flow, afterburning turbofan cycle model.
It runs on a bundled Rust solver whose equations, component maps and gas
properties come from [NASA Glenn's pyCycle](https://github.com/OpenMDAO/pyCycle).
pyCycle itself is an optional second solver.

Given a target thrust and component parameters (fan and HPC pressure ratios,
component efficiencies, cooling bleed fractions), the model sizes the engine at
sea-level static (SLS) conditions. It then sweeps flight Mach, altitude,
temperature offset and throttle to build an off-design performance deck, with
one row per requested point, converged or not.

**Status:** in development. The model is one engine, sized at SLS dry mil power,
and runs dry and wet as one off-design point. It has not been validated against
public F404 data. The sources are archived in
[`Jhawk414/open-engine-data`](https://github.com/Jhawk414/open-engine-data/tree/main/engines/f404),
and the methods the model uses are in [`docs/references/`](docs/references/README.md).
Convergence coverage is in [`docs/status.md`](docs/status.md).

## Cycle

![F404 Turbofan Cycle Architecture](docs/f404_cycle.svg)

*Source: [`docs/f404_cycle.typ`](docs/f404_cycle.typ).*

The engine is sized once, at SLS dry mil (11,000 lbf, Tt4 3100 R). Max AB is Tt7
3584.20 R, calibrated to 17,700 lbf at SLS on the `om-pycycle` 4.4.1 table with
combustion efficiency ([ADR-0014](docs/adr/0014-combustion-efficiency.md)); on
the bundled finer gas table ([ADR-0018](docs/adr/0018-finer-gas-table.md)) it
gives 17,691 lbf. Component details are in
[`docs/architecture.md`](docs/architecture.md#cycle-model), with the reasoning in
[ADR-0001](docs/adr/0001-single-engine-sizing.md) and
[ADR-0002](docs/adr/0002-single-od-topology.md).

## Architecture

![F404 architecture and public API](docs/f404_architecture.svg)

The CLI, the Python API and the studio all call one solver backend. The default
backend runs the bundled Rust solver, and `solver='pycycle'` selects pyCycle
([ADR-0016](docs/adr/0016-solver-backend-contract.md)). `sweep()` returns an
immutable `Deck` ([ADR-0009](docs/adr/0009-deck-container-and-optional-pandas.md)).
On pyCycle, `design()` also accepts any topology implementing `CycleSpec`
([ADR-0010](docs/adr/0010-multi-topology-cycle-spec.md)). See
[`docs/architecture.md`](docs/architecture.md) for the repo layout and the life
of an `Engine`.

## Installation

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and
[Rust](https://rustup.rs) 1.100.1 (`rustup toolchain install 1.100.1`), which
compiles the bundled Rust solver, then run

```bash
git clone git@github.com:Jhawk414/F404.git
cd F404
uv sync --locked --extra all
```

The development environment defaults to Python 3.12, matching the fast CI job.
F404 supports Python 3.9+.

With pip, run `python -m pip install -e .` in an active virtual environment. The
extras are `pycycle` (OpenMDAO 3.17.0+ and `om-pycycle` 4.4.1+), `pandas`, `plot`,
`test` and `all`.

To work on the Python code without Rust, run
`uv sync --locked --no-install-project --extra all` and then
`uv run --no-sync pytest`. Tests that need the Rust solver are skipped, the
`f404` command is not installed, and `design()` needs `solver='pycycle'`.

If a non-editable install of F404 0.9.0 or older is in the environment, run
`pip uninstall f404` before upgrading. Those releases shipped their own copy of
`pycycle/`, and removing it during an upgrade also deletes files `om-pycycle`
just installed.

Check the install with:

```bash
uv run --locked --extra all f404 verify    # under 1 s
```

`verify` solves DESIGN, SLS dry mil and SLS max AB, and compares the results to
shipped reference values at a relative tolerance of 1e-6
([ADR-0004](docs/adr/0004-verify-install-check.md)).

## Usage

Run the default sweep from the committed [`run.yml`](run.yml), or size the engine
and sweep it from Python:

```bash
f404 run.yml                              # dry + wet grid; decks in decks/ (columns in deck/nomenclature.md)
f404 sweep --pla 31,130,33                # unified dry-to-max-AB PLA sweep
f404 sweep --mode wet --alt 0,10000,2500  # a custom temperature-driven sweep
f404 design                               # size the engine and print the results
f404 design --solver pycycle              # the same on pyCycle; needs f404[pycycle]
f404 compare old.csv new.csv              # % change per shared column, points converged in both
```

```python
from f404 import DesignInputs, PlaSchedule, design, run_point, sweep

eng = design(DesignInputs(hpc_PR=7.0))
row = run_point(eng, alt=5000, mach=0.8, dts=-30, pla=87)
deck = sweep(eng, mach=[0.001, 0.4], alt=0, dts=0, pla=[130, 92.5, 87, 31])
```

Flags, range rules and YAML keys are in the [CLI guide](docs/guide/cli.md). The
[Python guide](docs/guide/python.md) covers the API, and
[`deck/nomenclature.md`](deck/nomenclature.md) documents every deck CSV column.

## Development

```bash
uv run --locked --extra all pytest tests -m "not slow"    # fast tests, ~15 s
uv run --locked --extra all pytest tests                  # full suite, ~3 min with -n 4, several times that serially
```

CI runs `f404 verify` and the fast tests on every PR to `main`. Details are in
[`docs/testing.md`](docs/testing.md). Planned work is in the
[GitHub issues](https://github.com/Jhawk414/F404/issues), with the suggested order
in [`HANDOFF.md`](HANDOFF.md). The Rust solver is in `solver/`, and
[`benchmarks/`](benchmarks/README.md) checks it against pyCycle on the same gas
table ([ADR-0015](docs/adr/0015-rust-cycle-solver.md)). That is verification of
the solver, not validation of the engine model. Selected solver formulas are also
proved in Lean, with the limits listed in [`proofs/`](proofs/README.md). After the
v0.12.0 release, the next change is the dry nozzle schedule and flight idle planned in
[ADR-0020](docs/adr/0020-dry-nozzle-schedule-and-idle.md). For parametric sizing
and sensitivity studies, see the [Studio guide](docs/guide/studio.md).

## Acknowledgments

This repo is a fork of NASA Glenn's [pyCycle](https://github.com/OpenMDAO/pyCycle)
(`om-pycycle` on PyPI, Apache 2.0), built on [OpenMDAO](https://openmdao.org/).
The Rust solver's component equations, maps, atmosphere and gas table derive from
pyCycle ([`NOTICE.txt`](NOTICE.txt)), and pyCycle is the reference it is checked
against. `example_cycles/` is upstream code, synced to 4.4.1. To cite this model,
use [`CITATION.cff`](CITATION.cff). Please also cite pyCycle:

> E. S. Hendricks and J. S. Gray, "pyCycle: A Tool for Efficient
> Optimization of Gas Turbine Engine Cycles," *Aerospace*, vol. 6, iss. 87,
> 2019. doi:10.3390/aerospace6080087

## License

Apache License 2.0. See [`LICENSE.txt`](LICENSE.txt).
