"""Generic gas-turbine components built on ``cycle_solver`` primitives.

Component equations follow NASA Glenn pyCycle 4.4.1 (Apache License 2.0).
"""

from typing import Dict, Optional

from cycle_solver.engine import (
    BTU,
    DEGR,
    FT,
    GC,
    HP,
    IN2,
    LBM,
    PSI,
    PSTD,
    SENG,
    TSTD,
    Engine,
    Flow,
    maximum,
    sqrt,
)


class Cycle:
    """Tracks design-time sizing vs. off-design scaling for a traced engine."""

    def __init__(
        self,
        engine: Engine,
        size: Optional[Dict[str, float]],
        design: bool,
        prefix: str = "",
    ) -> None:
        self.e = engine
        self.size = size or {}
        self.design = design
        self.out: Dict[str, object] = {}
        self.pre = prefix

    def scale(self, key: str, make=None):
        if self.design:
            val = self.e.const(make())
            self.out[key] = val
            self.e.names["size:" + key] = val.idx
            return val
        return self.e.input("size:" + key, float(self.size[key]))

    def begin(self, name: str) -> Engine:
        self.e.scope = self.pre + name
        return self.e

    def statics(self, name: str, f: Flow, MN=None):
        e = self.e
        if self.design:
            st = e.static_mach(f, MN)
            area = f.W * LBM / (st.rho * st.V) / IN2
            self.scale(name + ".area", lambda: area)
        else:
            area = self.scale(name + ".area")
            st = e.static_area(f, area)
        e.name(MN=st.V / st.a, Ps=st.P / PSI, area=area)
        return st

    def show(self, f: Flow, MN=None, name: Optional[str] = None) -> Flow:
        kwargs = {"Tt": f.T / DEGR, "Pt": f.P / PSI, "ht": f.h / BTU, "S": f.s / SENG}
        if f.W is not None:
            kwargs["W"] = f.W
        self.e.name(**kwargs)
        if MN is not None:
            st = self.statics(name, f, MN)
            f.MN = st.V / st.a
        return f

    def _check_turbo(self, eff, PR) -> None:
        self.e.require(eff, 1e-3, 1.0, "efficiency out of range")
        self.e.require(PR, 1.0, 1e3, "pressure ratio must exceed 1")

    def flight(self, alt, MN, dTs=0.0):
        return self.e.flight(
            self.e.const(alt),
            self.e.const(MN),
            self.e.const(dTs),
            scope=self.pre + "fc",
        )

    def inlet(self, name: str, fc, W, ram=1.0, MN=None):
        e = self.begin(name)
        _ps, V, _ht, Tt, Pt, _s0 = fc
        f = self.show(e.total_T(W, 0.0, Pt * ram, Tt), MN, name)
        fram = W * (V / FT) / GC
        e.name(F_ram=fram)
        return f, fram

    def duct(self, name: str, f: Flow, dPqP, MN=None):
        e = self.begin(name)
        e.require(dPqP, 0.0, 0.999, "pressure loss fraction out of range")
        return self.show(e.total_h(f.W, f.far, f.P * (1.0 - dPqP), f.h), MN, name)

    def compressor(
        self,
        name: str,
        f: Flow,
        N,
        m,
        *,
        Rline=None,
        PR=None,
        eff=None,
        Nc0=None,
        R0=None,
        W_from_map: bool = False,
        MN=None,
    ):
        Nc0 = Nc0 or m.defaults["NcMap"]
        R0 = R0 or m.defaults["RlineMap"]
        e = self.begin(name)
        th = f.T / DEGR / TSTD
        rt = sqrt(th)
        de = f.P / PSI / PSTD
        Nc = N / rt

        if self.design:
            c = e.map2(m, e.const(Nc0), e.const(R0))
            Wc = f.W * rt / de
            NcM, RlM = e.const(Nc0), e.const(R0)
            self.scale(name + ".s_Nc", lambda: Nc / Nc0)
            self.scale(name + ".s_Wc", lambda: Wc / c[0])
            self.scale(name + ".s_PR", lambda: (PR - 1.0) / (c[2] - 1.0))
            self.scale(name + ".s_eff", lambda: eff / c[1])
        else:
            NcM = Nc / self.scale(name + ".s_Nc")
            RlM = Rline
            c = e.map2(m, NcM, RlM)
            Wc = c[0] * self.scale(name + ".s_Wc")
            PR = (c[2] - 1.0) * self.scale(name + ".s_PR") + 1.0
            eff = c[1] * self.scale(name + ".s_eff")
            if W_from_map:
                f.W = Wc * de / rt
            else:
                e.residual(name + " flow vs map", f.W * rt / de / Wc - 1.0)

        self._check_turbo(eff, PR)
        P_out = f.P * PR
        h_out = (e.h_isen(f.far, P_out, f.s) - f.h) / eff + f.h
        pw = f.W * (f.h - h_out)
        rline_stall = m.rline_stall if m.rline_stall is not None else 1.0
        stall = e.map2(m, NcM, e.const(rline_stall), flag=False)
        smn = ((c[0] / stall[0]) / (c[2] / stall[2]) - 1.0) * 100.0
        pwr_hp = pw / BTU * HP
        e.name(
            PR=PR,
            eff=eff,
            Nc=Nc,
            Wc=Wc,
            NcMap=NcM,
            Rline=RlM,
            WcMap=c[0],
            PRmap=c[2],
            SMN=smn,
            pwr=pwr_hp,
        )
        return self.show(e.total_h(f.W, f.far, P_out, h_out), MN, name), pwr_hp

    def burner(self, name: str, f: Flow, FAR, dPqP=0.0, eff=1.0, MN=None):
        e = self.begin(name)
        Wa = f.W / (1.0 + f.far)
        Wf = Wa * FAR
        W_out = f.W + Wf
        e.require(dPqP, 0.0, 0.999, "burner pressure loss fraction out of range")
        e.require(eff, 1e-3, 1.0, "combustion efficiency out of range")
        e.name(FAR=FAR, Wfuel=Wf, dPqP=dPqP, eta=eff)
        return (
            self.show(
                e.total_h(W_out, f.far + eff * FAR, f.P * (1.0 - dPqP), f.W * f.h / W_out),
                MN,
                name,
            ),
            Wf,
        )

    def turbine(
        self,
        name: str,
        f: Flow,
        N,
        m,
        PR,
        *,
        eff=None,
        Np0=None,
        PR0=None,
        MN=None,
    ):
        Np0 = Np0 or m.defaults["NpMap"]
        PR0 = PR0 or m.defaults["PRmap"]
        e = self.begin(name)
        rt = sqrt(f.T / DEGR)
        Wp = f.W * rt / (f.P / PSI)
        Np = N / rt

        if self.design:
            c = e.map2(m, e.const(Np0), e.const(PR0))
            NpM, PRM = e.const(Np0), e.const(PR0)
            self.scale(name + ".s_Np", lambda: Np / Np0)
            self.scale(name + ".s_Wp", lambda: Wp / c[0])
            self.scale(name + ".s_PR", lambda: (PR - 1.0) / (PR0 - 1.0))
            self.scale(name + ".s_eff", lambda: eff / c[1])
        else:
            NpM = Np / self.scale(name + ".s_Np")
            PRM = (PR - 1.0) / self.scale(name + ".s_PR") + 1.0
            c = e.map2(m, NpM, PRM)
            e.residual(name + " flow vs map", Wp / (c[0] * self.scale(name + ".s_Wp")) - 1.0)
            eff = c[1] * self.scale(name + ".s_eff")

        self._check_turbo(eff, PR)
        P_out = f.P / PR
        hi = e.h_isen(f.far, P_out, f.s)
        pw = f.W * eff * (f.h - hi)
        h_out = f.h * (1.0 - eff) + hi * eff
        pwr_hp = pw / BTU * HP
        e.name(PR=PR, eff=eff, NpMap=NpM, PRmap=PRM, Np=Np, Wp=Wp, pwr=pwr_hp)
        return self.show(e.total_h(f.W, f.far, P_out, h_out), MN, name), pwr_hp

    def shaft(self, name: str, turb_pw, comp_pw, HPX=0.0, loss=0.0) -> None:
        self.begin(name)
        pt = sum(turb_pw[1:], turb_pw[0])
        pc = sum(comp_pw[1:], comp_pw[0])
        self.e.residual(name + " power", (pt * (1.0 - loss) - HPX) / (-pc) - 1.0)

    def nozzle(self, name: str, f: Flow, Pamb, Cv=1.0, unchoked=False):
        e = self.begin(name)
        th = e.static_mach(f, 1.0)
        ex = e.static_ps(f, Pamb)
        if unchoked:
            th = e.static_ps(f, maximum(th.P, Pamb))
        A8 = f.W * LBM / (th.rho * th.V) / IN2
        e.name(V_ideal=ex.V / FT)
        if unchoked == "CV":
            ex = th
        Fg = f.W / GC * (ex.V / FT) * Cv
        if unchoked == "CV":
            Fg = Fg + (th.P - Pamb) / PSI * A8
        e.name(
            Fg=Fg,
            A8=A8,
            PR=f.P / Pamb,
            V9=ex.V / FT,
            MN9=ex.V / ex.a,
            A9=f.W * LBM / (ex.rho * ex.V) / IN2,
            MN8=th.V / th.a,
        )
        return Fg, A8

    def sizes(self, sol) -> Dict[str, float]:
        return {k: sol["size:" + k] for k in self.out}
