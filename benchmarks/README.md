# Benchmarks

Side-by-side verification benchmarks comparing the Rust cycle solver in
`solver/` against NASA Glenn Research Center's
[pyCycle](https://github.com/OpenMDAO/pyCycle) (`om-pycycle==4.4.1`, Apache
License 2.0).

Matching pyCycle on the same gas table is **verification**, not
**validation**. It confirms that the new solver reproduces pyCycle's equations
and numerics; it does not show that a cycle model matches real engine test data.

## Rules

1. **Same gas table.** Every benchmark runs pyCycle and the Rust solver on the
   exact same thermodynamic table, converted bit-for-bit to `.gtgas`. The turbojet
   and N+3 use `AIR_JETA_TAB_SPEC` from `om-pycycle==4.4.1`. The F404 uses its own
   finer table, `air_jeta_f404.npz` ([ADR-0018](../docs/adr/0018-finer-gas-table.md)).
2. **State the machine and method.** Timing tables record OS, CPU, Python and
   Rust versions, thread count, sample count, and cold vs. warm starting guesses.
3. **Attribution.** Component equations, maps, atmosphere splines, and table
   semantics derive from NASA Glenn pyCycle (Apache License 2.0).

## What is here

| Script | What it compares |
| --- | --- |
| `simple_turbojet/benchmark.py` | The single-spool turbojet in `example_cycles/simple_turbojet.py` |
| `n3_turbofan/benchmark.py` | NASA's N+3 geared turbofan (4 coupled points) |
| `f404/benchmark.py` | The F404, dry and wet, against the committed decks and pyCycle at a tight tolerance |
| `f404/studio_benchmark.py` | F404 gradients and calibration fits on both solvers |
| `gas_table_limit.py` | The F404 gas table against CEA |

## Running benchmarks

The scripts import the solver as the separate package `cycle_solver`, which
`uv sync` does not install. Follow the
[README installation steps](../README.md#installation), activate `.venv`, then add
it. This compiles `solver/`, so it needs Rust. A later `uv sync` removes it again.

```bash
uv pip install ./solver
```

```bash
# Export full/coarse gas tables, US1976 atmosphere, turbojet and F404 maps
python benchmarks/export_pycycle_data.py

# Also export NASA N+3 maps from an OpenMDAO/pyCycle checkout
python benchmarks/export_pycycle_data.py --pycycle-repo /path/to/pyCycle

# Run turbojet, N+3, and F404 parity benchmarks
python benchmarks/simple_turbojet/benchmark.py
python benchmarks/n3_turbofan/benchmark.py --pycycle-repo /path/to/pyCycle
python benchmarks/f404/benchmark.py        # several minutes, nearly all of it pyCycle
python benchmarks/f404/benchmark.py --ci   # the shorter set that CI runs

# Compare gradients and calibration fits (several minutes)
python benchmarks/f404/studio_benchmark.py

# Compare the F404 gas table with CEA and with the limit proved in proofs/ (about 20 s)
python -W ignore benchmarks/gas_table_limit.py
```

`--write-summary` on either F404 script replaces the committed
`parity_summary.md` or `studio_summary.md`. Generated tables and JSON files live under the git-ignored `benchmarks/.cache/`
directory.
