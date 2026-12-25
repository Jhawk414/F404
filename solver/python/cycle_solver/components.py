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
    RGAS,
    SENG,
    TSTD,
    Engine,
    Flow,
    Var,
    log,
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
            self.e.names[self.pre + "size:" + key] = val.idx
            return val
        v = self.size[key]
        if isinstance(v, Var):
            return v
        return self.e.input("size:" + key, float(v))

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

    def duct(self, name: str, f: Flow, dPqP, MN=None, expMN=None):
        """Isenthalpic duct with optional Mach-exponent pressure loss scaling."""
        e = self.begin(name)
        if expMN:
            dPqP = (
                self.scale(name + ".s_dPqP", lambda: dPqP / f.MN ** expMN)
                * f.MN ** expMN
            )
        e.require(dPqP, 0.0, 0.999, "pressure loss fraction out of range")
        return self.show(e.total_h(f.W, f.far, f.P * (1.0 - dPqP), f.h), MN, name)

    def split(self, name: str, f: Flow, BPR, MN1=None, MN2=None):
        """Split flow into primary (``O1``) and bypass (``O2``) streams by ``BPR = W2 / W1``."""
        W1 = f.W / (1.0 + BPR)
        out = []
        for k, W, MN in (("1", W1, MN1), ("2", f.W - W1, MN2)):
            self.begin(f"{name}.O{k}")
            out.append(self.show(Flow(W, f.far, f.P, f.T, f.h, f.s), MN, f"{name}.O{k}"))
        return out

    def bleed_out(self, name: str, f: Flow, frac: Dict[str, object], MN=None):
        """Extract named bleed fractions ``{name: frac_W}`` from ``f``."""
        self.begin(name)
        bl = {k: (f.W * v, f.far, f.h) for k, v in frac.items()}
        W = f.W
        for q in bl.values():
            W = W - q[0]
        return self.show(Flow(W, f.far, f.P, f.T, f.h, f.s), MN, name), bl

    @staticmethod
    def mix_flows(a, b):
        """Mass-average two ``(W, far, h)`` streams (pyCycle ``ThermoAdd`` flow mode)."""
        w1 = a[0] / (1.0 + a[1])
        w2 = b[0] / (1.0 + b[1])
        W = a[0] + b[0]
        return W, (w1 * a[1] + w2 * b[1]) / (w1 + w2), (a[0] * a[2] + b[0] * b[2]) / W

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
        poly=None,
        Nc0=None,
        R0=None,
        bleed: Optional[Dict[str, tuple]] = None,
        W_from_map: bool = False,
        vane=None,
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
            if poly is not None:
                R = e.props(f.far, f.P, f.T, RGAS)
                Pe = f.P * PR
                eff = (e.h_isen(f.far, Pe, f.s) - f.h) / (
                    e.h_isen(f.far, Pe, f.s + R * log(e.const(PR)) * (1.0 / poly - 1.0))
                    - f.h
                )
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
            if vane is not None:
                Wc = Wc * vane(e, NcM)
            if W_from_map:
                f.W = Wc * de / rt
            else:
                e.residual(self.pre + name + " flow vs map", f.W * rt / de / Wc - 1.0)

        self._check_turbo(eff, PR)
        P_out = f.P * PR
        h_out = (e.h_isen(f.far, P_out, f.s) - f.h) / eff + f.h
        pw = f.W * (f.h - h_out)
        W = f.W
        bl = {}
        if bleed:
            for k, (fw, fh) in bleed.items():
                Wb = f.W * fw
                hb = f.h + fh * (h_out - f.h)
                pw = pw - Wb * (hb - h_out)
                W = W - Wb
                bl[k] = (Wb, f.far, hb)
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
        out_flow = self.show(e.total_h(W, f.far, P_out, h_out), MN, name)
        if bleed is not None:
            return out_flow, pwr_hp, bl
        return out_flow, pwr_hp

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
        poly=None,
        Np0=None,
        PR0=None,
        bleed=(),
        MN=None,
    ):
        Np0 = Np0 or m.defaults["NpMap"]
        PR0 = PR0 or m.defaults["PRmap"]
        e = self.begin(name)
        rt = sqrt(f.T / DEGR)
        Wp = f.W * rt / (f.P / PSI)
        Np = N / rt

        if self.design:
            if poly is not None:
                R = e.props(f.far, f.P, f.T, RGAS)
                Pe = f.P / PR
                eff = (f.h - e.h_isen(f.far, Pe, f.s + R * log(e.const(PR)) * (1.0 - poly))) / (
                    f.h - e.h_isen(f.far, Pe, f.s)
                )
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
            e.residual(self.pre + name + " flow vs map", Wp / (c[0] * self.scale(name + ".s_Wp")) - 1.0)
            eff = c[1] * self.scale(name + ".s_eff")

        self._check_turbo(eff, PR)
        P_out = f.P / PR
        hi = e.h_isen(f.far, P_out, f.s)
        pw = f.W * eff * (f.h - hi)
        h_out = f.h * (1.0 - eff) + hi * eff
        W, far, h = f.W, f.far, h_out
        for Wb, fb, hb, fP in bleed:
            if fP:
                p_in = f.P if fP == 1 else P_out + fP * (f.P - P_out)
                b = e.total_h(Wb, fb, p_in, hb)
                hbi = e.h_isen(fb, P_out, b.s)
                pw = pw + Wb * eff * (hb - hbi)
                hb = hb * (1.0 - eff) + hbi * eff
            W, far, h = self.mix_flows((W, far, h), (Wb, fb, hb))
        pwr_hp = pw / BTU * HP
        e.name(PR=PR, eff=eff, NpMap=NpM, PRmap=PRM, Np=Np, Wp=Wp, pwr=pwr_hp)
        return self.show(e.total_h(W, far, P_out, h), MN, name), pwr_hp

    def mixer(self, name: str, f1: Flow, f2: Flow, st2, A2, Pmix):
        """Constant-area momentum mixer; ``f1`` area is sized to match static pressure."""
        e = self.begin(name)
        if self.design:
            st1 = e.static_ps(f1, st2.P)
            A1 = f1.W * LBM / (st1.rho * st1.V) / IN2
            self.scale(name + ".area1", lambda: A1)
            A = A1 + A2
            self.scale(name + ".area", lambda: A)
        else:
            A1 = self.scale(name + ".area1")
            A = self.scale(name + ".area")
            st1 = e.static_area(f1, A1)
            e.residual(self.pre + name + " static pressure", st1.P / st2.P - 1.0)
        W, far, h = self.mix_flows((f1.W, f1.far, f1.h), (f2.W, f2.far, f2.h))
        o = e.total_h(W, far, Pmix * PSI, h)
        st = e.static_area(o, A)

        def _imp(q, a, w):
            return q.P * a * IN2 + w * LBM * q.V

        e.residual(
            self.pre + name + " impulse",
            _imp(st, A, W) / (_imp(st1, A1, f1.W) + _imp(st2, A2, f2.W)) - 1.0,
        )
        e.name(ER=f1.P / f2.P)
        return self.show(o), st

    def perf(self, Fg, ram, Wf, P2, P3, power=None):
        e = self.begin("perf")
        Fn = sum(Fg[1:], Fg[0]) - ram
        e.name(Fn=Fn, Fg=Fn + ram, OPR=P3 / P2)
        if Wf:
            w = sum(Wf[1:], Wf[0])
            e.name(TSFC=w * 3600.0 / Fn, Wfuel=w)
            if power is not None:
                e.name(PSFC=w * 3600.0 / power)
        return Fn

    def shaft(self, name: str, turb_pw, comp_pw, HPX=0.0, loss=0.0) -> None:
        self.begin(name)
        pt = sum(turb_pw[1:], turb_pw[0])
        pc = sum(comp_pw[1:], comp_pw[0])
        self.e.residual(self.pre + name + " power", (pt * (1.0 - loss) - HPX) / (-pc) - 1.0)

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
