"""
Decode SCS "3nK" encoded SII files.

Some SII units the engine loads (e.g. base_cfg) are stored 3nK-encoded rather
than as plain SiiNunit text.  The scheme is a byte-wise XOR against a fixed
256-entry key table, indexed by a running (seed + position) counter.

Header (6 bytes):
    u32  signature = 0x014B6E33   ("3nK\\x01")
    u8   unknown
    u8   seed

Then every payload byte j (j = 0..) is: byte ^= KEY[(seed + j) & 0xFF].

Algorithm from TheLazyTomcat/3nK_Transcode (SII_3nK_Transcoder.pas):
    Key[i] = (((i << 2) xor (not i)) << 3) xor i        (low 8 bits)
"""

import struct

SIGNATURE = 0x014B6E33
MAGIC = b"3nK\x01"

# Build the key table.  `not i` is taken as an 8-bit complement (i ^ 0xFF);
# the whole expression is truncated to a byte.  Verified: decodes real files
# to valid "SiiNunit" text.
KEY = bytes(((((i << 2) ^ (i ^ 0xFF)) << 3) ^ i) & 0xFF for i in range(256))


def is_3nk(data):
    return len(data) >= 6 and data[:4] == MAGIC


def decode(data):
    """Decode a 3nK blob -> plaintext bytes.  Returns data unchanged if it is
    not 3nK-encoded."""
    if not is_3nk(data):
        return data
    seed = data[5]
    body = data[6:]
    if not body:
        return b""
    # The key stream is just the table rotated by the seed, repeating every 256
    # bytes -- build it once and XOR the whole payload as one big integer,
    # which keeps the work in C instead of a per-byte Python loop.
    page = KEY[seed:] + KEY[:seed]
    stream = (page * (len(body) // 256 + 1))[:len(body)]
    xored = int.from_bytes(body, "big") ^ int.from_bytes(stream, "big")
    return xored.to_bytes(len(body), "big")
