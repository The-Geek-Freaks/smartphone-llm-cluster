# The phone app: DistAI with our patch

The phones run [DistAI](https://github.com/alex8819/DistAi), an Android app
by its contributors (MIT) that packages llama.cpp's server and RPC worker.
This folder holds what we changed, as one patch against the upstream
source. No upstream code and no binary is copied here.

| | |
|---|---|
| Upstream | `https://github.com/alex8819/DistAi`, commit `b1c1710` |
| llama.cpp | commit `69f201a`, the reference commit of that DistAI version |
| Patch | [distai-cluster.patch](distai-cluster.patch): 25 files, 976 lines added, 102 removed |
| Unit tests after the patch | 48 run, 1 skipped (was skipped upstream too), 0 failed |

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

## Build

Requirements as upstream: Android SDK, NDK, JDK 17, cmake, Python 3.

    git clone https://github.com/alex8819/DistAi
    cd DistAi
    git checkout b1c1710
    git apply /path/to/smartphone-llm-cluster/distai/distai-cluster.patch

    git clone https://github.com/ggml-org/llama.cpp native/llama.cpp
    git -C native/llama.cpp checkout 69f201a
    ./native/build-android.sh           # applies native/patches/*.patch, builds the arm64 binaries
    ./gradlew :app:testDebugUnitTest :app:assembleDebug

The APK is in `app/build/outputs/apk/debug/`. A debug build is what we run.
It is signed with your own debug key, so it replaces only an app signed
with the same key; uninstall another build of DistAI first.

`git apply` wants the upstream line endings untouched. On Windows clone with
`git -c core.autocrlf=false clone ...`.

### Why the native step is needed

Upstream ships prebuilt worker binaries in `app/src/main/jniLibs`. They do
not contain `rpc-worker-observe.patch`, so without the native build the
controller never sees the proof of work and reports every split as
unconfirmed.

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
hand. It is not what the cluster runs and is not part of this patch. On
one phone we use that build's server binary from the adb shell, see "Shell
runner" in [BUILD-YOUR-OWN](../docs/BUILD-YOUR-OWN.md).
