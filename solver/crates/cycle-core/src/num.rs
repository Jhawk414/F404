//! Scalar abstraction shared by `f64` evaluation and forward-mode `Dual<N>` AD.

use std::ops::{Add, Div, Mul, Sub};

/// Scalars over which cycle physics and thermodynamic lookups are generic.
pub trait Num:
    Copy
    + Add<Output = Self>
    + Sub<Output = Self>
    + Mul<Output = Self>
    + Div<Output = Self>
    + Add<f64, Output = Self>
    + Sub<f64, Output = Self>
    + Mul<f64, Output = Self>
    + Div<f64, Output = Self>
{
    fn c(x: f64) -> Self;
    fn re(self) -> f64;
    /// Apply a scalar function given its primal value `f` and derivative `df`.
    fn chain(self, f: f64, df: f64) -> Self;
    /// True when no derivative flows through this value.
    fn fixed(self) -> bool;

    #[inline]
    fn sqrt(self) -> Self {
        let s = self.re().sqrt();
        self.chain(s, 0.5 / s)
    }
}

impl Num for f64 {
    #[inline]
    fn c(x: f64) -> f64 {
        x
    }
    #[inline]
    fn re(self) -> f64 {
        self
    }
    #[inline]
    fn chain(self, f: f64, _: f64) -> f64 {
        f
    }
    #[inline]
    fn fixed(self) -> bool {
        true
    }
}

/// Forward-mode dual number carrying `N` partial derivatives. The rules below are proved in
/// `proofs/CycleProofs/Dual.lean`: `Expr.hasDerivAt_dual`.
#[derive(Clone, Copy, Debug)]
pub struct Dual<const N: usize> {
    pub v: f64,
    pub d: [f64; N],
}

#[inline(always)]
fn each<const N: usize>(f: impl Fn(usize) -> f64) -> [f64; N] {
    let mut r = [0.0; N];
    for (i, x) in r.iter_mut().enumerate() {
        *x = f(i);
    }
    r
}

impl<const N: usize> Num for Dual<N> {
    #[inline]
    fn c(v: f64) -> Self {
        Dual { v, d: [0.0; N] }
    }
    #[inline]
    fn re(self) -> f64 {
        self.v
    }
    #[inline]
    fn chain(self, f: f64, df: f64) -> Self {
        Dual {
            v: f,
            d: each(|i| self.d[i] * df),
        }
    }
    #[inline]
    fn fixed(self) -> bool {
        self.d.iter().all(|x| *x == 0.0)
    }
}

impl<const N: usize> Add for Dual<N> {
    type Output = Self;
    #[inline]
    fn add(self, b: Self) -> Self {
        Dual {
            v: self.v + b.v,
            d: each(|i| self.d[i] + b.d[i]),
        }
    }
}

impl<const N: usize> Sub for Dual<N> {
    type Output = Self;
    #[inline]
    fn sub(self, b: Self) -> Self {
        Dual {
            v: self.v - b.v,
            d: each(|i| self.d[i] - b.d[i]),
        }
    }
}

impl<const N: usize> Mul for Dual<N> {
    type Output = Self;
    #[inline]
    fn mul(self, b: Self) -> Self {
        Dual {
            v: self.v * b.v,
            d: each(|i| self.d[i] * b.v + self.v * b.d[i]),
        }
    }
}

impl<const N: usize> Div for Dual<N> {
    type Output = Self;
    #[inline]
    fn div(self, b: Self) -> Self {
        let q = 1.0 / b.v;
        let v = self.v * q;
        Dual {
            v,
            d: each(|i| (self.d[i] - v * b.d[i]) * q),
        }
    }
}

impl<const N: usize> Add<f64> for Dual<N> {
    type Output = Self;
    #[inline]
    fn add(self, b: f64) -> Self {
        Dual {
            v: self.v + b,
            d: self.d,
        }
    }
}

impl<const N: usize> Sub<f64> for Dual<N> {
    type Output = Self;
    #[inline]
    fn sub(self, b: f64) -> Self {
        Dual {
            v: self.v - b,
            d: self.d,
        }
    }
}

impl<const N: usize> Mul<f64> for Dual<N> {
    type Output = Self;
    #[inline]
    fn mul(self, b: f64) -> Self {
        self.chain(self.v * b, b)
    }
}

impl<const N: usize> Div<f64> for Dual<N> {
    type Output = Self;
    #[inline]
    fn div(self, b: f64) -> Self {
        self * (1.0 / b)
    }
}
