import os,sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__),'..'))
import os, glob, time
from hashfs2 import HashFsV2, ScsError

GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"

total_e = total_u = 0
worst = []
t0 = time.time()
for p in sorted(glob.glob(os.path.join(GAME, "*.scs"))):
    name = os.path.basename(p)
    if os.path.getsize(p) == 0:
        continue
    try:
        with HashFsV2(p) as a:
            dirs, files, unresolved = a.build_tree()
            n = len(a.entries)
            total_e += n; total_u += unresolved
            if unresolved:
                worst.append((unresolved, n, name))
    except ScsError as ex:
        print(f"{name}: ScsError {ex}")
    except Exception as ex:
        print(f"{name}: {type(ex).__name__} {ex}")

print(f"\nScanned in {time.time()-t0:.1f}s")
print(f"TOTAL entries={total_e}  unresolved(hash-only)={total_u} "
      f"({100*total_u/max(total_e,1):.3f}%)")
print("\nArchives with unresolved entries (unresolved / total):")
for u, n, name in sorted(worst, reverse=True)[:30]:
    print(f"   {name:32} {u:6} / {n}")
