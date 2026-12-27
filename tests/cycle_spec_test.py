"""Tests for the multi-topology CycleSpec contract (ADR-0010, #82).

Includes fast unit tests for validation, command dispatch, linesearch-less
Newton solvers, custom-schema all-failed Decks, mode/PLA validation, and
``compare_decks()`` on non-F404 ``*_cmd`` columns, plus slow integration
proofs wrapping vendored ``example_cycles/simple_turbojet.py`` and
``example_cycles/high_bypass_turbofan.py`` without modifying them.
"""
import importlib.util
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pytest

pytest.importorskip('pycycle', reason='requires f404[pycycle]')

import openmdao.api as om
import pycycle.api as pyc
from pydantic import PositiveFloat

from f404 import (
    CORE_DECK_COLUMNS,
    F404_CYCLE,
    Deck,
    DesignInputs,
    ODCommand,
    design,
    run_point,
    sweep,
    validate_cycle_spec,
)
from f404.compare_decks import compare_decks, match_key
from f404.config import Efficiency, PressureRatio, StrictModel
from f404.engine_model import _scalar
from f404.problems import Engine
from f404.sweep_utils import STATIC_MN, SweepRunner


def _load_example_cycle(filename, class_name):
    path = Path(__file__).resolve().parents[1] / 'example_cycles' / filename
    spec = importlib.util.spec_from_file_location(f'_example_{path.stem}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, class_name)


Turbojet = _load_example_cycle('simple_turbojet.py', 'Turbojet')
HBTF = _load_example_cycle('high_bypass_turbofan.py', 'HBTF')


# ── Simple turbojet adapter (single spool, thrust-driven OD, no linesearch) ───


class TurbojetInputs(StrictModel):
    fn_target: PositiveFloat = 11800.0
    t4_target: PositiveFloat = 2370.0
    comp_PR: PressureRatio = 13.5
    comp_eff: Efficiency = 0.83
    turb_eff: Efficiency = 0.86
    Nmech: PositiveFloat = 8070.0


class SingleODTurbojet(pyc.MPCycle):
    od_pt = 'OD'

    def setup(self):
        self.pyc_add_pnt('DESIGN', Turbojet())
        self.set_input_defaults('DESIGN.Nmech', 8070.0, units='rpm')
        self.set_input_defaults('DESIGN.inlet.MN', 0.60)
        self.set_input_defaults('DESIGN.comp.MN', 0.020)
        self.set_input_defaults('DESIGN.burner.MN', 0.020)
        self.set_input_defaults('DESIGN.turb.MN', 0.4)

        self.pyc_add_cycle_param('burner.dPqP', 0.03)
        self.pyc_add_cycle_param('nozz.Cv', 0.99)

        self.pyc_add_pnt(self.od_pt, Turbojet(design=False))
        self.pyc_use_default_des_od_conns()
        self.pyc_connect_des_od('nozz.Throat:stat:area', 'balance.rhs:W')
        super().setup()


class SimpleTurbojetSpec:
    name = 'simple_turbojet'
    inputs_model = TurbojetInputs
    schedules_model = None
    modes = ('dry',)
    supports_pla = False
    design_input_paths = MappingProxyType({
        'fn_target': ('DESIGN.balance.Fn_target', 'lbf'),
        't4_target': ('DESIGN.balance.T4_target', 'degR'),
        'comp_PR': ('DESIGN.comp.PR', None),
        'comp_eff': ('DESIGN.comp.eff', None),
        'turb_eff': ('DESIGN.turb.eff', None),
        'Nmech': ('DESIGN.Nmech', 'rpm'),
    })
    od_columns = MappingProxyType({
        'Fn': ('perf.Fn', 'lbf'),
        'Fg': ('perf.Fg', 'lbf'),
        'TSFC': ('perf.TSFC', None),
        'W': ('balance.W', 'lbm/s'),
        'OPR': ('perf.OPR', None),
        'T4': ('burner.Fl_O:tot:T', 'degR'),
        'Nmech': ('balance.Nmech', 'rpm'),
        'A8': ('nozz.Throat:stat:area', 'inch**2'),
    })
    design_columns = MappingProxyType({
        'Fn': ('perf.Fn', 'lbf'),
        'Fg': ('perf.Fg', 'lbf'),
        'TSFC': ('perf.TSFC', None),
        'W': ('balance.W', 'lbm/s'),
        'OPR': ('perf.OPR', None),
        'T4': ('burner.Fl_O:tot:T', 'degR'),
        'Nmech': ('Nmech', 'rpm'),
        'A8': ('nozz.Throat:stat:area', 'inch**2'),
    })
    od_unchecked_lower = frozenset()

    def design_bounds(self, inputs):
        return {}

    def od_bounds(self, inputs):
        return {'Nmech': (500.0, None)}

    def build_model(self, inputs, design_bounds, od_bounds):
        return SingleODTurbojet()

    def apply_design_inputs(self, prob, inputs, design_bounds):
        prob.set_val('DESIGN.fc.alt', 0.0, units='ft')
        prob.set_val('DESIGN.fc.MN', STATIC_MN)
        for field, (path, units) in self.design_input_paths.items():
            prob.set_val(path, getattr(inputs, field), units=units)
        prob['DESIGN.balance.FAR'] = 0.0175506829934
        prob['DESIGN.balance.W'] = 168.453135137
        prob['DESIGN.balance.turb_PR'] = 4.46138725662
        prob['DESIGN.fc.balance.Pt'] = 14.6955113159
        prob['DESIGN.fc.balance.Tt'] = 518.665288153

    def apply_od_inputs(self, prob, od_pt, inputs, od_bounds):
        prob.set_val(f'{od_pt}.fc.alt', 0.0, units='ft')
        prob.set_val(f'{od_pt}.fc.dTs', 0.0, units='degR')
        prob.set_val(f'{od_pt}.fc.MN', STATIC_MN)
        prob.set_val(f'{od_pt}.balance.Fn_target', inputs.fn_target, units='lbf')
        prob[f'{od_pt}.balance.W'] = 166.073
        prob[f'{od_pt}.balance.FAR'] = 0.01680
        prob[f'{od_pt}.balance.Nmech'] = 8197.38
        prob[f'{od_pt}.fc.balance.Pt'] = 14.6955
        prob[f'{od_pt}.fc.balance.Tt'] = 518.665
        prob[f'{od_pt}.turb.PR'] = 4.4614

    def prepare_anchor(self, prob, od_pt, inputs, *, verbose=False):
        return None

    def home(self, inputs, mode, schedules=None):
        return {'MN': STATIC_MN, 'alt': 0.0, 'dTs': 0.0, 'power': float(inputs.fn_target)}

    def default_throttle(self, inputs, mode):
        return [float(inputs.fn_target), float(inputs.fn_target) - 1800.0]

    def bridge_threshold(self, inputs, mode, schedules=None):
        return {'alt': 5000.0, 'dTs': 30.0, 'power': 1500.0, 'MN': 0.25}

    def input_columns(self, mode):
        return ['mode', 'converged', 'alt', 'dTs', 'MN', 'Fn_cmd']

    def power_axis_meta(self, mode):
        return ('Fn', 'lbf')

    def resolve_command(self, power, inputs, mode, schedules=None):
        fn = float(power)
        return ODCommand(
            mode='dry',
            writes=(('balance.Fn_target', fn, 'lbf'),),
            targets=(('perf.Fn', fn, 'lbf', 10.0),),
            row_fields={'Fn_cmd': fn},
        )


SIMPLE_TURBOJET_CYCLE = SimpleTurbojetSpec()


# ── High-bypass turbofan adapter (cruise design, CEA, splitter, dual nozzles) ─


class HBTFInputs(StrictModel):
    fn_target: PositiveFloat = 5900.0
    t4_target: PositiveFloat = 2857.0
    fan_PR: PressureRatio = 1.685
    fan_eff: Efficiency = 0.8948
    lpc_PR: PressureRatio = 1.935
    lpc_eff: Efficiency = 0.9243
    hpc_PR: PressureRatio = 9.369
    hpc_eff: Efficiency = 0.8707
    hpt_eff: Efficiency = 0.8888
    lpt_eff: Efficiency = 0.8996
    bpr: PositiveFloat = 5.105


class SingleODHBTF(pyc.MPCycle):
    od_pt = 'OD'

    def setup(self):
        self.pyc_add_pnt('DESIGN', HBTF(thermo_method='CEA'))
        self.set_input_defaults('DESIGN.inlet.MN', 0.751)
        self.set_input_defaults('DESIGN.fan.MN', 0.4578)
        self.set_input_defaults('DESIGN.splitter.BPR', 5.105)
        self.set_input_defaults('DESIGN.splitter.MN1', 0.3104)
        self.set_input_defaults('DESIGN.splitter.MN2', 0.4518)
        self.set_input_defaults('DESIGN.duct4.MN', 0.3121)
        self.set_input_defaults('DESIGN.lpc.MN', 0.3059)
        self.set_input_defaults('DESIGN.duct6.MN', 0.3563)
        self.set_input_defaults('DESIGN.hpc.MN', 0.2442)
        self.set_input_defaults('DESIGN.bld3.MN', 0.3000)
        self.set_input_defaults('DESIGN.burner.MN', 0.1025)
        self.set_input_defaults('DESIGN.hpt.MN', 0.3650)
        self.set_input_defaults('DESIGN.duct11.MN', 0.3063)
        self.set_input_defaults('DESIGN.lpt.MN', 0.4127)
        self.set_input_defaults('DESIGN.duct13.MN', 0.4463)
        self.set_input_defaults('DESIGN.byp_bld.MN', 0.4489)
        self.set_input_defaults('DESIGN.duct15.MN', 0.4589)
        self.set_input_defaults('DESIGN.LP_Nmech', 4666.1, units='rpm')
        self.set_input_defaults('DESIGN.HP_Nmech', 14705.7, units='rpm')

        self.pyc_add_cycle_param('inlet.ram_recovery', 0.9990)
        self.pyc_add_cycle_param('duct4.dPqP', 0.0048)
        self.pyc_add_cycle_param('duct6.dPqP', 0.0101)
        self.pyc_add_cycle_param('burner.dPqP', 0.0540)
        self.pyc_add_cycle_param('duct11.dPqP', 0.0051)
        self.pyc_add_cycle_param('duct13.dPqP', 0.0107)
        self.pyc_add_cycle_param('duct15.dPqP', 0.0149)
        self.pyc_add_cycle_param('core_nozz.Cv', 0.9933)
        self.pyc_add_cycle_param('byp_bld.bypBld:frac_W', 0.005)
        self.pyc_add_cycle_param('byp_nozz.Cv', 0.9939)
        self.pyc_add_cycle_param('hpc.cool1:frac_W', 0.050708)
        self.pyc_add_cycle_param('hpc.cool1:frac_P', 0.5)
        self.pyc_add_cycle_param('hpc.cool1:frac_work', 0.5)
        self.pyc_add_cycle_param('hpc.cool2:frac_W', 0.020274)
        self.pyc_add_cycle_param('hpc.cool2:frac_P', 0.55)
        self.pyc_add_cycle_param('hpc.cool2:frac_work', 0.5)
        self.pyc_add_cycle_param('bld3.cool3:frac_W', 0.067214)
        self.pyc_add_cycle_param('bld3.cool4:frac_W', 0.101256)
        self.pyc_add_cycle_param('hpc.cust:frac_P', 0.5)
        self.pyc_add_cycle_param('hpc.cust:frac_work', 0.5)
        self.pyc_add_cycle_param('hpc.cust:frac_W', 0.0445)
        self.pyc_add_cycle_param('hpt.cool3:frac_P', 1.0)
        self.pyc_add_cycle_param('hpt.cool4:frac_P', 0.0)
        self.pyc_add_cycle_param('lpt.cool1:frac_P', 1.0)
        self.pyc_add_cycle_param('lpt.cool2:frac_P', 0.0)
        self.pyc_add_cycle_param('hp_shaft.HPX', 250.0, units='hp')

        self.pyc_add_pnt(self.od_pt, HBTF(design=False, thermo_method='CEA', throttle_mode='T4'))
        self.pyc_use_default_des_od_conns()
        self.pyc_connect_des_od('core_nozz.Throat:stat:area', 'balance.rhs:W')
        self.pyc_connect_des_od('byp_nozz.Throat:stat:area', 'balance.rhs:BPR')
        super().setup()


class HBTFSpec:
    name = 'high_bypass_turbofan'
    inputs_model = HBTFInputs
    schedules_model = None
    modes = ('dry',)
    supports_pla = False
    design_input_paths = MappingProxyType({
        'fn_target': ('DESIGN.Fn_DES', 'lbf'),
        't4_target': ('DESIGN.T4_MAX', 'degR'),
        'fan_PR': ('DESIGN.fan.PR', None),
        'fan_eff': ('DESIGN.fan.eff', None),
        'lpc_PR': ('DESIGN.lpc.PR', None),
        'lpc_eff': ('DESIGN.lpc.eff', None),
        'hpc_PR': ('DESIGN.hpc.PR', None),
        'hpc_eff': ('DESIGN.hpc.eff', None),
        'hpt_eff': ('DESIGN.hpt.eff', None),
        'lpt_eff': ('DESIGN.lpt.eff', None),
        'bpr': ('DESIGN.splitter.BPR', None),
    })
    od_columns = MappingProxyType({
        'Fn': ('perf.Fn', 'lbf'),
        'Fg': ('perf.Fg', 'lbf'),
        'TSFC': ('perf.TSFC', None),
        'W': ('balance.W', 'lbm/s'),
        'OPR': ('perf.OPR', None),
        'BPR': ('splitter.BPR', None),
        'T4': ('burner.Fl_O:tot:T', 'degR'),
        'A8_core': ('core_nozz.Throat:stat:area', 'inch**2'),
        'A8_byp': ('byp_nozz.Throat:stat:area', 'inch**2'),
    })
    design_columns = od_columns
    od_unchecked_lower = frozenset()

    def design_bounds(self, inputs):
        return {}

    def od_bounds(self, inputs):
        return {'W': (10.0, 1000.0), 'BPR': (2.0, 10.0)}

    def build_model(self, inputs, design_bounds, od_bounds):
        return SingleODHBTF()

    def apply_design_inputs(self, prob, inputs, design_bounds):
        prob.set_val('DESIGN.fc.alt', 35000.0, units='ft')
        prob.set_val('DESIGN.fc.MN', 0.8)
        for field, (path, units) in self.design_input_paths.items():
            prob.set_val(path, getattr(inputs, field), units=units)
        prob['DESIGN.balance.FAR'] = 0.025
        prob['DESIGN.balance.W'] = 100.0
        prob['DESIGN.balance.lpt_PR'] = 4.0
        prob['DESIGN.balance.hpt_PR'] = 3.0
        prob['DESIGN.fc.balance.Pt'] = 5.2
        prob['DESIGN.fc.balance.Tt'] = 440.0

    def apply_od_inputs(self, prob, od_pt, inputs, od_bounds):
        prob.set_val(f'{od_pt}.fc.alt', 35000.0, units='ft')
        prob.set_val(f'{od_pt}.fc.dTs', 0.0, units='degR')
        prob.set_val(f'{od_pt}.fc.MN', 0.8)
        prob.set_val(f'{od_pt}.T4_MAX', inputs.t4_target, units='degR')
        prob[f'{od_pt}.balance.FAR'] = 0.02467
        prob[f'{od_pt}.balance.W'] = 300.0
        prob[f'{od_pt}.balance.BPR'] = inputs.bpr
        prob[f'{od_pt}.balance.lp_Nmech'] = 5000.0
        prob[f'{od_pt}.balance.hp_Nmech'] = 15000.0
        prob[f'{od_pt}.hpt.PR'] = 3.0
        prob[f'{od_pt}.lpt.PR'] = 4.0
        prob[f'{od_pt}.fan.map.RlineMap'] = 2.0
        prob[f'{od_pt}.lpc.map.RlineMap'] = 2.0
        prob[f'{od_pt}.hpc.map.RlineMap'] = 2.0

    def prepare_anchor(self, prob, od_pt, inputs, *, verbose=False):
        return None

    def home(self, inputs, mode, schedules=None):
        return {'MN': 0.8, 'alt': 35000.0, 'dTs': 0.0, 'power': float(inputs.t4_target)}

    def default_throttle(self, inputs, mode):
        return [float(inputs.t4_target), float(inputs.t4_target) - 100.0]

    def bridge_threshold(self, inputs, mode, schedules=None):
        return {'alt': 5000.0, 'dTs': 30.0, 'power': 150.0, 'MN': 0.25}

    def input_columns(self, mode):
        return ['mode', 'converged', 'alt', 'dTs', 'MN', 'T4_cmd']

    def power_axis_meta(self, mode):
        return ('T4', 'R')

    def resolve_command(self, power, inputs, mode, schedules=None):
        t4 = float(power)
        return ODCommand(
            mode='dry',
            writes=(('T4_MAX', t4, 'degR'),),
            targets=(('burner.Fl_O:tot:T', t4, 'degR', 5.0),),
            row_fields={'T4_cmd': t4},
        )


HBTF_CYCLE = HBTFSpec()


# ── Fast unit tests ───────────────────────────────────────────────────────────


def test_validate_cycle_spec_accepts_all_specs():
    for spec in (F404_CYCLE, SIMPLE_TURBOJET_CYCLE, HBTF_CYCLE):
        validate_cycle_spec(spec)


def test_validate_cycle_spec_rejects_missing_core_columns():
    class BadCols(SimpleTurbojetSpec):
        od_columns = MappingProxyType({'Fn': ('perf.Fn', 'lbf')})

    with pytest.raises(ValueError, match='missing required core column'):
        validate_cycle_spec(BadCols())


def test_validate_cycle_spec_rejects_invalid_models_and_modes():
    class BadInputs(SimpleTurbojetSpec):
        inputs_model = dict

    class BadModes(SimpleTurbojetSpec):
        modes = ()

    class BadColSpec(SimpleTurbojetSpec):
        od_columns = MappingProxyType({
            'Fn': ('perf.Fn', 'lbf'),
            'Fg': ('perf.Fg', 'lbf'),
            'TSFC': ('perf.TSFC', None),
            'W': ('balance.W', 'lbm/s'),
            'OPR': 123,
        })

    with pytest.raises(TypeError, match='BaseModel subclass'):
        validate_cycle_spec(BadInputs())
    with pytest.raises(ValueError, match='non-empty tuple'):
        validate_cycle_spec(BadModes())
    with pytest.raises(TypeError, match='tuple or callable'):
        validate_cycle_spec(BadColSpec())


def test_design_rejects_schedules_when_cycle_has_none():
    with pytest.raises(ValueError, match='does not accept schedules'):
        design(cycle=SIMPLE_TURBOJET_CYCLE, schedules={'foo': 1}, solver='pycycle')


def test_sweep_rejects_pla_on_non_pla_cycle():
    stub = Engine(
        _prob=None, inputs=TurbojetInputs(), anchor=None,
        schedules=None, cycle=SIMPLE_TURBOJET_CYCLE,
    )
    with pytest.raises(ValueError, match='does not support PLA'):
        sweep(stub, pla=[90.0])


def test_sweep_rejects_invalid_mode_on_single_mode_cycle():
    stub = Engine(
        _prob=None, inputs=TurbojetInputs(), anchor=None,
        schedules=None, cycle=SIMPLE_TURBOJET_CYCLE,
    )
    with pytest.raises(ValueError, match=r"mode must be one of \('dry',\)"):
        sweep(stub, mode='wet')


def test_sweep_runner_handles_linesearch_none_and_all_failed_custom_schema():
    class BareSolver:
        def __init__(self):
            self.options = {'maxiter': 50}
            self.linesearch = None

    class BareSub:
        def __init__(self):
            self.nonlinear_solver = BareSolver()
            self._vec = np.zeros(1)

        def _outputs(self):
            return self._vec

    class BareOutputs:
        def __init__(self):
            self._vec = np.zeros(1)

        def asarray(self):
            return self._vec

    class BareProb:
        def __init__(self):
            self.values = {}
            self.sub = BareSub()
            self.sub._outputs = BareOutputs()
            self.model = type('M', (), {'od_pt': 'OD', '_get_subsystem': lambda _self, _pt: self.sub})()

        def set_val(self, key, val, units=None):
            self.values[key] = val

        def get_val(self, key, units=None):
            return np.array([self.values[key]])

        def run_model(self):
            raise om.AnalysisError('forced failure')

    prob = BareProb()
    runner = SweepRunner(
        prob,
        od_pt='OD',
        command=lambda p: ODCommand(
            mode='dry',
            writes=(('balance.Fn_target', p, 'lbf'),),
            targets=(('perf.Fn', p, 'lbf', 10.0),),
            row_fields={'Fn_cmd': p},
        ),
        bounds={},
        od_columns={'Fn': ('perf.Fn', 'lbf'), 'Fg': ('perf.Fg', 'lbf'),
                    'TSFC': ('perf.TSFC', None), 'W': ('balance.W', 'lbm/s'),
                    'OPR': ('perf.OPR', None)},
        input_columns=['mode', 'converged', 'alt', 'dTs', 'MN', 'Fn_cmd'],
        verbose=False,
    )
    deck = runner.run_sweep([{'MN': STATIC_MN, 'alt': 0.0, 'dTs': 0.0, 'power': 10000.0}])
    assert len(deck) == 1
    assert deck['converged'][0] == False  # noqa: E712
    assert deck['Fn_cmd'].dtype == np.float64
    assert deck['Fn'].dtype == np.float64
    assert np.isnan(deck['Fn'][0])
    assert deck['failure'][0] == 'AnalysisError'


def test_compare_decks_matches_non_f404_cmd_columns():
    cols = ['mode', 'converged', 'alt', 'dTs', 'MN', 'Fn_cmd', 'Fn', 'TSFC', 'failure']
    base = Deck.from_rows(
        [{'mode': 'dry', 'converged': True, 'alt': 0.0, 'dTs': 0.0,
          'MN': 0.001, 'Fn_cmd': 10000.0, 'Fn': 10000.0, 'TSFC': 0.80, 'failure': None}],
        columns=cols,
    )
    new = Deck.from_rows(
        [{'mode': 'dry', 'converged': True, 'alt': 0.0, 'dTs': 0.0,
          'MN': 0.001, 'Fn_cmd': 10000.0, 'Fn': 10000.0, 'TSFC': 0.84, 'failure': None}],
        columns=cols,
    )
    assert match_key(base) == ['mode', 'alt', 'dTs', 'MN', 'Fn_cmd']
    table, points = compare_decks(base, new)
    assert not any(points.values())
    tsfc_row = next(r for r in table if r['column'] == 'TSFC')
    assert tsfc_row['kind'] == '%'
    assert tsfc_row['max_abs'] == pytest.approx(5.0)


def test_f404_design_columns_extract_cleanly(engine):
    from f404.cycle_spec import extract_columns

    row = extract_columns(engine.prob, 'DESIGN', F404_CYCLE.design_columns)
    assert set(CORE_DECK_COLUMNS).issubset(row)
    assert row['FAR_ab'] == 0.0
    assert row['Wf_ab'] == 0.0
    assert row['LP_Nmech'] == pytest.approx(DesignInputs().LP_Nmech)
    assert row['HP_Nmech'] == pytest.approx(DesignInputs().HP_Nmech)
    assert row['OPR'] == pytest.approx(
        _scalar(engine.prob['DESIGN.fan.PR'] * engine.prob['DESIGN.hpc.PR'])
    )


def test_extract_columns_accepts_length_one_array_from_callable():
    from f404.cycle_spec import extract_columns

    row = extract_columns(None, 'OD', {'Fn': lambda _prob, _pt: np.array([1234.5])})
    assert isinstance(row['Fn'], float)
    assert row['Fn'] == 1234.5


# ── Slow multi-topology integration proofs ────────────────────────────────────


@pytest.mark.slow
def test_simple_turbojet_design_run_point_and_sweep(tmp_path):
    eng = design(cycle=SIMPLE_TURBOJET_CYCLE, solver='pycycle')
    assert eng.cycle is SIMPLE_TURBOJET_CYCLE
    assert eng.schedules is None

    # Single-mode cycle allows omitting mode=.
    pt = run_point(eng, alt=0.0, mach=STATIC_MN, dts=0.0, throttle=10000.0)
    assert pt['converged'] is True
    assert pt['Fn_cmd'] == pytest.approx(10000.0)
    assert pt['Fn'] == pytest.approx(10000.0, abs=10.0)
    for col in CORE_DECK_COLUMNS:
        assert np.isfinite(pt[col])

    dk = sweep(
        eng, mach=[STATIC_MN], alt=[0.0], dts=[0.0],
        throttle=[11800.0, 10000.0], out_dir=tmp_path,
    )
    assert len(dk) == 2
    assert bool(np.all(dk['converged']))
    assert list(dk.columns[:6]) == ['mode', 'converged', 'alt', 'dTs', 'MN', 'Fn_cmd']
    for col in CORE_DECK_COLUMNS:
        assert col in dk and np.all(np.isfinite(dk[col]))

    reloaded = Deck.read_csv(tmp_path / 'cycle_deck_dry.csv')
    table, points = compare_decks(dk, reloaded)
    assert not any(points.values())
    assert float(np.max(table['max_abs'])) == 0.0


@pytest.mark.slow
def test_high_bypass_turbofan_design_run_point_and_sweep(tmp_path):
    eng = design(cycle=HBTF_CYCLE, solver='pycycle')
    assert eng.cycle is HBTF_CYCLE
    assert eng.schedules is None

    pt = run_point(eng, alt=35000.0, mach=0.8, dts=0.0, throttle=2757.0)
    assert pt['converged'] is True
    assert pt['T4_cmd'] == pytest.approx(2757.0)
    assert pt['T4'] == pytest.approx(2757.0, abs=5.0)
    assert pt['BPR'] > 4.0
    assert pt['A8_core'] > 0.0 and pt['A8_byp'] > 0.0
    for col in CORE_DECK_COLUMNS:
        assert np.isfinite(pt[col])

    dk = sweep(
        eng, mach=[0.8], alt=[35000.0], dts=[0.0],
        throttle=[2857.0, 2757.0], out_dir=tmp_path,
    )
    assert len(dk) == 2
    assert bool(np.all(dk['converged']))
    assert list(dk.columns[:6]) == ['mode', 'converged', 'alt', 'dTs', 'MN', 'T4_cmd']
    for col in (*CORE_DECK_COLUMNS, 'BPR', 'A8_core', 'A8_byp'):
        assert col in dk and np.all(np.isfinite(dk[col]))

    reloaded = Deck.read_csv(tmp_path / 'cycle_deck_dry.csv')
    table, points = compare_decks(dk, reloaded)
    assert not any(points.values())
    assert float(np.max(table['max_abs'])) == 0.0
