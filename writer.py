"""
HashFS **version 2** archive writer -- create a .scs from a directory tree.

Produces a structurally-correct v2 archive (magic "SCS#", version 2, CityHash64):
files and directory listings, each payload zlib-compressed (or stored), with the
entry table (index 1) and metadata table (index 2) as specified in FORMAT.md.
Validated by round-trip: `create_v2(dir) -> read back with hashfs2` reproduces
every file byte-for-byte.

Compression is plain zlib (0x10) or store (0x00).  Textures are packed as
ordinary files (.tobj + .dds stored individually); the v2 *combined* tobj+texel
object with GDeflate re-tiling is not produced (that needs a GDeflate encoder),
so for textures include the .dds files themselves.  This matches what the
reference Perl implementation does and what the game accepts via its
backward-compatible formats.

Layout (mirrors the reference Archive::SCS writer):
  header (0x34, padded to 0x60) | payloads (16-byte aligned) |
  zlib(index1) (16-byte aligned) | zlib(index2)
"""

import os
import struct
import zlib

from cityhash import cityhash64

MAGIC = b"SCS#"
DATA_START = 0x60
KIND_FILE = 0x80
KIND_DIR = 0x81
COMP_NONE = 0x00
COMP_ZLIB = 0x10


def _collect(root):
    """Walk `root` -> (files: {relpath: abspath}, dir_children: {dir: (subdirs, files)})."""
    files = {}
    children = {"": [set(), set()]}    # dir -> [subdir names, file names]

    def ensure(d):
        if d not in children:
            children[d] = [set(), set()]
            parent, _, name = d.rpartition("/")
            ensure(parent)
            children[parent][0].add(name)

    for dirpath, dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root).replace(os.sep, "/")
        rel = "" if rel == "." else rel
        ensure(rel)
        for name in filenames:
            fpath = (rel + "/" + name) if rel else name
            files[fpath] = os.path.join(dirpath, name)
            children[rel][1].add(name)
    return files, children


def _dir_listing(subdirs, filenames):
    """Serialize a v2 directory listing: u32 count, u8 name_len[count], names.
    Subdirectory names are stored with a leading '/'."""
    items = ["/" + d for d in sorted(subdirs)] + sorted(filenames)
    out = bytearray(struct.pack("<I", len(items)))
    out += bytes(len(i.encode("utf-8")) for i in items)
    for i in items:
        out += i.encode("utf-8")
    return bytes(out)


def create_v2(archive_path, root, compress=True, progress=None):
    """Create a HashFS v2 archive at `archive_path` from directory `root`."""
    files, children = _collect(root)

    # Build the entry list: one per directory (listing) and one per file.
    entries = []   # dicts: name, hash, flags1, kind, data
    for dpath, (subdirs, filenames) in children.items():
        entries.append(dict(name=dpath, hash=cityhash64(dpath.encode("utf-8")),
                            flags1=1, kind=KIND_DIR,
                            data=_dir_listing(subdirs, filenames)))
    for fpath, abspath in files.items():
        with open(abspath, "rb") as fh:
            data = fh.read()
        entries.append(dict(name=fpath, hash=cityhash64(fpath.encode("utf-8")),
                            flags1=0, kind=KIND_FILE, data=data))

    # Compress payloads and lay them out (16-byte aligned) after the header.
    offset = 0
    for e in entries:
        raw = e["data"]
        e["usize"] = len(raw)
        stored, comp = raw, COMP_NONE
        if compress and len(raw) > 0:
            z = zlib.compress(raw, 9)
            if len(z) < len(raw):
                stored, comp = z, COMP_ZLIB
        e["stored"] = stored
        e["comp"] = comp
        e["offset"] = offset
        size = len(stored)
        pad = (-size) % 16
        e["pad"] = pad
        offset += size + pad
        if e["usize"] > 0xFFFFFF or len(stored) > 0xFFFFFF:
            raise ValueError(f"entry {e['name']!r} exceeds the 16 MiB v2 field limit")

    start1 = DATA_START + offset

    # Build index 2 (metadata) in entry order; index 1 references it by word offset.
    index2 = bytearray()
    for e in entries:
        meta_index = len(index2) // 4                 # word offset of this chunk
        part_off = meta_index + 1                      # data header follows the descriptor
        block = (DATA_START + e["offset"]) // 16
        zs, us = len(e["stored"]), e["usize"]
        # 4-byte part descriptor: off_low(u16), off_high(u8), kind(u8)
        index2 += struct.pack("<HBB", part_off & 0xFFFF, (part_off >> 16) & 0xFF, e["kind"])
        # 16-byte data-part header
        index2 += struct.pack("<HBB HBB II",
                              zs & 0xFFFF, (zs >> 16) & 0xFF, e["comp"],
                              us & 0xFFFF, (us >> 16) & 0xFF, 0,
                              0, block)
        e["meta_index"] = meta_index

    # Index 1 (entries), sorted by hash.
    index1 = bytearray()
    for e in sorted(entries, key=lambda e: e["hash"]):
        index1 += struct.pack("<QIHH", e["hash"], e["meta_index"], 1, e["flags1"])

    zi1 = zlib.compress(bytes(index1), 9)
    pad1 = (-len(zi1)) % 16
    start2 = start1 + len(zi1) + pad1
    zi2 = zlib.compress(bytes(index2), 9)

    meta_word_count = len(index2) // 4
    header = struct.pack("<4sHH4sIIII QQQ", MAGIC, 2, 0, b"CITY",
                         len(entries), len(zi1), meta_word_count, len(zi2),
                         start1, start2, 0)

    with open(archive_path, "wb") as out:
        out.write(header)
        out.write(b"\0" * (DATA_START - len(header)))
        for e in entries:
            out.write(e["stored"])
            out.write(b"\0" * e["pad"])
            if progress:
                progress(e["name"])
        out.write(zi1)
        out.write(b"\0" * pad1)
        out.write(zi2)

    return len(entries), len(files)
