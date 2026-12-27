"""Tests for the console result formatter.

Nothing depends on these tables numerically, but they are how a run gets
eyeballed, and they hardcode a list of station and component names. Rename a
station in engine_model.py and the physics stays correct while every
interactive run ends in a KeyError — with no test to catch it, because
everything else reads the model programmatically.
"""
import io

import pytest

pytest.importorskip('pycycle', reason='requires f404[pycycle]')

import openmdao.api as om

from f404.mp_cycle import MPMixedFlowTurbofan
from f404.printer import page_viewer, print_perf

# One table per component family. A missing section means a name in
# printer.py no longer matches the model.
TABLE_HEADINGS = ('FLOW STATION', 'COMPRESSOR', 'BURNER', 'TURBINE',
                  'MIXER', 'NOZZLE', 'SHAFT', 'BLEED')


@pytest.fixture(scope='module')
def unsolved():
    """The model after setup, with no solve: the printer only needs names to
    resolve, and the values these tests check for are labels, not numbers."""
    prob = om.Problem(reports=False)
    prob.model = MPMixedFlowTurbofan()
    prob.setup()
    prob.final_setup()
    return prob


def rendered(render, *args, **kwargs):
    out = io.StringIO()
    render(*args, file=out, **kwargs)
    return out.getvalue()


def test_page_viewer_renders_every_table_for_the_design_duct(unsolved):
    prob = unsolved

    out = rendered(page_viewer, prob, 'DESIGN', afterburn=False)

    assert 'DESIGN' in out
    for heading in TABLE_HEADINGS:
        assert heading in out.upper(), f"{heading} table missing"


def test_page_viewer_renders_every_table_for_the_od_combustor(unsolved):
    # DESIGN's afterburner is a Duct and OD's is a Combustor, and the
    # printer asks both configurations for a burner table.
    prob = unsolved

    out = rendered(page_viewer, prob, 'OD')

    for heading in TABLE_HEADINGS:
        assert heading in out.upper(), f"{heading} table missing"


def test_print_perf_reports_the_headline_numbers(unsolved):
    prob = unsolved

    out = rendered(print_perf, prob, 'DESIGN')

    for label in ('Altd', 'Mach', 'Fnet', 'SFC', 'BPR', 'OPR'):
        assert label in out
