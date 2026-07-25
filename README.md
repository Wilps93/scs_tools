# scs_tool — SCS `.scs` archive and SII toolkit

A correct, self-contained reader, extractor and packer for SCS Software `.scs`
archives (Euro Truck Simulator 2 / American Truck Simulator), and for the SII
unit files inside them.

Handles all three container formats — **HashFS v2** (game 1.50+), **HashFS v1**
and **ZIP** — auto-detected from the header, and all four SII encodings —
plain text, `3nK`, `ScsC` and binary `BSII`.

The complete on-disk format is documented in **[FORMAT.md](FORMAT.md)**.

## Building

```sh
cargo build --release        # -> target/release/scs_tool
cargo test
```

Three dependencies, all pure Rust: `aes`, `cbc` and `flate2` (miniz_oxide
backend, so no C toolchain). Everything else — the container formats, CityHash64,
GDeflate, the DDS reconstruction, the SII parser and writer — is in this crate.

## Usage

```sh
scs_tool extract <archive.scs> [dir]   # unpack; textures -> .dds, SII -> text
scs_tool create  <archive.scs> <dir>   # pack a directory into HashFS v2
scs_tool list    <archive.scs>         # resolved file paths
scs_tool info    <archive.scs>         # header and statistics
scs_tool cat     <archive.scs> <path>  # one file to stdout
scs_tool sii     <file.sii> [out.sii]  # decode text / 3nK / ScsC / BSII
scs_tool save    <game.sii> [--game DIR] [--json]   # delivery-log summary
scs_tool detect  <file>...             # report each file's encoding
scs_tool hash    <path>...             # CityHash64 of an archive path
scs_tool digest  <archive.scs>         # per-entry digest of the whole archive

scs_tool extract-sii  <game_dir> [out] # every SII unit from every archive
scs_tool analyze-sii  <corpus_dir>     # structural census of that corpus
```

### Performance

Reads are positional (`pread`/`seek_read`), so one open archive is shared
across threads with no seek cursor to contend over, and `extract` and `digest`
scale across cores. `digest` prints in hash order regardless of thread count,
so its output is reproducible and diffable.

Measured on 12 cores against a retail installation:

| Workload | 1 thread | 12 threads |
|----------|---------:|-----------:|
| `digest def.scs` (66,928 entries) | 2.19 s | **0.72 s** |
| `digest dlc_greece.scs` (10,461 entries, textures) | 6.19 s | **0.96 s** |
| `digest dlc_lines.scs` (2,351 GDeflate textures) | 7.97 s | **1.09 s** |
| `extract dlc_bobcat.scs` (2,278 files) | 2.46 s | **1.03 s** |
| `create` from a 7,523-file tree | 101.6 s | **25.5 s** |

`SCS_TOOL_THREADS=n` pins the worker count; the default is
`available_parallelism()`.

**Thread count never changes the output.** `create` decides the archive layout
after compression, in entry order, so a parallel build is byte-identical to a
serial one; `digest` writes into per-index slots and prints in hash order.
Both are asserted by tests, because a tool used to compare things is worse than
useless if its own output shifts between runs.

Extraction is **byte-exact** for every payload kind:

* `store` (0x00) and `zlib` (0x10) — definitions, models, prefabs, `.sii`, …
* `GDeflate` (0x30) — texture payloads (DEFLATE64, 32-lane)

Texture (`.tobj`) entries are reconstructed into standard **`.dds`** files
(un-padding the D3D12 GPU layout, exact DXGI format) plus a matching `.tobj`
descriptor; `--raw-tobj` keeps the raw payload. File names are recovered from
the directory tree via CityHash64; the few engine-loaded configs listed in no
directory are written under `_orphans/<hash>.<ext>`.

## SII decoding

Unit files come in four encodings, and they nest — an `ScsC` file decrypts to
text *or* to binary `BSII`, and either may itself be `3nK`-encoded. Extraction
unwraps all of them to plain text automatically (`--raw-sii` keeps them as-is),
and `scs_tool sii` does the same for a file already on disk, such as a save.

| Magic | What it is | Module |
|-------|------------|--------|
| `SiiNunit` | plain text | — |
| `3nK\x01`  | byte-wise XOR against a seeded key table | [`src/sii/nk3.rs`](src/sii/nk3.rs) |
| `ScsC`     | AES-256-CBC + zlib (save games) | [`src/sii/scsc.rs`](src/sii/scsc.rs) |
| `BSII`     | binary serialisation, versions 1–3 | [`src/sii/bsii/`](src/sii/bsii/) |

`BSII` is parsed in full — all 34 documented value types — and written back out
as `SiiNunit` text matching SII_Decrypt's output, down to its float and
identifier formatting. The parsed structure is available if you would rather
walk it than re-parse text:

```rust
use scs_tool::sii::{self, bsii};

let raw = std::fs::read("game.sii")?;
let binary = sii::decode(&raw, /* keep_binary */ true)?;
let units = bsii::parse(&binary)?;
for block in units.blocks_named("delivery_log_entry") {
    for (field, value) in units.fields(block).into_iter().flatten() {
        println!("{}: {value:?}", field.name);
    }
}
```

## Save games

`scs_tool save` reads a profile's delivery log and reports on it:

```sh
scs_tool save "…/profiles/<id>/save/1/game.sii"
scs_tool save game.sii --game "…/Euro Truck Simulator 2"   # + cargo breakdowns
scs_tool save game.sii --json                              # machine-readable
```

Passing `--game` reads the `cargo_data` definitions out of the installed
archives, so the trailer-body-type, cargo-group and ADR breakdowns reflect
**that installation's DLC** rather than a table baked into this tool — 484
cargo definitions on the machine this was developed against.

The `params` slot numbers this depends on are community reverse engineering
rather than documented format. They have now been checked against real saves:
across 130 deliveries the revenue and distance slots produce 18–43 currency per
km, and the tests assert that relationship holds rather than merely that the
fields parse.

## Correctness

This implementation was validated against ground truth, not just "it runs".

* **CityHash64 / name recovery** — resolves 627,716 / 627,727 entries (99.998%)
  across every archive in a full installation; the rest are true orphans.
  [`tests/real_archives.rs`](tests/real_archives.rs) additionally asserts that
  every recovered name hashes back to its own entry.
* **GDeflate** — decodes byte-for-byte identical to NVIDIA's compiled libdeflate
  reference on real game textures. The GDeflate/DEFLATE64 discovery (length
  symbol 285 = base 3 + 16 extra bits; offset symbols 30/31) was the key.
* **tobj → .dds** — the D3D12 texel layout was reverse-engineered and verified
  by exact round-trip (un-pad → re-pad reproduces the payload byte-for-byte) on
  ~81,000 textures; the resulting `.dds` files open in standard viewers.
* **BSII** — the worked example from the format specification parses to the
  structure counts and values that document states. All 34 value types
  round-trip, in both the 7-float (v1) and 8-float-with-bias (v2/3) placement
  layouts. Text output was cross-checked against
  [`sii-decode-rs`](https://github.com/fangyi-zhou/sii-decode-rs) over 3,000
  generated files; the only differences are two bugs in that decoder (it drops
  leading zeros from hex floats, where Pascal writes `IntToHex(v, 8)`, and it
  mis-handles the ±1e7 decimal/hex boundary).
* **3nK** — verified on the real `base_cfg` file, and against a byte-at-a-time
  reference for every seed.
* **ScsC / BSII on real saves** — 53 encrypted save files from a profile
  directory decrypt, inflate and serialise to valid `SiiNunit`
  (8.4 MB → 114 MB of text). These formats appear nowhere in a retail
  installation, so this is the only ground truth there is for them.
* **The whole installation** — every archive read end to end: **716,047
  entries across 115 archives, 40.4 GB, zero errors**, in about three minutes.
  Each payload is decompressed and its size checked against the index.
* **Malformed input** — every parser reads bytes it did not write, so
  [`tests/malformed_input.rs`](tests/malformed_input.rs) feeds each of them
  truncations, single-bit flips, headers with nothing behind them, and length
  fields claiming more than the file holds. All must return an error; a panic
  is a bug even on garbage, because a tool that aborts on one bad archive
  cannot sweep an installation.
* **HashFS v1 / ZIP** — neither appears in a modern installation, so
  [`tests/synthetic_archives.rs`](tests/synthetic_archives.rs) builds both by
  hand from the specification (not with this crate's writer, which could share
  a misunderstanding with the reader) and reads them back through the normal
  dispatcher: name recovery, the compressed and stored paths, and a full
  extraction. ZIP reports encryption, Zip64 and multi-disk as errors rather
  than guessing.

### Testing

```sh
cargo test                    # unit + synthetic archives, no game needed
cargo test --release          # + real-archive tests, if a game dir is found
SCS_GAME_DIR=/path/to/game cargo test --release

cargo clippy --all-targets    # clean, with pedantic + nursery + cargo enabled
cargo fmt --check             # clean
cargo doc --no-deps           # clean
cargo +1.74 check             # the declared MSRV really does build
```

The lint level is set in `Cargo.toml` rather than left to whoever runs clippy,
so "it is clean" means the same thing for everyone. `pedantic`, `nursery` and
`cargo` are all on; each exception is listed there with the reason for it.

The debug build keeps arithmetic overflow checks that the release build drops,
so it is worth pointing at real data occasionally: `cargo build` then
`./target/debug/scs_tool digest <archive.scs>`. On a 4,662-entry
texture-heavy archive it finds none and produces output identical to release.

| Suite | What it needs | Covers |
|-------|---------------|--------|
| unit tests (49) | nothing | formats, tables, encodings, edge cases |
| [`synthetic_archives.rs`](tests/synthetic_archives.rs) (4) | nothing | HashFS v1 and ZIP, built from the spec |
| [`malformed_input.rs`](tests/malformed_input.rs) (6) | nothing | truncated, corrupted and hostile input reaching every parser |
| [`real_archives.rs`](tests/real_archives.rs) (7) | a game install, and a profile if present | HashFS v2 at scale, CityHash, GDeflate, tobj, and `ScsC` saves |
| doc example + [`readme_example.rs`](tests/readme_example.rs) | nothing | the code in this file still compiles |

`SCS_PROFILE_DIR` points the save tests at a profile directory; they default to
`Documents/Euro Truck Simulator 2` and skip if it is absent.

[`tests/real_archives.rs`](tests/real_archives.rs) exercises the library
against a real installation: it indexes every archive, reads payloads from the
small ones, checks name recovery, decodes the `3nK` config and reconstructs
real GDeflate textures. It **skips itself** when no game directory is present,
so a checkout without the game still gets a green `cargo test`.

## Notes

* Reconstructed DDS geometry, DXGI format and texel bytes are all exact. The
  `.tobj` sampler state (filter/addressing) uses engine defaults, since it is
  not stored in a round-trippable form.
* Packing writes HashFS v2 with zlib or store. Textures are packed as ordinary
  files — the combined tobj+texel object needs a GDeflate *encoder*, which this
  does not have — so include the `.dds` files themselves.
* A retail installation contains no `BSII` or `ScsC` at all — 165,559 text SII
  units and exactly one `3nK` file. Both live in save games, which is why
  [`tests/real_archives.rs`](tests/real_archives.rs) looks for a profile
  directory as well as a game one. Unknown value types raise with the offset
  and type id rather than guessing.
* Packing writes zlib or store only, so an archive this tool creates is larger
  than one the game ships. Both are valid HashFS v2.

## History

This started as a Python implementation and was rewritten in Rust. During the
rewrite both were run over the same inputs and required to agree byte for byte,
which caught four real bugs — including the Python side applying the BSII
placement bias in double precision where the reference stores it back into a
`Single`, and a test classifier that had been silently absorbing that bug into
its "expected difference" bucket. The Python is gone; the Rust is the only
implementation.

## License

MIT — see [LICENSE](LICENSE). This project ports/derives from several upstream
works (NVIDIA libdeflate, Google CityHash, Archive::SCS, SII_Decrypt,
ConverterPIX, …); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Not
affiliated with SCS Software; an interoperability tool for reading files you own.
