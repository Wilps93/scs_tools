//! Command line front end.
//!
//! Only the SII half is ported so far; the archive commands still live in the
//! Python implementation alongside this one.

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
