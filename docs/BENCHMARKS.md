# Benchmarks

Everything on this page was measured on our nine phones on 4 December 2026.
The raw logs are in [`benchmark/results/`](../benchmark/results/); where a
figure comes from our run notes instead of a log in this repository, the
row says so.

## Conditions

- Phones: [HARDWARE.md](HARDWARE.md). All on one home router with two 5 GHz
  radios. No cables, no root.
- Phone app: DistAI with the patch in [`distai/`](../distai/README.md),
  llama.cpp commit `69f201a`, CPU only.
- Models: SmolLM2 135M Instruct Q4_K_M (a transport test, 105 MB) and
  Mistral 7B Instruct v0.3 Q4_K_M (4.4 GB), context 2048, temperature 0.
- "tok/s" is decode speed as the phone's own llama.cpp server reports it,
  unless a row says "end to end".
- A probe is one short request. Most rows are two or three probes. That is
  enough to see a factor of two, not enough for a second decimal.

## App in front or in the background

SmolLM2 135M, tok/s, mean of three probes per state, same thread settings
in every state. Log: `screen-state-fleet-20261204.log`.

| Phone | Screen off, app in background | Screen on | Screen on, app in front | Model loaded with the app in front |
|---|---:|---:|---:|---:|
| REDMAGIC 6 | 34.7 | 34.5 | 34.4 | **145.4** |
| OnePlus 8 Pro | 51.3 | 60.8 | 129.7 | **136.7** |
| Galaxy Z Flip4 | 44.7 | 44.3 | 44.5 | **114.3** |
| POCO M3 Pro 5G | 68.9 | 70.5 | 65.9 | 67.4 |
| Blackview BL8800 Pro | 70.0 | 71.9 | 72.1 | 71.7 |

Two of the three Snapdragon phones gain nothing from the screen or from
the app coming to the front later. They gain when the model is loaded while
the app is in front: the server's threads then start in Android's
`top-app` core group and keep it.

## One phone alone

Mistral 7B on the Pixel 9 Pro. Logs: `pixel-thread-settings-20261204-part1.log`,
`-part2.log`, `pixel-shell-server-settings-20261204.log`,
`pixel-thermal-series-20261204.log`.

| Setting | tok/s (two probes) |
|---|---|
| In the app, 3 threads on the 3 fast cores Android allows | 3.56 / 3.35 |
| In the app, 4 threads on the same 3 cores | 0.29 / 0.29 |
| Server started from the adb shell, 4 threads on cores 4 to 7 | 5.62 / 4.68 |
| Server started from the adb shell, 3 threads on cores 4 to 6 | 4.65 / 3.71 |
| Server started from the adb shell, 4 threads, no core mask | 1.31 / 4.27 |

Heat: under steady load in the app (22 requests in seven and a half
minutes) the battery went from 36.0 to 38.5 °C and the speed from 3.1 to
3.3 tok/s for the first two requests to 2.4, 2.8 and 2.3 for the last
three. With the shell-started server and four threads that include the
strongest core, the battery reached about 40 °C within two minutes (39.9 °C
in the Mistral run, 40.0 °C after 1:48 minutes with the 9B model), and
Mistral fell from 5.7 to about 2 tok/s within one 4.5-minute run (model
table below).

## One model split over phones

Mistral 7B, tok/s. The first two rows are from the morning with dark
screens (run notes, four valid runs each; the method is in
[research/wifi-powersave-latency-20261204.md](research/wifi-powersave-latency-20261204.md)).
The others are from `split-front-20261204.log`, three probes of 48 tokens.

| Phones (layers) | State | tok/s |
|---|---|---|
| Pixel 9 Pro (1), BL8800 Pro (6), REDMAGIC 6 (25) | screens dark | 1.01 |
| same | screens dark, Wi-Fi kept awake | 1.42 |
| OnePlus (1), BL8800 Pro (11), Flip4 (11), POCO (9) | apps in front on the Snapdragon phones, planner's split | 2.57 / 2.64 / 2.66 |
| OnePlus (11), BL8800 Pro (11), Flip4 (10) | apps in front, layers by speed | 3.15 / 3.07 / 3.18 |
| OnePlus (11), BL8800 Pro (6), Flip4 (10), POCO (5) | apps in front, layers by speed | 2.63 / 2.93 / 2.81 |
| OnePlus (14), Flip4 (11), POCO (7) | loaded through the dashboard, 160-token requests, end to end | 2.95 to 3.03 (run notes) |

A forced split of 30/1/1 layers, nearly everything on the lead phone,
timed out three times in the morning (below 0.71 tok/s).

Where the time goes at 3.19 tok/s (308 ms per token) with three phones: the
lead phone sent 128 packets and 63 kB per token and received 110 packets
and 40 kB. Round trips to the workers were 9.7 and 18.2 ms on average. With
two to six request and answer exchanges per worker and token, 18 to 54 %
of the token time is waiting for the network.

Requests in a row: after every answer the lead phone (OnePlus 8 Pro)
reported thermal status 3 for about 15 seconds at 35.5 °C battery
temperature. The dashboard waits for that instead of refusing the next
request. Three requests one second apart took 54, 65 and 72 seconds (run
notes).

## Copies behind the balancer

SmolLM2 135M, total tok/s over all copies, measured with
`benchmark/tools/pool_load.py` (run notes).

| Copies | Five or six requests at once | The same requests one after another |
|---|---:|---:|
| Six phones, screens dark (midday) | 284 | 65 |
| Five phones, apps in front (afternoon) | 439 to 465 | 139 |

More than one request per copy (Mistral 7B on the Pixel 9 Pro, run notes):
two parallel requests gave 1.8 tok/s in total, worse than one. Exactly four
gave 10.5 against 5.5. The balancer therefore sends one request per copy.

Fail test under load: one copy stopped on purpose, 24 of 24 requests
answered, the copy was back after 20 seconds (run notes).

## Models on one phone

Twelve checkable tasks ([`benchmark/model_eval.py`](../benchmark/model_eval.py):
fact, arithmetic, word problem, logic, JSON, tool call, reading code,
writing code, extraction, translation, search in a long text, exact
instruction). A fixed rule checks every answer, not a model. Pixel 9 Pro,
server started from the adb shell (llama.cpp master of 4 December 2026),
four threads on cores 4 to 7, each run from a cool start (at most 36.2 °C).
Raw data: `series-*.json`, `series-*.thermal.log`. German original with
more detail: [`benchmark/model-comparison-pixel-20261204.md`](../benchmark/model-comparison-pixel-20261204.md).

| | Mistral 7B Q4_K_M | 9B reasoning model Q4_K | same, thinking off | Mixture-of-experts model |
|---|---|---|---|---|
| Right, 400-token limit | 9 of 12 | 10 of 12 | 11 of 12 | 10 of 12 |
| Right, cut-off answers repeated with 1500 tokens | 9 of 12 | 12 of 12 | not needed | 11 of 12 |
| Speed, cool | 5.7 tok/s | 4.3 tok/s | (run began warm) | 3.1 tok/s |
| Speed at about 40 °C | 1.7 to 2.3 | 1.6 to 2.2 | 2.6 | 2.1 to 2.2 |
| Time for all twelve | 4.5 min | 31 min, 38 with the repeats | 3.4 min | 25 min, 44 with the repeats |
| Tokens produced | 534 | 4127 | 190 | 4467 |
| File | 4.4 GB | 5.8 GB | 5.8 GB | 11.6 GB |
| Memory after loading | 4.5 GB | 5.0 GB | 5.0 GB | 5.2 to 5.5 GB |

The reasoning model is `Huihui-Qwythos-9B-Claude-Mythos-5-1M-abliterated-Q4_K.gguf`,
the mixture-of-experts model `Inkling-2-Mini-abliterated-Mix-12G.gguf`
(128 experts, 8 active per token). Both are community models; we measured
them, we do not vouch for them.

Thinking on and off for three of the tasks (`think-ab-qwythos-pixel-20261204.log`):
56, 91 and 136 seconds with the thinking phase, 4.6, 12.0 and 11.4 seconds
without, all six answers right.

## Network

Idle-link echo latency between phones with dark screens, and with a
keepalive of 20 small packets per second from the controller (German note
with the method: [research/wifi-powersave-latency-20261204.md](research/wifi-powersave-latency-20261204.md)).

| Phone | Idle, median | With keepalive |
|---|---|---|
| Blackview BL8800 Pro | 124 to 268 ms | 8 to 11 ms |
| REDMAGIC 6 | 31 to 74 ms | 8 to 11 ms |
| Galaxy Z Flip4 | 41 to 68 ms | 8 to 11 ms |
| the others | 6 to 10 ms | unchanged |

Wi-Fi Direct between OnePlus 8 Pro and Flip4 while both stay in the home
network (run notes): home network 10.4 to 11.0 ms; direct on 2.4 GHz 12 to
21 ms with spikes to 160 ms; direct on 5 GHz 137 to 210 ms, because both
phones then switch between two channels. No gain, so it is switched off.

## Not measured

- Power draw of the rack.
- Anything longer than minutes: every figure here is a short run.
- Contexts above 2048 tokens.
- Speed of the three worker-only phones (LG V30, Galaxy M13, ZTE Blade
  V1000) with the screen on against off.
- A fast model of 1 to 3 billion parameters as the small side of the
  question switch. SmolLM2 135M routed correctly and answered wrongly.
- The split with wired network adapters instead of Wi-Fi.
