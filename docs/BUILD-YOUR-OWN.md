# Build your own phone cluster

This is the order we would do it in again. Each step ends with a check, so
you know it worked before you go on. Commands run on the controller unless
it says otherwise.

Addresses in the examples: the controller is `192.168.1.10`, phones are
`192.168.1.23` and up. Use your own.

## 1. What you need

- **Phones.** Two or more, 64-bit ARM, Android 9 or newer, 4 GB of memory
  or more. More memory matters more than a new chip. What we run:
  [HARDWARE](HARDWARE.md).
- **A controller.** Any Linux machine that is always on: a Raspberry Pi, a
  small VM, a NAS with a shell. Python 3.11 or newer, Android platform-tools
  (`adb`), nothing else. It runs no model.
- **One network.** Controller and phones on the same Wi-Fi or LAN, 5 GHz if
  you can. The phones talk to each other directly when a model is split.
- **Power and a safe place.** A USB charger with enough ports, a surface
  that does not burn, and air around the phones. See "Before you build
  this" in the [README](../README.md).

## 2. The controller

    git clone https://github.com/The-Geek-Freaks/smartphone-llm-cluster ~/.local/share/phone-cluster
    cd ~/.local/share/phone-cluster
    mkdir -p state models
    cp state-template/registry.json state/registry.json
    chmod 700 state

`~/.local/share/phone-cluster` is the default root. Another place works
when you set `PHONE_CLUSTER_ROOT` for the dashboard and pass `--registry`
to the fleet tool. `state/` holds the registry, the phones' identities and
lease tokens: keep it private.

Check: the offline tests pass.

    (cd dashboard/backend && python3 -B -m unittest discover -p 'test_*.py')
    (cd fleet && python3 -B -m unittest test_fleet)

## 3. Prepare each phone

On the phone:

1. Settings, About phone, tap the build number seven times. Developer
   options appear.
2. Developer options: switch on **Wireless debugging** (Android 11 and
   newer) or **USB debugging** (older).
3. Battery settings: take the cluster app out of battery optimisation once
   it is installed (step 5).
4. If the phone has a charge limit (Samsung "Protect battery", Pixel
   "Limit to 80 %"), switch it on.

Screen, brightness and the app in front are handled by the dashboard later;
leave them alone.

Connect it:

- **Android 11 and newer.** Wireless debugging, "Pair device with pairing
  code". The phone shows an address and a code.

      adb pair 192.168.1.23:37011
      adb connect 192.168.1.23:39541     # the address on the main Wireless debugging screen

- **Android 9 and 10.** Plug in USB once, accept the prompt on the phone, then

      adb -s <usb serial> tcpip 5555
      adb connect 192.168.1.24:5555

  This setting is gone after the phone restarts. You plug it in again then.

Check: `adb devices` lists the phone as `device`, not `unauthorized`.

## 4. Enrol the phones

The registry gives every phone a slot name and binds the slot to the
phone's serial number and model. From then on the tools refuse to act when
another device answers at that address.

    alias fleet='python3 ~/.local/share/phone-cluster/fleet/fleet.py --registry ~/.local/share/phone-cluster/state/registry.json'
    fleet discover
    fleet add Phone01
    fleet enroll Phone01 192.168.1.23:39541
    fleet status Phone01

The template registry already has five empty slots with our phones' names.
Use them, or add your own with `fleet add`.

Wireless debugging on Android 11 and newer picks a new port when it
reconnects. `reconnect/` holds a timer that finds an enrolled phone again
and rebinds its slot; by hand it is `fleet rebind Phone01 <new address>`.

    mkdir -p ~/.config/systemd/user
    cp reconnect/phone-fleet-reconnect.service reconnect/phone-fleet-reconnect.timer ~/.config/systemd/user/
    systemctl --user daemon-reload && systemctl --user enable --now phone-fleet-reconnect.timer

Check: `fleet status Phone01` prints model, Android API level, ABI, memory,
storage, battery and thermal state.

## 5. Install the apps

**DistAI with our patch** is required. Take
`DistAI-cluster-v0.1.0-debug.apk` from the
[release](https://github.com/The-Geek-Freaks/smartphone-llm-cluster/releases/latest)
and check it against `SHA256SUMS` there, or build it as described in
[distai/README.md](../distai/README.md). Then

    fleet install Phone01 DistAI-cluster-v0.1.0-debug.apk --replace

The release APK is a debug build signed with our debug key. If another
build of DistAI is on the phone, uninstall that first; what that means is
in [distai/README.md](../distai/README.md).

Open the app once on the phone. It starts a foreground service with the
RPC worker (port 50052) and a status page (port 50053). Take it out of
battery optimisation now.

**The agent app** ([phone-agent/](../phone-agent/README.md)) is optional.
It sends a Bluetooth heartbeat, so the dashboard still sees a phone that
has lost wireless debugging, and it can open a Wi-Fi Direct group. It is
in the same release as `HerdPhoneAgent-v9-debug.apk`; to build it, run
`./gradlew assembleDebug` in `phone-agent/`. Roll it out with
`phone-agent/ops/ble_rollout.sh`. The app can do more than the heartbeat
(sensors, screen control through Android's accessibility service once you
switch that on by hand): read its README before you install it.

Check: the phone answers.

    curl -s http://192.168.1.23:50053/status

`"worker": true` is what you want.

## 6. First model: copies

Start with the 100 MB test model. It proves the whole path in minutes.

    curl -L -o models/SmolLM2-135M-Instruct-Q4_K_M.gguf \
      https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF/resolve/09816acd5d99df7be770d85ea30822623dab342c/SmolLM2-135M-Instruct-Q4_K_M.gguf
    for phone in 192.168.1.23:39541 192.168.1.24:5555; do
      adb -s $phone push models/SmolLM2-135M-Instruct-Q4_K_M.gguf \
          /storage/emulated/0/Android/data/com.distai.app/files/models/
    done

Start the dashboard on the controller's own address:

    DASHBOARD_BIND=192.168.1.10 DASHBOARD_HOSTS=192.168.1.10:47832 DASHBOARD_PEERS=192.168.1.0/24 \
        python3 -B dashboard/backend/server.py

| Variable | Meaning |
|---|---|
| `DASHBOARD_BIND` | addresses to listen on, comma-separated, private addresses only |
| `DASHBOARD_HOSTS` | the `host:port` values a browser may use; anything else is refused |
| `DASHBOARD_PEERS` | networks that may connect |
| `DASHBOARD_PORT` | port, default 47832 |
| `PHONE_CLUSTER_ROOT` | root folder, default `~/.local/share/phone-cluster` |

Open `http://192.168.1.10:47832/`. After about a minute the phones show up
in the rack with load, temperature and battery. In "LLMs" pick the model
and press "Geteilt": every phone that holds the file starts a copy.

Check: ask something in the chat ("LLM-Studio"), then five things at once:

    export CLUSTER_DASHBOARD=http://192.168.1.10:47832
    python3 -B benchmark/tools/pool_load.py Phone01 5 20      # any phone with a copy, 5 at once, 20 requests

The balancer panel shows the share of each phone.

To run the dashboard as a service, edit the root folder, the bind address
and the script path in `dashboard/backend/phone-dashboard.service`, add
`Environment=` lines for `DASHBOARD_HOSTS` and `DASHBOARD_PEERS`, and
install it like the timer above.

## 7. Second model: a split

Fetch a model that no single phone of yours can hold comfortably, put it
in `models/` and push it to **one** phone: the one that shall lead. The
workers need no file.

In the dashboard pick the model and press load. The planner reads the
layer sizes from the file, takes the lead phone and adds the fewest fast
workers that give enough memory (60 % of the free memory of the lead
phone, 50 % of each worker's). When the copies table holds a measured
speed for every phone in the plan, faster phones get more layers.

Check: the model card shows the layers per phone, and

    python3 -B benchmark/tools/split_chat.py 3

answers three requests and prints the speed.

A split and copies of another model can run side by side on different
phones. With a small model as copies and a large one split, the rule
"Schnelle Weiche" sends short plain questions to the small one.

## 8. Make it fast

In the order of what it bought us ([FINDINGS](FINDINGS.md) has the numbers):

1. **Rule "Volle Leistung" on.** It keeps the screen on at the lowest
   brightness and the app in front, also before every model start.
   Phones that gain nothing or must stay dark go into
   `state/dashboard-front-skip.json`, a JSON list of slot names. A phone
   whose screen must never be switched on goes into
   `state/never-wake.json` as well.
2. **Never more threads than pinned cores.** The patched app does this
   itself. If a phone is suddenly ten times slower, read the server's
   `-t`, its CPU mask and `Cpus_allowed_list`:
   `benchmark/tools/phone_probe.sh`.
3. **Rule "Funk wachhalten" on** for split models: a light stream of
   packets from the controller keeps the phones' Wi-Fi out of power save.
4. **Cool the phones.** A fan across the rack is the cheapest speed-up
   left. Without it, plan with half the cool speed.
5. **Fewer, faster phones for a split.** Every phone in the chain adds a
   network hop per token.

## 9. Shell runner (advanced)

On some phones the app's CPU group excludes the fastest cores whatever you
do, or the screen must stay dark. For such a phone the dashboard can start
the model server from the adb shell instead of inside the app:

1. Copy the server binary to the phone and make it executable. It is
   `lib/arm64-v8a/libllamaserver_<variant>.so` inside the APK (an APK is a
   ZIP file), or `app/src/main/jniLibs/arm64-v8a/` in a DistAI source tree.

       adb -s <phone> push libllamaserver_v86.so /data/local/tmp/llama-server
       adb -s <phone> shell chmod 755 /data/local/tmp/llama-server

2. Name the phone in `state/dashboard-shell-runner.json`:

       {"Phone01": {"default": "/data/local/tmp/llama-server"}}

   A model file name as key selects another binary for that model. Only
   paths directly under `/data/local/tmp` are accepted.

Copies on that phone are then started with their threads pinned to the
fast cores. On our Pixel 9 Pro that was 5.6 instead of 3.5 tokens per
second. On our Flip4 the same trick was unstable (105 tokens per second on
the first probe, 49 on the next two), so measure before you keep it. The
dashboard starts a lost single copy again. Whether a shell-started server
survives a drop of the adb connection is not tested.

## 10. Tools

All in `benchmark/tools/`. The Python tools that talk to the dashboard read
`CLUSTER_DASHBOARD`; the shell scripts take a phone's adb address.

| Tool | Use |
|---|---|
| `dash.py state` / `action` / `get` / `post` | talk to the dashboard from a shell |
| `pool_load.py` | load test over the copies |
| `split_chat.py` | time requests through a split model, show why one was refused |
| `split_worker_watch.py` | what the workers report during and after a request |
| `route_probe.py` | check the question switch |
| `batch.py PROMPTS OUT.jsonl` | answer a file of prompts through the copies, resumable |
| `phone_probe.sh` | threads, cores, clock caps and temperature of the model server on one phone |
| `../model_eval.py` | twelve checkable tasks for a model on one phone |

## 11. When something does not work

| What you see | What it usually is |
|---|---|
| Phone missing in the rack | wireless debugging off or a new port: `adb devices`, then the reconnect timer or `fleet rebind` |
| "Cluster-App auf … antwortet nicht" | the cluster app was stopped by Android; the dashboard starts it again after three silent passes, or open it by hand |
| A model is not offered for a phone | the file is not on that phone, or its free memory is too small right now |
| Chat answers 409 | read `reason` in the answer: `thermal_hold` (a phone is too warm, it waits up to 30 s by itself), `worker_unavailable`, `generation_busy` |
| Split loads, but every worker says "unconfirmed" | the phone app was built without the native step, see [distai/README.md](../distai/README.md) |
| A phone is ten times slower than yesterday | thread count above the pinned cores, or heat: `phone_probe.sh` |
| "Takt" chip on a phone | its clock is capped, usually because the screen is dark; "heiß" means heat |
| "… antwortet nicht über WLAN, sendet aber noch per Bluetooth" | the phone is on and near, but off the Wi-Fi or without wireless debugging: look at the phone |

More detail per part is in the folder READMEs and in
[dashboard/PAGE-CONTRACT.md](../dashboard/PAGE-CONTRACT.md).
