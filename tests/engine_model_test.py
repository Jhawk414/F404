"""Structural tests for the single-point cycle.

No solving here — these build the model and inspect what got wired, which
is enough to lock in the structural decisions that were paid for in
debugging time and are easy to undo by accident. Each runs in milliseconds.
"""
import numpy as np
import pytest

pytest.importorskip('pycycle', reason='requires f404[pycycle]')

import openmdao.api as om
import pycycle.api as pyc
from openmdao.utils.assert_utils import assert_check_partials
from pycycle.thermo.static_ps_resid import PsResid

from f404.engine_model import (
    DESIGN_BALANCE_BOUNDS,
    OD_BALANCE_BOUNDS,
    OD_UNCHECKED_LOWER,
    AugmentorControl,
    CombustionEfficiency,
    EfficientCombustor,
    MixedFlowTurbofan,
    NozzleSchedule,
    _BurnedFractionMix,
    saturated_balances,
)
from f404.sweep_utils import _scalar

DESIGN_BALANCES = {'W', 'BPR', 'FAR_core', 'hpt_PR', 'lpt_PR'}
OD_BALANCES = {'W', 'BPR', 'FAR_core', 'LP_Nmech', 'HP_Nmech'}


@pytest.fixture
def cycle():
    """Build (but don't solve) a DESIGN or off-design cycle."""
    def build(design=True, balance_bounds=None):
        prob = om.Problem()
        prob.model = MixedFlowTurbofan(
            design=design, thermo_method='TABULAR', balance_bounds=balance_bounds,
        )
        prob.setup()
        return prob.model
    return build


# ── Afterburner ───────────────────────────────────────────────────────────────

def test_design_uses_a_duct_for_the_afterburner(cycle):
    """Regression on 51c9bb6.

    A Combustor with its FAR *fixed* at zero is rank-deficient — every output
    equation collapses to a copy of its input — which crashed the OD linear
    solve at part-power dry conditions. DESIGN never lights, so it keeps a
    Duct; the OD Combustor gets a FAR_ab balance with a zero lower bound.
    """
    model = cycle(design=True)

    assert isinstance(model._get_subsystem('afterburner'), pyc.Duct)


def test_off_design_uses_a_combustor_for_the_afterburner(cycle):
    # One OD topology from dry to max AB (ADR-0002): when dry, the same
    # EfficientCombustor burns no fuel.
    model = cycle(design=False)

    assert isinstance(model._get_subsystem('afterburner'), EfficientCombustor)


@pytest.mark.parametrize('design, n_burners', [(True, 1), (False, 2)])
def test_performance_counts_only_the_burners_that_burn(cycle, design, n_burners):
    # DESIGN's Duct produces no Wfuel, so a Performance expecting two fuel
    # flows would be left with an unconnected input.
    model = cycle(design=design)

    assert model._get_subsystem('perf').options['num_burners'] == n_burners


# ── Balance sets ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize('design, expected, bounds', [
    (True, DESIGN_BALANCES, DESIGN_BALANCE_BOUNDS),
    (False, OD_BALANCES | {'FAR_ab'}, OD_BALANCE_BOUNDS),
])
def test_balance_set_matches_the_point_type(cycle, design, expected, bounds):
    # At DESIGN the turbine pressure ratios are solved and the spool speeds
    # are given; off-design it is the other way round. Mixing the two up
    # produces a model that is over- or under-determined.
    model = cycle(design=design)
    declared = set(model._get_subsystem('balance')._state_vars)

    assert declared == expected == set(bounds)


def test_saturated_balances_reports_all_bound_hits_and_skips_unchecked_and_nonfinite():
    state = {
        'DESIGN.balance.W': 200.0,
        'DESIGN.balance.BPR': 0.05,
        'DESIGN.balance.FAR_core': 0.025,
        'DESIGN.balance.hpt_PR': float('nan'),
        'DESIGN.balance.lpt_PR': float('inf'),
    }
    hits = saturated_balances(state, 'DESIGN', DESIGN_BALANCE_BOUNDS)
    assert hits == [('W', 200.0, 'upper', 200.0), ('BPR', 0.05, 'lower', 0.05)]

    dry_od = {
        'OD.balance.W': 144.0,
        'OD.balance.BPR': 0.75,
        'OD.balance.FAR_core': 0.025,
        'OD.balance.FAR_ab': 0.0,
        'OD.balance.LP_Nmech': 10000.0,
        'OD.balance.HP_Nmech': 14000.0,
    }
    assert saturated_balances(dry_od, 'OD', OD_BALANCE_BOUNDS,
                              unchecked_lower=OD_UNCHECKED_LOWER) == []


def test_far_ab_balance_reaches_zero_and_targets_the_augmentor_command(cycle):
    # When dry, aug_ctrl targets the augmentor inlet temperature, and the root
    # is FAR_ab = 0 exactly, on the bound.
    model = cycle(design=False)
    meta = model._get_subsystem('balance')._var_rel2meta['FAR_ab']

    assert _scalar(meta['lower']) == 0.
    assert model._conn_global_abs_in2out['balance.rhs:FAR_ab'] == 'aug_ctrl.Tt7'


@pytest.mark.parametrize('design', [True, False])
def test_both_points_take_the_augmentor_loss_from_aug_ctrl(cycle, design):
    model = cycle(design=design)

    assert model._conn_global_abs_in2out['afterburner.p_loss.dPqP'] == 'aug_ctrl.dPqP'


def test_mixed_flow_turbofan_accepts_per_instance_balance_bounds(cycle):
    custom = {**OD_BALANCE_BOUNDS, 'W': (10., 80.)}
    model = cycle(design=False, balance_bounds=custom)
    w_meta = model._get_subsystem('balance')._var_rel2meta['W']

    assert _scalar(w_meta['lower']) == 10.
    assert _scalar(w_meta['upper']) == 80.


@pytest.mark.parametrize('design, expected', [(False, True), (True, False)])
def test_only_off_design_schedules_the_nozzle_throat(cycle, design, expected):
    # DESIGN computes A8. OD scales it explicitly, with no Newton state.
    model = cycle(design=design)
    names = {s.name for s in model._subsystems_myproc}

    assert ('a8_sched' in names) is expected
    assert 'a8_ctrl' not in names
    if not design:
        assert model._conn_global_abs_in2out['balance.rhs:W'] == 'a8_sched.A8'


# ── Augmentor control and nozzle schedule ─────────────────────────────────────

def solve_component(comp, **inputs):
    prob = om.Problem()
    prob.model.add_subsystem('c', comp, promotes=['*'])
    prob.setup(force_alloc_complex=True)
    for name, value in inputs.items():
        prob.set_val(name, value)
    prob.run_model()
    return prob


def augmentor(**inputs):
    return solve_component(AugmentorControl(),
                           **{'Tt_in': 1500., 'MN_in': 0.446, 'gamma_in': 1.341, **inputs})


def kumar_q(g, m):
    return g / 2 * m**2 * (1 + (g - 1) / 2 * m**2) ** (-g / (g - 1))


def test_dry_augmentor_targets_its_inlet_and_carries_only_the_flameholder_loss():
    prob = augmentor(Tt7_cmd=0.)

    assert prob['Tt7'] == 1500.          # FAR_ab balance target = inlet
    assert prob['dPqP'] == pytest.approx(0.65 * kumar_q(1.341, 0.5 * 0.446))
    assert prob['dPqP'] == prob['dPqP_dry']


def test_flameholder_loss_is_about_two_percent_at_the_design_augmentor_inlet():
    # k_M * MN6 = 0.22, the RM12 rig's flameholder approach Mach, with
    # C_D 0.65 gives the 1-3% cold loss of the NASA flameholder rigs (#33).
    assert augmentor()['dPqP_dry'] == pytest.approx(0.021, abs=5e-4)


def test_lit_augmentor_adds_a_rayleigh_loss_proportional_to_heat_addition():
    prob = augmentor(Tt7_cmd=3600.)
    q = kumar_q(1.341, 0.5 * 0.446)

    assert prob['Tt7'] == 3600.
    assert prob['dPqP'] == pytest.approx(q * (0.65 + 1.0 * (3600. / 1500. - 1.)))
    assert prob['dPqP_dry'] == pytest.approx(q * 0.65)


@pytest.mark.filterwarnings('ignore::openmdao.utils.om_warnings.DerivativesWarning')
@pytest.mark.parametrize('Tt7_cmd', [0., 1500.5, 3600.])
def test_augmentor_partials_match_complex_step(Tt7_cmd):
    # The max() makes half the Tt7 partials zero on each side of light-off.
    prob = augmentor(Tt7_cmd=Tt7_cmd)

    assert_check_partials(prob.check_partials(method='cs', out_stream=None))


NOZZLE_DRY = dict(A8_dsn=187.75, W_in=144., W_out=144., Tt_in=1502., Tt_out=1502.,
                    R_in=53.35, R_out=53.35, gam_in=1.341, gam_out=1.341,
                    dPqP=0.021, dPqP_dry=0.021)
NOZZLE_WET = {**NOZZLE_DRY, 'W_out': 149.4, 'Tt_out': 3600., 'R_out': 53.4,
              'gam_out': 1.27, 'dPqP': 0.065}


def test_dry_nozzle_is_the_design_throat():
    assert solve_component(NozzleSchedule(), **NOZZLE_DRY)['A8'] == \
        pytest.approx(187.75, rel=1e-12)


def test_lit_nozzle_opens_to_pass_the_hotter_flow_at_the_same_pt6():
    # Roughly √(Tt7/Tt6) for the temperature, times the fuel mass, the loss
    # and the γ change: about 1.7x the dry throat at max AB.
    a8 = solve_component(NozzleSchedule(), **NOZZLE_WET)['A8']

    assert 1.6 * 187.75 < a8 < 1.8 * 187.75


@pytest.mark.parametrize('inputs', [NOZZLE_DRY, NOZZLE_WET], ids=['dry', 'wet'])
def test_nozzle_partials_match_complex_step(inputs):
    prob = solve_component(NozzleSchedule(), **inputs)

    assert_check_partials(prob.check_partials(method='cs', out_stream=None))


# ── Solver configuration ──────────────────────────────────────────────────────

def test_newton_raises_rather_than_returning_an_unconverged_state(cycle):
    """Regression on the false-convergence bug fixed in 51c9bb6.

    With err_on_non_converge off, Newton silently returns whatever
    bound-clipped or stalled state it landed in, and the sweep writes it to
    the deck as a converged row. That produced decks with Fn > 100,000 lbf.
    SweepRunner's guards are the second line of defence; this is the first.
    """
    model = cycle()

    assert model.nonlinear_solver.options['err_on_non_converge'] is True


def test_linesearch_defaults_to_no_backtracking(cycle):
    # ArmijoGoldsteinLS at maxiter=0 behaves like BoundsEnforceLS, skipping
    # Armijo's cost on the ~95% of points that converge without it.
    # SweepRunner raises maxiter only on a per-point retry.
    model = cycle()
    linesearch = model.nonlinear_solver.linesearch

    assert isinstance(linesearch, om.ArmijoGoldsteinLS)
    assert linesearch.options['maxiter'] == 0
    assert linesearch.options['bound_enforcement'] == 'scalar'


# ── F404 architecture ─────────────────────────────────────────────────────────

def test_no_low_pressure_compressor_in_the_flow_path(cycle):
    # The F404's LP spool is fan + LPT only. A stray LPC would change OPR
    # and quietly invalidate the whole deck.
    names = {s.name for s in cycle()._subsystems_myproc}

    assert 'lpc' not in names
    assert {'fan', 'hpc', 'burner', 'hpt', 'lpt', 'mixer', 'mixed_nozz'} <= names


def test_lp_shaft_carries_only_the_fan_and_the_lp_turbine(cycle):
    # num_ports must match the LPC-less architecture above: an extra port
    # would leave an unconnected torque input summing into the power balance.
    model = cycle()

    assert model._get_subsystem('lp_shaft').options['num_ports'] == 2
    assert model._get_subsystem('hp_shaft').options['num_ports'] == 2


@pytest.mark.parametrize('design, states', [
    (True, {'lp': 'lpt_PR', 'hp': 'hpt_PR'}),
    (False, {'lp': 'LP_Nmech', 'hp': 'HP_Nmech'}),
])
def test_shaft_balances_read_powers_net_of_extraction_and_losses(cycle, design, states):
    # pwr_in / pwr_out leave out HPX and fracLoss (#60).
    conns = cycle(design=design)._conn_global_abs_in2out
    for spool, state in states.items():
        assert conns[f'balance.lhs:{state}'] == f'{spool}_shaft.pwr_in_real'
        assert conns[f'balance.rhs:{state}'] == f'{spool}_shaft.pwr_out_real'


def test_both_cooling_bleeds_are_wired_to_their_turbines(cycle):
    # HPC interstage bleed cools the LPT, compressor discharge bleed cools
    # the HPT — losing either changes turbine work and the sizing with it.
    model = cycle()

    assert model._get_subsystem('hpc').options['bleed_names'] == ['cool1']
    assert model._get_subsystem('lpt').options['bleed_names'] == ['cool1']
    assert model._get_subsystem('bld3').options['bleed_names'] == ['cool3']
    assert model._get_subsystem('hpt').options['bleed_names'] == ['cool3']


def test_nozzle_is_convergent_divergent(cycle):
    # A mixed-flow augmented engine needs a CD nozzle to expand max-AB flow;
    # a convergent-only nozzle would cap thrust at the wet design point.
    model = cycle()

    assert model._get_subsystem('mixed_nozz').options['nozzType'] == 'CD'


def test_ps_resid_debug_print_is_silenced(capsys):
    comp = PsResid(mode='MN')
    state = {'gamma': np.array([-1.4]), 'R': np.array([287.]), 'Ts': np.array([300.]),
             'MN': np.array([0.5]), 'W': np.array([1.]), 'rho': np.array([1.])}
    comp._compute_outputs_MN(state)
    assert capsys.readouterr().out == ''


def test_combustion_efficiency_partials_match_complex_step():
    prob = om.Problem(reports=False)
    prob.model.add_subsystem('c', CombustionEfficiency())
    prob.setup(force_alloc_complex=True)
    for k, v in (('W', 95.), ('Pt', 80.), ('Tt', 1400.), ('W_ref', 100.),
                 ('Pt_ref', 100.), ('Tt_ref', 1500.), ('eta_ref', 0.90), ('B', 1.2)):
        prob[f'c.{k}'] = v
    prob.run_model()
    assert_check_partials(prob.check_partials(method='cs', out_stream=None), atol=1e-10, rtol=1e-10)


def test_burned_fraction_mix_partials_match_complex_step():
    prob = om.Problem(reports=False)
    prob.model.add_subsystem('c', _BurnedFractionMix(comp_size=1))
    prob.setup(force_alloc_complex=True)
    prob['c.W_in'] = 120.
    prob['c.comp_in'] = np.array([0.015])
    prob['c.FAR'] = 0.035
    prob['c.eff'] = 0.90
    prob['c.ht_in'] = 250.
    prob['c.fuel_h'] = -100.
    prob.run_model()
    assert_check_partials(prob.check_partials(method='cs', out_stream=None), atol=1e-10, rtol=1e-10)


def test_efficient_combustor_rejects_non_tabular_thermo():
    prob = om.Problem(reports=False)
    prob.model.add_subsystem('c', EfficientCombustor(
        design=True, thermo_method='CEA', thermo_data=pyc.species_data.janaf,
        fuel_type='Jet-A(g)',
    ))
    with pytest.raises(ValueError, match="only supports thermo_method='TABULAR'"):
        prob.setup()


def test_efficient_combustor_unit_eff_matches_pyc_combustor():
    class _Rig(pyc.Cycle):
        def initialize(self):
            super().initialize()
            self.options.declare('comb_cls')

        def setup(self):
            self.options['thermo_method'] = 'TABULAR'
            self.options['thermo_data'] = pyc.AIR_JETA_TAB_SPEC
            self.add_subsystem('fs', pyc.FlowStart())
            self.add_subsystem('comb', self.options['comb_cls'](fuel_type='FAR'))
            self.pyc_connect_flow('fs.Fl_O', 'comb.Fl_I')
            super().setup()

    def solve_with(cls):
        prob = om.Problem(reports=False)
        prob.model = _Rig(design=True, comb_cls=cls)
        prob.setup()
        prob.set_val('fs.W', 100., units='lbm/s')
        prob.set_val('fs.P', 100., units='psi')
        prob.set_val('fs.T', 1000., units='degR')
        prob.set_val('fs.MN', 0.3)
        prob.set_val('comb.Fl_I:FAR', 0.025)
        prob.set_val('comb.dPqP', 0.04)
        prob.set_val('comb.MN', 0.1)
        if cls is EfficientCombustor:
            prob.set_val('comb.eff', 1.0)
        prob.run_model()
        return {k: _scalar(prob.get_val(f'comb.{k}')) for k in (
            'Wfuel', 'Wout', 'Fl_O:tot:T', 'Fl_O:tot:P', 'Fl_O:tot:h',
        )}

    ref = solve_with(pyc.Combustor)
    eff1 = solve_with(EfficientCombustor)
    for k in ref:
        assert eff1[k] == pytest.approx(ref[k], rel=1e-12, abs=1e-12), k


@pytest.mark.slow
def test_efficiency_unit_reproduces_ideal_and_lower_eff_raises_fuel():
    from f404 import DesignInputs, design, run_point
    base = design(DesignInputs(burner_eff_ref=1.0, ab_eff_ref=1.0), solver='pycycle')
    nom = design(solver='pycycle')
    r_base_dry = run_point(base, mode='dry', alt=0., mach=0.001, dts=0., throttle=3100.)
    r_nom_dry = run_point(nom, mode='dry', alt=0., mach=0.001, dts=0., throttle=3100.)
    assert r_base_dry['FAR_ab'] == pytest.approx(0.0, abs=1e-15)
    assert r_nom_dry['FAR_ab'] == pytest.approx(0.0, abs=1e-15)
    assert r_nom_dry['Wf_core'] > r_base_dry['Wf_core']
    assert r_nom_dry['TSFC'] > r_base_dry['TSFC']

    r_base_wet = run_point(base, mode='wet', alt=0., mach=0.001, dts=0., throttle=3584.20)
    r_nom_wet = run_point(nom, mode='wet', alt=0., mach=0.001, dts=0., throttle=3584.20)
    assert r_nom_wet['Wf_ab'] > r_base_wet['Wf_ab']
    assert r_nom_wet['TSFC'] > r_base_wet['TSFC']
    assert r_nom_wet['eta_ab'] == pytest.approx(0.90, abs=1e-3)
