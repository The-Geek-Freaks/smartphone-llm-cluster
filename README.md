<p align="center">
  <img src="docs/img/hero.svg" alt="Smartphone LLM cluster: nine Android phones, no root, Wi-Fi only, run as one inference rack" width="100%">
</p>

# smartphone-llm-cluster

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Release with ready-built APKs](https://img.shields.io/github/v/release/The-Geek-Freaks/smartphone-llm-cluster?label=release%20with%20APKs)](https://github.com/The-Geek-Freaks/smartphone-llm-cluster/releases/latest)
[![Phones: 9 Android, no root](https://img.shields.io/badge/phones-9%20Android%2C%20no%20root-3ddc84.svg)](docs/HARDWARE.md)
[![Built on DistAI and llama.cpp RPC](https://img.shields.io/badge/built%20on-DistAI%20%2B%20llama.cpp%20RPC-success.svg)](distai/README.md)
[![Controller: Python standard library](https://img.shields.io/badge/controller-Python%203.11%2C%20stdlib%20only-informational.svg)](docs/BUILD-YOUR-OWN.md)

**Nine Android phones from the drawer, run as one LLM cluster over Wi-Fi. No
root, no custom ROM, no cables.** A model that does not fit one phone is split
across several. A model that does fit runs as whole copies behind a load
balancer. One small controller on the home network plans the layers, spreads
the requests and keeps the phones at full speed.

This is the working state of our own rack, published so that you can rebuild
it: the controller, the dashboard, our patches to the phone app, the tools we
measured with and the raw logs behind every number on this page.

<p align="center">
  <img src="docs/img/dashboard.png" alt="The dashboard: nine phones in the rack, Mistral 7B split over three of them, a small model as copies on two more" width="100%">
</p>

- **Split or copies, one click.** The dashboard knows what fits where. It
  loads a model on the fastest phone that holds it, splits it when no single
  phone has the memory, and starts copies when you ask for throughput.
- **It keeps the phones fast by itself.** Android slows a phone that sits in
  a drawer with a dark screen. The dashboard notices and corrects it, and it
  takes a hot or empty phone out of the plan before it fails.
- **Nothing is hidden.** Every reading on the page is measured or shown as
  unknown. Every claim below names its log.

## What we measured

All figures are from our nine phones on one home router, 4 December 2026.
Tables, conditions and log files: [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

### The biggest lever costs nothing

![Tokens per second with the app in the background and with the app in front when the model was loaded](docs/img/foreground.svg)

Snapdragon phones keep a background app on the slow cores and cap the clock
while the screen is dark. Bring the app to the front **before the model
loads** and the same phone is up to four times faster. Switching the screen
on afterwards does nothing: the threads keep the cores they were given at
load time. The two MediaTek phones do not care either way.

The dashboard does this for you (rule "Volle Leistung": screen on at lowest
brightness, app in front, before every model start) and puts every setting
back when you switch the rule off.

### Splitting a model: from 1.0 to 3.1 tokens per second

![Mistral 7B decode speed after each step, and on one phone alone](docs/img/split-steps.svg)

Splitting adds up memory, not speed. Every token passes through every phone
and waits for the network at each hop. Three things made it usable: keeping
the Wi-Fi radios awake, loading with the app in front, and giving the faster
phones more layers. One phone that holds the whole model is still faster, so
split only what does not fit.

### Copies: throughput adds up

![Total tokens per second of a small model, one request at a time and five at once](docs/img/copies.svg)

A model that fits one phone can run on all of them at once. The balancer
sends each request to a free copy, with one request per copy: two parallel
requests on one phone collapsed in our tests.

### More findings

| Finding | Measured |
|---|---|
| More generation threads than pinned cores | 0.29 instead of 3.5 tok/s (Pixel 9 Pro, Mistral 7B) |
| Server started from the adb shell instead of inside the app | 5.6 instead of 3.5 tok/s (Pixel 9 Pro) |
| Heat, not the model, sets the pace under steady load | 5.7 down to about 2 tok/s within a 4.5 minute run |
| Thinking phase switched off for a reasoning model | 11 of 12 tasks in 3.4 min instead of 12 of 12 in 38 min |
| Wi-Fi power save on an idle link | 30 to 270 ms per hop, 8 to 11 ms with a keepalive |
| Wi-Fi Direct between two phones, next to the home network | no gain: 12 to 21 ms against 10 to 11 ms |

The full list with what did not work is in [docs/FINDINGS.md](docs/FINDINGS.md).

## How it works

![A controller host drives the phones over wireless adb; a model runs split across phones or as whole copies](docs/img/architecture.svg)

- **On the phones**: [DistAI](https://github.com/alex8819/DistAi), an Android
  app that runs llama.cpp's server and RPC worker, with our patches
  ([distai/](distai/README.md)): thread settings that follow the cores Android
  allows, per-phone ports, a worker that comes back after a restart, and
  proof that a worker really computed its layers. Next to it a small agent
  app ([phone-agent/](phone-agent/README.md)) that sends a Bluetooth heartbeat,
  so a phone that lost wireless debugging is still seen.
- **On the controller**: a registry that binds every phone to its physical
  identity and hands out leases ([fleet/](fleet/README.md)), a layer planner
  that reads the model file ([cluster/](cluster/README.md)), and the dashboard
  ([dashboard/](dashboard/backend/README.md)). Python 3.11, standard library
  only, 463 offline tests.
- **Between them**: wireless adb for control, plain HTTP on the home network
  for status and chat. Nothing is reachable from outside, and nothing here
  should be: see the warnings below.

### What the dashboard does

| | |
|---|---|
| Rack view | every phone with load, temperature, battery, clock cap and role |
| Models | what fits where right now, load and unload, "Geteilt" (copies) or "Einzeln" (one phone), layer split per phone |
| Balancer | least load, round robin, or battery and heat; fail test; a lost copy is started again |
| Chat | streamed answers from the loaded model, with or without the thinking phase |
| Rules | heat guard, battery guard, self-healing, Wi-Fi keepalive, full speed (screen and foreground), thinking, question switch |
| Question switch | with a small model as copies and a large one split, short plain questions go to the small one |
| Watchers | restarts a silent cluster app, reports a phone that is only heard over Bluetooth, alerts at 45 °C |
| API | the same data as JSON: [dashboard/API-CONTRACT.md](dashboard/API-CONTRACT.md), [dashboard/PAGE-CONTRACT.md](dashboard/PAGE-CONTRACT.md) |

The page is in German. The API and the code are in English. Two panels
stay empty unless you bring your own tools: the state of a backup job for
the phones' files, and a message channel to the agent tooling we run next
to the cluster ("herdr"). Neither tool is part of this repository. The
page loads three typefaces from Google Fonts when it is opened; remove the
stylesheet link in `dashboard/design-v3-source/index.html` and rebuild if
you do not want that.

## Agents can run it

Since 5 December 2026 the rack has an interface for AI agents, so the assistants that
work for us can use it without a person at the dashboard. An agent names itself in a
header, and every change it makes lands in a journal.

- **The phones:** shell, a Linux toolbox per phone (Alpine under proot, `apk add` works), apps, files, logs.
- **The models:** load, split, copies, chat. Everything the page can do.
- **Services on the phones:** a container image, a process, an app or a set of packages, with copies.
  A process that ends is started again (measured: back after about 30 s). A phone that is gone for two
  minutes loses its copies to another phone (measured: replacement running after 123 s).
- **Two programs answer the same paths**, and a command line works with both of them down. We stopped
  each in turn and then both; the phones stayed controllable every time.

This is not Docker: no phone is rooted, so a container shares the phone's network, has no limits and
cannot open ports below 1024. On one Samsung phone proot is refused altogether and the toolbox is a
busybox; a 32-bit phone needs an older Alpine because newer programs read its clock wrongly.
Routes, service kinds and limits: [dashboard/AGENT-API.md](dashboard/AGENT-API.md). A skill text
for the agents is built from [agent-skill/](agent-skill/).

## Quick start

You need a Linux machine on the same network as the phones (a Raspberry Pi
or a small VM is enough), Python 3.11 or newer, Android platform-tools, and
at least two phones with 4 GB of memory or more.

1. **Clone** into the place the tools expect:

       git clone https://github.com/The-Geek-Freaks/smartphone-llm-cluster ~/.local/share/phone-cluster
       cd ~/.local/share/phone-cluster
       mkdir -p state models && cp state-template/registry.json state/registry.json

2. **Enrol the phones.** Switch on wireless debugging on each phone, pair it
   once, then give it a slot:

       adb pair 192.168.1.23:37011          # the pairing address and code the phone shows
       adb connect 192.168.1.23:39541       # the connect address the phone shows
       python3 fleet/fleet.py --registry state/registry.json add Phone01
       python3 fleet/fleet.py --registry state/registry.json enroll Phone01 192.168.1.23:39541

3. **Install the app** on every phone and open it once. An opened app is a
   worker. The patched app is attached to the
   [release](https://github.com/The-Geek-Freaks/smartphone-llm-cluster/releases/latest)
   as a debug build; building it yourself: [distai/README.md](distai/README.md).

       python3 fleet/fleet.py --registry state/registry.json install Phone01 DistAI-cluster-v0.1.0-debug.apk --replace

4. **Fetch a model** to the controller and to the phones that should hold it
   ([models/README.md](models/README.md) has addresses and checksums):

       adb -s 192.168.1.23:39541 push models/SmolLM2-135M-Instruct-Q4_K_M.gguf \
           /storage/emulated/0/Android/data/com.distai.app/files/models/

5. **Start the dashboard** on the controller's own address:

       DASHBOARD_BIND=192.168.1.10 DASHBOARD_HOSTS=192.168.1.10:47832 DASHBOARD_PEERS=192.168.1.0/24 \
           python3 -B dashboard/backend/server.py

   Open `http://192.168.1.10:47832/`, pick the model, press load.

The full walk-through with older Android versions, vendor locks, the agent
app, the systemd units and how to check each step:
[docs/BUILD-YOUR-OWN.md](docs/BUILD-YOUR-OWN.md).

## Before you build this

- **It is slow compared with a graphics card.** Three phones run Mistral 7B
  at 3 tokens per second. A phone cluster is a way to use what is in the
  drawer, and a very good way to learn how distributed inference behaves. It
  is not a cheap replacement for a GPU.
- **Phones on a charger around the clock are a fire risk.** Old batteries
  swell. Use the charge limit where the phone has one (we could set it on
  three of nine from the shell), keep the rack on a surface that does not
  burn, and look at the phones. The dashboard alerts at 45 °C battery
  temperature; that is a warning, not a safety device.
- **Heat decides.** A phone without a fan loses half its speed within
  minutes of steady load. Plan with the warm figure, not the cool one.
- **No authentication anywhere.** The dashboard trusts every address in its
  allow list, the phone app answers on all interfaces, and llama.cpp calls
  its own RPC protocol an insecure proof of concept. Keep all of it on a
  network you trust, and never forward a port.
- **Vendors lock things.** Xiaomi's MIUI refused `settings put` and
  `pm grant` from the shell without a Mi account. Android 9 to 11 does not
  let the shell switch Bluetooth on. One phone does not wake by command.
  Every phone model needs a little of its own handling.
- **Debloating can take a phone off the network.** Two Android 11 phones
  dropped out in the middle of our debloat run and needed a restart by
  hand. The tool only disables packages and now protects the two groups we
  suspect, but someone should be near the phone when you run it.
- **Model files are not distributed.** A phone can lead a split only for a
  model that is already on its storage.
- **Tested on one rack.** Nine phones, one router, three days of work and
  one day of measuring. Your phones will behave differently, and we would
  like to hear how:
  [tell us](../../issues/new?template=phone-report.yml).

## FAQ

**Is a cluster of phones faster than one good phone?**
For one request on a model that fits one phone: no, the single phone wins.
The cluster wins twice. It runs models that fit no single phone, and with
copies it answers many requests at once.

**Do I need root?**
No. Everything here uses adb, the shell user and normal apps. That is also
the limit: what the shell user may not do stays undone.

**Which phones work?**
64-bit ARM with Android 9 or newer and 4 GB of memory for a worker, more
for a coordinator. A 32-bit phone (our Galaxy M13) can be a worker with the
patches in [distai/armv7/](distai/armv7/README.md). The list of what we run:
[docs/HARDWARE.md](docs/HARDWARE.md).

**Could it run a 70B model?**
On paper, maybe: the eight phones that were online for the picture above
add up to 54 GB of memory, of which the planner would use roughly half. We
have not tried anything above 9B, and at 3 tokens per second for a 7B model
over three phones the speed would be far below that. Mixture-of-experts models are the more promising route for
large files: an 11.6 GB file of that kind took 5.5 GB of memory on one phone.

**Can I point an OpenAI client at it?**
Each phone that holds a loaded model serves llama.cpp's OpenAI-compatible
API on its port 8080. The dashboard's own chat route (`POST /api/chat`) is
a small API of its own and is what the balancer and the question switch
sit behind.

**Why DistAI and llama.cpp RPC?**
It was the most complete starting point we found: a real layer split on
unrooted Android phones, in an app that already handled discovery, model
storage and old ARM cores. What else we looked at, and where each one
stopped for us: [docs/research/](docs/research/README.md).

**How much power does the rack draw?**
Not measured.

## Repository map

| Path | What it is |
|---|---|
| `fleet/`, `control/`, `bin/` | registry, leases and the adb command line for the phones |
| `cluster/` | GGUF reader, layer planner and the start/stop state machine |
| `dashboard/` | backend, page, contracts, tests and the deploy script with rollback; `AGENT-API.md` is the agents' interface |
| `workloads/`, `agent-skill/` | the script that fetches proot and busybox for the phones; the skill text agents get, and its builder |
| `distai/` | our patch against DistAI, build notes, the worker build script, 32-bit worker patches |
| `phone-agent/` | the agent app (Bluetooth heartbeat, Wi-Fi Direct, sensors) and its rollout scripts |
| `benchmark/` | the task set, the measuring tools and the raw logs |
| `reconnect/` | the timer that brings lost phones and workers back |
| `optimization/debloat/` | switch off vendor packages, with a rollback file per phone |
| `provisioning/` | first setup of a phone: Termux, SSH, wireless adb (German) |
| `docs/` | build guide, findings, benchmarks, hardware, research notes |

The folder READMEs were written while we built and are working notes, some
of them in German. `docs/` is the part written for readers.

## Credits and licence

The phone app is [DistAI](https://github.com/alex8819/DistAi) by its
contributors (MIT). Inference is [llama.cpp](https://github.com/ggml-org/llama.cpp)
(MIT). This repository holds no copy of either: our changes to DistAI are a
patch you apply to its source. The APKs attached to the release are built
from both and carry their licences. The dashboard page uses the Manrope
typeface (SIL Open Font License). Details: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Everything else here, the page design included, was made for this rack and
is MIT-licensed ([LICENSE](LICENSE)). No model file is distributed; each
model keeps its own licence. Product names belong
to their owners, and none of them is affiliated with this project.

## Wer wir sind / who we are

[The Geek Freaks](https://thegeekfreaks.de) bauen und testen Hardware, Tuning
und Selfhosting-Projekte. Dieses Rack ist aus neun Schubladen-Handys
entstanden, weil wir wissen wollten, was man aus ihnen als Verbund noch
herausholt.

**Kurzfassung auf Deutsch:** Neun Android-Handys ohne Root laufen über WLAN
als ein LLM-Cluster. Ein Modell, das auf kein einzelnes Handy passt, wird
schichtweise über mehrere verteilt (llama.cpp RPC über die App DistAI). Ein
Modell, das passt, läuft als Kopien hinter einem Loadbalancer. Ein kleiner
Steuerrechner im Heimnetz plant die Schichten, verteilt die Anfragen und
hält die Handys auf Tempo. Wichtigster Fund: Wer die App vor dem Laden des
Modells in den Vordergrund holt, bekommt auf Snapdragon-Handys bis zu
viermal so viele Tokens pro Sekunde. Aufgeteilt schafft Mistral 7B über
drei Handys rund 3 Tokens pro Sekunde, fünf Kopien eines kleinen Modells
zusammen 439 bis 465. Das Dashboard ist auf Deutsch.

If this is useful to you, a star helps other people with a drawer full of
phones find it. More of our projects: <https://github.com/The-Geek-Freaks>
