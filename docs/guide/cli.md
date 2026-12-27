# CLI guide

The `f404` command (or `python -m f404`) sweeps the sized engine, prints its design
result, and compares decks. Follow the
[README installation steps](https://github.com/Jhawk414/F404/blob/main/README.md#installation).
Activate your environment to run the commands below, or prefix them with
`uv run --locked --extra all`.

```bash
f404 run.yml                    # run the committed YAML grid; decks in decks/
f404 --example-yaml             # print a runnable commented example
f404 sweep                      # dry + wet, default grid, decks in the cwd
f404 sweep --mode wet           # one mode only
f404 sweep --mach 0             # static only (flown at Mach 0.001)
f404 sweep --alt 0 --dts -20,20,10   # one altitude, a dTs range
f404 design                     # solve and print DESIGN, and OD at mil and max AB
f404 compare old.csv new.csv    # % change of every deck column, new vs old
f404 verify                     # check the install reproduces the reference (under 1 s)
f404 verify --solver pycycle    # run on pyCycle (also sweep, design)
f404 --help                     # and `f404 sweep --help`, `f404 design --help`
                                # (rich panels; plain argparse text for usage errors)
```

## Choosing the solver

`sweep`, `design` and `verify` run on the bundled Rust solver, which writes the
default 1,584-point dry and wet decks in under a second once Python has started.
`--solver pycycle` runs them on NASA's pyCycle instead, which takes 10 to 20
minutes per mode for the same decks. It needs an extra:

```bash
uv sync --extra pycycle          # from a checkout; or: pip install -e ".[pycycle]"
f404 verify --solver pycycle
f404 sweep --solver pycycle --out /tmp/pyc1
```

If the solver you asked for is missing, the command exits 2. It never runs the
other one instead.

The Rust solver's tables ship inside `f404`. To run on other tables, pass a gas table, or a directory holding
`air_jeta_f404.gtgas`, `atm_us1976.json` and `f404_maps.json`. If a file is
missing, the command exits 2 before it writes anything.

| Flag | YAML key | Meaning | Default |
|---|---|---|---|
| `--solver` | `solver` | `rust` or `pycycle` | `rust` |
| `--data-dir DIR` | `data_dir` | directory with tables to use instead of the packaged ones | `F404_DATA_DIR`, if set |
| `--gas-table FILE` | `gas_table` | gas table to use instead of the packaged one or the one in that directory | `F404_GAS_TABLE`, if set |

The YAML keys go at the top level, next to `sweep:`. The two path settings are
errors with pyCycle. Snapshots record the solver and the absolute path of any
tables you chose, whether by flag, YAML key or environment variable. A data
directory is recorded together with the gas table loaded from it. Packaged tables
are not recorded, so unset `F404_DATA_DIR` and `F404_GAS_TABLE` before you rerun a
snapshot that lacks `data_dir`.

A run file with no `solver` key runs on Rust and prints a notice. Snapshots from
v0.11.0 and earlier have no such key, and pyCycle solved them. Add
`solver: pycycle` at the top level to rerun one as it was.

Rust decks have an `off_table` column that pyCycle decks lack. It names the tables that a
converged point extrapolates, or says `none`. Its `failure` tags are more
specific than pyCycle's, for example `not_converged:balance.nozzle area`.

## YAML run configuration

Pass a single `.yml` or `.yaml` filename: `f404 run.yml`. Extra arguments are
rejected; edit the file to change settings. The committed
[`run.yml`](https://github.com/Jhawk414/F404/blob/main/run.yml) reproduces the
default dry and wet grids, with output in `decks/`.

```yaml
solver: rust
sweep:
  mode: both
  mach: [0.001, 0.2, 0.4, 0.6, 0.8, 0.95]
  alt: "0,5000,2500"
  dts: "-50,50,10"
  throttle:
    dry: "2500,3100,200"
    wet: "2984.20,3584.20,200"
  out: decks
```

Every key shown is required (`solver` is optional, see above), including both `throttle` keys even when running
one mode. Unknown keys at any level and duplicate YAML keys are errors.

An optional `design:` block re-sizes the engine before the sweep. Its keys are
the [`DesignInputs`](python.md#designinputs) fields, and any left out keep the
calibrated defaults:

```yaml
design:
  hpc_PR: 7.0
  hpc_cool1_frac_W: 0.04
sweep:
  ...
```

The default grids start at the default engine's `mil_Tt4` (3100 R) and
`max_Tt7` (3584.20 R); set `throttle` to match a re-sized engine's
temperatures. A throttle list that starts elsewhere is reached through bridge
points from the sea-level-static start, so it runs, but probably isn't the
grid you meant.

| Key | Accepted input | Meaning |
|---|---|---|
| `mode` | `dry`, `wet`, `both` | Which deck modes to run |
| `mach` | scalar, range string, numeric list | Flight Mach, at least 0 and below 1 |
| `alt` | scalar, range string, numeric list | Altitude, ft |
| `dts` | scalar, range string, numeric list | ISA temperature offset, R |
| `throttle.dry` | scalar, range string, numeric list | Core Tt4, R |
| `throttle.wet` | scalar, range string, numeric list | Augmentor Tt7, R |
| `out` | non-empty path string | Output directory, created if missing |

A scalar holds an axis constant. A quoted range is `"min,max,step"`, inclusive
of max; a YAML list contains explicit points, never a range triple. Each axis
is limited to **10,000 points**, checked before range expansion. This caps one
axis, not the product of the sweep dimensions.

Explicit lists must be nonempty, finite, and duplicate-free, with no booleans
or numeric strings. They must already follow traversal order:

- Mach and altitude: ascending.
- dTs: non-negative values ascending, then negative values descending
  (`[0, 10, 20, -10, -20]`).
- Dry/wet throttle: descending, with positive temperatures.

An out-of-order list is an error, never silently sorted. For example,
`dts: [-50, 50, 10]` is rejected; write `dts: "-50,50,10"` for a range.
Range strings are expanded into the same traversal order used by CLI flags.
Mach values below 0.001 are flown at 0.001; inputs that collapse to duplicate
static points are rejected.

`out` is relative to the **working directory**, just like `--out`, rather than
the YAML file's directory. The models validate path syntax independently of the
filesystem; the CLI creates the directory and checks snapshot writes before
solving. Invalid settings or unusable output paths exit 2 with field/input or
filesystem error context. For example:

```text
sweep.throttle.dry: throttle values must be in descending traversal order. For a range, quote min,max,step. (got [2500, 3100, 100])
```

Every YAML or flag sweep saves its full design inputs, resolved axes and an
absolute output path in a snapshot matching each deck:

| Deck | Snapshot |
|---|---|
| `cycle_deck_dry.csv` | `run_dry.resolved.yml` |
| `cycle_deck_wet.csv` | `run_wet.resolved.yml` |
| `cycle_deck_full_envelope.csv` | `run_both.resolved.yml` |

A `both` run writes all three snapshots. A later single-mode run replaces only
its own snapshot and deck, preserving the other mode and combined snapshots.
Snapshots record requested settings before solving, are ignored by Git, and
can be rerun with `f404 path/to/run_dry.resolved.yml`. Reusing the same mode
and output directory overwrites that mode's files; use separate directories
to retain multiple runs.

Print a runnable example with all three axis forms and a short inline comment
beside every key:

```bash
f404 --example-yaml > custom.yml
# Review or edit the example settings, then:
f404 custom.yml
```

The example writes a small grid to `deck/example/`; it is distinct from the
full default envelope in the committed `run.yml`. `--example-yaml` runs without
a subcommand. Existing `sweep`, `design`, and `compare` commands remain available.
No model is built or solved until inputs and snapshot writes succeed.

## `f404 sweep`

Sweeps the sized engine over flight Mach, altitude, temperature offset and
throttle, and writes `cycle_deck_dry.csv` / `cycle_deck_wet.csv` (plus
`cycle_deck_full_envelope.csv` for `--mode both`). With no range flags the
grid is the default one below, so the output covers the same points as the committed decks in
[`deck/`](https://github.com/Jhawk414/F404/tree/main/deck). pyCycle made those
decks. The Rust results match them within the
[parity limits](https://github.com/Jhawk414/F404/blob/main/benchmarks/f404/parity_summary.md)
and converge at more points.

Every requested point is a row, failed ones included
([#27](https://github.com/Jhawk414/F404/issues/27)):

- The deck leads with the inputs: `mode, converged, alt, dTs, MN, T4_cmd, T7_cmd`.
- `T4_cmd`/`T7_cmd` are the commanded burner and augmentor exit temperatures: dry is `(Tt4, 0)`, wet is `(3100, Tt7)`.
- A failed row has blank outputs, and its last column, `failure`, says why:
  - `AnalysisError`: Newton failed;
  - `RuntimeError`: singular Jacobian;
  - `bound:<state>`: a balance state saturated at its bound;
  - `target`: T4/T7 missed;
  - `eff_range`: active combustion efficiency non-finite or `<= 0`;
  - on Rust, `<code>:<variable>`, for example `not_converged:balance.nozzle area`;
  - `table_range`: converged pyCycle station `P` or `T` fell outside `air_jeta_f404.npz` bounds (ADR-0018).
- In Python, `Deck.converged()` keeps the converged rows.

| Flag | Meaning | Default |
|---|---|---|
| `--mode {dry,wet,both}` | afterburner mode (cannot be combined with `--pla`) | `both` |
| `--mach MIN,MAX,STEP` | flight Mach, below 1 | `0.001, 0.2, 0.4, 0.6, 0.8, 0.95` |
| `--alt MIN,MAX,STEP` | altitude, ft | `0,5000,2500` |
| `--dts MIN,MAX,STEP` | ISA temperature offset, R | `-50,50,10` |
| `--throttle MIN,MAX,STEP` | Tt4 (dry) or Tt7 (wet), R; mutually exclusive with `--pla` | `2500,3100,200` dry, `2984.20,3584.20,200` wet |
| `--pla MIN,MAX,STEP` | GE engine-level PLA, deg (`31..130`); spans dry and wet in one pass; mutually exclusive with `--throttle` and `--mode` | none |
| `--out DIR` | deck directory, created if missing | `.` |

```bash
# Wet sweep: T7 from max AB (3584.20 R) down in 200 R steps (Tt4 held at mil, 3100 R)
f404 sweep --mode wet --alt 0,10000,2500 --dts 0,20,10 --out /tmp/run1

# Unified PLA sweep across wet and dry (writes cycle_deck_pla.csv + run_pla.resolved.yml)
f404 sweep --pla 31,130,33 --mach 0 --alt 0 --dts 0 --out /tmp/pla1
```

The wet default steps down from the calibrated max AB, `MAX_Tt7`. Decks from
before [#37](https://github.com/Jhawk414/F404/issues/37) used 3598.35 → 2998.35 R; to
compare against one point for point, add `--throttle 2998.35,3598.35,200`.

- Each range is one `min,max,step` triple, inclusive of `max`, bare or
  bracketed (`--alt [0,10000,1000]`). The order is fixed.
- A single value holds the axis constant (`--alt 0`, `--throttle 3100`).
  Step 0 is not a constant axis; it is an error.
- A range may start with a negative number (`--dts -20,20,10`). `main()` joins
  it to its flag before argparse, which would otherwise read it as a flag
  ([#22](https://github.com/Jhawk414/F404/issues/22)).
- Axes are walked in the order the solver's warm-starting expects, whatever
  the flag order: `--dts` hot side first (0, +10 … then −10 …), `--throttle`
  high power to low, `--mach` ascending. Nesting is throttle → Mach → alt →
  dTs. Each Mach step walks the alt/dTs block back the way it came, so
  consecutive points stay neighbours.
- `--throttle` needs `--mode dry` or `--mode wet`: it is a different
  temperature in each.
- Mach 0 is flown at 0.001 (`STATIC_MN`): at exactly 0 the flow solve
  gives NaN. Mach 1 and above is rejected, because the inlet's fixed ram
  recovery is subsonic only ([#38](https://github.com/Jhawk414/F404/issues/38)).

A malformed flag stops the run before any model is built, with a message
naming the problem: a range that isn't exactly three finite numbers, a
non-positive step, `min` above `max`, a step that doesn't divide `max − min`
evenly (so the sweep would silently stop short of `max`), an unusable
`--throttle` or `--out`. Exit status 2 for bad arguments.

## `f404 design`

Sizes the engine and prints the DESIGN point, and `OD` at mil (dry) and at max AB
at sea-level static, without sweeping. There is one engine, so there is no
`--mode`. The three points share one table of the deck's outputs. On pyCycle, each
point prints its own component tables. Three flags override the targets:

- `--fn-target`: dry mil sizing thrust.
- `--mil-tt4`: core burner exit temperature.
- `--max-tt7`: max-AB afterburner exit temperature.

Each value must be a positive, finite number; otherwise the command exits 2
before solving, naming the field (`design.fn_target: Input should be greater
than 0 (got -5.0)`). A `DESIGN` solve that saturates a balance bound exits 2
with `InfeasibleDesignError` (naming the saturated balances and, when
`balance.W` saturates alone on a closed cycle, the specific-thrust range required
to clear the scaled `DESIGN` `W` bounds). A `--max-tt7` at or below the SLS-mil augmentor inlet
temperature (about 1507 R) would leave the afterburner dry, so it exits 2 with
`MaxTt7TooLowError` (a subclass of `InfeasibleDesignError`). An unbound
`DESIGN` convergence failure (`DesignConvergenceError`) or an off-design
non-converging solve exits 1 with the solver's message. Component inputs are
set through a YAML `design:` block or from [Python](python.md).

`python -m f404.sweep_full_envelope [--mode ...]` still works and is
the same as `f404 sweep`.

## `f404 compare`

Compares two decks, `NEW` against `BASE`, and prints a markdown report:
- which points converge in only one of them;
- for every shared column, over the points converged in both, the min and max % change, the largest |%|, and the point where it occurs.

```bash
f404 compare deck/cycle_deck_wet.csv /tmp/run1/cycle_deck_wet.csv
f404 compare old.csv new.csv --cols Fn,TSFC,BPR --changed-only
```

- **Matching.** Rows match on the inputs: `(mode, alt, dTs, MN, T4_cmd, T7_cmd)`
  for throttle decks, and `(alt, dTs, MN, PLA)` when both decks carry `PLA` (so
  recalibrated schedules report `T4_cmd`/`T7_cmd` shifts as compared columns;
  comparing a PLA deck with a throttle deck is an error).
  - `alt`, `dTs`, `MN`, `T4_cmd`, and `T7_cmd` match at 1e-6 so fractional grids
    stay distinct; `PLA` matches at full float64 precision so closely spaced
    angles near schedule boundaries stay distinct.
  - Full-envelope decks (both modes) compare too.
  - Points in only one deck are listed.
  - Decks from before #27 have no command columns. Their solved T4 (dry) or
    T7 (wet) stands in: it takes the other deck's command within 0.5 R, or
    rounds to 1 R if the other deck has no commands either.
- **Convergence.** The report lists points converged only in base
  (regressions) and only in new (gains), and counts points failed in both.
- **Errors (exit 2).** Two rows on one key; two commands within 0.5 R of one
  solved T4/T7 of a deck without commands; comparing a PLA deck with a throttle
  deck; and `--cols` naming a column either deck lacks, one that isn't numeric,
  or a matched/summary column (`mode`, `alt`, `dTs`, `MN`, `converged`,
  `failure`, plus `T4_cmd`/`T7_cmd` on throttle decks or `PLA` on PLA decks).
  On PLA decks `T4_cmd` and `T7_cmd` are comparable outputs.
- **Near-zero base values.** Points whose base value is ~0 (dry `FAR_ab`, a
  zero loss) are compared in absolute terms, on a separate `(abs)` row.
- **Missing values.** One-sided blank or non-finite values are reported on an
  `(invalid)` row and the command exits 1. Matching blanks in both decks (such
  as `eta_ab` on dry rows) are treated as blank-in-both and ignored. A missing
  result never reads as "no change".
- **Proof for a model change.** Sweep before and after, then compare. Decks
  are read back at round-trip precision, so a 0 means bit-identical.

## `f404 verify`

Checks that an install reproduces the model, in under a second (about 3 s on
pyCycle). It solves DESIGN,
then OD at sea-level static dry mil and max AB, and compares Fn, TSFC, BPR, W,
A8, T4 and T7 at each point with `src/f404/verify_reference.json` (shipped
with the package) to a relative tolerance of 1e-6. pyCycle produced those values,
so on Rust this also checks the two solvers against each other. Output: the
solver, Python, NumPy, SciPy and platform versions (on Rust, also the start of
the gas table's SHA-256), one row per check (value,
expected, relative difference, PASS or FAIL) and a summary line.

```bash
f404 verify
f404 verify --json
```

- `--json`: print `{passed, rel_tol, versions, checks}` instead, each check
  being `{point, quantity, value, expected, rel_diff, ok}`.
- **Exit codes.** 0 when every check passes; 1 when any fails or the solve
  does not converge.
- **Tolerance.** 1e-6 is ±0.011 lbf on 11,000 lbf. Library versions move the
  results by about 1e-14, so a failure means the model or its inputs changed.
  The reasoning and measurements are in
  [ADR-0004](https://github.com/Jhawk414/F404/blob/main/docs/adr/0004-verify-install-check.md).
- **Updating the reference.** Only when a change to the model is meant to
  move these numbers: copy the `value` fields of `f404 verify --json` into
  `verify_reference.json` (from `--solver pycycle`), in the same PR, and say there why they moved.
