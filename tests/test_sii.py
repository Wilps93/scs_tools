"""SII decoding: BSII parse + text output, ScsC decrypt, and the layered
`sii.decode()` dispatcher.

The BSII input is the worked example from the format specification
(TheLazyTomcat/SII_Decrypt, `Documents/Binary SII - Format.txt`), so the parsed
structure is checked against numbers that document states outright.  The ScsC
fixtures were built by compressing and encrypting known plaintext with the
published game key.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bsii
import scsc
import sii
import sii3nk

fails = []


def check(name, got, want):
    ok = got == want
    if not ok:
        fails.append(f"{name}:\n    got  {got!r}\n    want {want!r}")
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")


def check_raises(name, exc, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except exc:
        print(f"  ok   {name}")
        return
    except Exception as ex:                                  # noqa: BLE001
        fails.append(f"{name}: raised {ex!r}, expected {exc.__name__}")
    else:
        fails.append(f"{name}: no error, expected {exc.__name__}")
    print(f"  FAIL {name}")


# --------------------------------------------------------------------------
# BSII: the specification's worked example
# --------------------------------------------------------------------------
BSII_SPEC = bytes.fromhex(
    "42534949" "02000000"                      # "BSII", version 2
    "00000000" "01" "01000000"                 # structure block, valid, id 1
    "0f000000" "66697273745f7374727563747572"  # "first_structure"
    "65"
    "25000000" "0b000000" "696e7433325f6669656c64"           # int32_field
    "36000000" "14000000"
    "62797465626f6f6c5f61727261795f6669656c64"               # bytebool array
    "34000000" "18000000"
    "656d7074795f75696e7436345f61727261795f6669656c64"       # empty u64 array
    "00000000"                                 # end of field list
    "00000000" "01" "02000000"                 # structure block, valid, id 2
    "04000000" "6c617374"                      # "last"
    "05000000" "0c000000" "73696e676c655f6669656c64"         # single_field
    "00000000"
    "01000000" "ff0102030405060708"            # data block for structure 1
    "ffffffff"                                 # int32 = -1
    "03000000" "000100"                        # bool[3] = false,true,false
    "00000000"                                 # u64[0]
    "02000000" "fff8f9fafbfcfdfeff"            # data block for structure 2
    "0000803f"                                 # float 1.0
    "00000000" "00"                            # terminating structure block
)

SPEC_TEXT = b"""SiiNunit
{
first_structure : _nameless.807.0605.0403.0201 {
  int32_field: -1
  bytebool_array_field: 3
  bytebool_array_field[0]: false
  bytebool_array_field[1]: true
  bytebool_array_field[2]: false
  empty_uint64_array_field: 0
}
last : _nameless.fffe.fdfc.fbfa.f9f8 {
  single_field: 1
}
}
"""

print("BSII: specification example")
f = bsii.parse(BSII_SPEC)
check("version", f.version, 2)
check("prototype count", len(f.prototypes), 2)
check("data block count", len(f.blocks), 2)
check("structure 1 name", f.prototypes[1].name, "first_structure")
check("structure 1 field count", len(f.prototypes[1].fields), 3)
check("structure 2 name", f.prototypes[2].name, "last")
check("int32 value", f.blocks[0].values[0], -1)
check("bool array", f.blocks[0].values[1], [False, True, False])
check("empty array", f.blocks[0].values[2], [])
check("float value", f.blocks[1].values[0], 1.0)
check("text output", f.to_text(), SPEC_TEXT)
check("to_text() helper", bsii.to_text(BSII_SPEC), SPEC_TEXT)
check("blocks_named", [b.prototype_id for b in f.blocks_named("last")], [2])
check("fields() pairing",
      [(vp.name, v) for vp, v in f.fields(f.blocks[1])], [("single_field", 1.0)])

print("BSII: identifiers")
check("nameless full", str(bsii.Id(nameless=0x0807060504030201)),
      "_nameless.807.0605.0403.0201")
check("nameless short", str(bsii.Id(nameless=0x060504030201)),
      "_nameless.605.0403.0201")
check("nameless zero", str(bsii.Id(nameless=0)), "_nameless.0")
check("named", str(bsii.Id(parts=["first", "second"])), "first.second")
check("empty id", str(bsii.Id(parts=[])), "null")

print("BSII: value formatting")
check("integral float", bsii._fmt_float(1.0), "1")
check("negative integral", bsii._fmt_float(-2048.0), "-2048")
check("fractional -> hex", bsii._fmt_float(0.5), "&3f000000")
# The reference switches to hex at +1e7, but not for large negatives.
check("1e7 -> hex", bsii._fmt_float(1e7), "&4b189680")
check("-1e7 stays decimal", bsii._fmt_float(-1e7), "-10000000")
check("nan -> hex", bsii._fmt_float(float("nan")), "&7fc00000")
check("inf -> hex", bsii._fmt_float(float("inf")), "&7f800000")
check("bare string", bsii._fmt_string(b"abc_123"), "abc_123")
check("empty string", bsii._fmt_string(b""), '""')
check("quoted string", bsii._fmt_string(b"a b"), '"a b"')
check("escaped byte", bsii._fmt_string(b"a\xffb"), '"a\\xffb"')
check("u32 nil", bsii._FMT[bsii.T_UINT32](0xFFFFFFFF), "nil")
check("u16 nil", bsii._FMT[bsii.T_UINT16](0xFFFF), "nil")
check("u16 value", bsii._FMT[bsii.T_UINT16](7), "7")

print("BSII: rejects bad input")
check_raises("bad signature", bsii.BsiiError, bsii.parse, b"BSI\x00" + b"\x02\0\0\0")
check_raises("unsupported version", bsii.BsiiError, bsii.parse,
             b"BSII" + b"\x04\0\0\0")
check_raises("truncated", bsii.BsiiError, bsii.parse, b"BSII" + b"\x02\0\0\0")
check_raises("too short", bsii.BsiiError, bsii.parse, b"BSII")
check_raises("undefined structure", bsii.BsiiError, bsii.parse,
             b"BSII" + b"\x02\0\0\0" + b"\x09\0\0\0")

print("BSII: version 1 placement is 7 plain floats")
# Same layout as the spec example but one vec7s field, in format version 1.
import struct                                                     # noqa: E402

# One structure "place" with a single placement field, then one instance.
PLACE_STRUCT = (b"\x00\0\0\0" + b"\x01" + struct.pack("<I", 1)
                + struct.pack("<I", 5) + b"place"
                + struct.pack("<I", bsii.T_PLACEMENT) + struct.pack("<I", 3)
                + b"pos"
                + b"\x00\0\0\0")
PLACE_BLOCK = struct.pack("<I", 1) + b"\xff" + struct.pack("<Q", 1)
END = b"\x00\0\0\0" + b"\x00"


def place_file(version, floats):
    return (b"BSII" + struct.pack("<I", version) + PLACE_STRUCT + PLACE_BLOCK
            + struct.pack(f"<{len(floats)}f", *floats) + END)


fv1 = bsii.parse(place_file(1, (1, 2, 3, 4, 5, 6, 7)))
check("v1 version", fv1.version, 1)
check("v1 vec7 unbiased", fv1.blocks[0].values[0], (1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0))
check("v1 placement text",
      fv1.to_text().splitlines()[3], b"  pos: (1, 2, 3) (4; 5, 6, 7)")

# In v2 the same field carries a hidden 4th component holding two biases:
# low 12 bits bias x, next 12 bits bias z, each offset by 2048 and scaled 512x.
bias = float((2048 + 1) | ((2048 + 2) << 12))
fv2 = bsii.parse(place_file(2, (1, 2, 3, bias, 5, 6, 7, 8)))
check("v2 bias applied", fv2.blocks[0].values[0],
      (1.0 + (1 << 9), 2.0, 3.0 + (2 << 9), 5.0, 6.0, 7.0, 8.0))
check("v2 neutral bias", bsii.parse(
    place_file(2, (1, 2, 3, float(2048 | (2048 << 12)), 5, 6, 7, 8))
).blocks[0].values[0], (1.0, 2.0, 3.0, 5.0, 6.0, 7.0, 8.0))
check("v3 parses like v2", bsii.parse(
    place_file(3, (1, 2, 3, bias, 5, 6, 7, 8))).blocks[0].values[0],
    fv2.blocks[0].values[0])

# --------------------------------------------------------------------------
# BSII: every supported value type, round-tripped through a generated file
# --------------------------------------------------------------------------
print("BSII: all value types round-trip")


def enc_str(s):
    """Pack an identifier into the base-38 representation the format uses."""
    value = 0
    for ch in reversed(s):
        value = value * 38 + bsii.CHAR_TABLE.index(ch) + 1
    return struct.pack("<Q", value)


def enc_id(id_):
    if id_.nameless is not None:
        return b"\xff" + struct.pack("<Q", id_.nameless)
    return bytes([len(id_.parts)]) + b"".join(enc_str(p) for p in id_.parts)


def enc_string(b):
    return struct.pack("<I", len(b)) + b


ID_A = bsii.Id(parts=["company", "volvo"])
ID_B = bsii.Id(nameless=0x1234_5678_9ABC_DEF0)

# (type id, encoded bytes, expected parsed value)
CASES = [
    (bsii.T_STRING, enc_string(b"hello world"), b"hello world"),
    (bsii.T_STRING_ARRAY,
     struct.pack("<I", 2) + enc_string(b"a") + enc_string(b""), [b"a", b""]),
    (bsii.T_ENCODED, enc_str("truck_01"), "truck_01"),
    (bsii.T_ENCODED_ARRAY,
     struct.pack("<I", 2) + enc_str("ab") + enc_str("z"), ["ab", "z"]),
    (bsii.T_FLOAT, struct.pack("<f", 0.25), 0.25),
    (bsii.T_FLOAT_ARRAY, struct.pack("<I3f", 3, 1, 2, 3), [1.0, 2.0, 3.0]),
    (bsii.T_VEC2F, struct.pack("<2f", 1, 2), (1.0, 2.0)),
    (bsii.T_VEC3F, struct.pack("<3f", 1, 2, 3), (1.0, 2.0, 3.0)),
    (bsii.T_VEC3F_ARRAY, struct.pack("<I6f", 2, 1, 2, 3, 4, 5, 6),
     [(1.0, 2.0, 3.0), (4.0, 5.0, 6.0)]),
    (bsii.T_VEC3I, struct.pack("<3i", -1, 0, 7), (-1, 0, 7)),
    (bsii.T_VEC3I_ARRAY, struct.pack("<I3i", 1, 1, 2, 3), [(1, 2, 3)]),
    (bsii.T_VEC4F, struct.pack("<4f", 1, 2, 3, 4), (1.0, 2.0, 3.0, 4.0)),
    (bsii.T_VEC4F_ARRAY, struct.pack("<I4f", 1, 1, 2, 3, 4), [(1.0, 2.0, 3.0, 4.0)]),
    (bsii.T_PLACEMENT, struct.pack("<8f", 1, 2, 3, float(2048 | (2048 << 12)),
                                   5, 6, 7, 8),
     (1.0, 2.0, 3.0, 5.0, 6.0, 7.0, 8.0)),
    (bsii.T_PLACEMENT_ARRAY,
     struct.pack("<I", 1) + struct.pack("<8f", 1, 2, 3,
                                        float(2048 | (2048 << 12)), 5, 6, 7, 8),
     [(1.0, 2.0, 3.0, 5.0, 6.0, 7.0, 8.0)]),
    (bsii.T_INT32, struct.pack("<i", -2147483648), -2147483648),
    (bsii.T_INT32_ARRAY, struct.pack("<I2i", 2, -1, 2), [-1, 2]),
    (bsii.T_UINT32, struct.pack("<I", 4294967295), 4294967295),
    (bsii.T_UINT32_ARRAY, struct.pack("<I2I", 2, 0, 9), [0, 9]),
    (bsii.T_UINT16, struct.pack("<H", 65535), 65535),
    (bsii.T_UINT16_ARRAY, struct.pack("<I2H", 2, 1, 2), [1, 2]),
    (bsii.T_UINT32_ALT, struct.pack("<I", 12345), 12345),
    (bsii.T_INT64, struct.pack("<q", -(2 ** 63)), -(2 ** 63)),
    (bsii.T_INT64_ARRAY, struct.pack("<I2q", 2, -1, 2), [-1, 2]),
    (bsii.T_UINT64, struct.pack("<Q", 2 ** 64 - 1), 2 ** 64 - 1),
    (bsii.T_UINT64_ARRAY, struct.pack("<I2Q", 2, 0, 5), [0, 5]),
    (bsii.T_BOOL, b"\x01", True),
    (bsii.T_BOOL_ARRAY, struct.pack("<I", 3) + b"\x00\x02\x00",
     [False, True, False]),
    (bsii.T_ORDINAL, struct.pack("<I", 2), 2),
    (bsii.T_ID, enc_id(ID_A), ID_A),
    (bsii.T_ID_ARRAY, struct.pack("<I", 2) + enc_id(ID_A) + enc_id(ID_B),
     [ID_A, ID_B]),
    (bsii.T_ID_ALT, enc_id(ID_B), ID_B),
    (bsii.T_ID_ARRAY_ALT, struct.pack("<I", 1) + enc_id(ID_A), [ID_A]),
    (bsii.T_ID_ALT2, enc_id(bsii.Id(parts=[])), bsii.Id(parts=[])),
]

# Ordinal fields carry their string table in the structure block.
ORDINALS = {0: b"none", 1: b"low", 2: b"high"}
fields = b""
for i, (type_id, _, _) in enumerate(CASES):
    fields += struct.pack("<I", type_id) + enc_string(f"f{i:02d}".encode())
    if type_id == bsii.T_ORDINAL:
        fields += struct.pack("<I", len(ORDINALS))
        for k, v in ORDINALS.items():
            fields += struct.pack("<I", k) + enc_string(v)
all_types = (b"BSII" + struct.pack("<I", 2)
             + b"\x00\0\0\0" + b"\x01" + struct.pack("<I", 3)
             + enc_string(b"every_type") + fields + b"\x00\0\0\0"
             + struct.pack("<I", 3) + enc_id(ID_B)
             + b"".join(raw for _, raw, _ in CASES)
             + b"\x00\0\0\0" + b"\x00")

parsed = bsii.parse(all_types)
check("all-types field count", len(parsed.prototypes[3].fields), len(CASES))
check("all-types value count", len(parsed.blocks[0].values), len(CASES))
for i, (type_id, _, want) in enumerate(CASES):
    check(f"type 0x{type_id:02x} value", parsed.blocks[0].values[i], want)
def fname(type_id):
    """Field name generated for the first case with this type id."""
    return "f%02d" % next(i for i, c in enumerate(CASES) if c[0] == type_id)


check("ordinal string table",
      parsed.prototypes[3].fields[int(fname(bsii.T_ORDINAL)[1:])].enum_values,
      ORDINALS)

# Every type must also have a text representation -- this is what catches a
# type that parses but has no entry in the output table.
text = parsed.to_text().decode()
check("all-types text has every field",
      sum(f"  f{i:02d}:" in text for i in range(len(CASES))), len(CASES))
check("ordinal resolves to its string",
      f"  {fname(bsii.T_ORDINAL)}: high" in text, True)
check("nil for max u32", f"  {fname(bsii.T_UINT32)}: nil" in text, True)
check("nil for max u16", f"  {fname(bsii.T_UINT16)}: nil" in text, True)
check("named id", f"  {fname(bsii.T_ID)}: company.volvo" in text, True)
check("nameless id",
      f"  {fname(bsii.T_ID_ALT)}: _nameless.1234.5678.9abc.def0" in text, True)
check("empty id", f"  {fname(bsii.T_ID_ALT2)}: null" in text, True)
check("id array element",
      f"  {fname(bsii.T_ID_ARRAY)}[1]: _nameless.1234.5678.9abc.def0" in text,
      True)
check("placement text",
      f"  {fname(bsii.T_PLACEMENT)}: (1, 2, 3) (5; 6, 7, 8)" in text, True)
check("vec4 semicolon", f"  {fname(bsii.T_VEC4F)}: (1; 2, 3, 4)" in text, True)
check("array length line", f"  {fname(bsii.T_FLOAT_ARRAY)}: 3" in text, True)

# --------------------------------------------------------------------------
# ScsC
# --------------------------------------------------------------------------
SCSC_TEXT = bytes.fromhex(
    "53637343000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
    "0f1e2d3c4b5a69788796a5b4c3d2e1f03b0000003fe3dcc02f8d92ff76dcc6cac34f52f5"
    "feae5cfc503256c20a0a6d27ea50aecde9977f7eadfa751932bb9048413b157646f4c371"
    "96edc2576946af755d5e1eb1")
SCSC_TEXT_PLAIN = (b'SiiNunit\n{\nuser_profile : _nameless.1 {\n'
                   b'  name: "Test"\n}\n}\n')
SCSC_BSII = bytes.fromhex(
    "53637343000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
    "0f1e2d3c4b5a69788796a5b4c3d2e1f0d200000006cf3edc1ad8a32e32170c911da8a5fb"
    "e4b569b9b8be6cf2441db7558d3447efe2b00f1a8453e54b9b8b6d58a5df7f440a4b3a6f"
    "70c03c21e3e541a991280233c79526d48cf69ea1f4abbc62cacd2447504a0772bebdb0fa"
    "eca58344523dddd9316d6ae96670d7e5096147438e8342cdaa148580c71f0d349d2a2af6"
    "fe3191a663f8688229e6dd8302a2222e6983ce87c8a913aa6f99a138b44e639c4d1b4316")

print("ScsC")
check("is_scsc", scsc.is_scsc(SCSC_TEXT), True)
check("not scsc", scsc.is_scsc(b"SiiNunit\n{}"), False)
check("decode to text", scsc.decode(SCSC_TEXT), SCSC_TEXT_PLAIN)
check("decode to bsii", scsc.decode(SCSC_BSII), BSII_SPEC)
hmac, iv, size, body = scsc.parse(SCSC_TEXT)
check("header hmac", hmac, bytes(range(32)))
check("header iv", iv, bytes.fromhex("0f1e2d3c4b5a69788796a5b4c3d2e1f0"))
check("header size", size, len(SCSC_TEXT_PLAIN))
check("ciphertext is block-aligned", len(body) % 16, 0)
check_raises("short header", scsc.ScscError, scsc.parse, b"ScsC")
check_raises("bad signature", scsc.ScscError, scsc.parse, b"XXXX" + bytes(52))
check_raises("ragged ciphertext", scsc.ScscError, scsc.parse,
             b"ScsC" + bytes(52) + bytes(5))
check_raises("wrong key", scsc.ScscError, scsc.decode, SCSC_TEXT, bytes(32))

# --------------------------------------------------------------------------
# 3nK
# --------------------------------------------------------------------------
print("3nK")
plain = b"SiiNunit\n{\n" + bytes(range(256)) * 3 + b"\n}\n"
for seed in (0, 1, 7, 255):
    blob = b"3nK\x01\x00" + bytes([seed]) + bytes(
        b ^ sii3nk.KEY[(seed + j) & 0xFF] for j, b in enumerate(plain))
    check(f"seed {seed}", sii3nk.decode(blob), plain)
check("empty payload", sii3nk.decode(b"3nK\x01\x00\x2a"), b"")
check("passthrough", sii3nk.decode(b"SiiNunit"), b"SiiNunit")

# --------------------------------------------------------------------------
# Layered dispatch
# --------------------------------------------------------------------------
print("sii.decode dispatch")
check("detect text", sii.detect(b"SiiNunit\n{}"), sii.TEXT)
check("detect bsii", sii.detect(BSII_SPEC), sii.BSII)
check("detect scsc", sii.detect(SCSC_TEXT), sii.SCSC)
check("detect 3nk", sii.detect(b"3nK\x01\x00\x00rest"), sii.NK3)
check("detect other", sii.detect(b"DDS \x00\x00\x00\x00"), sii.UNKNOWN)
check("is_sii", sii.is_sii(BSII_SPEC), True)
check("is_sii negative", sii.is_sii(b"PK\x03\x04"), False)

check("text passthrough", sii.decode(b"SiiNunit\n{}"), b"SiiNunit\n{}")
check("non-sii passthrough", sii.decode(b"DDS abc"), b"DDS abc")
check("scsc -> text", sii.decode(SCSC_TEXT), SCSC_TEXT_PLAIN)
check("bsii -> text", sii.decode(BSII_SPEC), SPEC_TEXT)
check("scsc -> bsii -> text", sii.decode(SCSC_BSII), SPEC_TEXT)
check("keep_binary stops at bsii", sii.decode(SCSC_BSII, keep_binary=True), BSII_SPEC)

# 3nK wrapping an ScsC blob: both layers have to come off.
seed = 0x11
nested = b"3nK\x01\x00" + bytes([seed]) + bytes(
    b ^ sii3nk.KEY[(seed + j) & 0xFF] for j, b in enumerate(SCSC_BSII))
check("3nk -> scsc -> bsii -> text", sii.decode(nested), SPEC_TEXT)

print("sii.decode error handling")
broken = SCSC_TEXT[:56] + bytes(16)
check_raises("strict raises", sii.SiiError, sii.decode, broken)
check("ignore returns input", sii.decode(broken, errors="ignore"), broken)
check_raises("bad errors argument", ValueError, sii.decode, b"", errors="nope")
# Failing on a later layer keeps whatever was already unwrapped.
half = b"3nK\x01\x00\x00" + bytes(
    b ^ sii3nk.KEY[j & 0xFF] for j, b in enumerate(b"BSII" + b"\x02\0\0\0"))
check("ignore keeps partial", sii.decode(half, errors="ignore"),
      b"BSII" + b"\x02\0\0\0")

print("\nFAILED" if fails else "\nall SII format tests pass")
for f in fails:
    print("  " + f)
sys.exit(1 if fails else 0)
