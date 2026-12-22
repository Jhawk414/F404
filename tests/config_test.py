import math
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from f404 import sweep_full_envelope as sfe
from f404.config import (
    DRY_DSN_FN,
    EXAMPLE_YAML,
    DesignInputs,
    PlaSchedule,
    RangeError,
    RunConfig,
    SweepConfig,
    alt_axis,
    axis,
    dts_axis,
    expand_range,
    load_config,
    mach_axis,
    parse_range,
    pla_axis,
    throttle_axis,
)


# ── DesignInputs ──────────────────────────────────────────────────────────────
# These must fail before the solve: a bad input otherwise surfaces as a Newton
# divergence, or a converged but impossible engine (efficiency 1.05).

@pytest.mark.parametrize('field, value', [
    ('fn_target', 0.), ('fn_target', -11000.), ('mil_Tt4', 0.), ('max_Tt7', -3608.),
    ('fn_target', math.nan), ('mil_Tt4', math.inf), ('max_Tt7', -math.inf),
    ('fan_eff', 1.05), ('hpt_eff', 0.), ('hpc_PR', 1.0), ('ram_recovery', 1.01),
    ('bypass_duct_dPqP', 1.0), ('hpc_cool1_frac_W', -0.01),
    ('HPX', -1.),
    ('fan_PR', '4.1'),
])
def test_design_inputs_reject_an_invalid_value_and_name_the_field(field, value):
    with pytest.raises(ValidationError, match=field):
        DesignInputs(**{field: value})


def test_design_inputs_reject_unknown_fields_and_stay_frozen():
    with pytest.raises(ValidationError, match='fan_pr'):
        DesignInputs(fan_pr=4.3)
    with pytest.raises(ValidationError, match='frozen'):
        DesignInputs().fan_PR = 4.3


def test_design_inputs_accept_integers_for_floats():
    assert DesignInputs(fn_target=11_000).fn_target == DRY_DSN_FN


def raw_sweep(**changes):
    raw = {
        'mode': 'both',
        'mach': [0.001, 0.2],
        'alt': [0, 2500],
        'dts': [0, 10, -10],
        'throttle': {'dry': [3100, 2900], 'wet': [3607.68, 3407.68]},
        'out': 'deck',
    }
    raw.update(changes)
    return raw


def test_config_normalizes_axis_inputs_and_json_dump(tmp_path):
    config = RunConfig.model_validate({'sweep': {
        **raw_sweep(), 'mach': '0,0.4,0.2', 'alt': 2500,
        'dts': '-20,20,10', 'throttle': {
            'dry': '2500,3100,200', 'wet': [3607.68, 3407.68, 3007.68]},
        'out': str(tmp_path / 'decks'),
    }})
    assert config.sweep.mach == [0.0, 0.2, 0.4]
    assert config.sweep.alt == [2500.0]
    assert config.sweep.dts == [0.0, 10.0, 20.0, -10.0, -20.0]
    assert config.sweep.throttle.dry == [3100.0, 2900.0, 2700.0, 2500.0]
    assert config.sweep.throttle.wet == [3607.68, 3407.68, 3007.68]
    assert config.model_dump(mode='json')['sweep']['out'] == str(tmp_path / 'decks')
    path_config = SweepConfig.model_validate(raw_sweep(out=Path('deck')))
    assert path_config.out == Path('deck')


def test_root_run_config_matches_default_grids_bit_for_bit():
    sweep = load_config('run.yml').sweep
    pairs = [
        (sweep.mach, sfe.DEFAULT_MACHS),
        (sweep.alt, sfe.DEFAULT_ALTS),
        (sweep.dts, sfe.DEFAULT_DTS),
        (sweep.throttle.dry, sfe.DEFAULT_DRY_POWERS),
        (sweep.throttle.wet, sfe.DEFAULT_WET_POWERS),
    ]
    for actual, expected in pairs:
        assert [value.hex() for value in actual] == [float(value).hex() for value in expected]


def test_hpx_round_trips_through_a_yaml_design_block(tmp_path):
    path = tmp_path / 'run.yml'
    path.write_text(yaml.safe_dump({'design': {'HPX': 250}, 'sweep': raw_sweep()}))
    config = load_config(path)

    assert config.design.HPX == 250.
    path.write_text(yaml.safe_dump(config.model_dump(mode='json', exclude_none=True)))
    assert load_config(path).design == config.design
    assert DesignInputs().HPX == 0.


def test_explicit_values_are_not_rounded():
    value = 0.123456789123
    config = SweepConfig.model_validate(raw_sweep(mach=[value], alt=[value]))
    assert config.mach == [value]
    assert config.alt == [value]


@pytest.mark.parametrize(('axis', 'value'), [
    ('mach', True), ('mach', [0.2, 0.4, 0.4]), ('mach', [0.2, math.inf]),
    ('alt', True), ('alt', [0, 2500, 2500]), ('alt', [0, math.nan]),
    ('dts', True), ('dts', [0, 10, 10]), ('dts', [0, math.inf]),
    ('dry', True), ('dry', [3100, 3100]), ('dry', [3100, math.inf]),
    ('wet', True), ('wet', [3607.68, 3607.68]), ('wet', [3607.68, math.nan]),
])
def test_axes_reject_bools_nonfinite_values_and_duplicates(axis, value):
    raw = raw_sweep()
    if axis in {'dry', 'wet'}:
        raw['throttle'][axis] = value
    else:
        raw[axis] = value
    with pytest.raises(ValidationError):
        SweepConfig.model_validate(raw)


def test_axis_lists_reject_string_values():
    with pytest.raises(ValidationError):
        SweepConfig.model_validate(raw_sweep(alt=[0, '2500']))


def test_mach_rejects_effective_duplicate_static_values():
    with pytest.raises(ValidationError, match='static Mach'):
        SweepConfig.model_validate(raw_sweep(mach=[0, 0.001]))


def test_mach_requires_ascending_explicit_values():
    with pytest.raises(ValidationError, match='ascending'):
        SweepConfig.model_validate(raw_sweep(mach=[0.8, 0.4]))


def test_alt_requires_ascending_explicit_values():
    with pytest.raises(ValidationError, match='ascending.*quote min,max,step'):
        SweepConfig.model_validate(raw_sweep(alt=[0, 10000, 1000]))


def test_out_expands_home_directory():
    config = SweepConfig.model_validate(raw_sweep(out='~/decks'))
    assert config.out == Path.home() / 'decks'


def test_throttle_requires_both_axes_and_positive_levels():
    with pytest.raises(ValidationError, match='wet'):
        SweepConfig.model_validate(raw_sweep(throttle={'dry': [1]}))
    with pytest.raises(ValidationError, match='positive'):
        SweepConfig.model_validate(raw_sweep(throttle={'dry': [0], 'wet': [1]}))


@pytest.mark.parametrize('raw', [
    {'sweep': {**raw_sweep(), 'extra': True}},
    {'sweep': raw_sweep(), 'extra': True},
    {'sweep': {**raw_sweep(), 'mode': 1}},
    {'sweep': {**raw_sweep(), 'out': 123}},
    {'sweep': {**raw_sweep(), 'mode': 'DRY'}},
])
def test_models_reject_unknown_keys_and_coercions(raw):
    with pytest.raises(ValidationError):
        RunConfig.model_validate(raw)


def test_out_validation_does_not_check_filesystem(tmp_path):
    existing_file = tmp_path / 'file'
    existing_file.write_text('x')
    assert SweepConfig.model_validate(raw_sweep(out=str(existing_file))).out == existing_file
    assert SweepConfig.model_validate(raw_sweep(out=str(existing_file / 'decks'))).out == existing_file / 'decks'


def test_load_config_rejects_duplicate_yaml_keys(tmp_path):
    config_path = tmp_path / 'run.yml'
    config_path.write_text('sweep:\n  mode: dry\n  mode: wet\n')
    with pytest.raises(ValueError, match='duplicate key'):
        load_config(config_path)


def test_load_config_wraps_read_and_yaml_errors(tmp_path):
    with pytest.raises(ValueError, match='cannot read YAML config'):
        load_config(tmp_path / 'missing.yml')
    path = tmp_path / 'bad.yml'
    path.write_text('sweep: [')
    with pytest.raises(ValueError, match='cannot read YAML config'):
        load_config(path)


def test_load_config_propagates_validation_error(tmp_path):
    path = tmp_path / 'invalid.yml'
    path.write_text(yaml.safe_dump({'sweep': raw_sweep(mach=[0.8, 0.4])}))
    with pytest.raises(ValidationError):
        load_config(path)


def test_example_is_a_runnable_template():
    parsed = yaml.safe_load(EXAMPLE_YAML)
    config = RunConfig.model_validate(parsed)
    assert isinstance(parsed['sweep']['mach'], str)
    assert isinstance(parsed['sweep']['alt'], list)
    assert type(parsed['sweep']['dts']) is int
    assert isinstance(parsed['sweep']['throttle']['dry'], str)
    assert isinstance(parsed['sweep']['throttle']['wet'], list)
    assert config.sweep.mach == [0.0, 0.2, 0.4]
    assert config.sweep.dts == [0.0]
    assert config.sweep.throttle.dry == [3100.0, 2900.0]


@pytest.mark.parametrize('missing', [
    'mode', 'mach', 'alt', 'dts', 'throttle', 'out',
])
def test_every_sweep_field_is_required(missing):
    raw = raw_sweep()
    del raw[missing]
    with pytest.raises(ValidationError):
        RunConfig.model_validate({'sweep': raw})


@pytest.mark.parametrize('missing', ['dry', 'wet'])
def test_both_throttle_axes_are_required(missing):
    throttle = raw_sweep()['throttle']
    del throttle[missing]
    with pytest.raises(ValidationError) as exc_info:
        SweepConfig.model_validate(raw_sweep(throttle=throttle))
    assert ('throttle', missing) in [error['loc'] for error in exc_info.value.errors()]


def test_range_helpers_match_cli_behavior():
    assert parse_range('0,0.6,0.2') == (0.0, 0.6, 0.2)
    assert expand_range(0, 0.6, 0.2) == [0.0, 0.2, 0.4, 0.6]
    assert all(type(value) is float for value in expand_range(0, 10, 5))
    assert mach_axis('0,0.6,0.2') == [0.0, 0.2, 0.4, 0.6]
    assert alt_axis('0,5000,2500') == [0.0, 2500.0, 5000.0]
    assert dts_axis('-30,30,10') == [0.0, 10.0, 20.0, 30.0, -10.0, -20.0, -30.0]
    assert throttle_axis('2500,3100,200') == [3100.0, 2900.0, 2700.0, 2500.0]
    with pytest.raises(RangeError):
        parse_range('0,5,2')


def test_range_expansion_rejects_unrepresentable_step_counts():
    with pytest.raises(RangeError, match='too many steps'):
        expand_range(*parse_range('0,1,1e-30'))


def test_range_expansion_rejects_an_uneven_step():
    with pytest.raises(RangeError, match='does not divide'):
        expand_range(0, 10, 3)


def test_dts_range_rejects_an_interior_point_rounded_past_the_upper_bound():
    with pytest.raises(RangeError, match='strictly ascending at 9-digit precision'):
        dts_axis('1e-10,9e-10,4e-10')


def test_range_expansion_checks_point_limit_before_allocating():
    with pytest.raises(RangeError, match='maximum is 10000'):
        expand_range(0, 10_000, 1)
    with pytest.raises(ValidationError, match='maximum is 10000'):
        SweepConfig.model_validate(raw_sweep(alt=list(range(10_001))))


@pytest.mark.parametrize(('name', 'values', 'hint'), [
    ('dts', [-50, 50, 10], 'quote min,max,step'),
    ('throttle', [2500, 3100, 100], 'quote min,max,step'),
])
def test_explicit_lists_must_already_follow_traversal_order(name, values, hint):
    raw = raw_sweep()
    if name == 'dts':
        raw[name] = values
    else:
        raw['throttle']['dry'] = values
    with pytest.raises(ValidationError, match=hint):
        SweepConfig.model_validate(raw)


@pytest.mark.parametrize(('name', 'value'), [
    ('mach', [0.4, 0.2]), ('alt', [2500, 0]),
    ('dts', [-50, 50, 10]), ('throttle', [2500, 3100, 100]),
])
def test_cli_axis_helpers_and_config_share_list_validation(name, value):
    with pytest.raises(ValueError) as helper_error:
        axis(value, name)
    raw = raw_sweep()
    if name == 'throttle':
        raw['throttle']['dry'] = value
    else:
        raw[name] = value
    with pytest.raises(ValidationError) as config_error:
        SweepConfig.model_validate(raw)
    assert helper_error.value.args[0] in str(config_error.value)


@pytest.mark.parametrize(('name', 'text', 'values'), [
    ('mach', '1', [1]),
    ('throttle', '0', [0]),
])
def test_range_and_explicit_axis_domain_errors_match(name, text, values):
    wrapper = mach_axis if name == 'mach' else throttle_axis
    with pytest.raises(RangeError) as range_error:
        wrapper(text)
    with pytest.raises(RangeError) as list_error:
        axis(values, name)
    assert range_error.value.args == list_error.value.args


def test_range_expansion_preserves_large_finite_values_without_numpy_overflow():
    assert alt_axis('1e308') == [1e308]
    assert SweepConfig.model_validate(raw_sweep(alt='1e308')).alt == [1e308]
    with pytest.raises(RangeError, match='too many steps'):
        expand_range(-1e308, 1e308, 1e308)


def test_huge_yaml_integer_is_a_validation_error_not_an_overflow(tmp_path):
    path = tmp_path / 'huge.yml'
    path.write_text(yaml.safe_dump({'sweep': raw_sweep(alt=10 ** 400)}))
    with pytest.raises(ValueError, match='finite representable'):
        load_config(path)


# ── PlaSchedule and PLA axis ─────────────────────────────────────────────────

def test_pla_schedule_resolves_dry_detent_and_wet_regimes():
    sched, inputs = PlaSchedule(), DesignInputs()

    assert sched.resolve(31.0, inputs) == ('dry', 2500.0, 0.0)
    assert sched.resolve(59.0, inputs) == ('dry', pytest.approx(2800.0), 0.0)
    assert sched.resolve(87.0, inputs) == ('dry', 3100.0, 0.0)
    # AB gate detent holds dry MIL until min_ab_pla
    assert sched.resolve(90.0, inputs) == ('dry', 3100.0, 0.0)
    assert sched.resolve(92.5, inputs) == ('wet', 3100.0, 1900.0)
    assert sched.resolve(130.0, inputs) == ('wet', 3100.0, pytest.approx(inputs.max_Tt7))


def test_pla_schedule_supports_collapsed_detent_and_rejects_out_of_range():
    sched = PlaSchedule(min_ab_pla=87.0)
    inputs = DesignInputs()
    assert sched.resolve(87.0, inputs) == ('dry', 3100.0, 0.0)
    mode, tt4, tt7 = sched.resolve(88.0, inputs)
    assert (mode, tt4) == ('wet', 3100.0)
    assert tt7 > sched.min_ab_Tt7

    for bad in (18.1, 30.9, 130.1, math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError):
            sched.resolve(bad, inputs)

    # Direct resolve() enforces schedule-to-DesignInputs compatibility
    with pytest.raises(ValueError, match='idle_Tt4'):
        PlaSchedule(idle_Tt4=3100.0).resolve(87.0, inputs)
    with pytest.raises(ValueError, match='min_ab_Tt7'):
        PlaSchedule().resolve(87.0, DesignInputs(max_Tt7=1800.0))


def test_quoted_scalar_pla_preserves_precision_at_schedule_boundaries():
    sched, inputs = PlaSchedule(), DesignInputs()
    near_ab = '92.4999999996'
    assert pla_axis(near_ab) == [92.4999999996]
    assert sched.resolve(pla_axis(near_ab)[0], inputs) == sched.resolve(92.4999999996, inputs)
    assert sched.resolve(pla_axis(near_ab)[0], inputs).mode == 'dry'

    below_idle = '30.9999999996'
    assert pla_axis(below_idle) == [30.9999999996]
    with pytest.raises(ValueError, match='flight idle'):
        RunConfig.model_validate({
            'sweep': {'mach': 0, 'alt': 0, 'dts': 0, 'pla': below_idle, 'out': 'deck'}
        })
    with pytest.raises(ValueError, match='flight idle'):
        RunConfig.model_validate({
            'sweep': {'mach': 0, 'alt': 0, 'dts': 0, 'pla': '30.9999999996,129.9999999996,33', 'out': 'deck'}
        })


def test_quoted_pla_range_preserves_upper_endpoint_at_schedule_boundary():
    values = pla_axis('31,92.4999999996,61.4999999996')
    assert values == [92.4999999996, 31.0]
    assert PlaSchedule().resolve(values[0], DesignInputs()).mode == 'dry'
    assert pla_axis('31.0000000004,130.0000000004,33') == [
        130.0000000004, 97.0, 64.0, 31.0000000004,
    ]


@pytest.mark.parametrize('kwargs', [
    {'idle_pla': 87.0, 'mil_pla': 87.0},
    {'mil_pla': 95.0, 'min_ab_pla': 92.5},
    {'min_ab_pla': 130.0, 'max_ab_pla': 130.0},
])
def test_pla_schedule_enforces_landmark_ordering(kwargs):
    with pytest.raises(ValidationError, match='PLA landmarks'):
        PlaSchedule(**kwargs)


def test_pla_axis_and_sweep_config_mutual_exclusion():
    assert pla_axis('31,130,33') == [130.0, 97.0, 64.0, 31.0]
    with pytest.raises(RangeError, match='descending'):
        axis([31.0, 87.0, 130.0], 'pla')
    with pytest.raises(RangeError, match='positive'):
        pla_axis('0')

    # Valid PLA sweep omits mode and throttle
    cfg = RunConfig.model_validate({
        'sweep': {'mach': 0, 'alt': 0, 'dts': 0, 'pla': [130, 87, 31], 'out': 'deck'}
    })
    assert cfg.sweep.pla == [130.0, 87.0, 31.0]
    assert cfg.sweep.mode is None and cfg.sweep.throttle is None

    # Mutually exclusive with throttle and mode
    with pytest.raises(ValidationError, match='mutually exclusive'):
        SweepConfig.model_validate(raw_sweep(pla=[130, 87]))
    with pytest.raises(ValidationError, match='mode cannot be combined with pla'):
        SweepConfig.model_validate({
            'mode': 'dry', 'mach': 0, 'alt': 0, 'dts': 0, 'pla': [87, 31], 'out': 'deck',
        })
    # Below flight idle rejected against schedule in RunConfig
    with pytest.raises(ValidationError, match='flight idle'):
        RunConfig.model_validate({
            'sweep': {'mach': 0, 'alt': 0, 'dts': 0, 'pla': [87, 18.1], 'out': 'deck'}
        })
    # Temperature-only YAML does not validate unused default PLA schedule temperatures
    temp_only = RunConfig.model_validate({
        'design': {'max_Tt7': 1800.0},
        'sweep': raw_sweep(),
    })
    assert temp_only.design.max_Tt7 == 1800.0
    # PLA YAML still rejects incompatible schedule temperatures
    with pytest.raises(ValidationError, match='min_ab_Tt7'):
        RunConfig.model_validate({
            'design': {'max_Tt7': 1800.0},
            'sweep': {'mach': 0, 'alt': 0, 'dts': 0, 'pla': [130, 87], 'out': 'deck'},
        })
