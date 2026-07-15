/* Minimal DLL exposing a whole-tile-stream GDeflate decompressor for scs_tool.
 * scs_gdeflate(in, in_len, out, out_cap) -> bytes written, or -1 on error. */
#include <stdint.h>
#include <stddef.h>
#include "libdeflate.h"

#pragma pack(push,1)
typedef struct { uint8_t id, magic; uint16_t numTiles; uint32_t bits; } TileHdr;
#pragma pack(pop)

#define TILE 65536

__declspec(dllexport)
long long scs_gdeflate(const uint8_t* in, size_t in_len,
                       uint8_t* out, size_t out_cap)
{
    if (!in || in_len < 8) return -1;
    const TileHdr* h = (const TileHdr*)in;
    if (h->id != 4 || h->magic != (uint8_t)(h->id ^ 0xFF)) return -1;
    uint32_t numTiles = h->numTiles;
    uint32_t lastTileSize = (h->bits >> 2) & 0x3FFFF;
    size_t total = (size_t)numTiles * TILE
                 - (lastTileSize ? (TILE - lastTileSize) : 0);
    if (total > out_cap) return -1;

    const uint32_t* tileOffsets = (const uint32_t*)(in + sizeof(TileHdr));
    const uint8_t* inData = (const uint8_t*)(tileOffsets + numTiles);

    struct libdeflate_gdeflate_decompressor* d =
        libdeflate_alloc_gdeflate_decompressor();
    if (!d) return -1;

    for (uint32_t t = 0; t < numTiles; t++) {
        size_t off = t > 0 ? tileOffsets[t] : 0;
        struct libdeflate_gdeflate_in_page page;
        page.data = inData + off;
        page.nbytes = (t < numTiles - 1) ? tileOffsets[t + 1] - off
                                         : tileOffsets[0];
        size_t got = 0;
        size_t avail = (t == numTiles - 1) ? (total - (size_t)t * TILE) : TILE;
        enum libdeflate_result r = libdeflate_gdeflate_decompress(
            d, &page, 1, out + (size_t)t * TILE, avail, &got);
        if (r != LIBDEFLATE_SUCCESS) {
            libdeflate_free_gdeflate_decompressor(d);
            return -1;
        }
    }
    libdeflate_free_gdeflate_decompressor(d);
    return (long long)total;
}
