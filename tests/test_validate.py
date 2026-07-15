import os,sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__),'..'))
import sys, os, time
from hashfs2 import HashFsV2

GAME = r"f:\SteamLibrary\steamapps\common\Euro Truck Simulator 2"

def check(name, sample_files=0):
    p = os.path.join(GAME, name)
    t0 = time.time()
    with HashFsV2(p) as a:
        print(f"\n=== {name} ===")
        print("header:", {k: (hex(v) if isinstance(v, int) and k.endswith('offset') else v)
                           for k, v in a.header.items()})
        print("entries:", len(a.entries), "root found:", a.root_hash is not None)
        dirs, files, unresolved = a.build_tree()
        print(f"dirs: {len(dirs)}  files: {len(files)}  unresolved(hash-only): {unresolved}")
        print("tree walk in %.2fs" % (time.time() - t0))
        # Show a few resolved names
        named = [e.name for e in a.entries.values() if e.name][:8]
        for n in named:
            print("   ", repr(n))
        # Validate extraction integrity on a handful of real files
        n_ok = 0
        tested = 0
        for e in a.entries.values():
            if e.name and not e.is_dir and not e.is_tobj:
                try:
                    data = a.read_raw(e)
                    assert len(data) == e.size
                    n_ok += 1
                except Exception as ex:
                    print("   EXTRACT FAIL", repr(e.name), ex)
                tested += 1
                if tested >= sample_files:
                    break
        print(f"extracted+validated {n_ok}/{tested} sample files")

if __name__ == "__main__":
    check("version.scs", 5)
    check("base_cfg.scs", 5)
    check("locale.scs", 20)
    check("def.scs", 50)
