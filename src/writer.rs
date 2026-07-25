//! HashFS **version 2** writer — build a `.scs` from a directory tree.
//!
//! Produces a structurally correct v2 archive: files and directory listings,
//! each payload zlib-compressed or stored, with the entry table (index 1) and
//! metadata table (index 2) laid out as `FORMAT.md` describes.
//!
//! ```text
//! header (0x34, padded to 0x60)
//! payloads (each 16-byte aligned)
//! zlib(index1) (16-byte aligned)
//! zlib(index2)
//! ```
//!
//! Compression is plain zlib (`0x10`) or store (`0x00`). Textures are packed as
//! ordinary files — the combined tobj+texel object with GDeflate re-tiling
//! would need a GDeflate *encoder*, which this does not have, so include the
//! `.dds` files themselves. That matches the reference Perl writer and what the
//! game accepts through its backward-compatible paths.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::fs;
use std::io::Write;
use std::path::Path;

use crate::cityhash::cityhash64;

pub const MAGIC: &[u8; 4] = b"SCS#";
pub const DATA_START: u64 = 0x60;
pub const KIND_FILE: u8 = 0x80;
pub const KIND_DIR: u8 = 0x81;
pub const COMP_NONE: u8 = 0x00;
pub const COMP_ZLIB: u8 = 0x10;
/// Both size fields in a v2 data part are 24 bits wide.
pub const MAX_ENTRY_SIZE: usize = 0xFF_FFFF;

/// A directory listing stores each name's length in one byte.
pub const MAX_NAME_LEN: usize = u8::MAX as usize;

#[derive(Debug)]
pub enum Error {
    Io(std::io::Error),
    NotADirectory(String),
    TooLarge { name: String, size: usize },
    NameTooLong { name: String, len: usize },
    TooManyEntries { dir: String, count: usize },
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Io(e) => write!(f, "{e}"),
            Error::NotADirectory(p) => write!(f, "not a directory: {p}"),
            Error::TooLarge { name, size } => write!(
                f,
                "entry {name:?} is {size} bytes, over the {MAX_ENTRY_SIZE} \
                 limit of the 24-bit v2 size fields"
            ),
            Error::NameTooLong { name, len } => write!(
                f,
                "name {name:?} is {len} bytes, over the {MAX_NAME_LEN} a \
                 directory listing can record"
            ),
            Error::TooManyEntries { dir, count } => write!(
                f,
                "directory {dir:?} holds {count} entries, more than a listing \
                 can count"
            ),
        }
    }
}

impl std::error::Error for Error {}

impl From<std::io::Error> for Error {
    fn from(e: std::io::Error) -> Self {
        Error::Io(e)
    }
}

/// What `create` wrote.
#[derive(Debug, Clone, Copy)]
pub struct Summary {
    pub entries: usize,
    pub files: usize,
}

#[derive(Default)]
struct DirChildren {
    subdirs: BTreeSet<String>,
    files: BTreeSet<String>,
}

/// Archive path -> where the file lives on disk.
type FileMap = BTreeMap<String, std::path::PathBuf>;
/// Archive directory path -> what it contains.
type DirMap = BTreeMap<String, DirChildren>;

/// Walk `root` into a file list and a per-directory child listing.
fn collect(root: &Path) -> Result<(FileMap, DirMap), Error> {
    let mut files = BTreeMap::new();
    let mut children: BTreeMap<String, DirChildren> = BTreeMap::new();
    children.entry(String::new()).or_default();

    fn ensure(children: &mut DirMap, dir: &str) {
        if children.contains_key(dir) {
            return;
        }
        children.entry(dir.to_string()).or_default();
        let (parent, name) = match dir.rfind('/') {
            Some(i) => (&dir[..i], &dir[i + 1..]),
            None => ("", dir),
        };
        ensure(children, parent);
        children
            .get_mut(parent)
            .expect("just ensured")
            .subdirs
            .insert(name.to_string());
    }

    fn walk(
        root: &Path,
        dir: &Path,
        files: &mut FileMap,
        children: &mut DirMap,
    ) -> Result<(), Error> {
        let rel = dir
            .strip_prefix(root)
            .unwrap_or(dir)
            .to_string_lossy()
            .replace('\\', "/");
        let rel = if rel == "." { String::new() } else { rel };
        ensure(children, &rel);
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let path = entry.path();
            let name = entry.file_name().to_string_lossy().into_owned();
            if path.is_dir() {
                walk(root, &path, files, children)?;
            } else {
                let fpath = if rel.is_empty() {
                    name.clone()
                } else {
                    format!("{rel}/{name}")
                };
                children
                    .get_mut(&rel)
                    .expect("ensured above")
                    .files
                    .insert(name);
                files.insert(fpath, path);
            }
        }
        Ok(())
    }

    walk(root, root, &mut files, &mut children)?;
    Ok((files, children))
}

/// Serialise a v2 directory listing: `u32 count`, `u8 name_len[count]`, names.
/// Subdirectory names carry a leading `/`.
///
/// The length is a single byte, so a name over [`MAX_NAME_LEN`] cannot be
/// represented at all. Truncating it would produce an archive that reads back
/// with every following name in that directory shifted, so this refuses
/// instead.
fn dir_listing(dir: &str, children: &DirChildren) -> Result<Vec<u8>, Error> {
    let items: Vec<String> = children
        .subdirs
        .iter()
        .map(|d| format!("/{d}"))
        .chain(children.files.iter().cloned())
        .collect();
    let mut out = Vec::new();
    out.extend_from_slice(
        &u32::try_from(items.len())
            .map_err(|_| Error::TooManyEntries {
                dir: dir.to_string(),
                count: items.len(),
            })?
            .to_le_bytes(),
    );
    for item in &items {
        out.push(u8::try_from(item.len()).map_err(|_| Error::NameTooLong {
            name: item.trim_start_matches('/').to_string(),
            len: item.len(),
        })?);
    }
    for item in &items {
        out.extend_from_slice(item.as_bytes());
    }
    Ok(out)
}

struct Staged {
    name: String,
    hash: u64,
    flags1: u16,
    kind: u8,
    usize_bytes: usize,
    stored: Vec<u8>,
    comp: u8,
    offset: u64,
    pad: usize,
    meta_index: u32,
}

/// Create a HashFS v2 archive at `archive_path` from the directory `root`.
pub fn create(archive_path: &Path, root: &Path, compress: bool) -> Result<Summary, Error> {
    if !root.is_dir() {
        return Err(Error::NotADirectory(root.display().to_string()));
    }
    let (files, children) = collect(root)?;

    let mut entries: Vec<Staged> = Vec::with_capacity(files.len() + children.len());
    for (dpath, kids) in &children {
        entries.push(Staged {
            name: dpath.clone(),
            hash: cityhash64(dpath.as_bytes()),
            flags1: 1,
            kind: KIND_DIR,
            usize_bytes: 0,
            stored: dir_listing(dpath, kids)?,
            comp: COMP_NONE,
            offset: 0,
            pad: 0,
            meta_index: 0,
        });
    }
    for (fpath, abspath) in &files {
        entries.push(Staged {
            name: fpath.clone(),
            hash: cityhash64(fpath.as_bytes()),
            flags1: 0,
            kind: KIND_FILE,
            usize_bytes: 0,
            stored: fs::read(abspath)?,
            comp: COMP_NONE,
            offset: 0,
            pad: 0,
            meta_index: 0,
        });
    }

    // Compress the payloads.  Deflate dominates the cost of packing and each
    // entry is independent, so this runs across cores; the layout that follows
    // stays sequential because offsets depend on the order.
    compress_all(&mut entries, compress)?;

    // Lay the payloads out 16-byte aligned after the header.
    let mut offset = 0u64;
    for e in &mut entries {
        e.offset = offset;
        e.pad = (16 - e.stored.len() % 16) % 16;
        offset += (e.stored.len() + e.pad) as u64;
    }

    let start1 = DATA_START + offset;

    // Index 2 in entry order; index 1 refers to it by word offset.
    let mut index2: Vec<u8> = Vec::with_capacity(entries.len() * 20);
    for e in &mut entries {
        let meta_index = (index2.len() / 4) as u32;
        let part_off = meta_index + 1; // the data header follows its descriptor
        let block = ((DATA_START + e.offset) / 16) as u32;
        let zs = e.stored.len() as u32;
        let us = e.usize_bytes as u32;
        // 4-byte part descriptor
        index2.extend_from_slice(&(part_off as u16).to_le_bytes());
        index2.push(((part_off >> 16) & 0xFF) as u8);
        index2.push(e.kind);
        // 16-byte data-part header
        index2.extend_from_slice(&(zs as u16).to_le_bytes());
        index2.push(((zs >> 16) & 0xFF) as u8);
        index2.push(e.comp);
        index2.extend_from_slice(&(us as u16).to_le_bytes());
        index2.push(((us >> 16) & 0xFF) as u8);
        index2.push(0);
        index2.extend_from_slice(&0u32.to_le_bytes());
        index2.extend_from_slice(&block.to_le_bytes());
        e.meta_index = meta_index;
    }

    // Index 1, sorted by hash.
    let mut by_hash: Vec<&Staged> = entries.iter().collect();
    by_hash.sort_by_key(|e| e.hash);
    let mut index1: Vec<u8> = Vec::with_capacity(by_hash.len() * 16);
    for e in &by_hash {
        index1.extend_from_slice(&e.hash.to_le_bytes());
        index1.extend_from_slice(&e.meta_index.to_le_bytes());
        index1.extend_from_slice(&1u16.to_le_bytes()); // one part each
        index1.extend_from_slice(&e.flags1.to_le_bytes());
    }

    let zi1 = deflate(&index1);
    let pad1 = (16 - zi1.len() % 16) % 16;
    let start2 = start1 + (zi1.len() + pad1) as u64;
    let zi2 = deflate(&index2);

    let mut header = Vec::with_capacity(0x34);
    header.extend_from_slice(MAGIC);
    header.extend_from_slice(&2u16.to_le_bytes()); // version
    header.extend_from_slice(&0u16.to_le_bytes()); // salt
    header.extend_from_slice(b"CITY");
    header.extend_from_slice(&(entries.len() as u32).to_le_bytes());
    header.extend_from_slice(&(zi1.len() as u32).to_le_bytes());
    header.extend_from_slice(&((index2.len() / 4) as u32).to_le_bytes());
    header.extend_from_slice(&(zi2.len() as u32).to_le_bytes());
    header.extend_from_slice(&start1.to_le_bytes());
    header.extend_from_slice(&start2.to_le_bytes());
    header.extend_from_slice(&0u64.to_le_bytes()); // security offset

    let mut out = std::io::BufWriter::new(fs::File::create(archive_path)?);
    out.write_all(&header)?;
    out.write_all(&vec![0u8; DATA_START as usize - header.len()])?;
    for e in &entries {
        out.write_all(&e.stored)?;
        out.write_all(&vec![0u8; e.pad])?;
    }
    out.write_all(&zi1)?;
    out.write_all(&vec![0u8; pad1])?;
    out.write_all(&zi2)?;
    out.flush()?;

    Ok(Summary {
        entries: entries.len(),
        files: files.len(),
    })
}

/// How many threads to compress with.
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

/// Compress every staged payload in place, in parallel.
///
/// A payload is kept uncompressed when deflate does not actually shrink it,
/// which is common for the small directory listings and for already-compressed
/// assets like `.dds` and `.ogg`.
fn compress_all(entries: &mut [Staged], compress: bool) -> Result<(), Error> {
    let threads = worker_count().min(entries.len().max(1));
    if threads <= 1 {
        for e in entries.iter_mut() {
            compress_one(e, compress)?;
        }
        return Ok(());
    }

    let next = std::sync::atomic::AtomicUsize::new(0);
    let failure: std::sync::Mutex<Option<Error>> = std::sync::Mutex::new(None);
    {
        // Each slot is touched by exactly one worker; the lock is only held
        // long enough to hand the slot over, not for the deflate itself.
        let mut slots: Vec<&mut Staged> = entries.iter_mut().collect();
        let slots = std::sync::Mutex::new(&mut slots);
        std::thread::scope(|scope| {
            for _ in 0..threads {
                scope.spawn(|| loop {
                    let i = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                    let raw = {
                        let mut guard = slots.lock().expect("slot mutex");
                        let Some(slot) = guard.get_mut(i) else { break };
                        std::mem::take(&mut slot.stored)
                    };
                    let len = raw.len();
                    let (stored, comp) = if compress && !raw.is_empty() {
                        let z = deflate(&raw);
                        if z.len() < raw.len() {
                            (z, COMP_ZLIB)
                        } else {
                            (raw, COMP_NONE)
                        }
                    } else {
                        (raw, COMP_NONE)
                    };
                    let mut guard = slots.lock().expect("slot mutex");
                    let slot = &mut guard[i];
                    if len > MAX_ENTRY_SIZE || stored.len() > MAX_ENTRY_SIZE {
                        let mut f = failure.lock().expect("failure mutex");
                        if f.is_none() {
                            *f = Some(Error::TooLarge {
                                name: slot.name.clone(),
                                size: len.max(stored.len()),
                            });
                        }
                        // Keep going: the error is reported once the scope ends.
                    }
                    slot.usize_bytes = len;
                    slot.stored = stored;
                    slot.comp = comp;
                });
            }
        });
    }
    match failure.into_inner().expect("failure mutex") {
        Some(e) => Err(e),
        None => Ok(()),
    }
}

fn compress_one(e: &mut Staged, compress: bool) -> Result<(), Error> {
    let raw = std::mem::take(&mut e.stored);
    e.usize_bytes = raw.len();
    let (stored, comp) = if compress && !raw.is_empty() {
        let z = deflate(&raw);
        if z.len() < raw.len() {
            (z, COMP_ZLIB)
        } else {
            (raw, COMP_NONE)
        }
    } else {
        (raw, COMP_NONE)
    };
    if e.usize_bytes > MAX_ENTRY_SIZE || stored.len() > MAX_ENTRY_SIZE {
        return Err(Error::TooLarge {
            name: e.name.clone(),
            size: e.usize_bytes.max(stored.len()),
        });
    }
    e.stored = stored;
    e.comp = comp;
    Ok(())
}

fn deflate(data: &[u8]) -> Vec<u8> {
    use flate2::write::ZlibEncoder;
    use flate2::Compression;
    let mut e = ZlibEncoder::new(Vec::new(), Compression::best());
    e.write_all(data).expect("writing to a Vec cannot fail");
    e.finish().expect("finishing a Vec encoder cannot fail")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn serialises_a_directory_listing() {
        let mut c = DirChildren::default();
        c.subdirs.insert("def".into());
        c.files.insert("version.txt".into());
        let out = dir_listing("", &c).expect("short names always fit");
        assert_eq!(u32::from_le_bytes(out[..4].try_into().unwrap()), 2);
        assert_eq!(&out[4..6], &[4, 11]); // "/def", "version.txt"
        assert_eq!(&out[6..], b"/defversion.txt");
    }

    #[test]
    fn round_trips_a_tree_through_the_reader() {
        use crate::hashfs2::HashFsV2;

        let base = std::env::temp_dir().join("scs_tool_writer_test");
        let _ = fs::remove_dir_all(&base);
        let src = base.join("src");
        fs::create_dir_all(src.join("def/city")).unwrap();
        fs::create_dir_all(src.join("material")).unwrap();

        let contents: &[(&str, Vec<u8>)] = &[
            ("manifest.sii", b"SiiNunit{ }\n".to_vec()),
            ("def/city/berlin.sii", b"city data ".repeat(500)),
            ("def/city/a.sui", b"abc".to_vec()),
            ("material/x.mat", (0..=255u8).cycle().take(5000).collect()),
            ("empty.txt", Vec::new()),
        ];
        for (rel, data) in contents {
            fs::write(
                src.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR)),
                data,
            )
            .unwrap();
        }

        let archive = base.join("out.scs");
        let summary = create(&archive, &src, true).unwrap();
        assert_eq!(summary.files, contents.len());

        let mut fs2 = HashFsV2::open(&archive).unwrap();
        let tree = fs2.build_tree();
        assert_eq!(tree.unresolved, 0, "every entry should be reachable");
        for (rel, data) in contents {
            assert_eq!(&fs2.read_path(rel).unwrap(), data, "{rel}");
        }
        let mut files = tree.files.clone();
        files.sort();
        let mut want: Vec<String> = contents.iter().map(|(r, _)| r.to_string()).collect();
        want.sort();
        assert_eq!(files, want);

        let _ = fs::remove_dir_all(&base);
    }

    /// Threading must not change a byte of the output: the layout is decided
    /// after compression, in entry order, precisely so that it cannot.
    #[test]
    fn parallel_and_serial_writers_agree() {
        let base = std::env::temp_dir().join("scs_tool_writer_parallel");
        let _ = fs::remove_dir_all(&base);
        let src = base.join("src");
        fs::create_dir_all(src.join("def/city")).unwrap();

        // Enough entries, and enough variety in how well they compress, that
        // the workers finish out of order.
        for i in 0..200 {
            let body: Vec<u8> = match i % 3 {
                0 => format!("city data {i} ").repeat(300).into_bytes(),
                1 => (0..=255u8).cycle().take(1000 + i * 7).collect(),
                _ => Vec::new(),
            };
            fs::write(src.join(format!("def/city/f{i:03}.sii")), body).unwrap();
        }

        let parallel = base.join("parallel.scs");
        let serial = base.join("serial.scs");
        create(&parallel, &src, true).unwrap();
        std::env::set_var("SCS_TOOL_THREADS", "1");
        create(&serial, &src, true).unwrap();
        std::env::remove_var("SCS_TOOL_THREADS");

        assert_eq!(
            fs::read(&parallel).unwrap(),
            fs::read(&serial).unwrap(),
            "the writer must not depend on thread count"
        );

        // And the result is still readable, not just reproducible.
        let mut back = crate::hashfs2::HashFsV2::open(&parallel).unwrap();
        assert_eq!(back.build_tree().files.len(), 200);
        assert_eq!(
            back.read_path("def/city/f000.sii").unwrap(),
            fs::read(src.join("def/city/f000.sii")).unwrap()
        );

        let _ = fs::remove_dir_all(&base);
    }

    /// A directory listing records each name's length in one byte, so a longer
    /// name cannot be written.  Truncating it silently produced an archive
    /// whose listing decoded with every later name in that directory shifted,
    /// which is far worse than refusing.
    #[test]
    fn refuses_a_name_longer_than_a_listing_can_record() {
        let base = std::env::temp_dir().join("scs_tool_writer_longname");
        let _ = fs::remove_dir_all(&base);
        let src = base.join("src");
        fs::create_dir_all(&src).unwrap();

        // 255 bytes is the longest a listing can describe; 256 is not.
        let ok_name = format!("{}.sii", "a".repeat(MAX_NAME_LEN - 4));
        assert_eq!(ok_name.len(), MAX_NAME_LEN);
        fs::write(src.join(&ok_name), b"fits").unwrap();
        create(&base.join("ok.scs"), &src, true).expect("255 bytes must pack");

        let long_name = format!("{}.sii", "a".repeat(MAX_NAME_LEN - 3));
        assert_eq!(long_name.len(), MAX_NAME_LEN + 1);
        // Some filesystems reject the name themselves; only assert our own
        // behaviour when the write actually succeeded.
        if fs::write(src.join(&long_name), b"does not fit").is_ok() {
            match create(&base.join("long.scs"), &src, true) {
                Err(Error::NameTooLong { len, .. }) => assert_eq!(len, MAX_NAME_LEN + 1),
                Err(e) => panic!("expected NameTooLong, got {e}"),
                Ok(_) => panic!("a 256-byte name cannot be represented but was accepted"),
            }
        }
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn stores_when_compression_does_not_help() {
        let base = std::env::temp_dir().join("scs_tool_writer_store");
        let _ = fs::remove_dir_all(&base);
        let src = base.join("src");
        fs::create_dir_all(&src).unwrap();
        // Four random-ish bytes will not compress below their own length.
        fs::write(src.join("t.bin"), [0x1f, 0x8b, 0x42, 0x99]).unwrap();
        let archive = base.join("out.scs");
        create(&archive, &src, true).unwrap();

        let fs2 = crate::hashfs2::HashFsV2::open(&archive).unwrap();
        let hash = cityhash64(b"t.bin");
        assert_eq!(fs2.entries[&hash].compression, COMP_NONE);
        assert_eq!(fs2.read_path("t.bin").unwrap(), [0x1f, 0x8b, 0x42, 0x99]);
        let _ = fs::remove_dir_all(&base);
    }
}
