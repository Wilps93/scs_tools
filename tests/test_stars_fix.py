import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from archive import open_archive
import gdeflate, tobj

GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"
names = ("asset/skybox/shared/stars.tobj", "asset/skybox/shared/stars01.tobj")

for use_native in (True, False):
    saved = gdeflate._native
    if not use_native:
        gdeflate._native = None
    print(f"\n### native={'yes' if gdeflate._native else 'no'} ###")
    with open_archive(os.path.join(GAME, "base_share.scs")) as a:
        a.build_tree()
        for e in a.entries.values():
            if getattr(e, "name", None) in names:
                try:
                    data = a.read_raw(e)
                    img = next(p.header for p in e.parts if p.kind == 1)
                    m = tobj.parse_image_meta(img)
                    ok = tobj.detect_format(m, len(data))
                    dds = tobj.write_dds(m, tobj.untile(data, m)) if ok else None
                    print(f"  {e.name}: decompressed={len(data):,} "
                          f"detect={ok} {m.width}x{m.height} dxgi={m.dxgi} "
                          f"dds={len(dds) if dds else None}")
                except Exception as ex:
                    print(f"  {e.name}: FAIL {type(ex).__name__}: {ex}")
    gdeflate._native = saved
