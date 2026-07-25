"""
Cross-check the Rust save analysis against the Python one.

Runs both over a synthetic save built to the structure the delivery log is
documented to have, with and without cargo metadata read from the installed
game, and requires the report text and the JSON to match.

Line endings are normalised before comparing: Python's print writes CRLF on
Windows and Rust's does not, which is a difference in the runtime rather than
in either implementation.

Usage:
    python tests/conformance_save.py [--bin PATH] [--game DIR]
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import bsii                                     # noqa: E402
import ets2                                     # noqa: E402
from conformance_archive import find_binary, DEFAULT_GAME     # noqa: E402
from fuzz_bsii import enc_id, enc_string        # noqa: E402


def params(source, dest, cargo, revenue, distance, truck, job):
    p = [""] * (ets2.MIN_PARAMS + 2)
    p[ets2.P_SOURCE_COMPANY] = source
    p[ets2.P_DESTINATION_COMPANY] = dest
    p[ets2.P_CARGO] = cargo
    p[ets2.P_REVENUE] = str(revenue)
    p[ets2.P_DISTANCE] = str(distance)
    p[ets2.P_TRUCK] = truck
    p[ets2.P_JOB_TYPE] = job
    return p


# Cargos and companies that exist in the real game, so `--game` finds metadata.
ENTRIES = [
    params("company.volatile.lkwlog.amsterdam", "company.volatile.stokes.berlin",
           "cargo.gravel", 16930.0, 362, "vehicle.mercedes.actros", "quick"),
    params("company.volatile.stokes.berlin", "company.volatile.tradeaux.paris",
           "cargo.acid", 24100.5, 640, "vehicle.scania.r", "cargo"),
    params("company.volatile.lkwlog.amsterdam", "company.volatile.tradeaux.paris",
           "cargo.gravel", 9000.0, 120, "vehicle.scania.s", "quick"),
    params("company.volatile.itcc.roma", "company.volatile.lkwlog.amsterdam",
           "cargo.cement", 31200.0, 1480, "vehicle.volvo.fh16", "cargo"),
    # A tie on revenue that exercises the rounding: totals land on a .5
    params("company.volatile.itcc.roma", "company.volatile.stokes.berlin",
           "cargo.wood", 500.0, 55, "vehicle.daf.xf", "quick"),
]


def build_save(entries):
    ids = [bsii.Id(nameless=100 + i) for i in range(len(entries))]
    out = [b"BSII", struct.pack("<I", 2)]
    out += [b"\x00\0\0\0", b"\x01", struct.pack("<I", 1),
            enc_string(b"delivery_log"),
            struct.pack("<I", bsii.T_ID_ARRAY), enc_string(b"entries"),
            b"\x00\0\0\0"]
    out += [b"\x00\0\0\0", b"\x01", struct.pack("<I", 2),
            enc_string(b"delivery_log_entry"),
            struct.pack("<I", bsii.T_STRING_ARRAY), enc_string(b"params"),
            b"\x00\0\0\0"]
    out += [struct.pack("<I", 1), enc_id(bsii.Id(nameless=1)),
            struct.pack("<I", len(ids))] + [enc_id(i) for i in ids]
    for i, p in zip(ids, entries):
        out += [struct.pack("<I", 2), enc_id(i), struct.pack("<I", len(p))]
        out += [enc_string(x.encode()) for x in p]
    out += [b"\x00\0\0\0", b"\x00"]
    return b"".join(out)


def norm(data):
    return data.replace(b"\r\n", b"\n")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True)
    return r.returncode, norm(r.stdout), r.stderr.decode("utf-8", "replace")


def main(argv):
    exe = None
    game = DEFAULT_GAME
    i = 0
    while i < len(argv):
        if argv[i] == "--bin":
            i += 1
            exe = argv[i]
        elif argv[i] == "--game":
            i += 1
            game = argv[i]
        i += 1

    exe = find_binary(exe)
    if exe is None:
        print("skipped: no Rust binary (cargo build --release)")
        return 0
    py = [sys.executable, os.path.join(HERE, "..", "scs.py")]
    print(f"rust : {exe}\n")

    tmp = tempfile.mkdtemp(prefix="save_conf_")
    path = os.path.join(tmp, "game.sii")
    with open(path, "wb") as fh:
        fh.write(build_save(ENTRIES))

    failures = []

    def compare(label, args, as_json=False):
        rc_r, out_r, err_r = run([exe, "save", path] + args)
        rc_p, out_p, err_p = run(py + ["save", path] + args)
        if rc_r != 0 or rc_p != 0:
            failures.append((label, f"rust rc={rc_r} ({err_r[:120]}) "
                                    f"python rc={rc_p} ({err_p[:120]})"))
            print(f"  {label:24} FAILED TO RUN")
            return
        if as_json:
            a, b = json.loads(out_r), json.loads(out_p)
            if a == b:
                print(f"  {label:24} ok")
                return
            keys = set(a) | set(b)
            detail = [f"{k}: rust={a.get(k)!r} python={b.get(k)!r}"
                      for k in sorted(keys) if a.get(k) != b.get(k)]
            failures.append((label, "; ".join(detail[:4])))
            print(f"  {label:24} MISMATCH")
            return
        if out_r == out_p:
            print(f"  {label:24} ok")
            return
        first = next((f"line {n}: rust={x!r} python={y!r}"
                      for n, (x, y) in enumerate(zip(out_r.split(b"\n"),
                                                     out_p.split(b"\n")))
                      if x != y), "length differs")
        failures.append((label, first))
        print(f"  {label:24} MISMATCH")

    compare("report", [])
    compare("json", ["--json"], as_json=True)
    compare("deliveries", ["--deliveries"])
    if os.path.isdir(game):
        compare("report --game", ["--game", game])
        compare("json --game", ["--game", game, "--json"], as_json=True)
    else:
        print(f"  (skipping --game: {game} not found)")

    shutil.rmtree(tmp, ignore_errors=True)
    if failures:
        print(f"\nFAILURES ({len(failures)}):")
        for label, why in failures:
            print(f"  {label}: {why}")
        return 1
    print("\nRust and Python analyse this save identically")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
