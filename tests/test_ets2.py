"""Save-game analysis.

There is no real ETS2 save in this repository, so the fixture is built to the
structure the delivery log is documented to have: a `delivery_log` unit whose
`entries` ID array orders `delivery_log_entry` units, each holding one flat
`params` string array.  That exercises the ordering, the prefix stripping and
every aggregate; what it cannot confirm is that the `params` slot numbers are
right, since those are community reverse engineering rather than spec.
"""
import json
import os
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import bsii
import ets2
from fuzz_bsii import enc_id, enc_string

fails = []


def check(name, got, want):
    ok = got == want
    if not ok:
        fails.append(f"{name}:\n    got  {got!r}\n    want {want!r}")
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")


def check_raises(name, exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc:
        print(f"  ok   {name}")
        return
    except Exception as ex:                                      # noqa: BLE001
        fails.append(f"{name}: raised {ex!r}, expected {exc.__name__}")
    else:
        fails.append(f"{name}: no error, expected {exc.__name__}")
    print(f"  FAIL {name}")


def params(source, dest, cargo, revenue, distance, truck, job):
    """A params array with the documented slots filled and the rest padded."""
    p = [""] * (ets2.MIN_PARAMS + 2)
    p[ets2.P_SOURCE_COMPANY] = source
    p[ets2.P_DESTINATION_COMPANY] = dest
    p[ets2.P_CARGO] = cargo
    p[ets2.P_REVENUE] = str(revenue)
    p[ets2.P_DISTANCE] = str(distance)
    p[ets2.P_TRUCK] = truck
    p[ets2.P_JOB_TYPE] = job
    return p


def build_save(entries, order=None):
    """A minimal BSII save holding a delivery log."""
    ids = [bsii.Id(nameless=100 + i) for i in range(len(entries))]
    order = ids if order is None else order

    out = [b"BSII", struct.pack("<I", 2)]
    # structure 1: delivery_log { entries: ID array }
    out += [b"\x00\0\0\0", b"\x01", struct.pack("<I", 1),
            enc_string(b"delivery_log"),
            struct.pack("<I", bsii.T_ID_ARRAY), enc_string(b"entries"),
            b"\x00\0\0\0"]
    # structure 2: delivery_log_entry { params: string array }
    out += [b"\x00\0\0\0", b"\x01", struct.pack("<I", 2),
            enc_string(b"delivery_log_entry"),
            struct.pack("<I", bsii.T_STRING_ARRAY), enc_string(b"params"),
            b"\x00\0\0\0"]
    # the log itself
    out += [struct.pack("<I", 1), enc_id(bsii.Id(nameless=1)),
            struct.pack("<I", len(order))] + [enc_id(i) for i in order]
    # the entries
    for i, p in zip(ids, entries):
        out += [struct.pack("<I", 2), enc_id(i), struct.pack("<I", len(p))]
        out += [enc_string(x.encode()) for x in p]
    out += [b"\x00\0\0\0", b"\x00"]
    return b"".join(out)


ENTRIES = [
    params("company.volatile.lkwlog.amsterdam", "company.volatile.stokes.berlin",
           "cargo.gravel", 16930.0, 362, "vehicle.mercedes.actros", "quick"),
    params("company.volatile.stokes.berlin", "company.volatile.tradeaux.paris",
           "cargo.acid", 24100.5, 640, "vehicle.scania.r", "cargo"),
    params("company.volatile.lkwlog.amsterdam", "company.volatile.tradeaux.paris",
           "cargo.gravel", 9000.0, 120, "vehicle.scania.s", "quick"),
]

print("save parsing")
save = ets2.load(build_save(ENTRIES))
check("delivery count", len(save.deliveries), 3)
d = save.deliveries[0]
check("source company", d.source_id, "lkwlog")
check("destination company", d.destination_id, "stokes")
check("cargo id", d.cargo_id, "gravel")
check("distance", d.distance_km, 362)
check("revenue", d.revenue, 16930.0)
check("truck brand", d.brand, "mercedes")
check("job type", d.job_type, "quick")

print("ordering follows the log, not the block order")
rev = list(reversed([bsii.Id(nameless=100 + i) for i in range(3)]))
check("reversed order", [x.cargo_id for x in
                         ets2.load(build_save(ENTRIES, order=rev)).deliveries],
      ["gravel", "acid", "gravel"])
# An ID the log points at but no block defines must be skipped, not crash.
missing = [bsii.Id(nameless=100), bsii.Id(nameless=999), bsii.Id(nameless=102)]
check("missing entry skipped",
      len(ets2.load(build_save(ENTRIES, order=missing)).deliveries), 2)

print("analytics")
stats = save.analytics()
check("count", stats["delivery_count"], 3)
check("total distance", stats["total_distance_km"], 1122)
check("total revenue", stats["total_revenue"], 50030.5)
check("average distance", round(stats["average_distance_km"], 2), 374.0)
check("revenue per km", round(stats["revenue_per_km"], 4), round(50030.5 / 1122, 4))
check("unique cargos", stats["unique_cargos"], ["acid", "gravel"])
check("unique companies", stats["unique_companies"],
      ["lkwlog", "stokes", "tradeaux"])
check("job types", stats["job_type_breakdown"], {"cargo": 1, "quick": 2})
check("brand distance", stats["brand_distance_km"],
      {"mercedes": 362, "scania": 760})
check("top cargo", stats["top_cargos"][0], ("gravel", 2))
check("no metadata section", "trailer_body_types" in stats, False)

print("malformed entries are dropped, not fatal")
short = ENTRIES + [["only", "three", "params"]]
check("short params dropped", len(ets2.load(build_save(short)).deliveries), 3)
bad = ENTRIES + [params("a", "b", "cargo.x", 1.0, 999, "vehicle.v", "j")]
bad[-1][ets2.P_DISTANCE] = "not-a-number"
check("unparsable number dropped",
      len(ets2.load(build_save(bad)).deliveries), 3)

print("rejects things that are not saves")
check_raises("text SII", ets2.SaveError, ets2.load, b"SiiNunit\n{\n}\n")

# A perfectly valid BSII file that simply is not a save.
not_a_save = b"".join([
    b"BSII", struct.pack("<I", 2),
    b"\x00\0\0\0", b"\x01", struct.pack("<I", 1), enc_string(b"user_profile"),
    struct.pack("<I", bsii.T_UINT32), enc_string(b"version"), b"\x00\0\0\0",
    struct.pack("<I", 1), enc_id(bsii.Id(nameless=1)), struct.pack("<I", 3),
    b"\x00\0\0\0", b"\x00"])
check_raises("no delivery_log", ets2.SaveError, ets2.load, not_a_save)

# A log whose entry structure lacks the params field is a structural surprise
# worth reporting rather than silently returning nothing.
no_params = b"".join([
    b"BSII", struct.pack("<I", 2),
    b"\x00\0\0\0", b"\x01", struct.pack("<I", 1), enc_string(b"delivery_log"),
    struct.pack("<I", bsii.T_ID_ARRAY), enc_string(b"entries"), b"\x00\0\0\0",
    b"\x00\0\0\0", b"\x01", struct.pack("<I", 2),
    enc_string(b"delivery_log_entry"),
    struct.pack("<I", bsii.T_UINT32), enc_string(b"other"), b"\x00\0\0\0",
    struct.pack("<I", 1), enc_id(bsii.Id(nameless=1)), struct.pack("<I", 0),
    struct.pack("<I", 2), enc_id(bsii.Id(nameless=2)), struct.pack("<I", 7),
    b"\x00\0\0\0", b"\x00"])
check_raises("entry without params", ets2.SaveError, ets2.load, no_params)

print("cargo definitions parsed from the game's own text")
CARGO_TEXT = """SiiNunit
{
cargo_data: cargo.acid
{
\tname: "@@cn_acid@@"
\tfragility: 0.6
\tadr_class: 8
\tgroup[]: liquid
\tvolume: 0.3
\tmass: 200
\tunit_reward_per_km: 0.33
\tbody_types[]: chemtank
}
cargo_data: cargo.gravel
{
\tname: "@@cn_gravel@@"
\tgroup[]: bulk
\tmass: 22000
\tbody_types[]: tipper
\tbody_types[]: dumper
}
}
"""
meta = ets2.parse_cargo_units(CARGO_TEXT)
check("two cargos", sorted(meta), ["acid", "gravel"])
check("adr class", meta["acid"].adr_class, 8)
check("groups", meta["acid"].groups, ("liquid",))
check("mass", meta["gravel"].mass, 22000.0)
check("multiple body types", meta["gravel"].body_types, ("tipper", "dumper"))
check("reward per km", meta["acid"].reward_per_km, 0.33)
check("name kept", meta["acid"].name, "@@cn_acid@@")

print("analytics with metadata")
stats2 = save.analytics(meta)
check("metadata hits", stats2["cargo_metadata_hits"], 3)
check("body types", stats2["trailer_body_types"],
      {"dumper": 2, "tipper": 2, "chemtank": 1})
check("cargo groups", stats2["cargo_groups"], {"bulk": 2, "liquid": 1})
check("adr classes", stats2["adr_classes"], {0: 2, 8: 1})
check("coverage", stats2["cargo_coverage"], {"hauled": 2, "available": 2})

print("report and CLI")
report = ets2.format_report(stats2)
check("report mentions deliveries", "deliveries        : 3" in report, True)
check("report mentions coverage", "cargo coverage" in report, True)
check("empty log reports zero",
      "deliveries        : 0" in ets2.format_report(
          ets2.Save(None, []).analytics()), True)

tmp = tempfile.mkdtemp(prefix="ets2_test_")
path = os.path.join(tmp, "game.sii")
with open(path, "wb") as fh:
    fh.write(build_save(ENTRIES))
r = subprocess.run([sys.executable, os.path.join(HERE, "..", "scs.py"),
                    "save", path, "--json"], capture_output=True, text=True)
check("CLI exits cleanly", r.returncode, 0)
try:
    out = json.loads(r.stdout)
    check("CLI json total distance", out["total_distance_km"], 1122)
except json.JSONDecodeError as ex:
    fails.append(f"CLI json: {ex}; stdout={r.stdout[:200]!r} "
                 f"stderr={r.stderr[:200]!r}")
    print("  FAIL CLI json")
r = subprocess.run([sys.executable, os.path.join(HERE, "..", "scs.py"),
                    "save", path], capture_output=True, text=True)
check("CLI report runs", "delivery log" in r.stdout, True)
r = subprocess.run([sys.executable, os.path.join(HERE, "..", "scs.py"),
                    "save", path, "--deliveries"], capture_output=True, text=True)
check("CLI delivery listing", r.stdout.count("\n"), 3)

import shutil
shutil.rmtree(tmp, ignore_errors=True)

print("\nFAILED" if fails else "\nall ETS2 save tests pass")
for f in fails:
    print("  " + f)
sys.exit(1 if fails else 0)
