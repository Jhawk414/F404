"""Lightweight columnar container for cycle decks and comparison tables.

Replaces ``pandas.DataFrame`` in core ``f404`` runtime paths (ADR-0009, #86)
with stdlib ``csv`` and ``numpy`` arrays, keeping exact IEEE-754 float64 CSV
round-trips and an optional lazy ``to_dataframe()`` bridge via ``f404[pandas]``.
"""
import csv
import math
from pathlib import Path

import numpy as np


def _pack_column(values, *, force_float=False):
    """Store a column as a bool/float64 ndarray when uniform, else a tuple."""
    if force_float:
        return np.array(
            [math.nan if v is None else float(v) for v in values],
            dtype=np.float64,
        )
    if not values:
        return np.array([], dtype=np.float64)
    non_null = [v for v in values if v is not None]
    if not non_null:
        return tuple(values)
    if all(isinstance(v, (bool, np.bool_)) for v in values):
        return np.asarray(values, dtype=bool)
    if all(isinstance(v, (int, float, np.integer, np.floating))
           and not isinstance(v, (bool, np.bool_)) for v in non_null):
        return np.array(
            [math.nan if v is None else float(v) for v in values],
            dtype=np.float64,
        )
    return tuple(values)


def _parse_csv_column(raw):
    """Infer bool, float64, or string/None storage for a CSV column."""
    if not raw:
        return np.array([], dtype=np.float64)
    non_empty = [c for c in raw if c != '']
    if not non_empty:
        return tuple(None for _ in raw)
    if len(non_empty) == len(raw) and all(c in ('True', 'False') for c in raw):
        return np.array([c == 'True' for c in raw], dtype=bool)
    try:
        vals = [math.nan if c == '' else float(c) for c in raw]
    except ValueError:
        return tuple(None if c == '' else c for c in raw)
    return np.array(vals, dtype=np.float64)


def _format_csv_cell(value):
    """Format one cell for lossless float64 CSV output."""
    if value is None:
        return ''
    if isinstance(value, (bool, np.bool_)):
        return 'True' if value else 'False'
    if isinstance(value, (float, np.floating)):
        fval = float(value)
        return '' if math.isnan(fval) else repr(fval)
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    return str(value)


def _cell_value(col, idx):
    """Return a plain Python scalar or object from a column at ``idx``."""
    val = col[idx]
    if isinstance(val, np.bool_):
        return bool(val)
    if isinstance(val, np.floating):
        return float(val)
    if isinstance(val, np.integer):
        return int(val)
    return val


def _freeze_column(col):
    """Return an immutable column representation (read-only ndarray or tuple)."""
    if isinstance(col, np.ndarray):
        if col.flags.writeable:
            arr = np.array(col, copy=True)
            arr.setflags(write=False)
            return arr
        return col
    return tuple(col)


class Deck:
    """Immutable column-oriented table backing ``sweep()`` and ``compare_decks()``."""

    def __init__(self, columns, data):
        cols = tuple(columns)
        if not cols:
            self._columns = ()
            self._data = {}
            self._nrows = 0
            return
        lengths = {len(data[c]) for c in cols}
        if len(lengths) != 1:
            raise ValueError("all Deck columns must have the same length")
        self._columns = cols
        self._data = {c: _freeze_column(data[c]) for c in cols}
        self._nrows = next(iter(lengths))

    @property
    def columns(self):
        """Column names in order."""
        return self._columns

    def __len__(self):
        return self._nrows

    def __contains__(self, column):
        return column in self._data

    def __repr__(self):
        return f"Deck(rows={self._nrows}, columns={list(self._columns)})"

    def __iter__(self):
        for i in range(self._nrows):
            yield {c: _cell_value(self._data[c], i) for c in self._columns}

    def __getitem__(self, key):
        if isinstance(key, str):
            return self._data[key]
        if isinstance(key, (int, np.integer)):
            idx = int(key)
            if idx < 0:
                idx += self._nrows
            if not (0 <= idx < self._nrows):
                raise IndexError(f"row index {key} out of range for Deck of length {self._nrows}")
            return {c: _cell_value(self._data[c], idx) for c in self._columns}
        if isinstance(key, slice):
            return Deck(
                self._columns,
                {c: self._data[c][key] for c in self._columns},
            )
        if isinstance(key, (np.ndarray, list, tuple)):
            arr = np.asarray(key)
            if arr.dtype == bool:
                if len(arr) != self._nrows:
                    raise ValueError(
                        f"boolean mask length ({len(arr)}) does not match Deck length ({self._nrows})"
                    )
                indices = np.flatnonzero(arr)
                return self._take(indices)
            if np.issubdtype(arr.dtype, np.integer):
                return self._take(arr)
        raise TypeError(f"unsupported Deck index type: {type(key).__name__}")

    def _take(self, indices):
        data = {}
        for c in self._columns:
            col = self._data[c]
            data[c] = col[indices] if isinstance(col, np.ndarray) else tuple(col[int(i)] for i in indices)
        return Deck(self._columns, data)

    def converged(self):
        """Return a Deck containing only rows where ``converged`` is True."""
        return self[np.asarray(self._data['converged'], dtype=bool)]

    def to_dicts(self):
        """Return rows as a list of plain Python dicts."""
        return list(self)

    def assign(self, **updates):
        """Return a new Deck with columns replaced or appended."""
        cols = list(self._columns)
        data = dict(self._data)
        for name, val in updates.items():
            if np.isscalar(val) or val is None:
                packed = _pack_column([val] * self._nrows)
            else:
                packed = val if isinstance(val, np.ndarray) else _pack_column(list(val))
                if len(packed) != self._nrows:
                    raise ValueError(
                        f"column {name!r} length ({len(packed)}) does not match Deck length ({self._nrows})"
                    )
            if name not in data:
                cols.append(name)
            data[name] = packed
        return Deck(cols, data)

    def drop(self, columns):
        """Return a new Deck without the named columns."""
        remove = {columns} if isinstance(columns, str) else set(columns)
        cols = [c for c in self._columns if c not in remove]
        return Deck(cols, {c: self._data[c] for c in cols})

    def is_numeric(self, column):
        """True if ``column`` holds numeric (non-boolean) values."""
        col = self._data[column]
        return isinstance(col, np.ndarray) and np.issubdtype(col.dtype, np.number)

    @classmethod
    def from_rows(cls, rows, columns=None, *, float_columns=()):
        """Build a Deck from an iterable of row dicts.

        Columns listed in ``float_columns`` are always packed as ``float64``
        arrays (with ``None`` stored as ``NaN``), even when every row is blank.
        """
        rows = list(rows)
        if columns is None:
            cols = list(dict.fromkeys(k for r in rows for k in r))
        else:
            cols = list(columns)
        float_cols = frozenset(float_columns)
        data = {
            c: _pack_column([r.get(c) for r in rows], force_float=(c in float_cols))
            for c in cols
        }
        return cls(cols, data)

    @classmethod
    def from_columns(cls, columns_dict):
        """Build a Deck from a mapping of column name to sequence."""
        data = {
            c: (v.copy() if isinstance(v, np.ndarray) else _pack_column(list(v)))
            for c, v in columns_dict.items()
        }
        return cls(list(columns_dict.keys()), data)

    @classmethod
    def concat(cls, decks):
        """Concatenate Decks row-wise, preserving column order."""
        decks = list(decks)
        if not decks:
            return cls((), {})
        cols = list(decks[0].columns)
        for d in decks[1:]:
            if list(d.columns) != cols:
                raise ValueError("cannot concatenate Decks with different columns")
        data = {}
        for c in cols:
            parts = [d._data[c] for d in decks]
            if all(isinstance(p, np.ndarray) for p in parts):
                data[c] = np.concatenate(parts)
            else:
                merged = []
                for p in parts:
                    merged.extend(p.tolist() if isinstance(p, np.ndarray) else p)
                data[c] = _pack_column(merged)
        return cls(cols, data)

    def to_csv(self, path):
        """Write this Deck to UTF-8 CSV at full IEEE-754 float64 precision."""
        path = Path(path)
        with path.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream, lineterminator='\n')
            writer.writerow(self._columns)
            for i in range(self._nrows):
                writer.writerow([_format_csv_cell(self._data[c][i]) for c in self._columns])

    @classmethod
    def read_csv(cls, path):
        """Read a CSV file into a Deck with exact float64 parsing."""
        path = Path(path)
        with path.open('r', encoding='utf-8', newline='') as stream:
            reader = csv.reader(stream)
            header = next(reader, None)
            if header is None:
                return cls((), {})
            rows = list(reader)
        width = len(header)
        for idx, row in enumerate(rows, start=2):
            if len(row) != width:
                raise ValueError(
                    f"CSV row {idx} has {len(row)} fields, expected {width}"
                )
        data = {
            col: _parse_csv_column([row[j] for row in rows])
            for j, col in enumerate(header)
        }
        return cls(header, data)

    def to_dataframe(self):
        """Convert this Deck to a ``pandas.DataFrame`` (requires ``f404[pandas]``)."""
        try:
            import pandas as pd
        except ImportError as exc:
            raise ImportError(
                "pandas is an optional dependency; install it with "
                '`pip install "f404[pandas]"` or `uv sync --extra pandas`.'
            ) from exc
        return pd.DataFrame(
            {c: (self._data[c].copy() if isinstance(self._data[c], np.ndarray) else list(self._data[c]))
             for c in self._columns},
            columns=list(self._columns),
        )
