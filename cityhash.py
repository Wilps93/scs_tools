"""
Exact port of CityHash64 as used by SCS Software's HashFS archives.

This matches the `CityHash64` implementation bundled with String::CityHash 0.10
(city.cc, Copyright 2011 Google) -- the exact variant SCS uses to hash asset
paths.  Newer CityHash releases (>= String::CityHash 0.11) changed the
algorithm and produce different hashes, so do NOT substitute a generic library
CityHash here.

Hashes are computed over the raw path bytes: no leading slash, forward slashes,
e.g. b"def/city.sii".  The archive root directory is the empty string b"".

NOTE on Python operator precedence: `&` binds *weaker* than `+`/`-`, so this
module never writes `a * b & M + c`.  All 64-bit truncation goes through the
`m()` helper with explicit parentheses.
"""

import struct

M = 0xFFFFFFFFFFFFFFFF          # 64-bit mask
M32 = 0xFFFFFFFF                # 32-bit mask

k0 = 0xc3a5c85c97cb3127
k1 = 0xb492b66fbe98f273
k2 = 0x9ae16a3b2f90404f
k3 = 0xc949d7c7509e6557
kMul = 0x9ddfea08eb382d69


def m(x):
    return x & M


def _fetch64(s, i):
    return struct.unpack_from("<Q", s, i)[0]


def _fetch32(s, i):
    return struct.unpack_from("<I", s, i)[0]


def _rotate(val, shift):
    val &= M
    if shift == 0:
        return val
    return ((val >> shift) | (val << (64 - shift))) & M


def _rotate_min1(val, shift):
    val &= M
    return ((val >> shift) | (val << (64 - shift))) & M


def _shift_mix(val):
    val &= M
    return (val ^ (val >> 47)) & M


def _hash128to64(low, high):
    a = m((low ^ high) * kMul)
    a = m(a ^ (a >> 47))
    b = m((high ^ a) * kMul)
    b = m(b ^ (b >> 47))
    b = m(b * kMul)
    return b


def _hash_len16(u, v):
    return _hash128to64(m(u), m(v))


def _hash_len0to16(s, off, length):
    if length > 8:
        a = _fetch64(s, off)
        b = _fetch64(s, off + length - 8)
        return m(_hash_len16(a, _rotate_min1(m(b + length), length)) ^ b)
    if length >= 4:
        a = _fetch32(s, off)
        return _hash_len16(m(length + (a << 3)), _fetch32(s, off + length - 4))
    if length > 0:
        a = s[off]
        b = s[off + (length >> 1)]
        c = s[off + length - 1]
        y = (a + (b << 8)) & M32
        z = (length + (c << 2)) & M32
        return m(_shift_mix(m(m(y * k2) ^ m(z * k3))) * k2)
    return k2


def _hash_len17to32(s, off, length):
    a = m(_fetch64(s, off) * k1)
    b = _fetch64(s, off + 8)
    c = m(_fetch64(s, off + length - 8) * k2)
    d = m(_fetch64(s, off + length - 16) * k0)
    return _hash_len16(
        m(_rotate(m(a - b), 43) + _rotate(c, 30) + d),
        m(a + _rotate(m(b ^ k3), 20) - c + length),
    )


def _weak_hash_raw(w, x, y, z, a, b):
    a = m(a + w)
    b = _rotate(m(b + a + z), 21)
    c = a
    a = m(a + x)
    a = m(a + y)
    b = m(b + _rotate(a, 44))
    return (m(a + z), m(b + c))


def _weak_hash(s, off, a, b):
    return _weak_hash_raw(
        _fetch64(s, off),
        _fetch64(s, off + 8),
        _fetch64(s, off + 16),
        _fetch64(s, off + 24),
        a, b,
    )


def _hash_len33to64(s, off, length):
    z = _fetch64(s, off + 24)
    a = m(_fetch64(s, off) + m((length + _fetch64(s, off + length - 16)) * k0))
    b = _rotate(m(a + z), 52)
    c = _rotate(a, 37)
    a = m(a + _fetch64(s, off + 8))
    c = m(c + _rotate(a, 7))
    a = m(a + _fetch64(s, off + 16))
    vf = m(a + z)
    vs = m(b + _rotate(a, 31) + c)
    a = m(_fetch64(s, off + 16) + _fetch64(s, off + length - 32))
    z = _fetch64(s, off + length - 8)
    b = _rotate(m(a + z), 52)
    c = _rotate(a, 37)
    a = m(a + _fetch64(s, off + length - 24))
    c = m(c + _rotate(a, 7))
    a = m(a + _fetch64(s, off + length - 16))
    wf = m(a + z)
    ws = m(b + _rotate(a, 31) + c)
    r = _shift_mix(m(m((vf + ws) * k2) + m((wf + vs) * k0)))
    return m(_shift_mix(m(m(r * k0) + vs)) * k2)


def cityhash64(data):
    """CityHash64 of a bytes/str, exactly matching the SCS HashFS variant."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    s = data
    length = len(s)

    if length <= 32:
        if length <= 16:
            return _hash_len0to16(s, 0, length)
        return _hash_len17to32(s, 0, length)
    elif length <= 64:
        return _hash_len33to64(s, 0, length)

    off = 0
    x = _fetch64(s, off + length - 40)
    y = m(_fetch64(s, off + length - 16) + _fetch64(s, off + length - 56))
    z = _hash_len16(m(_fetch64(s, off + length - 48) + length),
                    _fetch64(s, off + length - 24))
    v = _weak_hash(s, off + length - 64, length, z)
    w = _weak_hash(s, off + length - 32, m(y + k1), x)
    x = m(m(x * k1) + _fetch64(s, off))

    length_rounded = (length - 1) & ~63
    while True:
        x = m(_rotate(m(x + y + v[0] + _fetch64(s, off + 8)), 37) * k1)
        y = m(_rotate(m(y + v[1] + _fetch64(s, off + 48)), 42) * k1)
        x ^= w[1]
        y = m(y + v[0] + _fetch64(s, off + 40))
        z = m(_rotate(m(z + w[0]), 33) * k1)
        v = _weak_hash(s, off, m(v[1] * k1), m(x + w[0]))
        w = _weak_hash(s, off + 32, m(z + w[1]), m(y + _fetch64(s, off + 16)))
        z, x = x, z
        off += 64
        length_rounded -= 64
        if length_rounded == 0:
            break

    return _hash_len16(
        m(_hash_len16(v[0], w[0]) + m(_shift_mix(y) * k1) + z),
        m(_hash_len16(v[1], w[1]) + x),
    )


if __name__ == "__main__":
    # CityHash64("") == k2 for this variant.
    assert cityhash64(b"") == 0x9ae16a3b2f90404f, hex(cityhash64(b""))
    for t in [b"", b"a", b"abc", b"def/city.sii", b"version.txt",
              b"x" * 40, b"y" * 100]:
        print(f"{t!r:30} -> {cityhash64(t):#018x}")
