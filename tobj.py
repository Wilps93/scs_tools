"""
tobj / texture reconstruction for HashFS v2.

In HashFS v2 a texture is stored as a single "tobj" entry: the `kind==1` metadata
part describes the image, and the data part holds the texel data in **D3D12
upload layout** (GPU-ready), GDeflate-compressed.

Image metadata part (`kind==1`, 8 bytes), reverse-engineered and verified
byte-exact against 81k textures in this installation:

    u16  width  - 1
    u16  height - 1
    u8   byte4 : low nibble = mipCount-1, high nibble = flags
    u8   byte5 : pixel-format selector (see FORMATS / detection below)
    u8   byte6 : 0x80 for 2D, 0x81 for cubemaps
    u8   byte7 : 0x09 (constant)

Texel layout (D3D12 `GetCopyableFootprints`), verified exactly:
  * row pitch = align(tight_row, 256)
  * subresource size = pitch*(rows-1) + tight_row
  * every subresource is aligned to 512 bytes **except the very last one**
  * cubemaps store 6 faces, each a full mip chain, in +X,-X,+Y,-Y,+Z,-Z order

To make a standard .dds we UN-pad this layout back to tight rows/mips and write a
DDS header (DDS_HEADER + DDS_HEADER_DXT10). The pixel **format tag** is chosen
from the detected block size; the exact DXGI sub-variant among equal block sizes
(BC3/BC5/BC6H/BC7, or BC1/BC4) is SCS-internal and not fully decodable from the
metadata, so a sensible default is used (documented in FORMATS). Geometry and
texel bytes are exact regardless.
"""

import struct

def _align(x, a):
    return (x + a - 1) // a * a


# candidate (block, bytes_per_block_or_pixel) probed during format detection
_CANDIDATES = [
    (1, 1), (1, 2), (1, 4), (1, 8), (1, 16),   # uncompressed R8/RG8/RGBA8/RGBA16/RGBA32
    (4, 8), (4, 16),                            # BC1/BC4 (8) ; BC2/3/5/6H/7 (16)
]

# DXGI_FORMAT constants
BC1_UNORM = 71; BC3_UNORM = 77; BC4_UNORM = 80; BC5_UNORM = 83
BC6H_UF16 = 95; BC7_UNORM = 98
R8_UNORM = 61; R8G8_UNORM = 49; R8G8B8A8_UNORM = 28
R16G16B16A16_UNORM = 11; R32G32B32A32_FLOAT = 2

# Fallback DXGI per detected block class (used when the exact code is unknown).
_DXGI = {
    (1, 1): R8_UNORM, (1, 2): R8G8_UNORM, (1, 4): R8G8B8A8_UNORM,
    (1, 8): R16G16B16A16_UNORM, (1, 16): R32G32B32A32_FLOAT,
    (4, 8): BC1_UNORM, (4, 16): BC7_UNORM,
}

# Exact SCS pixel-format enum, keyed by (byte4-high-nibble, byte5).  Recovered by
# footprint block-size + a decisive decode test: (3,5) decodes cleanly only as
# BC5 (meanRGB (127,127,0) normal map); (0,5) carries single-channel _mask/_ao
# data = BC4; (14,4)/(13,4) carry _c colour = BC7; (8,4)/(7,4) diffuse = BC1.
_FORMAT_CODE = {
    (0x0, 5): BC4_UNORM,        # single-channel masks / AO (8-byte block)
    (0x7, 4): BC1_UNORM,        # diffuse, no alpha (8-byte)
    (0x8, 4): BC1_UNORM,        # diffuse, no alpha (8-byte)
    (0x3, 5): BC5_UNORM,        # tangent-space normal maps (16-byte)
    (0xD, 4): BC7_UNORM,        # colour / masks (16-byte)
    (0xE, 4): BC7_UNORM,        # colour with alpha (16-byte)
    (0xB, 5): R8G8B8A8_UNORM,   # uncompressed UI / data
    (0xD, 5): R8G8B8A8_UNORM,
    (0x8, 5): R8G8B8A8_UNORM,
    (0x7, 5): R8G8B8A8_UNORM,
    (0xD, 3): R8_UNORM,         # single-channel uncompressed
}

# expected (block, bpp) for each DXGI, to validate a code against the footprint
_DXGI_BLOCK = {
    BC1_UNORM: (4, 8), BC4_UNORM: (4, 8),
    BC3_UNORM: (4, 16), BC5_UNORM: (4, 16), BC6H_UF16: (4, 16), BC7_UNORM: (4, 16),
    R8_UNORM: (1, 1), R8G8_UNORM: (1, 2), R8G8B8A8_UNORM: (1, 4),
    R16G16B16A16_UNORM: (1, 8), R32G32B32A32_FLOAT: (1, 16),
}


class ImageMeta:
    __slots__ = ("width", "height", "mips", "is_cube", "faces",
                 "byte5", "flags", "code", "block", "bpp", "dxgi")

    def __repr__(self):
        return (f"ImageMeta({self.width}x{self.height} mips={self.mips} "
                f"faces={self.faces} block={self.block} bpp={self.bpp} "
                f"dxgi={self.dxgi})")


def parse_image_meta(img):
    """Parse the 8-byte kind==1 image part. Format fields (block/bpp/dxgi) are
    filled later by detect_format()."""
    if len(img) < 8:
        return None
    m = ImageMeta()
    m.width = struct.unpack_from("<H", img, 0)[0] + 1
    m.height = struct.unpack_from("<H", img, 2)[0] + 1
    m.mips = (img[4] & 0x0F) + 1
    m.flags = img[4] >> 4
    m.byte5 = img[5]
    m.code = (m.flags, m.byte5)
    m.is_cube = bool(img[6] & 0x01)
    m.faces = 6 if m.is_cube else 1
    m.block = m.bpp = m.dxgi = None
    return m


def _subres_size(mw, mh, block, bpp):
    if block == 1:
        trow = mw * bpp
        rows = mh
    else:
        trow = ((mw + 3) // 4) * bpp
        rows = (mh + 3) // 4
    pitch = _align(trow, 256)
    return pitch, trow, rows, pitch * (rows - 1) + trow


def footprint(w, h, mips, faces, block, bpp):
    """Total D3D12 upload-layout size for the whole resource."""
    subs = []
    for _ in range(faces):
        for i in range(mips):
            mw = max(1, w >> i); mh = max(1, h >> i)
            subs.append(_subres_size(mw, mh, block, bpp)[3])
    total = 0
    for k, s in enumerate(subs):
        total += s if k == len(subs) - 1 else _align(s, 512)
    return total


def detect_format(meta, usize):
    """Find (block, bpp) whose D3D12 footprint equals the payload size, then pick
    the exact DXGI format from the SCS code (validated against the block size).
    Returns True on success, filling meta.block/bpp/dxgi."""
    for block, bpp in _CANDIDATES:
        if footprint(meta.width, meta.height, meta.mips, meta.faces,
                     block, bpp) == usize:
            meta.block, meta.bpp = block, bpp
            # Prefer the exact per-code DXGI if it agrees with the block size,
            # otherwise fall back to the block-size default.
            dxgi = _FORMAT_CODE.get(meta.code)
            if dxgi is not None and _DXGI_BLOCK.get(dxgi) == (block, bpp):
                meta.dxgi = dxgi
            else:
                meta.dxgi = _DXGI.get((block, bpp), R8G8B8A8_UNORM)
            return True
    return False


def untile(payload, meta):
    """Un-pad the D3D12 upload layout into tightly packed faces/mips
    (the layout a standard .dds expects)."""
    w, h, mips, faces = meta.width, meta.height, meta.mips, meta.faces
    block, bpp = meta.block, meta.bpp
    # count subresources to know which is the global last (not 512-aligned)
    nsub = faces * mips
    out = bytearray()
    off = 0
    k = 0
    for _ in range(faces):
        for i in range(mips):
            mw = max(1, w >> i); mh = max(1, h >> i)
            pitch, trow, rows, subres = _subres_size(mw, mh, block, bpp)
            base = off
            for r in range(rows):
                out += payload[base + r * pitch: base + r * pitch + trow]
            off += subres
            k += 1
            if k != nsub:
                off = _align(off, 512)
    return bytes(out)


# --- DDS writing ---------------------------------------------------------
_DDSD = 0x1 | 0x2 | 0x4 | 0x1000 | 0x20000    # CAPS|HEIGHT|WIDTH|PIXELFORMAT|MIPMAP
_DDSCAPS_TEXTURE = 0x1000
_DDSCAPS_MIPMAP = 0x400000
_DDSCAPS_COMPLEX = 0x8
_DDSCAPS2_CUBEMAP = 0x200
_DDSCAPS2_CUBEMAP_ALLFACES = 0xFC00


def write_dds(meta, tight_data):
    w, h, mips, block, bpp = (meta.width, meta.height, meta.mips,
                              meta.block, meta.bpp)
    if block == 1:
        pitch_or_linear = (w * bpp)
        flags = _DDSD | 0x8            # + PITCH
    else:
        pitch_or_linear = ((w + 3)//4) * ((h + 3)//4) * bpp
        flags = _DDSD | 0x80000        # + LINEARSIZE

    caps = _DDSCAPS_TEXTURE | (_DDSCAPS_MIPMAP | _DDSCAPS_COMPLEX if mips > 1 else 0)
    caps2 = (_DDSCAPS2_CUBEMAP | _DDSCAPS2_CUBEMAP_ALLFACES) if meta.is_cube else 0
    if meta.is_cube:
        caps |= _DDSCAPS_COMPLEX

    # DDS_PIXELFORMAT with DX10 FourCC
    pf = struct.pack("<II4sIIIII", 32, 0x4, b"DX10", 0, 0, 0, 0, 0)
    header = struct.pack("<I I I I I I I 11I",
                         124, flags, h, w, pitch_or_linear, 0, mips,
                         *([0] * 11))
    header += pf
    header += struct.pack("<I I I I I", caps, caps2, 0, 0, 0)
    # DDS_HEADER_DXT10
    RESOURCE_DIMENSION_TEXTURE2D = 3
    misc = 0x4 if meta.is_cube else 0    # TEXTURECUBE
    dxt10 = struct.pack("<IIIII", meta.dxgi, RESOURCE_DIMENSION_TEXTURE2D,
                        misc, meta.faces if not meta.is_cube else 1, 0)
    return b"DDS " + header + dxt10 + tight_data


def tobj_to_dds(payload, img_meta_bytes):
    """Full pipeline: raw decompressed tobj payload + kind==1 bytes -> .dds bytes,
    or None if the layout can't be identified."""
    meta = parse_image_meta(img_meta_bytes)
    if meta is None:
        return None
    if not detect_format(meta, len(payload)):
        return None
    tight = untile(payload, meta)
    return write_dds(meta, tight)


# --- .tobj descriptor reconstruction -------------------------------------
# Binary .tobj header (40 bytes) + one texture entry (8 bytes) + path.
# Layout & enums from ConverterPIX (src/structs/tobj.h).
_TOBJ_MAGIC = 1890650625            # m_version
_TOBJ_TYPE_2D = 2                   # generic
_TOBJ_TYPE_CUBE = 5                 # cubic
_ADDR_REPEAT = 0; _ADDR_CLAMP_TO_EDGE = 2
_FILTER_DEFAULT = 3                 # default_v (engine default)
_MIP_NOMIPS = 2


def write_tobj(meta, dds_path, sampler=None):
    """Build a valid binary .tobj that references `dds_path` (an archive-absolute
    path like "/vehicle/.../foo.dds").  Texture type (2D/cube) and mip policy are
    taken from the image metadata; sampler filtering/addressing default to the
    engine defaults (exact per-texture sampler state is not stored in a form we
    can round-trip, so defaults are used)."""
    ttype = _TOBJ_TYPE_CUBE if meta.is_cube else _TOBJ_TYPE_2D
    mag = min_f = _FILTER_DEFAULT
    mip = _MIP_NOMIPS if meta.mips <= 1 else _FILTER_DEFAULT
    addr = _ADDR_CLAMP_TO_EDGE if meta.is_cube else _ADDR_REPEAT
    compress = 0
    anisotropic = 0
    color_space = 0

    hdr = bytearray(40)
    struct.pack_into("<I", hdr, 0, _TOBJ_MAGIC)
    hdr[24] = ttype
    hdr[26] = mag; hdr[27] = min_f; hdr[28] = mip
    hdr[30] = addr; hdr[31] = addr; hdr[32] = addr
    hdr[33] = compress
    hdr[35] = anisotropic
    hdr[38] = color_space

    path = dds_path.encode("utf-8")
    tex = struct.pack("<II", len(path), 0)
    return bytes(hdr) + tex + path
