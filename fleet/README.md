# Phone fleet CLI

Python 3.11 standard-library ADB client for Windows or Linux, intended to run centrally on the controller host over authenticated SSH. Requires Android platform-tools (`adb`) on that machine. No HTTP service. Enable USB debugging and accept authorization on each phone. Network ADB must be configured and secured separately. SSH controls remote access; `--actor` is an audit label, not authentication.

The registry defaults to `~/.phone-fleet/registry.json` (override with `--registry` or `PHONE_FLEET_REGISTRY`). The initial Pixel9Pro, OnePlus8Pro, Flip4, LGV30 and Blackview slots are pending; no serials are assumed. Add unlimited named slots. Registry and journal live beside each other; protect this directory with OS permissions. A per-physical-serial OS lock is held for an entire command, allowing different devices to run concurrently among CLI processes sharing the same registry directory. Other ADB clients do not honor these locks. Journal records only timestamp, actor label, slot, action and accepted/failed status, never command arguments or text. It is not a security audit log.

```sh
python3 fleet.py discover
python3 fleet.py add SparePhone
python3 fleet.py enroll Pixel9Pro SERIAL_FROM_DISCOVER
python3 fleet.py slots
python3 fleet.py status Pixel9Pro
python3 fleet.py screenshot Pixel9Pro screen.png
python3 fleet.py ui Pixel9Pro hierarchy.xml
python3 fleet.py tap Pixel9Pro 500 700
python3 fleet.py swipe Pixel9Pro 500 900 500 200 400
python3 fleet.py keyevent Pixel9Pro KEYCODE_HOME
python3 fleet.py text Pixel9Pro hello
python3 fleet.py screen-off Pixel9Pro
python3 fleet.py screen-on Pixel9Pro
python3 fleet.py apps Pixel9Pro
python3 fleet.py install Pixel9Pro /path/app.apk --replace
python3 fleet.py force-stop Pixel9Pro org.example.app
python3 fleet.py logcat Pixel9Pro --lines 200
python3 fleet.py sensor-list Pixel9Pro
python3 fleet.py sensor-sample Pixel9Pro 1 1000
python3 fleet.py shell Pixel9Pro -- getprop ro.build.version.release
```

On Windows use `python fleet.py ...` with Python 3.11. Point `--adb` at the platform-tools executable if it is not on PATH. `--timeout` bounds each ADB invocation in seconds. From a workstation call the CLI on the controller host using authenticated SSH; APK and output paths must exist on the controller host. Consult `--help` and subcommand help.

`discover` reports ADB states including unauthorized/offline; only state `device` can be enrolled. `status` runs separate read-only Android commands for model, SDK, ABI, memory, storage, battery and thermal information and reports per-query failures; model, SDK, ABI and memory are required. Sensor commands require the separately installed debug-compatible `com.herd.phoneagent` companion and its `run-as` private-file interface. They read the matching private request-specific result file and wait up to 15 seconds for its matching request ID and terminal result; sensor sample durations are 1–10000 ms. `apps` lists third-party packages. `install --replace` uses ADB `-r`, preserving app data under Android's package/signature rules. Convenience force-stop rejects known system/control namespaces. Explicit `shell` is an unrestricted power tool, and Android still enforces shell permissions. There is no default uninstall or wipe command. Input text is subject to Android `input text` limitations and is not suitable for arbitrary Unicode or secret entry. An accepted ADB command does not prove a UI action or resulting state; inspect the device for confirmation. ADB operations require a reachable authorized device and may vary by vendor/version.

Run offline tests with `python -B -m unittest -v test_fleet` from this directory. Tests use mocks and temporary directories, not phones. Architecture is `fleet` (commands) -> `adb` (transport) -> `registry` (validation), with `fleet` also using `registry` (persistent state and locks).

## Multi-step reservations

For a screenshot/think/tap workflow, reserve a device before the first operation and retain the returned token securely:

```sh
python3 fleet.py --actor hermes claim Pixel9Pro --ttl 600
# Set PHONE_FLEET_LEASE_TOKEN to the returned token for subsequent commands.
python3 fleet.py --actor hermes screenshot Pixel9Pro screen.png
python3 fleet.py --actor hermes tap Pixel9Pro 500 700
python3 fleet.py --actor hermes release Pixel9Pro
```

`--lease-token` is also available, but an environment variable avoids exposing tokens in process command lines. The actor label and random token must match. TTL is 1–86400 seconds; expired reservations are removed automatically on the next access. Choose a TTL long enough for the workflow; no automatic renewal is provided. A per-physical-device operating-system lock is also held for each command, so even if a lease expires mid-command the next command waits for it to finish. Lock acquisition times out after 30 seconds. Registry files include lease tokens; restrict directory access. Reservations and locks coordinate only CLI processes using the same registry directory, not direct ADB commands or processes using another registry directory.

Status reports optional per-query errors; model, SDK, ABI and memory must be nonempty for success. Convenience force-stop confirms third-party and system package lists, resolves the current launcher and input method, and rejects known connectivity, management and cluster package names. Name-based protection is not exhaustive. UI hierarchy export uses a unique temporary device path and removes it afterward.


Journal write failures produce a warning without changing a completed device action into a failure. UI temporary-file cleanup failures are reported separately. Screenshots are checked for PNG chunk framing, dimensions, data and checksums before saving.


## Physical identity and transport changes

Enrollment reads `ro.serialno` (falling back to `ro.boot.serialno`) and `ro.product.model`. It fails closed when the identity is unavailable. The registry remains a slot-to-transport map; `identities.json` alongside it stores the physical identity, and `registry.backup.json` stores the previous registry when changing a binding. Protect all files with OS permissions. Enrolled legacy slots without an identity cannot run actions; the slot must be re-enrolled to establish one.

USB and Wi-Fi transports with the same physical serial cannot be enrolled in separate slots. When an authenticated device reconnects at a different ADB endpoint, explicitly run `python3 fleet.py rebind Pixel9Pro NEW_ADB_SERIAL`; the queried physical serial and model must match. Rebinding respects the existing physical-device lease: provide its owner actor and token if reserved. Lock and lease keys follow the physical serial across transport changes. Discovery lists candidates but never enrolls or connects any device automatically. Android devices that do not expose a stable serial through these properties cannot be safely enrolled by this tool.

A backend can pin a lease when completion is uncertain using `Registry.mark_uncertain(serial, actor, token, reason)` while holding that device's lock. A pinned lease does not expire automatically, even after its TTL; it continues to block other actors. After the operator or backend has confirmed that the runtime is idle, the matching actor and token can release it through `Registry.release`. No manual filesystem deletion is needed. Ordinary unpinned leases still expire normally.

To avoid a crash gap between claiming and pinning, a backend can create the lease already pinned with `Registry.claim(serial, actor, ttl, uncertain_reason="reason")` under the device lock.

## Explicit accessibility control

When the user has enabled Herd Phone Agent's Accessibility service, `control-tap NAME X Y`, `control-swipe NAME X1 Y1 X2 Y2 DURATION_MS`, `control-text NAME TEXT`, `control-home NAME`, `control-back NAME`, and `control-screenshot NAME OUTPUT.png` use the DUMP-protected on-device service. Normal `tap`, `swipe`, `text`, `keyevent` and `screenshot` remain unchanged and never silently fall back. The caller must hold the same physical-device lease; every command retains the usual lock and identity checks. Requests use a random ID and poll at most 10 seconds for a matching terminal result. Screenshots require Android 11+, are validated as PNG, and remain subject to Android protected-window rules. Timeout, disabled accessibility, denied gestures, and unsupported screenshots are errors; successful dispatch alone does not prove a desired screen outcome. Text replaces the focused editable field, password-classified fields are refused, and metadata supplied by other apps can be inaccurate. Do not send secrets as command-line text because process arguments may be visible; journal does not record text or screenshots. Coordinate bounds are checked on the actual device display by the agent. User must grant/revoke the accessibility service through Android settings.
