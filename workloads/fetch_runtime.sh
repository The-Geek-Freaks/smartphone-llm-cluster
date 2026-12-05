#!/bin/sh
# Builds workloads/runtime/<arch>/ : the few programs a phone needs to run Linux roots
# and services as the adb shell user. Sources are two official package archives:
#   proot, libtalloc, libandroid-shmem   packages.termux.dev (Termux main repository)
#   busybox, statically linked           dl-cdn.alpinelinux.org (Alpine 3.20, main)
# Every download is checked against the SHA-256 written here. Alpine removes a package
# file when a newer revision appears; then this script stops with a download error and the
# version and checksum below need to be raised by hand. The runtime that is already in
# place keeps working.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
OUT="$HERE/runtime"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
TERMUX=https://packages.termux.dev/apt/termux-main/pool/main
ALPINE=https://dl-cdn.alpinelinux.org/alpine/v3.20/main
VERSION="proot-5.1.107.104 talloc-2.5.0 shmem-0.7 busybox-1.36.1-r31"

get() {
    curl -fsS --max-time 120 -o "$3" "$1"
    echo "$2  $3" | sha256sum -c - > /dev/null || { echo "checksum mismatch: $1"; exit 1; }
}

build() {
    arch=$1; alpine=$2
    d="$TMP/$arch"
    mkdir -p "$d/x" "$d/bb"
    get "$TERMUX/p/proot/proot_5.1.107.104_$arch.deb" "$3" "$d/proot.deb"
    get "$TERMUX/libt/libtalloc/libtalloc_2.5.0_$arch.deb" "$4" "$d/talloc.deb"
    get "$TERMUX/liba/libandroid-shmem/libandroid-shmem_0.7_$arch.deb" "$5" "$d/shmem.deb"
    get "$ALPINE/$alpine/busybox-static-1.36.1-r31.apk" "$6" "$d/busybox.apk"
    for p in proot talloc shmem; do dpkg-deb -x "$d/$p.deb" "$d/x"; done
    tar -xzf "$d/busybox.apk" -C "$d/bb" 2> /dev/null
    u="$d/x/data/data/com.termux/files/usr"
    rm -rf "$OUT/$arch"
    mkdir -p "$OUT/$arch"
    cp "$u/bin/proot" "$OUT/$arch/proot"
    cp "$u/libexec/proot/loader" "$OUT/$arch/loader"
    if [ -f "$u/libexec/proot/loader32" ]; then cp "$u/libexec/proot/loader32" "$OUT/$arch/loader32"; fi
    cp "$u/lib/libtalloc.so.2.5.0" "$OUT/$arch/libtalloc.so.2"
    cp "$u/lib/libandroid-shmem.so" "$OUT/$arch/libandroid-shmem.so"
    cp "$d/bb/bin/busybox.static" "$OUT/$arch/busybox"
}

build aarch64 aarch64 \
    deecd14c8f2e05f2235d9edddc211ba288033091e10dbc06c0619a5af6f064db \
    556591f43bb773ad8777e1a29522640866a55f95dab71914418b94a8c58ad5a7 \
    0da3a24d558b93c92bcf8d611e0826a99ff96e396b148e6cdf33b47c47c57ff6 \
    1d8e7a7fc2ed69bdb8eb7be9d962489c21a0f75b72d8a325437c8a09d4cfac70
build arm armv7 \
    d5117623f77031659bc5c9c356a54a7e2fe14759428348b01655845bf7c44f5c \
    98ace4f1fcbb04b75e859a12b689a9ae4ac91ff8fd34ab221e5359c95ba47f52 \
    5832fd11dca9be2a288dd8fbc2b2799b289c812c7a8764f1f8234c425aa64ce5 \
    be29041c1584a296c8fa3bbc4488c233ad23936dcbd45abceb90c09e0aa9aadb
echo "$VERSION" > "$OUT/VERSION"
( cd "$OUT" && sha256sum */* | cut -c1-16,65- )
echo "runtime: $VERSION"
