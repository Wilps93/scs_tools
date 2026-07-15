"""
SCS HashFS version 1 (.scs) reader.

The older archive format (pre-1.50), still accepted by the games for mods.
Magic "SCS#", version 1, hash method "CITY" (CityHash64, same variant as v2).

Header (20 bytes, little-endian):
    0x00 char[4] magic        "SCS#"
    0x04 u16     version        1
    0x06 u16     salt           0
    0x08 char[4] hash_method   "CITY"
    0x0C u32     entry_count
    0x10 u32     entry_offset   file offset of the entry table

Entry table: entry_count * 32 bytes, each:
    u64 hash          CityHash64 of the path
    u64 offset        payload file offset
    u32 flags         bit0 = is_directory, bit1 = is_compressed
    u32 crc           CRC32 of the (uncompressed) payload
    u32 size          uncompressed size
    u32 zsize         compressed size on disk

Payload: raw if not compressed, else a zlib (RFC 1950) stream.

Directory listing (is_dir): UTF-8 text, one item per line; a line beginning
with '*' is a subdirectory (strip the '*'), otherwise it is a file.  (This
differs from v2's binary listing.)
"""

import struct
import zlib
import os

from cityhash import cityhash64
from hashfs2 import DEFAULT_ROOTS, KNOWN_FILES, ScsError

MAGIC = b"SCS#"
FLAG_DIRECTORY = 0x1
FLAG_COMPRESSED = 0x2


class EntryV1:
    __slots__ = ("hash", "offset", "flags", "crc", "size", "zsize",
                 "is_dir", "is_compressed", "is_tobj", "compression",
                 "parts", "name")

    def __init__(self):
        self.is_tobj = False
        self.parts = []
        self.name = None


class HashFsV1:
    def __init__(self, path):
        self.path = path
        self._fh = None
        self.entries = {}
        self.header = {}
        self.root_hash = None

    def __enter__(self):
        self.mount(); return self

    def __exit__(self, *a):
        self.close()

    def mount(self):
        self._fh = open(self.path, "rb")
        hdr = self._fh.read(0x14)
        if len(hdr) < 0x14 or hdr[:4] != MAGIC:
            raise ScsError("Not an SCS HashFS archive")
        (version, salt, hash_method, entry_count, entry_offset) = struct.unpack_from(
            "<HH4sII", hdr, 4)
        if version != 1:
            raise ScsError(f"HashFS version {version} is not v1")
        if hash_method != b"CITY":
            raise ScsError(f"Unsupported hash method {hash_method!r}")
        self.header = dict(version=version, salt=salt, hash_method=hash_method,
                           entry_count=entry_count, entry_offset=entry_offset)
        self._fh.seek(entry_offset)
        table = self._fh.read(entry_count * 32)
        for i in range(entry_count):
            (h, off, flags, crc, size, zsize) = struct.unpack_from("<QQIIII", table, i*32)
            e = EntryV1()
            e.hash = h; e.offset = off; e.flags = flags; e.crc = crc
            e.size = size; e.zsize = zsize
            e.is_dir = bool(flags & FLAG_DIRECTORY)
            e.is_compressed = bool(flags & FLAG_COMPRESSED)
            e.compression = 0x10 if e.is_compressed else 0x00
            self.entries[h] = e
        rh = cityhash64(b"")
        if rh in self.entries and self.entries[rh].is_dir:
            self.root_hash = rh
            self.entries[rh].name = ""
        return self

    def close(self):
        if self._fh:
            self._fh.close(); self._fh = None

    def read_raw(self, entry):
        self._fh.seek(entry.offset)
        data = self._fh.read(entry.zsize)
        if len(data) != entry.zsize:
            raise ScsError(f"Short read for entry {entry.hash:#018x}")
        if entry.is_compressed:
            data = zlib.decompress(data)
            if entry.size and len(data) != entry.size:
                raise ScsError(f"Entry {entry.hash:#018x} size mismatch")
        return data

    def read_path(self, path):
        h = cityhash64(path.encode("utf-8") if isinstance(path, str) else path)
        e = self.entries.get(h)
        if e is None:
            raise KeyError(path)
        return self.read_raw(e)

    @staticmethod
    def parse_dir_listing(data):
        subdirs, files = [], []
        for line in data.decode("utf-8", "surrogateescape").split("\n"):
            if not line:
                continue
            if line[0] == "*":
                subdirs.append(line[1:])
            else:
                files.append(line)
        return subdirs, files

    def build_tree(self, roots=None, extra_roots=()):
        if roots is None:
            roots = list(DEFAULT_ROOTS)
            base = os.path.splitext(os.path.basename(self.path))[0]
            for cand in (base, base.split("_", 1)[-1]):
                if cand and cand not in roots:
                    roots.append(cand)
            roots.extend(r for r in extra_roots if r not in roots)
        dirs, files, seen, queue = [], [], set(), []

        def enqueue(path):
            hh = cityhash64(path.encode("utf-8"))
            if hh in seen:
                return
            e = self.entries.get(hh)
            if e is None or not e.is_dir:
                return
            seen.add(hh); e.name = path; queue.append(path)

        for r in roots:
            enqueue(r)
        i = 0
        while i < len(queue):
            dpath = queue[i]; i += 1
            dirs.append(dpath)
            e = self.entries[cityhash64(dpath.encode("utf-8"))]
            try:
                data = self.read_raw(e)
            except ScsError:
                continue
            subdirs, dfiles = self.parse_dir_listing(data)
            prefix = (dpath + "/") if dpath else ""
            for sd in subdirs:
                enqueue(prefix + sd)
            for f in dfiles:
                fpath = prefix + f
                files.append(fpath)
                fe = self.entries.get(cityhash64(fpath.encode("utf-8")))
                if fe is not None:
                    fe.name = fpath
        for kf in KNOWN_FILES:
            fe = self.entries.get(cityhash64(kf.encode("utf-8")))
            if fe is not None and fe.name is None:
                fe.name = kf; files.append(kf)
        resolved = sum(1 for e in self.entries.values() if e.name is not None)
        return dirs, files, len(self.entries) - resolved
