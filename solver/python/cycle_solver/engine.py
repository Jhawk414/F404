"""Python tracing API over the Rust cycle core."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from cycle_solver._cycle_core import AtmosphereTable, GasTable, Program

# Unit conversion constants matching pyCycle / OpenMDAO
DEGR = 1.0 / 1.8
PSI = 6894.75729317
BTU = 2326.0
SENG = 4186.8
LBM = 0.45359237
FT = 0.3048
IN2 = 0.00064516
GC = 32.174
HP = 1.4148532
TSTD = 518.67
PSTD = 14.695951

# Property indices expected by the Rust Props op
H, S, GAM, CP, CV, RHO, RGAS = range(7)

# Operation kind codes matching cycle_core::Kind
(
    ADD,
    SUB,
    MUL,
    DIV,
    POW,
    SQRT,
    EXP,
    LOG,
    MAXI,
    T_H,
    H_S,
    PROP,
    ST_MN,
    ST_A,
    ST_PS,
    MAP,
    TAB,
    FLIGHT,
) = range(18)


class Var:
    """Traced scalar variable. Arithmetic records operations onto its ``Engine``."""

    __slots__ = ("engine", "idx")
    __array_priority__ = 100

    def __init__(self, engine: "Engine", idx: int) -> None:
        self.engine = engine
        self.idx = idx

    def __add__(self, other):
        return self.engine.op(ADD, self, other)

    def __sub__(self, other):
        return self.engine.op(SUB, self, other)

    def __mul__(self, other):
        return self.engine.op(MUL, self, other)

    def __truediv__(self, other):
        return self.engine.op(DIV, self, other)

    def __pow__(self, other):
        if not isinstance(other, Var) and other == 2:
            return self.engine.op(MUL, self, self)
        return self.engine.op(POW, self, other)

    def __radd__(self, other):
        return self.engine.op(ADD, other, self)

    def __rsub__(self, other):
        return self.engine.op(SUB, other, self)

    def __rmul__(self, other):
        return self.engine.op(MUL, other, self)

    def __rtruediv__(self, other):
        return self.engine.op(DIV, other, self)

    def __rpow__(self, other):
        return self.engine.op(POW, other, self)

    def __neg__(self):
        return self.engine.op(SUB, 0.0, self)

    def __bool__(self):
        raise TypeError(
            "a traced value has no truth value: branching on it in Python would "
            "freeze at trace time. Use maximum() or a schedule table instead."
        )

    __lt__ = __gt__ = __le__ = __ge__ = __eq__ = __ne__ = lambda self, other: self.__bool__()


def sqrt(x):
    return x.engine.op(SQRT, x)


def exp(x):
    return x.engine.op(EXP, x)


def log(x):
    return x.engine.op(LOG, x)


def maximum(a, b):
    eng = a.engine if isinstance(a, Var) else b.engine
    return eng.op(MAXI, a, b)


@dataclass
class Flow:
    """Total thermodynamic state: W [lbm/s], far, P [Pa], T [K], h [J/kg], s [J/kg/K]."""

    W: Optional[Var]
    far: Var
    P: Var
    T: Var
    h: Var
    s: Var
    MN: Optional[Var] = None


@dataclass
class Static:
    """Static flow state returned by static_mach / static_area / static_ps."""

    P: Var
    T: Var
    rho: Var
    V: Var
    a: Var


class Solution(Mapping):
    """Immutable converged point mapping variable names to float values, with metadata."""

    def __init__(
        self,
        names: Dict[str, int],
        values: np.ndarray,
        x: np.ndarray,
        off_map: List[str],
        iterations: int,
        residual: float,
    ) -> None:
        self.names = names
        self.values = values
        self.x = x
        self.off_map = off_map
        self.iterations = iterations
        self.residual = residual

    def __getitem__(self, key: str) -> float:
        if key not in self.names:
            tail = key.split(".")[-1]
            close = [n for n in self.names if tail in n][:8]
            raise KeyError(f"{key!r}; close names: {close}")
        return float(self.values[self.names[key]])

    def __iter__(self):
        return iter(self.names)

    def __len__(self) -> int:
        return len(self.names)

    def __repr__(self) -> str:
        return f"Solution(vars={len(self.names)}, iters={self.iterations}, res={self.residual:.2e}, off_map={self.off_map!r})"


class Engine:
    """Traces components into a Rust ``Program`` and solves single or batch points."""

    def __init__(self, name: str, gas: GasTable, atm: AtmosphereTable) -> None:
        self.title = name
        self.gas = gas
        self.atm = atm
        self._prog = Program(gas, atm)
        self.names: Dict[str, int] = {}
        self.scope = name
        self._const: Dict[str, Var] = {}
        self.inputs: List[str] = []
        self.defaults: List[float] = []
        self.unk: List[str] = []
        self.x0: List[float] = []
        self.maps: List[str] = []
        self.done = False

    @property
    def n_vars(self) -> int:
        return self._prog.n_vars

    @property
    def unused_inputs(self) -> List[str]:
        idx_to_name = {v: k for k, v in self.names.items()}
        return [idx_to_name.get(i, str(i)) for i in self._prog.unused_inputs]

    def _require_mutable(self) -> None:
        if self.done:
            raise RuntimeError("cannot modify an Engine after finish() has been called")

    def _register_name(self, full: str, idx: int) -> None:
        if full in self.names:
            raise ValueError(f"duplicate variable name {full!r}")
        self.names[full] = idx

    # -- tracing
    def var(self, init: float = 0.0, name: str = "") -> Var:
        self._require_mutable()
        idx = self._prog.add_var(float(init), name)
        return Var(self, idx)

    def const(self, x) -> Var:
        if isinstance(x, Var):
            if x.engine is not self:
                raise ValueError(
                    f"cannot mix a Var from engine {x.engine.title!r} into {self.title!r}"
                )
            return x
        self._require_mutable()
        fx = float(x)
        key = fx.hex()
        if key not in self._const:
            self._const[key] = self.var(fx, f"{fx:g}")
        return self._const[key]

    def op(self, kind: int, *args, param: int = 0, nout: int = 1):
        self._require_mutable()
        in_idx = [self.const(a).idx for a in args]
        outs = [self.var(0.0, f"{self.scope} intermediate") for _ in range(nout)]
        self._prog.add_op(kind, int(param), in_idx, [o.idx for o in outs], self.scope)
        return outs[0] if nout == 1 else outs

    def name(self, **kwargs) -> None:
        self._require_mutable()
        for k, v in kwargs.items():
            full = f"{self.scope}.{k}" if self.scope != self.title else k
            var = self.const(v)
            self._register_name(full, var.idx)
            self._prog.set_name(var.idx, full)

    def input(self, name: str, default: float) -> Var:
        self._require_mutable()
        if name in self.names:
            raise ValueError(f"duplicate variable name {name!r}")
        v = self.var(default, name)
        self._prog.add_input(v.idx)
        self.inputs.append(name)
        self.defaults.append(float(default))
        self.names[name] = v.idx
        return v

    def unknown(
        self,
        name: str,
        guess: float,
        lo: float = -1e30,
        hi: float = 1e30,
        scale: float = 0.0,
    ) -> Var:
        self._require_mutable()
        if name in self.names:
            raise ValueError(f"duplicate variable name {name!r}")
        v = self.var(guess, name)
        self._prog.add_unknown(v.idx, float(lo), float(hi), float(scale))
        self.unk.append(name)
        self.x0.append(float(guess))
        self.names[name] = v.idx
        return v

    def residual(self, name: str, v: Var) -> None:
        self._require_mutable()
        key = "r:" + name
        if key in self.names:
            raise ValueError(f"duplicate variable name {key!r}")
        v = self.const(v)
        self._prog.add_residual(v.idx)
        self.names[key] = v.idx
        self._prog.set_name(v.idx, name)

    def require(self, v, lo: float, hi: float, why: str) -> None:
        self._require_mutable()
        var = self.const(v)
        self._prog.add_check(var.idx, float(lo), float(hi), why, self.scope)

    # -- thermo and map primitives
    def total_h(self, W, far, P, h) -> Flow:
        T, ent = self.op(T_H, far, P, h, nout=2)
        return Flow(W, self.const(far), P, T, h, ent)

    def total_T(self, W, far, P, T) -> Flow:
        h, ent = self.props(far, P, T, H, S)
        return Flow(W, self.const(far), P, T, h, ent)

    def h_isen(self, far, P, ent) -> Var:
        return self.op(H_S, far, P, ent)

    def props(self, far, P, T, *which):
        param = sum(k << (4 * i) for i, k in enumerate(which))
        return self.op(PROP, far, P, T, param=param, nout=len(which))

    def static_mach(self, f: Flow, MN) -> Static:
        return Static(*self.op(ST_MN, f.far, f.s, f.h, MN, f.P, nout=5))

    def static_area(self, f: Flow, A) -> Static:
        return Static(*self.op(ST_A, f.far, f.s, f.h, A * IN2, f.W * LBM, f.P, nout=5))

    def static_ps(self, f: Flow, Ps) -> Static:
        return Static(*self.op(ST_PS, f.far, f.s, f.h, Ps, nout=5))

    def map2(self, m, x, y, flag: bool = True):
        z_flat = np.ascontiguousarray(m.z.reshape(-1), dtype=float)
        k = self._prog.add_map(
            m.x,
            m.y,
            z_flat,
            int(m.z.shape[2]),
            m.x_name if flag else "",
            m.y_name if flag else "",
        )
        if flag:
            self.maps.extend([f"{self.scope}.{m.x_name}", f"{self.scope}.{m.y_name}"])
            if len(self.maps) > 63:
                raise ValueError(
                    "more than 63 map axes in one engine: the off-map flag word is full"
                )
        return self.op(MAP, x, y, param=k, nout=int(m.z.shape[2]))

    def schedule(self, x, xs, ys) -> Var:
        xs_a = np.ascontiguousarray(xs, dtype=float)
        ys_a = np.ascontiguousarray(ys, dtype=float)
        k = self._prog.add_table(xs_a, ys_a)
        return self.op(TAB, x, param=k)

    def flight(self, alt, MN, dTs, scope: str = "fc"):
        self.scope = scope
        r = self.op(FLIGHT, alt, MN, dTs, nout=6)
        self.name(Ps=r[0] / PSI, V=r[1] / FT, Tt=r[3] / DEGR, Pt=r[4] / PSI)
        return r

    # -- solving and derivatives
    def finish(self) -> "Engine":
        self._prog.finish()
        self.done = True
        return self

    def decode_flags(self, flag_word: int) -> List[str]:
        val = int(flag_word)
        out = [name for k, name in enumerate(self.maps) if (val >> k) & 1]
        if val >> 63:
            out.append("gas table FAR")
        return out

    def _pack_inputs(self, inp: Dict[str, object]) -> Tuple[int, np.ndarray]:
        bad = set(inp) - set(self.inputs)
        if bad:
            raise KeyError(f"unknown input(s) {sorted(bad)}; valid: {self.inputs}")
        n = max([int(np.size(v)) for v in inp.values()] + [1])
        arr = np.empty((n, len(self.inputs)), dtype=float)
        for j, (name, default) in enumerate(zip(self.inputs, self.defaults)):
            arr[:, j] = inp.get(name, default)
        return n, np.ascontiguousarray(arr, dtype=float)

    def solve_many(
        self,
        inp: Dict[str, object],
        x0=None,
        *,
        chain: bool = False,
        strict: bool = False,
        threads: int = 1,
        block: int = 0,
        return_values: bool = True,
    ):
        """Solve a batch of operating points.

        When ``chain=True``, points are solved in fixed-size blocks where each
        converged point warm-starts the next point in the same block. If
        ``block=0``, the core chooses a deterministic block size independent of
        ``threads`` (``min(64, max(n, 1))``) so results do not depend on thread
        count. Pass a positive ``block=k`` to override the chain length.
        """
        n, inp_arr = self._pack_inputs(inp)
        x_arr = np.empty((n, len(self.unk)), dtype=float)
        x_arr[:] = self.x0 if x0 is None else x0
        x_arr = np.ascontiguousarray(x_arr, dtype=float)
        return self._prog.solve_many(
            inp_arr,
            x_arr,
            chain=chain,
            strict=strict,
            threads=threads,
            block=block,
            return_values=return_values,
        )

    def solve(self, x0=None, *, strict: bool = False, **inp) -> Solution:
        n, _ = self._pack_inputs(inp)
        if n != 1:
            raise ValueError(
                f"solve() accepts a single point, got {n}; use solve_many() for batches"
            )
        X, V, F, iters, resids, errs = self.solve_many(
            inp, x0=x0, strict=strict, return_values=True
        )
        if errs[0] is not None:
            raise errs[0]
        return Solution(
            self.names,
            V[0],
            X[0],
            self.decode_flags(F[0]),
            int(iters[0]),
            float(resids[0]),
        )

    def totals(
        self,
        of: Sequence[str],
        wrt: Sequence[str],
        x,
        inp: Optional[Dict[str, object]] = None,
        *,
        threads: int = 1,
    ) -> np.ndarray:
        x_arr = np.ascontiguousarray(np.atleast_2d(x), dtype=float)
        n = x_arr.shape[0]
        inp_dict = inp or {}
        bad = set(inp_dict) - set(self.inputs)
        if bad:
            raise KeyError(f"unknown input(s) {sorted(bad)}; valid: {self.inputs}")
        inp_arr = np.empty((n, len(self.inputs)), dtype=float)
        for j, (name, default) in enumerate(zip(self.inputs, self.defaults)):
            inp_arr[:, j] = inp_dict.get(name, default)
        of_idx = [self.names[k] for k in of]
        wrt_idx = [self.names[k] for k in wrt]
        return self._prog.totals(
            np.ascontiguousarray(inp_arr, dtype=float),
            x_arr,
            of_idx,
            wrt_idx,
            threads=threads,
        )


def through_design(
    des: Engine,
    od: Engine,
    of: Sequence[str],
    wrt: Sequence[str],
    xd,
    xo,
    din: Optional[Dict[str, object]] = None,
    oin: Optional[Dict[str, object]] = None,
) -> np.ndarray:
    """Compute d(od[of]) / d(wrt) including re-sizing through every ``size:*`` input.

    Formula proved in ``proofs/CycleProofs/Totals.lean``: ``hasFDerivAt_through_design``.
    """
    unknown_of = [name for name in of if name not in od.names]
    if unknown_of:
        raise KeyError(f"unknown output(s) in through_design: {unknown_of}")

    wrt_list = list(wrt)
    if len(set(wrt_list)) != len(wrt_list):
        raise ValueError(f"duplicate input(s) in through_design wrt: {wrt_list}")

    shared: List[str] = []
    od_map: Dict[str, str] = {}
    for w in wrt_list:
        if w.startswith("OD:"):
            od_name = w[3:]
            if od_name not in od.inputs:
                raise KeyError(f"unknown off-design input {w!r}; valid: {od.inputs}")
            if od_name in od_map:
                raise ValueError(
                    f"colliding wrt entries {od_map[od_name]!r} and {w!r} map to {od_name!r}"
                )
            od_map[od_name] = w
        else:
            in_des = w in des.inputs
            in_od = w in od.inputs
            if not (in_des or in_od):
                raise KeyError(
                    f"unknown input {w!r}; valid design inputs: {des.inputs}; "
                    f"off-design inputs: {od.inputs}"
                )
            if in_des:
                shared.append(w)
            if in_od:
                if w in od_map:
                    raise ValueError(
                        f"colliding wrt entries {od_map[w]!r} and {w!r} map to {w!r}"
                    )
                od_map[w] = w

    sizes = [name for name in od.inputs if name.startswith("size:")]
    j_od = od.totals(of, sizes + list(od_map.keys()), xo, oin)[0]
    j_des = des.totals(sizes, shared, xd, din)[0] if (sizes and shared) else np.zeros((len(sizes), 0))

    out = np.zeros((len(of), len(wrt_list)), dtype=float)
    for j, w in enumerate(shared):
        out[:, wrt_list.index(w)] += j_od[:, : len(sizes)] @ j_des[:, j]
    for j, orig in enumerate(od_map.values()):
        out[:, wrt_list.index(orig)] += j_od[:, len(sizes) + j]
    return out
