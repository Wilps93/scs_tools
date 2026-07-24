"""
One entry point for every shape a SII unit file comes in.

A `.sii` in the wild may be plain text, obfuscated, encrypted, binary, or a
combination -- an `ScsC` file decrypts to either text or `BSII`, and either of
those may in turn be `3nK`-encoded.  `decode()` peels the layers until what is
left is textual `SiiNunit`:

    ScsC  --(AES-256-CBC + zlib)-->  BSII  --(serialise)-->  SiiNunit
    3nK   --(XOR key table)------->  SiiNunit
    BSII  --(serialise)-----------> SiiNunit
    SiiNunit                         (already there)

Each layer lives in its own module (`scsc`, `sii3nk`, `bsii`); this one only
sniffs and dispatches.
"""

import bsii
import scsc
import sii3nk

__all__ = ["SiiError", "detect", "is_sii", "decode",
           "TEXT", "BSII", "SCSC", "NK3", "UNKNOWN"]

TEXT = "text"
BSII = "bsii"
SCSC = "scsc"
NK3 = "3nk"
UNKNOWN = "unknown"

TEXT_MAGIC = b"SiiNunit"

#: How many wrappers to unwrap before assuming the input is a decoding loop.
MAX_DEPTH = 8


class SiiError(Exception):
    """A SII file was recognised but could not be decoded."""


def detect(data):
    """Return the format of `data`: one of the module's format constants."""
    if data[:8] == TEXT_MAGIC:
        return TEXT
    if bsii.is_bsii(data):
        return BSII
    if scsc.is_scsc(data):
        return SCSC
    if sii3nk.is_3nk(data):
        return NK3
    return UNKNOWN


def is_sii(data):
    """True if `data` looks like a SII unit file in any of its encodings."""
    return detect(data) != UNKNOWN


def decode(data, keep_binary=False, errors="strict"):
    """Decode `data` down to textual `SiiNunit` bytes.

    `keep_binary` stops before converting `BSII` to text, which is what you
    want if you are going to parse the binary form yourself.  `errors="ignore"`
    returns the most-decoded form reached instead of raising, so a bulk
    extraction can still write *something* for a file it cannot handle.

    Data that is not SII at all is returned unchanged.
    """
    if errors not in ("strict", "ignore"):
        raise ValueError(f"errors must be 'strict' or 'ignore', got {errors!r}")

    for _ in range(MAX_DEPTH):
        fmt = detect(data)
        if fmt in (TEXT, UNKNOWN):
            return data
        if fmt == BSII and keep_binary:
            return data
        try:
            if fmt == NK3:
                data = sii3nk.decode(data)
            elif fmt == SCSC:
                data = scsc.decode(data)
            else:
                return bsii.to_text(data)
        except (scsc.ScscError, bsii.BsiiError) as ex:
            if errors == "ignore":
                return data
            raise SiiError(f"{fmt}: {ex}") from None

    if errors == "ignore":
        return data
    raise SiiError(f"still {detect(data)} after {MAX_DEPTH} decoding rounds")
