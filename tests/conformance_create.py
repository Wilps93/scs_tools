"""
Cross-check the two HashFS v2 writers.

Each implementation packs the same tree, then **the other one reads it back**.
That is the check that matters for a writer: byte-identical archives are not
the goal and not achievable -- miniz_oxide and zlib make different (both valid)
deflate streams, so the files differ in size -- but every payload, name and
directory listing has to survive the round trip through either reader.

Usage:
    python tests/conformance_create.py [--bin PATH] [--keep]
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from archive import open_archive               # noqa: E402
from conformance_archive import find_binary    # noqa: E402

# A tree that covers compressible, incompressible, empty, nested and non-ASCII.
TREE = {
    "manifest.sii": b"SiiNunit{ }\n",
    "def/city/berlin.sii": b"city data " * 500,
    "def/city/a.sui": b"abc",
    "def/vehicle/truck/b.sui": bytes(range(256)) * 40,
    "material/ui/x.mat": bytes((i * 37 + 11) & 0xFF for i in range(5000)),
    "locale/en_us/local.sii": "юникод текст".encode("utf-8"),
    "empty.txt": b"",
}

fails = []


def check(name, ok, detail=""):
    if not ok:
        fails.append(f"{name}: {detail}")
    print(f"  {'ok  ' if ok else 'FAIL'} {name}{'' if ok else '  ' + detail}")


def main(argv):
    exe = None
    keep = False
    i = 0
    while i < len(argv):
        if argv[i] == "--bin":
            i += 1
            exe = argv[i]
        elif argv[i] == "--keep":
            keep = True
        i += 1

    exe = find_binary(exe)
    if exe is None:
        print("skipped: no Rust binary (cargo build --release)")
        return 0
    print(f"rust : {exe}\n")

    tmp = tempfile.mkdtemp(prefix="create_conf_")
    src = os.path.join(tmp, "src")
    for rel, data in TREE.items():
        path = os.path.join(src, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)

    rust_scs = os.path.join(tmp, "rust.scs")
    py_scs = os.path.join(tmp, "py.scs")
    r = subprocess.run([exe, "create", rust_scs, src], capture_output=True)
    p = subprocess.run([sys.executable, os.path.join(HERE, "..", "scs.py"),
                        "create", py_scs, src], capture_output=True)
    check("rust create", r.returncode == 0, r.stderr.decode("utf-8", "replace")[:200])
    check("python create", p.returncode == 0, p.stderr.decode("utf-8", "replace")[:200])
    if fails:
        return 1

    def read_with_python(path):
        with open_archive(path) as a:
            _, files, unresolved = a.build_tree()
            return {f: a.read_path(f) for f in files}, unresolved

    def read_with_rust(path):
        listed = subprocess.run([exe, "list", path], capture_output=True)
        names = listed.stdout.decode("utf-8", "replace").split()
        out = {}
        for n in names:
            got = subprocess.run([exe, "cat", path, n], capture_output=True)
            out[n] = got.stdout
        return out

    for label, archive in (("python reads rust", rust_scs),
                           ("rust reads python", py_scs)):
        if label.startswith("python"):
            got, unresolved = read_with_python(archive)
            check(f"{label}: no orphans", unresolved == 0, f"{unresolved} unresolved")
        else:
            got = read_with_rust(archive)
        check(f"{label}: file set", set(got) == set(TREE),
              f"only-archive={sorted(set(got) - set(TREE))} "
              f"only-source={sorted(set(TREE) - set(got))}")
        bad = [k for k in set(got) & set(TREE) if got[k] != TREE[k]]
        check(f"{label}: contents", not bad, f"{len(bad)} differ, e.g. {bad[:3]}")

    # Both are valid archives, but not the same bytes: different deflate coders.
    size_r = os.path.getsize(rust_scs)
    size_p = os.path.getsize(py_scs)
    print(f"\n  (rust {size_r:,} bytes, python {size_p:,} bytes -- deflate "
          f"streams differ by design)")

    if keep:
        print(f"  archives kept in {tmp}")
    else:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\nFAILED" if fails else "\nBoth writers produce archives either reader accepts")
    for f in fails:
        print("  " + f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
