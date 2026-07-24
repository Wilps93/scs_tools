"""Validate the pure-Python AES against the published FIPS-197 / NIST vectors.

The pure-Python path is tested directly (not through `decrypt_cbc`) so the
result does not depend on whether an optional native backend is installed; the
public entry point is then checked to agree with it.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import aes

h = bytes.fromhex
ZERO_IV = b"\x00" * 16
fails = []


def check(name, got, want):
    ok = got == want
    if not ok:
        fails.append(f"{name}: got {got!r}, want {want!r}")
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")


# --- FIPS-197 appendix C: one block, ECB == CBC with an all-zero IV ---------
FIPS197 = h("00112233445566778899aabbccddeeff")
print("FIPS-197 C.1/C.2/C.3 single block")
for bits, key, ct in [
    (128, "000102030405060708090a0b0c0d0e0f", "69c4e0d86a7b0430d8cdb78070b4c55a"),
    (192, "000102030405060708090a0b0c0d0e0f1011121314151617",
     "dda97ca4864cdfe06eaf70a0ec0d7191"),
    (256, "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f",
     "8ea2b7ca516745bfeafc49904b496089"),
]:
    check(f"AES-{bits}", aes._decrypt_cbc_python(h(key), ZERO_IV, h(ct)), FIPS197)

# --- NIST SP 800-38A F.2.6: CBC-AES256, four chained blocks ----------------
print("NIST SP 800-38A F.2.6 CBC-AES256")
KEY = h("603deb1015ca71be2b73aef0857d77811f352c073b6108d72d9810a30914dff4")
IV = h("000102030405060708090A0B0C0D0E0F")
CT = h("f58c4c04d6e5f1ba779eabfb5f7bfbd6"
       "9cfc4e967edb808d679f777bc6702c7d"
       "39f23369a9d9bacfa530e26304231461"
       "b2eb05e2c39be9fcda6c19078c6a9d1b")
PT = h("6bc1bee22e409f96e93d7e117393172a"
       "ae2d8a571e03ac9c9eb76fac45af8e51"
       "30c81c46a35ce411e5fbc1191a0a52ef"
       "f69f2445df4f9b17ad2b417be66c3710")
check("4-block chain", aes._decrypt_cbc_python(KEY, IV, CT), PT)
# Chaining must be positional: decrypting block 3 alone needs block 2 as its IV.
check("block 3 alone", aes._decrypt_cbc_python(KEY, CT[16:32], CT[32:48]), PT[32:48])

# --- The public entry point and the active backend agree -------------------
print(f"backend in use: {aes.backend}")
check("decrypt_cbc == pure python", aes.decrypt_cbc(KEY, IV, CT), PT)
check("empty input", aes.decrypt_cbc(KEY, IV, b""), b"")

print("argument validation")
for name, args in [("short IV", (KEY, IV[:8], CT)),
                   ("ragged ciphertext", (KEY, IV, CT[:20])),
                   ("bad key length", (KEY[:20], IV, CT))]:
    try:
        aes.decrypt_cbc(*args)
        fails.append(f"{name}: expected ValueError")
        print(f"  FAIL {name}")
    except ValueError:
        print(f"  ok   {name}")

# A longer random-ish message exercises the block loop past the table warm-up.
data = bytes((i * 37 + 11) & 0xFF for i in range(16 * 64))
ref = aes._decrypt_cbc_python(KEY, IV, data)
check("64 blocks vs backend", aes.decrypt_cbc(KEY, IV, data), ref)

# Every backend available on this machine must agree with the reference, not
# just the one that happened to be selected.
print("all available backends")
for name, build in aes._CANDIDATES:
    try:
        run = build()
    except Exception as ex:                                      # noqa: BLE001
        print(f"  --   {name} not available ({type(ex).__name__})")
        continue
    check(f"{name} matches pure python", run(KEY, IV, data), ref)
    for bits, k in ((128, KEY[:16]), (192, KEY[:24]), (256, KEY)):
        check(f"{name} AES-{bits}",
              run(k, IV, data), aes._decrypt_cbc_python(k, IV, data))

# A backend that disagrees with the known-answer vector must be rejected
# rather than used: silently wrong plaintext is the worst outcome here.
print("backend self-test rejects a bad implementation")
saved = aes._CANDIDATES[:]
try:
    aes._CANDIDATES[:] = [("sabotage", lambda: (lambda k, i, d: b"\x00" * len(d)))]
    name, _ = aes._find_backend()
    check("wrong backend rejected", name, "python")
    aes._CANDIDATES[:] = [("sabotage", lambda: (_ for _ in ()).throw(OSError("nope")))]
    name, _ = aes._find_backend()
    check("broken backend rejected", name, "python")
finally:
    aes._CANDIDATES[:] = saved

t0 = time.time()
aes._decrypt_cbc_python(KEY, IV, bytes(1 << 18))
print(f"pure-python speed: {0.25 / (time.time() - t0):.2f} MB/s")

print("\nFAILED" if fails else "\nall AES vectors pass")
for f in fails:
    print("  " + f)
sys.exit(1 if fails else 0)
