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
   exact same thermodynamic table (`AIR_JETA_TAB_SPEC` from `om-pycycle==4.4.1`,
   converted bit-for-bit to `.gtgas`).
2. **State the machine and method.** Timing tables record OS, CPU, Python and
   Rust versions, thread count, sample count, and cold vs. warm starting guesses.
3. **Attribution.** Component equations, maps, atmosphere splines, and table
   semantics derive from NASA Glenn pyCycle (Apache License 2.0).

## Progression

| Directory | Engine | Wave |
| --- | --- | --- |
| `simple_turbojet/` | `example_cycles/simple_turbojet.py` (single spool) | Wave 1b |
| `n3_turbofan/` | NASA N+3 geared turbofan (4 coupled points, 35 unknowns) | Wave 2 |
| `f404/` | GE F404 dry and wet vs. committed decks and tight-tolerance pyCycle | Wave 2 |

## Running benchmarks

```bash
# Export full/coarse gas tables, US1976 atmosphere, turbojet and F404 maps
python benchmarks/export_pycycle_data.py

# Also export NASA N+3 maps from an OpenMDAO/pyCycle checkout
python benchmarks/export_pycycle_data.py --pycycle-repo /path/to/pyCycle

# Run turbojet, N+3, and F404 parity benchmarks
python benchmarks/simple_turbojet/benchmark.py
python benchmarks/n3_turbofan/benchmark.py --pycycle-repo /path/to/pyCycle
python benchmarks/f404/benchmark.py --write-summary
python benchmarks/f404/benchmark.py --ci

# Compare the F404 gas table with CEA and with the limit proved in proofs/ (about 20 s)
python -W ignore benchmarks/gas_table_limit.py
```

Generated tables and JSON files live under the git-ignored `benchmarks/.cache/`
directory.
