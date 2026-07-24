"""
`ScsC` container -- the AES-encrypted, zlib-compressed wrapper SCS games use
for save games and a few configuration files.

Layout (56-byte header, everything little-endian):

    char[4]  magic     "ScsC"
    u8[32]   hmac      not verified here; the reference decoders ignore it too
    u8[16]   iv        AES-CBC initialisation vector
    u32      size      size of the payload after decompression
    u8[]     data      AES-256-CBC ciphertext, a whole number of 16-byte blocks

The plaintext is a zlib stream which unpacks to either textual `SiiNunit` or
binary `BSII` -- `sii.decode()` continues from there.

The key is the one baked into the games; it has been public since František
Milt's SII_Decrypt.  Nothing here encrypts.

Spec: TheLazyTomcat/SII_Decrypt, `Source/SII_Decrypt_Decryptor.pas`.
"""

import struct
import zlib

import aes

__all__ = ["ScscError", "is_scsc", "decode", "parse", "MAGIC", "HEADER_SIZE"]

MAGIC = b"ScsC"
HEADER_SIZE = 4 + 32 + 16 + 4

#: AES-256 key used by ETS2 / ATS for `ScsC` payloads.
KEY = bytes([
    0x2a, 0x5f, 0xcb, 0x17, 0x91, 0xd2, 0x2f, 0xb6,
    0x02, 0x45, 0xb3, 0xd8, 0x36, 0x9e, 0xd0, 0xb2,
    0xc2, 0x73, 0x71, 0x56, 0x3f, 0xbf, 0x1f, 0x3c,
    0x9e, 0xdf, 0x6b, 0x11, 0x82, 0x5a, 0x5d, 0x0a,
])

_HEADER = struct.Struct("<4s32s16sI")


class ScscError(Exception):
    """Malformed `ScsC` data, or a payload that failed to decrypt/decompress."""


def is_scsc(data):
    return len(data) >= HEADER_SIZE and data[:4] == MAGIC


def parse(data):
    """Split a blob into `(hmac, iv, size, ciphertext)` without decrypting."""
    if len(data) < HEADER_SIZE:
        raise ScscError(f"too short for an ScsC header "
                        f"({len(data)} < {HEADER_SIZE} bytes)")
    magic, hmac, iv, size = _HEADER.unpack_from(data, 0)
    if magic != MAGIC:
        raise ScscError(f"bad signature {magic!r}, expected {MAGIC!r}")
    body = data[HEADER_SIZE:]
    if len(body) % aes.BLOCK:
        raise ScscError(f"ciphertext is {len(body)} bytes, not a multiple of "
                        f"{aes.BLOCK}")
    return hmac, iv, size, body


def decode(data, key=KEY):
    """Decrypt and decompress an `ScsC` blob into its payload bytes."""
    _hmac, iv, size, body = parse(data)
    if not body:
        raise ScscError("ScsC file has no payload")
    plain = aes.decrypt_cbc(key, iv, body)
    # The last cipher block is padded with whatever followed the zlib stream,
    # so decompress incrementally and ignore the tail rather than requiring a
    # clean end-of-stream.
    d = zlib.decompressobj()
    try:
        out = d.decompress(plain, size) if size else d.decompress(plain)
    except zlib.error as ex:
        raise ScscError(f"payload did not decompress ({ex}) -- wrong key, or "
                        f"not an ScsC file") from None
    if size and len(out) != size:
        raise ScscError(f"payload decompressed to {len(out)} bytes, header "
                        f"declares {size}")
    return out
