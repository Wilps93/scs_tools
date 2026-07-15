import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from archive import open_archive
import tobj
from tests.test_tobj import retile

GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"

n = ok_det = ok_rt = 0
for arc in ["base.scs", "base_share.scs"]:
    with open_archive(os.path.join(GAME, arc)) as a:
        a.build_tree()
        for e in a.entries.values():
            if not (e.is_tobj and e.name and e.compression == 0x30):
                continue
            img = next((p.header for p in e.parts if p.kind == 1), None)
            if not img:
                continue
            m = tobj.parse_image_meta(img)
            if not m.is_cube:
                continue
            n += 1
            payload = a.read_raw(e)
            if tobj.detect_format(m, len(payload)):
                ok_det += 1
                tight = tobj.untile(payload, m)
                if retile(tight, m) == payload:
                    ok_rt += 1
                else:
                    print("  cube roundtrip FAIL", e.name[-40:], m)
            else:
                print("  cube detect FAIL", e.name[-40:], img.hex(), len(payload))
            if n >= 40:
                break
    if n >= 40:
        break
print(f"cubemaps tested={n} detected={ok_det} roundtrip_ok={ok_rt}")
