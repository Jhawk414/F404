"""NASA N+3 geared turbofan parity benchmark (Rust solver vs. pyCycle 4.4.1).

Models the 4-point coupled multi-design-point (TOC, RTO, SLS, CRZ) N+3 cycle
from OpenMDAO/pyCycle ``example_cycles/N+3ref/N3_MDP_verif.py`` (Apache 2.0)
on the exact same ``AIR_JETA_TAB_SPEC`` gas table (``air_jeta_full.gtgas``).

Run with:
  python benchmarks/n3_turbofan/benchmark.py --pycycle-repo /path/to/pyCycle
"""

import argparse
import os
from pathlib import Path
import sys
import time

import numpy as np

from cycle_solver import (
    Cycle,
    Engine,
    load_atmosphere,
    load_gas_table,
    load_maps,
)
from cycle_solver.engine import DEGR, HP, PSI

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "benchmarks" / ".cache"

# N+3 cycle parameters matching example_cycles/N+3ref/N3ref.py (Apache 2.0)
MNs_D = dict(
    inlet=0.625,
    fan=0.45,
    s1=0.45,
    s2=0.45,
    d2=0.45,
    lpc=0.45,
    b25=0.45,
    d25=0.45,
    hpc=0.30,
    b3=0.30,
    burner=0.10,
    hpt=0.30,
    d45=0.45,
    lpt=0.35,
    d5=0.25,
    byp_bld=0.45,
    d17=0.45,
)
DPQP = dict(d2=0.0100, d25=0.0150, d45=0.0050, d5=0.0100, d17=0.0150, burner=0.0400)
# Fixed HPT cooling fractions from N3ref.py default balance values so both
# pyCycle tabular mode and Rust run 100% on AIR_JETA_TAB_SPEC without CEA.
COOL_NOCHRG = 0.063660111
COOL_CHRG = 0.07037185
OD_POINTS = (
    ("RTO", 0.0, 0.25, 27.0, 0.9970, 1.75),
    ("SLS", 0.0, 1e-6, 27.0, 0.9950, 1.75),
    ("CRZ", 35000.0, 0.80, 0.0, 0.9980, 1.9397),
)


def _n3_point(
    e: Engine,
    size,
    design: bool,
    pre: str,
    maps,
    alt,
    mn,
    dts,
    ram,
    fan_pr,
    lpc_pr,
    opr,
    trq_ratio_guess,
    *,
    cool_nochrg,
    cool_chrg,
    bpr_in=None,
    w_in=None,
    fan_n=None,
    lp_n=None,
    hp_n=None,
    far=None,
    hpt_pr=None,
    lpt_pr=None,
    fan_r=None,
    lpc_r=None,
    hpc_r=None,
    trq_base=None,
):
    c = Cycle(e, size, design=design, prefix=pre)
    fc = c.flight(alt, mn, dts)
    e.scope = pre + "fc"
    if design:
        W = w_in
        BPR = bpr_in
        fan_N, lp_N, hp_N = fan_n, lp_n, hp_n
    else:
        W = w_in
        BPR = bpr_in
        fan_N, lp_N, hp_N = fan_n, lp_n, hp_n

    f2, fram = c.inlet("inlet", fc, W, ram, MN=MNs_D["inlet"])
    f_fan, p_fan = c.compressor(
        "fan",
        f2,
        fan_N,
        maps["FanMap"],
        PR=fan_pr if design else None,
        poly=e.const(0.97) if design else None,
        Rline=fan_r,
        MN=MNs_D["fan"],
    )
    f_core, f_byp = c.split(
        "splitter",
        f_fan,
        BPR,
        MN1=MNs_D["s1"],
        MN2=MNs_D["s2"],
    )
    f_d2 = c.duct("duct2", f_core, DPQP["d2"], MN=MNs_D["d2"], expMN=2.0)
    f_lpc, p_lpc = c.compressor(
        "lpc",
        f_d2,
        lp_N,
        maps["LPCMap"],
        PR=lpc_pr if design else None,
        poly=e.const(0.905) if design else None,
        Rline=lpc_r,
        MN=MNs_D["lpc"],
    )
    f_b25, _ = c.bleed_out("bld25", f_lpc, {}, MN=MNs_D["b25"])
    f_d25 = c.duct("duct25", f_b25, DPQP["d25"], MN=MNs_D["d25"], expMN=2.0)

    hpc_pr = opr / (fan_pr * lpc_pr) if design else None
    f_hpc, p_hpc, hpc_bl = c.compressor(
        "hpc",
        f_d25,
        hp_N,
        maps["HPCMap"],
        PR=hpc_pr,
        eff=e.const(0.87) if design else None,
        Rline=hpc_r,
        bleed={"bld_exit": (0.02, 0.5)},
        MN=MNs_D["hpc"],
    )
    f_b3, b3 = c.bleed_out(
        "bld3",
        f_hpc,
        {"bld_inlet": cool_nochrg, "bld_exit": cool_chrg},
        MN=MNs_D["b3"],
    )
    f_burn, wf = c.burner(
        "burner", f_b3, far, dPqP=DPQP["burner"], eff=1.0, MN=MNs_D["burner"]
    )
    f_hpt, p_hpt = c.turbine(
        "hpt",
        f_burn,
        hp_N,
        maps["HPTMap"],
        hpt_pr,
        poly=e.const(0.91) if design else None,
        bleed=[(*b3["bld_inlet"], 1.0), (*b3["bld_exit"], 0.0)],
        MN=MNs_D["hpt"],
    )
    f_d45 = c.duct("duct45", f_hpt, DPQP["d45"], MN=MNs_D["d45"], expMN=2.0)
    f_lpt, p_lpt = c.turbine(
        "lpt",
        f_d45,
        lp_N,
        maps["LPTMap"],
        lpt_pr,
        poly=e.const(0.92) if design else None,
        bleed=[(*hpc_bl["bld_exit"], 0.0)],
        MN=MNs_D["lpt"],
    )
    f_d5 = c.duct("duct5", f_lpt, DPQP["d5"], MN=MNs_D["d5"], expMN=2.0)
    fg_core, a8_core = c.nozzle("core_nozz", f_d5, fc[0], Cv=0.9999, unchoked="CV")

    f_byp_b, _ = c.bleed_out("byp_bld", f_byp, {}, MN=MNs_D["byp_bld"])
    f_d17 = c.duct("duct17", f_byp_b, DPQP["d17"], MN=MNs_D["d17"], expMN=2.0)
    fg_byp, _a8_byp = c.nozzle("byp_nozz", f_d17, fc[0], Cv=0.9975, unchoked="CV")

    # Gearbox (matches pyCycle Gearbox: trq_out = -trq_base * gear_ratio, pwr = trq * N * pi / 30 / 550)
    e.scope = pre + "gearbox"
    gear_ratio = c.scale("gearbox.gear_ratio", lambda: lp_N / fan_N)
    if not design:
        e.residual(pre + "gearbox.speed", lp_N / (fan_N * gear_ratio) - 1.0)
    trq_to_hp = 2.0 * np.pi / 33000.0
    p_gb_in = -trq_base * lp_N * trq_to_hp
    p_gb_out = trq_base * gear_ratio * fan_N * trq_to_hp
    c.shaft("fan_shaft", [p_gb_out], [p_fan])
    c.shaft("lp_shaft", [p_lpt], [p_lpc, p_gb_in], loss=0.01)
    c.shaft("hp_shaft", [p_hpt], [p_hpc], HPX=e.const(350.0))

    # Override duplicate input name HPX only once — use a shared variable passed in.
    # Performance
    Fn = c.perf([fg_core, fg_byp], fram, [wf], f2.P, f_hpc.P)

    # Extraction ratio: core_V_ideal * 0.9999 / (byp_V_ideal * 0.9975)
    core_v = e.names[pre + "core_nozz.V_ideal"]
    byp_v = e.names[pre + "byp_nozz.V_ideal"]
    from cycle_solver.engine import Var

    er = (Var(e, core_v) * 0.9999) / (Var(e, byp_v) * 0.9975)
    e.scope = pre + "ext_ratio"
    e.name(ER=er)

    return c, Fn, f_burn.T, a8_core, er


def build_n3_rust(gas, atm, maps) -> Engine:
    e = Engine("n3_mdp", gas, atm)

    rto_t4 = e.input("RTO_T4", 3400.0)
    t4_tr = e.input("TR", 0.926470588)
    fan_pr_des = e.input("fan_PRdes", 1.300)
    lpc_pr_des = e.input("lpc_PRdes", 3.000)
    opr_des = e.input("OPR_des", 55.0)
    er_target = e.input("CRZ_ER", 1.40)

    # Coupled MDP unknowns (TOC design + 3 OD points = 35 unknowns)
    toc_w = e.unknown("TOC.W", 820.95, 100.0, 2500.0)
    toc_bpr = e.unknown("TOC.BPR", 23.7281, 5.0, 50.0)
    toc_far = e.unknown("TOC.FAR", 0.02650, 1e-4, 0.05)
    toc_hpt_pr = e.unknown("TOC.hpt_PR", 4.185, 1.001, 10.0)
    toc_lpt_pr = e.unknown("TOC.lpt_PR", 10.937, 1.001, 20.0)
    toc_gb_trq = e.unknown("TOC.gb_trq", 23928.0, 100.0, 1e6)

    c_toc, toc_fn, toc_t4, toc_a8, _toc_er = _n3_point(
        e,
        None,
        True,
        "TOC.",
        maps,
        35000.0,
        0.8,
        0.0,
        0.9980,
        fan_pr_des,
        lpc_pr_des,
        opr_des,
        toc_gb_trq,
        cool_nochrg=COOL_NOCHRG,
        cool_chrg=COOL_CHRG,
        bpr_in=toc_bpr,
        w_in=toc_w,
        fan_n=e.const(2184.5),
        lp_n=e.const(6772.0),
        hp_n=e.const(20871.0),
        far=toc_far,
        hpt_pr=toc_hpt_pr,
        lpt_pr=toc_lpt_pr,
        trq_base=toc_gb_trq,
    )
    e.residual("TOC.T4", toc_t4 / (rto_t4 * t4_tr * DEGR) - 1.0)

    guesses = {
        "RTO": (0.02832, 1916.13, 25.5620, 2132.6, 6611.2, 22288.2, 4.210, 8.161, 1.7500, 2.0052, 2.0589, 52509.1),
        "SLS": (0.02541, 1734.44, 27.3467, 1953.1, 6054.5, 21594.0, 4.245, 7.001, 1.7500, 1.8632, 2.0281, 41779.4),
        "CRZ": (0.02510, 802.79, 24.3233, 2118.7, 6567.9, 20574.1, 4.197, 10.803, 1.9397, 2.1075, 1.9746, 22369.7),
    }

    rto_t4_out = None
    rto_fn_out = None
    crz_er_out = None
    for pt, alt, mn, dts, ram, rline_t in OD_POINTS:
        g_far, g_w, g_bpr, g_fn, g_ln, g_hn, g_hpt, g_lpt, g_fr, g_lr, g_hr, g_trq = guesses[pt]
        u_far = e.unknown(f"{pt}.FAR", g_far, 1e-4, 0.05)
        u_w = e.unknown(f"{pt}.W", g_w, 10.0, 3000.0)
        u_bpr = e.unknown(f"{pt}.BPR", g_bpr, 10.0, 45.0)
        u_fan_n = e.unknown(f"{pt}.fan_N", g_fn, 500.0, 1e4)
        u_lp_n = e.unknown(f"{pt}.lp_N", g_ln, 500.0, 2e4)
        u_hp_n = e.unknown(f"{pt}.hp_N", g_hn, 500.0, 4e4)
        u_hpt_pr = e.unknown(f"{pt}.hpt_PR", g_hpt, 1.001, 10.0)
        u_lpt_pr = e.unknown(f"{pt}.lpt_PR", g_lpt, 1.001, 20.0)
        u_fr = e.unknown(f"{pt}.fan_R", g_fr, 0.5, 5.0)
        u_lr = e.unknown(f"{pt}.lpc_R", g_lr, 0.5, 5.0)
        u_hr = e.unknown(f"{pt}.hpc_R", g_hr, 0.5, 5.0)
        u_trq = e.unknown(f"{pt}.gb_trq", g_trq, 100.0, 1e6)

        _c, fn, t4, a8, er = _n3_point(
            e,
            c_toc.out,
            False,
            f"{pt}.",
            maps,
            alt,
            mn,
            dts,
            ram,
            fan_pr_des,
            lpc_pr_des,
            opr_des,
            u_trq,
            cool_nochrg=COOL_NOCHRG,
            cool_chrg=COOL_CHRG,
            bpr_in=u_bpr,
            w_in=u_w,
            fan_n=u_fan_n,
            lp_n=u_lp_n,
            hp_n=u_hp_n,
            far=u_far,
            hpt_pr=u_hpt_pr,
            lpt_pr=u_lpt_pr,
            fan_r=u_fr,
            lpc_r=u_lr,
            hpc_r=u_hr,
            trq_base=u_trq,
        )
        e.residual(f"{pt}.core_nozz_area", a8 / toc_a8 - 1.0)
        e.residual(f"{pt}.fan_Rline", u_fr - rline_t)
        if pt == "RTO":
            e.residual("RTO.Fn", fn / 22800.0 - 1.0)
            rto_t4_out = t4
            rto_fn_out = fn
        elif pt == "SLS":
            e.residual("SLS.Fn", fn / (rto_fn_out * 1.2553) - 1.0)
        elif pt == "CRZ":
            e.residual("CRZ.Fn", fn / (toc_fn * 0.9) - 1.0)
            crz_er_out = er

    e.residual("MDP.RTO_T4", rto_t4_out / (rto_t4 * DEGR) - 1.0)
    e.residual("MDP.CRZ_ER", crz_er_out / er_target - 1.0)
    return e.finish()


def build_n3_pycycle(pycycle_repo: Path):
    import openmdao.api as om

    n3_dir = pycycle_repo / "example_cycles" / "N+3ref"
    sys.path.insert(0, str(n3_dir))
    src = (n3_dir / "N3ref.py").read_text(encoding="utf-8")
    # Match Rust benchmark on the exact same AIR_JETA_TAB_SPEC gas table with
    # fixed HPT cooling fractions (no CEA species_data.janaf) and hpc_eff=0.87.
    patched = src.replace("USE_TABULAR = False", "USE_TABULAR = True", 1)
    ns = {"__name__": "N3ref_tab", "__file__": str(n3_dir / "N3ref.py")}
    exec(compile(patched, str(n3_dir / "N3ref.py"), "exec"), ns)

    MPN3 = ns["MPN3"]
    N3 = ns["N3"]

    # Override MPN3.setup to disable CEA cooling on RTO and use fixed bld3 fractions.
    orig_n3_setup = N3.setup

    def _patched_n3_setup(self):
        self.options["cooling"] = False
        orig_n3_setup(self)

    # Also patch SmallCoreEffBalance hook by overriding hpc.eff in design directly.
    N3_cls = type("N3Tab", (N3,), {"setup": _patched_n3_setup})

    class MPN3Tab(MPN3):
        def setup(self):
            orig_n3 = ns["N3"]
            ns["N3"] = N3_cls
            try:
                super().setup()
            finally:
                ns["N3"] = orig_n3

    prob_clean = om.Problem()
    m_src = patched.replace("self.cooling = [True, False, False]", "self.cooling = [False, False, False]", 1)
    m_src = m_src.replace(
        "self.connect('RTO.balance.hpt_chrg_cool_frac', 'TOC.bld3.bld_exit:frac_W')",
        f"self.set_input_defaults('TOC.bld3.bld_exit:frac_W', {COOL_CHRG})",
    )
    m_src = m_src.replace(
        "self.connect('RTO.balance.hpt_nochrg_cool_frac', 'TOC.bld3.bld_inlet:frac_W')",
        f"self.set_input_defaults('TOC.bld3.bld_inlet:frac_W', {COOL_NOCHRG})",
    )
    m_src = m_src.replace(
        "self.connect('RTO.balance.hpt_chrg_cool_frac', 'SLS.bld3.bld_exit:frac_W')",
        f"self.set_input_defaults('SLS.bld3.bld_exit:frac_W', {COOL_CHRG})",
    )
    m_src = m_src.replace(
        "self.connect('RTO.balance.hpt_nochrg_cool_frac', 'SLS.bld3.bld_inlet:frac_W')",
        f"self.set_input_defaults('SLS.bld3.bld_inlet:frac_W', {COOL_NOCHRG})",
    )
    m_src = m_src.replace(
        "self.connect('RTO.balance.hpt_chrg_cool_frac', 'CRZ.bld3.bld_exit:frac_W')",
        f"self.set_input_defaults('CRZ.bld3.bld_exit:frac_W', {COOL_CHRG})",
    )
    m_src = m_src.replace(
        "self.connect('RTO.balance.hpt_nochrg_cool_frac', 'CRZ.bld3.bld_inlet:frac_W')",
        f"self.set_input_defaults('CRZ.bld3.bld_inlet:frac_W', {COOL_NOCHRG})",
    )
    m_src = m_src.replace(
        "self.add_subsystem('hpc_EtaBalance', SmallCoreEffBalance(eng_type = 'large', tech_level = 0))",
        "self.add_subsystem('hpc_EtaBalance', om.ExecComp('eta_a = 0.87'))",
    )
    m_src = m_src.replace("self.connect('hpc_CS.CS','hpc_EtaBalance.CS')", "# disabled")
    m_src = m_src.replace("self.connect('hpc.eff_poly', 'hpc_EtaBalance.eta_p')", "# disabled")
    m_src = m_src.replace(
        "order_add = ['hpc_CS', 'hpc_EtaBalance', 'fan_dia', 'opr_calc']",
        "order_add = ['hpc_CS', 'hpc_EtaBalance', 'fan_dia', 'opr_calc']",
    )
    # Match Rust's constant polytropic efficiencies (in pyCycle, TOC uses balance.fan_eff etc.)
    m_src = m_src.replace("newton.options['atol'] = 1e-6", "newton.options['atol'] = 1e-9")
    m_src = m_src.replace("newton.options['rtol'] = 1e-6", "newton.options['rtol'] = 1e-12")
    m_src = m_src.replace("newton.options['iprint'] = 2", "newton.options['iprint'] = -1")

    ns2 = {"__name__": "N3ref_tab2", "__file__": str(n3_dir / "N3ref.py")}
    exec(compile(m_src, str(n3_dir / "N3ref.py"), "exec"), ns2)

    prob_clean.model = ns2["MPN3"](order_add=["bal"], statics=True)
    prob_clean.model.pyc_add_cycle_param("ext_ratio.core_Cv", 0.9999)
    prob_clean.model.pyc_add_cycle_param("ext_ratio.byp_Cv", 0.9975)
    prob_clean.model.set_input_defaults("RTO.bld3.bld_inlet:frac_W", COOL_NOCHRG)
    prob_clean.model.set_input_defaults("RTO.bld3.bld_exit:frac_W", COOL_CHRG)
    bal = prob_clean.model.add_subsystem("bal", om.BalanceComp(), promotes_inputs=["RTO_T4"])
    bal.add_balance("TOC_BPR", val=23.7281, units=None, eq_units=None)
    prob_clean.model.connect("bal.TOC_BPR", "TOC.splitter.BPR")
    prob_clean.model.connect("CRZ.ext_ratio.ER", "bal.lhs:TOC_BPR")
    bal.add_balance("TOC_W", val=820.95, units="lbm/s", eq_units="degR", rhs_name="RTO_T4")
    prob_clean.model.connect("bal.TOC_W", "TOC.fc.W")
    prob_clean.model.connect("RTO.burner.Fl_O:tot:T", "bal.lhs:TOC_W")
    bal.add_balance(
        "CRZ_Fn_target", val=5514.4, units="lbf", eq_units="lbf",
        use_mult=True, mult_val=0.9, ref0=5000.0, ref=7000.0,
    )
    prob_clean.model.connect("bal.CRZ_Fn_target", "CRZ.balance.rhs:FAR")
    prob_clean.model.connect("TOC.perf.Fn", "bal.lhs:CRZ_Fn_target")
    prob_clean.model.connect("CRZ.perf.Fn", "bal.rhs:CRZ_Fn_target")
    bal.add_balance(
        "SLS_Fn_target", val=28620.8, units="lbf", eq_units="lbf",
        use_mult=True, mult_val=1.2553, ref0=28000.0, ref=30000.0,
    )
    prob_clean.model.connect("bal.SLS_Fn_target", "SLS.balance.rhs:FAR")
    prob_clean.model.connect("RTO.perf.Fn", "bal.lhs:SLS_Fn_target")
    prob_clean.model.connect("SLS.perf.Fn", "bal.rhs:SLS_Fn_target")
    prob_clean.model.set_input_defaults("RTO_T4", 3400.0, units="degR")
    prob_clean.model.set_input_defaults("fan:PRdes", 1.300)
    prob_clean.model.set_input_defaults("lpc:PRdes", 3.000)

    # Ensure TOC.balance.rhs:hpc_PR, etc. match Rust
    prob_clean.setup()
    prob_clean.set_val("TOC.splitter.BPR", 23.7281)
    prob_clean.set_val("TOC.balance.rhs:hpc_PR", 55.0)
    prob_clean.set_val("TOC.opr_calc.FPR", 1.300)
    prob_clean.set_val("TOC.opr_calc.LPCPR", 3.000)
    prob_clean.set_val("SLS.fc.MN", 1e-6)
    prob_clean.set_val("SLS.balance.rhs:FAR", 28620.9, units="lbf")
    prob_clean.set_val("CRZ.balance.rhs:FAR", 5466.5, units="lbf")
    prob_clean.set_val("bal.rhs:TOC_BPR", 1.40)
    prob_clean.set_val("fan:PRdes", 1.300)
    prob_clean.set_val("lpc:PRdes", 3.000)
    prob_clean.set_val("T4_ratio.TR", 0.926470588)

    prob_clean["TOC.balance.FAR"] = 0.02650
    prob_clean["bal.TOC_W"] = 820.95
    prob_clean["TOC.balance.lpt_PR"] = 10.937
    prob_clean["TOC.balance.hpt_PR"] = 4.185
    prob_clean["TOC.fc.balance.Pt"] = 5.272
    prob_clean["TOC.fc.balance.Tt"] = 444.41

    FAR_guess = [0.02832, 0.02541, 0.02510]
    W_guess = [1916.13, 1734.44, 802.79]
    BPR_guess = [25.5620, 27.3467, 24.3233]
    fan_Nmech_guess = [2132.6, 1953.1, 2118.7]
    lp_Nmech_guess = [6611.2, 6054.5, 6567.9]
    hp_Nmech_guess = [22288.2, 21594.0, 20574.1]
    Pt_guess = [15.349, 14.696, 5.272]
    Tt_guess = [552.49, 545.67, 444.41]
    hpt_PR_guess = [4.210, 4.245, 4.197]
    lpt_PR_guess = [8.161, 7.001, 10.803]
    fan_Rline_guess = [1.7500, 1.7500, 1.9397]
    lpc_Rline_guess = [2.0052, 1.8632, 2.1075]
    hpc_Rline_guess = [2.0589, 2.0281, 1.9746]
    trq_guess = [52509.1, 41779.4, 22369.7]
    for i, pt in enumerate(prob_clean.model.od_pts):
        prob_clean[pt + ".balance.FAR"] = FAR_guess[i]
        prob_clean[pt + ".balance.W"] = W_guess[i]
        prob_clean[pt + ".balance.BPR"] = BPR_guess[i]
        prob_clean[pt + ".balance.fan_Nmech"] = fan_Nmech_guess[i]
        prob_clean[pt + ".balance.lp_Nmech"] = lp_Nmech_guess[i]
        prob_clean[pt + ".balance.hp_Nmech"] = hp_Nmech_guess[i]
        prob_clean[pt + ".fc.balance.Pt"] = Pt_guess[i]
        prob_clean[pt + ".fc.balance.Tt"] = Tt_guess[i]
        prob_clean[pt + ".hpt.PR"] = hpt_PR_guess[i]
        prob_clean[pt + ".lpt.PR"] = lpt_PR_guess[i]
        prob_clean[pt + ".fan.map.RlineMap"] = fan_Rline_guess[i]
        prob_clean[pt + ".lpc.map.RlineMap"] = lpc_Rline_guess[i]
        prob_clean[pt + ".hpc.map.RlineMap"] = hpc_Rline_guess[i]
        prob_clean[pt + ".gearbox.trq_base"] = trq_guess[i]

    prob_clean.set_solver_print(level=-1)
    return prob_clean


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=CACHE_DIR)
    parser.add_argument("--pycycle-repo", type=Path, default=os.environ.get("PYCYCLE_REPO"))
    args = parser.parse_args()

    gas = load_gas_table(args.data_dir / "air_jeta_full.gtgas")
    atm = load_atmosphere(args.data_dir / "atm_us1976.json")
    maps = load_maps(args.data_dir / "n3_maps.json")

    t0 = time.perf_counter()
    eng = build_n3_rust(gas, atm, maps)
    t_trace = (time.perf_counter() - t0) * 1e3
    t1 = time.perf_counter()
    sol = eng.solve()
    t_solve = (time.perf_counter() - t1) * 1e3
    print(f"Rust N+3 trace: {t_trace:.1f} ms | solve: {t_solve:.2f} ms | iters: {sol.iterations} | res: {sol.residual:.2e}")
    for pt in ("TOC", "RTO", "SLS", "CRZ"):
        print(f"  {pt}: Fn={sol[f'{pt}.perf.Fn']:.2f} lbf  TSFC={sol[f'{pt}.perf.TSFC']:.5f}  W={sol[f'{pt}.inlet.W']:.2f}")

    if args.pycycle_repo is not None:
        prob = build_n3_pycycle(Path(args.pycycle_repo))
        tp = time.perf_counter()
        prob.run_model()
        t_pyc = (time.perf_counter() - tp) * 1e3
        print(f"\npyCycle N+3 solve: {t_pyc:.1f} ms ({t_pyc / t_solve:.0f}x slower)")

        checks = [
            (f"{pt}.perf.{q}", f"{pt}.perf.{q}", u)
            for pt in ("TOC", "RTO", "SLS", "CRZ")
            for q, u in (("Fn", "lbf"), ("TSFC", None))
        ] + [
            (f"{pt}.inlet.W", f"{pt}.inlet.Fl_O:stat:W", "lbm/s")
            for pt in ("TOC", "RTO", "SLS", "CRZ")
        ] + [
            (f"{pt}.burner.Tt", f"{pt}.burner.Fl_O:tot:T", "degR")
            for pt in ("TOC", "RTO", "SLS", "CRZ")
        ]
        worst_val = 0.0
        worst_lbl = ""
        for rkey, pkey, units in checks:
            rv = sol[rkey]
            pv = float(np.asarray(prob.get_val(pkey, units=units)).ravel()[0])
            rel = abs(rv - pv) / max(abs(pv), 1e-12)
            if rel > worst_val:
                worst_val = rel
                worst_lbl = rkey
            print(f"  {rkey:18s} rust={rv:14.6f}  pyc={pv:14.6f}  rel={rel:.2e}")
        print(f"Worst value rel diff: {worst_val:.2e} ({worst_lbl})")
        assert worst_val < 1e-6, f"N+3 value mismatch: {worst_val:.2e} at {worst_lbl}"

        of_rust = ["TOC.perf.Fn", "CRZ.perf.Fn", "TOC.perf.TSFC", "RTO.perf.TSFC", "SLS.perf.TSFC", "CRZ.perf.TSFC", "RTO.inlet.W", "SLS.inlet.W", "SLS.burner.Tt"]
        of_pyc = [
            "TOC.perf.Fn", "CRZ.perf.Fn", "TOC.perf.TSFC", "RTO.perf.TSFC",
            "SLS.perf.TSFC", "CRZ.perf.TSFC", "RTO.inlet.Fl_O:stat:W",
            "SLS.inlet.Fl_O:stat:W", "SLS.burner.Fl_O:tot:T",
        ]
        wrt_rust = ["RTO_T4", "TR", "fan_PRdes", "lpc_PRdes", "OPR_des", "CRZ_ER"]
        wrt_pyc = ["RTO_T4", "T4_ratio.TR", "fan:PRdes", "lpc:PRdes", "TOC.balance.rhs:hpc_PR", "bal.rhs:TOC_BPR"]
        t_jr = time.perf_counter()
        J_r = eng.totals(of_rust, wrt_rust, sol.x)[0]
        t_jr = (time.perf_counter() - t_jr) * 1e3
        t_jp = time.perf_counter()
        J_p_dict = prob.compute_totals(of=of_pyc, wrt=wrt_pyc)
        t_jp = (time.perf_counter() - t_jp) * 1e3
        J_p = np.array([[float(np.asarray(J_p_dict[(o, w)]).ravel()[0]) for w in wrt_pyc] for o in of_pyc])
        row_scale = np.maximum(np.max(np.abs(J_p), axis=1, keepdims=True), 1e-12)
        worst_tot = float(np.max(np.abs(J_r - J_p) / row_scale))
        print(f"\nN+3 totals (9x6): rust={t_jr:.2f} ms  pyc={t_jp:.1f} ms  worst rel (row max)={worst_tot:.2e}")
        assert worst_tot < 1e-6, f"N+3 totals mismatch: {worst_tot:.2e}"


if __name__ == "__main__":
    main()
