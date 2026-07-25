//! Every parser here reads bytes it did not write, so none of them may panic
//! on input that is truncated, corrupted or hostile — they must return an
//! error instead.
//!
//! This is not a substitute for a real fuzzer, but it covers the shapes that
//! actually occur: a download that stopped early, a mod built by a broken
//! tool, a length field that claims more than the file holds.
//!
//! A panic here is a bug even though the input is garbage: a tool that
//! aborts on one bad archive cannot be used to sweep a whole installation.

use scs_tool::{gdeflate, sii, tobj, writer, Archive};

/// Deterministic pseudo-random bytes; a seeded LCG keeps failures repeatable.
fn noise(seed: u64, len: usize) -> Vec<u8> {
    let mut state = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
    (0..len)
        .map(|_| {
            state = state
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            (state >> 33) as u8
        })
        .collect()
}

/// Truncations of `data` at every prefix length worth trying.
fn truncations(data: &[u8]) -> Vec<Vec<u8>> {
    let mut out = vec![Vec::new()];
    let mut len = 1;
    while len < data.len() {
        out.push(data[..len].to_vec());
        len = (len * 2).max(len + 1);
    }
    out.push(data[..data.len().saturating_sub(1)].to_vec());
    out
}

/// Copies of `data` with one byte flipped, spread across the buffer.
fn bit_flips(data: &[u8], count: usize) -> Vec<Vec<u8>> {
    if data.is_empty() {
        return Vec::new();
    }
    (0..count)
        .map(|i| {
            let mut c = data.to_vec();
            let at = (i * data.len()) / count;
            c[at] ^= 0xFF;
            c
        })
        .collect()
}

// --------------------------------------------------------------------------
// SII
// --------------------------------------------------------------------------

/// The specification's worked BSII example, a valid starting point to corrupt.
fn spec_bsii() -> Vec<u8> {
    let hex = "425349490200000000000000010100000\
        00f0000006669727374\
        5f73747275637475726525000000\
        0b000000696e7433325f6669656c64\
        360000001400000062797465626f6f6c5f61727261795f6669656c64\
        34000000180000\
        00656d7074795f75696e7436345f61727261795f6669656c64\
        0000000000000000010200000004000000\
        6c617374050000000c00000073696e676c655f6669656c6400000000\
        01000000ff0102030405060708ffffffff03000000000100\
        0000000002000000fff8f9fafbfcfdfeff0000803f0000000000";
    (0..hex.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).expect("valid hex"))
        .collect()
}

#[test]
fn sii_decode_survives_truncation_and_corruption() {
    let mut cases: Vec<Vec<u8>> = Vec::new();
    let valid = spec_bsii();
    cases.extend(truncations(&valid));
    cases.extend(bit_flips(&valid, 64));

    // Headers with nothing behind them.
    for magic in [
        &b"BSII"[..],
        &b"ScsC"[..],
        &b"3nK\x01"[..],
        &b"SiiNunit"[..],
    ] {
        for extra in [0usize, 1, 4, 8, 64] {
            let mut c = magic.to_vec();
            c.extend(std::iter::repeat(0).take(extra));
            cases.push(c.clone());
            let mut c = magic.to_vec();
            c.extend(noise(magic.len() as u64, extra));
            cases.push(c);
        }
    }

    // Length fields claiming far more than the buffer holds.
    let mut huge = b"BSII".to_vec();
    huge.extend_from_slice(&2u32.to_le_bytes());
    huge.extend_from_slice(&[0, 0, 0, 0, 1]); // structure block, valid
    huge.extend_from_slice(&1u32.to_le_bytes()); // id
    huge.extend_from_slice(&u32::MAX.to_le_bytes()); // name length
    cases.push(huge);

    // Pure noise, in case a signature turns up by accident.
    for seed in 0..32u64 {
        cases.push(noise(seed, 128));
    }

    for (i, case) in cases.iter().enumerate() {
        // Must not panic. Either result is acceptable.
        let _ = sii::detect(case);
        let _ = sii::decode(case, false);
        let _ = sii::decode(case, true);
        let _ = sii::bsii::parse(case);
        let _ = sii::scsc::decode(case);
        let _ = sii::nk3::decode(case);
        let _ = scs_tool::ets2::load(case);
        assert!(i < cases.len(), "unreachable, keeps the loop honest");
    }
    eprintln!(
        "{} malformed SII inputs handled without panicking",
        cases.len()
    );
}

#[test]
fn bsii_rejects_a_declared_array_larger_than_the_file() {
    // A u32 array count of 0xFFFF_FFFF with no data behind it must not make
    // the parser try to allocate for it.
    let mut data = b"BSII".to_vec();
    data.extend_from_slice(&2u32.to_le_bytes());
    data.extend_from_slice(&[0, 0, 0, 0, 1]);
    data.extend_from_slice(&1u32.to_le_bytes());
    data.extend_from_slice(&4u32.to_le_bytes());
    data.extend_from_slice(b"name");
    data.extend_from_slice(&0x06u32.to_le_bytes()); // float array
    data.extend_from_slice(&1u32.to_le_bytes());
    data.extend_from_slice(b"f");
    data.extend_from_slice(&0u32.to_le_bytes()); // end of fields
    data.extend_from_slice(&1u32.to_le_bytes()); // data block
    data.push(0xFF);
    data.extend_from_slice(&0u64.to_le_bytes());
    data.extend_from_slice(&u32::MAX.to_le_bytes()); // array count

    match sii::bsii::parse(&data) {
        Err(_) => {}
        Ok(_) => panic!("an array longer than the file must not parse"),
    }
}

// --------------------------------------------------------------------------
// GDeflate
// --------------------------------------------------------------------------

#[test]
fn gdeflate_survives_malformed_streams() {
    let mut cases: Vec<Vec<u8>> = Vec::new();

    // A well-formed header promising tiles that are not there.
    for num_tiles in [0u16, 1, 2, 1000, u16::MAX] {
        let mut c = vec![0x04, 0xFB];
        c.extend_from_slice(&num_tiles.to_le_bytes());
        c.extend_from_slice(&(1u32 | (1024u32 << 2)).to_le_bytes());
        cases.push(c.clone());
        c.extend(noise(u64::from(num_tiles), 256));
        cases.push(c);
    }
    for seed in 0..32u64 {
        let mut c = vec![0x04, 0xFB];
        c.extend(noise(seed, 512));
        cases.push(c);
    }
    cases.extend(truncations(&noise(99, 1024)));

    for case in &cases {
        let _ = gdeflate::parse_tile_stream(case);
        let _ = gdeflate::decompress(case, None);
        let _ = gdeflate::decompress(case, Some(65536));
    }
    eprintln!("{} malformed GDeflate streams handled", cases.len());
}

// --------------------------------------------------------------------------
// tobj
// --------------------------------------------------------------------------

#[test]
fn tobj_survives_malformed_metadata() {
    for seed in 0..64u64 {
        let img = noise(seed, 8);
        let Some(mut meta) = tobj::parse_image_meta(&img) else {
            continue;
        };
        // Whatever the metadata claims, detection and un-padding must not
        // panic on a payload that does not match it.
        for payload_len in [0usize, 1, 64, 4096, 65536] {
            let payload = noise(seed + 1000, payload_len);
            if tobj::detect_format(&mut meta, payload.len()) {
                let tight = tobj::untile(&payload, &meta);
                let _ = tobj::write_dds(&meta, &tight);
            }
            let _ = tobj::tobj_to_dds(&payload, &img);
        }
        let _ = tobj::write_tobj(&meta, "/some/path.dds");
    }
    // A metadata part shorter than the header is simply not one.
    for len in 0..8usize {
        assert!(tobj::parse_image_meta(&noise(7, len)).is_none());
    }
}

// --------------------------------------------------------------------------
// Containers
// --------------------------------------------------------------------------

#[test]
fn archives_survive_truncation_and_corruption() {
    let dir = std::env::temp_dir().join("scs_tool_malformed");
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).expect("temp dir");

    // Build one real archive, then damage it in every way worth trying.
    let src = dir.join("src");
    std::fs::create_dir_all(src.join("def")).expect("temp dirs");
    std::fs::write(src.join("manifest.sii"), b"SiiNunit{ }\n").expect("write");
    std::fs::write(src.join("def/city.sii"), b"city ".repeat(400)).expect("write");
    let good_path = dir.join("good.scs");
    writer::create(&good_path, &src, true).expect("create");
    let good = std::fs::read(&good_path).expect("read back");

    let mut cases: Vec<Vec<u8>> = Vec::new();
    cases.extend(truncations(&good));
    cases.extend(bit_flips(&good, 96));
    // Headers with plausible magic and nonsense behind them.
    for magic in [&b"SCS#"[..], &b"PK\x03\x04"[..]] {
        for extra in [0usize, 8, 20, 52, 128] {
            let mut c = magic.to_vec();
            c.extend(noise(extra as u64, extra));
            cases.push(c);
        }
    }

    let path = dir.join("case.scs");
    let mut opened = 0usize;
    for case in &cases {
        std::fs::write(&path, case).expect("write case");
        let Ok(mut archive) = Archive::open(&path) else {
            continue;
        };
        opened += 1;
        // Opening succeeded, so every later step must also refuse rather than
        // panic: the index may be self-inconsistent in any way.
        let _ = archive.build_tree();
        for e in archive.entries() {
            let _ = archive.read(e.key);
        }
        let _ = archive.read_path("def/city.sii");
        let _ = archive.describe();
    }

    eprintln!(
        "{} damaged archives handled, {opened} of them still opened",
        cases.len()
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn writer_refuses_impossible_input() {
    let dir = std::env::temp_dir().join("scs_tool_writer_bad");
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).expect("temp dir");

    // A source that is a file, not a directory.
    let not_a_dir = dir.join("file.txt");
    std::fs::write(&not_a_dir, b"x").expect("write");
    match writer::create(&dir.join("out.scs"), &not_a_dir, true) {
        Err(writer::Error::NotADirectory(_)) => {}
        other => panic!("expected NotADirectory, got {other:?}"),
    }

    // A source that does not exist at all.
    assert!(writer::create(&dir.join("out.scs"), &dir.join("nope"), true).is_err());

    // An empty directory is legal and produces a readable archive.
    let empty = dir.join("empty");
    std::fs::create_dir_all(&empty).expect("temp dir");
    let out = dir.join("empty.scs");
    writer::create(&out, &empty, true).expect("an empty tree is still an archive");
    let mut back = Archive::open(&out).expect("open");
    assert!(back.build_tree().files.is_empty());

    let _ = std::fs::remove_dir_all(&dir);
}
