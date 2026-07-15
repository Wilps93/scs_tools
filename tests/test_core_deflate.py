import os,sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__),'..'))
"""Validate the core DEFLATE machinery (_build_table, bit order, symbol tables)
by decoding a standard single-stream raw-DEFLATE blob and comparing to zlib.
This isolates Huffman/bit correctness from the 32-lane GDeflate interleaving."""
import zlib, struct, os
import gdeflate as G

# Standard-DEFLATE length/offset tables (zlib is plain DEFLATE, NOT DEFLATE64),
# so override gdeflate's DEFLATE64 tables for this isolation test.
G._LENGTH_BASE = [3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,
                  115,131,163,195,227,258]
G._LENGTH_EXTRA = [0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,4,5,5,5,5,0]
G._OFFSET_BASE = [1,2,3,4,5,7,9,13,17,25,33,49,65,97,129,193,257,385,513,769,
                  1025,1537,2049,3073,4097,6145,8193,12289,16385,24577]
G._OFFSET_EXTRA = [0,0,0,0,1,1,2,2,3,3,4,4,5,5,6,6,7,7,8,8,9,9,10,10,11,11,12,
                   12,13,13]

class Bits:
    def __init__(self, data):
        self.data = data; self.pos = 0; self.buf = 0; self.n = 0
    def ensure(self, k):
        while self.n < k:
            self.buf |= self.data[self.pos] << self.n
            self.pos += 1; self.n += 8
    def bits(self, k):
        self.ensure(k); return self.buf & ((1 << k) - 1)
    def pop(self, k):
        v = self.bits(k); self.buf >>= k; self.n -= k; return v
    def decode(self, table, maxlen):
        self.ensure(maxlen)
        sym, cl = table[self.buf & ((1 << maxlen) - 1)]
        self.buf >>= cl; self.n -= cl
        return sym

def inflate_raw(data):
    b = Bits(data); out = bytearray()
    stat_l = stat_o = None
    while True:
        final = b.pop(1); bt = b.pop(2)
        if bt == 0:
            b.n = 0; b.buf = 0  # byte align
            ln = b.data[b.pos] | (b.data[b.pos+1] << 8); b.pos += 4
            out += b.data[b.pos:b.pos+ln]; b.pos += ln
        elif bt == 1:
            if stat_l is None:
                stat_l = G._build_table([8]*144+[9]*112+[7]*24+[8]*8)
                stat_o = G._build_table([5]*32)
            lt, lm = stat_l; ot, om = stat_o
            _inflate_block(b, out, lt, lm, ot, om)
        elif bt == 2:
            nl = b.pop(5)+257; no = b.pop(5)+1; npc = b.pop(4)+4
            pre = [0]*19
            for i in range(npc): pre[G._PRECODE_PERM[i]] = b.pop(3)
            pt, pm = G._build_table(pre)
            lens = []
            while len(lens) < nl+no:
                s = b.decode(pt, pm)
                if s < 16: lens.append(s)
                elif s == 16: lens += [lens[-1]]*(3+b.pop(2))
                elif s == 17: lens += [0]*(3+b.pop(3))
                else: lens += [0]*(11+b.pop(7))
            lens = lens[:nl+no]
            lt, lm = G._build_table(lens[:nl]); ot, om = G._build_table(lens[nl:])
            _inflate_block(b, out, lt, lm, ot, om)
        if final: break
    return bytes(out)

def _inflate_block(b, out, lt, lm, ot, om):
    while True:
        sym = b.decode(lt, lm)
        if sym < 256: out.append(sym); continue
        if sym == 256: break
        li = sym-257
        length = G._LENGTH_BASE[li] + b.pop(G._LENGTH_EXTRA[li])
        osym = b.decode(ot, om)
        offset = G._OFFSET_BASE[osym] + b.pop(G._OFFSET_EXTRA[osym])
        start = len(out) - offset
        for k in range(length): out.append(out[start+k])

# Test against zlib on various inputs
tests = [
    b"",
    b"A",
    b"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" * 10,  # RLE -> long matches
    b"hello world hello world hello world " * 20,
    os.urandom(5000),
    bytes(range(256)) * 40,
    (b"the quick brown fox " * 500),
]
allok = True
for i, t in enumerate(tests):
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)  # raw deflate
    raw = comp.compress(t) + comp.flush()
    got = inflate_raw(raw)
    ok = got == t
    allok &= ok
    print(f"test {i}: len={len(t):6} raw={len(raw):6} -> {'OK' if ok else 'MISMATCH len %d'%len(got)}")
print("ALL OK" if allok else "FAILURES")
