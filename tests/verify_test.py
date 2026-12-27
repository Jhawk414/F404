"""Tests for the ``f404 verify`` install check."""
import json

import pytest

from conftest import needs_pycycle, needs_rust, openmdao_analysis_error
from f404 import cli, verify
from f404.problems import AnchorConvergenceError, DesignConvergenceError, InfeasibleDesignError


def perturbed(rel):
    """The reference values, with SLS max AB A8 moved by ``rel``."""
    measured = {pt: dict(v) for pt, v in verify.load_reference()['points'].items()}
    measured['SLS max AB']['A8'] *= 1 + rel
    return measured


@pytest.fixture
def perturbed_run(monkeypatch):
    monkeypatch.setattr(verify, 'measure', lambda **kwargs: perturbed(2e-6))


def test_compare_passes_the_reference_and_flags_only_the_perturbed_value():
    reference = verify.load_reference()
    assert all(c['ok'] for c in verify.compare(reference['points'], reference))

    failed = [c for c in verify.compare(perturbed(2e-6), reference) if not c['ok']]
    assert [(c['point'], c['quantity']) for c in failed] == [('SLS max AB', 'A8')]
    assert failed[0]['rel_diff'] == pytest.approx(2e-6)


def test_verify_names_the_failing_check_and_exits_1(perturbed_run, capsys):
    assert cli.main(['verify']) == 1

    out = capsys.readouterr().out
    assert 'gas_table' in out and 'numpy' in out
    assert 'FAIL: 1 of 21 checks outside relative tolerance 1e-06: SLS max AB A8' in out


def test_verify_json_reports_the_failure(perturbed_run, capsys):
    assert cli.main(['verify', '--json']) == 1

    result = json.loads(capsys.readouterr().out)
    assert result['passed'] is False and result['rel_tol'] == 1e-6
    assert {'python', 'gas_table', 'numpy', 'scipy'} <= set(result['versions'])
    assert [c['quantity'] for c in result['checks'] if not c['ok']] == ['A8']


@pytest.mark.parametrize('error, msg', [
    (openmdao_analysis_error, 'Newton failed'),
    (DesignConvergenceError('DESIGN failed'), 'DESIGN failed'),
    (AnchorConvergenceError('anchor failed'), 'anchor failed'),
    (InfeasibleDesignError('saturated'), 'saturated'),
])
def test_verify_exits_1_when_the_solve_does_not_converge(monkeypatch, capsys, error, msg):
    error = error() if callable(error) else error

    def diverge(**kwargs):
        raise error
    monkeypatch.setattr(verify, 'measure', diverge)

    assert cli.main(['verify']) == 1
    assert f'the solve did not converge: {msg}' in capsys.readouterr().err


@needs_rust
def test_verify_runs_on_rust_by_default_and_names_the_gas_table(capsys):
    assert cli.main(['verify', '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['passed'] is True
    assert {'cycle_solver', 'gas_table'} <= set(result['versions'])


@needs_pycycle
@pytest.mark.slow
def test_verify_passes_on_pycycle(capsys):
    assert cli.main(['verify', '--solver', 'pycycle']) == 0
    out = capsys.readouterr().out
    assert 'om-pycycle' in out and 'PASS: all 21 checks' in out
