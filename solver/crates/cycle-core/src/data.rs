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
fn bad_data_err(comp: &str, var: &str, reason: impl Into<String>) -> Box<SolveError> {
    Box::new(SolveError::new(
        ErrorCode::BadInput,
        comp,
        var,
        f64::NAN,
        f64::NAN,
        f64::NAN,
        reason,
    ))
}

#[cold]
fn bad_data<T>(comp: &str, var: &str, reason: impl Into<String>) -> Result<T> {
    Err(bad_data_err(comp, var, reason))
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

/// Little-endian `<f8` payload of a gas table: `FAR`, `P`, `T`, then the values.
fn gas_payload(far: &[f64], p: &[f64], t: &[f64], values: &[f64]) -> Vec<u8> {
    let mut payload = Vec::with_capacity((far.len() + p.len() + t.len() + values.len()) * 8);
    for slice in [far, p, t, values] {
        for &v in slice {
            payload.extend_from_slice(&v.to_le_bytes());
        }
    }
    payload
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
            .map_err(|e| bad_data_err("data", "gas_table", format!("cannot read gas table '{label}': {e}")))?;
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
            .map_err(|e| bad_data_err("data", "gas_table.header", format!("{label}: invalid JSON header: {e}")))?;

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
            .ok_or_else(|| bad_data_err("data", "gas_table.grid_sizes", format!("{label}: grid size overflows usize")))?;
        let total_f64 = nf
            .checked_add(np)
            .and_then(|v| v.checked_add(nt))
            .and_then(|v| v.checked_add(n_data))
            .ok_or_else(|| bad_data_err("data", "gas_table.grid_sizes", format!("{label}: total element count overflows usize")))?;
        let expected_bytes = total_f64
            .checked_mul(8)
            .ok_or_else(|| bad_data_err("data", "gas_table.payload", format!("{label}: payload byte count overflows usize")))?;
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

    /// Build a gas table from in-memory arrays, with the same checks as [`Self::from_file`].
    ///
    /// `values` is row-major `[n_far][n_p][n_t][n_props]`. `header.grid_sizes` and
    /// `header.payload_sha256` are computed here; any supplied values are replaced.
    pub fn from_arrays(
        mut header: GasHeader,
        far: Vec<f64>,
        p: Vec<f64>,
        t: Vec<f64>,
        values: Vec<f64>,
        label: &str,
    ) -> Result<Self> {
        let n_props = header.properties.len();
        if n_props == 0 {
            return bad_data("data", "gas_table.properties", format!("{label}: gas table declares no properties"));
        }
        let expected = far.len() * p.len() * t.len() * n_props;
        if values.len() != expected {
            return fail(
                ErrorCode::BadInput,
                "data",
                "gas_table.values",
                values.len() as f64,
                expected as f64,
                expected as f64,
                &format!("{label}: values length mismatch (expected {expected}, got {})", values.len()),
            );
        }
        header.grid_sizes = [far.len(), p.len(), t.len()];
        header.payload_sha256 = sha256_hex(&gas_payload(&far, &p, &t, &values));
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
                .ok_or_else(|| bad_data_err("data", "gas_table.properties", format!("{label}: missing required property '{name}'")))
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
        // With the FAR-limit check below, this is exactly the condition needed; proved in
        // `proofs/CycleProofs/Inversion.lean`: `loaderCheck_iff`.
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

        // Check linear FAR extrapolation at far_extrap_limit (negative weight can flip slopes).
        if header.far_extrap_limit > far_max {
            let f0 = far[nf - 2];
            let f1 = far[nf - 1];
            let w = (header.far_extrap_limit - f0) / (f1 - f0);
            for pi in 0..np {
                let base0 = ((nf - 2) * np + pi) * nt * n_props;
                let base1 = ((nf - 1) * np + pi) * nt * n_props;
                for ti in 1..nt {
                    let prev_h0 = values[base0 + (ti - 1) * n_props + prop_idx.h];
                    let prev_h1 = values[base1 + (ti - 1) * n_props + prop_idx.h];
                    let curr_h0 = values[base0 + ti * n_props + prop_idx.h];
                    let curr_h1 = values[base1 + ti * n_props + prop_idx.h];
                    let prev_h = prev_h0 + w * (prev_h1 - prev_h0);
                    let curr_h = curr_h0 + w * (curr_h1 - curr_h0);
                    if curr_h <= prev_h {
                        return bad_data(
                            "data",
                            "gas_table.h",
                            format!(
                                "{label}: enthalpy h(T) is not strictly increasing at FAR=far_extrap_limit ({}), P[{pi}], T[{ti}]",
                                header.far_extrap_limit
                            ),
                        );
                    }
                    let prev_s0 = values[base0 + (ti - 1) * n_props + prop_idx.s];
                    let prev_s1 = values[base1 + (ti - 1) * n_props + prop_idx.s];
                    let curr_s0 = values[base0 + ti * n_props + prop_idx.s];
                    let curr_s1 = values[base1 + ti * n_props + prop_idx.s];
                    let prev_s = prev_s0 + w * (prev_s1 - prev_s0);
                    let curr_s = curr_s0 + w * (curr_s1 - curr_s0);
                    if curr_s <= prev_s {
                        return bad_data(
                            "data",
                            "gas_table.S",
                            format!(
                                "{label}: entropy S(T) is not strictly increasing at FAR=far_extrap_limit ({}), P[{pi}], T[{ti}]",
                                header.far_extrap_limit
                            ),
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
        let payload = gas_payload(&self.far, &self.p, &self.t, &self.values);
        let mut header = self.header.clone();
        header.grid_sizes = [self.far.len(), self.p.len(), self.t.len()];
        header.payload_sha256 = sha256_hex(&payload);
        let header_bytes = serde_json::to_vec(&header)
            .map_err(|e| bad_data_err("data", "gas_table.header", format!("cannot serialize gas table header: {e}")))?;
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
            .map_err(|e| bad_data_err("data", "atmosphere", format!("cannot read atmosphere file '{label}': {e}")))?;
        Self::from_json(&text, label)
    }

    pub fn from_json(text: &str, label: &str) -> Result<Self> {
        let raw: AtmosphereFile = serde_json::from_str(text)
            .map_err(|e| bad_data_err("data", "atmosphere", format!("{label}: invalid atmosphere JSON: {e}")))?;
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

fn deserialize_unique_maps<'de, D>(
    deserializer: D,
) -> std::result::Result<HashMap<String, RawComponentMap>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    struct UniqueMapVisitor;
    impl<'de> serde::de::Visitor<'de> for UniqueMapVisitor {
        type Value = HashMap<String, RawComponentMap>;
        fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            f.write_str("a map collection object with unique map names")
        }
        fn visit_map<A>(self, mut access: A) -> std::result::Result<Self::Value, A::Error>
        where
            A: serde::de::MapAccess<'de>,
        {
            let mut out = HashMap::new();
            while let Some((k, v)) = access.next_entry::<String, RawComponentMap>()? {
                if out.contains_key(&k) {
                    return Err(serde::de::Error::custom(format!("duplicate map name '{k}'")));
                }
                out.insert(k, v);
            }
            Ok(out)
        }
    }
    deserializer.deserialize_map(UniqueMapVisitor)
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct MapCollectionFile {
    format_version: Option<u32>,
    #[serde(default)]
    attribution: String,
    #[serde(deserialize_with = "deserialize_unique_maps")]
    maps: HashMap<String, RawComponentMap>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct RawComponentMap {
    kind: String,
    #[serde(default)]
    alpha_slice: Option<usize>,
    #[serde(default)]
    attribution: Option<String>,
    #[serde(default)]
    defaults: HashMap<String, f64>,
    axes: HashMap<String, Vec<f64>>,
    tables: HashMap<String, Vec<Vec<f64>>>,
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
            .ok_or_else(|| bad_data_err(&self.name, x_name, "missing map x axis"))?;
        let y = self
            .axes
            .get(y_name)
            .ok_or_else(|| bad_data_err(&self.name, y_name, "missing map y axis"))?;
        validate_strictly_increasing(x, x_name, &self.name)?;
        validate_strictly_increasing(y, y_name, &self.name)?;
        for &tbl in req_tables {
            let grid = self
                .tables
                .get(tbl)
                .ok_or_else(|| bad_data_err(&self.name, tbl, "missing required map table"))?;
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
            let (lo, hi) = (y[0], y[y.len() - 1]);
            if !rs.is_finite() || (self.kind == "compressor" && (rs < lo || rs > hi)) {
                return fail(
                    ErrorCode::BadInput,
                    &self.name,
                    "rline_stall",
                    rs,
                    lo,
                    hi,
                    "rline_stall must be finite and lie inside the RlineMap axis",
                );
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
            .map_err(|e| bad_data_err("data", "maps", format!("cannot read maps file '{label}': {e}")))?;
        Self::load_maps_json(&text, label)
    }

    /// Parse and validate a JSON map collection, rejecting 3-D tables, duplicates, and bad versions.
    pub fn load_maps_json(text: &str, label: &str) -> Result<Vec<ComponentMap>> {
        let collection: MapCollectionFile = serde_json::from_str(text)
            .map_err(|e| bad_data_err("data", "maps", format!("{label}: invalid maps JSON: {e}")))?;
        let fmt_ver = collection
            .format_version
            .ok_or_else(|| bad_data_err("data", "format_version", format!("{label}: missing format_version field")))?;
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
        if collection.maps.is_empty() {
            return bad_data("data", "maps", format!("{label}: maps collection is empty"));
        }

        let mut names: Vec<String> = collection.maps.keys().cloned().collect();
        names.sort();
        let mut out = Vec::with_capacity(names.len());
        for name in names {
            let raw = &collection.maps[&name];
            let _ = raw.alpha_slice;
            let map = ComponentMap {
                format_version: fmt_ver,
                name,
                kind: raw.kind.clone(),
                attribution: raw
                    .attribution
                    .clone()
                    .unwrap_or_else(|| collection.attribution.clone()),
                defaults: raw.defaults.clone(),
                axes: raw.axes.clone(),
                tables: raw.tables.clone(),
                rline_stall: raw.rline_stall,
            };
            map.validate()?;
            out.push(map);
        }
        Ok(out)
    }
}
