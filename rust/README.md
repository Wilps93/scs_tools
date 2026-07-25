# scs_tool — Rust port

A rewrite of the Python implementation in the parent directory. **Feature
complete**: every module is ported and cross-checked against the original.

| Area | Module |
|------|--------|
| `3nK` obfuscated SII | [`src/sii/nk3.rs`](src/sii/nk3.rs) |
| `ScsC` AES-256-CBC + zlib | [`src/sii/scsc.rs`](src/sii/scsc.rs) |
| `BSII` binary SII v1/2/3 → text | [`src/sii/bsii/`](src/sii/bsii/) |
| Layered decode / sniffing | [`src/sii/mod.rs`](src/sii/mod.rs) |
| CityHash64 (SCS variant) | [`src/cityhash.rs`](src/cityhash.rs) |
| GDeflate / DEFLATE64 | [`src/gdeflate.rs`](src/gdeflate.rs) |
| HashFS v2 / v1 / ZIP reading | [`src/hashfs2.rs`](src/hashfs2.rs), [`src/hashfs1.rs`](src/hashfs1.rs), [`src/zip.rs`](src/zip.rs) |
| Container dispatch | [`src/archive.rs`](src/archive.rs) |
| `tobj` → `.dds` | [`src/tobj.rs`](src/tobj.rs) |
| HashFS v2 writing | [`src/writer.rs`](src/writer.rs) |
| Save-game analysis | [`src/ets2.rs`](src/ets2.rs) |

The one thing deliberately **not** ported is the pure-Python AES fallback: this
crate uses the `aes` crate, so there is no need for a hand-written cipher or the
`ctypes` backend-selection machinery that went with it.

## Building

```sh
cargo build --release        # -> target/release/scs_tool
cargo test
```

Three dependencies, all pure Rust: `aes`, `cbc` and `flate2` (miniz_oxide
backend, no C toolchain). Everything else — the formats, CityHash, the text
writer — is in this crate.

`vendor/` and `.cargo/config.toml` are a local workaround for an environment
where crates.io downloads are unreliable; both are gitignored and a normal
networked `cargo build` does not need them.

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
scs_tool digest  <archive.scs>         # per-entry digest, for conformance
```

## Verification

`cargo test` covers the format specification's worked BSII example, the 3nK key
schedule against its defining expression, a known `ScsC` payload, identifier
rendering, and CityHash64 vectors spanning every length bucket.

The stronger checks are the conformance harnesses, which run both
implementations over the same input and require identical output. Not
"identical modulo known differences" the way the third-party differential test
has to be — here any divergence is a bug in one of them.

```sh
cargo build --release
python ../tests/conformance_rust.py 300      # random BSII, all 34 types, v1/2/3
python ../tests/conformance_archive.py       # per-entry digests, real archives
python ../tests/conformance_extract.py       # whole extracted trees
python ../tests/conformance_save.py          # save analysis, report and JSON
python ../tests/conformance_create.py        # each writer, read by both readers
```

Measured agreement:

* **300/300** random BSII files byte-identical, plain and wrapped in `3nK` and
  `ScsC`.
* **98,807** entries across ten real archives read identically, including the
  GDeflate texture payloads in `dlc_lines` (2,351 of them), `dlc_greece` and
  `dlc_polar`.
* **2,777** extracted files byte-identical, covering tobj → `.dds`
  reconstruction, `.tobj` sidecars, orphan naming and SII decoding.
* Save reports and JSON identical, with and without cargo metadata read from
  the installed game.
* Each writer's archives read correctly by the other reader. The archives are
  *not* byte-identical and are not meant to be: miniz_oxide and zlib emit
  different, equally valid deflate streams.

These harnesses have earned their keep four times over. They found:

1. Python applying the placement bias in double precision where the Pascal
   reference stores the result back into a `Single` — the two disagreed on most
   large placement values.
2. The `fuzz_bsii.py` classifier silently absorbing that bug into its "expected
   divergence" bucket, because a precision difference has the same shape as the
   1e7 formatting rule it was written to excuse.
3. `Counter.most_common` breaking ties by insertion order, so cargo and company
   rankings depended on the order deliveries appeared in the log rather than on
   the data. Both now sort ties by name.
4. A rounding difference in the report: `{:.0}` breaks ties to even, `f64::round`
   breaks them away from zero, and a total landing on exactly `.5` printed
   differently.

Two independent implementations catch what one does not.
