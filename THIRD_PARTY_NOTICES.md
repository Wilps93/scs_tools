# Third-party notices & attribution

`scs_tools` is an independent, clean-room-ish reimplementation for reading SCS
Software `.scs` archives. The format understanding and some algorithms are
derived from, or ported from, the following projects. Grateful thanks to their
authors.

| Component in this repo | Derived from | Upstream | License |
|------------------------|--------------|----------|---------|
| `gdeflate.py`, `native/scs_gdeflate_dll.c` (GDeflate/DEFLATE64 decoder) | NVIDIA fork of **libdeflate** (`gdeflate` branch) | github.com/NVIDIA/libdeflate | Apache-2.0 (GDeflate additions) / MIT (base libdeflate, © Eric Biggers) |
| GDeflate tile-stream header layout | Microsoft **DirectStorage** (`GDeflate/TileStream.h`) | github.com/microsoft/DirectStorage | Apache-2.0 |
| `cityhash.py` (CityHash64, SCS variant) | Google **CityHash** (as bundled in `String::CityHash` ≤ 0.10) | github.com/google/cityhash | MIT |
| HashFS v1/v2 format & reference reader | **Archive::SCS** by *nautofon* | metacpan.org/dist/Archive-SCS | same terms as Perl 5 (Artistic 1.0 / GPL 1.0+) |
| `.tobj` header/enum layout | **ConverterPIX** by *mwl4* | github.com/mwl4/ConverterPIX | GPL-3.0 (referenced for the struct layout only) |
| `sii3nk.py` (3nK decode algorithm) | **3nK_Transcode** by *TheLazyTomcat* | github.com/TheLazyTomcat/3nK_Transcode | (algorithm reference) |

Notes:
* The pure-Python `gdeflate.py` is a faithful port of NVIDIA's libdeflate
  GDeflate decoder; its output is byte-identical to that reference. Retain the
  upstream copyright/license notices when redistributing.
* The optional native accelerator (`scs_gdeflate.dll`) is **built by the user**
  from NVIDIA libdeflate (see [`native/README.md`](native/README.md)); no
  third-party binary is distributed in this repository.
* SCS Software, Euro Truck Simulator 2 and American Truck Simulator are
  trademarks of SCS Software. This project is not affiliated with or endorsed by
  SCS Software; it is an interoperability tool for reading files you own.
