//! Integration tests against a real game installation.
//!
//! These need archives to read, so they look for a game directory and skip
//! themselves when there is none — a checkout on a machine without the game
//! still gets a green `cargo test`, it just does not get these.
//!
//! Point them at an install with `SCS_GAME_DIR`, or run from inside one:
//! the parent of this crate is tried first, since the tool usually lives in
//! the game folder.
//!
//! What they cover that the unit tests cannot: the HashFS index against bytes
//! SCS actually wrote, CityHash64 name recovery at scale, GDeflate on real
//! texture payloads, and the tobj → DDS geometry.

use std::path::{Path, PathBuf};

use scs_tool::{hashfs2, sii, tobj, Archive};

/// The game directory, if one can be found.
fn game_dir() -> Option<PathBuf> {
    if let Ok(dir) = std::env::var("SCS_GAME_DIR") {
        let path = PathBuf::from(dir);
        if path.is_dir() {
            return Some(path);
        }
    }
    // The crate usually sits inside the game folder.
    let here = Path::new(env!("CARGO_MANIFEST_DIR"));
    for candidate in [here.parent(), Some(here)].into_iter().flatten() {
        if candidate.join("base.scs").is_file() || candidate.join("core.scs").is_file() {
            return Some(candidate.to_path_buf());
        }
    }
    None
}

fn archive(name: &str) -> Option<PathBuf> {
    let path = game_dir()?.join(name);
    path.is_file()
        .then_some(path)
        .filter(|p| std::fs::metadata(p).map(|m| m.len()).unwrap_or(0) > 0)
}

macro_rules! require {
    ($opt:expr, $why:literal) => {
        match $opt {
            Some(v) => v,
            None => {
                eprintln!("skipped: {}", $why);
                return;
            }
        }
    };
}

#[test]
fn reads_every_archive_in_the_installation() {
    let dir = require!(game_dir(), "no game directory found");
    let archives = scs_tool::corpus::archives(&dir);
    assert!(
        !archives.is_empty(),
        "no .scs archives in {}",
        dir.display()
    );

    // The multi-gigabyte base archives take minutes to walk in full, so index
    // every archive but only read payloads from the small ones.
    let mut total_entries = 0usize;
    let mut read_entries = 0usize;
    let mut failures = Vec::new();

    for path in &archives {
        let name = path.file_name().unwrap_or_default().to_string_lossy();
        let mut a = match Archive::open(path) {
            Ok(a) => a,
            Err(e) => {
                failures.push(format!("{name}: open failed: {e}"));
                continue;
            }
        };
        let tree = a.build_tree();
        let entries = a.entries();
        total_entries += entries.len();
        assert!(
            tree.files.len() + tree.unresolved + tree.dirs.len() >= entries.len(),
            "{name}: tree accounts for fewer entries than the index holds"
        );

        let big = std::fs::metadata(path).map(|m| m.len()).unwrap_or(0) > 400 * 1024 * 1024;
        if big {
            continue;
        }
        for e in entries {
            match a.read(e.key) {
                Ok(data) => {
                    read_entries += 1;
                    // A 24-bit size field wraps past 16 MiB, so compare modulo.
                    if e.size != 0 && (data.len() as u32 & 0xFF_FFFF) != (e.size & 0xFF_FFFF) {
                        failures.push(format!(
                            "{name}: {:?} is {} bytes, index says {}",
                            e.name,
                            data.len(),
                            e.size
                        ));
                    }
                }
                Err(err) => failures.push(format!("{name}: {:?}: {err}", e.name)),
            }
            if failures.len() > 20 {
                break;
            }
        }
    }

    eprintln!(
        "{} archives indexed, {total_entries} entries, {read_entries} payloads read",
        archives.len()
    );
    assert!(
        failures.is_empty(),
        "failures:\n  {}",
        failures.join("\n  ")
    );
    assert!(read_entries > 1000, "expected to read a meaningful sample");
}

#[test]
fn recovers_names_through_cityhash() {
    let path = require!(archive("def.scs"), "def.scs not available");
    let mut a = Archive::open(&path).expect("def.scs should open");
    let tree = a.build_tree();
    assert!(
        tree.files.len() > 50_000,
        "def.scs should hold tens of thousands of files, got {}",
        tree.files.len()
    );
    // Name recovery is a hash lookup, so a resolved name must hash back to its
    // own entry -- that is what makes the whole tree walk trustworthy.
    for name in tree.files.iter().take(500) {
        let hash = scs_tool::cityhash::cityhash64(name.as_bytes());
        match &a {
            Archive::V2(v2) => assert!(
                v2.entries.contains_key(&hash),
                "resolved name {name:?} does not hash to an entry"
            ),
            _ => unreachable!("def.scs is HashFS v2"),
        }
    }
    let orphan_ratio = tree.unresolved as f64 / a.entries().len() as f64;
    assert!(
        orphan_ratio < 0.01,
        "too many unresolved entries: {:.2}%",
        orphan_ratio * 100.0
    );
}

#[test]
fn decodes_the_3nk_config() {
    let path = require!(archive("base_cfg.scs"), "base_cfg.scs not available");
    let mut a = Archive::open(&path).expect("base_cfg.scs should open");
    a.build_tree();
    let entries = a.entries();
    let key = entries
        .iter()
        .find(|e| !e.is_dir)
        .map(|e| e.key)
        .expect("base_cfg holds one entry");
    let raw = a.read(key).expect("payload should read");
    assert_eq!(
        sii::detect(&raw),
        sii::Format::Nk3,
        "base_cfg is 3nK-encoded"
    );
    let text = sii::decode(&raw, false).expect("3nK should decode");
    assert!(
        text.starts_with(b"SiiNunit"),
        "decoded to {:?}",
        String::from_utf8_lossy(&text[..text.len().min(32)])
    );
}

#[test]
fn reconstructs_real_textures() {
    // dlc_lines is mostly GDeflate textures, which is what this is here for.
    let path = require!(
        archive("dlc_lines.scs").or_else(|| archive("dlc_bobcat.scs")),
        "no texture-heavy DLC archive available"
    );
    let mut a = Archive::open(&path).expect("archive should open");
    a.build_tree();

    let mut decoded = 0usize;
    let mut gdeflate = 0usize;
    for e in a.entries() {
        if !e.is_tobj || e.name.is_none() {
            continue;
        }
        if e.compression == hashfs2::COMPRESSION_GDEFLATE {
            gdeflate += 1;
        }
        let Some(img) = a.image_header(e.key) else {
            continue;
        };
        let data = a.read(e.key).expect("texture payload should read");
        let Some(mut meta) = tobj::parse_image_meta(&img) else {
            continue;
        };
        if data.is_empty() || !tobj::detect_format(&mut meta, data.len()) {
            continue;
        }
        // The footprint has to account for the payload exactly, or un-padding
        // would silently produce a wrong image.
        assert_eq!(
            tobj::footprint(
                meta.width,
                meta.height,
                meta.mips,
                meta.faces,
                meta.block,
                meta.bpp
            ),
            data.len(),
            "footprint disagrees with the payload for {:?}",
            e.name
        );
        let dds = tobj::write_dds(&meta, &tobj::untile(&data, &meta));
        assert_eq!(&dds[..4], b"DDS ");
        assert!(
            dds.len() > 148,
            "DDS should carry texels as well as a header"
        );
        decoded += 1;
        if decoded >= 200 {
            break;
        }
    }
    eprintln!("{decoded} textures reconstructed ({gdeflate} GDeflate entries seen)");
    assert!(decoded > 0, "expected at least one reconstructable texture");
}

#[test]
fn round_trips_a_created_archive() {
    let dir = require!(game_dir(), "no game directory found");
    let tmp = std::env::temp_dir().join("scs_tool_roundtrip_test");
    let _ = std::fs::remove_dir_all(&tmp);
    let src = tmp.join("src");
    std::fs::create_dir_all(src.join("def")).expect("temp dirs");

    // Pack real definition files, so the round trip runs on real content.
    let path = require!(archive("core.scs"), "core.scs not available");
    let mut a = Archive::open(&path).expect("core.scs should open");
    a.build_tree();
    let mut packed: Vec<(String, Vec<u8>)> = Vec::new();
    for e in a.entries().into_iter().filter(|e| !e.is_dir) {
        let Some(name) = e.name.clone() else { continue };
        let Ok(data) = a.read(e.key) else { continue };
        let dest = src.join(name.replace('/', std::path::MAIN_SEPARATOR_STR));
        if let Some(parent) = dest.parent() {
            std::fs::create_dir_all(parent).expect("temp dirs");
        }
        std::fs::write(&dest, &data).expect("temp write");
        packed.push((name, data));
        if packed.len() >= 20 {
            break;
        }
    }
    assert!(!packed.is_empty(), "core.scs should yield some files");

    let out = tmp.join("out.scs");
    scs_tool::writer::create(&out, &src, true).expect("create should succeed");

    let mut back = Archive::open(&out).expect("the archive we just wrote should open");
    let tree = back.build_tree();
    assert_eq!(
        tree.unresolved, 0,
        "every entry should be reachable by name"
    );
    for (name, data) in &packed {
        assert_eq!(
            &back.read_path(name).expect("packed file should read back"),
            data,
            "{name} did not survive the round trip"
        );
    }
    let _ = std::fs::remove_dir_all(&tmp);
    let _ = std::fs::remove_dir_all(dir.join("nonexistent"));
}

/// The profile directory, if one can be found.
///
/// Save games are the only place `ScsC` and `BSII` actually occur — a retail
/// installation contains neither — so without this the encryption and binary
/// parsing paths are exercised only by synthetic data.
fn profile_dir() -> Option<PathBuf> {
    if let Ok(dir) = std::env::var("SCS_PROFILE_DIR") {
        let path = PathBuf::from(dir);
        if path.is_dir() {
            return Some(path);
        }
    }
    let docs = std::env::var("USERPROFILE")
        .map(PathBuf::from)
        .map(|p| p.join("Documents").join("Euro Truck Simulator 2"))
        .ok()?;
    docs.is_dir().then_some(docs)
}

/// Every `.sii` under the profile directory, saves included.
fn profile_sii_files() -> Vec<PathBuf> {
    let Some(root) = profile_dir() else {
        return Vec::new();
    };
    let mut out = Vec::new();
    let mut stack = vec![root];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                stack.push(path);
            } else if path.extension().is_some_and(|e| e == "sii") {
                out.push(path);
            }
        }
    }
    out.sort();
    out
}

#[test]
fn decodes_every_save_file() {
    let files = profile_sii_files();
    if files.is_empty() {
        eprintln!("skipped: no ETS2 profile directory found");
        return;
    }

    let mut by_format = std::collections::BTreeMap::new();
    let mut failures = Vec::new();
    let (mut raw_bytes, mut text_bytes) = (0usize, 0usize);

    for path in &files {
        let Ok(raw) = std::fs::read(path) else {
            continue;
        };
        let format = sii::detect(&raw);
        *by_format.entry(format.to_string()).or_insert(0usize) += 1;
        match sii::decode(&raw, false) {
            Ok(text) => {
                if !text.starts_with(b"SiiNunit") {
                    failures.push(format!(
                        "{}: decoded to {:?}",
                        path.display(),
                        String::from_utf8_lossy(&text[..text.len().min(16)])
                    ));
                }
                raw_bytes += raw.len();
                text_bytes += text.len();
            }
            Err(e) => failures.push(format!("{}: {e}", path.display())),
        }
    }

    eprintln!(
        "{} profile files decoded ({raw_bytes} -> {text_bytes} bytes): {by_format:?}",
        files.len()
    );
    assert!(
        failures.is_empty(),
        "failures:\n  {}",
        failures.join("\n  ")
    );
    assert!(
        by_format.contains_key("scsc"),
        "expected encrypted saves in the profile, saw {by_format:?}"
    );
}

#[test]
fn reads_the_delivery_log_from_a_real_save() {
    let saves: Vec<PathBuf> = profile_sii_files()
        .into_iter()
        .filter(|p| p.file_name().is_some_and(|n| n == "game.sii"))
        .collect();
    if saves.is_empty() {
        eprintln!("skipped: no save games found");
        return;
    }

    let mut with_log = 0usize;
    let mut deliveries = 0usize;
    for path in &saves {
        let Ok(raw) = std::fs::read(path) else {
            continue;
        };
        let save = match scs_tool::ets2::load(&raw) {
            Ok(s) => s,
            // Not every autosave has finished a job yet.
            Err(scs_tool::ets2::Error::NoDeliveryLog) => continue,
            Err(e) => panic!("{}: {e}", path.display()),
        };
        with_log += 1;
        deliveries += save.deliveries.len();

        // The params slots are community reverse engineering, so assert that
        // what comes out of them is self-consistent rather than just present:
        // a delivery has a cargo, a truck, and a revenue that scales with
        // distance the way a paid job must.
        for d in &save.deliveries {
            assert!(!d.cargo_id().is_empty(), "cargo in {}", path.display());
            assert!(!d.brand().is_empty(), "truck brand in {}", path.display());
            assert!(d.revenue > 0.0, "revenue in {}", path.display());
            assert!(
                d.distance_km < 20_000,
                "{} km is not a plausible delivery in {}",
                d.distance_km,
                path.display()
            );
            if d.distance_km > 50 {
                let per_km = d.revenue / d.distance_km as f64;
                assert!(
                    (1.0..500.0).contains(&per_km),
                    "{per_km:.1} per km is out of range in {} -- the revenue and \
                     distance slots may be wrong",
                    path.display()
                );
            }
        }
    }
    eprintln!("{with_log} saves carried a delivery log, {deliveries} deliveries total");
    assert!(with_log > 0, "no save held a readable delivery log");
}
