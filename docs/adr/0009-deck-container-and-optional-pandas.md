# ADR-0009: Lightweight `Deck` container and optional `pandas` dependency

**Status:** Accepted
**Date:** 2026-12-19
**Deciders:** @Jhawk414
**Issues:** [#86](https://github.com/Jhawk414/F404/issues/86).
**Amends:** [ADR-0005](0005-public-python-api.md), [ADR-0006](0006-pla-definition.md).

## Context

`pyproject.toml` listed `pandas` as a required runtime dependency, yet only three modules imported it:

- `src/f404/sweep_utils.py` built a `DataFrame` from a list of row dicts.
- `src/f404/sweep_full_envelope.py` wrote that `DataFrame` to CSV, concatenated dry and wet results, and returned it from `sweep()` and `run_sweeps()`.
- `src/f404/compare_decks.py` read CSVs with `float_precision='round_trip'`, indexed rows by operating-point keys, and summarized column differences.

All solver modules, `f404 verify`, and the vendored `pycycle/` tree run without `pandas`. Three practical factors motivated removing `pandas` from required runtime dependencies before `v1.0`:

1. **Version churn across Python 3.9–3.13:** During the pre-implementation spike on this branch, pandas emitted `Pandas4Warning: The 'float_precision' argument is deprecated` and surfaced `StringDtype` incompatibilities with `np.issubdtype`.
2. **Pre-`v1.0` API window:** `#46` (`f404.studio`), `#48` (calibration), and `#78` (deck viewer) have not landed yet. Locking the `sweep()` return contract now prevents rewriting those modules later.
3. **Footprint and startup latency:** `pandas` plus `pytz`/`tzdata` add roughly 45 MiB to `.venv` and slow CLI startup for commands that never touch CSVs.

A spike script verified stdlib `csv` + Python `float()` / `repr(float)` against both committed decks (`deck/cycle_deck_dry.csv` and `deck/cycle_deck_wet.csv`, 792 rows × 61 columns, 45,936 floats each):

| Deck | Float64 bit mismatches | Byte-identical to committed CSV | Byte-identical to `pandas.to_csv` |
|---|---|---|---|
| `cycle_deck_dry.csv` | 0 | Yes | Yes |
| `cycle_deck_wet.csv` | 0 | Yes | Yes |

## Decision

1. **Replace `pandas.DataFrame` with a lightweight `Deck` container (Option A).**
   - Add `src/f404/deck.py` exposing `Deck` and export it from `f404.__init__`.
   - Back each column by an immutable typed sequence: a read-only `np.ndarray` (`float64` or `bool`) for numeric and boolean columns, or a `tuple` for string/object columns. Slices and `assign()` preserve immutability without aliasing parent arrays.
   - Provide `columns`, `len()`, `col in deck`, column access (`deck[col]`), row access (`deck[i]` returning a `dict`), slicing and boolean-mask indexing (`deck[slice]`, `deck[mask]`), `converged()`, `to_dicts()`, `iter(deck)`, `assign()`, `drop()`, `is_numeric()`, `Deck.from_rows(rows, columns, float_columns=...)`, `Deck.from_columns(columns_dict)`, `Deck.concat(decks)`, `to_csv(path)`, `Deck.read_csv(path)`, and lazy `to_dataframe()`.
   - `SweepRunner.run_sweep()` passes `float_columns=` so all-failed sweeps keep `float64` `NaN` arrays rather than falling back to `None` tuples.
   - `Deck.read_csv()` rejects ragged rows whose field count does not match the header width.
   - `sweep()` returns `Deck`; `run_sweeps()` returns `dict[str, Deck]`; `run_point()` continues to return a plain `dict`.
   - `compare_decks()` returns `(Deck, dict)` with the existing six summary columns (`column`, `kind`, `min`, `max`, `max_abs`, `worst`).

2. **Preserve exact IEEE-754 float64 CSV round-trips via stdlib `csv`.**
   - `Deck.to_csv()` writes UTF-8 CSV with `lineterminator='\n'`, Python `repr(float)` for finite floats, `True`/`False` for booleans, and empty string `''` for `None` or `NaN`.
   - `Deck.read_csv()` parses UTF-8 CSV with `csv.reader`, infers column types (`bool`, `float64`, `str`), and parses floats with Python's exact `float()`.

3. **Move `pandas` to an optional extra (`f404[pandas]`).**
   - Remove `pandas` from `[project].dependencies`.
   - Add `pandas = ["pandas"]` under `[project.optional-dependencies]`, and include it in `all = ["f404[test,pandas]"]`.
   - `deck.to_dataframe()` imports `pandas` on demand and raises an `ImportError` telling callers to install `f404[pandas]`.

4. **Keep legacy deck compatibility in `compare_decks.py`.**
   - Retain `_with_inputs()` snapping for pre-`#27` and pre-`#34` decks lacking `T4_cmd`, `T7_cmd`, or `mode` columns so existing tests and historical comparisons keep working.

## Options Considered

- **Option A — `Deck` + stdlib `csv`/`numpy` + optional `f404[pandas]` (chosen):** Removes `pandas` from core runtime requirements, keeps ergonomic column/row/filter operations for `#46`/`#48`/`#78`, gives notebook users a one-line `to_dataframe()` escape hatch, and preserves byte-identical float64 CSV output.
- **Option B — `list[dict]`:** Minimal code, but loses typed columnar arrays (`deck['Fn']` as `np.ndarray`) and convenient filtering/slicing for downstream study and calibration code.
- **Option C — Keep `pandas` required (status quo):** Avoids migration work, but retains the ~45 MiB dependency, startup cost, and ongoing pandas 2.x/3.x/4.x dtype churn.

## Consequences

- Callers expecting `df[df.converged]` from `sweep()` switch to `deck.converged()` (or `deck[deck['converged']]`), or call `deck.to_dataframe()` with `f404[pandas]` installed.
- `f404` installs and runs `verify`, `design`, `sweep`, and `compare` with zero `pandas` dependency.
- CI and development environments using `--extra all` still include `pandas` for `to_dataframe()` coverage.
