#!/usr/bin/env python3
"""
scs_packer -- create & extract SCS .scs archives, mirroring SCS Software's
"Game Archive Packer" command-line interface.

    scs_packer extract archive.scs                 extract into the current dir
    scs_packer extract archive.scs -root <dir>     extract into <dir>
    scs_packer create  archive.scs -root <dir>     pack <dir> into archive.scs
    scs_packer create  archive.scs -root <dir> -nocompress    store, no zlib

Creation produces HashFS **v2** (zlib/store). Extraction auto-detects and reads
HashFS v2, HashFS v1 and ZIP. Textures are reconstructed to .dds on extract; on
create, include .tobj together with all referenced .dds files (they are packed
as ordinary files -- the v2 combined tobj+texel GDeflate object is not produced).
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scs import cmd_extract
from hashfs2 import ScsError
import writer


class _Args:
    raw_tobj = False
    raw_sii = False


def _parse(argv):
    """Parse: <command> <archive> [-root <dir>] [-nocompress]."""
    if len(argv) < 2:
        return None
    cmd, archive = argv[0], argv[1]
    root = None
    nocompress = False
    i = 2
    while i < len(argv):
        a = argv[i]
        if a in ("-root", "--root"):
            i += 1
            if i >= len(argv):
                raise ValueError("-root requires a directory")
            root = argv[i]
        elif a in ("-nocompress", "--nocompress"):
            nocompress = True
        else:
            raise ValueError(f"unknown argument: {a}")
        i += 1
    return cmd, archive, root, nocompress


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "/?", "help"):
        print(__doc__.strip())
        return 0 if argv else 2
    try:
        parsed = _parse(argv)
    except ValueError as ex:
        sys.stderr.write(f"error: {ex}\n")
        return 2
    if parsed is None:
        sys.stderr.write("usage: scs_packer <extract|create> archive.scs "
                         "[-root <dir>] [-nocompress]\n")
        return 2
    cmd, archive, root, nocompress = parsed

    if cmd == "extract":
        if not os.path.isfile(archive):
            sys.stderr.write(f"error: archive not found: {archive}\n")
            return 1
        args = _Args()
        args.archive = archive
        args.out_dir = root if root else "."      # SCS default: current directory
        try:
            return cmd_extract(args) or 0
        except ScsError as ex:
            sys.stderr.write(f"error: {ex}\n")
            return 1

    if cmd == "create":
        if not root:
            sys.stderr.write("error: create requires -root <directory>\n")
            return 2
        if not os.path.isdir(root):
            sys.stderr.write(f"error: not a directory: {root}\n")
            return 1
        t0 = time.time()
        try:
            n_entries, n_files = writer.create_v2(archive, root,
                                                  compress=not nocompress)
        except (OSError, ValueError) as ex:
            sys.stderr.write(f"error: {ex}\n")
            return 1
        print(f"created {archive}  ({n_files} files, {n_entries} entries, "
              f"{os.path.getsize(archive):,} bytes) in {time.time()-t0:.1f}s"
              f"{'  [nocompress]' if nocompress else ''}")
        return 0

    sys.stderr.write(f"error: unknown command '{cmd}' (use extract|create)\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
