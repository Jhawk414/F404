from collections.abc import Mapping
import math

import numpy as np
import openmdao.api as om

import pycycle.api as pyc
from pycycle.element_base import Element
from pycycle.elements.duct import PressureLoss
from pycycle.flow_in import FlowIn
from pycycle.passthrough import PassThrough
from pycycle.thermo import static_ps_resid
from pycycle.thermo.thermo import Thermo, ThermoAdd

from f404.gas_table import load_f404_gas_table

# PsResid prints whenever Newton tries a non-physical state (gamma*R*Ts < 0).
# SweepRunner already detects those, so shadow print() in that module only.
static_ps_resid.print = lambda *args, **kwargs: None

# BalanceComp state bounds: single source of truth for MixedFlowTurbofan setup
# and post-solve saturation checks (ADR-0007, #57).
DESIGN_BALANCE_BOUNDS = {
    'W':        (25.,   200.),
    'BPR':      (0.05,  3.0),
    'FAR_core': (1e-4,  None),
    'hpt_PR':   (1.001, 5.0),
    'lpt_PR':   (1.001, 6.0),
}

OD_BALANCE_BOUNDS = {
    # 350 lbm/s leaves >50% headroom above the cold M0.95 peak (~230.4 dry,
    # ~230.6 wet lbm/s; #38). saturated_balances() sizes its 1% band from the
    # full width, giving guards at 25-28.25 and 346.75-350 lbm/s.
    'W':        (25.,   350.),
    'BPR':      (0.05,  4.0),
    'FAR_core': (1e-4,  0.06),
    # Lower bound 0 is the dry solution, not saturation; a wet point pinned
    # there misses its Tt7 target and fails _target_met instead.
    'FAR_ab':   (0.,    0.06),
    'LP_Nmech': (500.,  None),
    'HP_Nmech': (500.,  None),
}

OD_UNCHECKED_LOWER = frozenset({'FAR_ab'})

# Fraction of bound width within which a state is considered saturated.
BOUND_TOL_FRAC = 0.01


def _scalar(value):
    """Collapse an OpenMDAO length-1 array or scalar to a plain Python float."""
    return float(np.asarray(value).item())


def saturated_balances(prob, pt, bounds, *, unchecked_lower=(), tol_frac=BOUND_TOL_FRAC):
    """Return ``(name, val, side, bound)`` for each balance state at/near a bound."""
    hits = []
    for name, (lo, hi) in bounds.items():
        val = _scalar(prob[f'{pt}.balance.{name}'])
        if not math.isfinite(val):
            continue
        check_lo = None if name in unchecked_lower else lo
        if check_lo is not None and hi is not None:
            tol = tol_frac * (hi - check_lo)
            if val < check_lo + tol:
                hits.append((name, val, 'lower', check_lo))
            elif val > hi - tol:
                hits.append((name, val, 'upper', hi))
        elif check_lo is not None:
            if val < check_lo * (1.0 + tol_frac):
                hits.append((name, val, 'lower', check_lo))
        elif hi is not None and val > hi * (1.0 - tol_frac):
            hits.append((name, val, 'upper', hi))
    return hits


def _dynamic_head(g, m):
    """Kumar (1980) Eq. 13: q/Pt at Mach ``m``, and its partials in g and m."""
    x = 1. + 0.5 * (g - 1.) * m**2
    e = -g / (g - 1.)
    q = 0.5 * g * m**2 * x**e
    dq_dm = g * m * x**e * (1. - 0.5 * g * m**2 / x)
    dq_dg = q * (1. / g + np.log(x) / (g - 1.)**2 - 0.5 * g * m**2 / ((g - 1.) * x))
    return q, dq_dg, dq_dm


def _flow_function(g):
    """Choked flow function Γ(γ) = √γ·(2/(γ+1))^((γ+1)/(2(γ−1))), and d ln Γ/dγ."""
    r = 2. / (g + 1.)
    gam = np.sqrt(g) * r**((g + 1.) / (2. * (g - 1.)))
    dln = 0.5 / g - np.log(r) / (g - 1.)**2 - 0.5 / (g - 1.)
    return gam, dln


class AugmentorControl(om.ExplicitComponent):
    """Afterburner command and pressure loss for one OD topology, dry to max AB.

    ``Tt7_cmd`` at or below the augmentor inlet temperature ``Tt_in`` (Tt6)
    means dry, so 0 is the usual dry command.

    - ``Tt7 = max(Tt7_cmd, Tt_in)`` is the FAR_ab balance target. When dry, it
      drives FAR_ab to its lower bound of exactly 0, and the Combustor is a Duct.
    - ``dPqP = q * (CD + eta * (tau - 1))``, ``tau = Tt7 / Tt_in``: a
      flameholder drag loss plus a Rayleigh (momentum) loss that is 0 dry.
      ``q`` is the approach dynamic head over Pt at the flameholder Mach
      ``k_M * MN_in`` (Kumar 1980, Eq. 13). ``dPqP_dry = q * CD`` is the
      loss the same inlet state would see dry (``NozzleSchedule``).
    """

    def setup(self):
        self.add_input('Tt7_cmd', val=0., units='degR')
        self.add_input('Tt_in', val=1500., units='degR')
        self.add_input('MN_in', val=0.45)
        self.add_input('gamma_in', val=1.34)
        self.add_input('k_M', val=0.5, desc='flameholder approach Mach / MN_in')
        self.add_input('CD', val=0.65, desc='flameholder cold drag coefficient')
        self.add_input('eta', val=1., desc='momentum (Rayleigh) loss factor')

        self.add_output('Tt7', val=1500., units='degR')
        self.add_output('dPqP', val=0.)
        self.add_output('dPqP_dry', val=0.)

        self.declare_partials('Tt7', ['Tt7_cmd', 'Tt_in'])
        self.declare_partials('dPqP', ['Tt7_cmd', 'Tt_in', 'MN_in', 'gamma_in',
                                       'k_M', 'CD', 'eta'])
        self.declare_partials('dPqP_dry', ['MN_in', 'gamma_in', 'k_M', 'CD'])

    def compute(self, inputs, outputs):
        cmd, t_in = inputs['Tt7_cmd'], inputs['Tt_in']
        tt7 = np.where(cmd.real > t_in.real, cmd, t_in)
        q, _, _ = _dynamic_head(inputs['gamma_in'], inputs['k_M'] * inputs['MN_in'])
        outputs['Tt7'] = tt7
        outputs['dPqP_dry'] = q * inputs['CD']
        outputs['dPqP'] = q * (inputs['CD'] + inputs['eta'] * (tt7 / t_in - 1.))

    def compute_partials(self, inputs, J):
        cmd, t_in, k_m, mn = inputs['Tt7_cmd'], inputs['Tt_in'], inputs['k_M'], inputs['MN_in']
        cd, eta = inputs['CD'], inputs['eta']
        wet = (cmd > t_in).astype(float)
        tau = np.where(wet, cmd / t_in, 1.)
        q, dq_dg, dq_dm = _dynamic_head(inputs['gamma_in'], k_m * mn)
        loss_per_q = cd + eta * (tau - 1.)

        J['Tt7', 'Tt7_cmd'] = wet
        J['Tt7', 'Tt_in'] = 1. - wet

        J['dPqP', 'Tt7_cmd'] = wet * q * eta / t_in
        J['dPqP', 'Tt_in'] = -wet * q * eta * cmd / t_in**2
        J['dPqP', 'MN_in'] = loss_per_q * dq_dm * k_m
        J['dPqP', 'k_M'] = loss_per_q * dq_dm * mn
        J['dPqP', 'gamma_in'] = loss_per_q * dq_dg
        J['dPqP', 'CD'] = q
        J['dPqP', 'eta'] = q * (tau - 1.)

        J['dPqP_dry', 'MN_in'] = cd * dq_dm * k_m
        J['dPqP_dry', 'k_M'] = cd * dq_dm * mn
        J['dPqP_dry', 'gamma_in'] = cd * dq_dg
        J['dPqP_dry', 'CD'] = q


class NozzleSchedule(om.ExplicitComponent):
    """Nozzle throat area A8 for one OD topology, dry to max AB (#8, wet half).

    Choked-throat continuity with the dry nozzle. The throat passes the wet
    flow (``_out``, afterburner exit) at the gas-generator exit state
    (``_in``, afterburner inlet) that the dry nozzle would see::

        A8 = A8_dsn * (W_out/W_in) * sqrt(R_out*Tt_out / (R_in*Tt_in))
                    * Γ(gam_in)/Γ(gam_out) * (1 - dPqP_dry)/(1 - dPqP)

    Lighting the afterburner then leaves W and Pt6, and with them the whole
    gas generator, where the dry engine put them. When dry, the factor is 1 and
    A8 is the DESIGN throat. A dry (part-power) opening waits for #25/#30.
    """

    def setup(self):
        self.add_input('A8_dsn', val=200., units='inch**2')
        for name, val, units in (('W_in', 150., 'lbm/s'), ('W_out', 150., 'lbm/s'),
                                 ('Tt_in', 1500., 'degR'), ('Tt_out', 1500., 'degR'),
                                 ('R_in', 53.3, 'ft*lbf/(lbm*degR)'),
                                 ('R_out', 53.3, 'ft*lbf/(lbm*degR)'),
                                 ('gam_in', 1.34, None), ('gam_out', 1.34, None),
                                 ('dPqP', 0., None), ('dPqP_dry', 0., None)):
            self.add_input(name, val=val, units=units)
        self.add_output('A8', val=200., units='inch**2')
        self.declare_partials('A8', '*')

    def compute(self, inputs, outputs):
        flow_in, _ = _flow_function(inputs['gam_in'])
        flow_out, _ = _flow_function(inputs['gam_out'])
        outputs['A8'] = (inputs['A8_dsn'] * (inputs['W_out'] / inputs['W_in'])
                         * np.sqrt(inputs['R_out'] * inputs['Tt_out']
                                   / (inputs['R_in'] * inputs['Tt_in']))
                         * flow_in / flow_out
                         * (1. - inputs['dPqP_dry']) / (1. - inputs['dPqP']))

    def compute_partials(self, inputs, J):
        out = {}
        self.compute(inputs, out)
        a8 = out['A8']
        # A8 is a product of powers, so each partial is A8 * exponent / factor.
        for name, power in (('A8_dsn', 1.), ('W_out', 1.), ('W_in', -1.),
                            ('R_out', .5), ('Tt_out', .5), ('R_in', -.5), ('Tt_in', -.5)):
            J['A8', name] = power * a8 / inputs[name]
        J['A8', 'gam_in'] = a8 * _flow_function(inputs['gam_in'])[1]
        J['A8', 'gam_out'] = -a8 * _flow_function(inputs['gam_out'])[1]
        J['A8', 'dPqP_dry'] = -a8 / (1. - inputs['dPqP_dry'])
        J['A8', 'dPqP'] = a8 / (1. - inputs['dPqP'])


class CombustionEfficiency(om.ExplicitComponent):
    """Kurzke & Halliwell (2018) loading correlation for combustion efficiency.

    Computes ``eta = 1 - (1 - eta_ref) * (Omega / Omega_ref)^B`` where
    ``Omega = W / (Pt^1.8 * exp(Tt / 540 R) * Vol)``. Volume cancels in the
    ratio, so no geometry is required (ADR-0014, #35).
    """

    def setup(self):
        for name, val, units in (
            ('W', 100., 'lbm/s'), ('Pt', 100., 'psi'), ('Tt', 1500., 'degR'),
            ('W_ref', 100., 'lbm/s'), ('Pt_ref', 100., 'psi'), ('Tt_ref', 1500., 'degR'),
            ('eta_ref', 0.995, None), ('B', 1.6, None),
        ):
            self.add_input(name, val=val, units=units)
        self.add_output('eta', val=0.995)
        self.declare_partials('eta', '*')

    def compute(self, inputs, outputs):
        omega_ratio = (
            (inputs['W'] / inputs['W_ref'])
            * (inputs['Pt_ref'] / inputs['Pt'])**1.8
            * np.exp((inputs['Tt_ref'] - inputs['Tt']) / 540.)
        )
        outputs['eta'] = 1. - (1. - inputs['eta_ref']) * omega_ratio**inputs['B']

    def compute_partials(self, inputs, J):
        w, w_ref = inputs['W'], inputs['W_ref']
        pt, pt_ref = inputs['Pt'], inputs['Pt_ref']
        tt, tt_ref = inputs['Tt'], inputs['Tt_ref']
        eta_ref, b = inputs['eta_ref'], inputs['B']
        omega_ratio = (w / w_ref) * (pt_ref / pt)**1.8 * np.exp((tt_ref - tt) / 540.)
        pow_r = omega_ratio**b
        loss = (1. - eta_ref) * pow_r

        J['eta', 'eta_ref'] = pow_r
        J['eta', 'B'] = -loss * np.log(omega_ratio) if eta_ref.item() != 1. else 0.
        J['eta', 'W'] = -loss * b / w
        J['eta', 'W_ref'] = loss * b / w_ref
        J['eta', 'Pt'] = loss * 1.8 * b / pt
        J['eta', 'Pt_ref'] = -loss * 1.8 * b / pt_ref
        J['eta', 'Tt'] = loss * b / 540.
        J['eta', 'Tt_ref'] = -loss * b / 540.


class _BurnedFractionMix(om.ExplicitComponent):
    """Split metered FAR into burned FAR for thermo while conserving Wfuel/Wout."""

    def initialize(self):
        self.options.declare('comp_size', default=1, types=int)

    def setup(self):
        n = self.options['comp_size']
        self.add_input('W_in', val=100., units='lbm/s')
        self.add_input('comp_in', val=np.zeros(n))
        self.add_input('FAR', val=0.)
        self.add_input('eff', val=1.)
        self.add_input('ht_in', val=0., units='Btu/lbm')
        self.add_input('fuel_h', val=0., units='Btu/lbm')

        self.add_output('FAR_burned', val=0.)
        self.add_output('Wfuel', val=0., units='lbm/s')
        self.add_output('Wout', val=100., units='lbm/s')
        self.add_output('ht_out', val=0., units='Btu/lbm')

        self.declare_partials('FAR_burned', ['FAR', 'eff'])
        self.declare_partials('Wfuel', ['W_in', 'comp_in', 'FAR'])
        self.declare_partials('Wout', ['W_in', 'comp_in', 'FAR'])
        self.declare_partials('ht_out', ['W_in', 'comp_in', 'FAR', 'ht_in', 'fuel_h'])

    def compute(self, inputs, outputs):
        w_in = inputs['W_in']
        far = inputs['FAR']
        denom = 1. + np.sum(inputs['comp_in'])
        w_fuel = (w_in / denom) * far
        w_out = w_in + w_fuel
        outputs['FAR_burned'] = inputs['eff'] * far
        outputs['Wfuel'] = w_fuel
        outputs['Wout'] = w_out
        outputs['ht_out'] = (w_in * inputs['ht_in'] + w_fuel * inputs['fuel_h']) / w_out

    def compute_partials(self, inputs, J):
        w_in = inputs['W_in']
        far = inputs['FAR']
        eff = inputs['eff']
        ht_in = inputs['ht_in']
        fuel_h = inputs['fuel_h']
        denom = 1. + np.sum(inputs['comp_in'])
        w_air = w_in / denom
        w_fuel = w_air * far
        w_out = w_in + w_fuel
        ht_out = (w_in * ht_in + w_fuel * fuel_h) / w_out
        dwf_dcomp = -w_fuel / denom
        dwf_dwin = far / denom
        dwo_dwin = 1. + dwf_dwin

        J['FAR_burned', 'FAR'] = eff
        J['FAR_burned', 'eff'] = far

        J['Wfuel', 'W_in'] = dwf_dwin
        J['Wfuel', 'comp_in'] = dwf_dcomp
        J['Wfuel', 'FAR'] = w_air

        J['Wout', 'W_in'] = dwo_dwin
        J['Wout', 'comp_in'] = dwf_dcomp
        J['Wout', 'FAR'] = w_air

        J['ht_out', 'W_in'] = (ht_in + dwf_dwin * fuel_h - ht_out * dwo_dwin) / w_out
        J['ht_out', 'comp_in'] = (fuel_h - ht_out) * dwf_dcomp / w_out
        J['ht_out', 'FAR'] = (fuel_h - ht_out) * w_air / w_out
        J['ht_out', 'ht_in'] = w_in / w_out
        J['ht_out', 'fuel_h'] = w_fuel / w_out


class EfficientCombustor(Element):
    """Combustor with combustion efficiency ``eff`` for TABULAR thermo.

    Uses burned-fraction composition (``eff * Fl_I:FAR``) for equilibrium thermo
    while counting all metered fuel in ``Wfuel`` and ``Wout`` (ADR-0014, #35).
    ``eff`` matches OpenMDAO/pyCycle#128's input name and meaning. ``LHV`` is
    omitted until upstream adoption because burned-fraction mixing carries
    unburned fuel at ``fuel_h = 0`` and does not consume ``LHV``.
    """

    def initialize(self):
        self.options.declare('statics', default=True,
                             desc='If True, calculate static properties.')
        self.options.declare('fuel_type', default='JP-7',
                             desc='Type of fuel.')
        self.default_des_od_conns = [('Fl_O:stat:area', 'area')]
        super().initialize()

    def pyc_setup_output_ports(self):
        self.thermo_add_comp = ThermoAdd(
            method=self.options['thermo_method'],
            mix_mode='reactant',
            thermo_kwargs={
                'spec': self.options['thermo_data'],
                'inflow_composition': self.Fl_I_data['Fl_I'],
                'mix_composition': self.options['fuel_type'],
            },
        )
        self.copy_flow(self.thermo_add_comp, 'Fl_O')

    def setup(self):
        thermo_method = self.options['thermo_method']
        if thermo_method != 'TABULAR':
            raise ValueError(
                f"EfficientCombustor only supports thermo_method='TABULAR', "
                f"got {thermo_method!r} (_BurnedFractionMix assumes tabular mass ratios)."
            )
        thermo_data = self.options['thermo_data']
        air_fuel_composition = self.Fl_O_data['Fl_O']
        design = self.options['design']
        statics = self.options['statics']
        inflow_comp = self.Fl_I_data['Fl_I']
        comp_size = 1 if inflow_comp is None else len(inflow_comp)

        self.add_subsystem('in_flow', FlowIn(fl_name='Fl_I'),
                           promotes=['Fl_I:tot:*', 'Fl_I:stat:*'])
        self.add_subsystem(
            'split', _BurnedFractionMix(comp_size=comp_size),
            promotes_inputs=[
                ('W_in', 'Fl_I:stat:W'),
                ('comp_in', 'Fl_I:tot:composition'),
                ('FAR', 'Fl_I:FAR'),
                ('ht_in', 'Fl_I:tot:h'),
                'eff',
            ],
            promotes_outputs=['Wfuel', 'Wout'],
        )
        self.add_subsystem(
            'mix_fuel', self.thermo_add_comp,
            promotes=['Fl_I:stat:W', 'Fl_I:tot:composition', 'Fl_I:tot:h'],
        )
        self.connect('split.FAR_burned', 'mix_fuel.mix:ratio')

        self.add_subsystem('p_loss', PressureLoss(),
                           promotes_inputs=[('Pt_in', 'Fl_I:tot:P'), 'dPqP'])

        vit_flow = Thermo(
            mode='total_hP', fl_name='Fl_O:tot', method=thermo_method,
            thermo_kwargs={'composition': air_fuel_composition, 'spec': thermo_data},
        )
        self.add_subsystem('vitiated_flow', vit_flow, promotes_outputs=['Fl_O:*'])
        self.connect('split.ht_out', 'vitiated_flow.h')
        self.connect('mix_fuel.composition_out', 'vitiated_flow.composition')
        self.connect('p_loss.Pt_out', 'vitiated_flow.P')

        if statics:
            if design:
                out_stat = Thermo(
                    mode='static_MN', fl_name='Fl_O:stat', method=thermo_method,
                    thermo_kwargs={'composition': air_fuel_composition, 'spec': thermo_data},
                )
                prom_in = ['MN']
            else:
                out_stat = Thermo(
                    mode='static_A', fl_name='Fl_O:stat', method=thermo_method,
                    thermo_kwargs={'composition': air_fuel_composition, 'spec': thermo_data},
                )
                prom_in = ['area']
            self.add_subsystem('out_stat', out_stat,
                               promotes_inputs=prom_in, promotes_outputs=['Fl_O:stat:*'])
            self.connect('mix_fuel.composition_out', 'out_stat.composition')
            self.connect('Fl_O:tot:S', 'out_stat.S')
            self.connect('Fl_O:tot:h', 'out_stat.ht')
            self.connect('Fl_O:tot:P', 'out_stat.guess:Pt')
            self.connect('Fl_O:tot:gamma', 'out_stat.guess:gamt')
            self.connect('Wout', 'out_stat.W')
        else:
            self.add_subsystem('W_passthru',
                               PassThrough('Wout', 'Fl_O:stat:W', 1.0, units='lbm/s'),
                               promotes=['*'])

        super().setup()


class MixedFlowTurbofan(pyc.Cycle):
    """The F404 cycle. DESIGN is dry mil; OD runs every power setting.

    The afterburner is a ``Duct`` at DESIGN, which never lights, and a
    ``Combustor`` off-design, where ``aug_ctrl.Tt7_cmd`` selects the regime
    (0 = dry) and ``a8_sched`` sets the nozzle throat.
    """

    def initialize(self):
        super().initialize()
        self.options.declare(
            'balance_bounds', default=None, types=Mapping, allow_none=True,
            desc='Override BalanceComp (lower, upper) bounds per state.',
        )

    def setup(self):
        design = self.options['design']
        afterburn = not design

        USE_TABULAR = True

        if USE_TABULAR:
            self.options['thermo_method'] = 'TABULAR'
            self.options['thermo_data'] = load_f404_gas_table()
            FUEL_TYPE = "FAR"
        else:
            self.options['thermo_method'] = 'TABULAR'
            self.options['thermo_data'] = pyc.species_data.janaf
            FUEL_TYPE = "Jet-A(g)"

        self.add_subsystem('fc', pyc.FlightConditions())
        # Inlet Components
        self.add_subsystem('inlet', pyc.Inlet())
        self.add_subsystem('inlet_duct', pyc.Duct())
        # Fan Components - Split here for CFD integration Add a CFDStart Component
        self.add_subsystem('fan', pyc.Compressor(map_data=pyc.AXI5,
                                             map_extrap=True),promotes_inputs=[('Nmech','LP_Nmech')])
        self.add_subsystem('splitter', pyc.Splitter())
        # Core Stream components
        self.add_subsystem('splitter_core_duct', pyc.Duct())
        # self.add_subsystem('lpc', pyc.Compressor(map_data=pyc.LPCMap, map_extrap=True),
        #                                      promotes_inputs=[('Nmech','LP_Nmech')])
        # self.add_subsystem('lpc_duct', pyc.Duct())
        self.add_subsystem('hpc', pyc.Compressor(map_data=pyc.HPCMap,
                                        bleed_names=['cool1'],map_extrap=True),promotes_inputs=[('Nmech','HP_Nmech')])
        self.add_subsystem('bld3', pyc.BleedOut(bleed_names=['cool3']))

        self.add_subsystem('burner', EfficientCombustor(fuel_type=FUEL_TYPE))

        self.add_subsystem('hpt', pyc.Turbine(map_data=pyc.HPTMap,
                                          bleed_names=['cool3'],map_extrap=True),promotes_inputs=[('Nmech','HP_Nmech')])
        self.add_subsystem('hpt_duct', pyc.Duct())
        self.add_subsystem('lpt', pyc.Turbine(map_data=pyc.LPTMap,
                                        bleed_names=['cool1'],map_extrap=True), promotes_inputs=[('Nmech','LP_Nmech')])
        self.add_subsystem('lpt_duct', pyc.Duct())
        # Bypass Components
        self.add_subsystem('bypass_duct', pyc.Duct())
        # Mixer component
        self.add_subsystem('mixer', pyc.Mixer(designed_stream=1))
        self.add_subsystem('mixer_duct', pyc.Duct())
        # Afterburner Components — a Duct at DESIGN, which never lights. Off
        # design, a Combustor at every power setting. A Combustor with its
        # fuel-air ratio *fixed* at zero produced a rank-deficient Jacobian at
        # part-power dry conditions (51c9bb6). The OD Combustor instead carries
        # a FAR_ab balance whose lower bound of exactly 0 is the dry root
        # (ADR-0002). aug_ctrl sets the augmentor loss on both points.
        self.add_subsystem('aug_ctrl', AugmentorControl())
        if afterburn:
            self.add_subsystem('afterburner', EfficientCombustor(fuel_type=FUEL_TYPE))
            self.add_subsystem('a8_sched', NozzleSchedule())
            self.add_subsystem('burner_eff', CombustionEfficiency())
            self.add_subsystem('ab_eff', CombustionEfficiency())
        else:
            self.add_subsystem('afterburner', pyc.Duct())

        # Nozzle
        self.add_subsystem('mixed_nozz', pyc.Nozzle(nozzType='CD', lossCoef='Cfg'))

        # Mechanical components
        self.add_subsystem('lp_shaft', pyc.Shaft(num_ports=2),promotes_inputs=[('Nmech','LP_Nmech')]) #OG: 3
        self.add_subsystem('hp_shaft', pyc.Shaft(num_ports=2),promotes_inputs=[('Nmech','HP_Nmech')])

        # Aggregating component — only one burner in dry mode (no afterburner fuel)
        n_burners = 2 if afterburn else 1
        self.add_subsystem('perf', pyc.Performance(num_nozzles=1, num_burners=n_burners))

        # Connect flow paths
        self.pyc_connect_flow('fc.Fl_O', 'inlet.Fl_I')
        self.pyc_connect_flow('inlet.Fl_O', 'inlet_duct.Fl_I')
        self.pyc_connect_flow('inlet_duct.Fl_O', 'fan.Fl_I')
        self.pyc_connect_flow('fan.Fl_O', 'splitter.Fl_I')
        # Core connections
        self.pyc_connect_flow('splitter.Fl_O1', 'splitter_core_duct.Fl_I') # splitter Fl_O1 goes thru core, Fl_O2 is bypass
        self.pyc_connect_flow('splitter_core_duct.Fl_O', 'hpc.Fl_I') # connect to hpc.Fl_I

        self.pyc_connect_flow('hpc.Fl_O', 'bld3.Fl_I')

        self.pyc_connect_flow('bld3.Fl_O', 'burner.Fl_I')
        self.pyc_connect_flow('burner.Fl_O', 'hpt.Fl_I')

        self.pyc_connect_flow('hpt.Fl_O', 'hpt_duct.Fl_I')
        self.pyc_connect_flow('hpt_duct.Fl_O', 'lpt.Fl_I')
        self.pyc_connect_flow('lpt.Fl_O', 'lpt_duct.Fl_I')
        self.pyc_connect_flow('lpt_duct.Fl_O','mixer.Fl_I1')
        # Bypass Connections
        self.pyc_connect_flow('splitter.Fl_O2', 'bypass_duct.Fl_I') # splitter Fl_O1 goes thru core, Fl_O2 is bypass
        self.pyc_connect_flow('bypass_duct.Fl_O', 'mixer.Fl_I2')

        #Mixer Connections
        self.pyc_connect_flow('mixer.Fl_O', 'mixer_duct.Fl_I')
        # Afterburner
        self.pyc_connect_flow('mixer_duct.Fl_O','afterburner.Fl_I')

        self.connect('mixer_duct.Fl_O:tot:T', 'aug_ctrl.Tt_in')
        self.connect('mixer_duct.Fl_O:stat:MN', 'aug_ctrl.MN_in')
        self.connect('mixer_duct.Fl_O:tot:gamma', 'aug_ctrl.gamma_in')
        self.connect('aug_ctrl.dPqP', 'afterburner.dPqP')

        if afterburn:
            self.connect('bld3.Fl_O:stat:W', 'burner_eff.W')
            self.connect('bld3.Fl_O:tot:P', 'burner_eff.Pt')
            self.connect('bld3.Fl_O:tot:T', 'burner_eff.Tt')
            self.connect('burner_eff.eta', 'burner.eff')
            self.connect('mixer_duct.Fl_O:stat:W', 'ab_eff.W')
            self.connect('mixer_duct.Fl_O:tot:P', 'ab_eff.Pt')
            self.connect('mixer_duct.Fl_O:tot:T', 'ab_eff.Tt')
            self.connect('ab_eff.eta', 'afterburner.eff')

        # Nozzle
        self.pyc_connect_flow('afterburner.Fl_O','mixed_nozz.Fl_I')

        # Connect cooling flows
        self.pyc_connect_flow('hpc.cool1', 'lpt.cool1', connect_stat=False)
        self.pyc_connect_flow('bld3.cool3', 'hpt.cool3', connect_stat=False)

        # Make additional model connections
        self.connect('inlet.Fl_O:tot:P', 'perf.Pt2')
        self.connect('hpc.Fl_O:tot:P', 'perf.Pt3')
        self.connect('burner.Wfuel', 'perf.Wfuel_0')
        if afterburn:
            self.connect('afterburner.Wfuel', 'perf.Wfuel_1')
        self.connect('inlet.F_ram', 'perf.ram_drag')
        self.connect('mixed_nozz.Fg', 'perf.Fg_0')

        # Attach Element Torques to Shaft Ports
        self.connect('fan.trq', 'lp_shaft.trq_0')
        #self.connect('lpc.trq', 'lp_shaft.trq_1')
        self.connect('hpc.trq', 'hp_shaft.trq_0')
        self.connect('hpt.trq', 'hp_shaft.trq_1')
        self.connect('lpt.trq', 'lp_shaft.trq_1') #LP spool hot section
        self.connect('fc.Fl_O:stat:P', 'mixed_nozz.Ps_exhaust')

        # Add BALANCE components to close the implicit components
        balance = self.add_subsystem('balance', om.BalanceComp())
        bounds = self.options['balance_bounds']
        if bounds is None:
            bounds = DESIGN_BALANCE_BOUNDS if design else OD_BALANCE_BOUNDS

        def add_bal(name, **kwargs):
            lo, hi = bounds[name]
            balance.add_balance(name, lower=lo, upper=hi, **kwargs)

        if design:
            add_bal('W', units='lbm/s', eq_units='lbf') #OG lower = 1e-3
            self.connect('balance.W', 'fc.W')
            self.connect('perf.Fn', 'balance.lhs:W')
            # self.add_subsystem('wDV',IndepVarComp('wDes',100,units='lbm/s'))
            # self.connect('wDV.wDes','fc.W')

            add_bal('BPR', eq_units=None, val=0.65)
            self.connect('balance.BPR', 'splitter.BPR')
            self.connect('mixer.ER', 'balance.lhs:BPR')

            add_bal('FAR_core', eq_units='degR', val=.017)
            self.connect('balance.FAR_core', 'burner.Fl_I:FAR')
            self.connect('burner.Fl_O:tot:T', 'balance.lhs:FAR_core')

            add_bal('hpt_PR', val=2.0, eq_units='hp', use_mult=True, mult_val=-1)
            self.connect('balance.hpt_PR', 'hpt.PR')
            self.connect('hp_shaft.pwr_in_real', 'balance.lhs:hpt_PR')
            self.connect('hp_shaft.pwr_out_real', 'balance.rhs:hpt_PR')

            add_bal('lpt_PR', val=2.5, eq_units='hp', use_mult=True, mult_val=-1)
            self.connect('balance.lpt_PR', 'lpt.PR')
            self.connect('lp_shaft.pwr_in_real', 'balance.lhs:lpt_PR')
            self.connect('lp_shaft.pwr_out_real', 'balance.rhs:lpt_PR')

        else:

            # W floats until the nozzle throat matches the commanded A8 (rhs:W).
            add_bal('W', units='lbm/s', eq_units='inch**2') #OG lower = 1e-3
            self.connect('balance.W', 'fc.W')
            self.connect('mixed_nozz.Throat:stat:area', 'balance.lhs:W')

            # Nozzle schedule: the DESIGN throat when dry, opened when wet just enough
            # to pass the hotter flow at the dry gas-generator state, so
            # lighting the afterburner doesn't move the fan or the core.
            self.connect('a8_sched.A8', 'balance.rhs:W')
            for port, src in (('W_in', 'mixer_duct.Fl_O:stat:W'),
                              ('W_out', 'afterburner.Fl_O:stat:W'),
                              ('Tt_in', 'mixer_duct.Fl_O:tot:T'),
                              ('Tt_out', 'afterburner.Fl_O:tot:T'),
                              ('R_in', 'mixer_duct.Fl_O:tot:R'),
                              ('R_out', 'afterburner.Fl_O:tot:R'),
                              ('gam_in', 'mixer_duct.Fl_O:tot:gamma'),
                              ('gam_out', 'afterburner.Fl_O:tot:gamma'),
                              ('dPqP', 'aug_ctrl.dPqP'),
                              ('dPqP_dry', 'aug_ctrl.dPqP_dry')):
                self.connect(src, f'a8_sched.{port}')

            add_bal('BPR', val=0.34, eq_units='psi')
            self.connect('balance.BPR', 'splitter.BPR')
            self.connect('mixer.Fl_I1_calc:stat:P', 'balance.lhs:BPR')
            self.connect('bypass_duct.Fl_O:stat:P', 'balance.rhs:BPR')

            add_bal('FAR_core', eq_units='degR', val=.017)
            self.connect('balance.FAR_core', 'burner.Fl_I:FAR')
            self.connect('burner.Fl_O:tot:T', 'balance.lhs:FAR_core')

            # Lower bound exactly 0: when dry, aug_ctrl targets the inlet
            # temperature and the root sits on the bound.
            add_bal('FAR_ab', eq_units='degR', val=0.)
            self.connect('balance.FAR_ab', 'afterburner.Fl_I:FAR')
            self.connect('afterburner.Fl_O:tot:T', 'balance.lhs:FAR_ab')
            self.connect('aug_ctrl.Tt7', 'balance.rhs:FAR_ab')

            add_bal('LP_Nmech', val=1., units='rpm', eq_units='hp', use_mult=True, mult_val=-1)
            self.connect('balance.LP_Nmech', 'LP_Nmech')
            self.connect('lp_shaft.pwr_in_real', 'balance.lhs:LP_Nmech')
            self.connect('lp_shaft.pwr_out_real', 'balance.rhs:LP_Nmech')

            add_bal('HP_Nmech', val=1., units='rpm', eq_units='hp', use_mult=True, mult_val=-1)
            self.connect('balance.HP_Nmech', 'HP_Nmech')
            self.connect('hp_shaft.pwr_in_real', 'balance.lhs:HP_Nmech')
            self.connect('hp_shaft.pwr_out_real', 'balance.rhs:HP_Nmech')

        # Off design
        newton = self.nonlinear_solver = om.NewtonSolver()
        newton.options['atol'] = 1e-5 #1e-6
        newton.options['rtol'] = 1e-9 #1e-10
        newton.options['iprint'] = 1 #2
        newton.options['maxiter'] = 50  # SweepRunner caps sweeps at SWEEP_MAXITER
        newton.options['solve_subsystems'] = True
        newton.options['max_sub_solves'] = 100 #100
        newton.options['reraise_child_analysiserror'] = False
        # Raise AnalysisError when Newton fails to drive residual below atol/rtol
        # within maxiter. Without this, the solver silently returns whatever
        # bound-clipped or stalled state it landed in — and SweepRunner would
        # report it as "converged", producing garbage rows in the cycle deck.
        newton.options['err_on_non_converge'] = True
        # ArmijoGoldsteinLS with maxiter=0 by default — skips the Armijo
        # backtracking loop entirely and behaves like BoundsEnforceLS (fast).
        # SweepRunner toggles maxiter to 5 on per-point failure to enable
        # backtracking as a fallback strategy. This avoids paying Armijo's
        # overhead on the ~95% of points that converge cleanly without it.
        newton.linesearch = om.ArmijoGoldsteinLS(bound_enforcement='scalar')
        newton.linesearch.options['maxiter'] = 0  # SweepRunner bumps to 5 on retry
        newton.linesearch.options['rho'] = 0.5    # halve step on rejection
        newton.linesearch.options['c'] = 0.1      # Armijo sufficient-decrease constant
        newton.linesearch.options['iprint'] = -1  # suppress per-backtrack residual lines


        self.linear_solver = om.DirectSolver(assemble_jac=True)

        super().setup()
