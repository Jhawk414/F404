//! Thermodynamic table lookups, exact piecewise-linear inversions, static
//! state recovery, and US 1976 freestream flight conditions.
//!
//! Table interpolation semantics follow NASA Glenn pyCycle 4.4.1 / OpenMDAO
//! `slinear` (Apache License 2.0).

use crate::data::{AtmosphereTable, GasTable};
use crate::error::{fail, ErrorCode, Result};
use crate::num::Num;

pub const INF: f64 = f64::INFINITY;
pub const PSI: f64 = 6894.75729317;
const IN2_TO_M2: f64 = 0.00064516;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Prop {
    H,
    S,
    Gam,
    Rho,
    R,
}

impl Prop {
    #[inline]
    pub fn col(self, tb: &GasTable) -> usize {
        match self {
            Prop::H => tb.prop_idx.h,
            Prop::S => tb.prop_idx.s,
            Prop::Gam => tb.prop_idx.gamma,
            Prop::Rho => tb.prop_idx.rho,
            Prop::R => tb.prop_idx.r,
        }
    }
}

/// Binary search returning the lower knot index of the cell containing `v`.
/// Values outside `[x[0], x[len-1]]` clamp to the edge cell for linear extrapolation.
/// Formula proved in `proofs/CycleProofs/Inversion.lean`: `cell_spec`.
#[inline]
pub fn cell(x: &[f64], v: f64) -> usize {
    let (mut lo, mut hi) = (0, x.len() - 1);
    while hi - lo > 1 {
        let m = (lo + hi) >> 1;
        if v < x[m] {
            hi = m;
        } else {
            lo = m;
        }
    }
    lo
}

#[inline]
pub fn ends(x: &[f64]) -> (f64, f64) {
    (x[0], x[x.len() - 1])
}

/// Range check written so that `NaN` always fails.
#[inline]
pub fn within(
    v: f64,
    (lo, hi): (f64, f64),
    code: ErrorCode,
    comp: &str,
    var: &str,
    why: &str,
) -> Result<()> {
    if v >= lo && v <= hi {
        Ok(())
    } else {
        fail(code, comp, var, v, lo, hi, why)
    }
}

/// Gas view at fixed `(FAR, P)`. Inverting for `T` is exact because `h(T)` and
/// `S(T)` are piecewise linear along the temperature axis.
pub struct Gas<'a, T> {
    tb: &'a GasTable,
    who: &'a str,
    c: [&'a [f64]; 4],
    w: [T; 4],
}

impl<'a, T: Num> Gas<'a, T> {
    pub fn new(tb: &'a GasTable, who: &'a str, f: T, p: T) -> Result<Self> {
        within(
            f.re(),
            (tb.far[0], tb.header.far_extrap_limit),
            ErrorCode::Domain,
            who,
            "FAR",
            "outside gas table, even with extrapolation",
        )?;
        within(
            p.re(),
            ends(&tb.p),
            ErrorCode::Domain,
            who,
            "P [Pa]",
            "outside gas table",
        )?;
        let i = cell(&tb.far, f.re());
        let j = cell(&tb.p, p.re());
        let np = tb.p.len();
        let stride = tb.t.len() * tb.n_props;
        let a = (f - tb.far[i]) / (tb.far[i + 1] - tb.far[i]);
        let b = (p - tb.p[j]) / (tb.p[j + 1] - tb.p[j]);
        let ab = a * b;
        let row = |ii: usize, jj: usize| {
            let o = (ii * np + jj) * stride;
            &tb.values[o..o + stride]
        };
        Ok(Self {
            tb,
            who,
            c: [row(i, j), row(i, j + 1), row(i + 1, j), row(i + 1, j + 1)],
            w: [T::c(1.0) - a - (b - ab), b - ab, a - ab, ab],
        })
    }

    #[inline]
    fn node(&self, k: usize, q: Prop) -> T {
        let o = k * self.tb.n_props + q.col(self.tb);
        self.w[0] * self.c[0][o]
            + self.w[1] * self.c[1][o]
            + self.w[2] * self.c[2][o]
            + self.w[3] * self.c[3][o]
    }

    #[inline]
    fn rnode(&self, k: usize, q: Prop) -> f64 {
        let o = k * self.tb.n_props + q.col(self.tb);
        self.w[0].re() * self.c[0][o]
            + self.w[1].re() * self.c[1][o]
            + self.w[2].re() * self.c[2][o]
            + self.w[3].re() * self.c[3][o]
    }

    /// Formula proved in `proofs/CycleProofs/Inversion.lean`: `lookup_lookup`, `hasDerivAt_lookup`.
    /// Distance from the tabulated function: `table_error_le_sq` in `Interpolation.lean`.
    pub fn at(&self, q: Prop, t: T) -> Result<T> {
        let x = &self.tb.t;
        within(
            t.re(),
            ends(x),
            ErrorCode::Domain,
            self.who,
            "T [K]",
            "outside gas table",
        )?;
        let k = cell(x, t.re());
        let a = self.node(k, q);
        Ok(a + (t - x[k]) / (x[k + 1] - x[k]) * (self.node(k + 1, q) - a))
    }

    /// Formula proved in `proofs/CycleProofs/Inversion.lean`: `temperature_inversion`.
    pub fn inv(&self, q: Prop, v: T) -> Result<T> {
        let x = &self.tb.t;
        let (mut lo, mut hi) = (0, x.len() - 1);
        let label = match q {
            Prop::H => "h [J/kg]",
            Prop::S => "S [J/kg/K]",
            _ => "property",
        };
        within(
            v.re(),
            (self.rnode(lo, q), self.rnode(hi, q)),
            ErrorCode::Domain,
            self.who,
            label,
            "no temperature in the gas table gives this value",
        )?;
        while hi - lo > 1 {
            let m = (lo + hi) >> 1;
            if v.re() < self.rnode(m, q) {
                hi = m;
            } else {
                lo = m;
            }
        }
        let a = self.node(lo, q);
        Ok((v - a) / (self.node(lo + 1, q) - a) * (x[lo + 1] - x[lo]) + x[lo])
    }
}

struct Slope {
    v: f64,
    p: f64,
    t: f64,
}

fn slope(tb: &GasTable, f: f64, p: f64, t: f64, q: Prop) -> Slope {
    let i = cell(&tb.far, f);
    let j = cell(&tb.p, p);
    let k = cell(&tb.t, t);
    let np = tb.p.len();
    let nt = tb.t.len();
    let nprops = tb.n_props;
    let qc = q.col(tb);
    let dp = tb.p[j + 1] - tb.p[j];
    let dt = tb.t[k + 1] - tb.t[k];
    let a = (f - tb.far[i]) / (tb.far[i + 1] - tb.far[i]);
    let b = (p - tb.p[j]) / dp;
    let c = (t - tb.t[k]) / dt;
    let stride_f = np * nt * nprops;
    let g = |jj: usize, kk: usize| {
        let o = ((i * np + jj) * nt + kk) * nprops + qc;
        (1.0 - a) * tb.values[o] + a * tb.values[o + stride_f]
    };
    let (v00, v10, v01, v11) = (g(j, k), g(j + 1, k), g(j, k + 1), g(j + 1, k + 1));
    let lo = v00 + b * (v10 - v00);
    let hi = v01 + b * (v11 - v01);
    Slope {
        v: lo + c * (hi - lo),
        p: ((1.0 - c) * (v10 - v00) + c * (v11 - v01)) / dp,
        t: (hi - lo) / dt,
    }
}

#[derive(Clone, Copy)]
pub enum Known<T> {
    Mach(T),
    /// `(area [m^2], mass_flow [kg/s])`
    Area(T, T),
}

/// Static state `[Ps, Ts, rho, V, a]`. Solved in `f64`, with one generic
/// Newton step at the end to propagate exact derivatives. That step is proved in
/// `proofs/CycleProofs/Totals.lean`: `hasDerivAt_root_newton`.
pub fn static_state<T: Num>(
    tb: &GasTable,
    who: &str,
    f: T,
    s: T,
    ht: T,
    pt: T,
    known: Known<T>,
) -> Result<[T; 5]> {
    let (fr, sr, hr, p0) = (f.re(), s.re(), ht.re(), pt.re());
    let mut p = match known {
        Known::Area(a, _) => {
            if a.re().is_nan() || a.re() <= 0.0 {
                return fail(
                    ErrorCode::Domain,
                    who,
                    "area",
                    a.re(),
                    0.0,
                    INF,
                    "flow area must be positive",
                );
            }
            p0 * 0.9999
        }
        Known::Mach(m) => {
            within(
                m.re(),
                (0.0, 5.0),
                ErrorCode::Domain,
                who,
                "MN",
                "Mach number out of range",
            )?;
            let q = Gas::new(tb, who, fr, p0)?;
            let g = q.at(Prop::Gam, q.inv(Prop::S, sr)?)?;
            p0 * (1.0 + (g - 1.0) / 2.0 * m.re().powi(2)).powf(-g / (g - 1.0))
        }
    };
    let mut d = 0.0;
    let mut done = false;
    for _ in 0..60 {
        let q = Gas::new(tb, who, fr, p)?;
        let t = q.inv(Prop::S, sr)?;
        let ss = slope(tb, fr, p, t, Prop::S);
        let h = slope(tb, fr, p, t, Prop::H);
        let tp = -ss.p / ss.t;
        let v2 = match known {
            Known::Area(a, w) => {
                let ro = slope(tb, fr, p, t, Prop::Rho);
                let v2 = (w.re() / (ro.v * a.re())).powi(2);
                d = h.p + h.t * tp - v2 * (ro.p + ro.t * tp) / ro.v;
                if d.is_nan() || d <= 0.0 {
                    return fail(
                        ErrorCode::Domain,
                        who,
                        "area",
                        a.re() / IN2_TO_M2,
                        0.0,
                        INF,
                        "flow area is too small to pass this flow subsonically (choked)",
                    );
                }
                v2
            }
            Known::Mach(m) => {
                let g = slope(tb, fr, p, t, Prop::Gam);
                let r = slope(tb, fr, p, t, Prop::R);
                let m2 = m.re().powi(2);
                d = h.p
                    + h.t * tp
                    + 0.5
                        * m2
                        * ((g.p + g.t * tp) * r.v * t
                            + g.v * (r.p + r.t * tp) * t
                            + g.v * r.v * tp);
                m2 * g.v * r.v * t
            }
        };
        let dp = (-(h.v + 0.5 * v2 - hr) / d).clamp(-0.2 * p, 0.2 * p);
        p += dp;
        if dp.abs() < 1e-13 * p {
            done = true;
            break;
        }
    }
    if !done {
        return fail(
            ErrorCode::NotConverged,
            who,
            "Ps [Pa]",
            p,
            0.0,
            p0,
            "static state iteration did not converge",
        );
    }
    let state = |px: T| -> Result<(T, [T; 5])> {
        let q = Gas::new(tb, who, f, px)?;
        let t = q.inv(Prop::S, s)?;
        let ro = q.at(Prop::Rho, t)?;
        let a2 = q.at(Prop::Gam, t)? * q.at(Prop::R, t)? * t;
        let v2 = match known {
            Known::Area(a, w) => {
                let v = w / (ro * a);
                v * v
            }
            Known::Mach(m) => m * m * a2,
        };
        let v = if v2.re() > 0.0 { v2.sqrt() } else { v2 };
        Ok((q.at(Prop::H, t)? + v2 * 0.5 - ht, [px, t, ro, v, a2.sqrt()]))
    };
    let (r, _) = state(T::c(p))?;
    Ok(state(T::c(p) - r / d)?.1)
}

#[derive(Clone)]
pub struct FlightMemo {
    key: [f64; 3],
    out: [f64; 6],
}

impl Default for FlightMemo {
    fn default() -> Self {
        Self {
            key: [f64::NAN; 3],
            out: [0.0; 6],
        }
    }
}

/// Ambient and freestream total state `[Ps, V, ht, Tt, Pt, S]` from
/// `[altitude ft, Mach, dTs R]`, following pyCycle `FlightConditions`. The derivative step is
/// proved in `proofs/CycleProofs/Totals.lean`: `hasDerivAt_root_newton`.
pub fn flight<T: Num>(
    tb: &GasTable,
    atm: &AtmosphereTable,
    who: &str,
    k: [T; 3],
    memo: &mut FlightMemo,
) -> Result<[T; 6]> {
    let key = k.map(|x| x.re());
    if memo.key != key {
        within(
            key[0],
            ends(&atm.alt),
            ErrorCode::BadInput,
            who,
            "alt [ft]",
            "outside atmosphere table",
        )?;
        within(
            key[1],
            (0.0, 5.0),
            ErrorCode::BadInput,
            who,
            "MN",
            "Mach number out of range",
        )?;
        within(
            key[2],
            (-200.0, 200.0),
            ErrorCode::BadInput,
            who,
            "dTs [R]",
            "temperature offset out of range",
        )?;
        let (st, ht, s0) = freestream(tb, atm, who, key)?;
        let mut p = st[2];
        let mut done = false;
        for _ in 0..60 {
            let t = Gas::new(tb, who, 0.0, p)?.inv(Prop::H, ht)?;
            let s = slope(tb, 0.0, p, t, Prop::S);
            let h = slope(tb, 0.0, p, t, Prop::H);
            let dp = -(s.v - s0) / (s.p - s.t * h.p / h.t);
            p += dp;
            if dp.abs() < 1e-13 * p {
                done = true;
                break;
            }
        }
        if !done {
            return fail(
                ErrorCode::NotConverged,
                who,
                "Pt [Pa]",
                p,
                0.0,
                1e7,
                "total pressure iteration did not converge",
            );
        }
        let q = Gas::new(tb, who, 0.0, p)?;
        let t = q.inv(Prop::H, ht)?;
        *memo = FlightMemo {
            key,
            out: [st[0], st[1], ht, t, p, q.at(Prop::S, t)?],
        };
    }
    if k.iter().all(|x| x.fixed()) {
        return Ok(memo.out.map(T::c));
    }
    let (st, ht, s0) = freestream(tb, atm, who, k)?;
    let p = memo.out[4];
    let t = memo.out[3];
    let s = slope(tb, 0.0, p, t, Prop::S);
    let h = slope(tb, 0.0, p, t, Prop::H);
    let total = |px: T| -> Result<(T, T)> {
        let q = Gas::new(tb, who, T::c(0.0), px)?;
        let tx = q.inv(Prop::H, ht)?;
        Ok((tx, q.at(Prop::S, tx)?))
    };
    let pt = T::c(p) - (total(T::c(p))?.1 - s0) / (s.p - s.t * h.p / h.t);
    let (tx, sx) = total(pt)?;
    Ok([st[0], st[1], ht, tx, pt, sx])
}

/// Returns `([Ps, V, isentropic Pt estimate], ht, S)`.
fn freestream<T: Num>(
    tb: &GasTable,
    atm: &AtmosphereTable,
    who: &str,
    [alt, mn, dts]: [T; 3],
) -> Result<([T; 3], T, T)> {
    let i = cell(&atm.alt, alt.re());
    let n = atm.alt.len() - 1;
    let d = alt - atm.alt[i];
    let cub = |c: &[f64]| ((d * c[i] + c[n + i]) * d + c[2 * n + i]) * d + c[3 * n + i];
    let ts = (cub(&atm.t_c) + dts) / 1.8;
    let ps = cub(&atm.p_c) * PSI;
    let q = Gas::new(tb, who, T::c(0.0), ps)?;
    let g = q.at(Prop::Gam, ts)?;
    let v = mn * (g * q.at(Prop::R, ts)? * ts).sqrt();
    let gr = g.re();
    let pt_est = ps * (1.0 + (gr - 1.0) / 2.0 * mn.re().powi(2)).powf(gr / (gr - 1.0));
    Ok(([ps, v, pt_est], q.at(Prop::H, ts)? + v * v * 0.5, q.at(Prop::S, ts)?))
}
