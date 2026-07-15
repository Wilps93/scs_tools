"""
Pure-Python GDeflate decompressor.

GDeflate (NVIDIA / Microsoft DirectStorage) is standard DEFLATE whose bitstream
is split across 32 parallel "lanes" for GPU-friendly SIMD decoding, plus a
deferred-copy scheme (a match's length is decoded on one visit to a lane and its
offset on the lane's next visit, 32 symbols later).

SCS HashFS v2 stores texture (tobj) payloads as a GDeflate *tile stream*:

    TileStream header (8 bytes):
        u8  id           = 0x04
        u8  magic        = 0xFB   (= id ^ 0xFF)
        u16 numTiles
        u32 bitfield:  tileSizeIdx:2 (=1)  lastTileSize:18  reserved:12
    u32 tileOffsets[numTiles]      (byte offset of each tile's data; entry [0]
                                    is repurposed as the *size* of the last tile)
    u8  tileData[...]              (numTiles GDeflate pages, each -> 64 KiB,
                                    except the last -> lastTileSize)

This is an exact port of NVIDIA's libdeflate (gdeflate branch):
    lib/gdeflate_decompress_template.h, lib/deflate_constants.h
Constants: NUM_STREAMS=32, BITS_PER_PACKET=32, LOW_WATERMARK_BITS=32.

Correctness is validated end-to-end: every tile must decode to exactly its
declared size and the concatenation must equal the entry's uncompressed size.
"""

import struct
import os
import ctypes

# Optional native accelerator: if a `scs_gdeflate` shared library sits next to
# this module, use it (built from NVIDIA libdeflate). Falls back to pure Python.
_native = None
for _libname in ("scs_gdeflate.dll", "libscs_gdeflate.so", "libscs_gdeflate.dylib"):
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), _libname)
    if os.path.exists(_p):
        try:
            _lib = ctypes.CDLL(_p)
            _lib.scs_gdeflate.restype = ctypes.c_longlong
            _lib.scs_gdeflate.argtypes = [ctypes.c_char_p, ctypes.c_size_t,
                                          ctypes.c_char_p, ctypes.c_size_t]
            _native = _lib
        except Exception:
            _native = None
        break

NUM_STREAMS = 32
BITS_PER_PACKET = 32
LOW_WATERMARK_BITS = 32
DEFAULT_TILE_SIZE = 64 * 1024
GDEFLATE_ID = 0x04

# --- DEFLATE64 symbol tables ---------------------------------------------
# GDeflate uses DEFLATE64 semantics, NOT plain DEFLATE.  Two differences:
#   * length symbol 285 is base 3 with 16 extra bits (max match 65538 bytes,
#     enough to span a 64 KiB tile) instead of the plain-DEFLATE fixed 258.
#   * offset symbols 30 and 31 exist (base 32769 / 49153, 14 extra bits each),
#     allowing back-references up to 64 KiB.
_LENGTH_BASE = [
    3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
    35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 3,   # 285 -> base 3
]
_LENGTH_EXTRA = [
    0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
    3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 16,                   # 285 -> 16 extra
]
_OFFSET_BASE = [
    1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
    257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145,
    8193, 12289, 16385, 24577, 32769, 49153,
]
_OFFSET_EXTRA = [
    0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
    7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14,
]
_PRECODE_PERM = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]


class GDeflateError(Exception):
    pass


def _reverse_bits(value, count):
    r = 0
    for _ in range(count):
        r = (r << 1) | (value & 1)
        value >>= 1
    return r


def _build_table(lengths):
    """Build a fast DEFLATE decode table from canonical code lengths.

    Returns (table, max_len) where table[index] = (symbol, code_len) and index
    is the low `max_len` bits of the bitbuffer (first-read bit = LSB)."""
    max_len = 0
    for l in lengths:
        if l > max_len:
            max_len = l
    if max_len == 0:
        return [(0, 0)] * 1, 0

    bl_count = [0] * (max_len + 1)
    for l in lengths:
        if l:
            bl_count[l] += 1
    # canonical first code per length (MSB-first)
    next_code = [0] * (max_len + 2)
    code = 0
    for bits in range(1, max_len + 1):
        code = (code + bl_count[bits - 1]) << 1
        next_code[bits] = code

    size = 1 << max_len
    table = [(0, 0)] * size
    for sym, l in enumerate(lengths):
        if not l:
            continue
        c = next_code[l]
        next_code[l] += 1
        rev = _reverse_bits(c, l)        # LSB-first index of the code
        step = 1 << l
        fill = (sym, l)
        idx = rev
        while idx < size:
            table[idx] = fill
            idx += step
    return table, max_len


class _Lanes:
    """32 independent bit lanes with the GDeflate refill/advance semantics."""
    __slots__ = ("bitbuf", "bitsleft", "idx", "data", "pos",
                 "pending", "cp_len", "cp_dst")

    def __init__(self, data, pos):
        self.bitbuf = [0] * NUM_STREAMS
        self.bitsleft = [0] * NUM_STREAMS
        self.pending = [False] * NUM_STREAMS
        self.cp_len = [0] * NUM_STREAMS
        self.cp_dst = [0] * NUM_STREAMS
        self.idx = 0
        self.data = data
        self.pos = pos

    def ensure(self, n):
        i = self.idx
        if self.bitsleft[i] < n:
            word = struct.unpack_from("<I", self.data, self.pos)[0]
            self.pos += BITS_PER_PACKET // 8
            self.bitbuf[i] |= word << self.bitsleft[i]
            self.bitsleft[i] += BITS_PER_PACKET

    def bits(self, n):
        return self.bitbuf[self.idx] & ((1 << n) - 1)

    def remove(self, n):
        i = self.idx
        self.bitbuf[i] >>= n
        self.bitsleft[i] -= n

    def pop(self, n):
        v = self.bits(n)
        self.remove(n)
        return v

    def reset(self):
        self.idx = 0

    def advance(self):
        self.ensure(LOW_WATERMARK_BITS)
        self.idx = (self.idx + 1) % NUM_STREAMS

    def decode(self, table, max_len):
        entry = table[self.bits(max_len)]
        self.remove(entry[1])
        return entry[0]


def decompress_page(data, pos, out, out_start, out_limit):
    """Decode one GDeflate page starting at `data[pos]` into `out` (bytearray)
    beginning at index `out_start`; never write past `out_limit`.
    Returns the number of output bytes produced.

    Hot state is kept in local variables (32-lane bit buffers inlined) to avoid
    per-symbol method-call overhead.  Semantics are identical to the reference;
    validated byte-for-byte against NVIDIA libdeflate.
    """
    unpack = struct.unpack_from
    LB = _LENGTH_BASE; LE = _LENGTH_EXTRA
    OB = _OFFSET_BASE; OE = _OFFSET_EXTRA
    PERM = _PRECODE_PERM

    bitbuf = [0] * 32
    bitsleft = [0] * 32
    pending = [False] * 32
    cp_len = [0] * 32
    cp_dst = [0] * 32
    idx = 0
    out_pos = out_start

    # Prime all 32 lanes with one 32-bit packet each (idx returns to 0).
    for n in range(32):
        bitbuf[n] = unpack("<I", data, pos)[0]
        bitsleft[n] = 32
        pos += 4

    static_litlen = static_offset = None

    while True:  # next_block
        idx = 0
        # header bits from lane 0 (no advance between reads)
        b = bitbuf[0]
        is_final = b & 1
        block_type = (b >> 1) & 3
        bitbuf[0] = b >> 3; bitsleft[0] -= 3
        if bitsleft[0] < 32:                      # ENSURE lane 0
            bitbuf[0] |= unpack("<I", data, pos)[0] << bitsleft[0]
            pos += 4; bitsleft[0] += 32

        if block_type == 2:                       # dynamic Huffman
            b = bitbuf[0]
            num_litlen = (b & 31) + 257
            num_offset = ((b >> 5) & 31) + 1
            num_precode = ((b >> 10) & 15) + 4
            bitbuf[0] = b >> 14; bitsleft[0] -= 14
            if bitsleft[0] < 32:
                bitbuf[0] |= unpack("<I", data, pos)[0] << bitsleft[0]
                pos += 4; bitsleft[0] += 32

            precode_lens = [0] * 19
            for i in range(num_precode):
                precode_lens[PERM[i]] = bitbuf[idx] & 7
                bitbuf[idx] >>= 3; bitsleft[idx] -= 3
                if bitsleft[idx] < 32:            # ADVANCE: ensure then step
                    bitbuf[idx] |= unpack("<I", data, pos)[0] << bitsleft[idx]
                    pos += 4; bitsleft[idx] += 32
                idx = (idx + 1) & 31
            pre_table, pre_max = _build_table(precode_lens)
            pmask = (1 << pre_max) - 1

            idx = 0
            lens = []
            ap = lens.append; ext = lens.extend
            total = num_litlen + num_offset
            while len(lens) < total:
                e = pre_table[bitbuf[idx] & pmask]
                cl = e[1]; sym = e[0]
                bitbuf[idx] >>= cl; bitsleft[idx] -= cl
                if sym < 16:
                    ap(sym)
                elif sym == 16:
                    rep = 3 + (bitbuf[idx] & 3)
                    bitbuf[idx] >>= 2; bitsleft[idx] -= 2
                    ext([lens[-1]] * rep)
                elif sym == 17:
                    rep = 3 + (bitbuf[idx] & 7)
                    bitbuf[idx] >>= 3; bitsleft[idx] -= 3
                    ext([0] * rep)
                else:  # 18
                    rep = 11 + (bitbuf[idx] & 127)
                    bitbuf[idx] >>= 7; bitsleft[idx] -= 7
                    ext([0] * rep)
                if bitsleft[idx] < 32:
                    bitbuf[idx] |= unpack("<I", data, pos)[0] << bitsleft[idx]
                    pos += 4; bitsleft[idx] += 32
                idx = (idx + 1) & 31
            if len(lens) > total:
                del lens[total:]
            litlen_table, litlen_max = _build_table(lens[:num_litlen])
            offset_table, offset_max = _build_table(lens[num_litlen:])

        elif block_type == 0:                     # uncompressed
            length = bitbuf[idx] & 0xFFFF
            bitbuf[idx] >>= 16; bitsleft[idx] -= 16
            for _ in range(length):
                if out_pos >= out_limit:
                    raise GDeflateError("output overflow (stored block)")
                out[out_pos] = bitbuf[idx] & 0xFF
                bitbuf[idx] >>= 8; bitsleft[idx] -= 8
                out_pos += 1
                if bitsleft[idx] < 32:
                    bitbuf[idx] |= unpack("<I", data, pos)[0] << bitsleft[idx]
                    pos += 4; bitsleft[idx] += 32
                idx = (idx + 1) & 31
            if is_final:
                break
            continue

        elif block_type == 1:                     # static Huffman
            if static_litlen is None:
                ll = [8] * 144 + [9] * 112 + [7] * 24 + [8] * 8
                static_litlen = _build_table(ll)
                static_offset = _build_table([5] * 32)
            litlen_table, litlen_max = static_litlen
            offset_table, offset_max = static_offset
        else:
            raise GDeflateError("reserved block type 3")

        lmask = (1 << litlen_max) - 1
        omask = (1 << offset_max) - 1

        # Main interleaved decode loop.
        idx = 0
        while True:
            if not pending[idx]:
                e = litlen_table[bitbuf[idx] & lmask]
                cl = e[1]; sym = e[0]
                bitbuf[idx] >>= cl; bitsleft[idx] -= cl
                if sym < 256:                     # literal
                    if out_pos >= out_limit:
                        raise GDeflateError("output overflow (literal)")
                    out[out_pos] = sym
                    out_pos += 1
                    if bitsleft[idx] < 32:
                        bitbuf[idx] |= unpack("<I", data, pos)[0] << bitsleft[idx]
                        pos += 4; bitsleft[idx] += 32
                    idx = (idx + 1) & 31
                    continue
                if sym == 256:                    # end of block
                    break
                li = sym - 257                    # match: length now
                nx = LE[li]
                length = LB[li] + (bitbuf[idx] & ((1 << nx) - 1))
                bitbuf[idx] >>= nx; bitsleft[idx] -= nx
                cp_len[idx] = length
                cp_dst[idx] = out_pos
                pending[idx] = True
                out_pos += length
                if out_pos > out_limit:
                    raise GDeflateError("output overflow (match reserve)")
                if bitsleft[idx] < 32:
                    bitbuf[idx] |= unpack("<I", data, pos)[0] << bitsleft[idx]
                    pos += 4; bitsleft[idx] += 32
                idx = (idx + 1) & 31
            else:
                e = offset_table[bitbuf[idx] & omask]
                cl = e[1]; osym = e[0]
                bitbuf[idx] >>= cl; bitsleft[idx] -= cl
                nx = OE[osym]
                offset = OB[osym] + (bitbuf[idx] & ((1 << nx) - 1))
                bitbuf[idx] >>= nx; bitsleft[idx] -= nx
                dst = cp_dst[idx]
                src = dst - offset
                if src < out_start:
                    raise GDeflateError("match offset before start")
                ln = cp_len[idx]
                if offset >= ln:                  # non-overlapping: fast slice
                    out[dst:dst + ln] = out[src:src + ln]
                else:                             # overlapping (e.g. RLE)
                    for k in range(ln):
                        out[dst + k] = out[src + k]
                pending[idx] = False
                if bitsleft[idx] < 32:
                    bitbuf[idx] |= unpack("<I", data, pos)[0] << bitsleft[idx]
                    pos += 4; bitsleft[idx] += 32
                idx = (idx + 1) & 31

        # Drain deferred copies from the current lane (must NOT reset to 0).
        for _ in range(32):
            if pending[idx]:
                e = offset_table[bitbuf[idx] & omask]
                cl = e[1]; osym = e[0]
                bitbuf[idx] >>= cl; bitsleft[idx] -= cl
                nx = OE[osym]
                offset = OB[osym] + (bitbuf[idx] & ((1 << nx) - 1))
                bitbuf[idx] >>= nx; bitsleft[idx] -= nx
                dst = cp_dst[idx]
                src = dst - offset
                if src < out_start:
                    raise GDeflateError("match offset before start (drain)")
                ln = cp_len[idx]
                if offset >= ln:
                    out[dst:dst + ln] = out[src:src + ln]
                else:
                    for k in range(ln):
                        out[dst + k] = out[src + k]
                pending[idx] = False
            if bitsleft[idx] < 32:
                bitbuf[idx] |= unpack("<I", data, pos)[0] << bitsleft[idx]
                pos += 4; bitsleft[idx] += 32
            idx = (idx + 1) & 31

        if is_final:
            break

    return out_pos - out_start


def decompress(data, uncompressed_size=None):
    """Decompress a full SCS GDeflate tile stream (bytes) -> bytearray."""
    if len(data) < 8:
        raise GDeflateError("stream too small")
    id_, magic, num_tiles = struct.unpack_from("<BBH", data, 0)
    bitfield = struct.unpack_from("<I", data, 4)[0]
    if id_ != GDEFLATE_ID or magic != (id_ ^ 0xFF):
        raise GDeflateError(f"bad tile stream header id={id_:#x} magic={magic:#x}")
    tile_size_idx = bitfield & 0x3
    last_tile_size = (bitfield >> 2) & 0x3FFFF
    if tile_size_idx != 1:
        raise GDeflateError(f"unexpected tileSizeIdx {tile_size_idx}")

    total = num_tiles * DEFAULT_TILE_SIZE
    if last_tile_size:
        total -= DEFAULT_TILE_SIZE - last_tile_size

    if _native is not None:
        try:
            out = ctypes.create_string_buffer(total if total else 1)
            n = _native.scs_gdeflate(bytes(data), len(data), out, total)
            ok = (n == total)
        except OSError:
            ok = False                        # native fault -> fall back to Python
        if ok:
            res = bytearray(out.raw[:total])
            if uncompressed_size is not None and (total & 0xFFFFFF) != (uncompressed_size & 0xFFFFFF):
                raise GDeflateError(f"stream size {total} != declared {uncompressed_size}")
            return res
        # else: fall through to the pure-Python decoder below

    tile_offsets = struct.unpack_from("<%dI" % num_tiles, data, 8)
    data_start = 8 + num_tiles * 4

    out = bytearray(total)
    for t in range(num_tiles):
        page_pos = data_start + (tile_offsets[t] if t > 0 else 0)
        out_start = t * DEFAULT_TILE_SIZE
        out_limit = min(out_start + DEFAULT_TILE_SIZE, total)
        produced = decompress_page(data, page_pos, out, out_start, out_limit)
        expected = out_limit - out_start
        if produced != expected:
            raise GDeflateError(
                f"tile {t} produced {produced} bytes, expected {expected}")

    if uncompressed_size is not None and total != uncompressed_size:
        raise GDeflateError(
            f"stream size {total} != declared {uncompressed_size}")
    return out
