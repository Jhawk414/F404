//! Thin PyO3 (`abi3-py39`) bindings over `cycle-core`.

use std::collections::HashMap;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::Arc;

use cycle_core::{
    solve_batch, totals_batch, AtmosphereTable, ComponentMap, ErrorCode, GasHeader, GasTable, Kind, Program,
    SolveError,
};
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyArray3, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyReadonlyArray4, PyUntypedArrayMethods,
};
use pyo3::create_exception;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

create_exception!(cycle_solver._cycle_core, SolveErrorPy, PyRuntimeError);

fn solve_err_to_py(py: Python<'_>, err: SolveError) -> PyErr {
    let cls = py.get_type::<SolveErrorPy>();
    let msg = err.to_string();
    let exc = cls
        .call1((msg,))
        .unwrap_or_else(|_| PyRuntimeError::new_err(err.to_string()).into_value(py).into_bound(py).into_any());
    let _ = exc.setattr("code", err.code.as_str());
    let _ = exc.setattr("component", err.component);
    let _ = exc.setattr("variable", err.variable);
    let _ = exc.setattr("value", err.value);
    let _ = exc.setattr("lo", err.lo);
    let _ = exc.setattr("hi", err.hi);
    let _ = exc.setattr("reason", err.reason);
    let _ = exc.setattr("iterations", err.iterations);
    let _ = exc.setattr("residual", err.residual);
    PyErr::from_value(exc)
}

fn guard<T>(py: Python<'_>, f: impl FnOnce() -> cycle_core::Result<T>) -> PyResult<T> {
    let res = catch_unwind(AssertUnwindSafe(f)).unwrap_or_else(|_| {
        Err(Box::new(SolveError::new(
            ErrorCode::InvalidModel,
            "core",
            "",
            0.0,
            0.0,
            0.0,
            "internal panic in solver core",
        )))
    });
    res.map_err(|e| solve_err_to_py(py, *e))
}

#[pyclass(name = "GasTable", module = "cycle_solver._cycle_core")]
#[derive(Clone)]
pub struct PyGasTable {
    inner: Arc<GasTable>,
}

#[pymethods]
impl PyGasTable {
    #[staticmethod]
    fn from_file(py: Python<'_>, path: String) -> PyResult<Self> {
        let tb = guard(py, || GasTable::from_file(&path))?;
        Ok(Self {
            inner: Arc::new(tb),
        })
    }

    /// Build a table from arrays; `values` has shape `(n_far, n_p, n_t, n_props)`.
    #[staticmethod]
    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature = (*, far, p, t, values, properties, units, far_extrap_limit, source_library,
                        source_version, source_sha256, attribution, test_only=false))]
    fn from_arrays(
        py: Python<'_>,
        far: PyReadonlyArray1<'_, f64>,
        p: PyReadonlyArray1<'_, f64>,
        t: PyReadonlyArray1<'_, f64>,
        values: PyReadonlyArray4<'_, f64>,
        properties: Vec<String>,
        units: HashMap<String, String>,
        far_extrap_limit: f64,
        source_library: String,
        source_version: String,
        source_sha256: String,
        attribution: String,
        test_only: bool,
    ) -> PyResult<Self> {
        let expected = [far.len(), p.len(), t.len(), properties.len()];
        if values.shape() != expected {
            return Err(PyValueError::new_err(format!(
                "values shape {:?} does not match expected {expected:?}",
                values.shape()
            )));
        }
        let header = GasHeader {
            source_library,
            source_version,
            source_sha256,
            payload_sha256: String::new(),
            grid_sizes: [0; 3],
            properties,
            units,
            far_extrap_limit,
            attribution,
            test_only,
        };
        // Iterate in index order: `as_slice` would accept a Fortran-ordered array as is.
        let far = far.as_array().to_vec();
        let p = p.as_array().to_vec();
        let t = t.as_array().to_vec();
        let values = values.as_array().iter().copied().collect();
        let tb = guard(py, || GasTable::from_arrays(header, far, p, t, values, "gas_table"))?;
        Ok(Self {
            inner: Arc::new(tb),
        })
    }

    #[getter]
    fn grid_sizes(&self) -> (usize, usize, usize) {
        let g = self.inner.header.grid_sizes;
        (g[0], g[1], g[2])
    }

    #[getter]
    fn far_bounds(&self) -> (f64, f64) {
        (self.inner.far[0], *self.inner.far.last().unwrap())
    }

    #[getter]
    fn far_extrap_limit(&self) -> f64 {
        self.inner.header.far_extrap_limit
    }

    #[getter]
    fn properties(&self) -> Vec<String> {
        self.inner.header.properties.clone()
    }

    #[getter]
    fn source_library(&self) -> String {
        self.inner.header.source_library.clone()
    }

    #[getter]
    fn source_version(&self) -> String {
        self.inner.header.source_version.clone()
    }

    #[getter]
    fn source_sha256(&self) -> String {
        self.inner.header.source_sha256.clone()
    }

    #[getter]
    fn payload_sha256(&self) -> String {
        self.inner.header.payload_sha256.clone()
    }

    #[getter]
    fn test_only(&self) -> bool {
        self.inner.header.test_only
    }

    #[getter]
    fn attribution(&self) -> String {
        self.inner.header.attribution.clone()
    }

    fn header<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        let h = &self.inner.header;
        d.set_item("source_library", &h.source_library)?;
        d.set_item("source_version", &h.source_version)?;
        d.set_item("source_sha256", &h.source_sha256)?;
        d.set_item("payload_sha256", &h.payload_sha256)?;
        d.set_item("grid_sizes", h.grid_sizes.to_vec())?;
        d.set_item("properties", h.properties.clone())?;
        d.set_item("units", h.units.clone())?;
        d.set_item("far_extrap_limit", h.far_extrap_limit)?;
        d.set_item("attribution", &h.attribution)?;
        d.set_item("test_only", h.test_only)?;
        Ok(d)
    }

    fn far_axis<'py>(&self, py: Python<'py>) -> Bound<'py, PyArray1<f64>> {
        self.inner.far.clone().into_pyarray(py)
    }

    fn p_axis<'py>(&self, py: Python<'py>) -> Bound<'py, PyArray1<f64>> {
        self.inner.p.clone().into_pyarray(py)
    }

    fn t_axis<'py>(&self, py: Python<'py>) -> Bound<'py, PyArray1<f64>> {
        self.inner.t.clone().into_pyarray(py)
    }

    fn values_flat<'py>(&self, py: Python<'py>) -> Bound<'py, PyArray1<f64>> {
        self.inner.values.clone().into_pyarray(py)
    }
}

#[pyclass(name = "AtmosphereTable", module = "cycle_solver._cycle_core")]
#[derive(Clone)]
pub struct PyAtmosphereTable {
    inner: Arc<AtmosphereTable>,
}

#[pymethods]
impl PyAtmosphereTable {
    #[staticmethod]
    fn from_file(py: Python<'_>, path: String) -> PyResult<Self> {
        let atm = guard(py, || AtmosphereTable::from_file(&path))?;
        Ok(Self {
            inner: Arc::new(atm),
        })
    }

    #[getter]
    fn alt_bounds(&self) -> (f64, f64) {
        (self.inner.alt[0], *self.inner.alt.last().unwrap())
    }

    #[getter]
    fn source(&self) -> String {
        self.inner.source.clone()
    }
}

#[pyclass(name = "Program", module = "cycle_solver._cycle_core")]
pub struct PyProgram {
    inner: Program,
}

#[pymethods]
impl PyProgram {
    #[new]
    fn new(gas: &PyGasTable, atm: &PyAtmosphereTable) -> Self {
        Self {
            inner: Program::new(Arc::clone(&gas.inner), Arc::clone(&atm.inner)),
        }
    }

    #[getter]
    fn n_vars(&self) -> usize {
        self.inner.init.len()
    }

    #[getter]
    fn unused_inputs(&self) -> Vec<usize> {
        self.inner.unused_inputs.clone()
    }

    fn add_var(&mut self, py: Python<'_>, init: f64, name: String) -> PyResult<usize> {
        guard(py, || self.inner.add_var(init, name))
    }

    fn set_name(&mut self, py: Python<'_>, var: usize, name: String) -> PyResult<()> {
        guard(py, || self.inner.set_name(var, name))
    }

    fn add_op(
        &mut self,
        py: Python<'_>,
        kind: i32,
        param: usize,
        inputs: Vec<usize>,
        outputs: Vec<usize>,
        comp: String,
    ) -> PyResult<()> {
        guard(py, || {
            let k = Kind::from_i32(kind)?;
            self.inner.add_op(k, param, &inputs, &outputs, comp)
        })
    }

    #[allow(clippy::too_many_arguments)]
    fn add_map(
        &mut self,
        py: Python<'_>,
        x: PyReadonlyArray1<'_, f64>,
        y: PyReadonlyArray1<'_, f64>,
        z: PyReadonlyArray1<'_, f64>,
        n: usize,
        x_name: String,
        y_name: String,
    ) -> PyResult<usize> {
        let xv = x.as_slice()?.to_vec();
        let yv = y.as_slice()?.to_vec();
        let zv = z.as_slice()?.to_vec();
        guard(py, || self.inner.add_map(xv, yv, zv, n, x_name, y_name))
    }

    fn add_table(
        &mut self,
        py: Python<'_>,
        x: PyReadonlyArray1<'_, f64>,
        y: PyReadonlyArray1<'_, f64>,
    ) -> PyResult<usize> {
        let xv = x.as_slice()?.to_vec();
        let yv = y.as_slice()?.to_vec();
        guard(py, || self.inner.add_table(xv, yv))
    }

    fn add_check(&mut self, py: Python<'_>, var: usize, lo: f64, hi: f64, why: String, comp: String) -> PyResult<()> {
        guard(py, || self.inner.add_check(var, lo, hi, why, comp))
    }

    fn add_input(&mut self, py: Python<'_>, var: usize) -> PyResult<()> {
        guard(py, || self.inner.add_input(var))
    }

    fn add_unknown(&mut self, py: Python<'_>, var: usize, lo: f64, hi: f64, scale: f64) -> PyResult<()> {
        guard(py, || self.inner.add_unknown(var, lo, hi, scale))
    }

    fn add_residual(&mut self, py: Python<'_>, var: usize) -> PyResult<()> {
        guard(py, || self.inner.add_residual(var))
    }

    fn finish(&mut self, py: Python<'_>) -> PyResult<()> {
        guard(py, || self.inner.finish())
    }

    /// Solve `n` points. Returns `(X, V_or_None, flags, iterations, residuals, errors)`.
    #[allow(clippy::too_many_arguments, clippy::type_complexity)]
    #[pyo3(signature = (inputs, x0, chain=false, strict=false, threads=1, block=0, return_values=true))]
    fn solve_many<'py>(
        &self,
        py: Python<'py>,
        inputs: PyReadonlyArray2<'py, f64>,
        x0: PyReadonlyArray2<'py, f64>,
        chain: bool,
        strict: bool,
        threads: usize,
        block: usize,
        return_values: bool,
    ) -> PyResult<(
        Bound<'py, PyArray2<f64>>,
        Option<Bound<'py, PyArray2<f64>>>,
        Bound<'py, PyArray1<u64>>,
        Bound<'py, PyArray1<usize>>,
        Bound<'py, PyArray1<f64>>,
        Vec<Option<PyErr>>,
    )> {
        if !self.inner.finished {
            return Err(solve_err_to_py(
                py,
                SolveError::new(
                    ErrorCode::InvalidModel,
                    "engine",
                    "finish",
                    0.0,
                    0.0,
                    0.0,
                    "program must be finished before solving",
                ),
            ));
        }
        let inp_shape = inputs.shape();
        let n = inp_shape[0];
        let ni = inp_shape[1];
        if ni != self.inner.inputs.len() {
            return Err(solve_err_to_py(
                py,
                SolveError::new(
                    ErrorCode::BadInput,
                    "input",
                    "columns",
                    ni as f64,
                    self.inner.inputs.len() as f64,
                    self.inner.inputs.len() as f64,
                    "input matrix column count does not match program inputs",
                ),
            ));
        }
        let x_shape = x0.shape();
        let nu = self.inner.unk.len();
        if x_shape[0] != n || x_shape[1] != nu {
            return Err(solve_err_to_py(
                py,
                SolveError::new(
                    ErrorCode::BadInput,
                    "x0",
                    "shape",
                    x_shape[1] as f64,
                    nu as f64,
                    nu as f64,
                    "initial guess matrix shape does not match (n_points, n_unknowns)",
                ),
            ));
        }
        let inp_vec = inputs.as_slice()?.to_vec();
        let mut x_vec = x0.as_slice()?.to_vec();
        let nv = self.inner.init.len();
        let mut v_vec = if return_values {
            Some(vec![f64::NAN; n * nv])
        } else {
            None
        };

        let statuses = guard(py, || {
            Ok(py.allow_threads(|| {
                solve_batch(
                    &self.inner,
                    n,
                    &inp_vec,
                    &mut x_vec,
                    v_vec.as_deref_mut(),
                    chain,
                    strict,
                    threads.max(1),
                    block,
                )
            }))
        })?;

        let flags: Vec<u64> = statuses.iter().map(|s| s.flags).collect();
        let iters: Vec<usize> = statuses.iter().map(|s| s.iterations).collect();
        let resids: Vec<f64> = statuses.iter().map(|s| s.residual).collect();
        let errs: Vec<Option<PyErr>> = statuses
            .into_iter()
            .map(|s| s.error.map(|e| solve_err_to_py(py, e)))
            .collect();

        let x_arr = PyArray1::from_vec(py, x_vec).reshape((n, nu))?;
        let v_arr = match v_vec {
            Some(buf) => Some(PyArray1::from_vec(py, buf).reshape((n, nv))?),
            None => None,
        };
        Ok((
            x_arr,
            v_arr,
            flags.into_pyarray(py),
            iters.into_pyarray(py),
            resids.into_pyarray(py),
            errs,
        ))
    }

    /// Compute exact total derivatives `d(of) / d(wrt)` with shape `(n, len(of), len(wrt))`.
    #[pyo3(signature = (inputs, x, of, wrt, threads=1))]
    fn totals<'py>(
        &self,
        py: Python<'py>,
        inputs: PyReadonlyArray2<'py, f64>,
        x: PyReadonlyArray2<'py, f64>,
        of: Vec<usize>,
        wrt: Vec<usize>,
        threads: usize,
    ) -> PyResult<Bound<'py, PyArray3<f64>>> {
        let inp_shape = inputs.shape();
        let n = inp_shape[0];
        let x_shape = x.shape();
        let nu = self.inner.unk.len();
        if x_shape[0] != n || x_shape[1] != nu {
            return Err(solve_err_to_py(
                py,
                SolveError::new(
                    ErrorCode::BadInput,
                    "x",
                    "shape",
                    x_shape[1] as f64,
                    nu as f64,
                    nu as f64,
                    "solution matrix shape does not match (n_points, n_unknowns)",
                ),
            ));
        }
        let nof = of.len();
        let nwrt = wrt.len();
        let inp_vec = inputs.as_slice()?.to_vec();
        let x_vec = x.as_slice()?.to_vec();
        let mut jac = vec![0.0; n * nof * nwrt];

        guard(py, || {
            totals_batch(
                &self.inner,
                n,
                &inp_vec,
                &x_vec,
                of,
                wrt,
                &mut jac,
                threads.max(1),
            )
        })?;

        let arr = PyArray1::from_vec(py, jac).reshape((n, nof, nwrt))?;
        Ok(arr)
    }
}

#[pyfunction]
fn load_maps_file<'py>(py: Python<'py>, path: String) -> PyResult<Bound<'py, PyDict>> {
    let maps = guard(py, || ComponentMap::load_maps_file(&path))?;
    let out = PyDict::new(py);
    for m in maps {
        let d = PyDict::new(py);
        d.set_item("name", m.name.clone())?;
        d.set_item("kind", m.kind)?;
        d.set_item("attribution", m.attribution)?;
        d.set_item("defaults", m.defaults)?;
        d.set_item("rline_stall", m.rline_stall)?;
        let axes = PyDict::new(py);
        for (k, v) in m.axes {
            axes.set_item(k, v.into_pyarray(py))?;
        }
        d.set_item("axes", axes)?;
        let tables = PyDict::new(py);
        for (k, v) in m.tables {
            let nrows = v.len();
            let ncols = v.first().map(Vec::len).unwrap_or(0);
            let flat: Vec<f64> = v.into_iter().flatten().collect();
            tables.set_item(k, PyArray1::from_vec(py, flat).reshape((nrows, ncols))?)?;
        }
        d.set_item("tables", tables)?;
        out.set_item(m.name, d)?;
    }
    Ok(out)
}

#[pymodule]
fn _cycle_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    let exc = py.get_type::<SolveErrorPy>();
    exc.setattr("__name__", "SolveError")?;
    exc.setattr("__qualname__", "SolveError")?;
    m.add("SolveError", exc)?;
    m.add_class::<PyGasTable>()?;
    m.add_class::<PyAtmosphereTable>()?;
    m.add_class::<PyProgram>()?;
    m.add_function(wrap_pyfunction!(load_maps_file, m)?)?;
    Ok(())
}
