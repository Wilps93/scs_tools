//! Command line front end.

use std::process::ExitCode;

use scs_tool::sii;

const USAGE: &str = "\
scs_tool -- read, unpack and pack SCS .scs archives and SII unit files

Commands
  sii <file.sii> [out.sii]   Decode a SII file (text / 3nK / ScsC / BSII) to
                             text.  Writes to stdout if no output path.
  detect <file>...           Report the encoding of each file.
  hash <path>...             CityHash64 of each archive path, as the archive
                             directory tree stores it.
  info <archive.scs>         Header and entry statistics.
  list <archive.scs>         Resolved file paths, one per line.
  cat <archive.scs> <path>   One file's decompressed bytes to stdout.
  extract <archive.scs> [dir]
                             Unpack every entry.  Textures become .dds plus a
                             .tobj; encoded SII becomes text.  [--raw-tobj]
                             [--raw-sii]
  create <archive.scs> <dir> Pack a directory into a HashFS v2 archive.
                             [--nocompress]
  save <game.sii>            Summarise a save game's delivery log.
                             [--game DIR] [--json] [--deliveries]
  extract-sii <game_dir> [out]
                             Pull every SII unit out of every archive into one
                             merged tree, decoding as it goes.  [--sui]
                             [--include-orphans]
  analyze-sii <corpus_dir>   Structural census of an extracted SII corpus.
  digest <archive.scs>       For every entry: hash, size, CityHash64 of the
                             decompressed payload, name.  Reads everything, so
                             it doubles as an integrity check, and the output is
                             stable enough to diff between game versions.

SCS_TOOL_THREADS=n caps the worker threads used by extract, create and digest.
Output never depends on the thread count.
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
        ["extract-sii", rest @ ..] if !rest.is_empty() => {
            let want_sui = rest.contains(&"--sui");
            let orphans = rest.contains(&"--include-orphans");
            let positional: Vec<&str> = rest
                .iter()
                .copied()
                .filter(|a| !a.starts_with("--"))
                .collect();
            match positional.as_slice() {
                [game] => cmd_extract_sii(game, None, want_sui, orphans),
                [game, out] => cmd_extract_sii(game, Some(out), want_sui, orphans),
                _ => {
                    eprintln!("error: extract-sii takes a game directory and an optional output directory");
                    ExitCode::from(2)
                }
            }
        }
        ["analyze-sii", corpus] => cmd_analyze_sii(corpus),
        ["create", rest @ ..] if !rest.is_empty() => {
            let compress = !rest.contains(&"--nocompress");
            let positional: Vec<&str> = rest
                .iter()
                .copied()
                .filter(|a| !a.starts_with("--"))
                .collect();
            match positional.as_slice() {
                [archive, src] => cmd_create(archive, src, compress),
                _ => {
                    eprintln!("error: create takes an archive path and a source directory");
                    ExitCode::from(2)
                }
            }
        }
        ["save", rest @ ..] if !rest.is_empty() => {
            let json = rest.contains(&"--json");
            let list = rest.contains(&"--deliveries");
            let mut game = None;
            let mut positional = Vec::new();
            let mut it = rest.iter().copied();
            while let Some(a) = it.next() {
                match a {
                    "--game" => game = it.next(),
                    _ if a.starts_with("--") => {}
                    _ => positional.push(a),
                }
            }
            match positional.as_slice() {
                [file] => cmd_save(file, game, json, list),
                _ => {
                    eprintln!("error: save takes one save file");
                    ExitCode::from(2)
                }
            }
        }
        ["extract", rest @ ..] if !rest.is_empty() => {
            let raw_tobj = rest.contains(&"--raw-tobj");
            let raw_sii = rest.contains(&"--raw-sii") || rest.contains(&"--raw-3nk");
            let positional: Vec<&str> = rest
                .iter()
                .copied()
                .filter(|a| !a.starts_with("--"))
                .collect();
            match positional.as_slice() {
                [archive] => cmd_extract(archive, None, ExtractOptions { raw_tobj, raw_sii }),
                [archive, out] => {
                    cmd_extract(archive, Some(out), ExtractOptions { raw_tobj, raw_sii })
                }
                _ => {
                    eprintln!("error: extract takes an archive and an optional output directory");
                    ExitCode::from(2)
                }
            }
        }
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
        println!(
            "{:016x}  {path}",
            scs_tool::cityhash::cityhash64(path.as_bytes())
        );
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
    if let Ok(m) = std::fs::metadata(archive) {
        println!("{:<15}: {} bytes", "size", m.len())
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
    let a = match open(archive) {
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

/// One line per entry, in hash order, describing the whole read path.
///
/// Entries are processed in parallel but printed in order, so the output is
/// reproducible and can be diffed between runs or builds.
fn cmd_digest(archive: &str) -> ExitCode {
    use std::io::Write;

    let mut a = match open(archive) {
        Ok(a) => a,
        Err(code) => return code,
    };
    a.build_tree();
    let entries = a.entries();
    let mut lines: Vec<String> = vec![String::new(); entries.len()];
    let failures = std::sync::atomic::AtomicUsize::new(0);
    let next = std::sync::atomic::AtomicUsize::new(0);
    let threads = worker_count().min(entries.len().max(1));

    {
        // Each slot is written by exactly one worker, so hand out disjoint
        // &mut slices rather than locking around the output.
        let mut slots: Vec<&mut String> = lines.iter_mut().collect();
        let slots = std::sync::Mutex::new(&mut slots);
        let (archive_ref, entries_ref) = (&a, &entries);
        std::thread::scope(|scope| {
            for _ in 0..threads {
                scope.spawn(|| loop {
                    let i = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                    let Some(e) = entries_ref.get(i) else { break };
                    let hash = match e.key {
                        scs_tool::archive::Key::Hash(h) => h,
                        scs_tool::archive::Key::Index(n) => n as u64,
                    };
                    let kind = if e.is_dir { "d" } else { "f" };
                    let name = e.name.clone().unwrap_or_default();
                    let line = match archive_ref.read(e.key) {
                        Ok(data) => format!(
                            "{hash:016x}	{kind}	{}	{:016x}	{name}",
                            data.len(),
                            scs_tool::cityhash::cityhash64(&data)
                        ),
                        Err(err) => {
                            failures.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                            format!("{hash:016x}	{kind}	ERROR	{err}	{name}")
                        }
                    };
                    *slots.lock().expect("slot mutex")[i] = line;
                });
            }
        });
    }

    let stdout = std::io::stdout();
    let mut out = std::io::BufWriter::new(stdout.lock());
    for line in &lines {
        if writeln!(out, "{line}").is_err() {
            return ExitCode::FAILURE;
        }
    }
    let failures = failures.into_inner();
    if failures > 0 {
        eprintln!("{failures} entries failed to read");
    }
    ExitCode::SUCCESS
}

/// Guess an extension from magic bytes, used only for unnamed orphans.
fn sniff_ext(data: &[u8]) -> &'static str {
    let starts = |m: &[u8]| data.len() >= m.len() && &data[..m.len()] == m;
    if starts(b"SiiNunit") {
        return ".sii";
    }
    if starts(b"SCS#") {
        return ".scs";
    }
    if starts(b"DDS ") {
        return ".dds";
    }
    if starts(b"PK\x03\x04") {
        return ".zip";
    }
    if starts(b"\x89PNG") {
        return ".png";
    }
    if starts(b"\xff\xd8\xff") {
        return ".jpg";
    }
    if starts(b"OggS") {
        return ".ogg";
    }
    if starts(b"RIFF") {
        return ".wav";
    }
    if sii::is_sii(data) {
        return ".sii";
    }
    if starts(b"\x01\xab\x00\x00") || starts(b"\x02\xab\x00\x00") {
        return ".pmg";
    }
    let head = &data[..data.len().min(64)];
    if !head.is_empty()
        && head
            .iter()
            .all(|&b| (9..127).contains(&b) || b == 10 || b == 13)
    {
        return ".txt";
    }
    ".bin"
}

struct ExtractOptions {
    raw_tobj: bool,
    raw_sii: bool,
}

fn cmd_extract(archive: &str, out_dir: Option<&str>, opts: ExtractOptions) -> ExitCode {
    let mut a = match open(archive) {
        Ok(a) => a,
        Err(code) => return code,
    };
    let default_dir = format!(
        "{}_extracted",
        std::path::Path::new(archive)
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("archive")
    );
    let root = std::path::Path::new(out_dir.unwrap_or(&default_dir)).to_path_buf();

    a.build_tree();
    let entries: Vec<_> = a.entries().into_iter().filter(|e| !e.is_dir).collect();

    // Decompression dominates and reads are positional, so the work splits
    // across threads sharing one open archive.  Each worker keeps its own
    // counters and merges once, so the only contention is the work queue.
    let threads = worker_count().min(entries.len().max(1));
    let stats = std::sync::Mutex::new(Stats::default());
    let next = std::sync::atomic::AtomicUsize::new(0);
    let (archive_ref, root_ref, opts_ref, entries_ref) = (&a, root.as_path(), &opts, &entries);

    std::thread::scope(|scope| {
        for _ in 0..threads {
            scope.spawn(|| {
                let mut local = Stats::default();
                let mut made = std::collections::HashSet::new();
                loop {
                    let i = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                    let Some(e) = entries_ref.get(i) else { break };
                    extract_one(archive_ref, e, root_ref, opts_ref, &mut local, &mut made);
                }
                stats.lock().expect("stats mutex").merge(&local);
            });
        }
    });

    let s = stats.into_inner().expect("stats mutex");
    println!(
        "extracted {} files ({} bytes) to {}",
        s.ok,
        s.total,
        root.display()
    );
    if s.dds > 0 {
        println!("  ({} textures reconstructed as .dds)", s.dds);
    }
    if s.decoded > 0 {
        println!("  ({} encoded SII files decoded to text)", s.decoded);
    }
    if s.orphans > 0 {
        println!("  ({} unnamed orphans under _orphans/)", s.orphans);
    }
    if s.errors > 0 {
        println!("  ({} errors)", s.errors);
    }
    ExitCode::SUCCESS
}

/// How many worker threads to extract with.
fn worker_count() -> usize {
    std::env::var("SCS_TOOL_THREADS")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .filter(|n| *n > 0)
        .unwrap_or_else(|| {
            std::thread::available_parallelism()
                .map(|n| n.get())
                .unwrap_or(1)
        })
}

#[derive(Default)]
struct Stats {
    ok: usize,
    errors: usize,
    orphans: usize,
    dds: usize,
    decoded: usize,
    total: usize,
}

impl Stats {
    fn merge(&mut self, other: &Stats) {
        self.ok += other.ok;
        self.errors += other.errors;
        self.orphans += other.orphans;
        self.dds += other.dds;
        self.decoded += other.decoded;
        self.total += other.total;
    }
}

/// Write one file, remembering which parent directories already exist so a
/// deep tree does not re-issue `create_dir_all` for every file in it.
fn write_cached(
    root: &std::path::Path,
    rel: &str,
    data: &[u8],
    made: &mut std::collections::HashSet<std::path::PathBuf>,
) -> std::io::Result<()> {
    let dest = root.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR));
    if let Some(parent) = dest.parent() {
        if !made.contains(parent) {
            std::fs::create_dir_all(parent)?;
            made.insert(parent.to_path_buf());
        }
    }
    std::fs::write(dest, data)
}

fn extract_one(
    a: &scs_tool::Archive,
    e: &scs_tool::archive::EntryInfo,
    root: &std::path::Path,
    opts: &ExtractOptions,
    stats: &mut Stats,
    made: &mut std::collections::HashSet<std::path::PathBuf>,
) {
    {
        let hash = match e.key {
            scs_tool::archive::Key::Hash(h) => h,
            scs_tool::archive::Key::Index(i) => i as u64,
        };
        let mut data = match a.read(e.key) {
            Ok(d) => d,
            Err(err) => {
                eprintln!("ERROR {hash:016x}: {err}");
                stats.errors += 1;
                return;
            }
        };

        // Encoded SII (3nK / ScsC / BSII) becomes text; anything we cannot
        // decode is written as it came rather than skipped.
        if !opts.raw_sii && !matches!(sii::detect(&data), sii::Format::Text | sii::Format::Unknown)
        {
            match sii::decode(&data, false) {
                Ok(d) => {
                    data = d;
                    stats.decoded += 1;
                }
                Err(err) => eprintln!(
                    "WARN  {}: {err}",
                    e.name.clone().unwrap_or_else(|| format!("{hash:016x}"))
                ),
            }
        }

        // A tobj entry becomes a standard .dds plus a .tobj that references it.
        if e.is_tobj && !opts.raw_tobj {
            if let (Some(rel), Some(img)) = (e.name.clone(), a.image_header(e.key)) {
                if let Some(mut meta) = scs_tool::tobj::parse_image_meta(&img) {
                    if !data.is_empty() && scs_tool::tobj::detect_format(&mut meta, data.len()) {
                        let dds_rel = scs_tool::tobj::dds_path_for(&rel);
                        let dds_bytes =
                            scs_tool::tobj::write_dds(&meta, &scs_tool::tobj::untile(&data, &meta));
                        let sidecar = scs_tool::tobj::write_tobj(&meta, &format!("/{dds_rel}"));
                        if let Err(err) = write_cached(root, &dds_rel, &dds_bytes, made)
                            .and_then(|()| write_cached(root, &rel, &sidecar, made))
                        {
                            eprintln!("ERROR {rel}: {err}");
                            stats.errors += 1;
                            return;
                        }
                        stats.ok += 1;
                        stats.dds += 1;
                        stats.total += dds_bytes.len() + sidecar.len();
                        return;
                    }
                }
            }
        }

        let rel = match &e.name {
            Some(n) => n.clone(),
            None => {
                stats.orphans += 1;
                format!("_orphans/{hash:016x}{}", sniff_ext(&data))
            }
        };
        if let Err(err) = write_cached(root, &rel, &data, made) {
            eprintln!("ERROR {rel}: {err}");
            stats.errors += 1;
            return;
        }
        stats.ok += 1;
        stats.total += data.len();
    }
}

fn cmd_create(archive: &str, src: &str, compress: bool) -> ExitCode {
    let started = std::time::Instant::now();
    match scs_tool::writer::create(
        std::path::Path::new(archive),
        std::path::Path::new(src),
        compress,
    ) {
        Ok(summary) => {
            let size = std::fs::metadata(archive).map(|m| m.len()).unwrap_or(0);
            println!(
                "created {archive}  ({} files, {} entries, {size} bytes) in {:.1}s{}",
                summary.files,
                summary.entries,
                started.elapsed().as_secs_f64(),
                if compress { "" } else { "  [nocompress]" }
            );
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("error: {e}");
            ExitCode::FAILURE
        }
    }
}

fn cmd_save(file: &str, game: Option<&str>, json: bool, list: bool) -> ExitCode {
    let data = match read(file) {
        Ok(d) => d,
        Err(code) => return code,
    };
    let save = match scs_tool::ets2::load(&data) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("error: {e}");
            return ExitCode::FAILURE;
        }
    };
    let meta = game.map(|dir| {
        eprintln!("reading cargo definitions from {dir} ...");
        let m = scs_tool::ets2::cargo_metadata(std::path::Path::new(dir));
        eprintln!("  {} cargo definitions", m.len());
        m
    });
    if list {
        for d in &save.deliveries {
            println!(
                "{:6} km  {:>12}  {:24} {} -> {}  [{}] {}",
                d.distance_km,
                scs_tool::ets2::thousands_f(d.revenue),
                d.cargo_id(),
                d.source_id(),
                d.destination_id(),
                d.job_type,
                d.brand()
            );
        }
        return ExitCode::SUCCESS;
    }
    let stats = save.analytics(meta.as_ref());
    if json {
        println!("{}", scs_tool::ets2::to_json(&stats));
    } else {
        print!("{}", scs_tool::ets2::format_report(&stats));
    }
    ExitCode::SUCCESS
}

fn cmd_extract_sii(game: &str, out: Option<&str>, want_sui: bool, orphans: bool) -> ExitCode {
    let game_dir = std::path::Path::new(game);
    let default_out = game_dir.join("_all_sii");
    let out_dir = out.map(std::path::PathBuf::from).unwrap_or(default_out);
    let list = scs_tool::corpus::archives(game_dir);
    if list.is_empty() {
        eprintln!("error: no .scs archives in {game}");
        return ExitCode::FAILURE;
    }
    eprintln!("game dir : {game}");
    eprintln!("out dir  : {}", out_dir.display());
    eprintln!("archives : {}\n", list.len());

    let total = list.len();
    let mut done = 0usize;
    let summary = scs_tool::corpus::extract_sii(
        game_dir,
        &out_dir,
        want_sui,
        orphans,
        |name, named, orphan| {
            done += 1;
            eprintln!("[{done:3}/{total}] {name:32} sii={named:6} orphan-sii={orphan}");
        },
    );

    println!("\n=== done ===");
    println!("named .sii     : {}", summary.named);
    println!("orphan .sii    : {}", summary.orphans);
    for (fmt, n) in &summary.decoded {
        let failed = summary.failed.get(fmt).copied().unwrap_or(0);
        let note = if failed > 0 {
            format!("  ({failed} failed)")
        } else {
            String::new()
        };
        println!("{:<15}: {n}{note}", format!("{fmt} decoded"));
    }
    println!("unique paths   : {}", summary.unique_paths);
    println!("total bytes    : {}", summary.bytes);
    println!("output         : {}", out_dir.display());
    ExitCode::SUCCESS
}

fn cmd_analyze_sii(corpus: &str) -> ExitCode {
    let path = std::path::Path::new(corpus);
    if !path.is_dir() {
        eprintln!("error: corpus dir not found: {corpus}");
        return ExitCode::FAILURE;
    }
    eprintln!("corpus : {corpus}\nanalyzing...");
    let a = scs_tool::corpus::analyse(path);
    println!(
        "\nfiles={} units={} attrs={} classes={} includes={}",
        a.files,
        a.units,
        a.attrs,
        a.classes.len(),
        a.includes
    );
    if !a.decoded.is_empty() {
        let parts: Vec<String> = a.decoded.iter().map(|(k, v)| format!("{k}={v}")).collect();
        println!("decoded on read: {}", parts.join("  "));
    }
    if a.parse_errors > 0 {
        println!("parse errors   : {}", a.parse_errors);
    }
    let mut top: Vec<(&String, usize)> = a.classes.iter().map(|(k, v)| (k, v.count)).collect();
    top.sort_by(|x, y| y.1.cmp(&x.1).then_with(|| x.0.cmp(y.0)));
    println!("top unit classes:");
    for (cls, n) in top.iter().take(25) {
        println!("  {n:8}  {cls}");
    }
    ExitCode::SUCCESS
}
