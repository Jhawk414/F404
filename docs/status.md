# Convergence status

The committed decks come from pyCycle, the optional second solver and the
reference the default Rust solver is checked against (OpenMDAO 3.45.2, `om-pycycle` 4.4.1, bundled
`air_jeta_f404.npz` gas table per [ADR-0018](adr/0018-finer-gas-table.md), and
combustion efficiency per [ADR-0014](adr/0014-combustion-efficiency.md)): 792
points per mode on the one sized engine, with DESIGN and OD at the same static
Mach 0.001 ([#37](https://github.com/Jhawk414/F404/issues/37)). Dry took 11.4
min and wet 18.3 min, run in parallel on an Apple silicon Mac.

| Mode | Converged | Throttle sweep |
|---|---|---|
| Dry | 775 / 792 | Tt4 3100 to 2500 R |
| Wet | 724 / 792 | Tt7 3584.20 to 2984.20 R (Tt4 fixed at 3100 R MIL) |

On the same grid and gas table, the Rust solver converges 790 dry and 784 wet
points, including each point pyCycle converges
([parity summary](../benchmarks/f404/parity_summary.md)). The rest of this page
describes the committed pyCycle decks.

pyCycle points converged by Mach, out of 132 per cell:

| MN | 0.001 | 0.2 | 0.4 | 0.6 | 0.8 | 0.95 |
|---|---|---|---|---|---|---|
| Dry | 124 | 126 | 129 | 132 | 132 | 132 |
| Wet | 100 | 108 | 120 | 132 | 132 | 132 |

At SLS standard day, static to M 0.95, dry mil Fn falls from 11,000 to 9,252 lbf
(minimum 9,247 lbf at M 0.8; static TSFC 0.6267). Max AB Fn runs from 17,691 to
18,810 lbf, with a minimum of 16,859 lbf at M 0.4 (static TSFC 1.5868). Across
converged points, `eta_burner` spans 0.9688 to 0.9973 dry (0.9929 to 0.9973
wet), `eta_ab` spans 0.8762 to 0.9280 wet (blank dry), max `FAR_ab` is 0.04189
(limit 0.06), and max burned total FAR (`(Wf_core*eta_b + Wf_ab*eta_ab)/W`) is
0.05045 (against 0.05490 if all metered fuel entered the gas table).

## Decks

[`deck/cycle_deck_dry.csv`](../deck/cycle_deck_dry.csv) and
[`deck/cycle_deck_wet.csv`](../deck/cycle_deck_wet.csv) hold one row per requested
point at full float64 precision. A failed row has blank outputs (`NaN` in `Deck`,
with `deck.to_dataframe()` if `f404[pandas]` is installed). `eta_ab` is also
blank on every dry row. The counts above are grouped by `('mode', 'MN')` over
`deck.converged()` (or `df.groupby(['mode', 'MN']).converged.sum()` in pandas).
The columns are `INPUT_COLUMNS` and `DECK_COLUMNS` (both in `sweep_utils.py`),
then `failure`.

## Where the failures are

Tracked in [issue #3](https://github.com/Jhawk414/F404/issues/3) and readable from
the `failure` column:

- **Dry mil (Tt4 3100 R) fails at 17 cold conditions.** All have dTs of -20 R or
  colder at Mach 0.4 or below. Every one stops with an `AnalysisError`. All dry
  points below mil converge.
- **Wet fails at 17 cold conditions, at all four Tt7 levels (68 points).** The
  A8 law holds the wet gas generator at the dry-mil operating point.

No converged point sits on a balance bound or triggers `table_range`. Cold
high-subsonic points reach 229.1 lbm/s against the 350 lbm/s airflow limit, and
part-power BPR reaches 1.180 against the 4.0 limit.

## Change from v0.11.0 (`#106`)

Moving from `om-pycycle` 4.4.1's `AIR_JETA_TAB_SPEC` to `air_jeta_f404.npz`
([ADR-0018](adr/0018-finer-gas-table.md)) raised dry convergence from 772 to 775
(+4 gained, 1 lost) and wet convergence from 708 to 724 (+16 gained, 0 lost),
clearing every Mach 0.6 failure in both modes. On matched dry points, `BPR`
shifted -2.49% to -0.57%, `TSFC` -0.55% to +0.68%, `Fn` -0.60% to +1.76%, and
`W` -0.77% to +0.99%. On matched wet points, `BPR` shifted -2.31% to -0.49%,
`TSFC` -0.44% to +0.22%, `Fn` -0.83% to +1.30%, and `W` -0.68% to +0.89%. At
unchanged `MAX_Tt7 = 3584.20 R`, SLS max-AB `Fn` moved from 17,700 to
17,691.33 lbf (-8.68 lbf).

## Change from v0.10.0 (`#35`)

Dry gained one point (`2500 ft / −30 R / M 0.001 / 3100 R`) and lost none
(771 → 772); wet stayed at 708/792. On matched dry points, `TSFC` rose
0.25–3.15% (worst at `5000 ft / +50 R / M 0.001 / 2500 R`), `Wf_core` rose
0.23–3.29%, and `Fn` moved −0.02% to +0.17%. On wet, `MAX_Tt7` moved from
3607.68 to 3584.20 R (−23.48 R) to hold 17,700 lbf SLS max AB, raising static
max-AB `TSFC` from 1.4809 to 1.5873 (+7.18%).

## Change from the pre-#77 decks

The previous decks had 643 dry and 663 wet points converged. The `#91` decks
added 173 and lost none ([#91](https://github.com/Jhawk414/F404/issues/91)). Of
those, 172 solved at or beyond the old BPR (1.0) or airflow (200 lbm/s) limits,
which [#77](https://github.com/Jhawk414/F404/issues/77) and PR #90 raised.
Points converged in both agreed within 1.1e-5 relative on Fn, TSFC, W and BPR.

## Change from the pre-#37 decks

Those decks were sized at Mach 0.01. Against them, dry points and wet points at the
same T7 had thrust, airflow and A8 0.40% lower. TSFC and BPR moved by under 0.01%.
The default wet grid also moved up 9.33 R, so its levels compared at 0.16–0.26%
lower thrust and 0.20–0.30% higher TSFC.
