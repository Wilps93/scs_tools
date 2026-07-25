//! Tests for container formats that a game installation does not contain.
//!
//! Every `.scs` shipped with ETS2 1.50+ is HashFS v2, so v1 and ZIP get no
//! coverage from real data no matter how much of it there is. Both are still
//! accepted by the games for mods, so they are built here from scratch and
//! read back through the same dispatcher the tool uses.
//!
//! The archives are written by hand from the format specification rather than
//! by this crate's writer — a writer and reader that share a misunderstanding
//! would agree with each other and still be wrong.

use std::io::Write;
use std::path::PathBuf;

use scs_tool::{cityhash::cityhash64, Archive};

fn temp_dir(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("scs_tool_{name}"));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).expect("temp dir");
    dir
}

fn crc32(data: &[u8]) -> u32 {
    let mut crc = 0xFFFF_FFFFu32;
    for &b in data {
        crc ^= b as u32;
        for _ in 0..8 {
            crc = if crc & 1 != 0 {
                (crc >> 1) ^ 0xEDB8_8320
            } else {
                crc >> 1
            };
        }
    }
    !crc
}

fn deflate(data: &[u8]) -> Vec<u8> {
    use flate2::write::ZlibEncoder;
    use flate2::Compression;
    let mut e = ZlibEncoder::new(Vec::new(), Compression::best());
    e.write_all(data).expect("vec write");
    e.finish().expect("vec finish")
}

/// Build a HashFS v1 archive from the specification in FORMAT.md §9.
///
/// ```text
/// header (20 bytes) | payloads | entry table (entry_count * 32)
/// ```
///
/// Directory listings are text, one name per line, `*` marking a subdirectory.
fn write_hashfs_v1(path: &std::path::Path) -> Vec<(&'static str, Vec<u8>)> {
    const FLAG_DIR: u32 = 0x1;
    const FLAG_COMPRESSED: u32 = 0x2;
    const HEADER: u64 = 20;

    let root_listing = b"*sub\nhello.txt\n".to_vec();
    let sub_listing = b"deep.txt\n".to_vec();
    let hello = b"Hello HashFS v1!".to_vec();
    // Long enough that deflate actually pays off, so the compressed path runs.
    let deep = b"deep content ".repeat(64);

    let items: Vec<(&str, Vec<u8>, u32)> = vec![
        ("", root_listing, FLAG_DIR),
        ("sub", sub_listing, FLAG_DIR),
        ("hello.txt", hello.clone(), 0),
        ("sub/deep.txt", deep.clone(), FLAG_COMPRESSED),
    ];

    let stored: Vec<Vec<u8>> = items
        .iter()
        .map(|(_, content, flags)| {
            if flags & FLAG_COMPRESSED != 0 {
                deflate(content)
            } else {
                content.clone()
            }
        })
        .collect();

    let mut offset = HEADER;
    let mut table = Vec::new();
    for ((name, content, flags), blob) in items.iter().zip(&stored) {
        table.extend_from_slice(&cityhash64(name.as_bytes()).to_le_bytes());
        table.extend_from_slice(&offset.to_le_bytes());
        table.extend_from_slice(&flags.to_le_bytes());
        table.extend_from_slice(&crc32(content).to_le_bytes());
        table.extend_from_slice(&(content.len() as u32).to_le_bytes());
        table.extend_from_slice(&(blob.len() as u32).to_le_bytes());
        offset += blob.len() as u64;
    }
    let entry_offset = offset as u32;

    let mut out = Vec::new();
    out.extend_from_slice(b"SCS#");
    out.extend_from_slice(&1u16.to_le_bytes()); // version
    out.extend_from_slice(&0u16.to_le_bytes()); // salt
    out.extend_from_slice(b"CITY");
    out.extend_from_slice(&(items.len() as u32).to_le_bytes());
    out.extend_from_slice(&entry_offset.to_le_bytes());
    assert_eq!(out.len() as u64, HEADER, "v1 header is 20 bytes");
    for blob in &stored {
        out.extend_from_slice(blob);
    }
    out.extend_from_slice(&table);
    std::fs::write(path, &out).expect("write v1 archive");

    vec![("hello.txt", hello), ("sub/deep.txt", deep)]
}

#[test]
fn reads_a_hashfs_v1_archive() {
    let dir = temp_dir("v1");
    let path = dir.join("test_v1.scs");
    let expected = write_hashfs_v1(&path);

    let mut a = Archive::open(&path).expect("v1 archive should open");
    assert_eq!(a.format_name(), "HashFS v1");

    let tree = a.build_tree();
    assert_eq!(tree.unresolved, 0, "every entry should be reachable");
    let mut files = tree.files.clone();
    files.sort();
    assert_eq!(files, vec!["hello.txt", "sub/deep.txt"]);
    let mut dirs = tree.dirs.clone();
    dirs.sort();
    assert_eq!(dirs, vec!["", "sub"], "root and one subdirectory");

    for (name, want) in &expected {
        assert_eq!(
            &a.read_path(name).expect("payload should read"),
            want,
            "{name}"
        );
    }

    // The compressed entry has to actually be compressed, or the store path
    // would be passing this test on both entries.
    let entries = a.entries();
    let deep = entries
        .iter()
        .find(|e| e.name.as_deref() == Some("sub/deep.txt"))
        .expect("deep.txt should be indexed");
    assert_eq!(deep.compression, scs_tool::hashfs2::COMPRESSION_ZLIB);

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn rejects_a_v1_header_that_is_not_one() {
    let dir = temp_dir("v1_bad");
    let path = dir.join("bad.scs");
    // Right magic, unsupported version.
    let mut out = b"SCS#".to_vec();
    out.extend_from_slice(&9u16.to_le_bytes());
    out.extend_from_slice(&0u16.to_le_bytes());
    out.extend_from_slice(b"CITY");
    out.extend_from_slice(&[0u8; 8]);
    std::fs::write(&path, &out).expect("write");
    match Archive::open(&path) {
        Err(err) => assert!(
            err.to_string().contains('9'),
            "the error should name the version: {err}"
        ),
        Ok(_) => panic!("version 9 should not be readable"),
    }
    let _ = std::fs::remove_dir_all(&dir);
}

/// Build a ZIP with one stored and one deflated member.
fn write_zip(path: &std::path::Path) -> Vec<(&'static str, Vec<u8>)> {
    const LOCAL_SIG: u32 = 0x0403_4b50;
    const CD_SIG: u32 = 0x0201_4b50;
    const EOCD_SIG: u32 = 0x0605_4b50;

    let members: Vec<(&str, Vec<u8>, u16)> = vec![
        ("manifest.sii", b"SiiNunit{ }\n".to_vec(), 0),
        ("def/city.sii", b"city data ".repeat(200), 8),
    ];

    /// What the central directory needs to repeat about each member.
    struct Central<'a> {
        local_offset: u32,
        name: &'a str,
        content: Vec<u8>,
        method: u16,
        crc: u32,
        compressed_len: usize,
    }

    let mut out: Vec<u8> = Vec::new();
    let mut central: Vec<Central> = Vec::new();

    for (name, content, method) in &members {
        let blob = if *method == 8 {
            use flate2::write::DeflateEncoder;
            use flate2::Compression;
            let mut e = DeflateEncoder::new(Vec::new(), Compression::best());
            e.write_all(content).expect("vec write");
            e.finish().expect("vec finish")
        } else {
            content.clone()
        };
        let local_offset = out.len() as u32;
        out.extend_from_slice(&LOCAL_SIG.to_le_bytes());
        out.extend_from_slice(&[20, 0]); // version needed
        out.extend_from_slice(&[0, 0]); // flags
        out.extend_from_slice(&method.to_le_bytes());
        out.extend_from_slice(&[0, 0, 0, 0]); // time, date
        out.extend_from_slice(&crc32(content).to_le_bytes());
        out.extend_from_slice(&(blob.len() as u32).to_le_bytes());
        out.extend_from_slice(&(content.len() as u32).to_le_bytes());
        out.extend_from_slice(&(name.len() as u16).to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes()); // extra
        out.extend_from_slice(name.as_bytes());
        out.extend_from_slice(&blob);
        central.push(Central {
            local_offset,
            name,
            content: content.clone(),
            method: *method,
            crc: crc32(content),
            compressed_len: blob.len(),
        });
    }

    let cd_offset = out.len() as u32;
    for m in &central {
        out.extend_from_slice(&CD_SIG.to_le_bytes());
        out.extend_from_slice(&[20, 0, 20, 0]); // made by, needed
        out.extend_from_slice(&[0, 0]); // flags
        out.extend_from_slice(&m.method.to_le_bytes());
        out.extend_from_slice(&[0, 0, 0, 0]); // time, date
        out.extend_from_slice(&m.crc.to_le_bytes());
        out.extend_from_slice(&(m.compressed_len as u32).to_le_bytes());
        out.extend_from_slice(&(m.content.len() as u32).to_le_bytes());
        out.extend_from_slice(&(m.name.len() as u16).to_le_bytes());
        out.extend_from_slice(&0u16.to_le_bytes()); // extra
        out.extend_from_slice(&0u16.to_le_bytes()); // comment
        out.extend_from_slice(&0u16.to_le_bytes()); // disk
        out.extend_from_slice(&0u16.to_le_bytes()); // internal attrs
        out.extend_from_slice(&0u32.to_le_bytes()); // external attrs
        out.extend_from_slice(&m.local_offset.to_le_bytes());
        out.extend_from_slice(m.name.as_bytes());
    }
    let cd_size = out.len() as u32 - cd_offset;

    out.extend_from_slice(&EOCD_SIG.to_le_bytes());
    out.extend_from_slice(&0u16.to_le_bytes()); // this disk
    out.extend_from_slice(&0u16.to_le_bytes()); // cd start disk
    out.extend_from_slice(&(central.len() as u16).to_le_bytes());
    out.extend_from_slice(&(central.len() as u16).to_le_bytes());
    out.extend_from_slice(&cd_size.to_le_bytes());
    out.extend_from_slice(&cd_offset.to_le_bytes());
    out.extend_from_slice(&0u16.to_le_bytes()); // comment length
    std::fs::write(path, &out).expect("write zip");

    members
        .into_iter()
        .map(|(n, c, _)| {
            let name: &'static str = Box::leak(n.to_string().into_boxed_str());
            (name, c)
        })
        .collect()
}

#[test]
fn reads_a_zip_container() {
    let dir = temp_dir("zip");
    let path = dir.join("mod.scs");
    let expected = write_zip(&path);

    let mut a = Archive::open(&path).expect("zip should open");
    assert_eq!(a.format_name(), "ZIP");

    let tree = a.build_tree();
    let mut files = tree.files.clone();
    files.sort();
    assert_eq!(files, vec!["def/city.sii", "manifest.sii"]);

    for (name, want) in &expected {
        assert_eq!(
            &a.read_path(name).expect("member should read"),
            want,
            "{name}"
        );
    }
    assert!(a.read_path("missing.sii").is_err());

    // The deflated member must have gone through the inflate path.
    let entries = a.entries();
    let city = entries
        .iter()
        .find(|e| e.name.as_deref() == Some("def/city.sii"))
        .expect("city.sii should be listed");
    assert_eq!(city.compression, scs_tool::hashfs2::COMPRESSION_ZLIB);
    assert_eq!(city.size, 2000);

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn extracts_a_v1_archive_end_to_end() {
    // The dispatcher, the reader and the on-disk layout together, since that
    // is the path `scs_tool extract` takes for a v1 mod.
    let dir = temp_dir("v1_extract");
    let path = dir.join("mod.scs");
    let expected = write_hashfs_v1(&path);

    let mut a = Archive::open(&path).expect("v1 archive should open");
    a.build_tree();
    let out = dir.join("out");
    for e in a.entries() {
        if e.is_dir {
            continue;
        }
        let Some(name) = e.name.clone() else { continue };
        let data = a.read(e.key).expect("payload should read");
        let dest = out.join(name.replace('/', std::path::MAIN_SEPARATOR_STR));
        std::fs::create_dir_all(dest.parent().expect("has a parent")).expect("mkdir");
        std::fs::write(&dest, &data).expect("write");
    }
    for (name, want) in &expected {
        let got = std::fs::read(out.join(name.replace('/', std::path::MAIN_SEPARATOR_STR)))
            .expect("extracted file should exist");
        assert_eq!(&got, want, "{name}");
    }
    let _ = std::fs::remove_dir_all(&dir);
}
