//! Read an ETS2 / ATS save game and report on it.
//!
//! A save is a `.sii` unit file like any other: [`crate::sii::decode`] gets it
//! down to binary `BSII` and this module reads the units that matter. Right now
//! that is the delivery log — every finished job, with its source and
//! destination company, cargo, distance, revenue, truck and job type.
//!
//! The entry stores those in one `params` string array whose slots are
//! positional and undocumented. The indices below come from the community's
//! reverse engineering (forum.scssoft.com, topic 317674). They are the one part
//! of this module that is guesswork rather than format specification, so the
//! JSON output is the safest thing to build on.
//!
//! Cargo metadata is read from the installed game rather than baked in, so it
//! reflects whichever DLC the profile actually owns. See [`cargo_metadata`].

use std::collections::BTreeMap;
use std::fmt;
use std::path::Path;

use crate::sii::{self, bsii};

pub const COMPANY_PREFIX: &str = "company.volatile.";
pub const CARGO_PREFIX: &str = "cargo.";
pub const VEHICLE_PREFIX: &str = "vehicle.";

// Positions inside `delivery_log_entry.params`.
pub const P_SOURCE_COMPANY: usize = 1;
pub const P_DESTINATION_COMPANY: usize = 2;
pub const P_CARGO: usize = 3;
pub const P_REVENUE: usize = 5;
pub const P_DISTANCE: usize = 6;
pub const P_TRUCK: usize = 16;
pub const P_JOB_TYPE: usize = 18;
pub const MIN_PARAMS: usize = P_JOB_TYPE + 1;

#[derive(Debug)]
pub enum Error {
    Sii(sii::Error),
    Bsii(bsii::Error),
    NotBinary(String),
    NoDeliveryLog,
    MissingField(&'static str),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Sii(e) => write!(f, "{e}"),
            Self::Bsii(e) => write!(f, "{e}"),
            Self::NotBinary(got) => write!(
                f,
                "save games are stored as binary SII; this file decoded to \
                 {got}, which carries no structure to read"
            ),
            Self::NoDeliveryLog => {
                write!(f, "no delivery_log unit in this file -- is it a save?")
            }
            Self::MissingField(which) => write!(f, "{which}"),
        }
    }
}

impl std::error::Error for Error {}

impl From<sii::Error> for Error {
    fn from(e: sii::Error) -> Self {
        Self::Sii(e)
    }
}

impl From<bsii::Error> for Error {
    fn from(e: bsii::Error) -> Self {
        Self::Bsii(e)
    }
}

fn strip_prefix<'a>(value: &'a str, prefix: &str) -> &'a str {
    value.strip_prefix(prefix).unwrap_or(value)
}

/// `company.volatile.stokes.amsterdam` -> `stokes`.
pub fn company_id(value: &str) -> &str {
    strip_prefix(value, COMPANY_PREFIX)
        .split('.')
        .next()
        .unwrap_or(value)
}

/// One finished job.
#[derive(Debug, Clone, PartialEq)]
pub struct Delivery {
    pub source_company: String,
    pub destination_company: String,
    pub cargo: String,
    pub distance_km: u32,
    pub revenue: f64,
    pub truck: String,
    pub job_type: String,
}

impl Delivery {
    /// Build from a `params` array. Returns `None` when it is too short or the
    /// numeric slots do not parse — one malformed entry should not sink the log.
    pub fn from_params(params: &[String]) -> Option<Self> {
        if params.len() < MIN_PARAMS {
            return None;
        }
        Some(Self {
            source_company: params[P_SOURCE_COMPANY].clone(),
            destination_company: params[P_DESTINATION_COMPANY].clone(),
            cargo: params[P_CARGO].clone(),
            distance_km: params[P_DISTANCE].parse().ok()?,
            revenue: params[P_REVENUE].parse().ok()?,
            truck: params[P_TRUCK].clone(),
            job_type: params[P_JOB_TYPE].clone(),
        })
    }

    pub fn cargo_id(&self) -> &str {
        strip_prefix(&self.cargo, CARGO_PREFIX)
    }

    pub fn source_id(&self) -> &str {
        company_id(&self.source_company)
    }

    pub fn destination_id(&self) -> &str {
        company_id(&self.destination_company)
    }

    pub fn brand(&self) -> &str {
        strip_prefix(&self.truck, VEHICLE_PREFIX)
            .split('.')
            .next()
            .unwrap_or(&self.truck)
    }
}

/// The parts of a save game this module understands.
#[derive(Debug, Clone)]
pub struct Save {
    pub deliveries: Vec<Delivery>,
}

/// Aggregates over the delivery log.
#[derive(Debug, Clone, Default)]
pub struct Analytics {
    pub delivery_count: usize,
    pub total_distance_km: u64,
    pub total_revenue: f64,
    pub revenue_per_km: f64,
    pub average_distance_km: f64,
    pub unique_cargos: Vec<String>,
    pub unique_companies: Vec<String>,
    pub job_type_breakdown: BTreeMap<String, usize>,
    pub brand_distance_km: BTreeMap<String, u64>,
    pub top_cargos: Vec<(String, usize)>,
    pub top_companies: Vec<(String, usize)>,
    /// Present only when cargo metadata was supplied.
    pub cargo_metadata_hits: Option<usize>,
    pub trailer_body_types: BTreeMap<String, usize>,
    pub cargo_groups: BTreeMap<String, usize>,
    pub adr_classes: BTreeMap<u32, usize>,
    pub cargo_available: Option<usize>,
}

fn top_n(counts: &BTreeMap<String, usize>, n: usize) -> Vec<(String, usize)> {
    let mut v: Vec<(String, usize)> = counts.iter().map(|(k, c)| (k.clone(), *c)).collect();
    // Ties break on the name so the output is stable.
    v.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    v.truncate(n);
    v
}

impl Save {
    pub fn analytics(&self, meta: Option<&BTreeMap<String, CargoInfo>>) -> Analytics {
        let d = &self.deliveries;
        let mut jobs = BTreeMap::new();
        let mut brand_km: BTreeMap<String, u64> = BTreeMap::new();
        let mut company_jobs: BTreeMap<String, usize> = BTreeMap::new();
        let mut cargo_jobs: BTreeMap<String, usize> = BTreeMap::new();
        for x in d {
            *jobs.entry(x.job_type.clone()).or_insert(0) += 1;
            *brand_km.entry(x.brand().to_string()).or_insert(0) += u64::from(x.distance_km);
            *company_jobs.entry(x.source_id().to_string()).or_insert(0) += 1;
            *company_jobs
                .entry(x.destination_id().to_string())
                .or_insert(0) += 1;
            *cargo_jobs.entry(x.cargo_id().to_string()).or_insert(0) += 1;
        }
        let total_km: u64 = d.iter().map(|x| u64::from(x.distance_km)).sum();
        let total_rev: f64 = d.iter().map(|x| x.revenue).sum();

        let mut out = Analytics {
            delivery_count: d.len(),
            total_distance_km: total_km,
            total_revenue: total_rev,
            revenue_per_km: if total_km > 0 {
                total_rev / total_km as f64
            } else {
                0.0
            },
            average_distance_km: if d.is_empty() {
                0.0
            } else {
                total_km as f64 / d.len() as f64
            },
            unique_cargos: cargo_jobs.keys().cloned().collect(),
            unique_companies: company_jobs.keys().cloned().collect(),
            job_type_breakdown: jobs,
            brand_distance_km: brand_km,
            top_cargos: top_n(&cargo_jobs, 10),
            top_companies: top_n(&company_jobs, 10),
            ..Default::default()
        };

        if let Some(meta) = meta {
            let mut known = 0usize;
            for x in d {
                let Some(info) = meta.get(x.cargo_id()) else {
                    continue;
                };
                known += 1;
                for b in &info.body_types {
                    *out.trailer_body_types.entry(b.clone()).or_insert(0) += 1;
                }
                for g in &info.groups {
                    *out.cargo_groups.entry(g.clone()).or_insert(0) += 1;
                }
                *out.adr_classes
                    .entry(info.adr_class.unwrap_or(0))
                    .or_insert(0) += 1;
            }
            out.cargo_metadata_hits = Some(known);
            out.cargo_available = Some(meta.len());
        }
        out
    }
}

/// Decode `data` in whatever encoding it arrives in and pull the save out.
pub fn load(data: &[u8]) -> Result<Save, Error> {
    let binary = sii::decode(data, true)?;
    if sii::detect(&binary) != sii::Format::Bsii {
        return Err(Error::NotBinary(sii::detect(&binary).to_string()));
    }
    let parsed = bsii::parse(&binary)?;
    Ok(Save {
        deliveries: deliveries(&parsed)?,
    })
}

fn deliveries(parsed: &bsii::BsiiFile<'_>) -> Result<Vec<Delivery>, Error> {
    let log = parsed
        .blocks_named("delivery_log")
        .next()
        .ok_or(Error::NoDeliveryLog)?;
    let Some(bsii::Value::Array(order)) = parsed.field(log, "entries") else {
        return Err(Error::MissingField("delivery_log has no 'entries' array"));
    };

    // Index the entry blocks so ordering is a lookup rather than a scan.
    let mut by_id: BTreeMap<String, &bsii::Block<'_>> = BTreeMap::new();
    let mut have_entries = false;
    for block in parsed.blocks_named("delivery_log_entry") {
        have_entries = true;
        by_id.insert(block.id.to_string(), block);
    }
    if !have_entries {
        return Ok(Vec::new());
    }
    // Every delivery_log_entry shares one prototype, so check the field once.
    if let Some(first) = parsed.blocks_named("delivery_log_entry").next() {
        if parsed.field(first, "params").is_none() {
            return Err(Error::MissingField(
                "delivery_log_entry has no 'params' field",
            ));
        }
    }

    let mut out = Vec::with_capacity(order.len());
    for id in order {
        let bsii::Value::Id(id) = id else { continue };
        let Some(block) = by_id.get(&id.to_string()) else {
            continue;
        };
        let Some(bsii::Value::Array(params)) = parsed.field(block, "params") else {
            continue;
        };
        let text: Vec<String> = params
            .iter()
            .map(|v| match v {
                bsii::Value::String(s) => String::from_utf8_lossy(s).into_owned(),
                bsii::Value::Encoded(s) => s.clone(),
                other => format!("{other:?}"),
            })
            .collect();
        if let Some(entry) = Delivery::from_params(&text) {
            out.push(entry);
        }
    }
    Ok(out)
}

// --------------------------------------------------------------------------
// Cargo metadata, read from the installed game
// --------------------------------------------------------------------------

/// What the game's own `cargo_data` unit says about one cargo.
#[derive(Debug, Clone, Default)]
pub struct CargoInfo {
    pub id: String,
    pub name: String,
    pub groups: Vec<String>,
    pub body_types: Vec<String>,
    pub mass: Option<f64>,
    pub volume: Option<f64>,
    pub adr_class: Option<u32>,
    pub reward_per_km: Option<f64>,
}

/// Pull `cargo_data` units out of textual SII.
pub fn parse_cargo_units(text: &str) -> BTreeMap<String, CargoInfo> {
    let mut out = BTreeMap::new();
    let mut current: Option<CargoInfo> = None;
    for line in text.lines() {
        let line = line.split('#').next().unwrap_or("");
        let line = line.split("//").next().unwrap_or("");
        let trimmed = line.trim();
        if let Some(rest) = trimmed.strip_prefix("cargo_data") {
            let id = rest
                .trim_start()
                .strip_prefix(':')
                .unwrap_or(rest)
                .split_whitespace()
                .next()
                .unwrap_or("");
            current = Some(CargoInfo {
                id: strip_prefix(id, CARGO_PREFIX).to_string(),
                ..Default::default()
            });
            continue;
        }
        let Some(info) = current.as_mut() else {
            continue;
        };
        if trimmed.starts_with('}') {
            let info = current.take().expect("checked above");
            out.insert(info.id.clone(), info);
            continue;
        }
        let Some((key, value)) = trimmed.split_once(':') else {
            continue;
        };
        let key = key.trim().trim_end_matches("[]").trim();
        let value = value.trim().trim_matches('"');
        match key {
            "name" => info.name = value.to_string(),
            "group" => info.groups.push(value.to_string()),
            "body_types" => info.body_types.push(value.to_string()),
            "mass" => info.mass = value.parse().ok(),
            "volume" => info.volume = value.parse().ok(),
            "adr_class" => info.adr_class = value.parse().ok(),
            "unit_reward_per_km" => info.reward_per_km = value.parse().ok(),
            _ => {}
        }
    }
    if let Some(info) = current {
        out.insert(info.id.clone(), info);
    }
    out
}

/// Read every `def/cargo` unit out of the archives in `game_dir`.
///
/// Later archives win, matching how the game mounts them, so DLC definitions
/// override base ones.
pub fn cargo_metadata(game_dir: &Path) -> BTreeMap<String, CargoInfo> {
    let mut out = BTreeMap::new();
    let Ok(dir) = std::fs::read_dir(game_dir) else {
        return out;
    };
    let mut paths: Vec<_> = dir
        .filter_map(|e| e.ok().map(|e| e.path()))
        // Case-insensitive: Windows filesystems do not care, and a mod pack
        // shipping ARCHIVE.SCS should still be read.
        .filter(|p| p.extension().is_some_and(|e| e.eq_ignore_ascii_case("scs")))
        .collect();
    paths.sort();

    for path in paths {
        if std::fs::metadata(&path).map_or(0, |m| m.len()) == 0 {
            continue;
        }
        let Ok(mut archive) = crate::Archive::open(&path) else {
            continue;
        };
        archive.build_tree();
        for e in archive.entries() {
            let Some(name) = &e.name else { continue };
            if e.is_dir || !name.starts_with("def/cargo") {
                continue;
            }
            let Ok(raw) = archive.read(e.key) else {
                continue;
            };
            let decoded = sii::decode(&raw, false).unwrap_or(raw);
            out.extend(parse_cargo_units(&String::from_utf8_lossy(&decoded)));
        }
    }
    out
}

// --------------------------------------------------------------------------
// Reporting
// --------------------------------------------------------------------------

/// Group an already-rendered integer's digits in threes.
fn group_digits(rendered: &str) -> String {
    let (sign, digits) = match rendered.strip_prefix('-') {
        Some(rest) => ("-", rest),
        None => ("", rendered),
    };
    let mut out = String::with_capacity(sign.len() + digits.len() + digits.len() / 3);
    out.push_str(sign);
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(c);
    }
    out
}

/// Group digits in threes, matching what the report has always printed.
fn thousands(n: u64) -> String {
    group_digits(&n.to_string())
}

/// The same, for a value that has to be rounded first.
///
/// Rounding goes through `{:.0}`, which breaks ties to even, rather than
/// `f64::round`, which breaks them away from zero: a total of exactly 81230.5
/// has to print as 81230 the way it always has.
pub fn thousands_f(v: f64) -> String {
    group_digits(&format!("{v:.0}"))
}

/// A readable summary.
pub fn format_report(s: &Analytics) -> String {
    use std::fmt::Write;
    let mut out = String::new();
    let rule = "=".repeat(64);
    let _ = writeln!(out, "{rule}\ndelivery log\n{rule}");
    let _ = writeln!(
        out,
        "  deliveries        : {}",
        thousands(s.delivery_count as u64)
    );
    let _ = writeln!(
        out,
        "  total distance    : {} km",
        thousands(s.total_distance_km)
    );
    let _ = writeln!(
        out,
        "  total revenue     : {}",
        thousands_f(s.total_revenue)
    );
    if s.delivery_count > 0 {
        let _ = writeln!(
            out,
            "  average distance  : {} km",
            thousands_f(s.average_distance_km)
        );
        let _ = writeln!(out, "  revenue per km    : {:.2}", s.revenue_per_km);
    }
    let _ = writeln!(
        out,
        "  distinct cargos   : {}",
        thousands(s.unique_cargos.len() as u64)
    );
    let _ = writeln!(
        out,
        "  distinct companies: {}",
        thousands(s.unique_companies.len() as u64)
    );

    let mut table = |title: &str, pairs: Vec<(String, u64)>| {
        if pairs.is_empty() {
            return;
        }
        let _ = writeln!(out, "\n  {title}");
        for (k, v) in pairs {
            let _ = writeln!(out, "    {k:28} {}", thousands(v));
        }
    };
    table(
        "job types",
        s.job_type_breakdown
            .iter()
            .map(|(k, v)| (k.clone(), *v as u64))
            .collect(),
    );
    let mut brands: Vec<(String, u64)> = s
        .brand_distance_km
        .iter()
        .map(|(k, v)| (k.clone(), *v))
        .collect();
    brands.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    table("distance by brand (km)", brands);
    table(
        "most hauled cargo",
        s.top_cargos
            .iter()
            .map(|(k, v)| (k.clone(), *v as u64))
            .collect(),
    );
    table(
        "busiest companies",
        s.top_companies
            .iter()
            .map(|(k, v)| (k.clone(), *v as u64))
            .collect(),
    );

    if let (Some(_hits), Some(available)) = (s.cargo_metadata_hits, s.cargo_available) {
        let mut bodies: Vec<(String, u64)> = s
            .trailer_body_types
            .iter()
            .map(|(k, v)| (k.clone(), *v as u64))
            .collect();
        bodies.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
        table("trailer body types", bodies);
        let mut groups: Vec<(String, u64)> = s
            .cargo_groups
            .iter()
            .map(|(k, v)| (k.clone(), *v as u64))
            .collect();
        groups.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
        table("cargo groups", groups);
        table(
            "ADR classes",
            s.adr_classes
                .iter()
                .filter(|(k, _)| **k != 0)
                .map(|(k, v)| (k.to_string(), *v as u64))
                .collect(),
        );
        let hauled = s.unique_cargos.len();
        let pct = if available > 0 {
            100.0 * hauled as f64 / available as f64
        } else {
            0.0
        };
        let _ = writeln!(
            out,
            "\n  cargo coverage    : {hauled} of {available} defined in this \
             installation ({pct:.1}%)"
        );
    }
    out
}

/// Machine-readable output, written by hand to keep the dependency list at
/// three crates.
pub fn to_json(s: &Analytics) -> String {
    use std::fmt::Write;
    fn esc(s: &str) -> String {
        let mut out = String::with_capacity(s.len() + 2);
        for c in s.chars() {
            match c {
                '"' => out.push_str("\\\""),
                '\\' => out.push_str("\\\\"),
                '\n' => out.push_str("\\n"),
                '\r' => out.push_str("\\r"),
                '\t' => out.push_str("\\t"),
                c if (c as u32) < 0x20 => {
                    let _ = write!(out, "\\u{:04x}", c as u32);
                }
                c => out.push(c),
            }
        }
        out
    }
    fn list(items: impl Iterator<Item = String>) -> String {
        format!("[{}]", items.collect::<Vec<_>>().join(", "))
    }

    let mut j = String::from("{\n");
    let _ = writeln!(j, " \"delivery_count\": {},", s.delivery_count);
    let _ = writeln!(j, " \"total_distance_km\": {},", s.total_distance_km);
    let _ = writeln!(j, " \"total_revenue\": {},", s.total_revenue);
    let _ = writeln!(j, " \"revenue_per_km\": {},", s.revenue_per_km);
    let _ = writeln!(j, " \"average_distance_km\": {},", s.average_distance_km);
    let _ = writeln!(
        j,
        " \"unique_cargos\": {},",
        list(s.unique_cargos.iter().map(|c| format!("\"{}\"", esc(c))))
    );
    let _ = writeln!(
        j,
        " \"unique_companies\": {},",
        list(s.unique_companies.iter().map(|c| format!("\"{}\"", esc(c))))
    );
    let obj = |m: &BTreeMap<String, usize>| {
        format!(
            "{{{}}}",
            m.iter()
                .map(|(k, v)| format!("\"{}\": {v}", esc(k)))
                .collect::<Vec<_>>()
                .join(", ")
        )
    };
    let _ = writeln!(
        j,
        " \"job_type_breakdown\": {},",
        obj(&s.job_type_breakdown)
    );
    let _ = writeln!(
        j,
        " \"brand_distance_km\": {{{}}},",
        s.brand_distance_km
            .iter()
            .map(|(k, v)| format!("\"{}\": {v}", esc(k)))
            .collect::<Vec<_>>()
            .join(", ")
    );
    let pairs =
        |v: &Vec<(String, usize)>| list(v.iter().map(|(k, c)| format!("[\"{}\", {c}]", esc(k))));
    let _ = writeln!(j, " \"top_cargos\": {},", pairs(&s.top_cargos));
    let _ = write!(j, " \"top_companies\": {}", pairs(&s.top_companies));
    if let (Some(hits), Some(available)) = (s.cargo_metadata_hits, s.cargo_available) {
        let _ = write!(j, ",\n \"cargo_metadata_hits\": {hits}");
        let _ = write!(
            j,
            ",\n \"trailer_body_types\": {}",
            obj(&s.trailer_body_types)
        );
        let _ = write!(j, ",\n \"cargo_groups\": {}", obj(&s.cargo_groups));
        let _ = write!(
            j,
            ",\n \"adr_classes\": {{{}}}",
            s.adr_classes
                .iter()
                .map(|(k, v)| format!("\"{k}\": {v}"))
                .collect::<Vec<_>>()
                .join(", ")
        );
        let _ = write!(
            j,
            ",\n \"cargo_coverage\": {{\"hauled\": {}, \"available\": {available}}}",
            s.unique_cargos.len()
        );
    }
    j.push_str("\n}");
    j
}

#[cfg(test)]
mod tests {
    use super::*;

    const CARGO_TEXT: &str = r#"SiiNunit
{
cargo_data: cargo.acid
{
	name: "@@cn_acid@@"
	fragility: 0.6
	adr_class: 8
	group[]: liquid
	volume: 0.3
	mass: 200
	unit_reward_per_km: 0.33
	body_types[]: chemtank
}
cargo_data: cargo.gravel
{
	name: "@@cn_gravel@@"
	group[]: bulk
	mass: 22000
	body_types[]: tipper
	body_types[]: dumper
}
}
"#;

    #[test]
    fn parses_cargo_definitions() {
        let m = parse_cargo_units(CARGO_TEXT);
        assert_eq!(m.keys().collect::<Vec<_>>(), vec!["acid", "gravel"]);
        assert_eq!(m["acid"].adr_class, Some(8));
        assert_eq!(m["acid"].groups, vec!["liquid"]);
        assert_eq!(m["acid"].name, "@@cn_acid@@");
        assert_eq!(m["acid"].reward_per_km, Some(0.33));
        assert_eq!(m["gravel"].mass, Some(22000.0));
        assert_eq!(m["gravel"].body_types, vec!["tipper", "dumper"]);
    }

    fn params(
        source: &str,
        dest: &str,
        cargo: &str,
        revenue: &str,
        distance: &str,
        truck: &str,
        job: &str,
    ) -> Vec<String> {
        let mut p = vec![String::new(); MIN_PARAMS + 2];
        p[P_SOURCE_COMPANY] = source.into();
        p[P_DESTINATION_COMPANY] = dest.into();
        p[P_CARGO] = cargo.into();
        p[P_REVENUE] = revenue.into();
        p[P_DISTANCE] = distance.into();
        p[P_TRUCK] = truck.into();
        p[P_JOB_TYPE] = job.into();
        p
    }

    fn sample() -> Save {
        Save {
            deliveries: vec![
                Delivery::from_params(&params(
                    "company.volatile.lkwlog.amsterdam",
                    "company.volatile.stokes.berlin",
                    "cargo.gravel",
                    "16930.0",
                    "362",
                    "vehicle.mercedes.actros",
                    "quick",
                ))
                .unwrap(),
                Delivery::from_params(&params(
                    "company.volatile.stokes.berlin",
                    "company.volatile.tradeaux.paris",
                    "cargo.acid",
                    "24100.5",
                    "640",
                    "vehicle.scania.r",
                    "cargo",
                ))
                .unwrap(),
                Delivery::from_params(&params(
                    "company.volatile.lkwlog.amsterdam",
                    "company.volatile.tradeaux.paris",
                    "cargo.gravel",
                    "9000.0",
                    "120",
                    "vehicle.scania.s",
                    "quick",
                ))
                .unwrap(),
            ],
        }
    }

    #[test]
    fn reads_the_documented_param_slots() {
        let d = &sample().deliveries[0];
        assert_eq!(d.source_id(), "lkwlog");
        assert_eq!(d.destination_id(), "stokes");
        assert_eq!(d.cargo_id(), "gravel");
        assert_eq!(d.distance_km, 362);
        assert_eq!(d.revenue, 16930.0);
        assert_eq!(d.brand(), "mercedes");
        assert_eq!(d.job_type, "quick");
    }

    #[test]
    fn drops_malformed_entries() {
        assert!(Delivery::from_params(&["only".into(), "three".into()]).is_none());
        let mut bad = params("a", "b", "cargo.x", "1.0", "not-a-number", "vehicle.v", "j");
        assert!(Delivery::from_params(&bad).is_none());
        bad[P_DISTANCE] = "10".into();
        assert!(Delivery::from_params(&bad).is_some());
    }

    #[test]
    fn aggregates_the_log() {
        let s = sample().analytics(None);
        assert_eq!(s.delivery_count, 3);
        assert_eq!(s.total_distance_km, 1122);
        assert_eq!(s.total_revenue, 50030.5);
        assert_eq!(s.unique_cargos, vec!["acid", "gravel"]);
        assert_eq!(s.unique_companies, vec!["lkwlog", "stokes", "tradeaux"]);
        assert_eq!(s.job_type_breakdown["quick"], 2);
        assert_eq!(s.brand_distance_km["scania"], 760);
        assert_eq!(s.brand_distance_km["mercedes"], 362);
        assert_eq!(s.top_cargos[0], ("gravel".to_string(), 2));
        assert!(s.cargo_metadata_hits.is_none());
    }

    #[test]
    fn aggregates_with_cargo_metadata() {
        let meta = parse_cargo_units(CARGO_TEXT);
        let s = sample().analytics(Some(&meta));
        assert_eq!(s.cargo_metadata_hits, Some(3));
        assert_eq!(s.trailer_body_types["dumper"], 2);
        assert_eq!(s.trailer_body_types["tipper"], 2);
        assert_eq!(s.trailer_body_types["chemtank"], 1);
        assert_eq!(s.cargo_groups["bulk"], 2);
        assert_eq!(s.adr_classes[&8], 1);
        assert_eq!(s.adr_classes[&0], 2);
        assert_eq!(s.cargo_available, Some(2));

        let report = format_report(&s);
        assert!(report.contains("deliveries        : 3"));
        assert_eq!(thousands(0), "0");
        assert_eq!(thousands(999), "999");
        assert_eq!(thousands(1_000), "1,000");
        assert_eq!(thousands(1_234_567), "1,234,567");
        // Ties break to even, as the Python report has always done.
        assert_eq!(thousands_f(81_230.5), "81,230");
        assert_eq!(thousands_f(650.5), "650");
        assert_eq!(thousands_f(651.5), "652");
        assert_eq!(thousands_f(-1_500.0), "-1,500");
        assert!(report.contains("cargo coverage"));
        let json = to_json(&s);
        assert!(json.contains("\"total_distance_km\": 1122"));
        assert!(json.contains("\"cargo_metadata_hits\": 3"));
    }

    #[test]
    fn rejects_files_that_are_not_saves() {
        assert!(matches!(
            load(b"SiiNunit\n{\n}\n"),
            Err(Error::NotBinary(_))
        ));
    }

    #[test]
    fn empty_log_reports_zero() {
        let s = Save { deliveries: vec![] }.analytics(None);
        assert_eq!(s.delivery_count, 0);
        assert_eq!(s.revenue_per_km, 0.0);
        assert!(format_report(&s).contains("deliveries        : 0"));
    }
}
