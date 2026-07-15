import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from archive import open_archive
import tobj

import glob
GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"
det = tot = 0
for p in sorted(glob.glob(os.path.join(GAME, "*.scs"))):
    if os.path.getsize(p) == 0 or det >= 3:
        continue
    try:
        with open_archive(p) as a:
            if not hasattr(a, "build_tree"):
                continue
            a.build_tree()
            for e in a.entries.values():
                if getattr(e, "is_tobj", 0) and e.name and e.name.endswith("_g.tobj") \
                   and "skybox" in e.name:
                    img = next((pt.header for pt in e.parts if pt.kind == 1), None)
                    if not img:
                        continue
                    payload = a.read_raw(e)   # >16 MB: exercises 24-bit wrap fix
                    m = tobj.parse_image_meta(img)
                    tot += 1
                    if tobj.detect_format(m, len(payload)):
                        det += 1
                        print(f"  {os.path.basename(p)}:{e.name[-34:]} "
                              f"{m.width}x{m.height} true={len(payload):,} "
                              f"field(wrapped)={e.size:,} dxgi={m.dxgi}")
                    if det >= 3:
                        break
    except Exception as ex:
        pass
print(f"#5 skybox _g (>16MB, was 'degenerate'): {det}/{tot} detected")
