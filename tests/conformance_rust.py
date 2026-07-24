"""
Cross-check the Rust port against the Python implementation.

While the port is in progress the two implementations have to agree exactly --
not "modulo known differences" like `fuzz_bsii.py` allows for the third-party
reference, but byte for byte.  Any divergence is a port bug in one of them.

The corpus is the one `fuzz_bsii.py` generates, extended with the two value
types that reference lacks (0x0A array-of-vec3s, 0x17 vec4s) and with the
layered `3nK` and `ScsC` wrappers.

Usage:
    python tests/conformance_rust.py [count] [--bin PATH] [--seed N] [--keep]

PATH defaults to $SCS_TOOL_RUST, then to rust/target/release/scs_tool[.exe],
then the debug build.  With no binary the test reports that and skips.
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import bsii
import sii
import sii3nk
import fuzz_bsii as F

ALL_TYPES = F.COMPARABLE + F.OURS_ONLY


def find_binary(explicit=None):
    candidates = [explicit, os.environ.get("SCS_TOOL_RUST")]
    for profile in ("release", "debug"):
        for name in ("scs_tool.exe", "scs_tool"):
            candidates.append(os.path.join(HERE, "..", "rust", "target",
                                           profile, name))
    for c in candidates:
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    return None


def run_rust(exe, path):
    r = subprocess.run([exe, "sii", path], capture_output=True)
    if r.returncode != 0:
        return None, r.stderr.decode("utf-8", "replace").strip()
    return r.stdout.replace(b"\r\n", b"\n"), None


def main(argv):
    count, seed, exe_arg, keep = 400, 0xC0FFEE, None, False
    rest = []
    i = 0
    while i < len(argv):
        if argv[i] == "--bin":
            i += 1
            exe_arg = argv[i]
        elif argv[i] == "--seed":
            i += 1
            seed = int(argv[i], 0)
        elif argv[i] == "--keep":
            keep = True
        else:
            rest.append(argv[i])
        i += 1
    if rest:
        count = int(rest[0])

    exe = find_binary(exe_arg)
    print(f"cases   : {count}")
    print(f"seed    : {seed:#x}")
    print(f"rust    : {exe or 'NOT BUILT -- run: cargo build --release'}")
    if exe is None:
        print("\nskipped: no Rust binary to compare against")
        return 0

    import random
    rng = random.Random(seed)
    tmp = tempfile.mkdtemp(prefix="rust_conf_")
    path = os.path.join(tmp, "case.sii")

    same = 0
    wrapped = {"plain": 0, "3nk": 0, "scsc": 0}
    diffs = []
    errors = []

    for case in range(count):
        version = rng.choice([1, 2, 3])
        data, _ = F.gen_file(rng, version=version, types=ALL_TYPES)

        # Rotate through the layerings so the wrappers are covered too.
        kind = ["plain", "3nk", "scsc"][case % 3]
        if kind == "3nk":
            s = rng.randrange(256)
            blob = bytes([0x33, 0x6E, 0x4B, 0x01, 0x00, s]) + bytes(
                b ^ sii3nk.KEY[(s + j) & 0xFF] for j, b in enumerate(data))
        elif kind == "scsc":
            blob = F.make_scsc(data, rng)
        else:
            blob = data
        wrapped[kind] += 1

        try:
            ours = sii.decode(blob)
        except sii.SiiError as ex:
            errors.append((case, kind, f"python failed: {ex}"))
            continue

        with open(path, "wb") as fh:
            fh.write(blob)
        theirs, err = run_rust(exe, path)
        if theirs is None:
            errors.append((case, kind, f"rust failed: {err}"))
            continue

        if theirs == ours:
            same += 1
        else:
            diffs.append((case, kind, first_diff(ours, theirs), blob))

    print(f"\nlayerings    : " +
          "  ".join(f"{k}={v}" for k, v in wrapped.items()))
    print(f"identical    : {same}/{count}")
    print(f"divergent    : {len(diffs)}")
    print(f"errors       : {len(errors)}")

    for case, kind, why in errors[:20]:
        print(f"  ERROR case {case} ({kind}): {why}")
    for case, kind, detail, blob in diffs[:20]:
        print(f"  DIFF  case {case} ({kind}): {detail}")
    if (diffs or errors) and keep:
        for case, _, _, blob in diffs:
            with open(os.path.join(tmp, f"diff_{case}.sii"), "wb") as fh:
                fh.write(blob)
        print(f"\n  inputs kept in {tmp}")
    elif not keep:
        shutil.rmtree(tmp, ignore_errors=True)

    ok = not diffs and not errors
    print("\nRust and Python agree byte for byte" if ok else "\nMISMATCH")
    return 0 if ok else 1


def first_diff(a, b):
    la, lb = a.split(b"\n"), b.split(b"\n")
    for i in range(max(len(la), len(lb))):
        x = la[i] if i < len(la) else b"<eof>"
        y = lb[i] if i < len(lb) else b"<eof>"
        if x != y:
            return f"line {i}: python={x!r} rust={y!r}"
    return "identical?"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
