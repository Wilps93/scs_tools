# Optional native GDeflate accelerator

`scs_tools` decodes GDeflate textures in pure Python by default (~5 MB/s). If a
shared library named `scs_gdeflate` sits next to the Python modules, it is used
automatically for a ~50× speedup (~270 MB/s) with **byte-identical** output. The
pure-Python decoder remains the fallback, so this is entirely optional.

[`scs_gdeflate.c`](scs_gdeflate.c) is a thin wrapper that exposes one function:

```c
long long scs_gdeflate(const uint8_t* in, size_t in_len,
                       uint8_t* out, size_t out_cap);  // -> bytes written, or -1
```

It links against **NVIDIA's libdeflate** (the `gdeflate` branch), which is not
vendored here. Build it like so:

## Build (Windows / MSVC)

```bat
:: 1. get NVIDIA libdeflate (GDeflate branch)
git clone -b gdeflate https://github.com/NVIDIA/libdeflate

:: 2. from a "x64 Native Tools Command Prompt for VS":
cl /nologo /O2 /LD /I libdeflate /I libdeflate\lib ^
   native\scs_gdeflate.c ^
   libdeflate\lib\gdeflate_decompress.c ^
   libdeflate\lib\utils.c ^
   libdeflate\lib\x86\cpu_features.c ^
   /Fe:scs_gdeflate.dll

:: 3. place scs_gdeflate.dll next to gdeflate.py
```

## Build (Linux / macOS)

```sh
git clone -b gdeflate https://github.com/NVIDIA/libdeflate
cc -O2 -shared -fPIC -I libdeflate -I libdeflate/lib \
   native/scs_gdeflate.c \
   libdeflate/lib/gdeflate_decompress.c \
   libdeflate/lib/utils.c \
   libdeflate/lib/x86/cpu_features.c \
   -o libscs_gdeflate.so         # or .dylib on macOS
```

`gdeflate.py` auto-detects `scs_gdeflate.dll` / `libscs_gdeflate.so` /
`libscs_gdeflate.dylib` in its own directory.

NVIDIA libdeflate is licensed Apache-2.0 (GDeflate additions) / MIT (base, ©
Eric Biggers); include its license when redistributing any binary you build.
