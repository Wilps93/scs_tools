# scs_tool — Rust port

A rewrite of the Python implementation in the parent directory. **In progress**:
the SII half is done and verified, the archive half is not yet ported.

| Area | Rust | Python |
|------|------|--------|
| `3nK` obfuscated SII | ✅ [`src/sii/nk3.rs`](src/sii/nk3.rs) | ✅ |
| `ScsC` AES-256-CBC + zlib | ✅ [`src/sii/scsc.rs`](src/sii/scsc.rs) | ✅ |
| `BSII` binary SII v1/2/3 → text | ✅ [`src/sii/bsii/`](src/sii/bsii/) | ✅ |
| Layered decode / sniffing | ✅ [`src/sii/mod.rs`](src/sii/mod.rs) | ✅ |
| CityHash64 (SCS variant) | ✅ [`src/cityhash.rs`](src/cityhash.rs) | ✅ |
| HashFS v2 / v1 / ZIP reading | ❌ | ✅ |
| GDeflate / DEFLATE64 | ❌ | ✅ |
| `tobj` → `.dds` | ❌ | ✅ |
| HashFS v2 writing | ❌ | ✅ |
| Save-game analysis | ❌ | ✅ |

Until the port is complete, use the Python tool for archives and either for SII.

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
scs_tool sii <file.sii> [out.sii]   # decode text / 3nK / ScsC / BSII to text
scs_tool detect <file>...           # report each file's encoding
scs_tool hash <path>...             # CityHash64 of an archive path
```

## Verification

`cargo test` covers the format specification's worked BSII example, the 3nK key
schedule against its defining expression, a known `ScsC` payload, identifier
rendering, and CityHash64 vectors spanning every length bucket.

The stronger check is [`../tests/conformance_rust.py`](../tests/conformance_rust.py),
which generates random BSII files — all 34 value types, versions 1/2/3, plain
and wrapped in `3nK` and `ScsC` — and requires the Rust and Python output to be
**byte-identical**. Not "identical modulo known differences": any divergence is
a bug in one of them.

```sh
cargo build --release
python ../tests/conformance_rust.py 300
```

That harness earned its keep immediately. It found that the Python
implementation was applying the placement bias in double precision where the
Pascal reference stores the result back into a `Single`, so the two disagreed
on most large placement values — a bug the existing differential test against
a third-party decoder had been silently absorbing into its "expected
divergence" bucket. Two independent ports catch what one does not.
