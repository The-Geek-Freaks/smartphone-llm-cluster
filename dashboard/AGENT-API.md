# The agents' interface to the phone cluster

Everything an agent needs to run the rack: the phones themselves (shell, apps, files), the
models (load, split, copies, chat), and services on the phones (apps, Linux processes,
container images, tools) with copies and failover. Built on 5 December 2026.

## Where it answers

Two programs on the controller answer the same paths. Either one is enough.

| Address | Program | Reachable from |
|---|---|---|
| `http://192.168.1.10:47832` | dashboard (`phone-dashboard.service`) | home network, controller |
| `http://100.64.0.10:47832` | dashboard | tailnet |
| `http://100.64.0.10:47833` | agent interface (`phone-agent-api.service`) | tailnet, controller |
| `http://192.168.1.10:47833` | agent interface | controller only, until the firewall rule for this port exists |

- The dashboard answers `/api/agent/...` itself and has the model routes.
- The agent interface answers `/api/agent/...` itself and passes every other `/api/...`
  request on to the dashboard. When the dashboard is down it says
  `{"error": "dashboard_down"}` for those and keeps everything under `/api/agent` working.
- With both down, `phone-cluster --direct ...` on the controller still works (below).
- Neither program listens on `127.0.0.1`. On the controller itself use the home or the
  tailnet address too.

**Who you are.** Send the header `X-Cluster-Actor: <name>` with every request. Known names:
`jarvis`, `codex`, `pricebot`, `helper`, `claude-desktop`, `hermes`, `operator`
(`state/agent-actors.json` replaces the list when it exists). The name is a label for the
journal and for coordination, as in the fleet tool and in Herdr. It is not a secret: the
network belongs to the operator. A request with an `Origin` header (a web page) is refused.
Without a known name the answer is `401` with a hint.

`GET /api/agent` lists every route with one line each. Start there when in doubt.

## The command line

`phone-cluster` is one Python file (`dashboard/backend/cluster_cli.py`, standard library
only). It tries the addresses in order and skips one that takes no connection within three
seconds. On the controller it is `~/.local/bin/phone-cluster`.

```sh
export PHONE_CLUSTER_ACTOR=jarvis            # or --actor, or ~/.config/phone-cluster/actor
phone-cluster status                          # who answered, is the dashboard up
phone-cluster phones --live                   # state, free memory, battery, temperature
phone-cluster shell LGV30 'getprop ro.product.model'
phone-cluster linux Phone09 'apk add jq && jq --version'
phone-cluster catalog                         # ready-made services
phone-cluster catalog-install whoami --replicas 2
phone-cluster services                        # what runs where, with addresses
phone-cluster logs whoami
phone-cluster move whoami Blackview LGV30
phone-cluster models                          # loaded models and the library
phone-cluster chat --model smol 'Name three colors.'
phone-cluster api GET /api/ui/snapshot        # any route
```

`PHONE_CLUSTER_URLS` (comma separated) replaces the address list. Machines outside the home
network set it to the two tailnet addresses.

In Git Bash on Windows a path such as `/data/local/tmp` in an argument is rewritten by the
shell; put `MSYS_NO_PATHCONV=1` in front of the command or use PowerShell.

## Phones

| Method and path | What it does |
|---|---|
| `GET /api/agent/devices[?live=1]` | all slots: `online`/`offline`/`empty`, `never_wake`, `arch`, `linux_roots`, `linux_clock`, `linux` (`alpine`, `alpine-3.12` or `busybox`), `toolbox`, services on it. `live=1` adds model, Android version, free memory, battery, temperature, free storage, read now |
| `GET /api/agent/devices/{phone}` | one phone, read now |
| `POST .../shell` `{"cmd": "...", "timeout": 30}` | a command as the adb shell user. Answer: `exit`, `output`, `truncated`. Timeout 1 to 300 s |
| `POST .../linux` `{"cmd": "...", "timeout": 60}` | a command in the phone's Linux environment: an Alpine toolbox where `apk add` works (the first call builds it), or busybox where the phone cannot run a Linux root (the answer then carries `"environment": "busybox"`) |
| `GET .../apps[?all=1]` | installed packages |
| `POST .../apps` `{"file": "<upload id>"}` or `{"path": "apk/Name.apk"}` | install an APK (`adb install -r`) |
| `POST .../apps/{package}/start` | `{}` launcher, `{"component": "pkg/.Cls"}` activity, `{"component": "...", "service": true}` service |
| `POST .../apps/{package}/stop`, `DELETE .../apps/{package}` | force-stop, uninstall. The cluster app, the agent app, Termux, Tailscale and system packages need `{"force": true}` or `?force=1` |
| `GET .../logcat?lines=200` | newest log lines (up to 2000) |
| `GET .../file?path=/...`, `PUT .../file?path=/...` | download (up to 32 MB) and upload |
| `POST .../screen` `{"on": false}` | display off; on is refused for never-wake phones |
| `POST .../probe` | put the runtime on the phone again and test what works there |

Two rules stand in front of every command. They protect against accidents; the text of the
command is matched, nothing more.

1. **No restart, no cut link.** `reboot`, `svc power reboot|shutdown`, switching Wi-Fi or
   adb off, airplane mode: refused with `would_restart_or_cut_remote_access`. A phone that
   restarts comes back without wireless debugging and nobody can reach it remotely.
2. **The Pixel's screen stays dark.** Phones in `state/never-wake.json` get no command that
   switches the display on (`screen_must_stay_off`). Its panel is defective and lights up
   full white. Starting an activity there is refused too; a service is fine.

Phone names are the fleet slot names (`Pixel9Pro`, `OnePlus8Pro`, `Flip4`, `LGV30`,
`Blackview`, `Phone06` = Galaxy M13, `Phone07` = REDMAGIC, `Phone08` = POCO, `Phone09` = ZTE).

## Services on the phones

A service is something that keeps running. For a single command use `shell` or `linux`.

| Kind | What it is | Works on |
|---|---|---|
| `container` | a container image, fetched from its registry on the controller, flattened and run on the phone under proot | phones with `linux_roots: true` |
| `process` | a command as the adb shell user in the service's own folder, with files you uploaded. `busybox` is on the path | every phone |
| `app` | an APK on named phones, optionally started and watched | every phone |
| `program` | packages in the Linux toolbox of every phone that can run one (`apk add`) | phones with `linux_roots` true |

Create with `POST /api/agent/services`:

```json
{"id": "whoami", "kind": "container", "image": "traefik/whoami:v1.10",
 "command": ["--port", "8088"], "port": 8088, "replicas": 2,
 "health": {"type": "http", "path": "/health"}, "ramMb": 32}
```

```json
{"id": "ticker", "kind": "process", "command": ["sh", "ticker.sh"],
 "files": [{"file": "1c1cc83bd3c45959-ticker.sh", "dest": "ticker.sh", "mode": "755"}],
 "hosts": ["Phone06"]}
```

```json
{"id": "tools", "kind": "program", "packages": ["curl", "jq"]}
```

```json
{"id": "agent", "kind": "app", "apk": "apk/HerdPhoneAgent-v9-debug.apk",
 "package": "com.herd.phoneagent", "hosts": ["LGV30"],
 "start": {"type": "service", "component": "com.herd.phoneagent/.BleHeartbeatService"}}
```

Fields: `id` (lower case, digits, dashes), `name`, `kind`, `image`, `command` (list, or one
string run by `sh -c`), `entrypoint` (list; `[]` drops the image's), `env`, `files`
(`file` = upload id, `dest`, `mode` 644 or 755), `workdir`, `port` (1024 to 65535),
`health` (`process`, `tcp` or `http` with `path` and `grace` seconds; default `tcp` when a
port is given), `replicas` (1 to 8), `hosts` (`"auto"` or a list of phones), `exclude`,
`ramMb`, `autostart`, `desc`. Uploads: `PUT /api/agent/files/{name}` with the file as the
body; the answer holds the id.

Afterwards: `GET /api/agent/services[/{id}]` (copies per phone with state, pid, memory,
last error, `addresses` such as `{"LGV30": "192.168.1.x:6379"}`), `POST .../start`,
`stop`, `restart`, `update` (fetch the image again), `scale` `{"replicas": n}`, `move`
`{"from": "A", "to": "B"}`, `autostart` `{"on": true}`, `GET .../logs?phone=X&lines=100`,
`DELETE .../{id}[?force=1]`. Changes are requests: the answer is `202`, the work happens
within seconds, `GET /api/agent/tasks` and the service's `events` say how it went.

### What looks after them

A loop in each of the two programs compares what should run with what the phones report,
every 20 seconds and at once after a request. A file lock lets only one of them act at a
time; if that one stops, the other continues by itself.

- **Process ended:** seen at the next look, started again after 15 s, then 30, 60, up to
  300 s between tries. Measured: back after about 30 s.
- **Port does not answer** (after the grace time): the copy is stopped and started again.
- **Phone gone:** after 120 s without contact its copies count as lost. A service that
  chooses its phones itself (`"hosts": "auto"`) gets a replacement on another phone in the
  same round. Measured: replacement running 123 s after the link was cut. When the phone
  returns, what was left there is removed (measured: 11 s after return). A service with
  named phones waits for its phone.
- **Five failed starts on one phone:** another phone is tried, if one can take it.
- **Nothing runs unseen:** what a round plans is written into the state before a phone is
  touched, so a copy started just before a program stops is taken over by the next round.
  A service folder on a phone that no service claims (after a forced removal while the
  phone was away) is removed when it is still unclaimed five minutes later.
- **Choosing a phone:** online, able to run the kind, enough free memory (`ramMb` plus
  300 MB), port not already in use there, not excluded. Preferred: phones that carry no
  model, then fewest services, then most free memory.

### Limits you will meet

- **This is not Docker.** No phone is rooted. A container shares the phone's network and
  process table; there are no memory or CPU limits; ports below 1024 cannot be opened; the
  image runs as a pretended root. The image's entry point, command, environment and working
  directory are used. `/data` inside is the service's own folder on the phone and survives
  restarts and updates, but does not move with the service to another phone.
- **Port 8080** is the model server's port on phones that carry a model. A service that
  wants it lands on phones without a model, or fails where it was pinned.
- **Flip4:** One UI 7 refuses what proot needs (`linux_roots: false`): no containers and no packages there.
  `linux` runs in a busybox environment instead (sh, wget, nc, awk, sed, tar, vi and some 300 more tools,
  a folder of its own, no package manager). Packages would need a way into the Termux app on that phone.
- **Galaxy M13 (`Phone06`, 32 bit):** current Linux programs read a nonsense clock there (year 1900,
  `linux_clock: false`). Its toolbox is therefore Alpine 3.12, the last release with the old 32-bit clock:
  time, `apk add` and HTTPS work, the packages are from 2020 to 2022. A container image with a current
  libc still reads the wrong time there, so containers go to other phones first.
- **Images:** from any registry with the standard interface, for `linux/arm64` (and
  `linux/arm/v7` on 32-bit phones), up to 1 GB compressed. Layers packed with zstd are refused.
- **Stopping** a container sends TERM to its process group, then KILL after six seconds.

## Ready-made services

`GET /api/agent/catalog` lists them with `available` / `installing` / `installed`;
`POST /api/agent/catalog/{id}/install` `{"target": "auto" | "<phone>", "replicas": 1}`;
`POST /api/agent/catalog/{id}/remove`. Shipped: `whoami`, `redis`, `nginx` (containers),
`netz-werkzeuge`, `python`, `ffmpeg`, `rclone` (programs). Checked on real phones:
`whoami`, `redis`, `nginx`, `netz-werkzeuge`. `POST /api/agent/catalog` adds an entry:
`{"id", "name", "category", "desc", "spec": {...service fields without id...}}`.

## Models and chat

These are the dashboard's own routes. They now accept an agent's name in place of the
page's origin, with `Content-Type: application/json`.

| Method and path | What it does |
|---|---|
| `GET /api/ui/snapshot` | everything the page shows: phones, loaded models, library with a "fits" verdict, rules, load balancer, services, tasks |
| `GET /api/cluster/state`, `GET /api/pool/state` | the split model, the whole copies |
| `POST /api/chat` `{"device_id": "<first phone of the model>", "messages": [...], "max_tokens": 128}` | one answer as JSON; with `Accept: text/event-stream` a stream. Optional: `temperature`, `think`, `route` (`auto`/`fixed`) |
| `POST /api/ui/action` `{"type": ..., "payload": {...}}` | `model.load` / `model.unload` `{"id": "<file>.gguf"}`, `model.setMode` `{"id", "mode"}`, `lb.setStrategy`, `rule.toggle` `{"id", "on"}`, `schedule.toggle`, `device.setMode`, `device.failTest`, `herdr.send`, and the service clicks `app.install`, `container.*` |
| `POST /api/pool/start` `{"model_id": "<file>.gguf", "copies": 3}`, `/api/pool/stop` | whole copies on several phones |
| `POST /api/cluster/plan`, `/start`, `/stop`, `/recover` | the split, by hand |

A `409` on chat carries a `reason` (`thermal_hold`, `busy`, ...). One request per copy at a
time; a split model answers one request at a time.

## When something is down

| Seen | Do |
|---|---|
| one address does not connect | nothing; `phone-cluster` takes the next. By hand: the other port, or the tailnet address |
| `dashboard_down` on a model route | `POST /api/agent/control/dashboard/restart` (any address of the agent interface), wait ten seconds |
| the agent interface does not answer | use the dashboard's address; `POST /api/agent/control/agent-api/restart` there |
| nothing answers | on the controller: `phone-cluster --direct status`, `--direct services`, `--direct shell ...`, `--direct reconcile`; then `systemctl --user start phone-dashboard.service phone-agent-api.service` |

Measured on 5 December 2026: each program stopped in turn, then both; phones stayed
controllable every time, the split model stayed loaded, services kept running.

## Where things are

| | |
|---|---|
| code | `dashboard/backend/`: `agent_api.py` (routes), `phone_exec.py` (commands to a phone), `workloads.py` (services), `oci_image.py` (images), `agent_service.py` (second program), `cluster_cli.py` (command line) |
| state | `state/workloads.json` (services, what each phone can do, tasks), `state/journal.jsonl` (who did what; `GET /api/agent/journal`) |
| controller | `workloads/runtime/<arch>/` (proot, two libraries, static busybox, built by `workloads/fetch_runtime.sh` from the Termux and Alpine package archives with pinned checksums), `workloads/images/` (flattened images), `workloads/files/` (uploads) |
| phone | `/data/local/tmp/cluster/rt` (runtime), `/data/local/tmp/cluster/wl/<id>` (`rootfs`, `vol`, `files`, `run.sh`, `log`, `pid`), `/data/local/tmp/cluster/toolbox` |
| catalogue | `dashboard/backend/workload-catalog.json`, plus entries agents added (in the state file) |
| tests | `test_phone_exec`, `test_oci_image`, `test_workloads`, `test_agent_api`, `test_agent_service`, `test_server_agent`, `test_cluster_cli` |
