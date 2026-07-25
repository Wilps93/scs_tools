//! Reader for SCS Software `.scs` archives and the SII unit files inside them
//! (Euro Truck Simulator 2 / American Truck Simulator).
//!
//! The on-disk formats are documented in `FORMAT.md` at the repository root.
//!
//! This is a Rust port of the Python implementation that lives alongside it.
//! While the port is in progress the two are cross-checked against each other:
//! `tests/conformance.rs` runs both over the same corpora and requires
//! byte-identical output.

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
