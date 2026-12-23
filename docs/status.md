# Convergence status

Latest full-envelope sweep (OpenMDAO 3.45.2, `om-pycycle` 4.4.1): 792 points per
mode on the one sized engine, with DESIGN and OD at the same static Mach 0.001
([#37](https://github.com/Jhawk414/F404/issues/37)). Dry took 10 min
and wet 17 min, run in parallel on an Apple silicon Mac.

| Mode | Converged | Throttle sweep |
|---|---|---|
| Dry | 771 / 792 | Tt4 3100 → 2500 R |
| Wet | 708 / 792 | Tt7 3607.68 → 3007.68 R (Tt4 fixed at 3100 R MIL) |

Converged by Mach, out of 132 points per cell:

| MN | 0.001 | 0.2 | 0.4 | 0.6 | 0.8 | 0.95 |
|---|---|---|---|---|---|---|
| Dry | 123 | 124 | 129 | 131 | 132 | 132 |
| Wet | 96 | 100 | 120 | 128 | 132 | 132 |

At SLS standard day, static to M 0.95, dry mil Fn falls from 11,000 to 9,224 lbf.
Max AB Fn runs from 17,700 to 18,792 lbf, with a minimum of 16,899 lbf at M 0.4.

## Decks

[`deck/cycle_deck_dry.csv`](../deck/cycle_deck_dry.csv) and
[`deck/cycle_deck_wet.csv`](../deck/cycle_deck_wet.csv) hold one row per requested
point at full float64 precision. A failed row has blank outputs (`NaN` in `Deck`,
with `deck.to_dataframe()` if `f404[pandas]` is installed). The counts above are
grouped by `('mode', 'MN')` over `deck.converged()` (or `df.groupby(['mode', 'MN']).converged.sum()` in pandas). The columns
are `INPUT_COLUMNS` and `DECK_COLUMNS` (both in `sweep_utils.py`), then `failure`.

## Where the failures are

Tracked in [issue #3](https://github.com/Jhawk414/F404/issues/3) and readable from
the `failure` column:

- **Dry mil (Tt4 3100 R) fails at 21 cold conditions.** All have dTs of −20 R or
  colder at Mach 0.6 or below, mostly static or Mach 0.2. Every one stops with an
  `AnalysisError`. All dry points below mil converge.
- **Wet fails at the same 21 conditions, at all four Tt7 levels (84 points).** The
  A8 law holds the wet gas generator at the dry-mil operating point.

No converged point sits on a balance bound. Cold high-subsonic points reach 230.6
lbm/s against the 350 lbm/s airflow limit, and part-power BPR reaches 1.19 against
the 4.0 limit.

## Change from the pre-#77 decks

The previous decks had 643 dry and 663 wet points converged. The new ones add 173
and lose none ([#91](https://github.com/Jhawk414/F404/issues/91)). Of those, 172
solve at or beyond the old BPR (1.0) or airflow (200 lbm/s) limits, which
[#77](https://github.com/Jhawk414/F404/issues/77) and PR #90 raised. Points converged in both agree
within 1.1e-5 relative on Fn, TSFC, W and BPR.

## Change from the pre-#37 decks

Those decks were sized at Mach 0.01. Against them, dry points and wet points at the
same T7 have thrust, airflow and A8 0.40% lower. TSFC and BPR move by under 0.01%.
The default wet grid also moved up 9.33 R, so its levels compare at 0.16–0.26%
lower thrust and 0.20–0.30% higher TSFC.
