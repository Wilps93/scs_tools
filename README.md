# scs_tool — SCS `.scs` parser / unpacker

A correct, self-contained, pure-Python reader and extractor for SCS Software
`.scs` archives (Euro Truck Simulator 2 / American Truck Simulator). Handles all
three container formats — **HashFS v2** (game 1.50+), **HashFS v1**, and **ZIP**
— auto-detected from the header. No third-party packages required (stdlib only).

The complete on-disk format is documented in **[FORMAT.md](FORMAT.md)**.

## Files

| File | Purpose |
|------|---------|
| [`scs_packer.py`](scs_packer.py) | SCS-compatible `extract` / **`create`** CLI |
| [`writer.py`](writer.py) | HashFS v2 archive writer (packing) |
| [`build_exe.py`](build_exe.py) | Build a standalone `scs_packer.exe` (PyInstaller) |
| [`scs_extractor.py`](scs_extractor.py) | Simple one-shot unpacker: `scs_extractor archive.scs [out]` |
| [`scs.py`](scs.py) | Full command-line tool (`info` / `list` / `extract` / `cat`) |
| [`archive.py`](archive.py) | `open_archive()` — sniffs & dispatches v2 / v1 / ZIP |
| [`hashfs2.py`](hashfs2.py) | HashFS v2 parser + reader (header, indices, name tree, extraction) |
| [`hashfs1.py`](hashfs1.py) | HashFS v1 parser + reader |
| [`cityhash.py`](cityhash.py) | Exact CityHash64 (the SCS variant) for path hashing |
| [`gdeflate.py`](gdeflate.py) | Pure-Python GDeflate/DEFLATE64 decoder for texture payloads |
| [`tobj.py`](tobj.py) | tobj texture → standard `.dds` + `.tobj` reconstruction |
| [`sii3nk.py`](sii3nk.py) | 3nK-encoded SII decoder |
| [`FORMAT.md`](FORMAT.md) | Full binary-format specification |
| `scs_gdeflate.dll` | *(optional)* native GDeflate accelerator; auto-detected |
| `tests/` | Validation scripts |

## Usage

`scs_packer` — same interface as SCS Software's *Game Archive Packer*, and it
**creates** archives too:

```sh
scs_packer extract archive.scs                 # extract into the current dir
scs_packer extract archive.scs -root out/      # extract into out/
scs_packer create  archive.scs -root src/      # pack src/ into a HashFS v2 .scs
scs_packer create  archive.scs -root src/ -nocompress
```

A prebuilt Windows **`scs_packer.exe`** (standalone, no Python needed) is on the
[Releases](../../releases) page. Or build it yourself — it auto-installs its one
build dependency:

```sh
python build_exe.py            # -> dist/scs_packer.exe
```

Simple one-shot unpacker (the easy way):

```sh
python scs_extractor.py archive.scs [output_path]   # extract everything
scs_extractor.bat       archive.scs [output_path]   # Windows, no `python` prefix
```
`output_path` defaults to `<archive-name>_extracted/`.

Full CLI with more commands/options:

```sh
python scs.py info    def.scs
python scs.py list    def.scs                # resolved file paths
python scs.py list    core.scs --all         # also show hash-only orphans
python scs.py extract def.scs  out_dir/      # extract everything (--raw-tobj/--raw-3nk)
python scs.py cat     version.scs version.sii
```

Extraction is **byte-exact** for every payload kind:

* `store` (0x00) and `zlib` (0x10) — definitions, models, prefabs, `.sii`, etc.
* `GDeflate` (0x30) — texture payloads (DEFLATE64, 32-lane).

Texture (`.tobj`) entries are reconstructed into standard **`.dds`** files
(un-padding the D3D12 GPU layout, exact DXGI format) plus a matching `.tobj`
descriptor; pass `--raw-tobj` to keep the raw payload. **3nK-encoded** SII files
are decoded to text transparently (`--raw-3nk` to disable). File names are
recovered from the directory tree via CityHash64; the few engine-loaded configs
listed in no directory are written under `_orphans/<hash>.<ext>`.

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
* **3nK decode** — verified on the real `base_cfg` file → valid `SiiNunit` text.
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
