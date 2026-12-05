#!/usr/bin/env bash
# Build the four RPC worker binaries of the patched DistAI app, the way the release's were built.
#
#   build-workers.sh DISTAI_TREE LLAMA_CPP_REPO [BUILD_ROOT]
#
#   DISTAI_TREE     DistAI at commit b1c1710 with distai-cluster.patch applied
#   LLAMA_CPP_REPO  a clone of https://github.com/ggml-org/llama.cpp; it is cloned again, never changed
#   BUILD_ROOT      scratch folder, default ./worker-build
#
# Needs git, cmake, ninja and the Android NDK (ANDROID_NDK, or the newest one under ANDROID_HOME/ndk).
# We used NDK 28.2.13676358 on Windows in Git Bash. The result replaces
# app/src/main/jniLibs/arm64-v8a/librpcserver_{v8,v82,v86}.so and adds armeabi-v7a/librpcserver_v7.so.
# Upstream's libllamaserver_*.so are left alone.
set -euo pipefail

[ $# -ge 2 ] || { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
DISTAI="$(cd "$1" && pwd)"
LLAMA="$(cd "$2" && pwd)"
mkdir -p "${3:-worker-build}"
X="$(cd "${3:-worker-build}" && pwd)"
XP="$(cd "$X" && pwd -P)"
COMMIT=69f201a2051ea9b9e9b50c3cc56afd9e2ae64414
[ -f "$DISTAI/native/patches/rpc-worker-observe.patch" ] || { echo "apply distai-cluster.patch to $DISTAI first"; exit 2; }

SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
for d in "$HOME/Android/Sdk" "$HOME/Library/Android/sdk"; do
  if [ -z "$SDK" ] && [ -d "$d" ]; then SDK="$d"; fi
done
NDK="${ANDROID_NDK:-$( (ls -d "$SDK"/ndk/* 2>/dev/null || true) | sort -V | tail -1)}"
if [ -z "$NDK" ] || [ ! -d "$NDK" ]; then echo "no Android NDK found: set ANDROID_NDK or ANDROID_HOME"; exit 2; fi
PRE="$(ls -d "$NDK"/toolchains/llvm/prebuilt/* | head -1)"
# cmake on Windows wants C:/... paths
native() { if command -v cygpath >/dev/null; then cygpath -m "$1"; else echo "$1"; fi; }

# The compiler writes the path of each source file into the binary (__FILE__ in assertions). Map the
# build folder to a fixed name, so that your folder names do not end up in the files.
NEUTRAL="/build/smartphone-llm-cluster/v0.1.0/distai-b1c1710-llama-69f201a"
MAP="-ffile-prefix-map=$(native "$X")=$NEUTRAL"
if command -v cygpath >/dev/null; then MAP="$MAP -ffile-prefix-map=$(cygpath -w "$X")=$NEUTRAL"; fi
if [ "$XP" != "$X" ]; then MAP="$MAP -ffile-prefix-map=$(native "$XP")=$NEUTRAL"; fi   # the folder behind a symbolic link

clone() {  # clone DEST: llama.cpp at the commit DistAI b1c1710 names, line endings untouched
  if [ -d "$1" ]; then
    if [ "$(git -C "$1" rev-parse HEAD 2>/dev/null || true)" != "$COMMIT" ]; then
      echo "$1 exists and is not llama.cpp at $COMMIT: remove it and run again"; exit 2
    fi
  else
    git -c core.autocrlf=false clone --quiet --no-hardlinks --no-checkout "$LLAMA" "$1"
    git -C "$1" -c core.autocrlf=false -c advice.detachedHead=false checkout --quiet "$COMMIT"
  fi
  git -C "$1" config core.autocrlf false
}
apply() {  # apply SOURCE PATCH...
  local src="$1"; shift
  for p in "$@"; do
    if git -C "$src" apply --reverse --check "$p" 2>/dev/null; then echo "already applied: $(basename "$p")"
    else git -C "$src" apply "$p"; echo "applied: $(basename "$p")"; fi
  done
}
COMMON=(-G Ninja -DCMAKE_TOOLCHAIN_FILE="$(native "$NDK")/build/cmake/android.toolchain.cmake" -DANDROID_PLATFORM=android-24
  -DANDROID_STL=c++_static -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DGGML_RPC=ON -DGGML_OPENMP=OFF -DGGML_NATIVE=OFF
  -DGGML_CCACHE=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_UI=OFF
  -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_SUBPROCESS=OFF "-DCMAKE_C_FLAGS=$MAP" "-DCMAKE_CXX_FLAGS=$MAP")
build() {  # build SOURCE BUILD_DIR OUT_FILE CMAKE_ARG...
  local src="$1" dir="$2" out="$3"; shift 3
  cmake -S "$(native "$src")" -B "$(native "$dir")" "${COMMON[@]}" "$@" > "$dir.cmake.log" 2>&1 || { tail -40 "$dir.cmake.log"; exit 1; }
  cmake --build "$(native "$dir")" --target ggml-rpc-server > "$dir.build.log" 2>&1 || { grep -m20 -B2 -A8 "error" "$dir.build.log"; exit 1; }
  mkdir -p "$(dirname "$out")"
  "$PRE/bin/llvm-strip" -o "$out" "$dir/bin/ggml-rpc-server"
}

# 64-bit: llama.cpp with DistAI's three patches, one binary per ARM level
SRC64="$X/rpc-observer-root/source"
clone "$SRC64"
apply "$SRC64" "$DISTAI/native/patches/rpc-repack.patch" "$DISTAI/native/patches/rpc-threadpool.patch" "$DISTAI/native/patches/rpc-worker-observe.patch"
for v in v8 v82 v86; do
  case "$v" in v8) arch="armv8-a" ;; v82) arch="armv8.2-a+dotprod+fp16" ;; v86) arch="armv8.6-a+dotprod+fp16+i8mm" ;; esac
  echo "=== $v ($arch) ==="
  build "$SRC64" "$X/rpc-observer-$v" "$DISTAI/app/src/main/jniLibs/arm64-v8a/librpcserver_$v.so" \
    -DANDROID_ABI=arm64-v8a -DGGML_LLAMAFILE=ON -DGGML_CPU_ARM_ARCH="$arch"
done

# 32-bit: the same three patches, then the two in armv7/
SRC32="$X/rpc-observer-armv7/source"
clone "$SRC32"
apply "$SRC32" "$DISTAI/native/patches/rpc-repack.patch" "$DISTAI/native/patches/rpc-threadpool.patch" "$DISTAI/native/patches/rpc-worker-observe.patch" \
  "$HERE/armv7/rpc-32bit-wire-length.patch" "$HERE/armv7/rpc-32bit-bounds.patch"
echo "=== v7 ==="
build "$SRC32" "$X/rpc-observer-armv7/build" "$DISTAI/app/src/main/jniLibs/armeabi-v7a/librpcserver_v7.so" \
  -DANDROID_ABI=armeabi-v7a -DGGML_LLAMAFILE=OFF

cd "$DISTAI/app/src/main/jniLibs"
if command -v sha256sum >/dev/null; then sha256sum arm64-v8a/librpcserver_*.so armeabi-v7a/librpcserver_v7.so
else shasum -a 256 arm64-v8a/librpcserver_*.so armeabi-v7a/librpcserver_v7.so; fi
