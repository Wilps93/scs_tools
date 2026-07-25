//! Read, unpack and pack SCS Software `.scs` archives, and decode the SII unit
//! files inside them (Euro Truck Simulator 2 / American Truck Simulator).
//!
//! Three container formats are auto-detected from the header — `HashFS` v2
//! (game 1.50+), `HashFS` v1 and plain ZIP — and four SII encodings, which nest:
//! an [`sii::Format::Scsc`] file decrypts to text *or* to binary
//! [`sii::Format::Bsii`], and either may itself be [`sii::Format::Nk3`].
//!
//! ```no_run
//! use scs_tool::{sii, Archive};
//!
//! let mut archive = Archive::open("def.scs")?;
//! archive.build_tree();                      // recover names via CityHash64
//! let raw = archive.read_path("def/city.sii")?;
//! let text = sii::decode(&raw, /* keep_binary */ false)?;
//! println!("{}", String::from_utf8_lossy(&text));
//! # Ok::<(), Box<dyn std::error::Error>>(())
//! ```
//!
//! Reads are positional, so one open archive can be shared across threads; see
//! the `extract` and `digest` commands for how the binary does it.
//!
//! The on-disk formats are documented in `FORMAT.md` at the repository root,
//! and `tests/` exercises the crate against a real game installation.

pub mod archive;
pub mod cityhash;
pub mod corpus;
pub mod ets2;
pub mod gdeflate;
pub mod hashfs1;
pub mod hashfs2;
pub mod sii;
pub mod tobj;
pub mod writer;
pub mod zip;

pub use archive::Archive;

pub use sii::{decode, detect, is_sii, Format};
