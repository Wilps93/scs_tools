import os, sys, glob
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from archive import open_archive
from cityhash import cityhash64

GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"

# collect all unresolved orphan hashes across all archives
want = {}
for p in sorted(glob.glob(os.path.join(GAME, "*.scs"))):
    if os.path.getsize(p) == 0: continue
    try:
        with open_archive(p) as a:
            if not hasattr(a, "build_tree"): continue
            a.build_tree()
            for e in a.entries.values():
                if getattr(e, "name", None) is None and not e.is_dir:
                    head = None
                    try: head = a.read_raw(e)[:16]
                    except Exception: pass
                    want[e.hash] = (os.path.basename(p), head)
    except Exception:
        pass

print("orphans:", len(want))
for h,(arc,head) in want.items():
    print(f"  {h:016x} {arc} head={head}")

# candidate root-level engine files
dirs = ["", "def/", "ui/", "def/ui/", "system/"]
stems = ["online_data","online","online_stats","onlinestats","build_stat",
         "build_stats","buildstat","mod_metadata","modmeta","ui_black_bars",
         "ui_blackbars","black_bars","blackbars","loading_tips","loadingtips",
         "build_info","buildinfo","material","texture","font","mod_manager",
         "achievements","economy_data","game_data","ui_data","hud","hud_data",
         "credits","license","versions","version","manifest","package"]
exts = [".sii",".sui",".txt",".mat",".font",".cfg"]
cands = []
for d in dirs:
    for s in stems:
        for x in exts:
            cands.append(d+s+x)
cands += ["def/online_data.sii","version.txt","manifest.sii"]

hits = {}
for c in cands:
    h = cityhash64(c.encode())
    if h in want:
        hits[c] = want[h][0]
print("\nRESOLVED:")
for c,arc in hits.items(): print(f"  {c}  ({arc})")
print(f"resolved {len(hits)} / {len(want)}")
