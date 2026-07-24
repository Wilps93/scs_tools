# scs_tool — SCS `.scs` parser / unpacker

A correct, self-contained, pure-Python reader and extractor for SCS Software
`.scs` archives (Euro Truck Simulator 2 / American Truck Simulator). Handles all
three container formats — **HashFS v2** (game 1.50+), **HashFS v1**, and **ZIP**
— auto-detected from the header. No third-party packages required (stdlib only).

The complete on-disk format is documented in **[FORMAT.md](FORMAT.md)**.

## Files

| File | Purpose |
|------|---------|
| [`scs.py`](scs.py) | **Unified tool** — `extract` / `create` / `list` / `info` / `cat` |
| [`writer.py`](writer.py) | HashFS v2 archive writer (packing) |
| [`build_exe.py`](build_exe.py) | Build the standalone `scs_tool.exe` (PyInstaller) |
| [`scs_packer.py`](scs_packer.py) | SCS *Game Archive Packer* `-root` interface (alias) |
| [`scs_extractor.py`](scs_extractor.py) | Dead-simple one-shot unpacker (alias) |
| [`archive.py`](archive.py) | `open_archive()` — sniffs & dispatches v2 / v1 / ZIP |
| [`hashfs2.py`](hashfs2.py) | HashFS v2 parser + reader (header, indices, name tree, extraction) |
| [`hashfs1.py`](hashfs1.py) | HashFS v1 parser + reader |
| [`cityhash.py`](cityhash.py) | Exact CityHash64 (the SCS variant) for path hashing |
| [`gdeflate.py`](gdeflate.py) | Pure-Python GDeflate/DEFLATE64 decoder for texture payloads |
| [`tobj.py`](tobj.py) | tobj texture → standard `.dds` + `.tobj` reconstruction |
| [`sii.py`](sii.py) | **SII front end** — sniffs the encoding and unwraps to text |
| [`sii3nk.py`](sii3nk.py) | `3nK` XOR-obfuscated SII |
| [`scsc.py`](scsc.py) | `ScsC` AES-256-CBC + zlib container (save games) |
| [`bsii.py`](bsii.py) | `BSII` binary SII (v1/2/3) → textual `SiiNunit` |
| [`aes.py`](aes.py) | Pure-Python AES-256-CBC decryption for `ScsC` |
| [`FORMAT.md`](FORMAT.md) | Full binary-format specification |
| `scs_gdeflate.dll` | *(optional)* native GDeflate accelerator; auto-detected |
| `tests/` | Validation scripts |

## Usage

**One unified tool — unpack *and* pack.** Grab the standalone
**`scs_tool.exe`** (Windows, no Python needed) from the
[Releases](../../releases) page, or run `scs.py` with Python:

```sh
scs_tool extract archive.scs [out_dir]        # unpack (default: <name>_extracted/)
scs_tool create  archive.scs src_dir          # pack a dir into a HashFS v2 .scs
scs_tool create  archive.scs src_dir --nocompress
scs_tool list    archive.scs [--all]          # list file paths (--all: + orphans)
scs_tool info    archive.scs                  # header + statistics
scs_tool cat     archive.scs def/city.sii     # one file to stdout
scs_tool sii     game.sii [out.sii]           # decode a standalone SII file
```
(With Python, use `python scs.py <command> ...`.)

Build the exe yourself — it auto-installs its one build dependency and bundles
the native accelerator:

```sh
python build_exe.py            # -> dist/scs_tool.exe
```

Also available: [`scs_packer.py`](scs_packer.py) (SCS *Game Archive Packer*
`-root` interface) and [`scs_extractor.py`](scs_extractor.py) (dead-simple
one-shot unpacker) — thin wrappers over the same code.

Extraction is **byte-exact** for every payload kind:

* `store` (0x00) and `zlib` (0x10) — definitions, models, prefabs, `.sii`, etc.
* `GDeflate` (0x30) — texture payloads (DEFLATE64, 32-lane).

Texture (`.tobj`) entries are reconstructed into standard **`.dds`** files
(un-padding the D3D12 GPU layout, exact DXGI format) plus a matching `.tobj`
descriptor; pass `--raw-tobj` to keep the raw payload. File names are
recovered from the directory tree via CityHash64; the few engine-loaded configs
listed in no directory are written under `_orphans/<hash>.<ext>`.

### SII decoding

Unit files show up in four encodings, and they nest — an `ScsC` file decrypts to
text *or* to binary `BSII`, and either may itself be `3nK`-encoded. Extraction
unwraps all of them to plain text automatically (`--raw-sii` keeps them as-is),
and `scs_tool sii` does the same for a file you already have on disk, such as a
save game:

| Magic | What it is | Handled by |
|-------|------------|-----------|
| `SiiNunit` | plain text | — |
| `3nK\x01`  | byte-wise XOR against a seeded key table | [`sii3nk.py`](sii3nk.py) |
| `ScsC`     | AES-256-CBC + zlib (save games) | [`scsc.py`](scsc.py) |
| `BSII`     | binary serialisation, versions 1–3 | [`bsii.py`](bsii.py) |

`BSII` is parsed in full — all 34 documented value types — and written back out
as `SiiNunit` text matching SII_Decrypt's output, down to its float and
identifier formatting. `bsii.parse()` also hands back the structure if you would
rather walk it than re-parse text:

```python
import sii, bsii
units = bsii.parse(sii.decode(open("game.sii", "rb").read(), keep_binary=True))
for block in units.blocks_named("delivery_log_entry"):
    print({f.name: v for f, v in units.fields(block)})
```

AES is implemented in pure Python (~0.8 MB/s), so there is still no required
dependency; if `cryptography` or `pycryptodome` happens to be installed it is
picked up automatically for a ~100× speedup.

### Optional native accelerator

GDeflate texture decoding runs in pure Python (~5 MB/s) by default. If a
`scs_gdeflate` shared library (built from NVIDIA libdeflate) sits next to the
modules, it is used automatically for a ~50× speedup (~270 MB/s) — byte-identical
output, with the pure-Python path as fallback.

## Correctness

This implementation was validated against ground truth, not just "it runs":

* **CityHash64 / name recovery** — resolves **627,716 / 627,727** entries
  (99.998%) across all archives in this installation; the rest are true
  orphans. Byte-exact extraction verified on thousands of files.
* **GDeflate** — decodes **byte-for-byte identical** to NVIDIA's compiled
  libdeflate reference (`libdeflate_gdeflate_decompress`) on real game textures;
  117/117 sampled textures across several DLCs decode to their exact declared
  size. The GDeflate/DEFLATE64 discovery (length symbol 285 = base 3 + 16 extra
  bits; offset symbols 30/31) was the key to correctness.
* **tobj → .dds** — the D3D12 texel layout was reverse-engineered and verified
  by **exact round-trip** (un-pad → re-pad reproduces the payload byte-for-byte)
  on ~81 000 textures; the resulting `.dds` files open in Pillow.
* **Texture DXGI format** — the exact per-code format map (BC7/BC5/BC4/BC1/
  R8G8B8A8/R8) was verified by a decode-coherence test: the correct format
  decodes to a smooth image, wrong ones to noise (e.g. `(3,5)` decodes cleanly
  only as BC5, meanRGB (127,127,0) = a normal map).
* **3nK decode** — verified on the real `base_cfg` file → valid `SiiNunit`
  text, and against a straight byte-at-a-time reference for every seed.
* **BSII** — the worked example from the format specification parses to the
  structure counts and values that document states, and prints the identifiers
  its reference tests expect. All 34 value types round-trip through a generated
  file covering each one, in both the 7-float (v1) and 8-float-with-bias (v2/3)
  placement layouts.
* **AES-256-CBC** — the pure-Python implementation reproduces the FIPS-197
  single-block vectors for all three key sizes and the four-block NIST
  SP 800-38A CBC chain, and agrees byte for byte with the optional native
  backends.
* **ScsC** — decrypt + inflate verified on fixtures built with the published
  game key, wrapping both text and `BSII` payloads; a wrong key is reported
  rather than returning garbage.
* **HashFS v1 / ZIP** — v1 implemented from the reference spec and validated on
  a synthesized archive; ZIP via `zipfile`.
* **Core DEFLATE machinery** — cross-checked against `zlib`.

## Notes

* Reconstructed DDS geometry, DXGI format, and texel bytes are all exact and
  open in standard viewers. The `.tobj` sampler state (filter/addressing) uses
  engine defaults, since it is not stored in a round-trippable form.
* A handful of engine-internal SII units are loaded by a hard-coded path listed
  in no directory; known ones are resolved (see `KNOWN_FILES`), the rest are
  extracted by hash under `_orphans/`.

## Validation

Tested against a full retail install: **112 archives, 585,153 entries,
165 GB uncompressed, 132,310 textures → DDS, 0 errors.** The `tests/` scripts
validate CityHash, the DEFLATE core (vs `zlib`), GDeflate (byte-identical to
NVIDIA's reference), tobj round-trip, and a full-archive extraction pass; the
data-driven ones expect a local ETS2/ATS install.

## License

MIT — see [LICENSE](LICENSE). This project ports/derives from several upstream
works (NVIDIA libdeflate, Google CityHash, Archive::SCS, ConverterPIX, …); see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Not affiliated with SCS
Software; an interoperability tool for reading files you own.
