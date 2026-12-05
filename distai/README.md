# The phone app: DistAI with our patch

The phones run [DistAI](https://github.com/alex8819/DistAi), an Android app
by its contributors (MIT) that packages llama.cpp's server and RPC worker.
This folder holds what we changed, as one patch against the upstream
source. No upstream code and no binary is copied into the repository; a
built APK is attached to the
[release](https://github.com/The-Geek-Freaks/smartphone-llm-cluster/releases/latest).

| | |
|---|---|
| Upstream | `https://github.com/alex8819/DistAi`, commit `b1c1710` |
| llama.cpp | commit `69f201a`, the reference commit of that DistAI version |
| Patch | [distai-cluster.patch](distai-cluster.patch): 25 files, 976 lines added, 102 removed |
| Unit tests after the patch | 48 run, 1 skipped (was skipped upstream too), 0 failed |
| Ready-built | `DistAI-cluster-v0.1.0-debug.apk` in release v0.1.0 |

## What the patch changes

- **Threads follow the cores Android allows** (`CpuAffinity.kt`,
  `CoordinatorCpuTuning.kt`). The app reads `Cpus_allowed_list` and sets
  thread count and CPU mask from the fast cores it may really use. Before,
  a phone that allowed three fast cores got four threads and ran at a tenth
  of its speed. `/status` now reports `allowedCpus` and `cpuMask`.
- **Thread settings from outside.** `/coord/start` and `/replica/start`
  accept `cpu_threads`, `batch_threads` and `poll`, checked against the
  allowed cores; anything invalid is answered with HTTP 400.
- **Ports per phone** (`PortConfig.kt`). An optional `files/ports.json`
  sets the RPC, status, API and benchmark ports. A missing file keeps the
  defaults 50052, 50053, 8080 and 50059; a broken file fails visibly.
- **The worker comes back** (`WorkerBootReceiver.kt`,
  `WorkerRestartPolicy.kt`): after the phone restarts and after Android
  restarts the app's service, if the worker was switched on before. A
  worker that was stopped on purpose stays stopped.
- **Proof of work** (`WorkerBlockEvidence.kt`,
  `native/patches/rpc-worker-observe.patch`). The RPC worker records which
  layer blocks it computed for which run, and `/status` reports it. The
  dashboard shows a worker's share as confirmed only after it has seen
  that, and checks it again around every chat request.
- **Wi-Fi lock** (`WifiLockPolicy.kt`): a high-performance lock on Android
  10 to 13 in addition to the low-latency lock. Its own effect is not
  measured; what we measured is the keepalive from the controller
  ([FINDINGS](../docs/FINDINGS.md)).

## The ready-built APK

`DistAI-cluster-v0.1.0-debug.apk` in the
[v0.1.0 release](https://github.com/The-Geek-Freaks/smartphone-llm-cluster/releases/tag/v0.1.0)
is upstream `b1c1710` with this patch, built exactly as described under
"Build" below. Check the download against `SHA256SUMS` in the release.

- **It is a debug build, signed with our debug key.** Android replaces an
  installed app only by one with the same signature: uninstall any other
  build of DistAI first (`adb uninstall com.distai.app`, this deletes the
  models stored in the app's folder). A debug build can be inspected by
  anyone who has adb access to the phone. That is what we want on a rack
  and not what you want on the phone in your pocket.
- **What is the same as on our rack.** The app code: every `classes*.dex`,
  the manifest and the resources are identical to the build that runs on
  six of our nine phones. The other three still run the build before it,
  which lacks the thread settings from the allowed cores. The server
  binaries (`libllamaserver_*.so`) are upstream's own files, unchanged.
  One HTML asset differs in its line endings only.
- **What was built again for the release.** The four worker binaries
  (`librpcserver_*.so`). The ones on our rack carry the name of the folder
  they were built in, so we built them again with
  [build-workers.sh](build-workers.sh), which maps that folder to a neutral
  name and removes the debug information. As a check we ran the same build
  with the rack's folder name as the mapped name: stripped the same way,
  it gives the rack's four files byte for byte, apart from the linker's
  20-byte build ID. The released files differ from those in the name and,
  because the linker sorts string constants by their content, in where the
  strings sit and in the addresses that point to them. They have not
  themselves run on a phone.
- **Built twice.** Two builds from fresh clones in different folders on
  our build machine gave the same APK bit for bit. With your own debug key
  the signature differs; we have not tried another machine.
- The licences of everything inside the APK are in
  `THIRD-PARTY-LICENSES.txt` in the release.

## Build

Requirements: git, JDK 17, the Android SDK with an NDK, cmake and ninja.
We built with NDK 28.2.13676358 on Windows in Git Bash.

    git clone https://github.com/alex8819/DistAi
    git -C DistAi checkout b1c1710
    git -C DistAi apply /path/to/smartphone-llm-cluster/distai/distai-cluster.patch

    git clone https://github.com/ggml-org/llama.cpp
    /path/to/smartphone-llm-cluster/distai/build-workers.sh DistAi llama.cpp

    cd DistAi
    ./gradlew :app:testDebugUnitTest :app:assembleDebug

The APK is `app/build/outputs/apk/debug/app-debug.apk`. It is signed with
your own debug key, so it replaces only an app signed with that key.

`git apply` prints two warnings about trailing whitespace. They belong to a
patch file inside the patch and are harmless. The patch has Unix line
endings like the upstream files and applies to a Windows checkout with
either `core.autocrlf` setting.

### What build-workers.sh does

It builds llama.cpp's RPC worker (`ggml-rpc-server`) four times from commit
`69f201a`: for three 64-bit ARM levels with DistAI's patches
(`rpc-repack`, `rpc-threadpool`, and our `rpc-worker-observe`), and once
for 32-bit ARM with the two patches in [armv7/](armv7/README.md) on top.
It puts the stripped results into `app/src/main/jniLibs` of the DistAI
tree. Your llama.cpp clone is cloned again and not changed. We ran it on
Windows in Git Bash only; it is written to run on Linux and macOS as well,
and that is untested.

### Why the native step is needed

Upstream ships prebuilt worker binaries in `app/src/main/jniLibs`. They do
not contain `rpc-worker-observe.patch`, so without the native build the
controller never sees the proof of work and reports every split as
unconfirmed. Upstream's server binaries are fine as they are. Upstream's
own `native/build-android.sh` rebuilds servers and workers together; we
have not used it for this commit.

## 32-bit phones

[armv7/](armv7/README.md) has two more llama.cpp patches that let a 32-bit
phone serve as an RPC worker (frame and allocation sizes that do not fit
32 bits are refused instead of wrapping). We run one such phone, a Galaxy
M13, as a worker. It cannot coordinate.

## A newer llama.cpp

We also built the app against llama.cpp master of 4 December 2026 for
model architectures the reference commit does not know. That build speaks
RPC protocol 11 where this one speaks 8, so every 64-bit phone has to
change at once, and two of the three native patches had to be ported by
hand. It is not what the cluster runs and is not part of this patch or of
the release. On one phone we use that build's server binary from the adb
shell, see "Shell runner" in [BUILD-YOUR-OWN](../docs/BUILD-YOUR-OWN.md).
