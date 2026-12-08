# Third-party software

Released managers include toml++ 3.4.0 (MIT) through the locked GTI `toml`
package. Linux releases also statically link libarchive 3.8.11 (BSD and
permissive component licenses), built from a checksum-pinned source archive, and
Ubuntu's zlib (zlib license); they load the host's OpenSSL, libcurl and C++
runtime. macOS releases use Apple's system libarchive, libcurl, CommonCrypto and
C++ runtime.

The unreleased C++ bootstrap additionally builds against nlohmann/json 3.12.0
(MIT) and curl 8.23.0 (curl license).

Each release includes combined upstream license texts in `LICENSES.txt` inside
the archive and in a separate platform `.licenses.txt` download.
Source: https://github.com/nlohmann/json, https://github.com/marzer/tomlplusplus,
https://github.com/libarchive/libarchive,
https://curl.se, https://openssl.org, https://zlib.net,
https://musl.libc.org, https://gcc.gnu.org.
