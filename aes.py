"""
Minimal AES-256-CBC *decryption*, pure Python, stdlib only.

Only what `ScsC` needs: a fixed 256-bit key, an IV from the file header and a
ciphertext that is always a whole number of blocks (no padding).  Encryption is
not implemented -- nothing in this project writes ScsC.

The implementation is the standard table-driven "equivalent inverse cipher"
from the Rijndael reference (`rijndael-alg-fst.c`): four 32-bit lookup tables
plus an inverse S-box for the last round, with the round keys pre-transformed
by InvMixColumns.  Validated against the FIPS-197 / NIST SP 800-38A vectors in
`tests/test_aes.py`.

If `cryptography` or `pycryptodome` happens to be installed it is used instead
(~100x faster).  Neither is required.
"""

import struct

__all__ = ["decrypt_cbc", "backend"]

BLOCK = 16


# --------------------------------------------------------------------------
# GF(2^8) tables
# --------------------------------------------------------------------------

def _build_tables():
    # alog/log for the generator 3, used to invert bytes in GF(2^8).
    alog = [1] * 255
    x = 1
    for i in range(1, 255):
        x ^= ((x << 1) & 0xFF) ^ (0x1B if x & 0x80 else 0)
        alog[i] = x
    log = [0] * 256
    for i, v in enumerate(alog):
        log[v] = i

    sbox = []
    for i in range(256):
        b = 0 if i == 0 else alog[(255 - log[i]) % 255]
        y = b
        for _ in range(4):
            b = ((b << 1) | (b >> 7)) & 0xFF
            y ^= b
        sbox.append(y ^ 0x63)
    inv_sbox = [0] * 256
    for i, v in enumerate(sbox):
        inv_sbox[v] = i

    def mul(a, b):
        if a == 0 or b == 0:
            return 0
        return alog[(log[a] + log[b]) % 255]

    # Td0[x] = InvMixColumns column for inv_sbox[x]; Td1..3 are byte rotations.
    td0 = []
    for i in range(256):
        s = inv_sbox[i]
        td0.append((mul(s, 14) << 24) | (mul(s, 9) << 16) |
                   (mul(s, 13) << 8) | mul(s, 11))
    td1 = [((w >> 8) | (w << 24)) & 0xFFFFFFFF for w in td0]
    td2 = [((w >> 16) | (w << 16)) & 0xFFFFFFFF for w in td0]
    td3 = [((w >> 24) | (w << 8)) & 0xFFFFFFFF for w in td0]
    return sbox, inv_sbox, td0, td1, td2, td3


SBOX, INV_SBOX, TD0, TD1, TD2, TD3 = _build_tables()
RCON = [0x01000000, 0x02000000, 0x04000000, 0x08000000, 0x10000000,
        0x20000000, 0x40000000, 0x80000000, 0x1B000000, 0x36000000]


def _sub_word(w):
    return ((SBOX[(w >> 24) & 0xFF] << 24) | (SBOX[(w >> 16) & 0xFF] << 16) |
            (SBOX[(w >> 8) & 0xFF] << 8) | SBOX[w & 0xFF])


def _decrypt_key_schedule(key):
    """Expand `key`, then reverse it and fold in InvMixColumns."""
    nk = len(key) // 4
    if nk not in (4, 6, 8):
        raise ValueError(f"AES key must be 16, 24 or 32 bytes, got {len(key)}")
    nr = nk + 6
    rk = list(struct.unpack(f">{nk}I", key))
    for i in range(nk, 4 * (nr + 1)):
        t = rk[i - 1]
        if i % nk == 0:
            t = _sub_word(((t << 8) | (t >> 24)) & 0xFFFFFFFF) ^ RCON[i // nk - 1]
        elif nk > 6 and i % nk == 4:
            t = _sub_word(t)
        rk.append(rk[i - nk] ^ t)

    # Reverse the round-key order, four words at a time.
    rk = [w for r in range(nr, -1, -1) for w in rk[4 * r:4 * r + 4]]
    # Apply InvMixColumns to every round key except the first and the last.
    for i in range(4, 4 * nr):
        w = rk[i]
        rk[i] = (TD0[SBOX[(w >> 24) & 0xFF]] ^ TD1[SBOX[(w >> 16) & 0xFF]] ^
                 TD2[SBOX[(w >> 8) & 0xFF]] ^ TD3[SBOX[w & 0xFF]])
    return rk, nr


def _decrypt_cbc_python(key, iv, data):
    rk, nr = _decrypt_key_schedule(key)
    td0, td1, td2, td3, isbox = TD0, TD1, TD2, TD3, INV_SBOX
    out = bytearray(len(data))
    p0, p1, p2, p3 = struct.unpack(">4I", iv)
    pack = struct.Struct(">4I").pack_into
    unpack = struct.Struct(">4I").unpack_from

    for off in range(0, len(data), BLOCK):
        c0, c1, c2, c3 = unpack(data, off)
        s0 = c0 ^ rk[0]
        s1 = c1 ^ rk[1]
        s2 = c2 ^ rk[2]
        s3 = c3 ^ rk[3]
        k = 4
        for _ in range(nr - 1):
            t0 = (td0[s0 >> 24] ^ td1[(s3 >> 16) & 0xFF] ^
                  td2[(s2 >> 8) & 0xFF] ^ td3[s1 & 0xFF] ^ rk[k])
            t1 = (td0[s1 >> 24] ^ td1[(s0 >> 16) & 0xFF] ^
                  td2[(s3 >> 8) & 0xFF] ^ td3[s2 & 0xFF] ^ rk[k + 1])
            t2 = (td0[s2 >> 24] ^ td1[(s1 >> 16) & 0xFF] ^
                  td2[(s0 >> 8) & 0xFF] ^ td3[s3 & 0xFF] ^ rk[k + 2])
            t3 = (td0[s3 >> 24] ^ td1[(s2 >> 16) & 0xFF] ^
                  td2[(s1 >> 8) & 0xFF] ^ td3[s0 & 0xFF] ^ rk[k + 3])
            s0, s1, s2, s3 = t0, t1, t2, t3
            k += 4
        # Final round: inverse S-box substitution only, no InvMixColumns.
        r0 = ((isbox[s0 >> 24] << 24) | (isbox[(s3 >> 16) & 0xFF] << 16) |
              (isbox[(s2 >> 8) & 0xFF] << 8) | isbox[s1 & 0xFF]) ^ rk[k]
        r1 = ((isbox[s1 >> 24] << 24) | (isbox[(s0 >> 16) & 0xFF] << 16) |
              (isbox[(s3 >> 8) & 0xFF] << 8) | isbox[s2 & 0xFF]) ^ rk[k + 1]
        r2 = ((isbox[s2 >> 24] << 24) | (isbox[(s1 >> 16) & 0xFF] << 16) |
              (isbox[(s0 >> 8) & 0xFF] << 8) | isbox[s3 & 0xFF]) ^ rk[k + 2]
        r3 = ((isbox[s3 >> 24] << 24) | (isbox[(s2 >> 16) & 0xFF] << 16) |
              (isbox[(s1 >> 8) & 0xFF] << 8) | isbox[s0 & 0xFF]) ^ rk[k + 3]
        pack(out, off, r0 ^ p0, r1 ^ p1, r2 ^ p2, r3 ^ p3)
        p0, p1, p2, p3 = c0, c1, c2, c3      # this block's ciphertext chains on
    return bytes(out)


# --------------------------------------------------------------------------
# Faster backends
#
# The operating system already ships AES, and `ctypes` is in the standard
# library, so the fast path costs no dependency at all.  Every candidate has to
# reproduce a known-answer vector before it is accepted -- a library that is
# missing, too old or subtly different falls back instead of silently
# returning wrong plaintext.
# --------------------------------------------------------------------------

_TEST_KEY = bytes(range(32))
_TEST_IV = b"\x00" * BLOCK
_TEST_CT = bytes.fromhex("8ea2b7ca516745bfeafc49904b496089")   # FIPS-197 C.3
_TEST_PT = bytes.fromhex("00112233445566778899aabbccddeeff")


def _windows_cng():
    """Windows CNG (`bcrypt.dll`), present since Vista."""
    import ctypes

    lib = ctypes.WinDLL("bcrypt.dll")
    void_p, ubyte_p = ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte)
    lib.BCryptOpenAlgorithmProvider.argtypes = [
        ctypes.POINTER(void_p), ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong]
    lib.BCryptSetProperty.argtypes = [
        void_p, ctypes.c_wchar_p, ubyte_p, ctypes.c_ulong, ctypes.c_ulong]
    lib.BCryptGenerateSymmetricKey.argtypes = [
        void_p, ctypes.POINTER(void_p), ubyte_p, ctypes.c_ulong, ubyte_p,
        ctypes.c_ulong, ctypes.c_ulong]
    lib.BCryptDecrypt.argtypes = [
        void_p, ubyte_p, ctypes.c_ulong, void_p, ubyte_p, ctypes.c_ulong,
        ubyte_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.c_ulong]
    lib.BCryptDestroyKey.argtypes = [void_p]

    def check(status, what):
        if status != 0:
            raise OSError(f"BCrypt{what} failed: "
                          f"NTSTATUS 0x{status & 0xFFFFFFFF:08x}")

    handle = void_p()
    check(lib.BCryptOpenAlgorithmProvider(ctypes.byref(handle), "AES", None, 0),
          "OpenAlgorithmProvider")
    mode = ctypes.create_unicode_buffer("ChainingModeCBC")
    check(lib.BCryptSetProperty(handle, "ChainingMode",
                                ctypes.cast(mode, ubyte_p),
                                ctypes.sizeof(mode), 0), "SetProperty")

    def run(key, iv, data):
        hkey = void_p()
        key_buf = (ctypes.c_ubyte * len(key)).from_buffer_copy(key)
        check(lib.BCryptGenerateSymmetricKey(handle, ctypes.byref(hkey), None, 0,
                                             key_buf, len(key), 0),
              "GenerateSymmetricKey")
        try:
            # BCryptDecrypt advances the IV buffer in place, so hand it a copy.
            iv_buf = (ctypes.c_ubyte * BLOCK).from_buffer_copy(iv)
            in_buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
            out_buf = (ctypes.c_ubyte * len(data))()
            written = ctypes.c_ulong(0)
            # dwFlags = 0 means no block padding, which is what ScsC needs.
            check(lib.BCryptDecrypt(hkey, in_buf, len(data), None, iv_buf, BLOCK,
                                    out_buf, len(data), ctypes.byref(written), 0),
                  "Decrypt")
            return bytes(bytearray(out_buf)[:written.value])
        finally:
            lib.BCryptDestroyKey(hkey)

    return run


def _libcrypto():
    """OpenSSL's libcrypto, via whatever the platform calls it."""
    import ctypes
    import ctypes.util

    name = ctypes.util.find_library("crypto")
    if not name:
        raise OSError("libcrypto not found")
    lib = ctypes.CDLL(name)
    void_p, c_int, c_char_p = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p
    lib.EVP_CIPHER_CTX_new.restype = void_p
    lib.EVP_CIPHER_CTX_free.argtypes = [void_p]
    lib.EVP_CIPHER_CTX_set_padding.argtypes = [void_p, c_int]
    lib.EVP_DecryptInit_ex.argtypes = [void_p, void_p, void_p, c_char_p, c_char_p]
    lib.EVP_DecryptUpdate.argtypes = [void_p, c_char_p, ctypes.POINTER(c_int),
                                      c_char_p, c_int]
    lib.EVP_DecryptFinal_ex.argtypes = [void_p, c_char_p, ctypes.POINTER(c_int)]
    ciphers = {}
    for bits in (128, 192, 256):
        fn = getattr(lib, f"EVP_aes_{bits}_cbc", None)
        if fn is None:
            raise OSError(f"libcrypto has no EVP_aes_{bits}_cbc")
        fn.restype = void_p
        ciphers[bits // 8] = fn

    def run(key, iv, data):
        ctx = lib.EVP_CIPHER_CTX_new()
        if not ctx:
            raise OSError("EVP_CIPHER_CTX_new failed")
        try:
            cipher = ciphers[len(key)]()
            if lib.EVP_DecryptInit_ex(ctx, cipher, None, key, iv) != 1:
                raise OSError("EVP_DecryptInit_ex failed")
            lib.EVP_CIPHER_CTX_set_padding(ctx, 0)
            out = ctypes.create_string_buffer(len(data) + BLOCK)
            n = ctypes.c_int(0)
            if lib.EVP_DecryptUpdate(ctx, out, ctypes.byref(n), data,
                                     len(data)) != 1:
                raise OSError("EVP_DecryptUpdate failed")
            total = n.value
            if lib.EVP_DecryptFinal_ex(ctx, ctypes.byref(out, total),
                                       ctypes.byref(n)) != 1:
                raise OSError("EVP_DecryptFinal_ex failed")
            return out.raw[:total + n.value]
        finally:
            lib.EVP_CIPHER_CTX_free(ctx)

    return run


def _cryptography():
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    def run(key, iv, data):
        d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        return d.update(data) + d.finalize()
    return run


def _pycryptodome():
    from Crypto.Cipher import AES as _AES

    def run(key, iv, data):
        return _AES.new(key, _AES.MODE_CBC, iv).decrypt(data)
    return run


#: Tried in order; the first one that builds and passes the vector wins.
_CANDIDATES = [
    ("windows-cng", _windows_cng),
    ("libcrypto", _libcrypto),
    ("cryptography", _cryptography),
    ("pycryptodome", _pycryptodome),
]


def _find_backend():
    for name, build in _CANDIDATES:
        try:
            run = build()
            if run(_TEST_KEY, _TEST_IV, _TEST_CT) == _TEST_PT:
                return name, run
        except Exception:                                        # noqa: BLE001
            continue     # not available here, or it disagrees -- try the next
    return "python", _decrypt_cbc_python


backend, _run = _find_backend()


def decrypt_cbc(key, iv, data):
    """AES-CBC decrypt `data` (no padding).  Key 16/24/32 bytes, IV 16 bytes."""
    # Validated here rather than in each backend, so they all reject the same
    # inputs the same way instead of surfacing whatever the OS says.
    if len(key) not in (16, 24, 32):
        raise ValueError(f"AES key must be 16, 24 or 32 bytes, got {len(key)}")
    if len(iv) != BLOCK:
        raise ValueError(f"IV must be {BLOCK} bytes, got {len(iv)}")
    if len(data) % BLOCK:
        raise ValueError(f"ciphertext must be a multiple of {BLOCK} bytes, "
                         f"got {len(data)}")
    if not data:
        return b""
    return _run(key, bytes(iv), bytes(data))
