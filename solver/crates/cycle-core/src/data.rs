//! Versioned loaders and validators for gas tables (`.gtgas`), atmosphere
//! spline tables (`.json`), and component maps (`.json`).

use std::collections::HashMap;
use std::fs;
use std::path::Path;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::error::{fail, ErrorCode, Result, SolveError};

/// Magic header for binary gas tables (independent of solver crate names).
pub const GAS_MAGIC: &[u8; 4] = b"GTGA";
/// Supported binary gas table format version.
pub const GAS_FORMAT_VERSION: u32 = 1;
/// Required thermodynamic property names in every gas table.
const REQUIRED_PROPS: [&str; 5] = ["h", "S", "gamma", "rho", "R"];

#[cold]
fn bad_data<T>(comp: &str, var: &str, reason: impl Into<String>) -> Result<T> {
    Err(Box::new(SolveError::new(
        ErrorCode::BadInput,
        comp,
        var,
        f64::NAN,
        f64::NAN,
        f64::NAN,
        reason,
    )))
}

fn hex_encode(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    hex_encode(&hasher.finalize())
}

fn validate_strictly_increasing(axis: &[f64], label: &str, file: &str) -> Result<()> {
    if axis.len() < 2 {
        return fail(
            ErrorCode::BadInput,
            "data",
            label,
            axis.len() as f64,
            2.0,
            f64::INFINITY,
            &format!("{file}: axis must have at least 2 points"),
        );
    }
    for (i, &v) in axis.iter().enumerate() {
        if !v.is_finite() {
            return fail(
                ErrorCode::BadInput,
                "data",
                label,
                v,
                f64::NEG_INFINITY,
                f64::INFINITY,
                &format!("{file}: non-finite axis value at index {i}"),
            );
        }
        if i > 0 && v <= axis[i - 1] {
            return fail(
                ErrorCode::BadInput,
                "data",
                label,
                v,
                axis[i - 1],
                f64::INFINITY,
                &format!("{file}: axis is not strictly increasing at index {i}"),
            );
        }
    }
    Ok(())
}

fn validate_all_finite(values: &[f64], label: &str, file: &str) -> Result<()> {
    for (i, &v) in values.iter().enumerate() {
        if !v.is_finite() {
            return fail(
                ErrorCode::BadInput,
                "data",
                label,
                v,
                f64::NEG_INFINITY,
                f64::INFINITY,
                &format!("{file}: non-finite value at index {i}"),
            );
        }
    }
    Ok(())
}

fn validate_si_units(units: &HashMap<String, String>, label: &str) -> Result<()> {
    let allowed: &[(&str, &[&str])] = &[
        ("P", &["Pa"]),
        ("T", &["K", "degK"]),
        ("h", &["J/kg"]),
        ("S", &["J/(kg*K)", "J/kg/K"]),
        ("Cp", &["J/(kg*K)", "J/kg/K"]),
        ("Cv", &["J/(kg*K)", "J/kg/K"]),
        ("R", &["J/(kg*K)", "J/kg/K"]),
        ("rho", &["kg/m**3", "kg/m^3"]),
    ];
    for &(key, ok) in allowed {
        if let Some(u) = units.get(key) {
            if !ok.contains(&u.as_str()) {
                return bad_data(
                    "data",
                    &format!("gas_table.units.{key}"),
                    format!("{label}: unsupported unit '{u}' for '{key}' (expected SI: {})", ok.join(" or ")),
                );
            }
        }
    }
    Ok(())
}

/// JSON metadata header stored in `.gtgas` v1 files.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct GasHeader {
    pub source_library: String,
    pub source_version: String,
    pub source_sha256: String,
    pub payload_sha256: String,
    pub grid_sizes: [usize; 3],
    pub properties: Vec<String>,
    pub units: HashMap<String, String>,
    pub far_extrap_limit: f64,
    pub attribution: String,
    #[serde(default)]
    pub test_only: bool,
}

/// Column indices for the five properties used by the thermodynamic kernel.
#[derive(Clone, Copy, Debug)]
pub struct PropIndex {
    pub h: usize,
    pub s: usize,
    pub gamma: usize,
    pub rho: usize,
    pub r: usize,
}

/// Validated, dynamically sized thermodynamic gas table.
#[derive(Clone, Debug)]
pub struct GasTable {
    pub header: GasHeader,
    pub far: Vec<f64>,
    pub p: Vec<f64>,
    pub t: Vec<f64>,
    /// Flattened row-major array of shape `[n_far][n_p][n_t][n_props]`.
    pub values: Vec<f64>,
    pub n_props: usize,
    pub prop_idx: PropIndex,
}

impl GasTable {
    /// Load and validate a `.gtgas` binary gas table from disk.
    pub fn from_file(path: impl AsRef<Path>) -> Result<Self> {
        let path_ref = path.as_ref();
        let label = path_ref
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("gas_table");
        let bytes = fs::read(path_ref)
            .map_err(|e| SolveError::new(ErrorCode::BadInput, "data", "gas_table", f64::NAN, f64::NAN, f64::NAN, format!("cannot read gas table '{label}': {e}")))
            .map_err(Box::new)?;
        Self::from_bytes(&bytes, label)
    }

    /// Parse and validate `.gtgas` bytes, verifying `payload_sha256`.
    pub fn from_bytes(bytes: &[u8], label: &str) -> Result<Self> {
        if bytes.len() < 12 {
            return fail(
                ErrorCode::BadInput,
                "data",
                "gas_table",
                bytes.len() as f64,
                12.0,
                f64::INFINITY,
                &format!("{label}: truncated gas table header"),
            );
        }
        if &bytes[0..4] != GAS_MAGIC {
            return bad_data("data", "gas_table.magic", format!("{label}: invalid gas table magic bytes (expected GTGA)"));
        }
        let version = u32::from_le_bytes(bytes[4..8].try_into().unwrap());
        if version != GAS_FORMAT_VERSION {
            return fail(
                ErrorCode::BadInput,
                "data",
                "gas_table.version",
                version as f64,
                GAS_FORMAT_VERSION as f64,
                GAS_FORMAT_VERSION as f64,
                &format!("{label}: unsupported gas table format version {version}"),
            );
        }
        let header_len = u32::from_le_bytes(bytes[8..12].try_into().unwrap()) as usize;
        let header_end = 12usize
            .checked_add(header_len)
            .ok_or_else(|| Box::new(SolveError::new(ErrorCode::BadInput, "data", "gas_table.header_len", header_len as f64, 0.0, bytes.len() as f64, format!("{label}: header length overflows"))))?;
        if header_end > bytes.len() {
            return fail(
                ErrorCode::BadInput,
                "data",
                "gas_table.header_len",
                header_len as f64,
                0.0,
                (bytes.len() - 12) as f64,
                &format!("{label}: truncated JSON metadata header"),
            );
        }
        let header: GasHeader = serde_json::from_slice(&bytes[12..header_end])
            .map_err(|e| Box::new(SolveError::new(ErrorCode::BadInput, "data", "gas_table.header", f64::NAN, f64::NAN, f64::NAN, format!("{label}: invalid JSON header: {e}"))))?;

        let payload = &bytes[header_end..];
        let actual_sha = sha256_hex(payload);
        if actual_sha != header.payload_sha256.to_ascii_lowercase() {
            return bad_data(
                "data",
                "gas_table.payload_sha256",
                format!("{label}: payload SHA-256 mismatch (expected {}, got {actual_sha})", header.payload_sha256),
            );
        }

        let [nf, np, nt] = header.grid_sizes;
        let n_props = header.properties.len();
        if n_props == 0 {
            return bad_data("data", "gas_table.properties", format!("{label}: gas table declares no properties"));
        }
        let n_data = nf
            .checked_mul(np)
            .and_then(|v| v.checked_mul(nt))
            .and_then(|v| v.checked_mul(n_props))
            .ok_or_else(|| Box::new(SolveError::new(ErrorCode::BadInput, "data", "gas_table.grid_sizes", f64::NAN, f64::NAN, f64::NAN, format!("{label}: grid size overflows usize"))))?;
        let total_f64 = nf
            .checked_add(np)
            .and_then(|v| v.checked_add(nt))
            .and_then(|v| v.checked_add(n_data))
            .ok_or_else(|| Box::new(SolveError::new(ErrorCode::BadInput, "data", "gas_table.grid_sizes", f64::NAN, f64::NAN, f64::NAN, format!("{label}: total element count overflows usize"))))?;
        let expected_bytes = total_f64
            .checked_mul(8)
            .ok_or_else(|| Box::new(SolveError::new(ErrorCode::BadInput, "data", "gas_table.payload", f64::NAN, f64::NAN, f64::NAN, format!("{label}: payload byte count overflows usize"))))?;
        if payload.len() != expected_bytes {
            return fail(
                ErrorCode::BadInput,
                "data",
                "gas_table.payload_bytes",
                payload.len() as f64,
                expected_bytes as f64,
                expected_bytes as f64,
                &format!("{label}: payload byte length mismatch (expected {expected_bytes}, got {})", payload.len()),
            );
        }

        let mut floats = Vec::with_capacity(total_f64);
        for chunk in payload.chunks_exact(8) {
            floats.push(f64::from_le_bytes(chunk.try_into().unwrap()));
        }

        let mut off = 0usize;
        let far = floats[off..off + nf].to_vec();
        off += nf;
        let p = floats[off..off + np].to_vec();
        off += np;
        let t = floats[off..off + nt].to_vec();
        off += nt;
        let values = floats[off..off + n_data].to_vec();

        Self::validate_and_build(header, far, p, t, values, label)
    }

    fn validate_and_build(
        header: GasHeader,
        far: Vec<f64>,
        p: Vec<f64>,
        t: Vec<f64>,
        values: Vec<f64>,
        label: &str,
    ) -> Result<Self> {
        validate_strictly_increasing(&far, "FAR", label)?;
        validate_strictly_increasing(&p, "P", label)?;
        validate_strictly_increasing(&t, "T", label)?;
        validate_all_finite(&values, "gas_values", label)?;
        validate_si_units(&header.units, label)?;

        let far_max = *far.last().unwrap();
        if !header.far_extrap_limit.is_finite() || header.far_extrap_limit < far_max {
            return fail(
                ErrorCode::BadInput,
                "data",
                "far_extrap_limit",
                header.far_extrap_limit,
                far_max,
                f64::INFINITY,
                &format!("{label}: far_extrap_limit must be finite and >= max FAR axis value"),
            );
        }

        let find_prop = |name: &str| -> Result<usize> {
            header
                .properties
                .iter()
                .position(|p| p == name)
                .ok_or_else(|| {
                    Box::new(SolveError::new(
                        ErrorCode::BadInput,
                        "data",
                        "gas_table.properties",
                        f64::NAN,
                        f64::NAN,
                        f64::NAN,
                        format!("{label}: missing required property '{name}'"),
                    ))
                })
        };
        let prop_idx = PropIndex {
            h: find_prop(REQUIRED_PROPS[0])?,
            s: find_prop(REQUIRED_PROPS[1])?,
            gamma: find_prop(REQUIRED_PROPS[2])?,
            rho: find_prop(REQUIRED_PROPS[3])?,
            r: find_prop(REQUIRED_PROPS[4])?,
        };
        let n_props = header.properties.len();
        let (nf, np, nt) = (far.len(), p.len(), t.len());

        // h(T) and S(T) must be strictly increasing along T so inverse lookups are unique.
        for fi in 0..nf {
            for pi in 0..np {
                let base = (fi * np + pi) * nt * n_props;
                for ti in 1..nt {
                    let prev_h = values[base + (ti - 1) * n_props + prop_idx.h];
                    let curr_h = values[base + ti * n_props + prop_idx.h];
                    if curr_h <= prev_h {
                        return bad_data(
                            "data",
                            "gas_table.h",
                            format!("{label}: enthalpy h(T) is not strictly increasing at FAR[{fi}], P[{pi}], T[{ti}]"),
                        );
                    }
                    let prev_s = values[base + (ti - 1) * n_props + prop_idx.s];
                    let curr_s = values[base + ti * n_props + prop_idx.s];
                    if curr_s <= prev_s {
                        return bad_data(
                            "data",
                            "gas_table.S",
                            format!("{label}: entropy S(T) is not strictly increasing at FAR[{fi}], P[{pi}], T[{ti}]"),
                        );
                    }
                }
            }
        }

        Ok(Self {
            header,
            far,
            p,
            t,
            values,
            n_props,
            prop_idx,
        })
    }

    /// Serialize this gas table to `.gtgas` v1 bytes with an updated `payload_sha256`.
    pub fn to_bytes(&self) -> Result<Vec<u8>> {
        let mut payload = Vec::with_capacity(
            (self.far.len() + self.p.len() + self.t.len() + self.values.len()) * 8,
        );
        for slice in [
            self.far.as_slice(),
            self.p.as_slice(),
            self.t.as_slice(),
            self.values.as_slice(),
        ] {
            for &v in slice {
                payload.extend_from_slice(&v.to_le_bytes());
            }
        }
        let mut header = self.header.clone();
        header.grid_sizes = [self.far.len(), self.p.len(), self.t.len()];
        header.payload_sha256 = sha256_hex(&payload);
        let header_bytes = serde_json::to_vec(&header)
            .map_err(|e| Box::new(SolveError::new(ErrorCode::BadInput, "data", "gas_table.header", f64::NAN, f64::NAN, f64::NAN, format!("cannot serialize gas table header: {e}"))))?;
        let header_len: u32 = header_bytes
            .len()
            .try_into()
            .map_err(|_| Box::new(SolveError::new(ErrorCode::BadInput, "data", "gas_table.header_len", header_bytes.len() as f64, 0.0, u32::MAX as f64, "gas table JSON header exceeds u32::MAX bytes")))?;
        let mut out = Vec::with_capacity(12 + header_bytes.len() + payload.len());
        out.extend_from_slice(GAS_MAGIC);
        out.extend_from_slice(&GAS_FORMAT_VERSION.to_le_bytes());
        out.extend_from_slice(&header_len.to_le_bytes());
        out.extend_from_slice(&header_bytes);
        out.extend_from_slice(&payload);
        Ok(out)
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct AtmosphereFile {
    #[serde(default = "default_version")]
    format_version: u32,
    #[serde(default)]
    source: String,
    alt: Vec<f64>,
    #[serde(rename = "T_c")]
    t_c: Vec<f64>,
    #[serde(rename = "P_c")]
    p_c: Vec<f64>,
}

fn default_version() -> u32 {
    1
}

/// Validated piecewise-cubic US 1976 atmosphere spline table.
#[derive(Clone, Debug)]
pub struct AtmosphereTable {
    pub source: String,
    pub alt: Vec<f64>,
    /// Row-major coefficients `[4][n_alt - 1]`, highest power first.
    pub t_c: Vec<f64>,
    /// Row-major coefficients `[4][n_alt - 1]`, highest power first.
    pub p_c: Vec<f64>,
}

impl AtmosphereTable {
    pub fn from_file(path: impl AsRef<Path>) -> Result<Self> {
        let path_ref = path.as_ref();
        let label = path_ref
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("atmosphere");
        let text = fs::read_to_string(path_ref)
            .map_err(|e| Box::new(SolveError::new(ErrorCode::BadInput, "data", "atmosphere", f64::NAN, f64::NAN, f64::NAN, format!("cannot read atmosphere file '{label}': {e}"))))?;
        Self::from_json(&text, label)
    }

    pub fn from_json(text: &str, label: &str) -> Result<Self> {
        let raw: AtmosphereFile = serde_json::from_str(text)
            .map_err(|e| Box::new(SolveError::new(ErrorCode::BadInput, "data", "atmosphere", f64::NAN, f64::NAN, f64::NAN, format!("{label}: invalid atmosphere JSON: {e}"))))?;
        if raw.format_version != 1 {
            return fail(
                ErrorCode::BadInput,
                "data",
                "atmosphere.format_version",
                raw.format_version as f64,
                1.0,
                1.0,
                &format!("{label}: unsupported atmosphere format version {}", raw.format_version),
            );
        }
        validate_strictly_increasing(&raw.alt, "alt", label)?;
        let expected = 4 * (raw.alt.len() - 1);
        if raw.t_c.len() != expected {
            return fail(
                ErrorCode::BadInput,
                "data",
                "T_c",
                raw.t_c.len() as f64,
                expected as f64,
                expected as f64,
                &format!("{label}: T_c length mismatch"),
            );
        }
        if raw.p_c.len() != expected {
            return fail(
                ErrorCode::BadInput,
                "data",
                "P_c",
                raw.p_c.len() as f64,
                expected as f64,
                expected as f64,
                &format!("{label}: P_c length mismatch"),
            );
        }
        validate_all_finite(&raw.t_c, "T_c", label)?;
        validate_all_finite(&raw.p_c, "P_c", label)?;
        Ok(Self {
            source: raw.source,
            alt: raw.alt,
            t_c: raw.t_c,
            p_c: raw.p_c,
        })
    }
}

#[derive(Clone, Debug, Deserialize)]
struct MapCollectionFile {
    format_version: Option<u32>,
    #[serde(default)]
    attribution: String,
    maps: HashMap<String, RawComponentMap>,
}

#[derive(Clone, Debug, Deserialize)]
struct RawComponentMap {
    #[serde(default)]
    kind: Option<String>,
    #[serde(default)]
    attribution: Option<String>,
    #[serde(default)]
    defaults: HashMap<String, f64>,
    axes: HashMap<String, Vec<f64>>,
    tables: HashMap<String, serde_json::Value>,
    #[serde(default)]
    rline_stall: Option<f64>,
}

/// Validated 2-D turbomachinery component map.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ComponentMap {
    #[serde(default = "default_version")]
    pub format_version: u32,
    pub name: String,
    pub kind: String,
    #[serde(default)]
    pub attribution: String,
    #[serde(default)]
    pub defaults: HashMap<String, f64>,
    pub axes: HashMap<String, Vec<f64>>,
    pub tables: HashMap<String, Vec<Vec<f64>>>,
    #[serde(default)]
    pub rline_stall: Option<f64>,
}

impl ComponentMap {
    pub fn validate(&self) -> Result<()> {
        if self.format_version != 1 {
            return fail(
                ErrorCode::BadInput,
                &self.name,
                "format_version",
                self.format_version as f64,
                1.0,
                1.0,
                "unsupported component map format version",
            );
        }
        let (x_name, y_name, req_tables): (&str, &str, &[&str]) = match self.kind.as_str() {
            "compressor" => ("NcMap", "RlineMap", &["WcMap", "effMap", "PRmap"]),
            "turbine" => ("NpMap", "PRmap", &["WpMap", "effMap"]),
            other => {
                return bad_data(
                    &self.name,
                    "kind",
                    format!("unsupported map kind '{other}' (expected compressor or turbine)"),
                );
            }
        };
        let x = self
            .axes
            .get(x_name)
            .ok_or_else(|| Box::new(SolveError::new(ErrorCode::BadInput, &self.name, x_name, f64::NAN, f64::NAN, f64::NAN, "missing map x axis")))?;
        let y = self
            .axes
            .get(y_name)
            .ok_or_else(|| Box::new(SolveError::new(ErrorCode::BadInput, &self.name, y_name, f64::NAN, f64::NAN, f64::NAN, "missing map y axis")))?;
        validate_strictly_increasing(x, x_name, &self.name)?;
        validate_strictly_increasing(y, y_name, &self.name)?;
        for &tbl in req_tables {
            let grid = self
                .tables
                .get(tbl)
                .ok_or_else(|| Box::new(SolveError::new(ErrorCode::BadInput, &self.name, tbl, f64::NAN, f64::NAN, f64::NAN, "missing required map table")))?;
            if grid.len() != x.len() {
                return fail(
                    ErrorCode::BadInput,
                    &self.name,
                    tbl,
                    grid.len() as f64,
                    x.len() as f64,
                    x.len() as f64,
                    "map table row count does not match x axis length",
                );
            }
            for row in grid {
                if row.len() != y.len() {
                    return fail(
                        ErrorCode::BadInput,
                        &self.name,
                        tbl,
                        row.len() as f64,
                        y.len() as f64,
                        y.len() as f64,
                        "map table column count does not match y axis length",
                    );
                }
                validate_all_finite(row, tbl, &self.name)?;
            }
        }
        if let Some(rs) = self.rline_stall {
            if !rs.is_finite() {
                return bad_data(&self.name, "rline_stall", "rline_stall must be finite");
            }
        }
        Ok(())
    }

    /// Load and validate all 2-D component maps from a JSON collection file.
    pub fn load_maps_file(path: impl AsRef<Path>) -> Result<Vec<ComponentMap>> {
        let path_ref = path.as_ref();
        let label = path_ref
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("maps.json");
        let text = fs::read_to_string(path_ref)
            .map_err(|e| Box::new(SolveError::new(ErrorCode::BadInput, "data", "maps", f64::NAN, f64::NAN, f64::NAN, format!("cannot read maps file '{label}': {e}"))))?;
        Self::load_maps_json(&text, label)
    }

    /// Parse and validate a JSON map collection, rejecting 3-D tables and bad versions.
    pub fn load_maps_json(text: &str, label: &str) -> Result<Vec<ComponentMap>> {
        let collection: MapCollectionFile = serde_json::from_str(text)
            .map_err(|e| Box::new(SolveError::new(ErrorCode::BadInput, "data", "maps", f64::NAN, f64::NAN, f64::NAN, format!("{label}: invalid maps JSON: {e}"))))?;
        let fmt_ver = collection.format_version.ok_or_else(|| {
            Box::new(SolveError::new(
                ErrorCode::BadInput,
                "data",
                "format_version",
                f64::NAN,
                f64::NAN,
                f64::NAN,
                format!("{label}: missing format_version field"),
            ))
        })?;
        if fmt_ver != 1 {
            return fail(
                ErrorCode::BadInput,
                "data",
                "format_version",
                fmt_ver as f64,
                1.0,
                1.0,
                &format!("{label}: unsupported maps format_version {fmt_ver}"),
            );
        }

        let mut names: Vec<String> = collection.maps.keys().cloned().collect();
        names.sort();
        let mut out = Vec::with_capacity(names.len());
        for name in names {
            let raw = &collection.maps[&name];
            let kind = match raw.kind.as_deref() {
                Some(k) => k.to_string(),
                None => {
                    return bad_data(&name, "kind", format!("{label}: missing map kind for '{name}'"));
                }
            };
            let mut tables_2d: HashMap<String, Vec<Vec<f64>>> = HashMap::new();
            for (tname, val) in &raw.tables {
                let rows = val.as_array().ok_or_else(|| {
                    Box::new(SolveError::new(
                        ErrorCode::BadInput,
                        &name,
                        tname,
                        f64::NAN,
                        f64::NAN,
                        f64::NAN,
                        "map table must be a 2-D array of finite numbers",
                    ))
                })?;
                let mut parsed_rows = Vec::with_capacity(rows.len());
                for row_val in rows {
                    let cols = row_val.as_array().ok_or_else(|| {
                        Box::new(SolveError::new(
                            ErrorCode::BadInput,
                            &name,
                            tname,
                            f64::NAN,
                            f64::NAN,
                            f64::NAN,
                            "map table must be a 2-D array of finite numbers",
                        ))
                    })?;
                    let mut parsed_cols = Vec::with_capacity(cols.len());
                    for cell in cols {
                        if cell.is_array() {
                            return bad_data(
                                &name,
                                tname,
                                "3-D map tables are not supported; export a single 2-D alpha slice",
                            );
                        }
                        let num = cell.as_f64().ok_or_else(|| {
                            Box::new(SolveError::new(
                                ErrorCode::BadInput,
                                &name,
                                tname,
                                f64::NAN,
                                f64::NAN,
                                f64::NAN,
                                "map table entry is not a finite number",
                            ))
                        })?;
                        parsed_cols.push(num);
                    }
                    parsed_rows.push(parsed_cols);
                }
                tables_2d.insert(tname.clone(), parsed_rows);
            }

            let map = ComponentMap {
                format_version: fmt_ver,
                name,
                kind,
                attribution: raw
                    .attribution
                    .clone()
                    .unwrap_or_else(|| collection.attribution.clone()),
                defaults: raw.defaults.clone(),
                axes: raw.axes.clone(),
                tables: tables_2d,
                rline_stall: raw.rline_stall,
            };
            map.validate()?;
            out.push(map);
        }
        Ok(out)
    }
}
