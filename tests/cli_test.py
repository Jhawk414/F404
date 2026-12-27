"""Tests for the command-line interface.

The range flags are the contract: a malformed one must stop the run before a
model is built, because the alternative is a deck that quietly covers a
different envelope than the one requested.
"""
import importlib
import importlib.metadata
from pathlib import Path
from types import SimpleNamespace

from f404.deck import Deck
import pytest
import yaml

import f404
from conftest import needs_pycycle, needs_rust, openmdao_analysis_error
from f404 import cli, sweep_full_envelope as sfe
from f404.problems import (
    AnchorConvergenceError, DesignConvergenceError, Engine, InfeasibleDesignError,
    MaxTt7TooLowError, OffTableError,
)
from f404.config import (
    RangeError,
    alt_axis,
    dts_axis,
    expand_range,
    mach_axis,
    parse_range,
    throttle_axis,
)
from f404.sweep_full_envelope import (
    DEFAULT_ALTS,
    DEFAULT_DRY_POWERS,
    DEFAULT_DTS,
    DEFAULT_MACHS,
    DEFAULT_WET_POWERS,
)


# ── parse_range ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize('text', [
    '0,10000,1000',
    '[0,10000,1000]',
    ' 0 , 10000 , 1000 ',
    '[ 0, 10000, 1000 ]',
    '0.0,1e4,1e3',
])
def test_bare_bracketed_and_spaced_forms_parse_identically(text):
    assert parse_range(text) == (0.0, 10000.0, 1000.0)


@pytest.mark.parametrize('text, fragment', [
    ('0,10000', 'exactly 3 values'),
    ('', 'must all be numbers'),
    ('ten', 'must all be numbers'),
    ('inf', 'finite'),
    ('5,', 'exactly 3 values'),
    ('0,10000,1000,5', 'exactly 3 values'),
    ('[0,10000]', 'exactly 3 values'),
    ('0,,1000', 'must all be numbers'),
    ('0,ten,1000', 'must all be numbers'),
    ('nan,10,1', 'finite'),
    ('0,inf,1', 'finite'),
    ('0,10,0', 'step must be positive'),
    ('0,0,0', 'pass a single value, e.g. 0'),
    ('0,10,-1', 'step must be positive'),
    ('10,0,1', 'must not exceed max'),
    ('0,1000,300', 'does not divide'),
])
def test_malformed_ranges_raise_with_a_message_naming_the_problem(text, fragment):
    with pytest.raises(RangeError, match=fragment):
        parse_range(text)


def test_error_message_quotes_the_offending_input():
    with pytest.raises(RangeError, match=r"'0,10000'"):
        parse_range('0,10000')


def test_a_step_in_the_wrong_position_is_rejected_not_reinterpreted():
    # The issue's open question: 0,1000,10000 could mean min,step,max. The
    # order is fixed, so this reads as min=0 max=1000 step=10000 and the step
    # that overshoots max is an error rather than a guess.
    with pytest.raises(RangeError):
        parse_range('0,1000,10000')


def test_range_error_is_a_value_error():
    assert issubclass(RangeError, ValueError)


# ── expand_range ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize('text', ['0', '[0]', ' 0 ', '0.0'])
def test_a_single_value_is_a_constant_axis(text):
    assert expand_range(*parse_range(text)) == [0.]


def test_the_constant_axis_hint_is_in_the_wrong_arity_message():
    with pytest.raises(RangeError, match='single value'):
        parse_range('0,10000')


def test_single_values_work_on_every_axis_builder():
    assert alt_axis('2500') == [2500.]
    assert dts_axis('-20') == [-20.]
    assert throttle_axis('3100') == [3100.]
    assert mach_axis('0.8') == [0.8]


def test_expand_range_includes_both_endpoints():
    assert expand_range(0., 5000., 2500.) == [0., 2500., 5000.]


def test_a_single_point_range_is_allowed():
    assert expand_range(1000., 1000., 500.) == [1000.]


def test_expand_range_has_no_floating_point_drift():
    assert expand_range(0.2, 0.5, 0.1) == [0.2, 0.3, 0.4, 0.5]


def test_fractional_steps_that_divide_evenly_are_accepted():
    assert parse_range('0.2,0.9,0.1') == (0.2, 0.9, 0.1)


# ── axes reproduce the defaults ───────────────────────────────────────────────

def test_alt_axis_reproduces_the_default_altitudes():
    assert alt_axis('0,5000,2500') == [float(a) for a in DEFAULT_ALTS]


def test_dts_axis_reproduces_the_default_order():
    # Hot-first with the cold side after, anchored at 0 — not ascending.
    assert dts_axis('-50,50,10') == DEFAULT_DTS


def test_throttle_axis_reproduces_both_default_power_lists():
    assert throttle_axis('2500,3100,200') == DEFAULT_DRY_POWERS
    assert throttle_axis('2984.20,3584.20,200') == pytest.approx(DEFAULT_WET_POWERS)


def test_dts_axis_without_a_cold_side_is_plain_ascending():
    assert dts_axis('0,30,10') == [0., 10., 20., 30.]


def test_dts_axis_of_cold_only_range_walks_away_from_zero():
    assert dts_axis('-30,-10,10') == [-10., -20., -30.]


def test_mach_axis_is_ascending_from_static():
    assert mach_axis('0,0.9,0.3') == [0., 0.3, 0.6, 0.9]


@pytest.mark.parametrize('text', ['-0.2,0.4,0.2', '0.5,1.5,0.5', '1'])
def test_mach_axis_rejects_negative_and_supersonic_mach(text):
    with pytest.raises(RangeError, match="below 1"):
        mach_axis(text)


def test_throttle_axis_rejects_non_positive_temperatures():
    with pytest.raises(RangeError, match="positive degR"):
        throttle_axis('0,100,50')


# ── command line ──────────────────────────────────────────────────────────────
# Handlers are exercised with run_sweeps stubbed out, so these check what the
# CLI asks the driver to do without building a model.

@pytest.fixture
def recorded(monkeypatch, tmp_path):
    """Capture the arguments `f404 sweep` hands to run_sweeps."""
    monkeypatch.chdir(tmp_path)
    calls = []
    monkeypatch.setattr(sfe, 'run_sweeps', lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(sfe, 'configure_runtime', lambda: None)
    return calls


def test_sweep_with_no_flags_uses_the_default_grid(recorded):
    assert cli.main(['sweep']) == 0

    (mode,), kw = recorded[0]
    assert mode == 'both'
    assert list(kw['alts']) == list(DEFAULT_ALTS)
    assert kw['dTs_vals'] == DEFAULT_DTS
    assert kw['dry_powers'] == DEFAULT_DRY_POWERS
    assert kw['wet_powers'] == DEFAULT_WET_POWERS
    assert kw['machs'] == DEFAULT_MACHS
    assert kw['out_dir'].as_posix() == '.'


def test_sweep_flags_override_only_what_they_name(recorded):
    cli.main(['sweep', '--mode', 'dry', '--alt', '[0,2000,1000]',
              '--throttle', '2900,3100,100', '--mach', '0,0.5,0.25',
              '--out', 'somewhere'])

    (mode,), kw = recorded[0]
    assert mode == 'dry'
    assert kw['machs'] == [0., 0.25, 0.5]
    assert kw['alts'] == [0., 1000., 2000.]
    assert kw['dry_powers'] == [3100., 3000., 2900.]
    assert kw['wet_powers'] == DEFAULT_WET_POWERS
    assert kw['dTs_vals'] == DEFAULT_DTS
    assert kw['out_dir'].as_posix() == 'somewhere'


def test_a_wet_throttle_range_feeds_the_wet_powers(recorded):
    cli.main(['sweep', '--mode', 'wet', '--throttle', '3300,3500,100'])

    _, kw = recorded[0]
    assert kw['wet_powers'] == [3500., 3400., 3300.]
    assert kw['dry_powers'] == DEFAULT_DRY_POWERS


@pytest.mark.parametrize('flag', ['--dts', '--dt'])
def test_a_negative_start_range_is_accepted_as_a_separate_token(recorded, flag):
    cli.main(['sweep', flag, '-20,20,20'])

    _, kw = recorded[0]
    assert kw['dTs_vals'] == [0., 20., -20.]


def test_single_values_hold_axes_constant_in_a_sweep(recorded):
    cli.main(['sweep', '--mode', 'dry', '--alt', '0', '--dts', '-20',
              '--throttle', '3100'])

    _, kw = recorded[0]
    assert kw['alts'] == [0.]
    assert kw['dTs_vals'] == [-20.]
    assert kw['dry_powers'] == [3100.]


def test_the_default_dts_range_can_be_typed_back_in(recorded):
    cli.main(['sweep', '--dts', '-50,50,10'])

    _, kw = recorded[0]
    assert kw['dTs_vals'] == DEFAULT_DTS


def fails(capsys, argv, fragment):
    """Assert argv exits with usage error 2 and a message containing fragment."""
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert fragment in err, err


@pytest.mark.parametrize('argv, fragment', [
    (['sweep', '--alt', '0,10000'], 'exactly 3 values'),
    (['sweep', '--dts', '0,ten,5'], 'must all be numbers'),
    (['sweep', '--alt', '0,1,1e-30'], 'too many steps'),
    (['sweep', '--throttle', '3100,2500,200', '--mode', 'dry'], 'must not exceed max'),
    (['sweep', '--throttle', '2500,3100,200'], 'can\'t serve --mode both'),
    (['sweep', '--mode', 'hot'], 'invalid choice'),
    (['sweep', '--mach', '-0.5,0.5,0.5'], 'below 1'),
])
def test_bad_sweep_arguments_fail_before_any_model_is_built(
        recorded, capsys, argv, fragment):
    fails(capsys, argv, fragment)
    assert recorded == []


def test_out_pointing_at_a_file_is_rejected(recorded, capsys, tmp_path):
    a_file = tmp_path / 'deck.csv'
    a_file.write_text('x')

    fails(capsys, ['sweep', '--out', str(a_file)], 'cannot write sweep configuration')
    assert recorded == []


def test_a_command_is_required(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2


@pytest.mark.parametrize('argv, fragment', [
    # One engine now, so there is no mode to pick, and the wet target is an
    # off-design max-AB temperature rather than a DESIGN one (#2).
    (['design', '--mode', 'dry'], 'unrecognized arguments'),
    (['design', '--dsn-tt7', '3800'], 'unrecognized arguments'),
    (['design', '--fn-target', '-5'], 'design.fn_target: Input should be greater than 0'),
    (['design', '--mil-tt4', 'nan'], 'design.mil_Tt4: Input should be a finite number'),
    (['design', '--max-tt7', '0'], 'design.max_Tt7: Input should be greater than 0'),
])
def test_bad_design_arguments_fail_before_any_solve(capsys, argv, fragment):
    fails(capsys, argv, fragment)


def test_python_dash_m_and_the_console_script_share_one_entry_point():
    # pyproject.toml registers f404 = "f404.cli:main"; __main__ calls the same.
    assert importlib.import_module('f404.cli').main is cli.main
    assert 'f404 = "f404.cli:main"' in open('pyproject.toml').read()


def test_package_metadata_declares_f404_identity_and_version():
    pyproject = open('pyproject.toml').read()
    assert 'name = "f404"' in pyproject
    assert '"verify_reference.json"' in pyproject
    try:
        meta = importlib.metadata.metadata('f404')
    except importlib.metadata.PackageNotFoundError:
        pytest.skip('f404 distribution is not installed in this environment')
    assert meta['Name'] == 'f404'
    assert f404.__version__ == importlib.metadata.version('f404')


def test_documented_wet_range_sweeps_below_core_temperature(recorded, tmp_path):
    # The README's wet example, thinned to its two ends. 3008 R is below the
    # 3100 R core Tt4, which the CLI used to reject.
    status = cli.main(['sweep', '--mode', 'wet', '--alt', '0,0,1',
                       '--dts', '0,0,1', '--throttle', '3008,3608,600',
                       '--mach', '0', '--out', str(tmp_path)])

    assert status == 0
    (mode,), kw = recorded[0]
    assert mode == 'wet'
    assert kw['wet_powers'] == [3608., 3008.]


@needs_pycycle
@pytest.mark.slow
def test_design_prints_the_design_and_the_off_design_point_dry_and_wet(capsys):
    assert cli.main(['design', '--solver', 'pycycle']) == 0

    out = capsys.readouterr().out
    assert all(s in out for s in ('DESIGN', 'OD at SLS mil', 'OD at SLS max AB'))


def test_design_rejects_a_max_ab_target_that_leaves_the_afterburner_dry(monkeypatch, capsys):
    # Caught only after the dry solve, but still a bad argument: exit 2 with
    # the inlet temperature it has to beat, not a dry engine reported as max AB.
    def reject(*args, **kwargs):
        raise MaxTt7TooLowError(
            "max_Tt7 must exceed the augmentor inlet temperature at SLS mil, "
            "Tt6 = 1502.0 R for this engine, got 1000.0 at sea-level static (SLS)."
        )
    monkeypatch.setattr(cli, 'design', reject)

    with pytest.raises(SystemExit) as exc:
        cli.main(['design', '--max-tt7', '1000'])

    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert 'MaxTt7TooLowError: max_Tt7 must exceed' in err
    assert 'Tt6 =' in err and 'at sea-level static' in err


def test_design_exits_2_with_diagnostic_on_infeasible_design(monkeypatch, capsys):
    def reject(*args, **kwargs):
        raise InfeasibleDesignError(
            "DESIGN sizing infeasible: balance.W = 200 lbm/s saturated its upper bound.",
            saturated=('balance.W',),
        )
    monkeypatch.setattr(cli, 'design', reject)

    fails(capsys, ['design', '--fn-target', '15500'],
          'InfeasibleDesignError: DESIGN sizing infeasible: balance.W')


def test_design_exits_1_on_design_convergence_error(monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise DesignConvergenceError("DESIGN did not converge (no balance state at bounds)")
    monkeypatch.setattr(cli, 'design', fail)

    assert cli.main(['design']) == 1
    assert 'the solve did not converge' in capsys.readouterr().err


# ── help rendering ────────────────────────────────────────────────────────────

def help_text(capsys, *argv):
    with pytest.raises(SystemExit) as exc:
        cli.main([*argv, '-h'])
    assert exc.value.code == 0
    return capsys.readouterr().out


def test_top_level_help_lists_commands_in_a_rounded_panel(capsys):
    out = help_text(capsys)

    assert 'GE F404 mixed-flow twin-spool turbofan cycle model.' in out
    assert '╭─ Commands' in out and '╰' in out
    assert all(c in out for c in ('sweep', 'design', 'compare', 'verify'))


def test_sweep_help_documents_every_flag_with_its_default(capsys):
    out = help_text(capsys, 'sweep')

    for fragment in ('--mode {dry,wet,both}', '--alt MIN,MAX,STEP',
                     '--dts MIN,MAX,STEP', '--throttle MIN,MAX,STEP',
                     '--mach MIN,MAX,STEP', '--out DIR', '0,5000,2500', '-50,50,10',
                     '0.001,0.2,0.4,0.6,0.8,0.95'):
        assert fragment in out, fragment


def test_every_range_flag_says_a_single_value_holds_it_constant(capsys):
    out = ' '.join(help_text(capsys, 'sweep').split())

    assert out.count('a single value holds it constant') == 4


def test_usage_line_is_styled_on_a_terminal(capsys, monkeypatch):
    # Rich also honours TERM=dumb and NO_COLOR; pin them so the caller's
    # environment can't switch the colour off.
    monkeypatch.setenv('FORCE_COLOR', '1')
    monkeypatch.setenv('TERM', 'xterm')
    monkeypatch.delenv('NO_COLOR', raising=False)
    parser = cli._PanelHelpParser(prog='x')

    parser.print_help()

    out = capsys.readouterr().out
    assert out.startswith('\x1b[1musage:\x1b[0m \x1b[36m')


def test_help_says_when_no_flag_is_required(capsys):
    assert 'No flag is required' in help_text(capsys, 'sweep')
    assert 'No flag is required' in help_text(capsys, 'design')


def test_help_has_no_required_section_while_nothing_is_required(capsys):
    assert 'Required' not in help_text(capsys, 'sweep')


def test_a_required_flag_gets_its_own_panel(capsys):
    parser = cli._PanelHelpParser(prog='x')
    parser.add_argument('--must', required=True, metavar='N', help='needed')
    parser.add_argument('--may', help='optional')

    parser.print_help()

    out = capsys.readouterr().out
    assert '╭─ Required' in out and '╭─ Options' in out
    assert 'No flag is required' not in out
    assert out.index('--must N') < out.index('--may')


def test_piped_help_carries_no_ansi_escape_codes(capsys):
    assert '\x1b' not in help_text(capsys, 'sweep')


def test_bracketed_text_in_help_is_not_read_as_markup(capsys):
    parser = cli._PanelHelpParser(prog='x')
    parser.add_argument('--r', help='e.g. [0,10000,1000] and [bold]')

    parser.print_help()

    assert '[0,10000,1000] and [bold]' in capsys.readouterr().out


def test_usage_errors_stay_plain_argparse_text(capsys):
    with pytest.raises(SystemExit):
        cli.main(['sweep', '--alt', '0,1'])

    err = capsys.readouterr().err
    assert err.startswith('usage: f404 sweep')
    assert '╭' not in err and 'error: argument --alt' in err


# ── compare ───────────────────────────────────────────────────────────────────

def test_compare_prints_the_markdown_report(tmp_path, capsys):
    base = Deck.from_columns({'mode': ['dry'], 'converged': [True], 'alt': [0.],
                              'dTs': [0.], 'MN': [0.001], 'T4_cmd': [3100.], 'T7_cmd': [0.],
                              'Fn': [11000.]})
    new = base.assign(Fn=[11011.])
    base.to_csv(tmp_path / 'a.csv')
    new.to_csv(tmp_path / 'b.csv')

    status = cli.main(['compare', str(tmp_path / 'a.csv'), str(tmp_path / 'b.csv'),
                       '--changed-only'])

    out = capsys.readouterr().out
    assert status == 0
    assert 'matched 1' in out
    assert "| Fn % | +0.1 | +0.1 | 0.1 | ('dry', 0, 0, 0.001, 3100, 0) |" in out


def test_compare_rejects_a_missing_deck(capsys, tmp_path):
    fails(capsys, ['compare', str(tmp_path / 'nope.csv'), str(tmp_path / 'nope.csv')],
          'is not a file')


def test_compare_exits_1_when_a_deck_has_a_blank_value(tmp_path, capsys):
    base = Deck.from_columns({'mode': ['dry'], 'converged': [True], 'alt': [0.],
                              'dTs': [0.], 'MN': [0.001], 'T4_cmd': [3100.], 'T7_cmd': [0.],
                              'Fn': [11000.]})
    base.to_csv(tmp_path / 'a.csv')
    base.assign(Fn=[None]).to_csv(tmp_path / 'b.csv')

    status = cli.main(['compare', str(tmp_path / 'a.csv'), str(tmp_path / 'b.csv')])

    assert status == 1
    assert "non-finite values in ['Fn']" in capsys.readouterr().err


# ── YAML runs ────────────────────────────────────────────────────────────────

def write_run(path, **changes):
    sweep = {
        'mode': 'both', 'mach': [0.001, 0.2], 'alt': 0, 'dts': '-10,10,10',
        'throttle': {'dry': '2900,3100,200', 'wet': [3607.68, 3407.68]},
        'out': 'results',
    }
    sweep.update(changes)
    path.write_text(yaml.safe_dump({'sweep': sweep}), encoding='utf-8')
    return path


@pytest.mark.parametrize('error, code, fragment', [
    (MaxTt7TooLowError('max_Tt7 must exceed Tt6'), 2, 'MaxTt7TooLowError: max_Tt7 must exceed'),
    (InfeasibleDesignError('balance.W saturated'), 2, 'InfeasibleDesignError: balance.W saturated'),
    (OffTableError('off map'), 2, 'OffTableError: off map'),
    (DesignConvergenceError('DESIGN failed'), 1, 'f404: the solve did not converge: DESIGN failed'),
    (AnchorConvergenceError('SLS max-AB anchor failed'), 1, 'f404: the solve did not converge: SLS max-AB anchor failed'),
    (openmdao_analysis_error, 1, 'f404: the solve did not converge: Newton failed'),
])
def test_a_design_that_cannot_be_sized_ends_a_yaml_run_without_a_traceback(
        recorded, monkeypatch, tmp_path, capsys, error, code, fragment):
    error = error() if callable(error) else error

    def raise_error(*args, **kwargs):
        raise error
    monkeypatch.setattr(sfe, 'run_sweeps', raise_error)

    argv = [str(write_run(tmp_path / 'run.yml'))]

    if code == 2:
        fails(capsys, argv, fragment)
    else:
        assert cli.main(argv) == 1
        assert fragment in capsys.readouterr().err


def test_yaml_design_block_sizes_the_engine_and_is_snapshotted(recorded, tmp_path):
    path = write_run(tmp_path / 'run.yml', mode='dry')
    raw = yaml.safe_load(path.read_text())
    path.write_text(yaml.safe_dump({'design': {'hpc_PR': 7.0}, **raw}))

    assert cli.main([str(path)]) == 0

    inputs = recorded[0][1]['inputs']
    assert (inputs.hpc_PR, inputs.fan_PR) == (7.0, cli.DesignInputs().fan_PR)
    assert cli.load_config(tmp_path / 'results' / 'run_dry.resolved.yml').design == inputs


def test_yaml_run_normalizes_axes_and_writes_reloadable_snapshot(recorded, tmp_path):
    path = write_run(tmp_path / 'input.yaml')
    assert cli.main([str(path)]) == 0

    (mode,), kw = recorded[0]
    assert mode == 'both'
    assert kw['alts'] == [0.]
    assert kw['dTs_vals'] == [0., 10., -10.]
    assert kw['machs'] == [0.001, 0.2]
    assert kw['dry_powers'] == [3100., 2900.]
    assert kw['wet_powers'] == [3607.68, 3407.68]
    snapshot = cli.load_config(tmp_path / 'results' / 'run_both.resolved.yml')
    assert snapshot.sweep.out == tmp_path / 'results'
    assert snapshot.sweep.throttle.model_dump() == {'dry': kw['dry_powers'], 'wet': kw['wet_powers']}


def test_yaml_out_is_relative_to_working_directory(recorded, tmp_path):
    source = tmp_path / 'inputs'
    source.mkdir()
    path = write_run(source / 'run.yml')
    cli.main([str(path)])
    assert (tmp_path / 'results' / 'run_both.resolved.yml').is_file()
    assert not (source / 'results').exists()


def test_flag_and_yaml_sweeps_use_the_same_normalized_settings(recorded, tmp_path):
    path = write_run(tmp_path / 'run.yml', mode='dry', mach='0,0.4,0.2')
    cli.main([str(path)])
    cli.main(['sweep', '--mode', 'dry', '--mach', '0,0.4,0.2', '--alt', '0',
              '--dts', '-10,10,10', '--throttle', '2900,3100,200', '--out', 'results'])
    assert recorded[0][0] == recorded[1][0]
    for key in ('machs', 'alts', 'dTs_vals', 'dry_powers', 'out_dir'):
        assert recorded[0][1][key] == recorded[1][1][key]


@pytest.mark.parametrize('contents, fragment', [
    ('sweep: [', 'cannot read YAML config'),
    ('sweep:\n  mode: dry\n  mode: wet\n', 'duplicate key'),
    ('sweep: {}', 'Field required'),
    ('design: {fan_eff: 1.05}', 'design.fan_eff: Input should be less than or equal to 1'),
    ('design: {fan_pr: 4.3}', 'Extra inputs'),
    ('sweep: null', 'sweep'),
    ('', 'invalid run config'),
])
def test_bad_yaml_fails_before_sweep(recorded, tmp_path, capsys, contents, fragment):
    path = tmp_path / 'bad.yml'
    path.write_text(contents)
    fails(capsys, [str(path)], fragment)
    assert recorded == []


@pytest.mark.parametrize('changes, fragment', [
    ({'mach': []}, 'non-empty'),
    ({'mach': [0, 0.001]}, 'static Mach'),
    ({'alt': [0, float('nan')]}, 'finite'),
    ({'dts': [True]}, 'numbers'),
    ({'dts': [-50, 50, 10]}, 'traversal order'),
    ({'throttle': {'dry': [2500, 3100, 100], 'wet': [3607.68]}}, 'traversal order'),
    ({'alt': '0,1e7,1'}, 'maximum is 10000'),
    ({'throttle': {'dry': [0], 'wet': [3607.68]}}, 'positive'),
    ({'extra': 1}, 'Extra inputs'),
])
def test_invalid_yaml_settings_fail_before_sweep(recorded, tmp_path, capsys, changes, fragment):
    path = write_run(tmp_path / 'bad.yml', **changes)
    fails(capsys, [str(path)], fragment)
    assert recorded == []


def test_yaml_rejects_extra_cli_arguments(recorded, tmp_path, capsys):
    path = write_run(tmp_path / 'run.yml')
    fails(capsys, [str(path), '--mode', 'dry'], 'only argument')
    assert recorded == []


def test_missing_yaml_has_a_clear_usage_error(recorded, tmp_path, capsys):
    fails(capsys, [str(tmp_path / 'missing.yml')], 'cannot read YAML config')
    assert recorded == []


def test_snapshot_write_failure_stops_before_sweep(recorded, tmp_path, capsys):
    out = tmp_path / 'results'
    out.mkdir()
    (out / 'run_both.resolved.yml').mkdir()
    path = write_run(tmp_path / 'run.yml')
    fails(capsys, [str(path)], 'cannot write sweep configuration')
    assert recorded == []


def test_example_yaml_prints_only_the_template(recorded, capsys):
    assert cli.main(['--example-yaml']) == 0
    assert capsys.readouterr().out == cli.EXAMPLE_YAML
    assert recorded == []


def test_example_yaml_cannot_hide_a_command(recorded, capsys):
    fails(capsys, ['--example-yaml', 'sweep'], 'without a command')
    assert recorded == []


@pytest.mark.slow
def test_yaml_sweep_and_cli_sweep_produce_identical_decks(engine, monkeypatch, tmp_path, capsys):
    # Reuse the session engine so both YAML and CLI exercise the full sweep and
    # CSV write path without paying for two fresh design() builds.
    monkeypatch.setattr(sfe, 'design', lambda *args, **kwargs: engine)
    yaml_out = tmp_path / 'yaml'
    cli_out = tmp_path / 'nested' / 'flags'
    path = write_run(tmp_path / 'run.yml', mode='dry', mach=0, alt=0, dts=0,
                     out=str(yaml_out), throttle={'dry': 3100, 'wet': 3607.68})
    assert cli.main([str(path)]) == 0
    assert cli.main(['sweep', '--mode', 'dry', '--mach', '0', '--alt', '0',
                     '--dts', '0', '--throttle', '3100', '--out', str(cli_out)]) == 0

    expected = Deck.read_csv(cli_out / 'cycle_deck_dry.csv')
    actual = Deck.read_csv(yaml_out / 'cycle_deck_dry.csv')
    assert len(expected) == 1
    assert expected['alt'][0] == 0 and expected['dTs'][0] == 0
    assert expected['MN'][0] == 0.001   # Mach 0 is flown as static
    assert expected['T4'][0] == pytest.approx(3100.0, abs=0.01)
    assert actual.columns == expected.columns
    assert actual.to_dicts() == expected.to_dicts()


@pytest.mark.parametrize('first,second', [('dry', 'wet'), ('wet', 'dry')])
def test_mode_snapshots_keep_each_decks_settings(recorded, tmp_path, first, second):
    out = tmp_path / 'shared'
    cli.main(['sweep', '--mode', first, '--out', str(out)])
    original = (out / f'run_{first}.resolved.yml').read_bytes()
    cli.main(['sweep', '--mode', second, '--out', str(out)])

    assert (out / f'run_{first}.resolved.yml').read_bytes() == original
    for mode in (first, second):
        snapshot = cli.load_config(out / f'run_{mode}.resolved.yml').sweep
        assert snapshot.mode == mode
        assert snapshot.out == out


def test_both_snapshot_survives_later_single_mode_runs(recorded, tmp_path):
    out = tmp_path / 'shared'
    cli.main(['sweep', '--out', str(out)])
    combined = (out / 'run_both.resolved.yml').read_bytes()
    wet = (out / 'run_wet.resolved.yml').read_bytes()
    cli.main(['sweep', '--mode', 'dry', '--alt', '2500', '--out', str(out)])

    assert (out / 'run_both.resolved.yml').read_bytes() == combined
    assert (out / 'run_wet.resolved.yml').read_bytes() == wet
    assert cli.load_config(out / 'run_dry.resolved.yml').sweep.alt == [2500.]
    assert cli.load_config(out / 'run_wet.resolved.yml').sweep.mode == 'wet'
    assert cli.load_config(out / 'run_both.resolved.yml').sweep.mode == 'both'


def test_yaml_errors_identify_each_nested_field_without_pydantic_internals(recorded, tmp_path, capsys):
    path = write_run(tmp_path / 'bad.yml', mach=[1.2],
                     throttle={'dry': [2500, 3100, 100], 'wet': [0]})
    with pytest.raises(SystemExit) as exc:
        cli.main([str(path)])
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert 'sweep.mach: Mach values must be at least 0 and below 1 (got [1.2])' in error
    assert 'sweep.throttle.dry: throttle values must be in descending traversal order' in error
    assert 'sweep.throttle.wet: throttle temperatures must be positive degR (got [0])' in error
    for internal in ('input_type=', 'type=value_error', 'errors.pydantic.dev', 'Traceback'):
        assert internal not in error
    assert recorded == []
    assert not (tmp_path / 'results').exists()


@pytest.mark.parametrize('suffix', ['', '/child'])
def test_output_file_or_file_ancestor_fails_before_sweep(recorded, tmp_path, capsys, suffix):
    out = tmp_path / 'file'
    out.write_text('preserve me')
    fails(capsys, ['sweep', '--out', str(out) + suffix], 'cannot write sweep configuration')
    assert out.read_text() == 'preserve me'
    assert recorded == []


def test_printed_example_validates_and_runs_through_the_cli(recorded, tmp_path, capsys):
    cli.main(['--example-yaml'])
    template = capsys.readouterr().out
    path = tmp_path / 'example.yml'
    path.write_text(template)
    assert cli.main([str(path)]) == 0
    assert recorded[0][0] == ('both',)
    assert (tmp_path / 'deck' / 'example' / 'run_both.resolved.yml').is_file()


@needs_pycycle   # drives the pyCycle sweep loop
def test_single_mode_runs_preserve_other_decks_and_snapshots(monkeypatch, tmp_path, capsys):
    # Stub design() and SweepRunner so run_sweeps() executes its real CSV and
    # snapshot writes without solving three full engines.
    prob = SimpleNamespace(model=SimpleNamespace(od_pt='OD'),
                           set_solver_print=lambda **kw: None)
    monkeypatch.setattr(Engine, 'restore_anchor', lambda self: None)
    monkeypatch.setattr(
        sfe, 'design',
        lambda inputs=cli.DesignInputs(), *, schedules=cli.PlaSchedule(), verbose=False, **solver: (
            Engine(_prob=prob, inputs=inputs, anchor=None, schedules=schedules)
        ),
    )

    class FakeRunner:
        def __init__(self, prob, od_pt, command, **kwargs):
            self._command = command

        def run_sweep(self, points, **kwargs):
            rows = []
            for pt in points:
                cmd = self._command(pt['power'])
                rows.append({'mode': cmd.mode, 'converged': True, 'alt': pt['alt'],
                             'dTs': pt['dTs'], 'MN': pt['MN'],
                             **cmd.row_fields, 'Fn': 11000.})
            return Deck.from_rows(rows)

    monkeypatch.setattr(sfe, 'SweepRunner', FakeRunner)
    monkeypatch.setattr(sfe, 'configure_runtime', lambda: None)

    path = write_run(tmp_path / 'run.yml', mach=0, alt=0, dts=0,
                     throttle={'dry': 3100, 'wet': 3607.68}, out=str(tmp_path / 'decks'))
    assert cli.main([str(path)]) == 0
    out = tmp_path / 'decks'
    combined = (out / 'cycle_deck_full_envelope.csv').read_bytes()
    combined_config = (out / 'run_both.resolved.yml').read_bytes()
    wet = (out / 'cycle_deck_wet.csv').read_bytes()
    wet_config = (out / 'run_wet.resolved.yml').read_bytes()
    cli.main(['sweep', '--mode', 'dry', '--mach', '0', '--alt', '0', '--dts', '0',
              '--throttle', '2900', '--out', str(out)])
    assert (out / 'cycle_deck_wet.csv').read_bytes() == wet
    assert (out / 'run_wet.resolved.yml').read_bytes() == wet_config
    assert (out / 'cycle_deck_full_envelope.csv').read_bytes() == combined
    assert (out / 'run_both.resolved.yml').read_bytes() == combined_config
    dry = (out / 'cycle_deck_dry.csv').read_bytes()
    dry_config = (out / 'run_dry.resolved.yml').read_bytes()
    cli.main(['sweep', '--mode', 'wet', '--mach', '0', '--alt', '0', '--dts', '0',
              '--throttle', '3407.68', '--out', str(out)])
    assert (out / 'cycle_deck_dry.csv').read_bytes() == dry
    assert (out / 'run_dry.resolved.yml').read_bytes() == dry_config
    assert (out / 'run_both.resolved.yml').read_bytes() == combined_config


def test_cli_pla_flag_routes_and_writes_resolved_snapshot(recorded, tmp_path):
    out = tmp_path / 'pla_out'
    assert cli.main(['sweep', '--pla', '31,130,33', '--mach', '0', '--alt', '0',
                     '--dts', '0', '--out', str(out)]) == 0
    assert recorded[0][1]['pla'] == [130.0, 97.0, 64.0, 31.0]
    snapshot = cli.load_config(out / 'run_pla.resolved.yml')
    assert snapshot.sweep.pla == [130.0, 97.0, 64.0, 31.0]
    assert snapshot.sweep.mode is None and snapshot.sweep.throttle is None
    assert snapshot.schedules == cli.PlaSchedule()


@pytest.mark.parametrize('argv, match', [
    (['sweep', '--pla', '87', '--throttle', '3100'], 'mutually exclusive'),
    (['sweep', '--pla', '87', '--mode', 'dry'], 'cannot be combined with --mode'),
    (['sweep', '--pla', '18.1'], 'flight idle'),
])
def test_cli_pla_rejects_conflicts_and_out_of_range(recorded, capsys, argv, match):
    fails(capsys, argv, match)
    assert recorded == []


def test_yaml_pla_and_custom_schedules_round_trip(recorded, tmp_path):
    path = tmp_path / 'pla.yml'
    path.write_text(yaml.safe_dump({
        'schedules': {'min_ab_pla': 90.0, 'min_ab_Tt7': 2000.0},
        'sweep': {'mach': 0, 'alt': 0, 'dts': 0, 'pla': [130, 90, 87, 31], 'out': str(tmp_path / 'out')},
    }))
    assert cli.main([str(path)]) == 0
    assert recorded[0][1]['pla'] == [130.0, 90.0, 87.0, 31.0]
    assert recorded[0][1]['schedules'].min_ab_pla == 90.0
    assert cli.load_config(tmp_path / 'out' / 'run_pla.resolved.yml').schedules.min_ab_Tt7 == 2000.0


# ── solver selection ──────────────────────────────────────────────────────────

@needs_rust
@pytest.mark.parametrize('argv', [['design'], ['verify'], ['sweep']])
def test_missing_rust_tables_exit_2_before_any_output(recorded, monkeypatch, capsys, tmp_path, argv):
    monkeypatch.setenv('F404_DATA_DIR', str(tmp_path / 'nowhere'))
    fails(capsys, [*argv, '--solver', 'rust'], 'file not found')
    assert recorded == [] and list(tmp_path.iterdir()) == []


def test_tables_with_pycycle_are_rejected(recorded, tmp_path, capsys):
    fails(capsys, ['sweep', '--solver', 'pycycle', '--data-dir', 'x'], "data_dir and gas_table need solver 'rust'")
    path = write_run(tmp_path / 'run.yml')
    path.write_text('solver: pycycle\ngas_table: x.gtgas\n' + path.read_text())
    fails(capsys, [str(path)], "data_dir and gas_table need solver 'rust'")
    assert recorded == []


def test_table_paths_are_checked_and_expanded(recorded, capsys):
    fails(capsys, ['sweep', '--solver', 'rust', '--data-dir', ''], 'data_dir must be a non-empty path')
    options = cli.SolverOptions(solver='rust', data_dir=Path('~/tables'), gas_table='~/x.gtgas')
    assert (options.data_dir, options.gas_table) == (Path.home() / 'tables', Path.home() / 'x.gtgas')


def test_rust_is_the_default_and_the_snapshot_pins_it(recorded, tmp_path, capsys):
    cli.main(['sweep', '--mode', 'dry'])
    snapshot = tmp_path / 'run_dry.resolved.yml'
    assert recorded[0][1]['solver'] == 'rust'
    assert yaml.safe_load(snapshot.read_text())['solver'] == 'rust'
    assert cli.main([str(snapshot)]) == 0
    assert capsys.readouterr().err == ''


def test_a_run_file_without_a_solver_says_that_it_now_runs_on_rust(recorded, tmp_path, capsys):
    # Snapshots from v0.11.0 and earlier look like this, and were solved by pyCycle.
    path = write_run(tmp_path / 'run_dry.resolved.yml')
    assert cli.main([str(path)]) == 0
    assert recorded[0][1]['solver'] == 'rust'
    assert "run_dry.resolved.yml has no 'solver' key, so it runs on rust" in capsys.readouterr().err


@needs_rust
def test_design_on_rust_prints_all_three_points(capsys):
    assert cli.main(['design']) == 0
    out = capsys.readouterr().out
    assert all(title in out for title in ('DESIGN', 'SLS dry mil', 'SLS max AB'))
    fn = next(line for line in out.splitlines() if line.startswith('Fn '))
    assert fn.split() == ['Fn', 'lbf', '11000', '11000', '17691.3']


@needs_rust
@pytest.mark.parametrize('overrides', [(), ('data_dir',), ('gas_table',), ('data_dir', 'gas_table')])
@pytest.mark.parametrize('power', [['--mode', 'both'], ['--pla', '31,130,33']])
def test_rust_snapshot_reruns_to_the_same_deck_without_the_environment(
        monkeypatch, tmp_path, rust_tables, power, overrides):
    tables = {'data_dir': rust_tables, 'gas_table': rust_tables / 'air_jeta_f404.gtgas'}
    for key, path in tables.items():
        if key in overrides:
            monkeypatch.setenv(f'F404_{key.upper()}', str(path))
        else:
            monkeypatch.delenv(f'F404_{key.upper()}', raising=False)
    out = tmp_path / 'decks'
    grid = ['--mach', '0.4', '--alt', '0,5000,5000', '--dts', '0']
    assert cli.main(['sweep', '--solver', 'rust', *grid, *power, '--out', str(out)]) == 0
    name, snapshot = (('cycle_deck_pla.csv', 'run_pla.resolved.yml') if '--pla' in power
                      else ('cycle_deck_full_envelope.csv', 'run_both.resolved.yml'))
    first = (out / name).read_bytes()
    (out / name).unlink()

    # A data_dir pins its gas table too. Where f404 is installed is never recorded.
    pinned = tables if 'data_dir' in overrides else overrides
    recorded_paths = yaml.safe_load((out / snapshot).read_text())
    assert {k: recorded_paths[k] for k in tables if k in recorded_paths} == {
        key: str(tables[key].resolve()) for key in pinned}

    for key in tables:
        if key in pinned:   # a recorded path wins over the environment
            monkeypatch.setenv(f'F404_{key.upper()}', str(tmp_path / 'gone'))
        else:
            monkeypatch.delenv(f'F404_{key.upper()}', raising=False)
    assert cli.main([str(out / snapshot)]) == 0
    assert (out / name).read_bytes() == first
    assert 'off_table' in first.decode().splitlines()[0]
