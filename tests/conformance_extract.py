"""
Extract the same archive with both implementations and compare the trees.

Where `conformance_archive.py` checks the payloads coming out of the reader,
this checks everything built on top of them: name resolution, the `_orphans`
naming, encoded-SII decoding, and the texture path -- tobj metadata, D3D12
un-padding, DDS headers and the reconstructed `.tobj` sidecars.

Usage:
    python tests/conformance_extract.py [archive.scs ...] [--bin PATH]
                                        [--keep]
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from conformance_archive import find_binary, DEFAULT_GAME    # noqa: E402

# Small archives that between them cover textures, orphans and encoded SII.
DEFAULT_ARCHIVES = ["core.scs", "base_cfg.scs", "dlc_bobcat.scs", "locale.scs"]


def tree_digest(root):
    """Relative path -> SHA-256, for every file under `root`."""
    out = {}
    for dirpath, _, names in os.walk(root):
        for name in names:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace("\\", "/")
            with open(path, "rb") as fh:
                out[rel] = hashlib.sha256(fh.read()).hexdigest()
    return out


def main(argv):
    exe = None
    keep = False
    names = []
    i = 0
    while i < len(argv):
        if argv[i] == "--bin":
            i += 1
            exe = argv[i]
        elif argv[i] == "--keep":
            keep = True
        else:
            names.append(argv[i])
        i += 1

    exe = find_binary(exe)
    if exe is None:
        print("skipped: no Rust binary (cargo build --release)")
        return 0
    if not names:
        names = [os.path.join(DEFAULT_GAME, n) for n in DEFAULT_ARCHIVES]
    names = [n for n in names if os.path.isfile(n) and os.path.getsize(n) > 0]

    print(f"rust     : {exe}")
    print(f"archives : {len(names)}\n")

    tmp = tempfile.mkdtemp(prefix="extract_conf_")
    failures = []
    total_files = 0
    for path in names:
        base = os.path.basename(path)
        rust_dir = os.path.join(tmp, base, "rust")
        py_dir = os.path.join(tmp, base, "py")

        r = subprocess.run([exe, "extract", path, rust_dir], capture_output=True)
        p = subprocess.run(
            [sys.executable, os.path.join(HERE, "..", "scs.py"), "extract", path, py_dir],
            capture_output=True)
        if r.returncode != 0 or p.returncode != 0:
            failures.append((base, f"rust rc={r.returncode} python rc={p.returncode}: "
                                   f"{r.stderr.decode('utf-8', 'replace')[:200]}"))
            print(f"  {base:24} EXTRACT FAILED")
            continue

        rust = tree_digest(rust_dir)
        py = tree_digest(py_dir)
        total_files += len(py)
        only_rust = sorted(set(rust) - set(py))
        only_py = sorted(set(py) - set(rust))
        differing = sorted(k for k in set(rust) & set(py) if rust[k] != py[k])
        if not (only_rust or only_py or differing):
            print(f"  {base:24} ok   {len(py):6,} files")
            continue
        detail = []
        if only_rust:
            detail.append(f"{len(only_rust)} only in rust, e.g. {only_rust[:3]}")
        if only_py:
            detail.append(f"{len(only_py)} only in python, e.g. {only_py[:3]}")
        if differing:
            detail.append(f"{len(differing)} differing, e.g. {differing[:3]}")
        failures.append((base, "; ".join(detail)))
        print(f"  {base:24} MISMATCH")

    print(f"\nfiles compared: {total_files:,}")
    if keep:
        print(f"trees kept in {tmp}")
    else:
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        print(f"\nFAILURES ({len(failures)}):")
        for base, why in failures:
            print(f"  {base}: {why}")
        return 1
    print("Rust and Python extract these archives identically")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
