"""Synthesize a minimal valid HashFS v1 archive and read it back."""
import os, sys, struct, zlib
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from cityhash import cityhash64
from archive import open_archive

sp = r"C:\Users\Wilps\AppData\Local\Temp\claude\f--SteamLibrary-steamapps-common-Euro-Truck-Simulator-2\963393cd-f382-433a-bea8-95edce25b2b4\scratchpad"
path = os.path.join(sp, "test_v1.scs")

# entries: root "" (dir listing) and "hello.txt"
root_listing = b"*sub\nhello.txt\n"           # one subdir 'sub', one file
sub_listing = b"deep.txt\n"
hello = b"Hello HashFS v1!"
deep = b"deep content"

items = [
    ("", root_listing, 0x1),          # dir
    ("sub", sub_listing, 0x1),        # dir
    ("hello.txt", hello, 0x0),        # file (store)
    ("sub/deep.txt", deep, 0x2),      # file (compressed)
]

HEADER = 20
data = bytearray()
entries = []
off = HEADER + 0  # data starts after header; entry table goes last
# first lay out payloads
payloads = []
for name, content, flags in items:
    if flags & 0x2:
        stored = zlib.compress(content, 9)
    else:
        stored = content
    payloads.append(stored)

# compute offsets (payloads right after header)
cur = HEADER
meta = []
for (name, content, flags), stored in zip(items, payloads):
    meta.append((cityhash64(name.encode()), cur, flags, zlib.crc32(content) & 0xFFFFFFFF,
                 len(content), len(stored)))
    cur += len(stored)
entry_offset = cur

blob = bytearray()
blob += struct.pack("<4sHH4sII", b"SCS#", 1, 0, b"CITY", len(items), entry_offset)
for stored in payloads:
    blob += stored
for (h, o, fl, crc, sz, zsz) in meta:
    blob += struct.pack("<QQIIII", h, o, fl, crc, sz, zsz)

open(path, "wb").write(blob)
print("wrote", path, len(blob), "bytes")

with open_archive(path) as a:
    print("format:", a.format_name)
    dirs, files, unresolved = a.build_tree()
    print("dirs:", dirs)
    print("files:", files, "unresolved:", unresolved)
    print("read hello.txt:", a.read_path("hello.txt"))
    print("read sub/deep.txt:", a.read_path("sub/deep.txt"))
    for label, val in a.describe():
        print(f"  {label}: {val}")
