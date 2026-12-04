# Phone fleet reconnect and worker recovery

The existing `phone-fleet-reconnect.timer` runs the one-shot helper on the controller host. Its service explicitly selects the pinned ADB 37 executable. Wireless rediscovery still applies to enrolled identities; the additional worker recovery is disabled unless a physical identity is explicitly selected in the private policy.

Runtime root: `/home/cluster/.local/share/phone-cluster/`.

- `state/reconnect-worker-recovery-policy.json`: `devices` is keyed by physical serial, with the exact `model` and `worker_recovery: true`. The currently verified entry is REDMAGIC serial `<serial>`, model `NX669J`. The code does not hardcode a device count or that serial.
- `state/reconnect-status.json`: current rediscovery and per-slot `worker_recovery.outcome`. `process_seen` proves a Java process was observed; `attempted_not_confirmed` proves only a launch attempt. Neither is proof of an inference worker or model.
- `state/reconnect-worker-recovery.json`: durable attempt count and `next_after`, written before dispatch. At most one launch is attempted in each iteration, with bounded cooldowns.

Recovery requires a verified binding, no active or uncertain device lease, a stopped/unconfigured model controller with no actor or participant IDs, or a well-formed active controller whose verified participant slots and bound physical serials exclude this target, exact persisted `worker_desired=true`, an absent Java app process, and unambiguously off physical panels. It uses the protected `com.distai.app/.NodeService` foreground-service restore action and releases its own lease. A live but unhealthy Java process is left for diagnosis. No process is force-stopped, and no model, coordinator, or router is started.

An explicit worker stop persists `worker_desired=false` and prevents recovery. An active/uncertain lease also prevents recovery. A stopped model controller alone is not an instruction to disable an otherwise desired idle worker.

A package-update canary observed automatic recovery after about 27 seconds, followed by worker=true, zero worker clients, and physical display OFF. This requires an already reachable authorized ADB transport. It does not prove recovery after a full reboot, loss of wireless ADB, a powered-off phone, or every future OEM failure. No OEM provider permission, root access, or security setting was bypassed.

The protected foreground-service `worker_restore` path is the recovery mechanism; it does not use activity/SLEEP control. Explicit stops always win, including persisted `worker_desired=false` and Android force-stopped state. DUMP is a privileged whole-Service boundary: only the intended NodeService export is available and unprivileged DUMP denial is expected.

For explicitly opted-in control recovery, Herd and Tailscale keep separate durable backoff. Each app's backoff resets after at least 120 seconds of repeated process presence observations with gaps no greater than 90 seconds; absent, unknown, offline, leased, or otherwise ineligible observations interrupt the sequence. Presence does not prove Herd guard readiness or a Tailnet connection.

An active controller permits recovery only for devices outside its validated assignment and binding sets. Claiming, starting, stopping, uncertain, malformed, duplicate or ambiguous controller state blocks recovery; the target and controller gates are rechecked after claiming.
