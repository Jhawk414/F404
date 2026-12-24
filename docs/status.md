# Convergence status

Latest full-envelope sweep (OpenMDAO 3.45.2, `om-pycycle` 4.4.1, combustion
efficiency per [ADR-0014](adr/0014-combustion-efficiency.md)): 792 points per
mode on the one sized engine, with DESIGN and OD at the same static Mach 0.001
([#37](https://github.com/Jhawk414/F404/issues/37)). Dry took 10.5 min and wet
17.7 min, run in parallel on an Apple silicon Mac.

| Mode | Converged | Throttle sweep |
|---|---|---|
| Dry | 772 / 792 | Tt4 3100 → 2500 R |
| Wet | 708 / 792 | Tt7 3584.20 → 2984.20 R (Tt4 fixed at 3100 R MIL) |

Converged by Mach, out of 132 points per cell:

| MN | 0.001 | 0.2 | 0.4 | 0.6 | 0.8 | 0.95 |
|---|---|---|---|---|---|---|
| Dry | 124 | 124 | 129 | 131 | 132 | 132 |
| Wet | 96 | 100 | 120 | 128 | 132 | 132 |

At SLS standard day, static to M 0.95, dry mil Fn falls from 11,000 to 9,222 lbf
(static TSFC 0.6244). Max AB Fn runs from 17,700 to 18,772 lbf, with a minimum
of 16,896 lbf at M 0.4 (static TSFC 1.5873). Across converged points,
`eta_burner` spans 0.9685–0.9973 dry (0.9929–0.9973 wet), `eta_ab` spans
0.8760–0.9285 wet (blank dry), max `FAR_ab` is 0.04198 (limit 0.06), and max
burned total FAR (`(Wf_core*eta_b + Wf_ab*eta_ab)/W`) is 0.05039 (against
0.05484 if all metered fuel entered the `AIR_JETA_TAB_SPEC` table).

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

- **Dry mil (Tt4 3100 R) fails at 20 cold conditions.** All have dTs of −20 R or
  colder at Mach 0.6 or below, mostly static or Mach 0.2. Every one stops with an
  `AnalysisError`. All dry points below mil converge.
- **Wet fails at 21 cold conditions, at all four Tt7 levels (84 points).** The
  A8 law holds the wet gas generator at the dry-mil operating point.

No converged point sits on a balance bound. Cold high-subsonic points reach 230.5
lbm/s against the 350 lbm/s airflow limit, and part-power BPR reaches 1.196 against
the 4.0 limit.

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
