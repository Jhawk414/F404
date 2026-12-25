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

## Exporting reference data

```bash
uv run python benchmarks/export_pycycle_data.py
```

Generated tables and JSON files live under the git-ignored `benchmarks/.cache/`
directory.
