//! Flat damped Newton solver, safe dual-number Jacobian assembly, implicit
//! function theorem total derivatives, and parallel batch execution.

use crate::error::{fail, ErrorCode, Result, SolveError};
use crate::num::{Dual, Num};
use crate::tape::{run, Chunk, Kind, Program};
use crate::thermo::{FlightMemo, INF};

/// Partial-pivoted LU factors kept so one factorization serves many right-hand sides.
#[derive(Default)]
pub struct Lu {
    n: usize,
    a: Vec<f64>,
    piv: Vec<usize>,
}

impl Lu {
    pub fn factor(&mut self, n: usize, a: &[f64]) -> bool {
        self.n = n;
        self.a.clear();
        self.a.extend_from_slice(a);
        self.piv.clear();
        let mat = &mut self.a;
        for k in 0..n {
            let p = (k..n).fold(k, |best, i| {
                if mat[i * n + k].abs() > mat[best * n + k].abs() {
                    i
                } else {
                    best
                }
            });
            self.piv.push(p);
            if mat[p * n + k].is_nan() || mat[p * n + k].abs() <= 1e-14 {
                return false;
            }
            if p != k {
                for j in 0..n {
                    mat.swap(p * n + j, k * n + j);
                }
            }
            let (top, rest) = mat.split_at_mut((k + 1) * n);
            let row = &top[k * n..];
            for r in rest.chunks_exact_mut(n) {
                if r[k] == 0.0 {
                    continue;
                }
                r[k] /= row[k];
                let m = r[k];
                for j in k + 1..n {
                    r[j] -= m * row[j];
                }
            }
        }
        true
    }

    pub fn solve(&self, b: &mut [f64]) {
        let (n, a) = (self.n, &self.a);
        for (k, &p) in self.piv.iter().enumerate() {
            b.swap(k, p);
        }
        for i in 0..n {
            let s: f64 = (0..i).map(|j| a[i * n + j] * b[j]).sum();
            b[i] -= s;
        }
        for i in (0..n).rev() {
            let s: f64 = (i + 1..n).map(|j| a[i * n + j] * b[j]).sum();
            b[i] = (b[i] - s) / a[i * n + i];
        }
    }
}

/// Safe, reusable typed scratch buffers for `Dual<N>` sweeps (no `unsafe`).
#[derive(Default)]
struct DualScratch {
    d2: Vec<Dual<2>>,
    d4: Vec<Dual<4>>,
    d6: Vec<Dual<6>>,
    d8: Vec<Dual<8>>,
    d10: Vec<Dual<10>>,
    d12: Vec<Dual<12>>,
    d16: Vec<Dual<16>>,
}

#[allow(clippy::too_many_arguments)]
fn sweep<const N: usize>(
    pg: &Program,
    v: &[f64],
    ch: &Chunk,
    rows: &[usize],
    ncols: usize,
    col: usize,
    buf: &mut Vec<Dual<N>>,
    fm: &mut FlightMemo,
    out: &mut [f64],
) -> Result<()> {
    buf.clear();
    buf.extend(v.iter().map(|&x| Dual::c(x)));
    for (k, &s) in ch.seeds.iter().enumerate() {
        buf[s].d[k] = 1.0;
    }
    run(pg, &ch.ops, buf, fm)?;
    for (r, &i) in rows.iter().enumerate() {
        out[r * ncols + col..][..ch.seeds.len()].copy_from_slice(&buf[i].d[..ch.seeds.len()]);
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn derivatives(
    pg: &Program,
    v: &[f64],
    plan: &[Chunk],
    rows: &[usize],
    ncols: usize,
    scratch: &mut DualScratch,
    fm: &mut FlightMemo,
    out: &mut [f64],
) -> Result<()> {
    let mut col = 0;
    for ch in plan {
        let k = ch.seeds.len();
        match k {
            0 => {}
            1..=2 => sweep::<2>(pg, v, ch, rows, ncols, col, &mut scratch.d2, fm, out)?,
            3..=4 => sweep::<4>(pg, v, ch, rows, ncols, col, &mut scratch.d4, fm, out)?,
            5..=6 => sweep::<6>(pg, v, ch, rows, ncols, col, &mut scratch.d6, fm, out)?,
            7..=8 => sweep::<8>(pg, v, ch, rows, ncols, col, &mut scratch.d8, fm, out)?,
            9..=10 => sweep::<10>(pg, v, ch, rows, ncols, col, &mut scratch.d10, fm, out)?,
            11..=12 => sweep::<12>(pg, v, ch, rows, ncols, col, &mut scratch.d12, fm, out)?,
            _ => sweep::<16>(pg, v, ch, rows, ncols, col, &mut scratch.d16, fm, out)?,
        }
        col += k;
    }
    Ok(())
}

/// Reusable per-thread workspace for solving one or more points.
pub struct Work<'p> {
    pub pg: &'p Program,
    pub v: Vec<f64>,
    scratch: DualScratch,
    jac: Vec<f64>,
    lu: Lu,
    fm: FlightMemo,
    pub iters: usize,
    pub res: f64,
}

impl<'p> Work<'p> {
    pub fn new(pg: &'p Program) -> Self {
        Self {
            pg,
            v: pg.init.clone(),
            scratch: DualScratch::default(),
            jac: Vec::new(),
            lu: Lu::default(),
            fm: FlightMemo::default(),
            iters: 0,
            res: f64::NAN,
        }
    }

    pub fn load_inputs(&mut self, u: &[f64]) -> Result<()> {
        if u.len() != self.pg.inputs.len() {
            return fail(
                ErrorCode::BadInput,
                "input",
                "count",
                u.len() as f64,
                self.pg.inputs.len() as f64,
                self.pg.inputs.len() as f64,
                "input vector length does not match program inputs",
            );
        }
        for (&k, &x) in self.pg.inputs.iter().zip(u) {
            if !x.is_finite() {
                return fail(
                    ErrorCode::BadInput,
                    "input",
                    &self.pg.names[k],
                    x,
                    -INF,
                    INF,
                    "input is not a finite number",
                );
            }
            self.v[k] = x;
        }
        Ok(())
    }

    fn put_unknowns(&mut self, x: &[f64]) {
        for (i, &val) in x.iter().enumerate() {
            self.v[self.pg.unk[i].var] = val;
        }
    }

    fn eval(&mut self, x: &[f64], r: &mut [f64]) -> Result<(f64, usize)> {
        let pg = self.pg;
        self.put_unknowns(x);
        run(pg, &pg.live, &mut self.v, &mut self.fm)?;
        for (i, ri) in r.iter_mut().enumerate() {
            *ri = self.v[pg.residuals[i]];
        }
        let (max_r, worst) = r.iter().enumerate().fold((0.0, 0), |(m, w), (i, &val)| {
            if val.is_nan() || val.abs() > m {
                (val.abs(), i)
            } else {
                (m, w)
            }
        });
        if !max_r.is_finite() {
            for id in pg.inert.iter().chain(&pg.live) {
                let o = &pg.ops[*id as usize];
                for k in o.out..o.out + o.no {
                    if !self.v[k].is_finite() {
                        return fail(
                            ErrorCode::Domain,
                            &o.comp,
                            &pg.names[k],
                            self.v[k],
                            -INF,
                            INF,
                            "first non-finite value in the cycle",
                        );
                    }
                }
            }
        }
        Ok((max_r, worst))
    }

    fn jacobian(&mut self) -> Result<bool> {
        let pg = self.pg;
        let n = pg.unk.len();
        self.jac.clear();
        self.jac.resize(n * n, 0.0);
        derivatives(
            pg,
            &self.v,
            &pg.chunks,
            &pg.residuals,
            n,
            &mut self.scratch,
            &mut self.fm,
            &mut self.jac,
        )?;
        Ok(self.lu.factor(n, &self.jac))
    }

    fn unconverged<T>(&self, worst: usize, r: &[f64], why: &str, code: ErrorCode) -> Result<T> {
        let k = self.pg.residuals[worst];
        Err(Box::new(
            SolveError::new(code, "balance", &self.pg.names[k], r[worst], -1e-10, 1e-10, why)
                .with_progress(self.iters, self.res),
        ))
    }

    /// Solve `R(x) = 0` with damped Newton and partial-pivoted LU.
    pub fn newton(&mut self, x: &mut [f64], tol: f64, maxit: usize) -> Result<()> {
        let pg = self.pg;
        let n = pg.unk.len();
        self.iters = 0;
        self.res = f64::NAN;
        run(pg, &pg.inert, &mut self.v, &mut self.fm)?;
        if n == 0 {
            self.res = 0.0;
            return Ok(());
        }

        let (mut r, mut s, mut y, mut dx) = (
            vec![0.0; n],
            vec![0.0; n],
            vec![0.0; n],
            vec![0.0; n],
        );
        let (m, mut worst) = self.eval(x, &mut r)?;
        self.res = m;

        while self.iters < maxit {
            if self.res < tol {
                return Ok(());
            }
            if !self.jacobian()? {
                return self.unconverged(worst, &r, "Jacobian is singular", ErrorCode::Singular);
            }
            for (d, &ri) in dx.iter_mut().zip(&r) {
                *d = -ri;
            }
            self.lu.solve(&mut dx);

            let mut lam = (0..n).fold(1.0_f64, |l, i| {
                let step = dx[i].abs();
                if step == 0.0 {
                    l
                } else {
                    let u = &pg.unk[i];
                    // Positive fallback scale lets unknowns reach and cross zero.
                    let eff_scale = if u.scale > 0.0 {
                        u.scale
                    } else {
                        (u.hi - u.lo).abs().min(1.0).max(1e-3)
                    };
                    l.min(0.3 * x[i].abs().max(eff_scale) / step)
                }
            });
            let mut trial = None;
            let mut last_err = None;
            for _ in 0..12 {
                for i in 0..n {
                    y[i] = (x[i] + lam * dx[i]).clamp(pg.unk[i].lo, pg.unk[i].hi);
                }
                match self.eval(&y, &mut s) {
                    Err(e) => {
                        last_err = Some(e);
                        trial = None;
                    }
                    Ok(t) => {
                        trial = Some(t);
                        if t.0 < self.res || lam < 0.01 {
                            break;
                        }
                    }
                }
                lam *= 0.5;
            }
            self.iters += 1;
            let Some((nm, nw)) = trial else {
                return Err(last_err.unwrap());
            };
            x.copy_from_slice(&y);
            std::mem::swap(&mut r, &mut s);
            self.res = nm;
            worst = nw;
        }

        if self.res < tol {
            return Ok(());
        }
        for (u, &xi) in pg.unk.iter().zip(x.iter()) {
            if xi <= u.lo || xi >= u.hi {
                return Err(Box::new(
                    SolveError::new(
                        ErrorCode::AtBound,
                        "balance",
                        &pg.names[u.var],
                        xi,
                        u.lo,
                        u.hi,
                        "unknown is pinned at its bound",
                    )
                    .with_progress(self.iters, self.res),
                ));
            }
        }
        self.unconverged(
            worst,
            &r,
            "Newton did not converge, largest residual shown",
            ErrorCode::NotConverged,
        )
    }

    /// Evaluate reporting ops, check limits, and return off-table flag bits
    /// (bit 63 indicates `FAR` past `tb.far.last()` within `far_extrap_limit`).
    pub fn report(&mut self, strict: bool) -> Result<u64> {
        run(self.pg, &self.pg.report, &mut self.v, &mut self.fm)?;
        let pg = self.pg;
        let v = &self.v;
        let mut flags = 0u64;
        let mut bit = 0usize;
        for o in &pg.ops {
            let x = v[o.ins[0] as usize];
            match o.kind {
                Kind::Check => pg.check(o, x)?,
                Kind::Map if !pg.maps[o.param].names[0].is_empty() => {
                    let m = &pg.maps[o.param];
                    for (axis_idx, ax) in [&m.x, &m.y].into_iter().enumerate() {
                        let q = v[o.ins[axis_idx] as usize];
                        let (lo, hi) = (ax[0], ax[ax.len() - 1]);
                        if q < lo - 1e-9 || q > hi + 1e-9 {
                            if strict {
                                return Err(Box::new(
                                    SolveError::new(
                                        ErrorCode::OffMap,
                                        &o.comp,
                                        &m.names[axis_idx],
                                        q,
                                        lo,
                                        hi,
                                        "off the component map and extrapolation is not allowed",
                                    )
                                    .with_progress(self.iters, self.res),
                                ));
                            }
                            if bit < 63 {
                                flags |= 1u64 << bit;
                            }
                        }
                        bit += 1;
                    }
                }
                Kind::TFromH => {
                    let (lo, hi) = (pg.gas.far[0], pg.gas.far[pg.gas.far.len() - 1]);
                    if x > hi {
                        if strict {
                            return Err(Box::new(
                                SolveError::new(
                                    ErrorCode::OffMap,
                                    &o.comp,
                                    "FAR",
                                    x,
                                    lo,
                                    hi,
                                    "beyond the gas table and extrapolation is not allowed",
                                )
                                .with_progress(self.iters, self.res),
                            ));
                        }
                        flags |= 1u64 << 63;
                    }
                }
                _ => {}
            }
        }
        for (i, &val) in v.iter().enumerate() {
            if !val.is_finite() {
                return Err(Box::new(
                    SolveError::new(
                        ErrorCode::Domain,
                        "output",
                        &pg.names[i],
                        val,
                        -INF,
                        INF,
                        "non-finite value in solved output",
                    )
                    .with_progress(self.iters, self.res),
                ));
            }
        }
        Ok(flags)
    }

    /// Solve one point with automatic retry from the program's default guess
    /// if a custom/chained initial guess fails to converge.
    pub fn solve_point(&mut self, inputs: &[f64], x: &mut [f64], strict: bool) -> Result<u64> {
        self.load_inputs(inputs)?;
        if x.len() != self.pg.unk.len() {
            return fail(
                ErrorCode::BadInput,
                "x0",
                "count",
                x.len() as f64,
                self.pg.unk.len() as f64,
                self.pg.unk.len() as f64,
                "initial guess vector length does not match program unknowns",
            );
        }
        for (i, &val) in x.iter().enumerate() {
            if !val.is_finite() {
                return fail(
                    ErrorCode::BadInput,
                    "x0",
                    &self.pg.names[self.pg.unk[i].var],
                    val,
                    -INF,
                    INF,
                    "initial guess is not a finite number",
                );
            }
        }
        let res = self.newton(x, 1e-10, 40);
        if let Err(err) = res {
            let can_retry = matches!(
                err.code,
                ErrorCode::NotConverged
                    | ErrorCode::AtBound
                    | ErrorCode::Singular
                    | ErrorCode::Domain
            );
            let default_x = self.pg.default_x0();
            if can_retry && x != default_x.as_slice() {
                let mut retry_x = default_x;
                if self.newton(&mut retry_x, 1e-10, 40).is_ok() {
                    x.copy_from_slice(&retry_x);
                    return self.report(strict);
                }
            }
            return Err(err);
        }
        self.report(strict)
    }
}

/// Result metadata for one point inside a batch solve.
#[derive(Clone, Debug)]
pub struct PointStatus {
    pub iterations: usize,
    pub residual: f64,
    pub flags: u64,
    pub error: Option<SolveError>,
}

/// Solve `n` points, optionally chained and parallelized across `threads`.
#[allow(clippy::too_many_arguments)]
pub fn solve_batch(
    pg: &Program,
    n: usize,
    inputs: &[f64],
    x: &mut [f64],
    mut all_vars: Option<&mut [f64]>,
    chain: bool,
    strict: bool,
    threads: usize,
    block: usize,
) -> Vec<PointStatus> {
    let ni = pg.inputs.len();
    let nu = pg.unk.len();
    let nv = pg.init.len();
    // Default block depends only on n (never threads) so chain=True is thread-count invariant.
    let blk = if block == 0 {
        64.min(n.max(1))
    } else {
        block
    };

    let mut statuses = vec![
        PointStatus {
            iterations: 0,
            residual: f64::NAN,
            flags: 0,
            error: None,
        };
        n
    ];

    let chunks_x: Vec<&mut [f64]> = if nu == 0 {
        Vec::new()
    } else {
        x.chunks_mut(blk * nu).collect()
    };
    let chunks_v: Vec<&mut [f64]> = match all_vars.as_mut() {
        Some(buf) => buf.chunks_mut(blk * nv).collect(),
        None => Vec::new(),
    };
    let chunks_s: Vec<&mut [PointStatus]> = statuses.chunks_mut(blk).collect();
    let mut work_items: Vec<(
        usize,
        Option<&mut [f64]>,
        Option<&mut [f64]>,
        &mut [PointStatus],
    )> = {
        let mut ix = chunks_x.into_iter();
        let mut iv = chunks_v.into_iter();
        chunks_s
            .into_iter()
            .enumerate()
            .map(|(bi, s)| (bi, ix.next(), iv.next(), s))
            .collect()
    };
    let n_blocks = work_items.len();

    // Safe disjoint block processing without raw pointers.
    if threads <= 1 {
        let mut w = Work::new(pg);
        for (bi, cx, cv, cs) in work_items.iter_mut() {
            run_block(&mut w, inputs, ni, nu, nv, *bi * blk, cx.as_deref_mut(), cv.as_deref_mut(), cs, chain, strict);
        }
    } else {
        let queue = std::sync::Mutex::new(work_items.iter_mut().collect::<Vec<_>>());
        std::thread::scope(|scope| {
            for _ in 0..threads.min(n_blocks.max(1)) {
                scope.spawn(|| {
                    let mut w = Work::new(pg);
                    loop {
                        let item = queue.lock().unwrap().pop();
                        let Some((bi, cx, cv, cs)) = item else {
                            break;
                        };
                        run_block(
                            &mut w,
                            inputs,
                            ni,
                            nu,
                            nv,
                            *bi * blk,
                            cx.as_deref_mut(),
                            cv.as_deref_mut(),
                            cs,
                            chain,
                            strict,
                        );
                    }
                });
            }
        });
    }

    statuses
}

#[allow(clippy::too_many_arguments)]
fn run_block(
    w: &mut Work,
    inputs: &[f64],
    ni: usize,
    nu: usize,
    nv: usize,
    start: usize,
    mut cx: Option<&mut [f64]>,
    mut cv: Option<&mut [f64]>,
    cs: &mut [PointStatus],
    chain: bool,
    strict: bool,
) {
    let mut last_good: Option<Vec<f64>> = None;
    for (local_i, status) in cs.iter_mut().enumerate() {
        let global_i = start + local_i;
        let inp_slice = &inputs[global_i * ni..(global_i + 1) * ni];
        let mut dummy_x = Vec::new();
        let xi = match cx.as_deref_mut() {
            Some(buf) => &mut buf[local_i * nu..(local_i + 1) * nu],
            None => dummy_x.as_mut_slice(),
        };
        if chain {
            if let Some(ref prev) = last_good {
                xi.copy_from_slice(prev);
            }
        }
        w.iters = 0;
        w.res = f64::NAN;
        match w.solve_point(inp_slice, xi, strict) {
            Ok(flags) => {
                status.iterations = w.iters;
                status.residual = w.res;
                status.flags = flags;
                status.error = None;
                last_good = Some(xi.to_vec());
                if let Some(ref mut vbuf) = cv.as_deref_mut() {
                    vbuf[local_i * nv..(local_i + 1) * nv].copy_from_slice(&w.v);
                }
            }
            Err(err) => {
                status.iterations = w.iters;
                status.residual = w.res;
                status.flags = 0;
                status.error = Some((*err).with_progress(w.iters, w.res));
            }
        }
    }
}

/// Precomputed plan for `d(of) / d(wrt)` via the implicit function theorem.
pub struct TotalsPlan {
    of: Vec<usize>,
    nw: usize,
    x_chunks: Vec<Chunk>,
    u_chunks: Vec<Chunk>,
    rows: Vec<usize>,
}

impl TotalsPlan {
    pub fn new(pg: &Program, of: Vec<usize>, wrt: Vec<usize>) -> Result<Self> {
        let n_vars = pg.init.len();
        for &k in &of {
            if k >= n_vars {
                return fail(
                    ErrorCode::BadInput,
                    "totals",
                    "of",
                    k as f64,
                    0.0,
                    (n_vars.saturating_sub(1)) as f64,
                    "output variable index out of range",
                );
            }
        }
        if let Some(&k) = wrt.iter().find(|&&k| !pg.inputs.contains(&k)) {
            let name = pg.names.get(k).map(String::as_str).unwrap_or("unknown");
            return fail(
                ErrorCode::BadInput,
                "totals",
                name,
                k as f64,
                0.0,
                0.0,
                "derivatives are taken with respect to inputs only",
            );
        }
        let rows: Vec<usize> = pg.residuals.iter().chain(&of).copied().collect();
        let need = pg.needed(rows.iter().copied());
        let x_seeds: Vec<usize> = pg.unk.iter().map(|u| u.var).collect();
        Ok(Self {
            nw: wrt.len(),
            x_chunks: pg.plan(&x_seeds, &need),
            u_chunks: pg.plan(&wrt, &need),
            of,
            rows,
        })
    }

    /// Compute `dy/du = y_u - y_x R_x^-1 R_u`, writing row-major `[of][wrt]`.
    /// Formula proved in `proofs/CycleProofs/Totals.lean`: `hasFDerivAt_total`.
    pub fn eval_at(&self, w: &mut Work, inputs: &[f64], x: &[f64], out: &mut [f64]) -> Result<()> {
        let pg = w.pg;
        let n = pg.unk.len();
        let nw = self.nw;
        let nr = self.rows.len();

        w.load_inputs(inputs)?;
        run(pg, &pg.inert, &mut w.v, &mut w.fm)?;
        let mut r = vec![0.0; n];
        let (max_r, worst) = w.eval(x, &mut r)?;
        run(pg, &pg.report, &mut w.v, &mut w.fm)?;
        w.res = max_r;
        if max_r > 1e-8 {
            return w.unconverged(
                worst,
                &r,
                "derivatives need a converged point",
                ErrorCode::NotConverged,
            );
        }

        let (mut jx, mut ju) = (vec![0.0; nr * n], vec![0.0; nr * nw]);
        derivatives(
            pg,
            &w.v,
            &self.x_chunks,
            &self.rows,
            n,
            &mut w.scratch,
            &mut w.fm,
            &mut jx,
        )?;
        derivatives(
            pg,
            &w.v,
            &self.u_chunks,
            &self.rows,
            nw,
            &mut w.scratch,
            &mut w.fm,
            &mut ju,
        )?;
        if n > 0 && !w.lu.factor(n, &jx[..n * n]) {
            return w.unconverged(
                worst,
                &r,
                "Jacobian is singular, derivatives do not exist here",
                ErrorCode::Singular,
            );
        }
        let mut dx = vec![0.0; n];
        for j in 0..nw {
            if n > 0 {
                for i in 0..n {
                    dx[i] = -ju[i * nw + j];
                }
                w.lu.solve(&mut dx);
            }
            for k in 0..self.of.len() {
                let direct = ju[(n + k) * nw + j];
                let coupled: f64 = (0..n).map(|i| jx[(n + k) * n + i] * dx[i]).sum();
                out[k * nw + j] = direct + coupled;
            }
        }
        Ok(())
    }
}

/// Evaluate total derivatives across `n` converged points.
pub fn totals_batch(
    pg: &Program,
    n: usize,
    inputs: &[f64],
    x: &[f64],
    of: Vec<usize>,
    wrt: Vec<usize>,
    out_jac: &mut [f64],
    threads: usize,
) -> Result<()> {
    let plan = TotalsPlan::new(pg, of, wrt)?;
    let ni = pg.inputs.len();
    let nu = pg.unk.len();
    let stride_j = plan.of.len() * plan.nw;
    if x.len() != n * nu {
        return fail(
            ErrorCode::BadInput,
            "x",
            "len",
            x.len() as f64,
            (n * nu) as f64,
            (n * nu) as f64,
            "solution vector length does not match (n_points, n_unknowns)",
        );
    }
    for (i, &val) in x.iter().enumerate() {
        if !val.is_finite() {
            return fail(
                ErrorCode::BadInput,
                "x",
                "value",
                val,
                -INF,
                INF,
                &format!("solution value at flat index {i} is not finite"),
            );
        }
    }

    if threads <= 1 || n <= 1 {
        let mut w = Work::new(pg);
        for i in 0..n {
            plan.eval_at(
                &mut w,
                &inputs[i * ni..(i + 1) * ni],
                &x[i * nu..(i + 1) * nu],
                &mut out_jac[i * stride_j..(i + 1) * stride_j],
            )?;
        }
        return Ok(());
    }

    let blk = (n + threads - 1) / threads;
    let mut chunks: Vec<(usize, &mut [f64])> = out_jac
        .chunks_mut(blk * stride_j)
        .enumerate()
        .map(|(bi, c)| (bi * blk, c))
        .collect();
    let queue = std::sync::Mutex::new(chunks.iter_mut().collect::<Vec<_>>());
    let first_err: std::sync::Mutex<Option<Box<SolveError>>> = std::sync::Mutex::new(None);
    std::thread::scope(|scope| {
        for _ in 0..threads.min(n) {
            scope.spawn(|| {
                let mut w = Work::new(pg);
                loop {
                    let item = queue.lock().unwrap().pop();
                    let Some((start, buf)) = item else {
                        break;
                    };
                    let count = buf.len() / stride_j.max(1);
                    for local_i in 0..count {
                        let gi = *start + local_i;
                        if let Err(err) = plan.eval_at(
                            &mut w,
                            &inputs[gi * ni..(gi + 1) * ni],
                            &x[gi * nu..(gi + 1) * nu],
                            &mut buf[local_i * stride_j..(local_i + 1) * stride_j],
                        ) {
                            let mut guard = first_err.lock().unwrap();
                            if guard.is_none() {
                                *guard = Some(err);
                            }
                            return;
                        }
                    }
                }
            });
        }
    });
    if let Some(err) = first_err.into_inner().unwrap() {
        return Err(err);
    }
    Ok(())
}
