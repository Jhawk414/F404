"""Shared fixtures for the F404 test suite.

The solved-problem fixtures are session-scoped: building and converging the
DESIGN and OD points takes a few seconds, and most tests only read from
the result. Tests that mutate solver state (setting new flight conditions and
re-solving) build their own problem rather than taking these.
Warning suppression lives in pyproject.toml's filterwarnings, not here:
pytest re-applies its own configuration around each test, so module-level
warnings.filterwarnings() calls in a conftest are overridden and silently do
nothing.
"""
from importlib import resources
from importlib.util import find_spec
import os
import shutil
import tempfile
from types import SimpleNamespace

import numpy as np
import pytest

from f404.config import DesignInputs
from f404.problems import _apply_design_inputs, _apply_od_inputs, design


def has_rust():
    """Whether this install has the compiled ``f404._solver`` (its tables always ship)."""
    try:
        import f404._solver  # noqa: F401
    except ImportError:
        return False
    return True


needs_rust = pytest.mark.skipif(not has_rust(), reason='requires the compiled f404._solver')
HAS_PYCYCLE = bool(find_spec('openmdao') and find_spec('pycycle'))
needs_pycycle = pytest.mark.skipif(not HAS_PYCYCLE, reason='requires f404[pycycle]')


def openmdao_analysis_error():
    """An OpenMDAO convergence error; skips the test without ``f404[pycycle]``."""
    return pytest.importorskip('openmdao.api').AnalysisError('Newton failed')


def pytest_configure(config):
    """Send OpenMDAO's ``<script>_out/`` folders to a temp dir, not the cwd.

    Tests that call ``om.Problem()`` directly bypass design()'s
    ``reports=False``. An explicit OPENMDAO_WORKDIR is respected. Under
    xdist each worker gets its own subdirectory: OpenMDAO numbers problems per
    process and clears an existing report directory at setup, so workers
    sharing one would delete each other's output.
    """
    workdir = os.environ.get('OPENMDAO_WORKDIR') or tempfile.mkdtemp(prefix='f404_om_')
    worker = os.environ.get('PYTEST_XDIST_WORKER')  # 'gw0', 'gw1', ...; unset otherwise
    if worker:
        workdir = os.path.join(workdir, worker)
        os.makedirs(workdir, exist_ok=True)
    os.environ['OPENMDAO_WORKDIR'] = workdir
    if HAS_PYCYCLE:   # in pyproject.toml, pytest would fail to import it without f404[pycycle]
        config.addinivalue_line('filterwarnings', 'ignore::openmdao.utils.om_warnings.SolverWarning')


def pytest_collection_modifyitems(items):
    """Collect `slow` tests first so xdist starts them before the fast ones.

    With the slow solves queued last, one worker can pick up a 2-minute sweep
    test at the end of the run while the others sit idle. Python's sort is
    stable, so order within each group is unchanged.
    """
    items.sort(key=lambda item: item.get_closest_marker('slow') is None)


@pytest.fixture(autouse=not has_rust())
def cli_without_rust(monkeypatch):
    """Let the CLI start in a checkout with no compiled solver, for tests that replace the solve."""
    monkeypatch.setattr('f404.cli.get_backend', lambda solver, **tables: SimpleNamespace(
        name=solver, versions=lambda: {'gas_table': 'none'}, **tables))


@pytest.fixture(scope='session')
def problem():
    """Converged pyCycle problem, OD at SLS max AB. Read-only."""
    pytest.importorskip('pycycle')
    prob = design(solver='pycycle').prob
    return prob, prob.model


@pytest.fixture(scope='session')
def engine():
    """A default pyCycle Engine for OD calls; each restores its anchor, so share it."""
    pytest.importorskip('pycycle')
    return design(solver='pycycle')


@pytest.fixture(scope='session')
def rust_engine():
    """A default Engine on the Rust backend."""
    return design(solver='rust')


@pytest.fixture(scope='session')
def rust_tables(tmp_path_factory):
    """A ``data_dir`` holding the packaged tables, with the gas table as a ``.gtgas`` file."""
    from f404 import gas_table as gt
    from f404._solver import write_gtgas

    out = tmp_path_factory.mktemp('rust_tables')
    for name in ('atm_us1976.json', 'f404_maps.json'):
        shutil.copy(resources.files('f404').joinpath(name), out)
    table = gt.load_f404_gas_table()
    write_gtgas(
        out / 'air_jeta_f404.gtgas', far=table['FAR'], p=table['P'], t=table['T'],
        values=np.stack([table[k] for k in gt.F404_GAS_TABLE_PROPS], axis=-1),
        properties=gt.F404_GAS_TABLE_PROPS, units=gt.F404_GAS_TABLE_UNITS,
        source_library='test', source_version='0', source_sha256='0',
        far_extrap_limit=gt.F404_GAS_TABLE_FAR_EXTRAP_LIMIT,
    )
    return out


@pytest.fixture(params=[pytest.param('pycycle', marks=needs_pycycle), pytest.param('rust', marks=needs_rust)])
def solver_args(request):
    """Solver keyword arguments: the test runs on each available backend."""
    return {'solver': request.param}


@pytest.fixture
def solver_engine(request, solver_args):
    """The shared default Engine of the backend in ``solver_args``."""
    return request.getfixturevalue('rust_engine' if solver_args['solver'] == 'rust' else 'engine')


@pytest.fixture(scope='session')
def dry_mil():
    """The default engine with OD solved dry, at SLS mil. Read-only.

    Solves DESIGN + OD dry mil in a single run_model() pass instead of running
    design()'s wet max-AB step and re-solving dry. This mirrors the dry-mil
    first half of ``f404.problems._solve()``.
    """
    om = pytest.importorskip('openmdao.api')
    pytest.importorskip('pycycle')
    from f404.mp_cycle import MPMixedFlowTurbofan

    inputs = DesignInputs()
    prob = om.Problem(reports=False)
    prob.model = mp = MPMixedFlowTurbofan()
    prob.setup()
    _apply_design_inputs(prob, inputs)
    _apply_od_inputs(prob, mp.od_pt, inputs)
    prob.set_val(f'{mp.od_pt}.aug_ctrl.Tt7_cmd', 0., units='degR')
    prob.set_solver_print(level=-1)
    prob.run_model()
    return prob, mp
