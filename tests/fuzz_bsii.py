"""
Differential conformance harness: generate random valid BSII files and check
that our decoder produces byte-identical text to an independent reference
implementation.

The reference is fangyi-zhou's `sii-decode-rs`, which descends from
TheLazyTomcat's SII_Decrypt.  Ours was written from the format documentation
instead, so agreement across a large random corpus is real evidence that both
read the spec the same way -- which matters because this project has no real
BSII files to test against (retail archives contain none; they appear in save
games and some mods).

Usage:
    python tests/fuzz_bsii.py [count] [--ref PATH] [--seed N] [--keep]

PATH defaults to $SII_DECODE_REF, then to a `sii-decode` binary on PATH.  With
no reference available the harness self-checks instead: it still generates the
corpus and verifies every file parses and re-serialises, then reports that the
differential half was skipped.

Known, deliberate divergences from the Rust reference are classified rather
than counted as failures -- see KNOWN below.
"""
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bsii
import scsc

# Divergences from the Rust reference that are understood and deliberate.  Any
# difference that does not fall into one of these is a real failure.
KNOWN = {
    "float-1e7-boundary":
        "Same value, different notation around 1e7.  The Pascal reference "
        "picks the hex form when `Frac(v) <> 0 or v >= 1e7`; the Rust port "
        "uses `v.abs() <= 1e7` for the decimal form, so it hexes large "
        "negatives that Pascal prints in full and prints +1e7 as a decimal "
        "where Pascal hexes it.  We follow Pascal.",
    "hex-not-zero-padded":
        "Same bits, but the reference drops leading zeros.  Pascal builds the "
        "hex float with `IntToHex(Overlay, 8)`, and all 400k hex floats in "
        "this game's own text .sii files are 8 digits wide.  The Rust port "
        "uses `{:x}`, which is not padded.  We pad.",
}

# Types the reference cannot handle at all: 0x0A and 0x17 hit `todo!()` and
# abort the process, so the generator leaves them out of comparison runs.
UNSUPPORTED_BY_REF = "value types 0x0A (array of vec3s) and 0x17 (vec4s)"

CHARS = bsii.CHAR_TABLE

# Types the reference implements, so a comparison is meaningful.
COMPARABLE = [
    bsii.T_STRING, bsii.T_STRING_ARRAY, bsii.T_ENCODED, bsii.T_ENCODED_ARRAY,
    bsii.T_FLOAT, bsii.T_FLOAT_ARRAY, bsii.T_VEC2F, bsii.T_VEC3F,
    bsii.T_VEC3I, bsii.T_VEC3I_ARRAY, bsii.T_VEC4F_ARRAY,
    bsii.T_PLACEMENT, bsii.T_PLACEMENT_ARRAY,
    bsii.T_INT32, bsii.T_INT32_ARRAY, bsii.T_UINT32, bsii.T_UINT32_ARRAY,
    bsii.T_UINT16, bsii.T_UINT16_ARRAY, bsii.T_UINT32_ALT,
    bsii.T_INT64, bsii.T_INT64_ARRAY, bsii.T_UINT64, bsii.T_UINT64_ARRAY,
    bsii.T_BOOL, bsii.T_BOOL_ARRAY, bsii.T_ORDINAL,
    bsii.T_ID, bsii.T_ID_ARRAY, bsii.T_ID_ALT, bsii.T_ID_ARRAY_ALT,
    bsii.T_ID_ALT2,
]
# Implemented here but not by the reference.
OURS_ONLY = [bsii.T_VEC3F_ARRAY, bsii.T_VEC4F]


# --------------------------------------------------------------------------
# Generator
# --------------------------------------------------------------------------

def gen_float(rng):
    """A float from the whole interesting range, biased toward the values that
    exercise the decimal/hex formatting boundary."""
    kind = rng.randrange(10)
    if kind < 3:
        return float(rng.randint(-10000, 10000))
    if kind < 5:
        return rng.uniform(-1000, 1000)
    if kind == 5:
        return rng.choice([0.0, -0.0, 1.0, -1.0, 0.5, -0.5])
    if kind == 6:                       # around the 1e7 formatting boundary
        return float(rng.choice([9999999, 10000000, 10000001,
                                 -9999999, -10000000, -10000001]))
    if kind == 7:
        return rng.uniform(-1e9, 1e9)
    if kind == 8:
        return struct.unpack("<f", struct.pack("<I", rng.getrandbits(32)))[0]
    return float(rng.randint(-(1 << 20), 1 << 20))


def gen_ident(rng, maxlen=12):
    n = rng.randint(1, maxlen)
    return "".join(rng.choice(CHARS) for _ in range(n))


def enc_ident(s):
    value = 0
    for ch in reversed(s):
        value = value * 38 + CHARS.index(ch) + 1
    if value >= 1 << 63:
        raise ValueError("identifier does not fit in 63 bits")
    return struct.pack("<Q", value)


def gen_encoded(rng):
    """An identifier short enough to survive the 63-bit packing."""
    while True:
        s = gen_ident(rng, 11)
        try:
            enc_ident(s)
            return s
        except ValueError:
            continue


def gen_text(rng):
    """A string the reference can hold: it decodes as UTF-8 or panics."""
    kind = rng.randrange(8)
    if kind == 0:
        return b""
    if kind < 4:
        return gen_ident(rng, 20).encode()
    if kind < 6:
        return "".join(rng.choice(" ./-:()[]'!?*+#&%") + rng.choice(CHARS)
                       for _ in range(rng.randint(1, 8))).encode()
    if kind == 6:
        return "".join(rng.choice("äöüßéèñ日本語Ω") for _ in
                       range(rng.randint(1, 6))).encode("utf-8")
    return bytes(rng.randrange(32, 127) for _ in range(rng.randint(1, 24)))


def enc_string(b):
    return struct.pack("<I", len(b)) + b


def gen_id(rng, nameless_ok=True):
    kind = rng.randrange(10)
    if kind == 0:
        return bsii.Id(parts=[])
    if kind < 4 and nameless_ok:
        return bsii.Id(nameless=rng.getrandbits(64))
    return bsii.Id(parts=[gen_encoded(rng) for _ in range(rng.randint(1, 3))])


def enc_id(i):
    if i.nameless is not None:
        return b"\xff" + struct.pack("<Q", i.nameless)
    return bytes([len(i.parts)]) + b"".join(enc_ident(p) for p in i.parts)


def enc_value(rng, type_id, version, enum_keys):
    """Serialise one random value of `type_id`; return (bytes, expected)."""
    elem = bsii.ARRAY_OF.get(type_id)
    if elem is not None:
        n = rng.choice([0, 1, 1, 2, 3, rng.randint(0, 6)])
        parts, want = [], []
        for _ in range(n):
            raw, value = enc_value(rng, elem, version, enum_keys)
            parts.append(raw)
            want.append(value)
        return struct.pack("<I", n) + b"".join(parts), want

    if type_id == bsii.T_STRING:
        b = gen_text(rng)
        return enc_string(b), b
    if type_id == bsii.T_ENCODED:
        s = gen_encoded(rng)
        return enc_ident(s), s
    if type_id == bsii.T_FLOAT:
        v = gen_float(rng)
        return struct.pack("<f", v), struct.unpack("<f", struct.pack("<f", v))[0]
    if type_id in (bsii.T_VEC2F, bsii.T_VEC3F, bsii.T_VEC4F):
        n = {bsii.T_VEC2F: 2, bsii.T_VEC3F: 3, bsii.T_VEC4F: 4}[type_id]
        vs = [gen_float(rng) for _ in range(n)]
        raw = struct.pack(f"<{n}f", *vs)
        return raw, struct.unpack(f"<{n}f", raw)
    if type_id == bsii.T_PLACEMENT:
        if version == 1:
            vs = [gen_float(rng) for _ in range(7)]
            raw = struct.pack("<7f", *vs)
            return raw, struct.unpack("<7f", raw)
        vs = [gen_float(rng) for _ in range(3)]
        coef = float(rng.randrange(4096) | (rng.randrange(4096) << 12))
        rest = [gen_float(rng) for _ in range(4)]
        raw = struct.pack("<8f", vs[0], vs[1], vs[2], coef, *rest)
        got = struct.unpack("<8f", raw)
        c = int(got[3])
        return raw, (got[0] + (((c & 0xFFF) - 2048) << 9), got[1],
                     got[2] + ((((c >> 12) & 0xFFF) - 2048) << 9),
                     got[4], got[5], got[6], got[7])
    if type_id == bsii.T_VEC3I:
        vs = [rng.randint(-(1 << 31), (1 << 31) - 1) for _ in range(3)]
        return struct.pack("<3i", *vs), tuple(vs)
    if type_id == bsii.T_INT32:
        v = rng.randint(-(1 << 31), (1 << 31) - 1)
        return struct.pack("<i", v), v
    if type_id in (bsii.T_UINT32, bsii.T_UINT32_ALT):
        v = rng.choice([rng.randrange(1 << 32), 0xFFFFFFFF])
        return struct.pack("<I", v), v
    if type_id == bsii.T_UINT16:
        v = rng.choice([rng.randrange(1 << 16), 0xFFFF])
        return struct.pack("<H", v), v
    if type_id == bsii.T_INT64:
        v = rng.randint(-(1 << 63), (1 << 63) - 1)
        return struct.pack("<q", v), v
    if type_id == bsii.T_UINT64:
        v = rng.choice([rng.randrange(1 << 64), (1 << 64) - 1])
        return struct.pack("<Q", v), v
    if type_id == bsii.T_BOOL:
        v = rng.randrange(2)
        return bytes([v]), bool(v)
    if type_id == bsii.T_ORDINAL:
        v = rng.choice(enum_keys)
        return struct.pack("<I", v), v
    if type_id in (bsii.T_ID, bsii.T_ID_ALT, bsii.T_ID_ALT2):
        i = gen_id(rng)
        return enc_id(i), i
    raise AssertionError(f"generator missing type 0x{type_id:02x}")


def gen_file(rng, version=None, types=None):
    """Build one random BSII file; return (bytes, expected_values_per_block)."""
    version = version or rng.choice([2, 3])
    types = types or COMPARABLE
    out = [b"BSII", struct.pack("<I", version)]
    structs = {}
    n_structs = rng.randint(1, 4)
    for sid in range(1, n_structs + 1):
        fields = []
        body = [b"\x00\0\0\0", b"\x01", struct.pack("<I", sid),
                enc_string(gen_ident(rng, 16).encode())]
        for fi in range(rng.randint(1, 8)):
            t = rng.choice(types)
            body.append(struct.pack("<I", t))
            body.append(enc_string(f"{gen_ident(rng, 8)}_{fi}".encode()))
            keys = None
            if t == bsii.T_ORDINAL:
                keys = sorted({rng.randrange(64) for _ in range(rng.randint(1, 6))})
                body.append(struct.pack("<I", len(keys)))
                for k in keys:
                    body.append(struct.pack("<I", k))
                    body.append(enc_string(gen_text(rng)))
            fields.append((t, keys))
        body.append(b"\x00\0\0\0")
        structs[sid] = fields
        out.extend(body)

    expected = []
    for _ in range(rng.randint(1, 12)):
        sid = rng.randint(1, n_structs)
        out.append(struct.pack("<I", sid))
        out.append(enc_id(gen_id(rng)))
        values = []
        for t, keys in structs[sid]:
            raw, want = enc_value(rng, t, version, keys or [0])
            out.append(raw)
            values.append(want)
        expected.append((sid, values))
    out.append(b"\x00\0\0\0")
    out.append(b"\x00")
    return b"".join(out), expected


# --------------------------------------------------------------------------
# Harness
# --------------------------------------------------------------------------

def find_reference(explicit=None):
    for cand in (explicit, os.environ.get("SII_DECODE_REF"),
                 shutil.which("sii-decode"), shutil.which("sii-decode.exe")):
        if cand and os.path.isfile(cand):
            return cand
    return None


def run_reference(exe, path):
    r = subprocess.run([exe, path], capture_output=True)
    if r.returncode != 0:
        return None, r.stderr.decode("utf-8", "replace")
    # The reference logs to stderr and adds a trailing newline of its own.
    return r.stdout.replace(b"\r\n", b"\n").rstrip(b"\n"), None


def main(argv):
    count = 500
    seed = 0xC0FFEE
    ref = None
    keep = False
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--ref":
            i += 1
            ref = argv[i]
        elif a == "--seed":
            i += 1
            seed = int(argv[i], 0)
        elif a == "--keep":
            keep = True
        else:
            rest.append(a)
        i += 1
    if rest:
        count = int(rest[0])

    exe = find_reference(ref)
    print(f"cases      : {count}")
    print(f"seed       : {seed:#x}")
    print(f"reference  : {exe or 'none -- differential half skipped'}")

    rng = random.Random(seed)
    tmp = tempfile.mkdtemp(prefix="bsii_fuzz_")
    path = os.path.join(tmp, "case.sii")

    n_same = n_selfonly = n_refcrash = 0
    known = {}
    unexplained = []
    diffs = []
    parse_fail = []

    for case in range(count):
        # Every third case goes through the ScsC container as well, which
        # exercises AES + zlib against the reference's own implementation.
        wrap = exe is not None and case % 3 == 2
        version = rng.choice([2, 3])
        types = COMPARABLE if exe else COMPARABLE + OURS_ONLY
        data, expected = gen_file(rng, version=version, types=types)

        # 1. Self-check: it must parse, and the values must be what we encoded.
        try:
            parsed = bsii.parse(data)
            got = [(b.prototype_id, b.values) for b in parsed.blocks]
            where = value_mismatch(got, expected)
            if where:
                parse_fail.append((case, f"value differs from what was "
                                         f"encoded: {where}"))
                continue
            ours = parsed.to_text().rstrip(b"\n")
        except Exception as ex:                                  # noqa: BLE001
            parse_fail.append((case, repr(ex)))
            continue

        if exe is None:
            n_selfonly += 1
            continue

        # 2. Differential check against the reference binary.
        blob = data
        if wrap:
            blob = make_scsc(data, rng)
            if scsc.decode(blob) != data:
                parse_fail.append((case, "ScsC round-trip mismatch"))
                continue
        with open(path, "wb") as fh:
            fh.write(blob)
        theirs, err = run_reference(exe, path)
        if theirs is None:
            n_refcrash += 1
            if len(diffs) < 40:
                diffs.append((case, "reference aborted", err.strip()[-200:], data))
            continue
        if theirs == ours:
            n_same += 1
            continue
        labels = classify(ours, theirs)
        if labels is None:
            unexplained.append((case, first_diff(ours, theirs), blob))
        else:
            for label in labels:
                known[label] = known.get(label, 0) + 1

    print(f"\nself-check     : {count - len(parse_fail)}/{count} parsed and "
          f"round-tripped their encoded values")
    if exe:
        n_known = count - n_same - len(unexplained) - n_refcrash - len(parse_fail)
        print(f"identical      : {n_same}")
        print(f"known-different: {n_known}")
        for label, n in sorted(known.items()):
            print(f"    {label:22} seen in {n} cases")
            print(f"      {KNOWN[label]}")
        print(f"unexplained    : {len(unexplained)}")
        print(f"ref aborted    : {n_refcrash}")
    else:
        print(f"generated ok   : {n_selfonly}")

    if parse_fail:
        print(f"\nSELF-CHECK FAILURES ({len(parse_fail)}):")
        for c, why in parse_fail[:20]:
            print(f"  case {c}: {why}")

    if unexplained:
        print(f"\nUNEXPLAINED DIVERGENCES ({len(unexplained)}):")
        for c, detail, blob in unexplained[:20]:
            print(f"  case {c}: {detail}")
        if keep:
            for c, _, blob in unexplained:
                with open(os.path.join(tmp, f"diff_{c}.sii"), "wb") as fh:
                    fh.write(blob)
            print(f"\n  inputs kept in {tmp}")

    if not keep:
        shutil.rmtree(tmp, ignore_errors=True)
    return 1 if parse_fail or unexplained else 0


def make_scsc(payload, rng):
    """Wrap `payload` the way the game does, so the reference has to decrypt."""
    import zlib
    comp = zlib.compress(payload, 6)
    comp += b"\x00" * ((-len(comp)) % 16)
    iv = bytes(rng.randrange(256) for _ in range(16))
    return (b"ScsC" + bytes(32) + iv + struct.pack("<I", len(payload))
            + aes_encrypt_cbc(scsc.KEY, iv, comp))


def aes_encrypt_cbc(key, iv, data):
    """Encryption exists only here, to build inputs for the reference."""
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        e = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        return e.update(data) + e.finalize()
    except ImportError:
        pass
    from Crypto.Cipher import AES as _AES
    return _AES.new(key, _AES.MODE_CBC, iv).encrypt(data)


def first_diff(a, b):
    la, lb = a.split(b"\n"), b.split(b"\n")
    for i in range(max(len(la), len(lb))):
        x = la[i] if i < len(la) else b"<eof>"
        y = lb[i] if i < len(lb) else b"<eof>"
        if x != y:
            return f"line {i}: ours={x!r} ref={y!r}"
    return "identical?"


def same_value(a, b):
    """Equality that treats two NaNs with the same bits as equal, since `!=`
    on NaN would otherwise flag every randomly generated bit pattern."""
    if isinstance(a, float) and isinstance(b, float):
        return struct.pack("<f", a) == struct.pack("<f", b)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return (len(a) == len(b)
                and all(same_value(x, y) for x, y in zip(a, b)))
    return a == b


def value_mismatch(got, expected, path=""):
    """Describe the first place two decoded value trees differ, else ''."""
    if len(got) != len(expected):
        return f"{path}: {len(got)} blocks, expected {len(expected)}"
    for i, (g, e) in enumerate(zip(got, expected)):
        if g[0] != e[0]:
            return f"{path}block[{i}]: structure {g[0]}, expected {e[0]}"
        for j, (x, y) in enumerate(zip(g[1], e[1])):
            if not same_value(x, y):
                return f"{path}block[{i}].value[{j}]: got {x!r}, want {y!r}"
    return ""


# --------------------------------------------------------------------------
# Divergence classification
# --------------------------------------------------------------------------
_TOKENS = __import__("re").compile(r"([\s(),;:\[\]]+)")


def _bits(token):
    """The float32 bit pattern a token denotes, or None if it is not a float."""
    if token.startswith("&"):
        try:
            return int(token[1:], 16) & 0xFFFFFFFF
        except ValueError:
            return None
    try:
        v = float(token)
    except ValueError:
        return None
    return struct.unpack("<I", struct.pack("<f", v))[0]


def classify_line(ours, theirs):
    """Label why two rendered lines differ, or None if the reason is unknown."""
    a = _TOKENS.split(ours)
    b = _TOKENS.split(theirs)
    if len(a) != len(b):
        return None
    labels = set()
    for x, y in zip(a, b):
        if x == y:
            continue
        if (x.startswith("&") and y.startswith("&")
                and len(x) == 9 and len(y) < 9
                and x[1:].lstrip("0") == y[1:].lstrip("0")):
            labels.add("hex-not-zero-padded")
            continue
        bx, by = _bits(x), _bits(y)
        if bx is not None and bx == by and x.startswith("&") != y.startswith("&"):
            # Same bits, one side hex and one decimal.  That is only the 1e7
            # rule if the value is actually at the boundary; anything else
            # rendering this way is a real difference wearing the same shape,
            # which is how a precision bug once hid in this bucket.
            decimal = y if x.startswith("&") else x
            value = float(decimal)
            if abs(value) >= 1e7 and value.is_integer():
                labels.add("float-1e7-boundary")
                continue
        return None
    return labels or None


def classify(ours, theirs):
    """Label every differing line; None if any line is unexplained."""
    la, lb = ours.split(b"\n"), theirs.split(b"\n")
    if len(la) != len(lb):
        return None
    labels = set()
    for x, y in zip(la, lb):
        if x == y:
            continue
        got = classify_line(x.decode("utf-8", "replace"),
                            y.decode("utf-8", "replace"))
        if got is None:
            return None
        labels |= got
    return labels


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
