#!/usr/bin/env python3
"""
scs.py -- unified SCS .scs archive tool: unpack AND pack (ETS2 / ATS).

Commands
--------
  info    <archive.scs>              Show header + entry statistics.
  list    <archive.scs> [--all]      List resolved file paths (--all: also
                                      show hash-only orphan entries).
  extract <archive.scs> [out_dir]    Extract every entry (default out_dir:
                                      <archive_name>_extracted).
  create  <archive.scs> <src_dir>    Pack a directory into a HashFS v2 archive
                                      [--nocompress].
  cat     <archive.scs> <path>       Write one file's bytes to stdout.
  sii     <file.sii> [out.sii]       Decode a standalone SII file (3nK / ScsC /
                                      BSII) to text; stdout if no out path.
  save    <game.sii> [--game DIR]    Summarise an ETS2 / ATS save game's
                                      delivery log [--json] [--deliveries].

Extraction auto-detects HashFS v2, HashFS v1 and ZIP and is byte-exact for every
payload kind (store / zlib / GDeflate-DEFLATE64).  Filenames are recovered by
hashing the directory tree (CityHash64); tobj textures are reconstructed to
standard .dds (+ .tobj) and encoded SII (3nK, ScsC, binary BSII) is decoded to
text transparently.  Entries listed in no directory are written under
_orphans/<hash>.<sniffed-ext>.

Creation writes HashFS v2 (zlib/store); textures are packed as ordinary files.
"""

import sys
import os
import argparse

from hashfs2 import ScsError, COMPRESSION_NONE, COMPRESSION_ZLIB, COMPRESSION_GDEFLATE
from archive import open_archive
import tobj
import sii
import writer

COMP_NAME = {COMPRESSION_NONE: "store", COMPRESSION_ZLIB: "zlib",
             COMPRESSION_GDEFLATE: "gdeflate"}


def _sniff_ext(data):
    """Guess a file extension from magic bytes (used only for orphans)."""
    if data[:8] == b"SiiNunit":
        return ".sii"
    if data[:4] == b"\x53\x43\x53\x23":
        return ".scs"
    if data[:4] == b"DDS ":
        return ".dds"
    if data[:4] == b"PK\x03\x04":
        return ".zip"
    if data[:4] == b"\x89PNG":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"OggS":
        return ".ogg"
    if data[:4] == b"RIFF":
        return ".wav"
    if sii.is_sii(data):              # 3nK / ScsC / BSII
        return ".sii"
    if data[:4] == b"\x01\xab\x00\x00" or data[:4] == b"\x02\xab\x00\x00":
        return ".pmg"
    txt = data[:64]
    if txt and all(9 <= b < 127 or b in (10, 13) for b in txt):
        return ".txt"
    return ".bin"


def cmd_info(args):
    with open_archive(args.archive) as a:
        print(f"archive : {args.archive}")
        print(f"size    : {os.path.getsize(args.archive):,} bytes")
        for label, value in a.describe():
            print(f"{label:15}: {value}")


def cmd_list(args):
    with open_archive(args.archive) as a:
        dirs, files, unresolved = a.build_tree()
        for f in sorted(files):
            print(f)
        if args.all and unresolved:
            print(f"# --- {unresolved} unresolved (hash-only) entries ---")
            for e in a.entries.values():
                if e.name is None and not e.is_dir:
                    print(f"#? {e.hash:016x}  size={e.size} "
                          f"comp={COMP_NAME.get(e.compression, hex(e.compression))}")


def cmd_extract(args):
    out_dir = args.out_dir or (os.path.splitext(os.path.basename(args.archive))[0]
                               + "_extracted")
    with open_archive(args.archive) as a:
        a.build_tree()
        n_ok = n_err = n_orphan = n_dds = n_sii = 0
        total = 0
        for e in a.entries.values():
            if e.is_dir:
                continue
            try:
                data = a.read_raw(e)
            except ScsError as ex:
                hid = f"{e.hash:016x}" if e.hash is not None else e.name
                sys.stderr.write(f"ERROR {hid}: {ex}\n")
                n_err += 1
                continue
            # Transparently decode encoded SII (3nK / ScsC / BSII) to text.  A
            # file we cannot decode is written as-is rather than skipped.
            if not args.raw_sii and sii.detect(data) not in (sii.TEXT, sii.UNKNOWN):
                try:
                    data = sii.decode(data)
                    n_sii += 1
                except sii.SiiError as ex:
                    sys.stderr.write(f"WARN  {e.name or f'{e.hash:016x}'}: {ex}\n")
            # Reconstruct a .dds (+ .tobj descriptor) from tobj texture entries.
            if e.is_tobj and not args.raw_tobj and e.name:
                img = next((p.header for p in e.parts if p.kind == 1), None)
                if img is not None:
                    meta = tobj.parse_image_meta(img)
                    if meta is not None and data and tobj.detect_format(meta, len(data)):
                        dds = tobj.write_dds(meta, tobj.untile(data, meta))
                        rel = e.name
                        dds_rel = (rel[:-5] if rel.endswith(".tobj") else rel) + ".dds"
                        dst = os.path.join(out_dir, dds_rel.replace("/", os.sep))
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        with open(dst, "wb") as fh:
                            fh.write(dds)
                        # sidecar .tobj referencing the .dds (archive-absolute path)
                        tob = tobj.write_tobj(meta, "/" + dds_rel)
                        with open(os.path.join(out_dir, rel.replace("/", os.sep)), "wb") as fh:
                            fh.write(tob)
                        n_ok += 1; n_dds += 1; total += len(dds) + len(tob)
                        continue
            if e.name is not None:
                rel = e.name
            else:
                rel = os.path.join("_orphans", f"{e.hash:016x}{_sniff_ext(data)}")
                n_orphan += 1
            dst = os.path.join(out_dir, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as fh:
                fh.write(data)
            n_ok += 1
            total += len(data)
            if n_ok % 2000 == 0:
                sys.stderr.write(f"  ... {n_ok} files\r")
        print(f"\nextracted {n_ok:,} files ({total:,} bytes) to {out_dir}")
        if n_dds:
            print(f"  ({n_dds} textures reconstructed as .dds)")
        if n_sii:
            print(f"  ({n_sii} encoded SII files decoded to text)")
        if n_orphan:
            print(f"  ({n_orphan} unnamed orphans under _orphans/)")
        if n_err:
            print(f"  ({n_err} errors)")


def cmd_create(args):
    import time
    if not os.path.isdir(args.src):
        sys.stderr.write(f"error: not a directory: {args.src}\n")
        return 1
    t0 = time.time()
    try:
        n_entries, n_files = writer.create_v2(args.archive, args.src,
                                              compress=not args.nocompress)
    except (OSError, ValueError) as ex:
        sys.stderr.write(f"error: {ex}\n")
        return 1
    print(f"created {args.archive}  ({n_files} files, {n_entries} entries, "
          f"{os.path.getsize(args.archive):,} bytes) in {time.time()-t0:.1f}s"
          f"{'  [nocompress]' if args.nocompress else ''}")
    return 0


def cmd_cat(args):
    with open_archive(args.archive) as a:
        try:
            data = a.read_path(args.path)
        except KeyError:
            sys.stderr.write(f"not found: {args.path}\n")
            return 1
        if not args.raw_sii:
            data = sii.decode(data, errors="ignore")
        sys.stdout.buffer.write(data)
    return 0


def cmd_sii(args):
    """Decode a standalone SII file that is already outside an archive."""
    with open(args.file, "rb") as fh:
        data = fh.read()
    fmt = sii.detect(data)
    if fmt == sii.UNKNOWN:
        sys.stderr.write(f"error: {args.file} is not a SII file "
                         f"(no SiiNunit / BSII / ScsC / 3nK signature)\n")
        return 1
    try:
        out = sii.decode(data)
    except sii.SiiError as ex:
        sys.stderr.write(f"error: {ex}\n")
        return 1
    if args.out:
        with open(args.out, "wb") as fh:
            fh.write(out)
        sys.stderr.write(f"{fmt} -> text: {len(data):,} -> {len(out):,} bytes "
                         f"-> {args.out}\n")
    else:
        sys.stdout.buffer.write(out)
    return 0


def cmd_save(args):
    """Summarise an ETS2 / ATS save game."""
    import ets2
    with open(args.file, "rb") as fh:
        data = fh.read()
    try:
        save = ets2.load(data)
    except (ets2.SaveError, sii.SiiError) as ex:
        sys.stderr.write(f"error: {ex}\n")
        return 1
    meta = None
    if args.game:
        if not os.path.isdir(args.game):
            sys.stderr.write(f"error: not a directory: {args.game}\n")
            return 1
        sys.stderr.write(f"reading cargo definitions from {args.game} ...\n")
        meta = ets2.cargo_metadata(args.game)
        sys.stderr.write(f"  {len(meta):,} cargo definitions\n")
    stats = save.analytics(meta)
    if args.json:
        import json
        print(json.dumps(stats, indent=1, default=list))
    elif args.deliveries:
        for d in save.deliveries:
            print(f"{d.distance_km:6} km  {d.revenue:12,.0f}  "
                  f"{d.cargo_id:24} {d.source_id} -> {d.destination_id}  "
                  f"[{d.job_type}] {d.brand}")
    else:
        print(ets2.format_report(stats))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="SCS HashFS v2 archive tool")
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("info"); pi.add_argument("archive"); pi.set_defaults(fn=cmd_info)
    pl = sub.add_parser("list"); pl.add_argument("archive")
    pl.add_argument("--all", action="store_true"); pl.set_defaults(fn=cmd_list)
    pe = sub.add_parser("extract"); pe.add_argument("archive")
    pe.add_argument("out_dir", nargs="?")
    pe.add_argument("--raw-tobj", action="store_true",
                    help="keep tobj texture entries as raw payload instead of .dds")
    pe.add_argument("--raw-sii", "--raw-3nk", action="store_true",
                    help="keep encoded SII (3nK / ScsC / BSII) as-is instead of "
                         "decoding it to text")
    pe.set_defaults(fn=cmd_extract)
    pcr = sub.add_parser("create", help="pack a directory into a HashFS v2 .scs")
    pcr.add_argument("archive"); pcr.add_argument("src", help="source directory")
    pcr.add_argument("--nocompress", action="store_true",
                     help="store files without zlib compression")
    pcr.set_defaults(fn=cmd_create)
    pc = sub.add_parser("cat"); pc.add_argument("archive"); pc.add_argument("path")
    pc.add_argument("--raw-sii", action="store_true",
                    help="do not decode encoded SII before writing")
    pc.set_defaults(fn=cmd_cat)
    ps = sub.add_parser("sii", help="decode a standalone SII file to text")
    ps.add_argument("file", help="a .sii file (text, 3nK, ScsC or BSII)")
    ps.add_argument("out", nargs="?", help="output path (default: stdout)")
    ps.set_defaults(fn=cmd_sii)
    pv = sub.add_parser("save", help="summarise an ETS2 / ATS save game")
    pv.add_argument("file", help="a save game.sii")
    pv.add_argument("--game", metavar="DIR",
                    help="game install directory, to read cargo definitions "
                         "from its archives and add the trailer/ADR breakdowns")
    pv.add_argument("--json", action="store_true", help="machine-readable output")
    pv.add_argument("--deliveries", action="store_true",
                    help="list every delivery instead of the summary")
    pv.set_defaults(fn=cmd_save)

    args = p.parse_args(argv)
    try:
        return args.fn(args) or 0
    except ScsError as ex:
        sys.stderr.write(f"error: {ex}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
