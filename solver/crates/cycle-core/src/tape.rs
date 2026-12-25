//! Traced operation list (`Program`) and generic scalar interpreter.

use std::sync::Arc;

use crate::data::{AtmosphereTable, GasTable};
use crate::error::{fail, ErrorCode, Result};
use crate::num::Num;
use crate::thermo::{cell, flight, static_state, within, FlightMemo, Gas, Known, Prop, INF};

/// 2-D bilinearly interpolated map stored inside a `Program`.
#[derive(Clone, Debug)]
pub struct MapData {
    pub x: Vec<f64>,
    pub y: Vec<f64>,
    pub z: Vec<f64>,
    pub n: usize,
    pub names: [String; 2],
}

/// 1-D piecewise-linear schedule table.
#[derive(Clone, Debug)]
pub struct Table1D {
    pub x: Vec<f64>,
    pub y: Vec<f64>,
}

/// Physical range check attached to a component variable.
#[derive(Clone, Debug)]
pub struct Limit {
    pub lo: f64,
    pub hi: f64,
    pub why: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(i32)]
pub enum Kind {
    Add = 0,
    Sub = 1,
    Mul = 2,
    Div = 3,
    Pow = 4,
    Sqrt = 5,
    Exp = 6,
    Log = 7,
    Max = 8,
    TFromH = 9,
    HFromS = 10,
    Props = 11,
    StaticMach = 12,
    StaticArea = 13,
    StaticPs = 14,
    Map = 15,
    Table = 16,
    Flight = 17,
    Check = 18,
}

impl Kind {
    pub fn from_i32(v: i32) -> Result<Self> {
        match v {
            0 => Ok(Kind::Add),
            1 => Ok(Kind::Sub),
            2 => Ok(Kind::Mul),
            3 => Ok(Kind::Div),
            4 => Ok(Kind::Pow),
            5 => Ok(Kind::Sqrt),
            6 => Ok(Kind::Exp),
            7 => Ok(Kind::Log),
            8 => Ok(Kind::Max),
            9 => Ok(Kind::TFromH),
            10 => Ok(Kind::HFromS),
            11 => Ok(Kind::Props),
            12 => Ok(Kind::StaticMach),
            13 => Ok(Kind::StaticArea),
            14 => Ok(Kind::StaticPs),
            15 => Ok(Kind::Map),
            16 => Ok(Kind::Table),
            17 => Ok(Kind::Flight),
            18 => Ok(Kind::Check),
            _ => fail(
                ErrorCode::InvalidModel,
                "program",
                "op_kind",
                v as f64,
                0.0,
                18.0,
                "unknown operation kind",
            ),
        }
    }
}

#[derive(Clone, Debug)]
pub struct Op {
    pub kind: Kind,
    pub param: usize,
    pub ins: [u32; 6],
    pub ni: usize,
    /// First output variable index; outputs are consecutive `[out..out + no]`.
    pub out: usize,
    pub no: usize,
    pub comp: String,
}

impl Op {
    #[inline]
    pub fn inputs(&self) -> &[u32] {
        &self.ins[..self.ni]
    }
}

#[derive(Clone, Debug)]
pub struct Unknown {
    pub var: usize,
    pub lo: f64,
    pub hi: f64,
    pub scale: f64,
}

/// Group of derivative seeds evaluated together and only the ops they reach.
#[derive(Clone, Debug)]
pub struct Chunk {
    pub seeds: Vec<usize>,
    pub ops: Vec<u32>,
}

pub const LANES: usize = 8;

/// Traced, validated cycle program owning immutable `Arc` references to its tables.
#[derive(Clone, Debug)]
pub struct Program {
    pub gas: Arc<GasTable>,
    pub atm: Arc<AtmosphereTable>,
    pub init: Vec<f64>,
    pub names: Vec<String>,
    pub ops: Vec<Op>,
    pub maps: Vec<MapData>,
    pub tables: Vec<Table1D>,
    pub limits: Vec<Limit>,
    pub inputs: Vec<usize>,
    pub outputs: Vec<usize>,
    pub residuals: Vec<usize>,
    pub unk: Vec<Unknown>,
    pub active: Vec<bool>,
    pub inert: Vec<u32>,
    pub live: Vec<u32>,
    pub report: Vec<u32>,
    pub chunks: Vec<Chunk>,
    pub unused_inputs: Vec<usize>,
    pub finished: bool,
}

impl Program {
    pub fn new(gas: Arc<GasTable>, atm: Arc<AtmosphereTable>) -> Self {
        Self {
            gas,
            atm,
            init: Vec::new(),
            names: Vec::new(),
            ops: Vec::new(),
            maps: Vec::new(),
            tables: Vec::new(),
            limits: Vec::new(),
            inputs: Vec::new(),
            outputs: Vec::new(),
            residuals: Vec::new(),
            unk: Vec::new(),
            active: Vec::new(),
            inert: Vec::new(),
            live: Vec::new(),
            report: Vec::new(),
            chunks: Vec::new(),
            unused_inputs: Vec::new(),
            finished: false,
        }
    }

    fn check_mutable(&self) -> Result<()> {
        if self.finished {
            return fail(
                ErrorCode::InvalidModel,
                "engine",
                "finished",
                f64::NAN,
                f64::NAN,
                f64::NAN,
                "cannot modify a program after finish() has been called",
            );
        }
        Ok(())
    }

    pub fn add_var(&mut self, init: f64, name: impl Into<String>) -> Result<usize> {
        self.check_mutable()?;
        self.init.push(init);
        self.names.push(name.into());
        Ok(self.init.len() - 1)
    }

    pub fn set_name(&mut self, var: usize, name: impl Into<String>) -> Result<()> {
        self.check_mutable()?;
        if var >= self.names.len() {
            return fail(
                ErrorCode::InvalidModel,
                "program",
                "var",
                var as f64,
                0.0,
                (self.names.len().saturating_sub(1)) as f64,
                "variable index out of range",
            );
        }
        self.names[var] = name.into();
        if !self.outputs.contains(&var) {
            self.outputs.push(var);
        }
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    pub fn add_op(
        &mut self,
        kind: Kind,
        param: usize,
        inputs: &[usize],
        outputs: &[usize],
        comp: impl Into<String>,
    ) -> Result<()> {
        self.check_mutable()?;
        if inputs.len() > 6 {
            return fail(
                ErrorCode::InvalidModel,
                "program",
                "op_inputs",
                inputs.len() as f64,
                0.0,
                6.0,
                "operation exceeds maximum of 6 inputs",
            );
        }
        if outputs.is_empty() {
            return fail(
                ErrorCode::InvalidModel,
                "program",
                "op_outputs",
                0.0,
                1.0,
                16.0,
                "operation must produce at least one output",
            );
        }
        for w in outputs.windows(2) {
            if w[1] != w[0] + 1 {
                return fail(
                    ErrorCode::InvalidModel,
                    "program",
                    "op_outputs",
                    w[1] as f64,
                    (w[0] + 1) as f64,
                    (w[0] + 1) as f64,
                    "operation output indices must be consecutive",
                );
            }
        }
        let mut ins = [0u32; 6];
        for (dst, &src) in ins.iter_mut().zip(inputs) {
            *dst = src as u32;
        }
        self.ops.push(Op {
            kind,
            param,
            ins,
            ni: inputs.len(),
            out: outputs[0],
            no: outputs.len(),
            comp: comp.into(),
        });
        Ok(())
    }

    pub fn add_map(
        &mut self,
        x: Vec<f64>,
        y: Vec<f64>,
        z: Vec<f64>,
        n: usize,
        x_name: impl Into<String>,
        y_name: impl Into<String>,
    ) -> Result<usize> {
        self.check_mutable()?;
        if x.len() < 2 || y.len() < 2 {
            return fail(
                ErrorCode::InvalidModel,
                "map",
                "axis_len",
                x.len().min(y.len()) as f64,
                2.0,
                INF,
                "map axes must have at least 2 points",
            );
        }
        if z.len() != x.len() * y.len() * n {
            return fail(
                ErrorCode::InvalidModel,
                "map",
                "z_len",
                z.len() as f64,
                (x.len() * y.len() * n) as f64,
                (x.len() * y.len() * n) as f64,
                "map data size does not match axis lengths",
            );
        }
        self.maps.push(MapData {
            x,
            y,
            z,
            n,
            names: [x_name.into(), y_name.into()],
        });
        Ok(self.maps.len() - 1)
    }

    pub fn add_table(&mut self, x: Vec<f64>, y: Vec<f64>) -> Result<usize> {
        self.check_mutable()?;
        if x.len() < 2 || x.len() != y.len() {
            return fail(
                ErrorCode::InvalidModel,
                "table",
                "len",
                x.len() as f64,
                2.0,
                INF,
                "schedule table axes must have matching length >= 2",
            );
        }
        for (i, (&xv, &yv)) in x.iter().zip(&y).enumerate() {
            if !xv.is_finite() {
                return fail(
                    ErrorCode::BadInput,
                    "table",
                    "x",
                    xv,
                    f64::NEG_INFINITY,
                    f64::INFINITY,
                    &format!("schedule table x value at index {i} is not finite"),
                );
            }
            if !yv.is_finite() {
                return fail(
                    ErrorCode::BadInput,
                    "table",
                    "y",
                    yv,
                    f64::NEG_INFINITY,
                    f64::INFINITY,
                    &format!("schedule table y value at index {i} is not finite"),
                );
            }
        }
        for w in x.windows(2) {
            if w[1] <= w[0] {
                return fail(
                    ErrorCode::InvalidModel,
                    "table",
                    "x",
                    w[1],
                    w[0],
                    INF,
                    "schedule table x axis must be strictly increasing",
                );
            }
        }
        self.tables.push(Table1D { x, y });
        Ok(self.tables.len() - 1)
    }

    pub fn add_check(
        &mut self,
        var: usize,
        lo: f64,
        hi: f64,
        why: impl Into<String>,
        comp: impl Into<String>,
    ) -> Result<()> {
        self.check_mutable()?;
        self.limits.push(Limit {
            lo,
            hi,
            why: why.into(),
        });
        let out = self.add_var(0.0, "")?;
        let mut ins = [0u32; 6];
        ins[0] = var as u32;
        self.ops.push(Op {
            kind: Kind::Check,
            param: self.limits.len() - 1,
            ins,
            ni: 1,
            out,
            no: 1,
            comp: comp.into(),
        });
        Ok(())
    }

    pub fn add_input(&mut self, var: usize) -> Result<()> {
        self.check_mutable()?;
        self.inputs.push(var);
        Ok(())
    }

    pub fn add_unknown(&mut self, var: usize, lo: f64, hi: f64, scale: f64) -> Result<()> {
        self.check_mutable()?;
        self.unk.push(Unknown { var, lo, hi, scale });
        Ok(())
    }

    pub fn add_residual(&mut self, var: usize) -> Result<()> {
        self.check_mutable()?;
        self.residuals.push(var);
        Ok(())
    }

    pub fn default_x0(&self) -> Vec<f64> {
        self.unk.iter().map(|u| self.init[u.var]).collect()
    }

    /// Variables reachable forward from `seeds` and the ops along the way.
    pub fn reach(&self, seeds: &[usize]) -> (Vec<bool>, Vec<u32>) {
        let mut on = vec![false; self.init.len()];
        for &s in seeds {
            on[s] = true;
        }
        let mut ops = Vec::new();
        for (i, o) in self.ops.iter().enumerate() {
            if o.inputs().iter().any(|&k| on[k as usize]) {
                on[o.out..o.out + o.no].fill(true);
                ops.push(i as u32);
            }
        }
        (on, ops)
    }

    /// Ops that `targets` depend on (backward reachability).
    pub fn needed(&self, targets: impl IntoIterator<Item = usize>) -> Vec<bool> {
        let mut on = vec![false; self.init.len()];
        for t in targets {
            on[t] = true;
        }
        let mut ops = vec![false; self.ops.len()];
        for (i, o) in self.ops.iter().enumerate().rev() {
            if on[o.out..o.out + o.no].contains(&true) {
                ops[i] = true;
                for &k in o.inputs() {
                    on[k as usize] = true;
                }
            }
        }
        ops
    }

    /// One pass when seeds fit in 16 lanes; otherwise 8-lane passes.
    pub fn plan(&self, seeds: &[usize], need: &[bool]) -> Vec<Chunk> {
        let w = if seeds.len() <= 16 { 16 } else { LANES };
        seeds
            .chunks(w)
            .map(|s| Chunk {
                seeds: s.to_vec(),
                ops: self
                    .reach(s)
                    .1
                    .into_iter()
                    .filter(|&i| need[i as usize])
                    .collect(),
            })
            .collect()
    }

    /// Validate structural invariants and partition ops into inert/live/report.
    pub fn finish(&mut self) -> Result<()> {
        let n_vars = self.init.len();
        if self.residuals.len() != self.unk.len() {
            return fail(
                ErrorCode::InvalidModel,
                "engine",
                "balances",
                self.residuals.len() as f64,
                self.unk.len() as f64,
                self.unk.len() as f64,
                "number of residuals must equal number of unknowns",
            );
        }
        for &v in self
            .inputs
            .iter()
            .chain(self.residuals.iter())
            .chain(self.unk.iter().map(|u| &u.var))
        {
            if v >= n_vars {
                return fail(
                    ErrorCode::InvalidModel,
                    "engine",
                    "var_index",
                    v as f64,
                    0.0,
                    (n_vars.saturating_sub(1)) as f64,
                    "variable index out of range",
                );
            }
        }
        for u in &self.unk {
            if !(u.lo.is_finite() && u.hi.is_finite() && u.lo < u.hi) {
                return fail(
                    ErrorCode::InvalidModel,
                    "engine",
                    &self.names[u.var],
                    self.init[u.var],
                    u.lo,
                    u.hi,
                    "unknown bounds must be finite with lo < hi",
                );
            }
            if !self.init[u.var].is_finite() {
                return fail(
                    ErrorCode::InvalidModel,
                    "engine",
                    &self.names[u.var],
                    self.init[u.var],
                    u.lo,
                    u.hi,
                    "unknown initial guess is not finite",
                );
            }
        }
        for o in &self.ops {
            if o.out + o.no > n_vars {
                return fail(
                    ErrorCode::InvalidModel,
                    &o.comp,
                    "op_output",
                    (o.out + o.no) as f64,
                    0.0,
                    n_vars as f64,
                    "operation output index out of range",
                );
            }
            for &k in o.inputs() {
                if (k as usize) >= n_vars {
                    return fail(
                        ErrorCode::InvalidModel,
                        &o.comp,
                        "op_input",
                        k as f64,
                        0.0,
                        (n_vars.saturating_sub(1)) as f64,
                        "operation input index out of range",
                    );
                }
            }
        }

        let seeds: Vec<usize> = self.unk.iter().map(|u| u.var).collect();
        let (on, live) = self.reach(&seeds);
        self.active = on;
        self.inert = (0..self.ops.len() as u32)
            .filter(|i| live.binary_search(i).is_err())
            .collect();
        let need = self.needed(self.residuals.iter().copied());
        let (live_ops, report_ops): (Vec<u32>, Vec<u32>) =
            live.into_iter().partition(|&i| need[i as usize]);
        self.live = live_ops;
        self.report = report_ops;
        self.chunks = self.plan(&seeds, &need);

        let check_inputs: Vec<usize> = self
            .ops
            .iter()
            .filter(|o| o.kind == Kind::Check)
            .map(|o| o.ins[0] as usize)
            .collect();
        let need_all = self.needed(
            self.residuals
                .iter()
                .copied()
                .chain(self.outputs.iter().copied())
                .chain(check_inputs.iter().copied()),
        );
        self.unused_inputs = self
            .inputs
            .iter()
            .copied()
            .filter(|&inp| {
                if self.outputs.contains(&inp)
                    || self.residuals.contains(&inp)
                    || check_inputs.contains(&inp)
                {
                    return false;
                }
                !self.ops.iter().enumerate().any(|(i, o)| {
                    need_all[i] && o.inputs().iter().any(|&k| k as usize == inp)
                })
            })
            .collect();
        if !self.unused_inputs.is_empty() {
            let names: Vec<&str> = self
                .unused_inputs
                .iter()
                .map(|&i| self.names[i].as_str())
                .collect();
            return fail(
                ErrorCode::InvalidModel,
                "engine",
                "unused_inputs",
                self.unused_inputs.len() as f64,
                0.0,
                0.0,
                &format!("input(s) do not affect any residual, check, or named output: {}", names.join(", ")),
            );
        }
        self.finished = true;
        Ok(())
    }

    #[inline]
    pub fn check(&self, o: &Op, x: f64) -> Result<()> {
        let l = &self.limits[o.param];
        within(
            x,
            (l.lo, l.hi),
            ErrorCode::Domain,
            &o.comp,
            &self.names[o.ins[0] as usize],
            &l.why,
        )
    }
}

pub fn run<T: Num>(pg: &Program, list: &[u32], v: &mut [T], fm: &mut FlightMemo) -> Result<()> {
    let tb = &*pg.gas;
    let atm = &*pg.atm;
    for &id in list {
        let o = &pg.ops[id as usize];
        let who = o.comp.as_str();
        let get = |k: usize| v[o.ins[k] as usize];
        let name = |k: usize| pg.names[o.ins[k] as usize].as_str();
        let dom = ErrorCode::Domain;
        let one = match o.kind {
            Kind::Add => get(0) + get(1),
            Kind::Sub => get(0) - get(1),
            Kind::Mul => get(0) * get(1),
            Kind::Div => {
                if get(1).re() == 0.0 {
                    return fail(
                        dom,
                        who,
                        &pg.names[o.out],
                        get(0).re(),
                        0.0,
                        0.0,
                        "division by zero",
                    );
                }
                get(0) / get(1)
            }
            Kind::Pow => {
                let (a, b) = (get(0).re(), get(1).re());
                if a.is_nan() || a <= 0.0 {
                    return fail(
                        dom,
                        who,
                        name(0),
                        a,
                        0.0,
                        INF,
                        "power of a non-positive number",
                    );
                }
                let f = a.powf(b);
                get(0).chain(f, b * f / a) + get(1).chain(0.0, f * a.ln())
            }
            Kind::Sqrt => {
                let a = get(0).re();
                if a.is_nan() || a < 0.0 {
                    return fail(
                        dom,
                        who,
                        name(0),
                        a,
                        0.0,
                        INF,
                        "square root of a negative number",
                    );
                }
                get(0).sqrt()
            }
            Kind::Exp => {
                let f = get(0).re().exp();
                get(0).chain(f, f)
            }
            Kind::Log => {
                let a = get(0).re();
                if a.is_nan() || a <= 0.0 {
                    return fail(
                        dom,
                        who,
                        name(0),
                        a,
                        0.0,
                        INF,
                        "logarithm of a non-positive number",
                    );
                }
                get(0).chain(a.ln(), 1.0 / a)
            }
            Kind::Max => {
                if get(0).re() > get(1).re() {
                    get(0)
                } else {
                    get(1)
                }
            }
            Kind::HFromS => {
                let g = Gas::new(tb, who, get(0), get(1))?;
                g.at(Prop::H, g.inv(Prop::S, get(2))?)?
            }
            Kind::Table => {
                let m = &pg.tables[o.param];
                let x = get(0).re();
                within(
                    x,
                    (m.x[0], m.x[m.x.len() - 1]),
                    dom,
                    who,
                    name(0),
                    "outside schedule table",
                )?;
                let k = cell(&m.x, x);
                let s = (m.y[k + 1] - m.y[k]) / (m.x[k + 1] - m.x[k]);
                get(0).chain(m.y[k] + s * (x - m.x[k]), s)
            }
            Kind::TFromH => {
                let g = Gas::new(tb, who, get(0), get(1))?;
                let t = g.inv(Prop::H, get(2))?;
                let s = g.at(Prop::S, t)?;
                v[o.out + 1] = s;
                t
            }
            Kind::Props => {
                let g = Gas::new(tb, who, get(0), get(1))?;
                let t = get(2);
                const P: [Option<Prop>; 7] = [
                    Some(Prop::H),
                    Some(Prop::S),
                    Some(Prop::Gam),
                    None,
                    None,
                    Some(Prop::Rho),
                    Some(Prop::R),
                ];
                for k in 0..o.no {
                    let Some(q) = P[(o.param >> (4 * k)) & 7] else {
                        return fail(
                            ErrorCode::BadInput,
                            who,
                            "property",
                            k as f64,
                            0.0,
                            6.0,
                            "property is not available",
                        );
                    };
                    v[o.out + k] = g.at(q, t)?;
                }
                continue;
            }
            Kind::StaticMach => {
                let r = static_state(
                    tb,
                    who,
                    get(0),
                    get(1),
                    get(2),
                    get(4),
                    Known::Mach(get(3)),
                )?;
                v[o.out..o.out + 5].copy_from_slice(&r);
                continue;
            }
            Kind::StaticArea => {
                let r = static_state(
                    tb,
                    who,
                    get(0),
                    get(1),
                    get(2),
                    get(5),
                    Known::Area(get(3), get(4)),
                )?;
                v[o.out..o.out + 5].copy_from_slice(&r);
                continue;
            }
            Kind::StaticPs => {
                let p = get(3);
                let g = Gas::new(tb, who, get(0), p)?;
                let t = g.inv(Prop::S, get(1))?;
                let e = (get(2) - g.at(Prop::H, t)?) * 2.0;
                if e.re().is_nan() || e.re() <= 0.0 {
                    return fail(
                        dom,
                        who,
                        "Ps [Pa]",
                        p.re(),
                        0.0,
                        INF,
                        "static pressure is at or above total pressure, no flow",
                    );
                }
                let r = [
                    p,
                    t,
                    g.at(Prop::Rho, t)?,
                    e.sqrt(),
                    (g.at(Prop::Gam, t)? * g.at(Prop::R, t)? * t).sqrt(),
                ];
                v[o.out..o.out + 5].copy_from_slice(&r);
                continue;
            }
            Kind::Map => {
                let m = &pg.maps[o.param];
                let (x, y, n, ny) = (get(0), get(1), m.n, m.y.len());
                let (a, b) = (cell(&m.x, x.re()), cell(&m.y, y.re()));
                let u = (x - m.x[a]) / (m.x[a + 1] - m.x[a]);
                let w = (y - m.y[b]) / (m.y[b + 1] - m.y[b]);
                let p = &m.z[(a * ny + b) * n..][..2 * n];
                let q = &m.z[((a + 1) * ny + b) * n..][..2 * n];
                for k in 0..n {
                    let lo = w * (p[n + k] - p[k]) + p[k];
                    let hi = w * (q[n + k] - q[k]) + q[k];
                    v[o.out + k] = lo + u * (hi - lo);
                }
                continue;
            }
            Kind::Flight => {
                let r = flight(tb, atm, who, [get(0), get(1), get(2)], fm)?;
                v[o.out..o.out + 6].copy_from_slice(&r);
                continue;
            }
            Kind::Check => {
                if !pg.active[o.ins[0] as usize] {
                    pg.check(o, get(0).re())?;
                }
                continue;
            }
        };
        v[o.out] = one;
    }
    Ok(())
}
