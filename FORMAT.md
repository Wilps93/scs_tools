# SCS `.scs` archive format — HashFS **version 2** (complete specification)

`.scs` files are the asset archives of SCS Software games (Euro Truck Simulator 2,
American Truck Simulator). This document describes **HashFS v2**, the format
introduced in game version **1.50** and used by every `.scs` in this installation
(verified: all 100+ archives here begin with `53 43 53 23 02 00`).

> Two older container formats also carry the `.scs` extension and are still
> accepted by the games for mods: **HashFS v1** (`SCS#`, version 1) and plain
> **ZIP**. Nothing in this installation uses them, but the tool reads all three
> (auto-detected from the header). v1 is specified in §9; ZIP is a standard zip.

All integers are **little-endian**. Offsets are absolute file offsets unless noted.

---

## 1. High-level model

A HashFS archive is a flat set of **entries**, each keyed by the **CityHash64**
of its asset path (e.g. `def/city.sii`). The archive does **not** store path
strings for files directly. Instead:

* Every **directory** is itself an entry whose payload is a listing of the
  *names* of its immediate children.
* File names are recovered by walking the directory tree from a known root and
  hashing the accumulated path. See §6.

The hash function is **CityHash64**, in the exact variant shipped with
`String::CityHash` ≤ 0.10 (Google CityHash circa 2011). Newer CityHash releases
changed the algorithm and will **not** match — see [`src/cityhash.rs`](src/cityhash.rs).
The hash is taken over the raw path bytes with **no leading slash** and
**forward slashes**; the archive **root directory** is the empty string `""`.

---

## 2. Header (0x34 = 52 bytes, at file offset 0)

| Off  | Type      | Field                | Notes |
|------|-----------|----------------------|-------|
| 0x00 | char[4]   | `magic`              | `"SCS#"` |
| 0x04 | u16       | `version`            | `2` |
| 0x06 | u16       | `salt`               | `0` in all observed files |
| 0x08 | char[4]   | `hash_method`        | `"CITY"` (CityHash64) |
| 0x0C | u32       | `entry_count`        | number of entries in index 1 |
| 0x10 | u32       | `entry_table_size`   | **compressed** byte length of index 1 |
| 0x14 | u32       | `meta_word_count`    | number of u32 words in index 2 |
| 0x18 | u32       | `meta_table_size`    | **compressed** byte length of index 2 |
| 0x1C | u64       | `entry_table_offset` | file offset of index 1 |
| 0x24 | u64       | `meta_table_offset`  | file offset of index 2 |
| 0x2C | u64       | `security_offset`    | offset of a signature/cert region; not needed to read data |

Both index tables are stored near the **end** of the file and are
**zlib-compressed** (RFC 1950 stream). Payload data lives between the header
(data starts at 0x60 in files written by the reference packer) and the index
tables.

---

## 3. Index 1 — the entry table

Read `entry_table_size` bytes at `entry_table_offset`, zlib-inflate → exactly
`entry_count * 0x10` bytes. Each **entry is 16 bytes**:

| Off  | Type | Field          | Notes |
|------|------|----------------|-------|
| 0x00 | u64  | `hash`         | CityHash64 of the asset path |
| 0x08 | u32  | `meta_index`   | **word** offset into index 2 where this entry's parts begin |
| 0x0C | u16  | `part_count`   | number of part descriptors for this entry |
| 0x0E | u16  | `flags1`       | bit 0 = `is_directory`, bit 2 = `preload` |

---

## 4. Index 2 — the metadata table

Read `meta_table_size` bytes at `meta_table_offset`, zlib-inflate → exactly
`meta_word_count * 4` bytes, treated as an array of u32 words.

For an entry, read `part_count` **4-byte part descriptors** starting at word
`meta_index`:

| Off | Type | Field        |
|-----|------|--------------|
| 0   | u16  | `off_low`    |
| 2   | u8   | `off_high`   |
| 3   | u8   | `kind`       |

The part's **header** is located at word offset
`off = off_low | (off_high << 16)`, i.e. byte offset `off * 4` inside index 2.
Its length depends on `kind`:

| `kind`      | meaning        | header size |
|-------------|----------------|-------------|
| `& 0x80`    | **data part** (the payload descriptor) | 16 bytes |
| `1`         | image / tobj part | 8 bytes |
| `2`         | sampler part      | 4 bytes |

Every real entry has exactly one **data part** (`kind & 0x80`). Its 16-byte
header describes the payload on disk:

| Off  | Type | Field         | Notes |
|------|------|---------------|-------|
| 0x00 | u16  | `zsize_low`   | |
| 0x02 | u8   | `zsize_high`  | compressed size = `zsize_low \| (zsize_high << 16)` |
| 0x03 | u8   | `flags2`      | **compression** = `flags2 & 0xF0` |
| 0x04 | u16  | `usize_low`   | |
| 0x06 | u8   | `usize_high`  | uncompressed size = `usize_low \| (usize_high << 16)` |
| 0x07 | u8   | `flags3`      | |
| 0x08 | u32  | `unknown`     | |
| 0x0C | u32  | `block_offset`| payload file offset = `block_offset * 0x10` (16-byte aligned) |

**Compression codes** (high nibble of `flags2`):

| Code  | Codec | Used for |
|-------|-------|----------|
| `0x00`| store (raw) | tiny files, directory listings |
| `0x10`| **zlib** (RFC 1950) | definitions, models, prefabs, sii, most assets |
| `0x30`| **GDeflate** | tobj/texture payloads (see §5) |

An entry is a **texture object (tobj)** when its **first** part has `kind == 1`.

To read an entry: seek to `block_offset * 0x10`, read `zsize` bytes, decompress
according to the code, and verify the result is `usize` bytes.

---

## 5. GDeflate (compression `0x30`) — texture payloads

Texture payloads use **GDeflate** (NVIDIA / Microsoft DirectStorage), a
GPU-friendly repacking of DEFLATE. The stream is a **tile stream**:

```
TileStream header (8 bytes):
  u8  id           = 0x04
  u8  magic        = 0xFB          (= id ^ 0xFF)
  u16 numTiles
  u32 bitfield:  tileSizeIdx:2 (=1)  lastTileSize:18  reserved:12
u32 tileOffsets[numTiles]           byte offset of each tile's compressed data;
                                    tileOffsets[0] is REPURPOSED as the size of
                                    the LAST tile (tile 0 always starts at 0)
u8  tileData[...]                   numTiles GDeflate pages
```

Each tile decompresses to **64 KiB** except the last, which yields
`lastTileSize` bytes (`0` means the last tile is a full 64 KiB). Uncompressed
size = `numTiles*65536 − (lastTileSize ? 65536 − lastTileSize : 0)`.

Each page is DEFLATE, but:

* **The bitstream is split across 32 lanes.** Refills pull a 32-bit
  little-endian packet into the current lane; lanes are visited round-robin.
  `LOW_WATERMARK_BITS = 32`, `BITS_PER_PACKET = 32`, `NUM_STREAMS = 32`.
* **Deferred copies:** at a match, the *length* is decoded on the lane's visit
  and the *offset* on its **next** visit (32 symbols later); the byte copy is
  performed then.
* **DEFLATE64 semantics** (this is the subtlety that trips naive ports):
  * length symbol **285** is **base 3 + 16 extra bits** (matches up to 65538
    bytes), *not* the plain-DEFLATE fixed 258;
  * offset symbols **30 and 31** exist — base 32769 / 49153, 14 extra bits each
    — allowing 64 KiB back-references.

The decoder in [`src/gdeflate.rs`](src/gdeflate.rs) is a faithful port of
NVIDIA's libdeflate (gdeflate branch) and was validated **byte-for-byte against
the compiled reference** on real textures from this game.

tobj → .dds reconstruction is documented in §5a.

---

## 5a. Textures (tobj) → .dds reconstruction

In v2 a texture is one **tobj entry**: its `kind==1` metadata part describes the
image, and the data part holds the texel data in **D3D12 upload layout**
(GPU-ready), GDeflate-compressed. This layout, and the image metadata, were
reverse-engineered and verified **byte-exact against all ~81 000 textures** in
this installation (the un-tiling below round-trips exactly).

**Image metadata part (`kind==1`, 8 bytes):**

| Off | Type | Field |
|-----|------|-------|
| 0   | u16  | `width - 1` |
| 2   | u16  | `height - 1` |
| 4   | u8   | low nibble = `mipCount - 1`; high nibble = flags |
| 5   | u8   | pixel-format selector (combined with byte 4's high nibble) |
| 6   | u8   | `0x80` for 2D, `0x81` for **cubemaps** (6 faces) |
| 7   | u8   | `0x09` (constant) |

**Texel layout** — exactly D3D12 `GetCopyableFootprints`:
* row pitch = `align(tight_row, 256)` (`tight_row` = `width*bpp`, or
  `ceil(width/4)*block_bytes` for BC),
* subresource size = `pitch*(rows-1) + tight_row`,
* every subresource (face × mip) is aligned to **512** bytes **except the very
  last one**,
* cubemaps store 6 faces (`+X,-X,+Y,-Y,+Z,-Z`), each a full mip chain.

> **24-bit size caveat:** **both** the compressed (`zsize`) and uncompressed
> (`usize`) size fields are only 24 bits and **wrap** for payloads > 16 MiB
> (e.g. large `stars`/skybox textures — one is 44.7 MB, wrapping *twice*). The
> GDeflate tile stream is self-describing: the reader recovers the true
> **compressed** size from the tile-offset table (to read the right number of
> bytes) and the true **uncompressed** size from the tile count, checking each
> against the stored field modulo 2²⁴. Missing this corrupts or crashes on
> those textures — verified across all 132 k textures in the game.

To make a standard `.dds`, un-pad this back to tight rows/mips and emit
`DDS_HEADER` + `DDS_HEADER_DXT10`. The **exact DXGI format** is recovered from
the metadata code `(byte4-high-nibble, byte5)`; the mapping below was verified by
a decode-coherence test (the correct format decodes to a smooth image, the wrong
ones to noise):

| code (hi, byte5) | DXGI format | usage |
|------------------|-------------|-------|
| (0xE, 4), (0xD, 4) | BC7_UNORM   | colour / masks (16-byte block) |
| (0x3, 5)           | BC5_UNORM   | tangent-space normal maps |
| (0x8, 4), (0x7, 4) | BC1_UNORM   | diffuse, no/1-bit alpha (8-byte) |
| (0x0, 5)           | BC4_UNORM   | single-channel masks / AO |
| (0xB/0xD/0x8, 5)   | R8G8B8A8_UNORM | uncompressed UI / data |
| (0xD, 3)           | R8_UNORM    | single-channel uncompressed |

Unknown codes fall back to a block-size default (16-byte→BC7, 8-byte→BC1,
4bpp→RGBA8, 1bpp→R8). Reconstructed DDS files open in standard viewers (verified
with Pillow). A matching **`.tobj` descriptor** (40-byte header + texture path,
per ConverterPIX) is written alongside. See [`src/tobj.rs`](src/tobj.rs).

## 6. Recovering file names (the directory tree)

A **directory entry** (`flags1 & 1`) decompresses to a listing:

```
u32 count
u8  name_len[count]                 length of each following name
<concatenated names>                a name starting with '/' is a SUBDIRECTORY
                                    (strip the '/'); otherwise it is a FILE
```

Walk from a known root, hashing each accumulated path
(`prefix + "/" + child`) to find the corresponding entry. The archive **root**
is the empty path `""`; however:

* Some archives are **subtrees** with no `""` root (e.g. `locale.scs`, whose top
  node is the directory `locale`).
* Some archives keep **unlinked subtrees** under a present-but-empty root (e.g.
  `core.scs` has an empty `""` yet still contains a `def` tree).

The reader therefore seeds the walk with `""` **plus** the known top-level SCS
names (`def`, `material`, `model`, `vehicle`, `map`, `ui`, `sound`, `automat`,
`locale`, …) and the archive's own basename. Across all 100+ archives here this
resolves **627,716 / 627,727** entries (99.998%). The residual ~11 are genuine
**orphans**: root-level configs the engine loads by a hard-coded path that is
listed in no directory (e.g. `def/online_data.sii`). They are still extracted,
by hash, under `_orphans/<hash>.<sniffed-ext>`.

---

## 7. Reading algorithm (summary)

1. Parse the 52-byte header; check `SCS#` / version 2 / `CITY`.
2. Inflate index 1 → `entry_count` × 16-byte entries.
3. Inflate index 2 → `meta_word_count` × u32 words.
4. For each entry, read its parts from index 2; from the data part obtain
   `offset`, `zsize`, `usize`, `compression`.
5. Build the name tree (§6) from directory entries.
6. To extract: seek `offset`, read `zsize`, decompress (store / zlib / GDeflate),
   verify `usize`, write to the resolved path.

See [`src/hashfs2.rs`](src/hashfs2.rs) for the reference reader and [`src/bin/scs_tool.rs`](src/bin/scs_tool.rs)
for the CLI.

---

## 8. HashFS **version 1** (older format) and ZIP

The tool auto-detects the container from the header (`open_archive`). Older
`.scs` mods use one of:

**HashFS v1** — [`src/hashfs1.rs`](src/hashfs1.rs):

* Header (20 bytes): `magic "SCS#"`, `u16 version=1`, `u16 salt`,
  `char[4] "CITY"`, `u32 entry_count`, `u32 entry_offset`.
* Entry table (`entry_count × 32` bytes at `entry_offset`), each:
  `u64 hash`, `u64 offset`, `u32 flags`, `u32 crc`, `u32 size`, `u32 zsize`.
  `flags` bit0 = directory, bit1 = compressed.
* Payload: raw if not compressed, else zlib. CRC32 of the uncompressed data.
* Directory listing: UTF-8 **text**, one item per line; a line starting with
  `*` is a subdirectory (strip `*`), otherwise a file. (v2 uses a binary
  listing; §6.) In v1, `.tobj` and `.dds` are stored as ordinary separate files.

**ZIP** — a standard zip archive (magic `PK`), read by [`src/zip.rs`](src/zip.rs).

---

## 9. SII unit files

A `.sii` file holds serialised *units*. It comes in four shapes, told apart by
the first bytes, and they nest: an `ScsC` file decrypts to text **or** to
`BSII`, and either may itself be `3nK`-encoded.
[`src/sii/mod.rs`](src/sii/mod.rs) sniffs and unwraps until textual `SiiNunit` is left.

| Magic | Format | Module |
|-------|--------|--------|
| `SiiNunit` | plain text | — |
| `3nK\x01`  | XOR-obfuscated text | [`src/sii/nk3.rs`](src/sii/nk3.rs) |
| `ScsC`     | AES-256-CBC + zlib | [`src/sii/scsc.rs`](src/sii/scsc.rs) |
| `BSII`     | binary serialisation | [`src/sii/bsii/`](src/sii/bsii/) |

### 9.1 `3nK`

A few units the engine loads (e.g. `base_cfg`) are stored **3nK-encoded**.
Header (6 bytes): `u32 signature = 0x014B6E33` (`"3nK\x01"`), `u8` unknown,
`u8` seed. Each payload byte `j` is `byte ^= KEY[(seed + j) & 0xFF]`, where
`KEY[i] = (((i<<2) ^ ~i) << 3) ^ i` (low 8 bits). The key stream is just the
table rotated by the seed and repeated every 256 bytes.

### 9.2 `ScsC`

Save games and some configs. A 56-byte header — `char[4] "ScsC"`, `u8[32] hmac`,
`u8[16] iv`, `u32 size` — followed by AES-256-CBC ciphertext (no padding; a
whole number of 16-byte blocks). The key is fixed and public. Decrypting yields
a zlib stream that inflates to `size` bytes of text or `BSII`. The HMAC is not
verified — neither reference decoder does, and the field's derivation is not
documented.

### 9.3 `BSII`

`u32 signature = 0x49495342` (`"BSII"`), `u32 version` (1, 2 or 3), then a
stream of blocks, each starting with a `u32` block type:

* **type 0 — structure block.** `u8 validity`, `u32 structure id` (non-zero,
  unique), `String name`, then `(u32 value type, String name, type-specific
  data)` repeated until a value type of `0`. Validity `0` instead marks the end
  of the file. Type `0x37` (ordinal string) carries its `u32 -> String` table
  here.
* **type N — data block**, an instance of structure `N`: an ID followed by the
  field values back to back, with no separators or padding. The structure that
  defines them always appears earlier in the file.

Strings are `u32` length + that many bytes, never terminated. *Encoded* strings
pack up to 12 characters of `[0-9a-z_]` into 63 bits as a base-38 number, low
digit first; bit 63 is reserved. An **ID** is a `u8` count followed by that many
encoded strings, joined with `.`; a count of `0xFF` means one raw `u64` printed
as `_nameless.<hex groups>`, and a count of `0` prints as `null`.

34 value types are implemented — see `bsii.ARRAY_OF` and `bsii._FMT`. Two
details are worth calling out:

* **Placement** (`0x19`, and `0x1A` for arrays) is 7 floats in version 1 but 8
  in versions 2 and 3, where the hidden 4th component packs two bias values:
  truncate it to an integer, then add `((c & 0xFFF) - 2048) << 9` to the first
  component and `(((c >> 12) & 0xFFF) - 2048) << 9` to the third. The 4th is
  then dropped; both versions print as `(x, y, z) (a; b, c, d)`.
* **Floats** print as a plain integer when the value is integral and below
  `1e7`, otherwise as `&` followed by the raw 32-bit pattern in hex. `u16`,
  `u32` and `u64` at their maximum print as `nil`.

Text output matches SII_Decrypt's, including its quoting rule: a value made
only of `[0-9A-Za-z_]` is written bare, anything else is quoted with bytes
outside `32..127` escaped as `\xNN`.

---

## 10. Sources

* `Archive::SCS::HashFS2` and `Archive::SCS::CityHash` (nautofon, CPAN
  `Archive-SCS`) — reference reader and the exact CityHash variant.
* NVIDIA **libdeflate** (`gdeflate` branch) `lib/gdeflate_decompress*.{c,h}`,
  `lib/deflate_constants.h`, `lib/deflate_decompress.c` — GDeflate / DEFLATE64.
* Microsoft **DirectStorage** `GDeflate/GDeflate/TileStream.h` — tile header.
* SCS Modding Wiki, *Documentation/Tools/Game Archive Packer*.
* **SII_Decrypt** (TheLazyTomcat) — `Documents/Binary SII - {Format,Types}.txt`
  for the BSII layout and type table, `Source/SII_Decrypt_Decryptor.pas` for
  `ScsC`, and `Source/SII_Decode_*` for the exact text formatting.
* **3nK_Transcode** (TheLazyTomcat) — the 3nK key schedule.
* **sii-decode-rs** (fangyi-zhou) — a Rust implementation of the same formats,
  cross-checked against while porting.
