//! Randomized check of the `f64` side of `proofs/CycleProofs/Inversion.lean`: on any table the
//! loader accepts, `inv` undoes `at` to rounding error, up to the FAR extrapolation limit.

use cycle_core::{Dual, Gas, GasHeader, GasTable, Prop, PropIndex};
use std::collections::HashMap;

/// SplitMix64, so the cases are the same on every run.
struct Rng(u64);

impl Rng {
    fn unit(&mut self) -> f64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        ((z ^ (z >> 31)) >> 11) as f64 / (1u64 << 53) as f64
    }
    fn between(&mut self, lo: f64, hi: f64) -> f64 {
        lo + (hi - lo) * self.unit()
    }
    fn count(&mut self, lo: usize, hi: usize) -> usize {
        lo + (self.unit() * (hi - lo + 1) as f64) as usize
    }
    fn axis(&mut self, n: usize, start: f64, step: f64) -> Vec<f64> {
        let mut v = vec![start];
        for i in 1..n {
            v.push(v[i - 1] + self.between(0.05, 1.0) * step);
        }
        v
    }
}

fn random_table(r: &mut Rng) -> GasTable {
    let (nf, np, nt) = (r.count(2, 5), r.count(2, 5), r.count(2, 24));
    let far = r.axis(nf, 0.0, 0.02);
    let p = r.axis(np, 1.0e4, 5.0e5);
    let t = r.axis(nt, 200.0, 200.0);
    let mut values = Vec::new();
    for _ in 0..nf * np {
        let (mut h, mut s) = (r.between(-4e5, 4e5), r.between(5e3, 8e3));
        for k in 0..nt {
            if k > 0 {
                let dt = t[k] - t[k - 1];
                h += r.between(300.0, 2000.0) * dt;
                s += r.between(0.3, 3.0) * dt;
            }
            values.extend_from_slice(&[h, s, 1.4, 1004.0, 717.0, 1.0, 287.0]);
        }
    }
    let last = far[nf - 1];
    let far_extrap_limit = last + r.between(0.0, 0.5) * (last - far[nf - 2]);
    let names = ["h", "S", "gamma", "Cp", "Cv", "rho", "R"];
    let si = ["J/kg", "J/kg/K", "1", "J/kg/K", "J/kg/K", "kg/m^3", "J/kg/K"];
    let mut units: HashMap<String, String> =
        names.iter().zip(si).map(|(n, u)| (n.to_string(), u.to_string())).collect();
    units.extend([("FAR", "1"), ("P", "Pa"), ("T", "K")].map(|(n, u)| (n.into(), u.into())));
    GasTable {
        header: GasHeader {
            source_library: "synthetic_test".into(),
            source_version: "0".into(),
            source_sha256: "synthetic".into(),
            payload_sha256: String::new(),
            grid_sizes: [nf, np, nt],
            properties: names.map(String::from).to_vec(),
            units,
            far_extrap_limit,
            attribution: "Random fixture for tests only.".into(),
            test_only: true,
        },
        far,
        p,
        t,
        values,
        n_props: 7,
        prop_idx: PropIndex { h: 0, s: 1, gamma: 2, rho: 5, r: 6 },
    }
}

#[test]
fn inverse_undoes_lookup_on_every_accepted_table() {
    let mut r = Rng(20_261_225);
    let (mut accepted, mut rejected, mut extrapolated) = (0, 0, 0);
    let (mut ends, mut refused, mut refused_dual) = (0, 0, 0);
    let (mut knots, mut mixed) = (0, 0);
    let (mut worst_t, mut worst_d, mut worst_x) = (0.0_f64, 0.0_f64, 0.0_f64);
    while accepted < 1500 {
        let bytes = random_table(&mut r).to_bytes().unwrap();
        let tb = match GasTable::from_bytes(&bytes, "random") {
            Ok(tb) => tb,
            Err(e) => {
                assert!(e.reason.contains("far_extrap_limit"), "{}", e.reason);
                rejected += 1;
                continue;
            }
        };
        accepted += 1;
        let limit = tb.header.far_extrap_limit;
        let (nt, top) = (tb.t.len(), *tb.t.last().unwrap());
        for case in 0..24 {
            let f = if case % 4 == 0 { limit } else { r.between(0.0, limit) };
            let p = r.between(tb.p[0], *tb.p.last().unwrap());
            let t = match case % 3 {
                0 => tb.t[r.count(0, nt - 1)],
                _ => r.between(tb.t[0], top),
            };
            extrapolated += (f > *tb.far.last().unwrap()) as usize;
            for q in [Prop::H, Prop::S] {
                let g = Gas::new(&tb, "test", f, p).unwrap();
                let v = g.at(q, t).unwrap();
                // Rounding can push the value of an end node one digit outside the range check.
                let at_end = t == tb.t[0] || t == top;
                ends += at_end as usize;
                let back = match g.inv(q, v) {
                    Ok(back) => back,
                    Err(e) => {
                        assert!(at_end, "{q:?} FAR={f} P={p} T={t}: {e:?}");
                        refused += 1;
                        continue;
                    }
                };
                // One ulp of a node value, divided by the local slope, is the smallest
                // temperature change the inverse can resolve.
                let k = cycle_core::thermo::cell(&tb.t, t);
                let (v0, v1) = (g.at(q, tb.t[k]).unwrap(), g.at(q, tb.t[k + 1]).unwrap());
                let per_v = (tb.t[k + 1] - tb.t[k]) / (v1 - v0);
                let big = tb.values.iter().skip(q.col(&tb)).step_by(7).fold(0.0, |m: f64, x| m.max(x.abs()));
                let unit = f64::EPSILON * (big * per_v + top);
                worst_t = worst_t.max((back - t).abs() / unit);

                // Seeds are (FAR, P, value): `at(inv(value))` must have derivative (0, 0, 1).
                let seed = |v, i| {
                    let mut d = [0.0; 3];
                    d[i] = 1.0;
                    Dual::<3> { v, d }
                };
                let g = Gas::new(&tb, "test", seed(f, 0), seed(p, 1)).unwrap();
                match g.inv(q, seed(v, 2)).and_then(|t| g.at(q, t)) {
                    // On a knot the two calls may round into different cells, whose slopes differ.
                    Ok(same) if tb.t.contains(&t) => {
                        knots += 1;
                        mixed += ((same.d[2] - 1.0).abs() > 1e-9) as usize;
                    }
                    Ok(same) => {
                        worst_d = worst_d.max((same.d[2] - 1.0).abs());
                        let dv = (v1 - v0).abs().max(big);
                        worst_x = worst_x.max(same.d[0].abs() * limit / dv);
                        worst_x = worst_x.max(same.d[1].abs() * p / dv);
                    }
                    Err(e) => {
                        assert!(at_end, "dual {q:?} FAR={f} P={p} T={t}: {e:?}");
                        refused_dual += 1;
                    }
                }
            }
        }
    }
    println!("accepted {accepted}, rejected {rejected}, extrapolated {extrapolated}");
    println!("end nodes {ends}, refused there {refused} (f64) and {refused_dual} (dual)");
    println!("knots {knots}, mixed slopes at {mixed}");
    println!("worst |dT| {worst_t:.2} rounding units");
    println!("worst derivative error {worst_d:.2e} (value), {worst_x:.2e} (FAR, P; scaled)");
    assert!(rejected > 100 && extrapolated > 1000);
    assert!(worst_t < 16.0 && worst_d < 1e-9 && worst_x < 1e-9);
}
