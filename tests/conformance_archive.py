"""
Cross-check the Rust archive reader against the Python one on real archives.

Both implementations emit one line per entry -- hash, kind, decompressed size,
CityHash64 of the payload, resolved name -- and the lines must match exactly.
That covers the HashFS v2 index, name recovery through CityHash, and all three
payload kinds (store, zlib, GDeflate) in a single comparison, on real data
rather than fixtures.

Usage:
    python tests/conformance_archive.py [archive.scs ...] [--bin PATH]
                                        [--game DIR] [--all]

With no archives named it picks a small spread from the game directory,
including at least one with GDeflate texture payloads.
"""
import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
from archive import open_archive          # noqa: E402
from cityhash import cityhash64           # noqa: E402
from hashfs2 import ScsError              # noqa: E402

DEFAULT_GAME = os.path.dirname(os.path.dirname(HERE))
# A spread that exercises every payload kind without reading 100 GB.
DEFAULT_ARCHIVES = ["core.scs", "base_cfg.scs", "def.scs", "dlc_bobcat.scs",
                    "dlc_toys.scs", "locale.scs", "version.scs"]


def find_binary(explicit=None):
    cands = [explicit, os.environ.get("SCS_TOOL_RUST")]
    for profile in ("release", "debug"):
        for name in ("scs_tool.exe", "scs_tool"):
            cands.append(os.path.join(HERE, "..", "rust", "target", profile, name))
    for c in cands:
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    return None


def python_digest(path):
    """The same lines the Rust `digest` command prints."""
    out = []
    with open_archive(path) as a:
        a.build_tree()
        for h in sorted(a.entries):
            e = a.entries[h]
            kind = "d" if e.is_dir else "f"
            name = e.name or ""
            try:
                data = a.read_raw(e)
            except (ScsError, Exception) as ex:                  # noqa: BLE001
                out.append(f"{h:016x}\t{kind}\tERROR\t{ex}\t{name}")
                continue
            out.append(f"{h:016x}\t{kind}\t{len(data)}\t"
                       f"{cityhash64(data):016x}\t{name}")
    return out


def main(argv):
    exe = None
    game = DEFAULT_GAME
    want_all = False
    names = []
    i = 0
    while i < len(argv):
        if argv[i] == "--bin":
            i += 1
            exe = argv[i]
        elif argv[i] == "--game":
            i += 1
            game = argv[i]
        elif argv[i] == "--all":
            want_all = True
        else:
            names.append(argv[i])
        i += 1

    exe = find_binary(exe)
    if exe is None:
        print("skipped: no Rust binary (cargo build --release)")
        return 0

    if not names:
        if want_all:
            names = sorted(glob.glob(os.path.join(game, "*.scs")))
        else:
            names = [os.path.join(game, n) for n in DEFAULT_ARCHIVES]
    names = [n for n in names if os.path.isfile(n) and os.path.getsize(n) > 0]

    print(f"rust     : {exe}")
    print(f"archives : {len(names)}\n")

    total_entries = 0
    failed = []
    for path in names:
        base = os.path.basename(path)
        r = subprocess.run([exe, "digest", path], capture_output=True)
        if r.returncode != 0:
            failed.append((base, f"rust exited {r.returncode}: "
                                 f"{r.stderr.decode('utf-8', 'replace')[:200]}"))
            print(f"  {base:24} RUST FAILED")
            continue
        rust = r.stdout.decode("utf-8", "replace").replace("\r\n", "\n").splitlines()
        try:
            py = python_digest(path)
        except Exception as ex:                                  # noqa: BLE001
            failed.append((base, f"python failed: {ex!r}"))
            print(f"  {base:24} PYTHON FAILED")
            continue

        total_entries += len(py)
        if rust == py:
            print(f"  {base:24} ok   {len(py):7,} entries")
            continue

        # Report the first few differing lines rather than a wall of text.
        detail = []
        if len(rust) != len(py):
            detail.append(f"line count {len(rust)} vs {len(py)}")
        for n, (a, b) in enumerate(zip(py, rust)):
            if a != b:
                detail.append(f"line {n}:\n      python {a}\n      rust   {b}")
            if len(detail) >= 4:
                break
        failed.append((base, "\n    ".join(detail)))
        print(f"  {base:24} MISMATCH")

    print(f"\nentries compared: {total_entries:,}")
    if failed:
        print(f"\nFAILURES ({len(failed)}):")
        for base, why in failed:
            print(f"  {base}: {why}")
        return 1
    print("Rust and Python read these archives identically")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
