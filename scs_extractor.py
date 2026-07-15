#!/usr/bin/env python3
"""
scs_extractor -- dead-simple one-shot unpacker for SCS .scs archives.

    scs_extractor archive.scs [output_path]

Extracts every file from the archive (HashFS v2/v1 or ZIP, auto-detected) to
`output_path`, recreating the directory tree.  If `output_path` is omitted it
defaults to "<archive-name>_extracted" in the current directory.

Everything is handled automatically: store / zlib / GDeflate(DEFLATE64) payloads,
CityHash64 filename recovery, tobj textures -> standard .dds (+ .tobj), and
transparent 3nK-encoded SII decoding.  Use the full CLI (`scs.py`) for options
like --raw-tobj / --raw-3nk / list / info / cat.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scs import cmd_extract               # reuse the full extraction pipeline
from hashfs2 import ScsError


class _Args:
    raw_tobj = False
    raw_3nk = False
    out_dir = None
    archive = None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "/?"):
        print(__doc__.strip())
        return 0 if argv else 2
    if not os.path.isfile(argv[0]):
        sys.stderr.write(f"error: archive not found: {argv[0]}\n")
        return 1

    args = _Args()
    args.archive = argv[0]
    args.out_dir = argv[1] if len(argv) > 1 else None
    try:
        return cmd_extract(args) or 0
    except ScsError as ex:
        sys.stderr.write(f"error: {ex}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
