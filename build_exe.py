#!/usr/bin/env python3
"""
Build the unified standalone `scs_tool` executable with PyInstaller.

    python build_exe.py

Automatically installs the build dependency (PyInstaller) if missing, then
produces a single self-contained executable in `dist/` (unpack AND pack) that
needs no Python and no dependency installation to run. The optional native
GDeflate accelerator (`scs_gdeflate.dll`, if present) is bundled in.

    scs_tool extract archive.scs [out_dir]
    scs_tool create  archive.scs src_dir [--nocompress]
    scs_tool list|info|cat ...
"""
import os
import subprocess
import sys


def ensure(pkg, import_name=None):
    try:
        __import__(import_name or pkg)
    except ImportError:
        print(f"installing build dependency: {pkg} ...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", pkg])


def main():
    ensure("pyinstaller", "PyInstaller")
    here = os.path.dirname(os.path.abspath(__file__))
    sep = ";" if os.name == "nt" else ":"
    dll = next((os.path.join(here, n) for n in
                ("scs_gdeflate.dll", "libscs_gdeflate.so", "libscs_gdeflate.dylib")
                if os.path.exists(os.path.join(here, n))), None)

    args = [sys.executable, "-m", "PyInstaller", "--onefile", "--console",
            "--name", "scs_tool", "--noconfirm",
            "--distpath", os.path.join(here, "dist"),
            "--workpath", os.path.join(here, "build"),
            "--specpath", os.path.join(here, "build")]
    for m in ("archive", "hashfs1", "hashfs2", "gdeflate", "tobj", "sii",
              "sii3nk", "bsii", "scsc", "aes", "ets2", "cityhash", "writer"):
        args += ["--hidden-import", m]
    args += ["--paths", here]
    if dll:
        args += ["--add-binary", f"{dll}{sep}."]
    args.append(os.path.join(here, "scs.py"))

    print("running:", " ".join(args))
    subprocess.check_call(args)
    exe = os.path.join(here, "dist",
                       "scs_tool.exe" if os.name == "nt" else "scs_tool")
    print(f"\nbuilt: {exe}")
    if os.path.exists(exe):
        print(f"size: {os.path.getsize(exe):,} bytes")


if __name__ == "__main__":
    main()
