# Third-party notices

This repository is MIT-licensed ([LICENSE](LICENSE)). It builds on the work
of others. Nothing of theirs is copied here except where this page says so.

## DistAI

<https://github.com/alex8819/DistAi>, MIT License, Copyright (c) 2026 DistAI
contributors.

`distai/distai-cluster.patch` is a patch against DistAI's source at commit
`b1c1710`. As a patch it quotes lines of the original for context; those
lines remain under DistAI's licence. `phone-agent/` is our own app and
contains no DistAI code.

## llama.cpp

<https://github.com/ggml-org/llama.cpp>, MIT License, Copyright (c) The
ggml authors.

`distai/distai-cluster.patch` adds `native/patches/rpc-worker-observe.patch`,
and `distai/armv7/` holds `rpc-32bit-bounds.patch` and
`rpc-32bit-wire-length.patch`. All three are patches against llama.cpp's
RPC server and quote lines of it for context; those lines remain under
llama.cpp's licence.

## Release downloads

The repository itself holds no binary. The APKs attached to a release do:

- `DistAI-cluster-…-debug.apk` is DistAI (MIT, DistAI contributors) built
  from commit `b1c1710` with `distai/distai-cluster.patch`. It contains
  upstream's prebuilt llama.cpp server binaries and RPC worker binaries we
  built from llama.cpp commit `69f201a` with the patches named above (MIT,
  The ggml authors). The server binaries include libraries that llama.cpp
  carries along: nlohmann/json and cpp-httplib (MIT), stb_image (MIT or
  public domain) and possibly miniaudio (public domain or MIT No
  Attribution). The worker binaries link the LLVM C++ runtime of the Android NDK
  statically (Apache License 2.0 with LLVM exceptions). The app code
  includes the Kotlin standard library, kotlinx.coroutines and AndroidX
  libraries (Apache License 2.0).
- `HerdPhoneAgent-…-debug.apk` is our own app from `phone-agent/` (MIT) with
  the Kotlin standard library (Apache License 2.0).

The licence texts are in `THIRD-PARTY-LICENSES.txt` next to the APKs.

## Manrope

`dashboard/static/manrope.woff2` is the Manrope typeface, Copyright 2018 The
Manrope Project Authors (<https://github.com/googlefonts/manrope>), SIL Open
Font License 1.1. The licence text is in `dashboard/static/OFL-Manrope.txt`.

## proot, talloc, libandroid-shmem, busybox

Nothing of these is in this repository. `workloads/fetch_runtime.sh` downloads them, with
pinned checksums, and the controller puts them on the phones: proot (GPL-2.0-or-later),
talloc (LGPL-3.0-or-later) and libandroid-shmem (BSD-3-Clause) as built by the Termux project
(<https://packages.termux.dev>), and a statically linked busybox (GPL-2.0-only) from Alpine
Linux (<https://alpinelinux.org>). Container images a service names are fetched from their
registry when the service is set up; their licences are their own.

## Gradle wrapper

`phone-agent/gradlew`, `phone-agent/gradlew.bat` and
`phone-agent/gradle/wrapper/` are the Gradle wrapper, Apache License 2.0
(<https://gradle.org>).

## Typefaces loaded at view time

The dashboard page links a Google Fonts stylesheet for Inter, JetBrains Mono
and Space Grotesk (all SIL Open Font License). They are fetched by the
browser when the page is opened and are not part of this repository.

## Dashboard design

`dashboard/design-v3-source/` is the page design as it was made for this
project. It is covered by this repository's licence. `dashboard/build_page.py`
builds the served page from it without changing the delivered file.

## Models

No model file is distributed. The models named in the documentation keep
the licences of their authors; see [models/README.md](models/README.md).

## Names

Android, Pixel, Snapdragon, Galaxy, OnePlus and the other product names in
this repository belong to their owners. This project is not affiliated with
or endorsed by any of them.
