//! Bulk operations over a whole game installation.
//!
//! Two jobs that operate on every archive at once rather than one at a time:
//! pulling every SII unit file out into a single merged tree, and analysing
//! that tree's structure.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use crate::sii;

/// Archives in `dir`, sorted, skipping empty ones.
pub fn archives(dir: &Path) -> Vec<PathBuf> {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut out: Vec<PathBuf> = entries
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| {
            p.extension().is_some_and(|e| e.eq_ignore_ascii_case("scs"))
                && std::fs::metadata(p).map(|m| m.len()).unwrap_or(0) > 0
        })
        .collect();
    out.sort();
    out
}

/// What [`extract_sii`] did.
#[derive(Debug, Default)]
pub struct ExtractSummary {
    pub named: usize,
    pub orphans: usize,
    pub bytes: u64,
    pub unique_paths: usize,
    /// Source encoding -> how many were decoded to text.
    pub decoded: BTreeMap<String, usize>,
    /// Source encoding -> how many could not be decoded.
    pub failed: BTreeMap<String, usize>,
}

/// Pull every `.sii` (and optionally `.sui`) out of every archive in
/// `game_dir` into one merged tree, decoding encoded ones to text.
///
/// Later archives overwrite earlier ones, loosely matching the game's mount
/// order. Entries listed in no directory are written under
/// `_orphans/<archive>/<hash>.sii` when `include_orphans` is set.
pub fn extract_sii(
    game_dir: &Path,
    out_dir: &Path,
    want_sui: bool,
    include_orphans: bool,
    mut progress: impl FnMut(&str, usize, usize),
) -> ExtractSummary {
    let mut summary = ExtractSummary::default();
    let mut seen: BTreeMap<String, String> = BTreeMap::new();

    for path in archives(game_dir) {
        let aname = path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("?")
            .to_string();
        let Ok(mut archive) = crate::Archive::open(&path) else {
            continue;
        };
        archive.build_tree();
        let (mut n_named, mut n_orphan) = (0usize, 0usize);

        for e in archive.entries() {
            if e.is_dir {
                continue;
            }
            let named = e.name.is_some();
            if let Some(name) = &e.name {
                let lower = name.to_ascii_lowercase();
                let wanted = lower.ends_with(".sii") || (want_sui && lower.ends_with(".sui"));
                if !wanted {
                    continue;
                }
            }
            let Ok(raw) = archive.read(e.key) else {
                continue;
            };
            if !named && !(include_orphans && sii::is_sii(&raw)) {
                continue;
            }

            let format = sii::detect(&raw);
            let data = if matches!(format, sii::Format::Text | sii::Format::Unknown) {
                raw
            } else {
                match sii::decode(&raw, false) {
                    Ok(d) => {
                        *summary.decoded.entry(format.to_string()).or_insert(0) += 1;
                        d
                    }
                    Err(_) => {
                        *summary.failed.entry(format.to_string()).or_insert(0) += 1;
                        raw
                    }
                }
            };

            let rel = match &e.name {
                Some(name) => {
                    seen.insert(name.clone(), aname.clone());
                    n_named += 1;
                    name.clone()
                }
                None => {
                    n_orphan += 1;
                    let hash = match e.key {
                        crate::archive::Key::Hash(h) => h,
                        crate::archive::Key::Index(i) => i as u64,
                    };
                    let stem = path
                        .file_stem()
                        .and_then(|s| s.to_str())
                        .unwrap_or("archive");
                    format!("_orphans/{stem}/{hash:016x}.sii")
                }
            };

            let dest = out_dir.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR));
            if let Some(parent) = dest.parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            if std::fs::write(&dest, &data).is_ok() {
                summary.bytes += data.len() as u64;
            }
        }

        summary.named += n_named;
        summary.orphans += n_orphan;
        progress(&aname, n_named, n_orphan);
    }

    summary.unique_paths = seen.len();
    summary
}

// --------------------------------------------------------------------------
// Structural analysis
// --------------------------------------------------------------------------

/// Everything observed about one unit class across the corpus.
#[derive(Debug, Default, Clone)]
pub struct ClassStats {
    pub count: usize,
    /// Attribute name -> how often it appeared, and whether it was an array.
    pub attrs: BTreeMap<String, AttrStats>,
}

#[derive(Debug, Default, Clone)]
pub struct AttrStats {
    pub count: usize,
    pub array: bool,
    /// Inferred value type -> how often.
    pub types: BTreeMap<String, usize>,
    pub examples: Vec<String>,
}

#[derive(Debug, Default)]
pub struct Analysis {
    pub files: usize,
    pub units: usize,
    pub attrs: usize,
    pub includes: usize,
    pub parse_errors: usize,
    pub classes: BTreeMap<String, ClassStats>,
    /// Source encoding -> how many files were decoded while reading.
    pub decoded: BTreeMap<String, usize>,
    pub value_types: BTreeMap<String, usize>,
}

/// Infer the SII value type of a raw token.
pub fn value_type(v: &str) -> &'static str {
    if v.is_empty() {
        return "empty";
    }
    if v.starts_with('"') {
        return "string";
    }
    if v == "true" || v == "false" {
        return "bool";
    }
    if v == "nil" || v == "null" {
        return "nil";
    }
    if v.starts_with('&') && v.len() > 1 && v[1..].chars().all(|c| c.is_ascii_hexdigit()) {
        return "float_hex";
    }
    if v.starts_with('(') {
        return "tuple";
    }
    let body = v.strip_prefix(['-', '+']).unwrap_or(v);
    if body.starts_with("0x") && body.len() > 2 && body[2..].chars().all(|c| c.is_ascii_hexdigit())
    {
        return "int_hex";
    }
    if !body.is_empty() && body.chars().all(|c| c.is_ascii_digit()) {
        return "int";
    }
    if body.parse::<f64>().is_ok() {
        return "float";
    }
    if v.contains('.') {
        return "reference";
    }
    "token"
}

/// Strip `#` and `//` comments, respecting quoted strings.
fn strip_comment(line: &str) -> &str {
    let bytes = line.as_bytes();
    let mut quoted = false;
    let mut i = 0;
    while i < bytes.len() {
        let c = bytes[i];
        if c == b'"' && (i == 0 || bytes[i - 1] != b'\\') {
            quoted = !quoted;
        } else if !quoted {
            if c == b'#' {
                return &line[..i];
            }
            if c == b'/' && i + 1 < bytes.len() && bytes[i + 1] == b'/' {
                return &line[..i];
            }
        }
        i += 1;
    }
    line
}

fn is_ident(s: &str) -> bool {
    !s.is_empty()
        && s.chars()
            .next()
            .is_some_and(|c| c.is_ascii_alphabetic() || c == '_')
        && s.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
}

/// Walk a corpus of textual SII and describe its structure.
pub fn analyse(corpus: &Path) -> Analysis {
    let mut out = Analysis::default();
    let mut stack = vec![corpus.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                stack.push(path);
                continue;
            }
            let lower = path
                .extension()
                .and_then(|e| e.to_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            if lower != "sii" && lower != "sui" {
                continue;
            }
            out.files += 1;
            let Ok(raw) = std::fs::read(&path) else {
                out.parse_errors += 1;
                continue;
            };
            // A corpus straight out of the archives may still hold encoded
            // units; parsing those as text would silently produce nonsense.
            let format = sii::detect(&raw);
            let text = if matches!(format, sii::Format::Text | sii::Format::Unknown) {
                raw
            } else {
                match sii::decode(&raw, false) {
                    Ok(d) => {
                        *out.decoded.entry(format.to_string()).or_insert(0) += 1;
                        d
                    }
                    Err(_) => {
                        out.parse_errors += 1;
                        continue;
                    }
                }
            };
            analyse_text(&String::from_utf8_lossy(&text), &mut out);
        }
    }
    out
}

fn analyse_text(text: &str, out: &mut Analysis) {
    // Merge a lone "{" onto the previous line so unit headers are one line.
    let mut cleaned: Vec<String> = Vec::new();
    for line in text.lines() {
        let l = strip_comment(line).trim();
        if l.is_empty() {
            continue;
        }
        if l == "{" {
            if let Some(last) = cleaned.last_mut() {
                last.push_str(" {");
                continue;
            }
        }
        cleaned.push(l.to_string());
    }

    let mut current: Option<String> = None;
    for l in &cleaned {
        if l == "SiiNunit" || l == "SiiNunit {" {
            continue;
        }
        if l.starts_with('}') {
            current = None;
            continue;
        }
        if l.starts_with("@include") {
            out.includes += 1;
            continue;
        }
        // A unit header is `class : name {`.
        if let Some(head) = l.strip_suffix('{') {
            if let Some((cls, _)) = head.split_once(':') {
                let cls = cls.trim();
                if is_ident(cls) && cls != "SiiNunit" {
                    out.classes.entry(cls.to_string()).or_default().count += 1;
                    out.units += 1;
                    current = Some(cls.to_string());
                    continue;
                }
            }
        }
        let Some((name, value)) = l.split_once(':') else {
            continue;
        };
        let name = name.trim();
        let (name, array) = match name.strip_suffix(']') {
            Some(rest) => match rest.rfind('[') {
                Some(i) => (&rest[..i], true),
                None => (name, false),
            },
            None => (name, false),
        };
        if !is_ident(name) {
            continue;
        }
        // Attributes outside any unit come from headerless .sui fragments.
        let cls = current.clone().unwrap_or_else(|| "(fragment)".to_string());
        if current.is_none() {
            current = Some(cls.clone());
        }
        let value = value.trim();
        let stats = out.classes.entry(cls).or_default();
        let attr = stats.attrs.entry(name.to_string()).or_default();
        attr.count += 1;
        attr.array |= array;
        let ty = value_type(value);
        *attr.types.entry(ty.to_string()).or_insert(0) += 1;
        *out.value_types.entry(ty.to_string()).or_insert(0) += 1;
        out.attrs += 1;
        if attr.examples.len() < 4 && !attr.examples.iter().any(|e| e == value) {
            attr.examples.push(if value.len() <= 60 {
                value.to_string()
            } else {
                format!("{}...", &value[..57])
            });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classifies_value_types() {
        assert_eq!(value_type("\"text\""), "string");
        assert_eq!(value_type("true"), "bool");
        assert_eq!(value_type("nil"), "nil");
        assert_eq!(value_type("&3f000000"), "float_hex");
        assert_eq!(value_type("(1, 2, 3)"), "tuple");
        assert_eq!(value_type("0xff"), "int_hex");
        assert_eq!(value_type("-42"), "int");
        assert_eq!(value_type("1.5"), "float");
        assert_eq!(value_type("city.berlin"), "reference");
        assert_eq!(value_type("bare_token"), "token");
        assert_eq!(value_type(""), "empty");
    }

    #[test]
    fn strips_comments_but_not_inside_strings() {
        assert_eq!(strip_comment("a: 1 # note").trim(), "a: 1");
        assert_eq!(strip_comment("a: 1 // note").trim(), "a: 1");
        assert_eq!(strip_comment(r#"a: "x#y""#).trim(), r#"a: "x#y""#);
        assert_eq!(strip_comment("plain").trim(), "plain");
    }

    #[test]
    fn analyses_a_small_corpus() {
        let mut a = Analysis::default();
        analyse_text(
            "SiiNunit\n{\ncity_data : city.berlin {\n  name: \"Berlin\"\n  \
             population: 3500000\n  offsets[]: 1.5\n  offsets[]: 2.5\n}\n\
             city_data : city.hamburg {\n  name: \"Hamburg\"\n}\n}\n",
            &mut a,
        );
        assert_eq!(a.units, 2);
        assert_eq!(a.attrs, 5);
        assert_eq!(a.classes["city_data"].count, 2);
        let attrs = &a.classes["city_data"].attrs;
        assert_eq!(attrs["name"].count, 2);
        assert_eq!(attrs["name"].types["string"], 2);
        assert_eq!(attrs["population"].types["int"], 1);
        assert!(attrs["offsets"].array);
        assert_eq!(attrs["offsets"].count, 2);
    }

    #[test]
    fn counts_includes_and_brace_on_its_own_line() {
        let mut a = Analysis::default();
        analyse_text(
            "SiiNunit\n{\n@include \"other.sui\"\ncountry_data : country.de\n{\n  \
             name: \"Germany\"\n}\n}\n",
            &mut a,
        );
        assert_eq!(a.includes, 1);
        assert_eq!(a.units, 1);
        assert_eq!(a.classes["country_data"].attrs["name"].count, 1);
    }

    #[test]
    fn buckets_headerless_fragments() {
        let mut a = Analysis::default();
        analyse_text("mass: 200\nvolume: 0.3\n", &mut a);
        assert_eq!(a.units, 0);
        assert_eq!(a.classes["(fragment)"].attrs.len(), 2);
    }
}
