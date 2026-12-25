//! Structured, fail-fast error types returned by the cycle solver.

use std::fmt;

/// Machine-readable error categories returned without parsing text.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(i32)]
pub enum ErrorCode {
    BadInput = 1,
    Domain = 2,
    NotConverged = 3,
    OffMap = 4,
    Singular = 5,
    InvalidModel = 6,
    /// Newton stopped short with an unknown clamped at its bound.
    AtBound = 7,
}

impl ErrorCode {
    pub fn as_str(self) -> &'static str {
        match self {
            ErrorCode::BadInput => "bad_input",
            ErrorCode::Domain => "domain",
            ErrorCode::NotConverged => "not_converged",
            ErrorCode::OffMap => "off_map",
            ErrorCode::Singular => "singular",
            ErrorCode::InvalidModel => "invalid_model",
            ErrorCode::AtBound => "at_bound",
        }
    }
}

impl fmt::Display for ErrorCode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Structured solver failure carrying location, offending value, and bounds.
#[derive(Clone, Debug, PartialEq)]
pub struct SolveError {
    pub code: ErrorCode,
    pub component: String,
    pub variable: String,
    pub value: f64,
    pub lo: f64,
    pub hi: f64,
    pub reason: String,
    pub iterations: usize,
    pub residual: f64,
}

impl SolveError {
    #[cold]
    pub fn new(
        code: ErrorCode,
        component: impl Into<String>,
        variable: impl Into<String>,
        value: f64,
        lo: f64,
        hi: f64,
        reason: impl Into<String>,
    ) -> Self {
        Self {
            code,
            component: component.into(),
            variable: variable.into(),
            value,
            lo,
            hi,
            reason: reason.into(),
            iterations: 0,
            residual: f64::NAN,
        }
    }

    pub fn with_progress(mut self, iterations: usize, residual: f64) -> Self {
        self.iterations = iterations;
        self.residual = residual;
        self
    }
}

impl fmt::Display for SolveError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        if self.value.is_nan() && self.lo.is_nan() && self.hi.is_nan() {
            write!(f, "[{}] {}: {}: {}", self.code, self.component, self.variable, self.reason)?;
        } else {
            write!(
                f,
                "[{}] {}: {} = {} (allowed {} to {}): {}",
                self.code, self.component, self.variable, self.value, self.lo, self.hi, self.reason
            )?;
        }
        if self.iterations > 0 || self.residual.is_finite() {
            write!(
                f,
                " (iteration {}, residual {:.2e})",
                self.iterations, self.residual
            )?;
        }
        Ok(())
    }
}

impl std::error::Error for SolveError {}

pub type Result<T> = std::result::Result<T, Box<SolveError>>;

#[cold]
pub fn fail<T>(
    code: ErrorCode,
    component: &str,
    variable: &str,
    value: f64,
    lo: f64,
    hi: f64,
    reason: &str,
) -> Result<T> {
    Err(Box::new(SolveError::new(
        code, component, variable, value, lo, hi, reason,
    )))
}
