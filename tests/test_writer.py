import os, sys, tempfile, shutil
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import writer
from hashfs2 import HashFsV2

# Build a sample directory tree
src = tempfile.mkdtemp(prefix="scs_src_")
tree = {
    "manifest.sii": b"SiiNunit{ }\n",
    "def/city.sii": b"city data " * 500,          # compressible
    "def/vehicle/truck/a.sii": b"a" * 3,
    "def/vehicle/truck/b.sui": bytes(range(256)) * 40,
    "material/ui/x.mat": os.urandom(5000),         # incompressible
    "locale/en_us/local.sii": "юникод текст".encode("utf-8"),
    "empty.txt": b"",
}
for rel, data in tree.items():
    p = os.path.join(src, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)

for compress in (True, False):
    arc = os.path.join(tempfile.gettempdir(), f"scs_test_{compress}.scs")
    n_entries, n_files = writer.create_v2(arc, src, compress=compress)
    with HashFsV2(arc) as a:
        dirs, files, unresolved = a.build_tree()
        got = {}
        for fp in files:
            got[fp] = a.read_path(fp)
    ok = (got == tree) and unresolved == 0
    print(f"compress={compress}: entries={n_entries} files={len(files)} "
          f"unresolved={unresolved} size={os.path.getsize(arc)} -> "
          f"{'ROUND-TRIP OK' if ok else 'MISMATCH'}")
    if not ok:
        for k in set(tree) | set(got):
            if tree.get(k) != got.get(k):
                print("   DIFF", k, len(tree.get(k, b'')), "vs", len(got.get(k, b'') or b''))
    os.remove(arc)

shutil.rmtree(src, ignore_errors=True)
