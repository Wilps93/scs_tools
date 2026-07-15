#!/usr/bin/env python3
"""
Build a standalone `scs_packer` executable with PyInstaller.

    python build_exe.py

Automatically installs the build dependency (PyInstaller) if missing, then
produces a single self-contained executable in `dist/` that needs no Python and
no dependency installation to run. The optional native GDeflate accelerator
(`scs_gdeflate.dll`, if present) is bundled in.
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
            "--name", "scs_packer", "--noconfirm",
            "--distpath", os.path.join(here, "dist"),
            "--workpath", os.path.join(here, "build"),
            "--specpath", os.path.join(here, "build")]
    for m in ("scs", "scs_extractor", "archive", "hashfs1", "hashfs2",
              "gdeflate", "tobj", "sii3nk", "cityhash", "writer"):
        args += ["--hidden-import", m]
    args += ["--paths", here]
    if dll:
        args += ["--add-binary", f"{dll}{sep}."]
    args.append(os.path.join(here, "scs_packer.py"))

    print("running:", " ".join(args))
    subprocess.check_call(args)
    exe = os.path.join(here, "dist",
                       "scs_packer.exe" if os.name == "nt" else "scs_packer")
    print(f"\nbuilt: {exe}")
    if os.path.exists(exe):
        print(f"size: {os.path.getsize(exe):,} bytes")


if __name__ == "__main__":
    main()
