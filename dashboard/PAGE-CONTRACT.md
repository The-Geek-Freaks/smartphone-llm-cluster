# Dashboard page (design v3) and its backend contract

Since 4 December 2026 the dashboard at `/` is the design delivered in
`design-v3-source/` (untouched copy of the delivery, with its own `HANDOFF.md`).
The earlier dashboard stays at `/classic` and keeps using `API-CONTRACT.md`.

## Files

| File | Role |
|---|---|
| `design-v3-source/index.html` | The design as delivered. Never edited. |
| `build_page.py` | Builds `static/index.html` from it with eight anchored replacements (the seventh adds the memory tile to the top row). Fails if an anchor moved. |
| `static/live.js` | Adapter: polls the snapshot, runs actions, and replaces values the design would derive on its own with reported ones. |
| `backend/ui_contract.py` | Pure mapping from the collector snapshot to the page snapshot. No I/O. |
| `backend/server.py` | `GET /api/ui/snapshot`, `POST /api/ui/action`, and the extras the collector does not hold. |
| `backend/replica_pool.py` | Owner of whole-model copies on several phones: claim, start, stop, recover, health. |
| `backend/balancer.py` | Chooses the copy for each request and keeps the counters. Pure bookkeeping. |
| `device-labels.json` | The names shown for the phones. Lives on the host as `state/dashboard-device-labels.json`; read again whenever it changes. |

A new design drop: replace the files in `design-v3-source/`, run `python3 -B build_page.py`, fix any anchor it reports.

## `GET /api/ui/snapshot`

Shape as in `design-v3-source/HANDOFF.md` section 7. Rule for every field: what
was not observed is left out; the adapter then shows a dash. Nothing is estimated.

| Group | Source | State |
|---|---|---|
| `nodes[].label`, `nodes[].model` | operator's name for the phone and "brand · memory size"; the adapter shows the label in place of the registry id everywhere and translates it back in actions | real |
| `nodes[].ramFreeGb` | free memory per phone; the top tile "RAM für Modelle" sums it and names the largest single block | real |
| `nodes[]` | collector: CPU and per-core load (`/proc/stat`, about once a minute), RAM, temperature, battery, charging (`/status`), internal storage, roles, `hist`/`heat` from the 24-hour history | real |
| `models[]` with `kind: "copies"` | the pool: `hosts` are the phones with a serving copy, `copyRates` the tokens per second measured for whole requests on each, `tokPerSec` their sum (only when every copy has been measured) | real |
| `models[]` | observed runtime plus the controller plan; `split` is the planned layer range per device; `ramGb` is process RSS when measured (`ramKind`) | real |
| `llm.library[]` | GGUF files on the controller host and the controller state | real |
| `llm.requests[]` | chat requests served through this dashboard since the last service start | real |
| `programs[]` | raw backup, photo archive import, cleanup, with counted progress only | real |
| `volumes[]` | used internal storage of the pool, split into model files and everything else | real |
| `mesh.rows[]` | WLAN: phones with a verified transport. Wi-Fi Direct, Bluetooth LE, NFC: how many phones report the hardware (`pm list features`, asked once per phone), marked as not set up. `mesh.latency` is one ICMP echo between two idle phones every 30 s | real |
| `mesh.msgRate`, `mesh.mbit` | not measured | absent, shown as a dash |
| `herdr` | Herdr board, thread `phone-cluster`, read every five minutes | real |
| `rules[]` | heat protection (planner, fixed), battery protection (below 20 % and not charging: no model share), self-healing (reconnect timer), radio keepalive | real; all but heat protection switchable |
| `schedule[]` | the four systemd user timers | real, switchable (start/stop for this boot of the host) |
| `nodes[].solo` | phones the operator took out of the pool (`state/dashboard-ui-settings.json`) | real |
| `tasks[]` | model load and unload, copies start and stop, fail test; requests to services (set up, restart, move, update, remove) from `state/workloads.json` | real |
| `lb` | while copies run: the balancer's own figures for the last minute (`strategy`, `rps`, `latencyMs`, `queue`, `shares` per phone, `tokensPerSecond`, `copies[]`); otherwise requests per second and mean duration of dashboard chats | real |
| `containers[]` | services on the phones (`state/workloads.json`): container images under proot, processes, apps. Per service the phones that carry it, whether a copy runs, memory of its processes (`ramMb`), port, copies, `address` of the running copies, the last events as `logs` | real; `cpu` is not measured and shown as a dash |
| `programs[]` | besides the timers' rows: packages installed in the Linux toolbox of the phones, with the share of phones that have them | real |
| `catalog[]` | ready-made services (`backend/workload-catalog.json` plus entries agents added): available, installing, installed | real |
| `heal`, `discovery.pending` | nothing behind them yet | empty |
| `live.copies` | state of the pool and of each member | real |
| `live` | not part of the design contract: memory budget for models, cluster state, collector state, list of actions without a backend | real |

`watt` is never sent because no device reports power draw yet.

## `POST /api/ui/action`

Same-origin JSON only, body `{type, payload}`, answer is a list of messages as in
HANDOFF section 8, plus `{type: "notice", text}` which the adapter shows in the footer.

| Action | Behaviour |
|---|---|
| `shell.run` | Runs one of the fixed read-only commands in `SHELL_COMMANDS` on the chosen verified devices. The request text selects an entry; it never reaches a shell. Reserved devices are skipped. `docker ps` lists the services on the phones from their state file. |
| `model.load` | Starts the model where the calculator puts it (see below), context 2048. A CPU tuning measured at the last successful start (`state/dashboard-model-presets.json`) is reused only if the calculator picks that same single phone. Waits up to 30 s for the collector to list the phones as ready again after a stop. Refused while another model is loaded. |
| `model.unload` | Stops the managed runtime if it is this model; if the model runs as copies, stops the copies. |
| `model.setMode` | `shared` starts one whole copy on every phone that holds the model (see "Copies and balancer"); `solo` stops the copies and loads the model on one phone again. |
| `lb.setStrategy` | `least` (where the request finishes soonest), `rr` (in turn), `eco` (full battery, cool case first). Stored in `state/dashboard-ui-settings.json`. |
| `device.failTest` | On a phone that carries a copy: cuts its running requests, stops the copy, and lets self-healing start it again after about 20 s. A real failure, not a simulation. |
| `herdr.send` | Text goes to the other Herdr members as `status`; `@name text` goes to one member as `request`. Prefixed `[Betreiber · Phone-Dashboard]`. |
| `rule.toggle` | `battery` and `radioAwake` set a stored switch; `failover` starts or stops `phone-fleet-reconnect.timer`; `thermal` is refused. |
| `schedule.toggle` | Starts or stops one of the four known user timers. Any other unit name is refused. |
| `device.setMode` | `solo` keeps the phone out of new model plans, `shared` returns it. A phone that carries a model keeps it until the next load. |
| `llm.prompt`, `llm.stop` | Handled in the adapter through the existing `POST /api/chat` stream; `temperature` 0–2 is now accepted there. |
| `app.install`, `app.remove` | Set up a catalogue entry (`target`: a phone or `auto`, `replicas`) or remove the services made from it. |
| `container.toggle`, `.restart`, `.scale`, `.migrate`, `.update`, `.autostart`, `.remove` | The same requests an agent sends to `/api/agent/services/...`, recorded with the name `operator`. A request that cannot be done comes back as a sentence in the notice bar. |
| everything else | Answered with a notice that it is not connected yet. Nothing is changed. |

## Fit calculator

`auto_model_request` in `server.py` decides placement from the phones that are
ready right now (online, verified, eligible, not reserved, fresh memory reading):

1. If one coordinator-capable phone can hold the whole model under the planner's
   budget, the fastest such phone runs it alone.
2. Otherwise the fastest coordinator plus as few of the fastest workers as the
   memory budgets require. The layer split stays with the controller's planner.
   A forced split that put 30 of 32 layers on the coordinator was tried on
   4 December and was slower than the planner's own split (three benchmark
   timeouts against 1.41 tok/s), so no layer counts are forced.

Before deciding, `model.load` asks the collector for a detailed pass and waits
for it (`wait_for_fresh_sample`), because memory is only read on detailed passes
and a reading from before a stop would mislead the choice.

Speed is the memory throughput (`bench.gbps`) each phone measured for itself in
DistAI. A phone without that value sorts last. `GET /api/ui/autoplan?model=<file>[&ctx=<n>]`
returns the request the calculator would send and its basis; `llm.library[].fit`
carries the same in words. A tokens-per-second estimate is given only for models
of 2 GB and more (see `expected_rate`).

Known and unexplained: without explicit layer counts the controller's planner
returns the first feasible partition, which gives the coordinator a single
layer. That looked like the obvious thing to improve and was not, see above.

## Copies and balancer

A model that fits whole on several phones can run as one copy per phone. Requests are
then spread over the copies, so the phones' speeds add up for requests that arrive
together. One request alone is not faster than on the fastest phone.

- **Calculator** (`replica_candidates`): every ready phone that can coordinate, has the model
  file and holds the whole model under the planner's memory budget, fastest first. Speed is
  what the balancer measured for whole requests on that phone and model
  (`state/dashboard-replica-rates.json`); until then an estimate from the phone's memory
  benchmark, which only ranks. `GET /api/pool/plan?model=<file>` shows the result and why a
  phone was left out.
- **Start** (`POST /api/pool/start {model_id, copies?}`, or "Geteilt" on the page): refused when
  fewer than two phones fit, unless `copies` is given. A model that already runs alone is
  stopped first so its phone can join, and is loaded alone again if no copy starts.
- **Each copy** is a single-phone instance of the phone app on its API port with one request
  slot and the thread settings from `replica_pool.thread_tuning`. The app's own replica mode
  is not used: it binds eight batch threads to the four fast cores, which cost 3.1 to 6.9 s
  per request before the first token on four of six phones (0.1 s on the other two).
  With the tuned start, six simultaneous requests gave 284 tokens per second in total
  against 142 before (SmolLM2, six phones, 4 December 2026).
- **Parallel requests on one copy are not used.** Measured on the Pixel 9 Pro with Mistral 7B:
  one request 5.5 tok/s, two together 1.8 in total, four together 10.5 in total. The compute
  kernels work in blocks of four; a "one or exactly four" mode is not built.
- **Routing** (`POST /api/chat` with the id of any phone that carries a copy): the balancer
  picks the copy; nothing is sent to the client before the first token, so a copy that fails
  earlier is replaced by another without the client noticing. Requests wait in a queue while
  every copy is busy (`POOL_QUEUE_SECONDS`).
- **Health**: every 3 s. A copy that does not answer gets no new requests; after three misses,
  or when its process is gone, its running requests are cut so they can move on. A lost copy is
  released and, with "Selbstheilung" on, started again (three tries, growing pauses).
- **Ownership**: the pool holds a pinned lease (`replica_pool_ownership`) per phone under its own
  actor, separate from the distributed-model controller; a phone is never in both. After a
  restart of the service the running copies are adopted. `GET /api/pool/state` shows pool and balancer.

## Radio keepalive

DistAI holds `WIFI_MODE_FULL_LOW_LATENCY`, which Android honours only with the
screen on and the app in front. With dark displays the radios doze. While a
distributed model produces tokens (or a dashboard request holds the model lock),
`keepalive_step` runs one `ping -q -i 0.05 -w 120` per participating phone and
stops them 20 s after the work ends. Single-device runtimes are left alone.
Measurements: `../research/wifi-powersave-latency-20261204.md`.

## Phone signals (app keeper, clock cap, Bluetooth heartbeat)

Three readings the collector adds per phone. Modules: `backend/app_keeper.py`, `backend/phone_signals.py`.

- **App keeper.** A phone that answers adb while the cluster app's status port stays silent for three
  collection passes gets the worker service started again (`am start-foreground-service … worker_restore`),
  at most once per five minutes per phone, not while the phone is reserved by another job, and only while the
  page's rule "Selbstheilung" is on. Alerts: "Cluster-App auf X antwortet nicht" (with "Neustart angestoßen" or
  "Neustart fehlgeschlagen") and, for 30 minutes after the app answers again, "Cluster-App auf X war gestoppt
  und wurde neu gestartet". The rule row `failover` carries the number of starts sent and the time of the last one.
- **Clock cap.** On each detailed pass the collector reads every core's `scaling_max_freq` and
  `cpuinfo_max_freq`. Node field `clockPercent`: lowest cap as a share of that core's hardware maximum. Below
  90 % the node is `throttled`, gets the role chip "gedrosselt · Takt N %", and, if it carries a model or a
  copy, the alert "X drosselt wegen Wärme – Takt auf N %". Background: the Pixel 9 Pro capped its three model
  cores from 2.6 to 1.8 GHz within a minute of load while its thermal status was still 0 or 1. Node field
  `hot` is heat alone (thermal hold or thermal status 3 and above). The chip on a rack card reads "heiß" when
  `hot` is true and "Takt" when a node is `throttled` by a capped clock only: a phone with a dark screen caps
  its clock at 29 °C as well.
- **Bluetooth heartbeat.** Every 20 s the server reads `ble-state.json` of the agent app
  (`com.herd.phoneagent`) on each phone that answers adb and `ble-sightings.json` on the listeners. Link row
  "Bluetooth LE": "N von M gehört · K hören mit". Role chips: "Bluetooth: gehört", "Bluetooth: sendet",
  "Bluetooth: hört mit". Alert when a phone no longer answers over the WLAN while a listener heard it within
  45 s: "X antwortet nicht über WLAN, sendet aber noch per Bluetooth – das Gerät läuft".
- **Kept thread settings.** A thread setting kept from an earlier start is not used when it asks for more
  generation threads than the phone now reports fast cores for the app (`replica_pool.usable_tuning`):
  four threads pinned on three cores ran Mistral 7B at 0.29 instead of 3.5 tokens per second on the Pixel.

## Rule "Volle Leistung" (screen on, app in front) and the shell runner

Module `backend/front_keeper.py`; shell runner in `backend/replica_pool.py`.

- **Why.** On the Snapdragon phones Android holds a background app on the small cores and caps the clock while
  the screen is dark. Same model, same thread settings, 04.12.2026: REDMAGIC 6 35 → 146 tok/s, OnePlus 8 Pro
  52 → 136, Z Flip4 45 → 114 once the app was in front **when the model was loaded**. POCO and Blackview
  (MediaTek) gain nothing.
- **Rule `screenOn`** (default on, switch on the page): each detailed pass reads `mWakefulness` and the focused
  window; `front_loop` (every 15 s) brings a phone back that is dark or shows another app: stay on while charging,
  wake, dismiss keyguard, brightness manual and 1, start the cluster app. At most once per two minutes per phone;
  after three attempts in a row without success the phone rests for 30 minutes and the page says so. Before
  every model start (`model_job`, `pool_job`) all candidate phones are brought to the front first, then the
  collector reads them again.
- **Put back.** What a phone had before the first change is kept in `state/dashboard-front-keeper.json`.
  Switching the rule off puts those values back and lets the screen go dark.
- **Exceptions.** `state/dashboard-front-skip.json`, a JSON list of device ids, read on every pass. The Pixel 9
  Pro must stay on it: its panel is defective and lights white at full backlight.
- **Chips.** "Bildschirm aus · gebremst" and "App nicht vorne · gebremst" for phones the rule looks after.
- **Shell runner.** Phones listed in `state/dashboard-shell-runner.json` get their copy from the adb shell, with
  the app's own server binary on the phone's API port and one thread on each core that has at least half the
  capacity of the strongest. The process is not in the app's core group, so it needs no lit screen. Pool member
  field `runner`: `app` or `shell`. A normal model load whose plan is one such phone becomes a single copy; if it
  cannot start, the load goes through the app. A lost single copy is started again (three times in ten minutes
  at most, with "Selbstheilung" on). Measured on the Pixel with Mistral 7B: 5.6 tok/s cool against 3.5 through
  the app. On the Flip4 the shell-started server was unstable (105, then 49 tok/s), so only the Pixel is listed.

- **Other server binaries and models the planner cannot read.** `state/dashboard-shell-runner.json` may be an object:
  `{"Pixel9Pro": {"default": "/data/local/tmp/llama-server-master", "<model file>": "/data/local/tmp/<server>"}}`. Only paths
  directly under `/data/local/tmp` are accepted. A model file whose header the layer planner cannot read gets a catalogue
  entry with `whole_only`: never split, offered on shell-runner phones only, loaded as one copy in the pool; there is no
  path through the phone app for it. `state/dashboard-model-resident.json` gives the memory a model was measured to take;
  on shell-runner phones that figure decides whether it fits when the file itself is larger than the planner allows.
- **Thinking phase.** `POST /api/chat` accepts `think` (bool). Without it the rule `deepThink` decides (default off). With
  thinking off the request carries `chat_template_kwargs: {"enable_thinking": false}`; with thinking on the default
  token limit is 512 instead of 128.
- **Split by speed.** `auto_model_request` adds `layer_counts` to a split when `state/dashboard-replica-rates.json` holds
  a measured speed for every phone of it: layers in proportion to speed, at least one each, none above the phone's memory
  budget, and the planner checks the result. The coordinator is the fastest phone that holds the model file.
- **Requests in a row on a split model.** The admission check refuses a request while a phone reports thermal status 3 or
  more (code `thermal_hold`). `POST /api/chat` waits up to 30 s for that to clear before it answers 409. A 409 on a split
  model carries `reason`, the short name of the check that refused.
- **Rule `quickRoute`** ("Schnelle Weiche", default off). While one model runs as copies and another one is split, and the
  smaller file is at most 0.6 of the larger, a request addressed to either of them is judged by `question_route.classify`:
  one short plain question goes to the smaller model, everything else to the larger. `POST /api/chat` accepts `route`:
  `"auto"` applies the switch even with the rule off, `"fixed"` never reroutes. When the switch decided, the response
  carries `X-Cluster-Route` (`simple; <rule>` or `hard; <rule>`) and `X-Cluster-Model`; the page's chat says so when
  another model than the chosen one answered. The rule's counter counts requests that were moved.

## Services and the agents' interface

Since 5 December 2026 the page's Docker card, programme card and Apps tab show what `workloads.py` keeps on the phones, and every
write route accepts an agent that names itself (`X-Cluster-Actor`) in place of the page's origin. Routes, service kinds, failover
behaviour with measured times and the limits are in [AGENT-API.md](AGENT-API.md).
Page patches 11 to 14 in `build_page.py`: a service row states measured memory, a long list of phones is shortened, the service table
shows a dash for CPU, and the address of a service is the one its copies answer on (the design's sample host name is never shown).
`live.js` shows the operator's names for phones in service rows and turns them back into ids for `container.migrate` and `app.install`.

## Not built yet

Discovery of new phones from the page, Wi-Fi Direct and NFC as
radio links, and the "one or exactly four requests per copy" mode. Evaluations: `research/multipath-links-research-20261204.md`
and `research/container-runtime-research-20261204.md`.
