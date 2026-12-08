#!/bin/sh
set -eu
# Usage: linux-libarchive.sh PREFIX
# Builds the pinned libarchive with only gzip support, so the released manager
# does not need the host's libarchive. PREFIX/lib satisfies -larchive.
prefix=$1
version=3.8.11
sha256=a3dc0872b1b39da34dc18ef1b944f0f11ffd37425d70ae04be679279f1cf43d2
mkdir -p "$prefix/lib"
cd "$prefix"
archive=libarchive-$version.tar.xz
curl --fail --silent --show-error --location --retry 4 --retry-all-errors \
  "https://github.com/libarchive/libarchive/releases/download/v$version/$archive" -o "$archive"
echo "$sha256  $archive" | sha256sum --check
tar -xJf "$archive"
set -- -DBUILD_SHARED_LIBS=OFF -DENABLE_WERROR=OFF -DENABLE_ZLIB=ON
for feature in MBEDTLS NETTLE OPENSSL LIBB2 LZ4 LZO LZMA ZSTD BZip2 LIBXML2 EXPAT \
  PCREPOSIX PCRE2POSIX LIBGCC TAR CPIO CAT UNZIP XATTR ACL ICONV TEST INSTALL; do
  set -- "$@" "-DENABLE_$feature=OFF"
done
cmake -S "libarchive-$version" -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_POSITION_INDEPENDENT_CODE=ON "$@"
cmake --build build --target archive_static
cp "libarchive-$version/COPYING" COPYING
zlib=$(cc -print-file-name=libz.a)
test -f "$zlib"
# A linker script: -larchive then brings static zlib along with it.
echo "GROUP ( $prefix/build/libarchive/libarchive.a $zlib )" > lib/libarchive.a
