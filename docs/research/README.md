# Research notes

Reports we had written while we built the rack, in German. They record
what we **read**: papers, source code of other projects, vendor
documentation, each claim with its source and a note on how sure it is.
What we **measured** is in [FINDINGS](../FINDINGS.md) and
[BENCHMARKS](../BENCHMARKS.md), and where the two disagree, the measurement
is right.

The reports were researched and drafted by AI agents. We used them to
decide what to try and trusted only what we then measured. Most have an
audit section that says which questions the report could answer and which
not, and a control question about a feature that does not exist, to see
whether the report invents things.

| Note | Question |
|---|---|
| [tuning](tuning.md) | The first plan: which engine, which experiments in which order, what to record per run |
| [deep-tps-optimization](deep-tps-optimization-20261204.md) | What raises tokens per second on Android phones, sorted by effect and evidence |
| [wifi-powersave-latency](wifi-powersave-latency-20261204.md) | Why idle links were slow, measured, and what the keepalive changes |
| [multipath-links-research](multipath-links-research-20261204.md) | Wi-Fi Direct, hotspot, Bluetooth, NFC, bundling several links: what is possible without root |
| [big-model-moe](big-model-moe-20261204.md) | Large models on small phones: dense against mixture-of-experts, split against single |
| [container-runtime-research](container-runtime-research-20261204.md) | Containers and services on unrooted phones (not built) |

## Why DistAI

Before the first line was written we compared the projects that promise an
LLM across phones. This was the state at the start of December 2026:

| Project | What spoke for it | Where it stopped for us |
|---|---|---|
| [DistAI](https://github.com/alex8819/DistAi) | Android coordinator, discovery over Wi-Fi, a real layer split, builds for old and new ARM cores | small and experimental; nothing known about steady load with dark screens |
| [PrivateLM](https://github.com/orailnoor/cross-platform-llm-client) | Android master, pairing by QR code, Wi-Fi cluster with an API | its cluster release recommends screens on; Android 9 or newer |
| [prima.cpp](https://github.com/OpenCPIL/prima.cpp) | built for uneven devices with little memory; Android through Termux | more integration work; no Android coordinator proven on our phones |
| [LlamaNode](https://github.com/adil-adysh/llama-cpp-android-node) | finished Android RPC node with CPU and Vulkan | the documented setup needs an outside coordinator |
| [PhoneBorg](https://github.com/dzaczek/phoneborg) | good ideas for provisioning over adb and for operations | its normal pools hand out requests to whole copies; controller on a desktop |
| [exo](https://github.com/exo-explore/exo) | strong on desktops | no current way to install it on our Android phones |

The ranking fits our phones and our goal, not the projects in general. All
of them have moved on since.
