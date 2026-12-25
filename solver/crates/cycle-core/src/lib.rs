//! Pure-Rust gas-turbine cycle solver core.
//!
//! Contains no Python bindings and zero `unsafe` code.

#![forbid(unsafe_code)]

pub mod data;
pub mod error;
pub mod num;
pub mod solve;
pub mod tape;
pub mod thermo;

pub use data::{sha256_hex, AtmosphereTable, ComponentMap, GasHeader, GasTable, PropIndex};
pub use error::{ErrorCode, Result, SolveError};
pub use num::{Dual, Num};
pub use solve::{solve_batch, totals_batch, Counters, Lu, PointStatus, TotalsPlan, Work};
pub use tape::{Kind, Limit, MapData, Op, Program, Table1D, Unknown};
pub use thermo::{flight, static_state, FlightMemo, Gas, Known, Prop};

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use std::sync::Arc;

    fn synthetic_gas_table() -> GasTable {
        // Ideal-gas air-like table for unit tests only (not for accuracy claims).
        let far: Vec<f64> = vec![0.0, 0.05];
        let p: Vec<f64> = vec![10_000.0, 100_000.0, 1_000_000.0];
        let t: Vec<f64> = vec![200.0, 600.0, 1200.0, 2000.0];
        let cp: f64 = 1005.0;
        let r_gas: f64 = 287.058;
        let gamma = cp / (cp - r_gas);
        let mut values = Vec::new();
        for &f in &far {
            for &pv in &p {
                for &tv in &t {
                    let h = cp * tv * (1.0 + 0.05 * f);
                    let s = cp * (tv / 300.0).ln() - r_gas * (pv / 101_325.0).ln();
                    let rho = pv / (r_gas * tv);
                    values.extend_from_slice(&[h, s, gamma, cp, cp - r_gas, rho, r_gas]);
                }
            }
        }
        let header = GasHeader {
            source_library: "synthetic_test".into(),
            source_version: "0".into(),
            source_sha256: "synthetic".into(),
            payload_sha256: String::new(),
            grid_sizes: [far.len(), p.len(), t.len()],
            properties: vec!["h", "S", "gamma", "Cp", "Cv", "rho", "R"]
                .into_iter()
                .map(String::from)
                .collect(),
            units: HashMap::new(),
            far_extrap_limit: 0.068,
            attribution: "Synthetic ideal-gas fixture for unit tests only.".into(),
            test_only: true,
        };
        GasTable {
            header,
            far,
            p,
            t,
            values,
            n_props: 7,
            prop_idx: PropIndex {
                h: 0,
                s: 1,
                gamma: 2,
                rho: 5,
                r: 6,
            },
        }
    }

    fn dummy_atm() -> AtmosphereTable {
        AtmosphereTable {
            source: "synthetic".into(),
            alt: vec![0.0, 10_000.0],
            t_c: vec![0.0, 0.0, -0.003566, 518.67],
            p_c: vec![0.0, 0.0, -0.0005, 14.696],
        }
    }

    #[test]
    fn gas_table_round_trip_and_sha_check() {
        let tb = synthetic_gas_table();
        let bytes = tb.to_bytes().expect("serialize");
        let loaded = GasTable::from_bytes(&bytes, "test.gtgas").expect("reload");
        assert_eq!(loaded.far, tb.far);
        assert_eq!(loaded.p, tb.p);
        assert_eq!(loaded.t, tb.t);
        assert_eq!(loaded.values, tb.values);

        // Flip a byte in the payload: must fail payload_sha256 verification.
        let mut tampered = bytes.clone();
        let last = tampered.len() - 1;
        tampered[last] ^= 0x01;
        let err = GasTable::from_bytes(&tampered, "tampered.gtgas").unwrap_err();
        assert_eq!(err.code, ErrorCode::BadInput);
        assert!(err.reason.contains("SHA-256"), "got: {}", err.reason);
    }

    #[test]
    fn dual_derivative_matches_analytic() {
        let x = Dual::<1> { v: 3.0, d: [1.0] };
        let y = (x * x + 2.0) / x;
        assert!((y.v - 11.0 / 3.0).abs() < 1e-14);
        // d/dx (x + 2/x) = 1 - 2/x^2
        assert!((y.d[0] - (1.0 - 2.0 / 9.0)).abs() < 1e-14);
    }

    #[test]
    fn gas_inverse_round_trip() {
        let tb = synthetic_gas_table();
        let g = Gas::new(&tb, "test", 0.01, 100_000.0).unwrap();
        let t_in = 850.0;
        let h = g.at(Prop::H, t_in).unwrap();
        let t_out = g.inv(Prop::H, h).unwrap();
        assert!((t_out - t_in).abs() < 1e-12);
    }

    #[test]
    fn newton_and_totals_quadratic() {
        // Solve x^2 - u = 0 for x > 0; check dx/du = 1 / (2*sqrt(u)).
        let mut pg = Program::new(Arc::new(synthetic_gas_table()), Arc::new(dummy_atm()));
        let u = pg.add_var(9.0, "u");
        pg.add_input(u);
        let x = pg.add_var(2.0, "x");
        pg.add_unknown(x, 0.1, 100.0, 1.0);
        let x2 = pg.add_var(0.0, "x2");
        pg.add_op(Kind::Mul, 0, &[x, x], &[x2], "eq").unwrap();
        let r = pg.add_var(0.0, "res");
        pg.add_op(Kind::Sub, 0, &[x2, u], &[r], "eq").unwrap();
        pg.add_residual(r);
        pg.finish().unwrap();

        let mut sol_x = vec![2.0];
        let mut w = Work::new(&pg);
        w.solve_point(&[9.0], &mut sol_x, true).unwrap();
        assert!((sol_x[0] - 3.0).abs() < 1e-11);

        let mut jac = vec![0.0];
        totals_batch(&pg, &[9.0], &sol_x, vec![x], vec![u], &mut jac, 1).unwrap();
        assert!((jac[0] - 1.0 / 6.0).abs() < 1e-12);
    }

    #[test]
    fn finish_rejects_mismatched_balances() {
        let mut pg = Program::new(Arc::new(synthetic_gas_table()), Arc::new(dummy_atm()));
        let x = pg.add_var(1.0, "x");
        pg.add_unknown(x, 0.0, 2.0, 1.0);
        let err = pg.finish().unwrap_err();
        assert_eq!(err.code, ErrorCode::InvalidModel);
    }
}
