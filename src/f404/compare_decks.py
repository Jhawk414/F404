"""Column-by-column comparison of two cycle decks.

The yardstick for spikes and PR proof: run a sweep on two versions of the
model, then compare the decks. Rows are matched on what was asked of each
point, ``_KEY``, so failed points match too and convergence changes are
reported alongside the value changes.
"""
import numpy as np

from f404.deck import Deck

# A base value this close to zero is compared in absolute terms: a % change
# against a solved FAR_ab of ~1e-18 is meaningless. A column can have both
# kinds of point, and then gets one row of each.
NEAR_ZERO = 1e-9
_KEY = ['mode', 'alt', 'dTs', 'MN', 'T4_cmd', 'T7_cmd']
_PLA_KEY = ['alt', 'dTs', 'MN', 'PLA']
_SUMMARY_COLUMNS = ['column', 'kind', 'min', 'max', 'max_abs', 'worst']
# A solved T4/T7 from a deck without commands stands in for the other deck's
# command within this many degR.
_LEGACY_TOL_DEGR = 0.5
# Columns allowed to be blank (NaN) on converged rows when blank in both decks.
_NULLABLE_COLUMNS = frozenset({'eta_ab'})
# Point lists in the report; 'failed in both' is only counted.
POINT_LISTS = ['only in base', 'only in new', 'converged only in base',
               'converged only in new', 'failed in both']


def match_key(deck):
    """Columns that identify a row in ``deck``: PLA decks match on PLA so
    schedule recalibrations report T4_cmd/T7_cmd shifts as output changes;
    other decks match on their ``*_cmd`` columns (falling back to ``_KEY``
    for legacy pre-#27 decks)."""
    if 'PLA' in deck:
        return _PLA_KEY
    cmd_cols = [c for c in deck.columns if c.endswith('_cmd')]
    if cmd_cols:
        return ['mode', 'alt', 'dTs', 'MN', *cmd_cols]
    return _KEY


def read_deck(path):
    """Read a deck CSV with every float exactly as written.

    Python's ``float()`` parses the shortest round-trip IEEE-754 repr
    bit-identically, so distinct float64 values stay distinct.
    """
    return Deck.read_csv(path)


def _with_inputs(deck, other):
    """Give a deck written before #27 its input columns.

    Those decks hold converged rows only and no commands. Each solved T4/T7
    takes ``other``'s command within ``_LEGACY_TOL_DEGR`` (see ``_snap``), or
    is rounded to 1 R if ``other`` has no commands either. Decks from before
    PR #34 have no ``mode``; it is read off FAR_ab.
    """
    if 'T4_cmd' in deck or any(c.endswith('_cmd') for c in deck.columns):
        return deck
    out = deck
    if 'mode' not in out:
        far_ab = np.asarray(out['FAR_ab'], dtype=np.float64)
        mode = 'wet' if far_ab.size and np.nanmax(far_ab) > 1e-6 else 'dry'
        out = out.assign(mode=mode)
    t4 = np.asarray(out['T4'], dtype=np.float64)
    t7 = np.asarray(out['T7'], dtype=np.float64)
    is_wet = np.array([m == 'wet' for m in out['mode']], dtype=bool)
    out = out.assign(
        converged=np.ones(len(out), dtype=bool),
        T4_cmd=t4.copy(),
        T7_cmd=np.where(is_wet, t7, 0.0),
    )
    for col in ('T4_cmd', 'T7_cmd'):
        vals = np.asarray(out[col], dtype=np.float64)
        if col in other:
            snapped = _snap(vals, np.unique(np.asarray(other[col], dtype=np.float64)))
        else:
            snapped = np.round(vals)
        out = out.assign(**{col: snapped})
    return out


def _snap(solved, commands):
    """Replace each solved temperature with the command within tolerance of it.

    A value with no command that close is left as is, and so matches nothing.
    Two commands that close to one value would make the pairing a guess.
    """
    near = np.abs(solved[:, None] - commands[None, :]) <= _LEGACY_TOL_DEGR
    if (near.sum(axis=1) > 1).any():
        raise ValueError(f"commands closer together than {_LEGACY_TOL_DEGR} R can't "
                         f"be matched by a deck without commands' solved T4/T7")
    return np.where(near.any(axis=1), commands[near.argmax(axis=1)], solved)


def _norm_key(col, val):
    if col == 'mode':
        return str(val)
    if col == 'PLA':
        return float(val)
    return round(float(val), 6)


def _keyed(deck, label, other, key=_KEY):
    """Map normalized ``key`` tuples to row indices, sorted by key.

    Numeric key columns other than ``PLA`` match at ``1e-6`` so fractional
    grids stay distinct; ``PLA`` matches at full float64 precision so closely
    spaced angles near schedule boundaries stay distinct. ``other`` is the
    deck it is compared with, for ``_with_inputs``. Two rows on one key is an
    error, not a silent pairing.
    """
    out = _with_inputs(deck, other)
    index = {}
    duplicates = set()
    key_cols = [out[c] for c in key]
    for i in range(len(out)):
        k = tuple(_norm_key(c, col[i]) for c, col in zip(key, key_cols))
        if k in index:
            duplicates.add(_point(k))
        else:
            index[k] = i
    if duplicates:
        raise ValueError(f"{label} deck has more than one row at {tuple(key)} {sorted(duplicates)}")
    return out, dict(sorted(index.items()))


def _summary(column, kind, diff, keys):
    i = int(np.argmax(np.abs(diff)))
    return {'column': column, 'kind': kind, 'min': float(diff.min()),
            'max': float(diff.max()), 'max_abs': float(abs(diff[i])),
            'worst': _point(keys[i])}


def _point(key):
    """A key as plain values: ints where integral, for readable output."""
    return tuple(v if isinstance(v, str) else int(v) if float(v).is_integer()
                 else float(v) for v in key)


def compare_decks(base, new, columns=None):
    """Compare ``new`` against ``base``.

    Parameters
    ----------
    base, new : Deck
        Decks as returned by ``sweep()`` or read from CSV.
    columns : iterable of str, optional
        Compare only these columns, each of which must be numeric in both
        decks. By default every shared numeric output column is compared, so
        decks with older, narrower schemas still compare.

    Raises
    ------
    ValueError
        If a requested column is an input or missing from either deck, a deck has two
        rows on one ``_KEY``, or a deck without commands can't be matched
        unambiguously.

    Returns
    -------
    (Deck, dict)
        One row per compared column and kind, over the points converged in
        both decks: ``kind`` is '%' over points with a non-zero base and
        'abs' over points whose base is ~0. Then ``min``, ``max``,
        ``max_abs`` and ``worst`` (the key of ``max_abs``), in base column
        order. A column with blank or non-finite values also gets an
        'invalid' row: ``max_abs`` is the number of such points and ``worst``
        the first. Then the keys of each of ``POINT_LISTS``.
    """
    base_has_pla, new_has_pla = 'PLA' in base, 'PLA' in new
    if base_has_pla != new_has_pla:
        raise ValueError("cannot compare a PLA deck with a throttle deck")
    key = match_key(base)

    if columns is not None:
        columns = list(columns)
        inputs = [c for c in columns if c in key + ['mode', 'converged', 'failure', 'off_table']]
        if inputs:
            raise ValueError(f"{inputs} are matched on or summarized, not compared; "
                             f"pass output columns")
        for label, d in (('BASE', base), ('NEW', new)):
            missing = [c for c in columns if c not in d or not d.is_numeric(c)]
            if missing:
                raise ValueError(f"{label} deck has no numeric column {missing}")

    b, b_idx = _keyed(base, 'BASE', new, key)
    n, n_idx = _keyed(new, 'NEW', base, key)
    b_keys = set(b_idx)
    n_keys = set(n_idx)
    common = sorted(b_keys & n_keys)

    b_conv = np.asarray(b['converged'], dtype=bool)
    n_conv = np.asarray(n['converged'], dtype=bool)
    b_ok = np.array([b_conv[b_idx[k]] for k in common], dtype=bool)
    n_ok = np.array([n_conv[n_idx[k]] for k in common], dtype=bool)

    groups = [
        sorted(b_keys - n_keys),
        sorted(n_keys - b_keys),
        [k for k, ok_b, ok_n in zip(common, b_ok, n_ok) if ok_b and not ok_n],
        [k for k, ok_b, ok_n in zip(common, b_ok, n_ok) if not ok_b and ok_n],
        [k for k, ok_b, ok_n in zip(common, b_ok, n_ok) if not ok_b and not ok_n],
    ]
    points = {name: [_point(k) for k in keys] for name, keys in zip(POINT_LISTS, groups)}

    both_keys = [k for k, ok_b, ok_n in zip(common, b_ok, n_ok) if ok_b and ok_n]
    b_rows = np.array([b_idx[k] for k in both_keys], dtype=int)
    n_rows = np.array([n_idx[k] for k in both_keys], dtype=int)

    rows = []
    for col in b.columns:
        if columns is not None:
            if col not in columns:
                continue
        elif (col not in n or col in key or col in ('converged', 'failure', 'off_table', 'PLA')
              or not b.is_numeric(col)):
            continue
        if not both_keys:
            continue
        bv = np.asarray(b[col], dtype=np.float64)[b_rows]
        nv = np.asarray(n[col], dtype=np.float64)[n_rows]
        # Points whose base is ~0 get their own absolute row, so a column that
        # is 0 at some points (dry ab_dPqP) never hides a change there.
        # Matching blanks are valid only for nullable columns (dry eta_ab);
        # non-nullable blanks or non-finite values are always reported.
        both_nan = np.isnan(bv) & np.isnan(nv)
        finite = np.isfinite(bv) & np.isfinite(nv)
        valid = (finite | both_nan) if col in _NULLABLE_COLUMNS else finite
        near_zero = np.abs(bv) < NEAR_ZERO
        with np.errstate(divide='ignore', invalid='ignore'):
            pct = 100. * (nv - bv) / bv
        for kind, mask, diff in (('%', finite & ~near_zero, pct),
                                 ('abs', finite & near_zero, nv - bv)):
            if mask.any():
                sub_keys = [k for k, m in zip(both_keys, mask) if m]
                rows.append(_summary(col, kind, diff[mask], sub_keys))
        if not valid.all():
            first_bad = next(k for k, ok in zip(both_keys, valid) if not ok)
            rows.append({'column': col, 'kind': 'invalid', 'min': np.nan,
                         'max': np.nan, 'max_abs': float((~valid).sum()),
                         'worst': _point(first_bad)})
    return Deck.from_rows(rows, columns=_SUMMARY_COLUMNS), points


def format_report(table, points, n_base, n_new, changed_only=False, key=_KEY):
    """Render a comparison as a markdown report."""
    key_str = ', '.join(key)
    n_matched = n_base - len(points['only in base'])
    n_both = n_matched - sum(len(points[k]) for k in POINT_LISTS[2:])
    lines = [f'base {n_base} rows, new {n_new} rows, matched {n_matched}, '
             f'converged in both {n_both}']
    for name in POINT_LISTS[:-1]:
        if points[name]:
            lines.append(f'{name} ({key_str}): {points[name]}')
    if points['failed in both']:
        lines.append(f"failed in both: {len(points['failed in both'])}")
    if changed_only:
        table = table[np.asarray(table['max_abs'], dtype=np.float64) > 0]
    lines += ['', f'| column | min | max | max abs | worst ({key_str}) |',
              '|---|---|---|---|---|']
    for r in table:
        if r['kind'] == 'invalid':
            lines.append(f"| {r['column']} (invalid) | non-finite | in | "
                         f"{int(r['max_abs'])} points | first {r['worst']} |")
            continue
        unit = ' %' if r['kind'] == '%' else ' (abs)'
        lines.append(f"| {r['column']}{unit} | {r['min']:+.3g} | {r['max']:+.3g} | "
                     f"{r['max_abs']:.3g} | {r['worst']} |")
    return '\n'.join(lines)
