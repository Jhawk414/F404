"""Tests for the lightweight Deck container (ADR-0009, #86)."""
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from f404 import Deck

DECK_DIR = Path(__file__).resolve().parents[1] / 'deck'


def _sample_deck():
    return Deck.from_rows(
        [
            {'mode': 'dry', 'converged': True, 'alt': 0.0, 'Fn': 11000.0, 'failure': None},
            {'mode': 'dry', 'converged': False, 'alt': 2500.0, 'Fn': float('nan'), 'failure': 'target'},
            {'mode': 'wet', 'converged': True, 'alt': 5000.0, 'Fn': 17700.0, 'failure': None},
        ],
        columns=['mode', 'converged', 'alt', 'Fn', 'failure'],
    )


def test_deck_indexing_filtering_and_concat():
    deck = _sample_deck()

    assert len(deck) == 3
    assert deck.columns == ('mode', 'converged', 'alt', 'Fn', 'failure')
    assert 'Fn' in deck and 'missing' not in deck
    assert isinstance(deck['Fn'], np.ndarray) and deck['Fn'].dtype == np.float64
    assert isinstance(deck['converged'], np.ndarray) and deck['converged'].dtype == bool
    assert deck[0] == {'mode': 'dry', 'converged': True, 'alt': 0.0, 'Fn': 11000.0, 'failure': None}
    assert deck[-1]['mode'] == 'wet'

    ok = deck.converged()
    assert len(ok) == 2
    assert list(ok['mode']) == ['dry', 'wet']

    sliced = deck[1:]
    assert len(sliced) == 2
    assert sliced[0]['failure'] == 'target'

    merged = Deck.concat([deck[:1], deck[2:]])
    assert merged.to_dicts() == ok.to_dicts()

    with pytest.raises(ValueError, match='different columns'):
        Deck.concat([deck, deck.drop('failure')])


def test_deck_assign_and_drop_return_new_decks():
    deck = _sample_deck()
    updated = deck.assign(Fn=deck['Fn'] * 2.0, tag='test')
    assert 'tag' not in deck
    assert list(updated['tag']) == ['test', 'test', 'test']
    assert updated['Fn'][0] == 22000.0

    dropped = updated.drop('tag')
    assert 'tag' not in dropped
    assert dropped.columns == deck.columns


@pytest.mark.parametrize('filename', ['cycle_deck_dry.csv', 'cycle_deck_wet.csv'])
def test_deck_csv_round_trip_is_byte_identical_on_committed_decks(tmp_path, filename):
    src = DECK_DIR / filename
    raw = src.read_text(encoding='utf-8')

    deck = Deck.read_csv(src)
    out = tmp_path / filename
    deck.to_csv(out)

    assert out.read_text(encoding='utf-8') == raw


def test_to_dataframe_converts_when_pandas_is_installed():
    pd = pytest.importorskip('pandas')
    deck = _sample_deck()
    df = deck.to_dataframe()
    assert isinstance(df, pd.DataFrame)
    assert list(df.columns) == list(deck.columns)
    assert len(df) == 3
    assert df['Fn'].iloc[0] == 11000.0


def test_to_dataframe_raises_clear_error_without_pandas(monkeypatch):
    monkeypatch.setitem(sys.modules, 'pandas', None)
    deck = _sample_deck()
    with pytest.raises(ImportError, match=r'f404\[pandas\]'):
        deck.to_dataframe()


def test_all_failed_rows_preserve_float64_columns():
    deck = Deck.from_rows(
        [
            {'mode': 'dry', 'converged': False, 'Fn': None, 'W': None, 'failure': 'AnalysisError'},
            {'mode': 'dry', 'converged': False, 'Fn': None, 'W': None, 'failure': 'target'},
        ],
        columns=['mode', 'converged', 'Fn', 'W', 'failure'],
        float_columns=('Fn', 'W'),
    )
    for col in ('Fn', 'W'):
        assert isinstance(deck[col], np.ndarray)
        assert deck[col].dtype == np.float64
        assert np.isnan(deck[col]).all()


def test_deck_columns_slices_and_assign_are_immutable():
    deck = _sample_deck()
    with pytest.raises(ValueError):
        deck['Fn'][0] = -9.0
    with pytest.raises(ValueError):
        deck[:1]['Fn'][0] = -9.0
    with pytest.raises(ValueError):
        deck.assign(tag='x')['Fn'][0] = -9.0
    assert deck['Fn'][0] == 11000.0
    assert isinstance(deck['mode'], tuple)


@pytest.mark.parametrize('body', [
    'a,b\n1,2,3\n',
    'a,b\n1\n',
])
def test_read_csv_rejects_ragged_rows(tmp_path, body):
    path = tmp_path / 'ragged.csv'
    path.write_text(body, encoding='utf-8')
    with pytest.raises(ValueError, match='expected 2'):
        Deck.read_csv(path)


def test_runtime_modules_import_without_pandas():
    subprocess.run(
        [
            sys.executable, '-c',
            "import sys; sys.modules['pandas'] = None; "
            "import f404, f404.cli, f404.compare_decks, "
            "f404.sweep_full_envelope, f404.sweep_utils",
        ],
        check=True,
        # Also passes in a checkout where f404 itself is not installed.
        env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')},
    )
