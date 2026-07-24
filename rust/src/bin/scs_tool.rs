//! Command line front end.
//!
//! Archives and SII unit files.  The extract/create commands and the save
//! analysis are still Python only while the port finishes.

use std::process::ExitCode;

use scs_tool::sii;

const USAGE: &str = "\
scs_tool -- SCS archive and SII unit file tool (Rust port, in progress)

Commands
  sii <file.sii> [out.sii]   Decode a SII file (text / 3nK / ScsC / BSII) to
                             text.  Writes to stdout if no output path.
  detect <file>...           Report the encoding of each file.
  hash <path>...             CityHash64 of each archive path, as the archive
                             directory tree stores it.
  info <archive.scs>         Header and entry statistics.
  list <archive.scs>         Resolved file paths, one per line.
  cat <archive.scs> <path>   One file's decompressed bytes to stdout.
  digest <archive.scs>       For every entry: hash, size, CityHash64 of the
                             decompressed payload, name.  Exercises the whole
                             read path and is what the conformance check
                             compares between implementations.
";

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let refs: Vec<&str> = args.iter().map(String::as_str).collect();
    match refs.as_slice() {
        [] | ["-h"] | ["--help"] => {
            print!("{USAGE}");
            ExitCode::from(if refs.is_empty() { 2 } else { 0 })
        }
        ["sii", file] => cmd_sii(file, None),
        ["sii", file, out] => cmd_sii(file, Some(out)),
        ["detect", files @ ..] if !files.is_empty() => cmd_detect(files),
        ["hash", paths @ ..] if !paths.is_empty() => cmd_hash(paths),
        ["info", archive] => cmd_info(archive),
        ["list", archive] => cmd_list(archive),
        ["cat", archive, path] => cmd_cat(archive, path),
        ["digest", archive] => cmd_digest(archive),
        _ => {
            eprintln!("error: unrecognised arguments\n\n{USAGE}");
            ExitCode::from(2)
        }
    }
}

fn read(path: &str) -> Result<Vec<u8>, ExitCode> {
    std::fs::read(path).map_err(|e| {
        eprintln!("error: {path}: {e}");
        ExitCode::FAILURE
    })
}

fn cmd_sii(path: &str, out: Option<&str>) -> ExitCode {
    let data = match read(path) {
        Ok(d) => d,
        Err(code) => return code,
    };
    let format = sii::detect(&data);
    if format == sii::Format::Unknown {
        eprintln!(
            "error: {path} is not a SII file \
             (no SiiNunit / BSII / ScsC / 3nK signature)"
        );
        return ExitCode::FAILURE;
    }
    let decoded = match sii::decode(&data, false) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("error: {e}");
            return ExitCode::FAILURE;
        }
    };
    match out {
        Some(dest) => {
            if let Err(e) = std::fs::write(dest, &decoded) {
                eprintln!("error: {dest}: {e}");
                return ExitCode::FAILURE;
            }
            eprintln!(
                "{format} -> text: {} -> {} bytes -> {dest}",
                data.len(),
                decoded.len()
            );
        }
        None => {
            use std::io::Write;
            let stdout = std::io::stdout();
            if let Err(e) = stdout.lock().write_all(&decoded) {
                eprintln!("error: {e}");
                return ExitCode::FAILURE;
            }
        }
    }
    ExitCode::SUCCESS
}

fn cmd_detect(paths: &[&str]) -> ExitCode {
    let mut code = ExitCode::SUCCESS;
    for path in paths {
        match read(path) {
            Ok(data) => println!("{:<8} {path}", sii::detect(&data).to_string()),
            Err(_) => code = ExitCode::FAILURE,
        }
    }
    code
}

fn cmd_hash(paths: &[&str]) -> ExitCode {
    for path in paths {
        println!("{:016x}  {path}", scs_tool::cityhash::cityhash64(path.as_bytes()));
    }
    ExitCode::SUCCESS
}

fn open(archive: &str) -> Result<scs_tool::Archive, ExitCode> {
    scs_tool::Archive::open(archive).map_err(|e| {
        eprintln!("error: {archive}: {e}");
        ExitCode::FAILURE
    })
}

fn cmd_info(archive: &str) -> ExitCode {
    let mut a = match open(archive) {
        Ok(a) => a,
        Err(code) => return code,
    };
    println!("{:<15}: {archive}", "archive");
    match std::fs::metadata(archive) {
        Ok(m) => println!("{:<15}: {} bytes", "size", m.len()),
        Err(_) => {}
    }
    for (label, value) in a.describe() {
        println!("{label:<15}: {value}");
    }
    ExitCode::SUCCESS
}

fn cmd_list(archive: &str) -> ExitCode {
    let mut a = match open(archive) {
        Ok(a) => a,
        Err(code) => return code,
    };
    let mut tree = a.build_tree();
    tree.files.sort();
    for f in &tree.files {
        println!("{f}");
    }
    ExitCode::SUCCESS
}

fn cmd_cat(archive: &str, path: &str) -> ExitCode {
    let mut a = match open(archive) {
        Ok(a) => a,
        Err(code) => return code,
    };
    match a.read_path(path) {
        Ok(data) => {
            use std::io::Write;
            let decoded = sii::decode(&data, false).unwrap_or(data);
            if let Err(e) = std::io::stdout().lock().write_all(&decoded) {
                eprintln!("error: {e}");
                return ExitCode::FAILURE;
            }
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("error: {e}");
            ExitCode::FAILURE
        }
    }
}

/// One line per entry, in a stable order, so two implementations can be diffed.
fn cmd_digest(archive: &str) -> ExitCode {
    let mut a = match open(archive) {
        Ok(a) => a,
        Err(code) => return code,
    };
    a.build_tree();
    let mut failures = 0;
    for e in a.entries() {
        let hash = match e.key {
            scs_tool::archive::Key::Hash(h) => h,
            scs_tool::archive::Key::Index(i) => i as u64,
        };
        let kind = if e.is_dir { "d" } else { "f" };
        let name = e.name.clone().unwrap_or_default();
        match a.read(e.key) {
            Ok(data) => println!(
                "{hash:016x}	{kind}	{}	{:016x}	{name}",
                data.len(),
                scs_tool::cityhash::cityhash64(&data)
            ),
            Err(err) => {
                println!("{hash:016x}	{kind}	ERROR	{err}	{name}");
                failures += 1;
            }
        }
    }
    if failures > 0 {
        eprintln!("{failures} entries failed to read");
    }
    ExitCode::SUCCESS
}
