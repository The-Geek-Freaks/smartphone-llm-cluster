# Findings

What three days with nine phones taught us, in the order of how much it
mattered. Numbers and logs: [BENCHMARKS.md](BENCHMARKS.md). Each finding
says what the repository does about it.

## What made it faster

### 1. Load the model while the app is in front

Android sorts apps into core groups. On our Snapdragon phones a
background app gets the slow cores, and with a dark screen the clock is
capped as well. A model server started in that state keeps those cores for
as long as it runs. Loading with the app in front gave 2.6 to 4.2 times
the speed on three phones and nothing on the two MediaTek phones.

Bringing the app to the front after loading is not the same: two of three
phones stayed slow. And when the screen goes dark after a load in front,
the threads lose their cores again.

**In the repository:** the rule "Volle Leistung"
(`dashboard/backend/front_keeper.py`) holds the screen on at the lowest
brightness, keeps the app in front and does both before every model
start. It remembers what it changed and puts it back.

### 2. Never more threads than cores you are pinned to

llama.cpp pins its threads. Android may allow the app fewer fast cores
than the phone has: our Pixel allowed three of its four. Four generation
threads on three allowed cores ran at 0.29 tokens per second, three threads
at 3.5. The fourth thread does not wait politely; with busy polling it
starves the other three.

**In the repository:** the patched app reads `Cpus_allowed_list` and
derives thread count and mask from it (`distai/`). The dashboard drops a
stored thread setting that no longer fits the cores a phone reports
(`replica_pool.usable_tuning`).

### 3. Keep the Wi-Fi awake

With a dark screen some phones put their Wi-Fi into power save between
packets, whatever lock the app holds. An idle link then answers after 30
to 270 ms instead of 8. A split model exchanges many small messages per
token, so this is paid again and again. Twenty small packets per second
from the controller to every phone in the split end it: 1.01 became 1.42
tokens per second.

**In the repository:** rule "Funk wachhalten", on by default, active only
while a split model generates.

### 4. Give the fast phones more layers, and use fewer phones

The planner's first split followed memory alone. Following measured speed
instead, and dropping the fourth phone, took Mistral 7B from 2.6 to 3.1
tokens per second. Every phone in the chain costs one more network hop per
token, so the fourth phone made the split slower although it added
compute.

The opposite extreme does not work either: nearly all layers on the lead
phone and one layer on each worker timed out.

**In the repository:** `replica_pool.weighted_layer_counts` and
`server.speed_layer_counts`. Speeds come from the copies table that the
balancer fills.

### 5. Outside the app's core group

On the Pixel the app's group never included the fastest core. The same
server binary started from the adb shell could use it: 5.6 instead of 3.5
tokens per second, with a dark screen. On the Flip4 the same trick was
unstable.

**In the repository:** the shell runner, per phone and opt-in
(`state/dashboard-shell-runner.json`).

### 6. Switch the thinking phase off unless you need it

A reasoning model solved 12 of 12 tasks in 38 minutes with its thinking
phase and 11 of 12 in 3.4 minutes without. On a phone that difference
decides whether the model is usable.

**In the repository:** the chat asks without thinking by default; rule
"Gründlich nachdenken" or `"think": true` in the request turns it on.

### 7. Copies for throughput

A split never beat one phone that holds the whole model. For many requests
the answer is copies: five phones with a small model produced 439 to 465
tokens per second together, against 139 one request at a time.

One request per copy. Two at once on one phone were slower than one.

**In the repository:** `replica_pool.py` and `balancer.py`. Copies run as
plain single-phone servers with explicit thread settings, not in the phone
app's own replica mode, which took 3 to 7 seconds before the first token.

## What limits it

### Heat

No phone here except one has a fan. Under steady load the Pixel 9 Pro went
from 36 to about 40 °C in two minutes, capped its clock down to a quarter, and
every model ended at about 2 tokens per second regardless of how it began.
The OnePlus reports severe warmth for 15 seconds after every single
answer.

**In the repository:** phones in thermal status 3 get no model share
(fixed rule), the balancer's strategy "Akku & Wärme" avoids warm and
capped phones, a chat request waits up to 30 seconds for a warm phone, an
alert fires at 45 °C. None of that replaces a fan.

### The network between the phones

At 3.2 tokens per second a token takes 308 ms. Round trips between our
phones were 10 to 18 ms. Depending on how many exchanges a token needs, a
fifth to a half of the time is waiting for Wi-Fi.

Wi-Fi Direct between two phones did not help while they stay in the home
network: on 2.4 GHz it was no faster and had spikes, on 5 GHz both phones
hop between two channels and the link took 137 to 210 ms. Wired adapters
are the untested way out.

### Vendors

- MIUI refuses `settings put` and `pm grant` from the adb shell without a
  Mi account.
- Android 9 to 11 does not let the shell switch Bluetooth on. The agent app
  does it itself.
- One phone does not wake by command at all.
- A charge limit could be set from the shell on three of nine phones.
- Wireless debugging on Android 11 and newer picks a new port on every
  reconnect, and after a restart it is off until someone switches it on.

### Phones are not servers

The fastest phone in the rack dropped off the network twice in one day and
came back without wireless debugging. The cluster app on another one was
found stopped twice on the same day. An app keeper, a reconnect timer and a
Bluetooth heartbeat make this visible and repair what can be repaired from
outside. A phone that needs a finger on its screen still needs one.

## Mistakes we made, so you do not have to

- **Blaming the model for a slow phone.** A model ran at 0.12 tokens per
  second and we called it unusable. The next model on the same phone was
  just as slow: the phone was hot and had one thread too many. Measure a
  known model again before you judge a new one, and compare only from the
  same cool start.
- **Counting instead of timing.** A load figure of 343 tokens per second
  was an undercount because the request log held only 20 entries. The real
  figure was above 439.
- **Debloating without someone at the phone.** Two Android 11 phones fell
  off the network in the middle of a debloat run. We suspect theme and
  vendor core packages; both groups are protected in the tool now. Packages
  are only ever disabled, and a restart of the phone brought everything
  back, but someone had to press the button.
- **Trusting a stale reading.** A quick check on an old memory reading
  refused a model that fitted, and kept a lost copy from being restarted.
  After unloading a model, wait for a fresh reading.
- **Truncating answers and calling them wrong.** Reasoning models need
  room for their thoughts before the answer. With a 400-token limit two
  right answers were cut off and counted as wrong.

## What we did not get to

- A fast model of 1 to 3 billion parameters for the question switch.
- Moving model files to the phones from the dashboard.
- A fan, and the figures with it.
- Wired links between the phones.
- A newer llama.cpp in the app on all phones at once (its RPC protocol is
  not compatible with the one in use).
- Graphics chips and neural processors. Everything here runs on the CPU.
