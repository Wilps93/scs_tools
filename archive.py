"""
Unified opener for the three container formats that use the .scs extension:
HashFS v2, HashFS v1, and plain ZIP.  `open_archive(path)` sniffs the header and
returns a reader with a common interface:

    with open_archive(path) as a:
        a.format_name                      # "HashFS v2" / "HashFS v1" / "ZIP"
        a.describe()                       # [(label, value), ...] for `info`
        dirs, files, unresolved = a.build_tree()
        for e in a.entries.values():       # e.name, e.is_dir, e.is_tobj,
            data = a.read_raw(e)           #   e.size, e.compression, e.parts, e.hash
        data = a.read_path("def/city.sii")
"""

import struct
import zipfile

from hashfs2 import HashFsV2, ScsError
from hashfs1 import HashFsV1


class _ZipEntry:
    __slots__ = ("name", "is_dir", "is_tobj", "size", "compression",
                 "parts", "hash", "_info")

    def __init__(self, info):
        self._info = info
        self.name = info.filename
        self.is_dir = info.is_dir()
        self.is_tobj = False
        self.size = info.file_size
        self.compression = info.compress_type
        self.parts = []
        self.hash = None


class ZipArchive:
    format_name = "ZIP"

    def __init__(self, path):
        self.path = path
        self._zf = None
        self.entries = {}
        self.header = {}

    def __enter__(self):
        self.mount(); return self

    def __exit__(self, *a):
        self.close()

    def mount(self):
        self._zf = zipfile.ZipFile(self.path, "r")
        for info in self._zf.infolist():
            self.entries[info.filename] = _ZipEntry(info)
        return self

    def close(self):
        if self._zf:
            self._zf.close(); self._zf = None

    def read_raw(self, entry):
        return self._zf.read(entry._info)

    def read_path(self, path):
        try:
            return self._zf.read(path)
        except KeyError:
            raise KeyError(path)

    def build_tree(self):
        dirs = [e.name for e in self.entries.values() if e.is_dir]
        files = [e.name for e in self.entries.values() if not e.is_dir]
        return dirs, files, 0

    def describe(self):
        return [("format", "ZIP"),
                ("members", str(len(self.entries)))]


def _hashfs_describe_v2(a):
    h = a.header
    dirs, files, unresolved = a.build_tree()
    ndir = sum(1 for e in a.entries.values() if e.is_dir)
    ntobj = sum(1 for e in a.entries.values() if e.is_tobj)
    comp = {}
    for e in a.entries.values():
        comp[e.compression] = comp.get(e.compression, 0) + 1
    names = {0x00: "store", 0x10: "zlib", 0x30: "gdeflate"}
    return [
        ("format", f"HashFS v{h['version']} (salt={h['salt']}, hash={h['hash_method'].decode()})"),
        ("entries", f"{h['entry_count']:,}"),
        ("directories", f"{ndir:,}"), ("files", f"{len(a.entries)-ndir:,}"),
        ("tobj textures", f"{ntobj:,}"),
        ("resolved names", f"{len(a.entries)-unresolved:,}/{len(a.entries):,} (orphans: {unresolved})"),
        ("compression", "  ".join(f"{names.get(k, hex(k))}={v:,}" for k, v in sorted(comp.items()))),
    ]


def _hashfs_describe_v1(a):
    h = a.header
    dirs, files, unresolved = a.build_tree()
    ndir = sum(1 for e in a.entries.values() if e.is_dir)
    ncomp = sum(1 for e in a.entries.values() if e.is_compressed)
    return [
        ("format", f"HashFS v{h['version']} (salt={h['salt']}, hash={h['hash_method'].decode()})"),
        ("entries", f"{h['entry_count']:,}"),
        ("directories", f"{ndir:,}"), ("files", f"{len(a.entries)-ndir:,}"),
        ("resolved names", f"{len(a.entries)-unresolved:,}/{len(a.entries):,} (orphans: {unresolved})"),
        ("compression", f"zlib={ncomp:,}  store={len(a.entries)-ncomp:,}"),
    ]


def open_archive(path):
    """Sniff the header and return the appropriate reader (mounted)."""
    with open(path, "rb") as fh:
        magic = fh.read(8)
    if magic[:4] == b"SCS#":
        version = struct.unpack_from("<H", magic, 4)[0]
        if version == 2:
            a = HashFsV2(path); a.format_name = "HashFS v2"
            a.describe = lambda a=a: _hashfs_describe_v2(a)
            return a.mount()
        if version == 1:
            a = HashFsV1(path); a.format_name = "HashFS v1"
            a.describe = lambda a=a: _hashfs_describe_v1(a)
            return a.mount()
        raise ScsError(f"Unsupported HashFS version {version}")
    if magic[:2] == b"PK":
        return ZipArchive(path).mount()
    raise ScsError("Unrecognized .scs container (not HashFS or ZIP)")
