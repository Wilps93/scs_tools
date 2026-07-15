import os,sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__),'..'))
import os, time, random
from hashfs2 import HashFsV2
import gdeflate

GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"

random.seed(1)
archives = ["dlc_metallics.scs", "dlc_metallics2.scs", "dlc_rims.scs",
            "dlc_toys.scs", "effect.scs", "base_vehicle.scs"]

grand_ok = grand_fail = 0
t0 = time.time()
for arc in archives:
    p = os.path.join(GAME, arc)
    if not os.path.exists(p):
        continue
    with HashFsV2(p) as a:
        a.build_tree()
        tobjs = [e for e in a.entries.values()
                 if e.is_tobj and e.compression == 0x30 and e.name]
        random.shuffle(tobjs)
        sample = tobjs[:25]
        ok = fail = 0
        for e in sample:
            a._fh.seek(e.offset)
            raw = a._fh.read(e.zsize)
            try:
                out = gdeflate.decompress(raw, e.size)
                assert len(out) == e.size
                ok += 1
            except Exception as ex:
                fail += 1
                print(f"  FAIL {arc}:{e.name[-40:]} {type(ex).__name__}: {ex}")
        grand_ok += ok; grand_fail += fail
        print(f"{arc:24} tobj={len(tobjs):5}  sampled {len(sample)}: OK={ok} FAIL={fail}")

print(f"\nTOTAL sampled: OK={grand_ok} FAIL={grand_fail} in {time.time()-t0:.1f}s")
