"""
Binary SII (`BSII`) reader -- parses the binary unit serialisation and writes it
back out as ordinary textual `SiiNunit`.

Format versions 1, 2 and 3 are supported.  A file is a header followed by a
stream of blocks:

  * a **structure block** (block type 0) defines a named struct: an ID, a name
    and a list of `(value type, value name, type-specific data)` fields,
    terminated by a value type of 0.  A structure block whose validity byte is
    0 terminates the file.
  * a **data block** (block type = some structure ID) is one instance: a block
    ID followed by the field values back to back, with no separators.

Structure blocks always precede the data blocks that use them.

Version 1 differs from 2/3 only in value types 0x19 / 0x1A, which hold 7 plain
floats there and 8 floats with two packed bias values here.

Spec: TheLazyTomcat/SII_Decrypt, `Documents/Binary SII - {Format,Types}.txt`.
Text output follows the same project's `SII_Decode_*` units so that the result
is comparable byte for byte.
"""

import math
import struct

__all__ = ["BsiiError", "is_bsii", "parse", "to_text", "MAGIC",
           "BsiiFile", "Prototype", "ValuePrototype", "DataBlock", "Id"]

MAGIC = b"BSII"
SUPPORTED_VERSIONS = (1, 2, 3)

# Value types.  Names follow the reference documentation.
T_STRING = 0x01
T_STRING_ARRAY = 0x02
T_ENCODED = 0x03
T_ENCODED_ARRAY = 0x04
T_FLOAT = 0x05
T_FLOAT_ARRAY = 0x06
T_VEC2F = 0x07
T_VEC3F = 0x09
T_VEC3F_ARRAY = 0x0A
T_VEC3I = 0x11
T_VEC3I_ARRAY = 0x12
T_VEC4F = 0x17
T_VEC4F_ARRAY = 0x18
T_PLACEMENT = 0x19          # vec7s in v1, vec8s in v2+
T_PLACEMENT_ARRAY = 0x1A
T_INT32 = 0x25
T_INT32_ARRAY = 0x26
T_UINT32 = 0x27
T_UINT32_ARRAY = 0x28
T_UINT16 = 0x2B
T_UINT16_ARRAY = 0x2C
T_UINT32_ALT = 0x2F
T_INT64 = 0x31
T_INT64_ARRAY = 0x32
T_UINT64 = 0x33
T_UINT64_ARRAY = 0x34
T_BOOL = 0x35
T_BOOL_ARRAY = 0x36
T_ORDINAL = 0x37            # "enum": u32 index into a per-field string table
T_ID = 0x39
T_ID_ARRAY = 0x3A
T_ID_ALT = 0x3B
T_ID_ARRAY_ALT = 0x3C
T_ID_ALT2 = 0x3D

#: array value type -> the element type it is an array of.
ARRAY_OF = {
    T_STRING_ARRAY: T_STRING,
    T_ENCODED_ARRAY: T_ENCODED,
    T_FLOAT_ARRAY: T_FLOAT,
    T_VEC3F_ARRAY: T_VEC3F,
    T_VEC3I_ARRAY: T_VEC3I,
    T_VEC4F_ARRAY: T_VEC4F,
    T_PLACEMENT_ARRAY: T_PLACEMENT,
    T_INT32_ARRAY: T_INT32,
    T_UINT32_ARRAY: T_UINT32,
    T_UINT16_ARRAY: T_UINT16,
    T_INT64_ARRAY: T_INT64,
    T_UINT64_ARRAY: T_UINT64,
    T_BOOL_ARRAY: T_BOOL,
    T_ID_ARRAY: T_ID,
    T_ID_ARRAY_ALT: T_ID,
}

# Encoded strings pack characters into a base-38 number; index 0 is unused.
CHAR_TABLE = "0123456789abcdefghijklmnopqrstuvwxyz_"

_U8 = struct.Struct("<B")
_U16 = struct.Struct("<H")
_U32 = struct.Struct("<I")
_I32 = struct.Struct("<i")
_U64 = struct.Struct("<Q")
_I64 = struct.Struct("<q")
_F32 = struct.Struct("<f")


class BsiiError(Exception):
    """Malformed, truncated or unsupported binary SII data."""


class Id:
    """A unit ID: either a dotted name or an opaque 64-bit "nameless" value."""

    __slots__ = ("parts", "nameless")

    def __init__(self, parts=(), nameless=None):
        self.parts = tuple(parts)
        self.nameless = nameless

    def __eq__(self, other):
        return (isinstance(other, Id) and self.parts == other.parts
                and self.nameless == other.nameless)

    def __hash__(self):
        return hash((self.parts, self.nameless))

    def __repr__(self):
        return f"Id({str(self)!r})"

    def __str__(self):
        if self.nameless is None:
            return ".".join(self.parts) if self.parts else "null"
        value = self.nameless
        if value == 0:
            return "_nameless.0"
        # Most significant non-zero 16-bit group is printed unpadded, the rest
        # are zero-padded to four hex digits.
        groups = []
        while value:
            groups.append(value & 0xFFFF)
            value >>= 16
        out = [f"{groups[-1]:x}"] + [f"{g:04x}" for g in reversed(groups[:-1])]
        return "_nameless." + ".".join(out)


class ValuePrototype:
    """One field definition inside a structure block."""

    __slots__ = ("type_id", "name", "enum_values")

    def __init__(self, type_id, name, enum_values=None):
        self.type_id = type_id
        self.name = name
        self.enum_values = enum_values

    def __repr__(self):
        return f"ValuePrototype(0x{self.type_id:02x}, {self.name!r})"


class Prototype:
    """A structure block: a named struct definition with an ID."""

    __slots__ = ("id", "name", "fields")

    def __init__(self, id, name, fields):
        self.id = id
        self.name = name
        self.fields = fields

    def field_index(self, name):
        for i, f in enumerate(self.fields):
            if f.name == name:
                return i
        return None

    def __repr__(self):
        return f"Prototype({self.id}, {self.name!r}, {len(self.fields)} fields)"


class DataBlock:
    """One instance of a `Prototype`."""

    __slots__ = ("prototype_id", "id", "values")

    def __init__(self, prototype_id, id, values):
        self.prototype_id = prototype_id
        self.id = id
        self.values = values

    def __repr__(self):
        return f"DataBlock(proto={self.prototype_id}, id={self.id})"


class BsiiFile:
    """A parsed binary SII file."""

    __slots__ = ("version", "prototypes", "blocks")

    def __init__(self, version, prototypes, blocks):
        self.version = version
        self.prototypes = prototypes
        self.blocks = blocks

    def prototype_of(self, block):
        return self.prototypes[block.prototype_id]

    def fields(self, block):
        """Yield `(ValuePrototype, value)` pairs for one data block."""
        return zip(self.prototypes[block.prototype_id].fields, block.values)

    def blocks_named(self, name):
        """Yield the data blocks whose structure is called `name`."""
        ids = {p.id for p in self.prototypes.values() if p.name == name}
        return (b for b in self.blocks if b.prototype_id in ids)

    def to_text(self):
        """Serialise back to textual `SiiNunit` bytes."""
        return _write(self)

    def __repr__(self):
        return (f"BsiiFile(v{self.version}, {len(self.prototypes)} prototypes, "
                f"{len(self.blocks)} blocks)")


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

class _Reader:
    """A little-endian cursor over the file with bounds-checked primitives."""

    __slots__ = ("data", "off", "end")

    def __init__(self, data):
        self.data = data
        self.off = 0
        self.end = len(data)

    def _need(self, n):
        if self.off + n > self.end:
            raise BsiiError(f"truncated at offset {self.off} "
                            f"(want {n} bytes, {self.end - self.off} left)")

    def u8(self):
        self._need(1)
        v = self.data[self.off]
        self.off += 1
        return v

    def _scalar(self, s):
        self._need(s.size)
        v = s.unpack_from(self.data, self.off)[0]
        self.off += s.size
        return v

    def u16(self):
        return self._scalar(_U16)

    def u32(self):
        return self._scalar(_U32)

    def i32(self):
        return self._scalar(_I32)

    def u64(self):
        return self._scalar(_U64)

    def i64(self):
        return self._scalar(_I64)

    def f32(self):
        return self._scalar(_F32)

    def floats(self, n):
        """Read `n` floats as a tuple."""
        self._need(4 * n)
        v = struct.unpack_from(f"<{n}f", self.data, self.off)
        self.off += 4 * n
        return v

    def raw(self, n):
        self._need(n)
        v = self.data[self.off:self.off + n]
        self.off += n
        return v

    def string(self):
        """u32 length + that many raw bytes (nominally UTF-8, not terminated)."""
        n = self.u32()
        if n > self.end - self.off:
            raise BsiiError(f"string length {n} exceeds remaining "
                            f"{self.end - self.off} bytes at {self.off - 4}")
        return self.raw(n)

    def name(self):
        """A string used as an identifier -- decoded leniently."""
        return self.string().decode("utf-8", "replace")

    def encoded(self):
        """A base-38 packed identifier stored in 63 bits of a u64."""
        value = self.u64() & ~(1 << 63)
        chars = []
        while value:
            value, index = divmod(value, 38)
            if not 1 <= index <= 37:
                raise BsiiError(f"bad encoded-string char index {index}")
            chars.append(CHAR_TABLE[index - 1])
        return "".join(chars)

    def id(self):
        n = self.u8()
        if n == 0xFF:
            return Id(nameless=self.u64())
        return Id(parts=[self.encoded() for _ in range(n)])

    def count(self):
        """An array length, sanity-checked against the bytes that remain."""
        n = self.u32()
        if n > self.end - self.off:
            raise BsiiError(f"array length {n} exceeds remaining "
                            f"{self.end - self.off} bytes at {self.off - 4}")
        return n


def _f32(value):
    """Round a Python float to 32-bit precision, the way storing it back into
    a `Single` does in the reference implementation."""
    return _F32.unpack(_F32.pack(value))[0]


def _placement(r, version):
    """Type 0x19: 7 floats (v1) or 8 with two biases packed into the 4th (v2+).

    Returned as `(x, y, z, w, a, b, c)` -- position then rotation, with the
    hidden bias component folded into x and z and dropped.
    """
    if version == 1:
        v = r.floats(7)
        return v
    v = r.floats(8)
    coef = int(v[3]) if math.isfinite(v[3]) else 0
    # The reference stores the biased components back into a Single, so the
    # addition rounds to 32 bits.  Leaving the sum at Python's double
    # precision changes what the text writer prints for most large values.
    x = _f32(v[0] + (((coef & 0xFFF) - 2048) << 9))
    z = _f32(v[2] + ((((coef >> 12) & 0xFFF) - 2048) << 9))
    return (x, v[1], z, v[4], v[5], v[6], v[7])


def _read_value(r, type_id, version):
    """Read one field value.  Arrays are a u32 count followed by elements."""
    elem = ARRAY_OF.get(type_id)
    if elem is not None:
        n = r.count()
        # Fixed-width numeric arrays are worth unpacking in one call.
        if elem == T_FLOAT:
            return list(r.floats(n))
        if elem == T_INT32:
            r._need(4 * n)
            v = list(struct.unpack_from(f"<{n}i", r.data, r.off)); r.off += 4 * n
            return v
        if elem == T_UINT32:
            r._need(4 * n)
            v = list(struct.unpack_from(f"<{n}I", r.data, r.off)); r.off += 4 * n
            return v
        if elem == T_UINT16:
            r._need(2 * n)
            v = list(struct.unpack_from(f"<{n}H", r.data, r.off)); r.off += 2 * n
            return v
        if elem == T_INT64:
            r._need(8 * n)
            v = list(struct.unpack_from(f"<{n}q", r.data, r.off)); r.off += 8 * n
            return v
        if elem == T_UINT64:
            r._need(8 * n)
            v = list(struct.unpack_from(f"<{n}Q", r.data, r.off)); r.off += 8 * n
            return v
        if elem == T_BOOL:
            return [b != 0 for b in r.raw(n)]
        return [_read_value(r, elem, version) for _ in range(n)]

    if type_id == T_STRING:
        return r.string()
    if type_id == T_ENCODED:
        return r.encoded()
    if type_id == T_FLOAT:
        return r.f32()
    if type_id == T_VEC2F:
        return r.floats(2)
    if type_id == T_VEC3F:
        return r.floats(3)
    if type_id == T_VEC4F:
        return r.floats(4)
    if type_id == T_PLACEMENT:
        return _placement(r, version)
    if type_id == T_VEC3I:
        r._need(12)
        v = struct.unpack_from("<3i", r.data, r.off); r.off += 12
        return v
    if type_id == T_INT32:
        return r.i32()
    if type_id in (T_UINT32, T_UINT32_ALT, T_ORDINAL):
        return r.u32()
    if type_id == T_UINT16:
        return r.u16()
    if type_id == T_INT64:
        return r.i64()
    if type_id == T_UINT64:
        return r.u64()
    if type_id == T_BOOL:
        return r.u8() != 0
    if type_id in (T_ID, T_ID_ALT, T_ID_ALT2):
        return r.id()
    raise BsiiError(f"unsupported value type 0x{type_id:08x} at offset {r.off}")


def _read_prototype(r):
    """A structure block, positioned at its (already-peeked) block type."""
    if r.u32() != 0:
        raise BsiiError("not a structure block")
    if r.u8() != 1:
        raise BsiiError("structure block marked invalid")
    struct_id = r.u32()
    if struct_id == 0:
        raise BsiiError("structure ID 0 is reserved")
    name = r.name()
    fields = []
    while True:
        type_id = r.u32()
        if type_id == 0:
            break
        field_name = r.name()
        enum_values = None
        if type_id == T_ORDINAL:
            enum_values = {}
            for _ in range(r.count()):
                ordinal = r.u32()
                enum_values[ordinal] = r.string()
        fields.append(ValuePrototype(type_id, field_name, enum_values))
    return Prototype(struct_id, name, fields)


def is_bsii(data):
    return len(data) >= 8 and data[:4] == MAGIC


def parse(data):
    """Parse binary SII `data` into a `BsiiFile`.  Raises `BsiiError`."""
    if len(data) < 8:
        raise BsiiError("too short to be a BSII file")
    if data[:4] != MAGIC:
        raise BsiiError(f"bad signature {bytes(data[:4])!r}, expected {MAGIC!r}")
    version = _U32.unpack_from(data, 4)[0]
    if version not in SUPPORTED_VERSIONS:
        raise BsiiError(f"unsupported BSII format version {version} "
                        f"(supported: {', '.join(map(str, SUPPORTED_VERSIONS))})")

    r = _Reader(data)
    r.off = 8
    prototypes = {}
    blocks = []
    while True:
        if r.off + 4 > r.end:
            raise BsiiError("file ends without a terminating structure block")
        block_type = _U32.unpack_from(data, r.off)[0]
        if block_type == 0:
            if r.off + 5 > r.end:
                raise BsiiError("truncated structure block")
            if data[r.off + 4] == 0:        # validity 0 -> end of stream
                r.off += 5
                return BsiiFile(version, prototypes, blocks)
            proto = _read_prototype(r)
            if proto.id in prototypes:
                raise BsiiError(f"duplicate structure ID {proto.id}")
            prototypes[proto.id] = proto
        else:
            proto = prototypes.get(block_type)
            if proto is None:
                raise BsiiError(f"data block references undefined structure ID "
                                f"{block_type} at offset {r.off}")
            r.off += 4
            block_id = r.id()
            values = [_read_value(r, f.type_id, version) for f in proto.fields]
            blocks.append(DataBlock(block_type, block_id, values))


# --------------------------------------------------------------------------
# Textual output
# --------------------------------------------------------------------------

_BARE = frozenset(b"0123456789abcdefghijklmnopqrstuvwxyz"
                  b"ABCDEFGHIJKLMNOPQRSTUVWXYZ_")


def _fmt_float(v):
    """Integral values below 1e7 print as integers; everything else as the
    raw 32-bit pattern prefixed with `&` (the reference decoder's convention)."""
    if math.isfinite(v) and float(v).is_integer() and v < 1e7:
        return "%.0f" % v
    return "&" + "%08x" % _U32.unpack(_F32.pack(v))[0]


def _fmt_string(b):
    if not b:
        return '""'
    if all(c in _BARE for c in b):
        return b.decode("ascii")
    return '"' + "".join(chr(c) if 32 <= c <= 127 else "\\x%02x" % c
                         for c in b) + '"'


def _fmt_encoded(s):
    return s if s else '""'


def _fmt_nil(limit):
    """u16/u32/u64 use their maximum value as `nil`."""
    def fmt(v):
        return "nil" if v == limit else str(v)
    return fmt


def _fmt_vec(sep=", ", fmt=_fmt_float):
    def f(v):
        return "(" + sep.join(fmt(x) for x in v) + ")"
    return f


def _fmt_vec4f(v):
    # The reference separates the first component with a semicolon here.
    return (f"({_fmt_float(v[0])}; {_fmt_float(v[1])}, "
            f"{_fmt_float(v[2])}, {_fmt_float(v[3])})")


def _fmt_placement(v):
    return (f"({_fmt_float(v[0])}, {_fmt_float(v[1])}, {_fmt_float(v[2])}) "
            f"({_fmt_float(v[3])}; {_fmt_float(v[4])}, "
            f"{_fmt_float(v[5])}, {_fmt_float(v[6])})")


#: element type -> formatter for a single value of that type.
_FMT = {
    T_STRING: _fmt_string,
    T_ENCODED: _fmt_encoded,
    T_FLOAT: _fmt_float,
    T_VEC2F: _fmt_vec(),
    T_VEC3F: _fmt_vec(),
    T_VEC3I: _fmt_vec(fmt=str),
    T_VEC4F: _fmt_vec4f,
    T_PLACEMENT: _fmt_placement,
    T_INT32: str,
    T_INT64: str,
    T_UINT16: _fmt_nil(0xFFFF),
    T_UINT32: _fmt_nil(0xFFFFFFFF),
    T_UINT32_ALT: _fmt_nil(0xFFFFFFFF),
    T_UINT64: _fmt_nil(0xFFFFFFFFFFFFFFFF),
    T_BOOL: lambda v: "true" if v else "false",
    T_ID: str,
    T_ID_ALT: str,
    T_ID_ALT2: str,
}


def _fmt_value(field, value):
    """Format one scalar value according to its field definition."""
    if field.type_id == T_ORDINAL:
        text = (field.enum_values or {}).get(value)
        # An ordinal with no matching string is not something the reference
        # handles; emit the raw number rather than losing the value.
        return _fmt_string(text) if text is not None else str(value)
    fmt = _FMT.get(field.type_id)
    if fmt is None:
        raise BsiiError(f"no text format for value type 0x{field.type_id:02x} "
                        f"(field {field.name!r})")
    return fmt(value)


def _write(bsii):
    out = ["SiiNunit\n{\n"]
    append = out.append
    for block in bsii.blocks:
        proto = bsii.prototypes[block.prototype_id]
        if len(proto.fields) != len(block.values):
            raise BsiiError(f"block of {proto.name!r} has {len(block.values)} "
                            f"values but the structure defines "
                            f"{len(proto.fields)}")
        append(f"{proto.name} : {block.id} {{\n")
        for field, value in zip(proto.fields, block.values):
            elem = ARRAY_OF.get(field.type_id)
            if elem is None:
                append(f"  {field.name}: {_fmt_value(field, value)}\n")
                continue
            append(f"  {field.name}: {len(value)}\n")
            fmt = _FMT[elem]
            for i, item in enumerate(value):
                append(f"  {field.name}[{i}]: {fmt(item)}\n")
        append("}\n")
    append("}\n")
    return "".join(out).encode("utf-8", "surrogateescape")


def to_text(data):
    """Convenience: binary SII bytes -> textual `SiiNunit` bytes."""
    return parse(data).to_text()
