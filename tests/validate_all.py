"""
Full real-task stress test: open EVERY .scs, walk EVERY entry, and exercise the
entire extraction pipeline (decompress store/zlib/gdeflate, reconstruct .dds for
tobj, decode encoded SII) -- reporting any error, without writing ~90 GB to disk.
"""
import os, sys, glob, time, traceback, collections
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from archive import open_archive
from hashfs2 import ScsError
import tobj, sii, gdeflate

GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"

print("native gdeflate:", "yes" if gdeflate._native else "no (pure python)")
t0 = time.time()
tot_files = tot_entries = tot_bytes = 0
errors = []
n_dds = n_dds_fail = n_orphan = n_empty = 0
comp = collections.Counter()
fmt = collections.Counter()
sii_seen = collections.Counter()      # encoded SII format -> entries decoded
per_archive = []

for p in sorted(glob.glob(os.path.join(GAME, "*.scs"))):
    name = os.path.basename(p)
    if os.path.getsize(p) == 0:
        continue
    tot_files += 1
    a_entries = a_bytes = a_err = 0
    ta = time.time()
    try:
        with open_archive(p) as a:
            has_tree = hasattr(a, "build_tree")
            if has_tree:
                dirs, files, unresolved = a.build_tree()
                n_orphan += unresolved
            for e in a.entries.values():
                if getattr(e, "is_dir", False):
                    continue
                comp[getattr(e, "compression", "?")] += 1
                try:
                    data = a.read_raw(e)
                except Exception as ex:
                    a_err += 1
                    errors.append((name, getattr(e, "name", None),
                                   getattr(e, "hash", None), "read", repr(ex)))
                    continue
                a_entries += 1
                a_bytes += len(data)
                if len(data) == 0:
                    n_empty += 1
                # encoded SII (3nK / ScsC / BSII) -> text
                sfmt = sii.detect(data)
                if sfmt not in (sii.TEXT, sii.UNKNOWN):
                    try:
                        out = sii.decode(data)
                        if out[:8] != b"SiiNunit":
                            raise ValueError(f"decoded to {out[:8]!r}, "
                                             f"not SiiNunit")
                        sii_seen[sfmt] += 1
                    except Exception as ex:
                        errors.append((name, e.name, e.hash, sfmt, repr(ex)))
                # tobj -> dds
                if getattr(e, "is_tobj", False) and e.name:
                    img = next((pt.header for pt in e.parts if pt.kind == 1), None)
                    if img and data:
                        try:
                            m = tobj.parse_image_meta(img)
                            if m and tobj.detect_format(m, len(data)):
                                fmt[m.dxgi] += 1
                                dds = tobj.write_dds(m, tobj.untile(data, m))
                                n_dds += 1
                            else:
                                n_dds_fail += 1
                        except Exception as ex:
                            n_dds_fail += 1
                            errors.append((name, e.name, e.hash, "dds", repr(ex)))
    except Exception as ex:
        errors.append((name, None, None, "archive", repr(ex)))
        traceback.print_exc()
    tot_entries += a_entries
    tot_bytes += a_bytes
    per_archive.append((name, a_entries, a_bytes, a_err, time.time()-ta))
    print(f"  {name:32} entries={a_entries:7} bytes={a_bytes/1e6:9.1f}MB "
          f"err={a_err} {time.time()-ta:6.1f}s", flush=True)

dt = time.time() - t0
print("\n" + "=" * 70)
print(f"archives={tot_files}  entries decompressed={tot_entries:,}  "
      f"total uncompressed={tot_bytes/1e9:.2f} GB")
print(f"time={dt/60:.1f} min  throughput={tot_bytes/dt/1e6:.0f} MB/s")
print(f"tobj->dds ok={n_dds:,} fail={n_dds_fail}  "
      f"empty={n_empty}  hash-only orphans={n_orphan}")
print("encoded SII decoded:",
      "  ".join(f"{k}={v:,}" for k, v in sorted(sii_seen.items())) or "none")
cn = {0:"store",16:"zlib",48:"gdeflate"}
print("compression:", "  ".join(f"{cn.get(k,k)}={v:,}" for k,v in sorted(comp.items())))
print("dds formats:", dict(fmt))
print(f"\nERRORS: {len(errors)}")
for e in errors[:60]:
    print("  ", e)
