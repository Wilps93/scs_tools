import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from hashfs2 import HashFsV2
import tobj

GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"
sp = r"C:\Users\Wilps\AppData\Local\Temp\claude\f--SteamLibrary-steamapps-common-Euro-Truck-Simulator-2\963393cd-f382-433a-bea8-95edce25b2b4\scratchpad"

# --- cubemap ---
found = False
for arc in ["base.scs", "base_share.scs", "base_vehicle.scs"]:
    with HashFsV2(os.path.join(GAME, arc)) as a:
        a.build_tree()
        for e in a.entries.values():
            if e.is_tobj and e.name and "cubemap" in e.name:
                img = next((p.header for p in e.parts if p.kind == 1), None)
                m = tobj.parse_image_meta(img)
                ok = tobj.detect_format(m, e.size)
                print(f"CUBEMAP {e.name[-42:]} {m.width}x{m.height} cube={m.is_cube} "
                      f"faces={m.faces} img={img.hex()} detect={ok} -> {m}")
                if ok:
                    dds = tobj.tobj_to_dds(a.read_raw(e), img)
                    open(os.path.join(sp, "cube_test.dds"), "wb").write(dds)
                    print("  wrote cube_test.dds", len(dds))
                found = True
                break
    if found:
        break

# --- RGBA8 open with Pillow ---
with HashFsV2(os.path.join(GAME, "dlc_metallics.scs")) as a:
    a.build_tree()
    e = next(x for x in a.entries.values()
             if x.name and x.name.endswith("met_color1.dlc_metallics.tobj"))
    img = next(p.header for p in e.parts if p.kind == 1)
    dds = tobj.tobj_to_dds(a.read_raw(e), img)
    p = os.path.join(sp, "met_color1.dds")
    open(p, "wb").write(dds)
    print("wrote met_color1.dds", len(dds))
    try:
        from PIL import Image
        im = Image.open(p); im.load()
        print("Pillow opened met_color1:", im.size, im.mode)
    except Exception as ex:
        print("Pillow:", type(ex).__name__, ex)

# --- a BC7 diffuse open with Pillow ---
with HashFsV2(os.path.join(GAME, "dlc_rims.scs")) as a:
    a.build_tree()
    e = next(x for x in a.entries.values()
             if x.name and x.name.endswith("rear_hub_01_paintable_c.tobj"))
    img = next(p.header for p in e.parts if p.kind == 1)
    m = tobj.parse_image_meta(img); tobj.detect_format(m, e.size)
    print("BC diffuse:", m)
    dds = tobj.tobj_to_dds(a.read_raw(e), img)
    p = os.path.join(sp, "hub_c.dds"); open(p, "wb").write(dds)
    try:
        from PIL import Image
        im = Image.open(p); im.load()
        print("Pillow opened hub_c:", im.size, im.mode)
    except Exception as ex:
        print("Pillow hub_c:", type(ex).__name__, ex)
