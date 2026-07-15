"""
SCS HashFS version 2 (.scs) reader / unpacker.

Format used by Euro Truck Simulator 2 / American Truck Simulator 1.50+.
Magic "SCS#", version 2, hash method "CITY" (CityHash64, SCS variant).

References:
  * Archive::SCS::HashFS2 (nautofon) -- CPAN, reference implementation
  * SCS Modding Wiki, "Game Archive Packer"

Binary layout
-------------
Header (0x34 bytes, little-endian):
    0x00  char[4]  magic        "SCS#"
    0x04  u16      version       2
    0x06  u16      salt          (0)
    0x08  char[4]  hash_method   "CITY"
    0x0C  u32      entry_count           number of entries in index 1
    0x10  u32      entry_table_size      compressed byte length of index 1
    0x14  u32      meta_word_count       number of u32 words in index 2
    0x18  u32      meta_table_size       compressed byte length of index 2
    0x1C  u64      entry_table_offset    file offset of index 1
    0x24  u64      meta_table_offset     file offset of index 2
    0x2C  u64      security_offset       (cert/signature region; unused here)

Index 1 (entry table): zlib-compressed, inflates to entry_count * 0x10 bytes.
  Each 16-byte entry:
    u64 hash          CityHash64 of the asset path
    u32 meta_index    word offset into index 2 where this entry's parts begin
    u16 part_count    number of parts (part descriptors) for this entry
    u16 flags1        bit0 = is_directory, bit2 = preload

Index 2 (metadata table): zlib-compressed, inflates to meta_word_count*4 bytes;
treated as an array of u32 words.  For an entry, read `part_count` 4-byte part
descriptors starting at word `meta_index`:
    u16 off_low
    u8  off_high      part header word-offset = off_low | (off_high << 16)
    u8  kind
  Part header (located at off*4 bytes, size depends on kind):
    kind & 0x80  -> data part (16 bytes): the actual payload descriptor
    kind == 1    -> tobj/image part (8 bytes)
    kind == 2    -> sample part (4 bytes)
  Data part (16 bytes):
    u16 zsize_low
    u8  zsize_high    compressed size  = zsize_low | (zsize_high << 16)
    u8  flags2        compression = flags2 & 0xF0  (0x10 = zlib, 0x00 = store)
    u16 usize_low
    u8  usize_high    uncompressed size = usize_low | (usize_high << 16)
    u8  flags3
    u32 unknown
    u32 block_offset  payload file offset = block_offset * 0x10 (16-byte aligned)

Directory listings (entries with flags1 bit0 set), after decompression:
    u32 count
    u8  name_len[count]
    concatenated names; a name starting with '/' is a subdirectory (strip '/'),
    otherwise a file.  Paths are rebuilt by walking from the root ("" hash).
"""

import struct
import zlib
import os

from cityhash import cityhash64
import gdeflate

MAGIC = b"SCS#"
COMPRESSION_NONE = 0x00
COMPRESSION_ZLIB = 0x10
COMPRESSION_GDEFLATE = 0x30

# Known top-level directory / file names in ETS2 / ATS archives.  HashFS stores
# only hashes and per-directory listings, so to recover names we must know at
# least one node in each connected subtree.  The root ("") lists most of them,
# but some archives are subtrees with no "" root (e.g. locale.scs), and some
# archives even keep unlinked subtrees under a present-but-empty root (core.scs).
# Seeding the walk with every plausible top-level name resolves all of these.
DEFAULT_ROOTS = [
    "",  # root directory
    # top-level directories (union observed across base/def/core/effect/... )
    "asset", "automat", "contentbrowser", "custom", "def", "dlc", "effect",
    "font", "locale", "map", "material", "matrix", "model", "model2",
    "offline_radio", "prefab", "prefab2", "preview_config", "replay",
    "road_template", "sound", "system", "truck", "ui", "umatlib", "unit",
    "vehicle", "video", "world", "sky",
    # common root-level files
    "autoexec.cfg", "autoexec_ds.cfg", "manifest.sii", "version.txt",
    "mod_workshop_package.sii", "mod_description.txt", "mod_icon.jpg",
    "locale.sii",
]

# Full paths of files the engine loads by a hard-coded path that is not listed
# in any directory (so the tree walk can't discover them).  Extend as more are
# identified; each is hashed and matched against otherwise-unresolved entries.
KNOWN_FILES = [
    "def/online_data.sii",
    "def/mod_manager_data.sii",
    "def/online_economy_data.sii",
]


class ScsError(Exception):
    pass


class Part:
    __slots__ = ("kind", "word_offset", "header")

    def __init__(self, kind, word_offset, header):
        self.kind = kind
        self.word_offset = word_offset
        self.header = header


class Entry:
    __slots__ = (
        "hash", "flags1", "parts",
        "offset", "zsize", "size", "compression",
        "is_dir", "is_tobj", "preload", "flags2", "flags3",
        "name",  # resolved path, if known
    )

    def __init__(self, hash_):
        self.hash = hash_
        self.name = None

    @property
    def is_compressed(self):
        return self.compression == COMPRESSION_ZLIB


class HashFsV2:
    def __init__(self, path):
        self.path = path
        self._fh = None
        self.entries = {}   # hash(int) -> Entry
        self.header = {}
        self.root_hash = None

    # -- context manager -------------------------------------------------
    def __enter__(self):
        self.mount()
        return self

    def __exit__(self, *a):
        self.close()

    # -- lifecycle -------------------------------------------------------
    def mount(self):
        self._fh = open(self.path, "rb")
        self._read_header()
        self._read_entries()
        # Locate the root directory (hash of the empty path).
        rh = cityhash64(b"")
        if rh in self.entries and self.entries[rh].is_dir:
            self.root_hash = rh
            self.entries[rh].name = ""
        return self

    def close(self):
        if self._fh:
            self._fh.close()
            self._fh = None

    # -- header ----------------------------------------------------------
    def _read_header(self):
        self._fh.seek(0)
        hdr = self._fh.read(0x34)
        if len(hdr) < 0x34:
            raise ScsError("File too small to be a HashFS archive")
        (magic, version, salt, hash_method, entry_count,
         entry_table_size, meta_word_count, meta_table_size,
         entry_table_offset, meta_table_offset, security_offset) = struct.unpack(
            "<4sHH4sIIII QQQ", hdr)
        if magic != MAGIC:
            raise ScsError(f"Not an SCS archive (magic {magic!r})")
        if version != 2:
            raise ScsError(f"Unsupported HashFS version {version} "
                           f"(this reader handles v2 only)")
        if hash_method != b"CITY":
            raise ScsError(f"Unsupported hash method {hash_method!r}")
        if salt != 0:
            raise ScsError(f"Unsupported salt {salt}")
        self.header = dict(
            version=version, salt=salt, hash_method=hash_method,
            entry_count=entry_count, entry_table_size=entry_table_size,
            meta_word_count=meta_word_count, meta_table_size=meta_table_size,
            entry_table_offset=entry_table_offset,
            meta_table_offset=meta_table_offset,
            security_offset=security_offset,
        )

    def _read_index(self, offset, comp_size, expected_size):
        self._fh.seek(offset)
        raw = self._fh.read(comp_size)
        if len(raw) != comp_size:
            raise ScsError(f"Short read for index at {offset:#x}: "
                           f"got {len(raw)} of {comp_size}")
        data = zlib.decompress(raw)
        if expected_size is not None and len(data) != expected_size:
            raise ScsError(f"Index at {offset:#x} inflated to {len(data)}, "
                           f"expected {expected_size}")
        return data

    def _read_entries(self):
        h = self.header
        index1 = self._read_index(h["entry_table_offset"], h["entry_table_size"],
                                  h["entry_count"] * 0x10)
        index2 = self._read_index(h["meta_table_offset"], h["meta_table_size"],
                                  h["meta_word_count"] * 4)

        for j in range(h["entry_count"]):
            hash_, meta_index, part_count, flags1 = struct.unpack_from(
                "<QIHH", index1, j * 0x10)

            e = Entry(hash_)
            e.flags1 = flags1
            e.is_dir = bool(flags1 & 1)
            e.preload = bool(flags1 & 4)

            parts = []
            data_part_header = None
            for k in range(part_count):
                off_low, off_high, kind = struct.unpack_from(
                    "<HBB", index2, (meta_index + k) * 4)
                word_offset = off_low | (off_high << 16)
                if kind & 0x80:
                    hsize = 16
                elif kind == 1:
                    hsize = 8
                elif kind == 2:
                    hsize = 4
                else:
                    hsize = 0
                header = index2[word_offset * 4: word_offset * 4 + hsize]
                p = Part(kind, word_offset, header)
                parts.append(p)
                if kind & 0x80:
                    data_part_header = header
            e.parts = parts

            if data_part_header is None:
                # No payload part -- shouldn't happen for real entries.
                e.offset = e.zsize = e.size = 0
                e.compression = COMPRESSION_NONE
                e.flags2 = e.flags3 = 0
            else:
                (zsize_low, zsize_high, flags2,
                 usize_low, usize_high, flags3,
                 _unknown, block_offset) = struct.unpack_from(
                    "<HBBHBBII", data_part_header)
                e.zsize = zsize_low | (zsize_high << 16)
                e.size = usize_low | (usize_high << 16)
                e.compression = flags2 & 0xF0
                e.flags2 = flags2
                e.flags3 = flags3
                e.offset = block_offset * 0x10

            e.is_tobj = bool(parts) and parts[0].kind == 1
            self.entries[hash_] = e

    # -- reading payloads ------------------------------------------------
    def _gdeflate_true_zsize(self, entry):
        """Both size fields are only 24 bits and WRAP for payloads > 16 MiB.
        The GDeflate tile stream is self-describing, so recover the true
        *compressed* size from its header + tile-offset table."""
        self._fh.seek(entry.offset)
        head = self._fh.read(8)
        if len(head) < 8 or head[0] != 0x04 or head[1] != 0xFB:
            return entry.zsize               # not a tile stream; trust the field
        num_tiles = struct.unpack_from("<H", head, 2)[0]
        tbl = self._fh.read(num_tiles * 4)
        if len(tbl) < num_tiles * 4:
            return entry.zsize
        offsets = struct.unpack_from("<%dI" % num_tiles, tbl, 0)
        # compressed data spans [data_start, data_start + last_tile_off + last_tile_size)
        true = 8 + num_tiles * 4 + offsets[num_tiles - 1] + offsets[0]
        # trust it only if its low 24 bits match the stored (possibly wrapped) field
        return true if (true & 0xFFFFFF) == entry.zsize else entry.zsize

    def read_raw(self, entry):
        """Return the decompressed bytes of an entry's data payload."""
        if entry.zsize == 0:
            return b""                       # empty entry (e.g. runtime placeholder)
        read_size = entry.zsize
        if entry.compression == COMPRESSION_GDEFLATE:
            read_size = self._gdeflate_true_zsize(entry)
        self._fh.seek(entry.offset)
        data = self._fh.read(read_size)
        if len(data) != read_size:
            raise ScsError(f"Short read for entry {entry.hash:#018x}: "
                           f"got {len(data)} of {read_size}")
        if entry.compression == COMPRESSION_ZLIB:
            data = zlib.decompress(data)
        elif entry.compression == COMPRESSION_GDEFLATE:
            # Uncompressed size also wraps at 24 bits; the tile stream reports the
            # true size, so decode without a hard size arg and check mod 2**24.
            try:
                data = bytes(gdeflate.decompress(data))
            except gdeflate.GDeflateError as ex:
                raise ScsError(f"GDeflate error for entry {entry.hash:#018x}: {ex}")
        elif entry.compression != COMPRESSION_NONE:
            raise ScsError(f"Unknown compression {entry.compression:#x} "
                           f"for entry {entry.hash:#018x}")
        # `size` is a 24-bit field; compare modulo 2**24 to tolerate wrapping.
        if entry.size and (len(data) & 0xFFFFFF) != (entry.size & 0xFFFFFF):
            raise ScsError(f"Entry {entry.hash:#018x} decompressed to "
                           f"{len(data)}, expected {entry.size} (mod 2**24)")
        return data

    def read_path(self, path):
        h = cityhash64(path.encode("utf-8") if isinstance(path, str) else path)
        e = self.entries.get(h)
        if e is None:
            raise KeyError(path)
        return self.read_raw(e)

    # -- directory tree --------------------------------------------------
    @staticmethod
    def parse_dir_listing(data):
        """Parse a directory-index payload -> (subdirs, files) name lists."""
        (count,) = struct.unpack_from("<I", data, 0)
        sizes = data[4:4 + count]
        off = 4 + count
        subdirs, files = [], []
        for i in range(count):
            n = sizes[i]
            item = data[off:off + n]
            off += n
            if item[:1] == b"/":
                subdirs.append(item[1:].decode("utf-8", "surrogateescape"))
            else:
                files.append(item.decode("utf-8", "surrogateescape"))
        return subdirs, files

    def build_tree(self, roots=None, extra_roots=()):
        """Walk directory listings from every known root, assigning .name to
        every reachable entry.  Returns (dir_paths, file_paths, unresolved).

        Seeds the walk with DEFAULT_ROOTS plus a candidate derived from the
        archive filename (e.g. locale.scs -> "locale"), plus `extra_roots`,
        since an archive may be a subtree with no "" root, or may hide
        unlinked subtrees under a present-but-empty root.
        """
        if roots is None:
            roots = list(DEFAULT_ROOTS)
            base = os.path.splitext(os.path.basename(self.path))[0]
            for cand in (base, base.split("_", 1)[-1]):
                if cand and cand not in roots:
                    roots.append(cand)
            roots.extend(r for r in extra_roots if r not in roots)

        dirs = []
        files = []
        seen_dirs = set()          # dir hashes already queued
        queue = []

        def enqueue_dir(path):
            hh = cityhash64(path.encode("utf-8"))
            if hh in seen_dirs:
                return
            e = self.entries.get(hh)
            if e is None or not e.is_dir:
                return
            seen_dirs.add(hh)
            e.name = path
            queue.append(path)

        for r in roots:
            enqueue_dir(r)

        i = 0
        while i < len(queue):
            dpath = queue[i]
            i += 1
            dirs.append(dpath)
            e = self.entries[cityhash64(dpath.encode("utf-8"))]
            try:
                data = self.read_raw(e)
            except ScsError:
                continue
            subdirs, dfiles = self.parse_dir_listing(data)
            prefix = (dpath + "/") if dpath else ""
            for sd in subdirs:
                enqueue_dir(prefix + sd)
            for f in dfiles:
                fpath = prefix + f
                files.append(fpath)
                fe = self.entries.get(cityhash64(fpath.encode("utf-8")))
                if fe is not None:
                    fe.name = fpath

        # Resolve engine-loaded files that appear in no directory listing.
        for kf in KNOWN_FILES:
            fe = self.entries.get(cityhash64(kf.encode("utf-8")))
            if fe is not None and fe.name is None:
                fe.name = kf
                files.append(kf)

        resolved = sum(1 for e in self.entries.values() if e.name is not None)
        unresolved = len(self.entries) - resolved
        return dirs, files, unresolved
