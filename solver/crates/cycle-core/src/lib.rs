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
pub use solve::{solve_batch, totals_batch, Lu, PointStatus, TotalsPlan, Work};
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
    fn from_arrays_matches_from_bytes_and_checks_the_length() {
        let tb = synthetic_gas_table();
        let loaded = GasTable::from_bytes(&tb.to_bytes().unwrap(), "test.gtgas").unwrap();
        let build = |values: Vec<f64>| {
            GasTable::from_arrays(tb.header.clone(), tb.far.clone(), tb.p.clone(), tb.t.clone(), values, "arrays")
        };
        let built = build(tb.values.clone()).unwrap();
        assert_eq!(built.header.payload_sha256, loaded.header.payload_sha256);
        assert_eq!(built.header.grid_sizes, loaded.header.grid_sizes);
        assert_eq!(built.values, loaded.values);

        let err = build(tb.values[1..].to_vec()).unwrap_err();
        assert_eq!((err.code, err.variable.as_str()), (ErrorCode::BadInput, "gas_table.values"));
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
        let u = pg.add_var(9.0, "u").unwrap();
        pg.add_input(u).unwrap();
        let x = pg.add_var(2.0, "x").unwrap();
        pg.add_unknown(x, 0.1, 100.0, 1.0).unwrap();
        let x2 = pg.add_var(0.0, "x2").unwrap();
        pg.add_op(Kind::Mul, 0, &[x, x], &[x2], "eq").unwrap();
        let r = pg.add_var(0.0, "res").unwrap();
        pg.add_op(Kind::Sub, 0, &[x2, u], &[r], "eq").unwrap();
        pg.add_residual(r).unwrap();
        pg.finish().unwrap();

        let mut sol_x = vec![2.0];
        let mut w = Work::new(&pg);
        w.solve_point(&[9.0], &mut sol_x, true).unwrap();
        assert!((sol_x[0] - 3.0).abs() < 1e-11);

        let mut jac = vec![0.0];
        totals_batch(&pg, 1, &[9.0], &sol_x, vec![x], vec![u], &mut jac, 1).unwrap();
        assert!((jac[0] - 1.0 / 6.0).abs() < 1e-12);
    }

    #[test]
    fn unknown_pinned_at_its_bound_has_its_own_code() {
        // x - 5 = 0 with x limited to 0..2 stops on the upper bound.
        let mut pg = Program::new(Arc::new(synthetic_gas_table()), Arc::new(dummy_atm()));
        let c = pg.add_var(5.0, "five").unwrap();
        let x = pg.add_var(1.0, "x").unwrap();
        pg.add_unknown(x, 0.0, 2.0, 1.0).unwrap();
        let r = pg.add_var(0.0, "r").unwrap();
        pg.add_op(Kind::Sub, 0, &[x, c], &[r], "eq").unwrap();
        pg.add_residual(r).unwrap();
        pg.finish().unwrap();

        let err = Work::new(&pg)
            .solve_point(&[], &mut [1.0], true)
            .unwrap_err();
        assert_eq!(err.code, ErrorCode::AtBound);
        assert_eq!(err.code.as_str(), "at_bound");
        assert_eq!((err.variable.as_str(), err.value, err.lo, err.hi), ("x", 2.0, 0.0, 2.0));
    }

    #[test]
    fn finish_rejects_mismatched_balances() {
        let mut pg = Program::new(Arc::new(synthetic_gas_table()), Arc::new(dummy_atm()));
        let x = pg.add_var(1.0, "x").unwrap();
        pg.add_unknown(x, 0.0, 2.0, 1.0).unwrap();
        let err = pg.finish().unwrap_err();
        assert_eq!(err.code, ErrorCode::InvalidModel);
    }

    #[test]
    fn unknown_crosses_zero_with_default_scale() {
        // x + 1 = 0 from guess 2.0 with bounds -20..40 and scale = 0.0
        let mut pg = Program::new(Arc::new(synthetic_gas_table()), Arc::new(dummy_atm()));
        let c = pg.add_var(1.0, "one").unwrap();
        let x = pg.add_var(2.0, "x").unwrap();
        pg.add_unknown(x, -20.0, 40.0, 0.0).unwrap();
        let r = pg.add_var(0.0, "r").unwrap();
        pg.add_op(Kind::Add, 0, &[x, c], &[r], "eq").unwrap();
        pg.add_residual(r).unwrap();
        pg.finish().unwrap();

        let mut sol_x = vec![2.0];
        let mut w = Work::new(&pg);
        w.solve_point(&[], &mut sol_x, true).unwrap();
        assert!((sol_x[0] + 1.0).abs() < 1e-10, "got {}", sol_x[0]);
    }

    #[test]
    fn rejects_non_si_units_and_non_monotonic_enthalpy() {
        let mut tb = synthetic_gas_table();
        tb.header.units.insert("P".into(), "psi".into());
        let bytes = tb.to_bytes().unwrap();
        let err = GasTable::from_bytes(&bytes, "psi.gtgas").unwrap_err();
        assert_eq!(err.code, ErrorCode::BadInput);
        assert!(err.reason.contains("unit"), "got {}", err.reason);

        let mut tb2 = synthetic_gas_table();
        // Flip h values at the last T point so h(T) decreases.
        let n_props = tb2.n_props;
        tb2.values[n_props * 3 + tb2.prop_idx.h] = -1.0;
        let bytes2 = tb2.to_bytes().unwrap();
        let err2 = GasTable::from_bytes(&bytes2, "bad_h.gtgas").unwrap_err();
        assert_eq!(err2.code, ErrorCode::BadInput);
        assert!(err2.reason.contains("enthalpy"), "got {}", err2.reason);
    }

    #[test]
    fn rejects_nan_schedule_dead_input_and_nan_x0() {
        let mut pg = Program::new(Arc::new(synthetic_gas_table()), Arc::new(dummy_atm()));
        let err = pg.add_table(vec![0.0, 1.0], vec![0.0, f64::NAN]).unwrap_err();
        assert_eq!(err.code, ErrorCode::BadInput);

        let dead = pg.add_var(1.0, "dead").unwrap();
        pg.add_input(dead).unwrap();
        let err = pg.finish().unwrap_err();
        assert_eq!(err.code, ErrorCode::InvalidModel);
        assert!(err.reason.contains("dead"), "got {}", err.reason);

        let mut pg2 = Program::new(Arc::new(synthetic_gas_table()), Arc::new(dummy_atm()));
        let x = pg2.add_var(1.0, "x").unwrap();
        let c = pg2.add_var(1.0, "c").unwrap();
        let r = pg2.add_var(0.0, "r").unwrap();
        pg2.add_unknown(x, 0.0, 5.0, 0.0).unwrap();
        pg2.add_op(Kind::Sub, 0, &[x, c], &[r], "eq").unwrap();
        pg2.add_residual(r).unwrap();
        pg2.finish().unwrap();
        let mut w = Work::new(&pg2);
        let err = w.solve_point(&[], &mut [f64::NAN], true).unwrap_err();
        assert_eq!(err.code, ErrorCode::BadInput);
    }

    #[test]
    fn rejects_non_monotonic_enthalpy_at_far_extrap_limit() {
        let mut tb = synthetic_gas_table();
        let (np, nt, n_props) = (tb.p.len(), tb.t.len(), tb.n_props);
        let h_off = tb.prop_idx.h;
        // Make h(T) strictly increasing on both FAR=0 and FAR=0.05 grid slices,
        // but flatter on FAR=0.05 so linear extrapolation to FAR=0.068 reverses slope.
        let base_f0 = 0;
        let base_f1 = np * nt * n_props;
        // At P[0], T[0]=200 and T[1]=600:
        tb.values[base_f0 + 0 * n_props + h_off] = 100.0;
        tb.values[base_f0 + 1 * n_props + h_off] = 200.0; // slope = +100
        tb.values[base_f1 + 0 * n_props + h_off] = 500.0;
        tb.values[base_f1 + 1 * n_props + h_off] = 501.0; // slope = +1 -> at w=1.36: 100 - 36 < 100
        tb.header.far_extrap_limit = 0.068;
        let bytes = tb.to_bytes().unwrap();
        let err = GasTable::from_bytes(&bytes, "extrap_bad_h.gtgas").unwrap_err();
        assert_eq!(err.code, ErrorCode::BadInput);
        assert!(
            err.reason.contains("far_extrap_limit"),
            "unexpected reason: {}",
            err.reason
        );
    }

    #[test]
    fn input_used_only_by_check_is_not_unused() {
        let mut pg = Program::new(Arc::new(synthetic_gas_table()), Arc::new(dummy_atm()));
        let x = pg.add_var(1.0, "x").unwrap();
        let c = pg.add_var(1.0, "c").unwrap();
        let r = pg.add_var(0.0, "r").unwrap();
        let checked = pg.add_var(0.5, "checked_input").unwrap();
        pg.add_input(checked).unwrap();
        pg.add_check(checked, 0.0, 1.0, "checked_input out of bounds", "chk")
            .unwrap();
        pg.add_unknown(x, 0.0, 5.0, 0.0).unwrap();
        pg.add_op(Kind::Sub, 0, &[x, c], &[r], "eq").unwrap();
        pg.add_residual(r).unwrap();
        pg.finish().expect("input used only by Check should be accepted");
    }
}
