import os,sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__),'..'))
import os
import gdeflate as G

SP = r"C:\Users\Wilps\AppData\Local\Temp\claude\f--SteamLibrary-steamapps-common-Euro-Truck-Simulator-2\963393cd-f382-433a-bea8-95edce25b2b4\scratchpad"

for name, usize, refname in [("dlc_metallics_tobj", 8064, "ref_packages.bin"),
                             ("met_color1_dlc_metallics_tobj", 65536, "ref_met_color1.bin")]:
    raw = open(os.path.join(SP, name + ".gdef"), "rb").read()
    ref = open(os.path.join(SP, refname), "rb").read()
    try:
        mine = bytes(G.decompress(raw, usize))
    except Exception as ex:
        mine = None
        print(f"{name}: MY DECODER RAISED: {ex}")
    print(f"{name}: usize={usize} ref_len={len(ref)}")
    if mine is not None:
        if mine == ref:
            print("   IDENTICAL to reference âœ“")
        else:
            for i in range(min(len(mine), len(ref))):
                if mine[i] != ref[i]:
                    print(f"   first diff at byte {i}: mine={mine[i]:#04x} ref={ref[i]:#04x}")
                    print(f"   ref  [{max(0,i-4)}:{i+8}] = {ref[max(0,i-4):i+8].hex()}")
                    print(f"   mine [{max(0,i-4)}:{i+8}] = {mine[max(0,i-4):i+8].hex()}")
                    break
