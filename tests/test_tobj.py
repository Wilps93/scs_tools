import os, sys, struct
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from hashfs2 import HashFsV2
import tobj

GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"

def retile(tight, meta):
    """Re-apply D3D12 padding to a tight buffer -> should reproduce payload."""
    w,h,mips,faces,block,bpp = (meta.width,meta.height,meta.mips,meta.faces,
                                meta.block,meta.bpp)
    nsub = faces*mips
    out = bytearray(); ti = 0; k = 0
    for _ in range(faces):
        for i in range(mips):
            mw=max(1,w>>i); mh=max(1,h>>i)
            pitch,trow,rows,subres = tobj._subres_size(mw,mh,block,bpp)
            sub = bytearray(subres)
            for r in range(rows):
                dst = r*pitch
                sub[dst:dst+trow] = tight[ti:ti+trow]; ti += trow
            out += sub; k += 1
            if k != nsub:
                out += bytes(tobj._align(len(out),512)-len(out))
    return bytes(out)

archives = ["dlc_metallics.scs","dlc_rims.scs","dlc_toys.scs","base_vehicle.scs"]
tested=rt_ok=det=dds_ok=cube=0
fails=[]
for arc in archives:
    with HashFsV2(os.path.join(GAME,arc)) as a:
        a.build_tree()
        tobjs=[e for e in a.entries.values() if e.is_tobj and e.name and e.compression==0x30]
        for e in tobjs[:30]:
            img=next((p.header for p in e.parts if p.kind==1),None)
            if not img: continue
            payload=a.read_raw(e)
            meta=tobj.parse_image_meta(img)
            if not tobj.detect_format(meta,len(payload)):
                fails.append((e.name,"no format",len(payload),img.hex()))
                tested+=1; continue
            det+=1
            if meta.is_cube: cube+=1
            tight=tobj.untile(payload,meta)
            # round-trip: re-pad must reproduce payload exactly
            if retile(tight,meta)==payload:
                rt_ok+=1
            else:
                fails.append((e.name,"roundtrip mismatch",len(payload),img.hex()))
            dds=tobj.write_dds(meta,tight)
            if dds[:4]==b"DDS " and len(dds)==148+len(tight):
                dds_ok+=1
            tested+=1

print(f"tested={tested} format_detected={det} roundtrip_ok={rt_ok} "
      f"dds_ok={dds_ok} cubemaps={cube}")
for f in fails[:10]: print("  FAIL", f)
