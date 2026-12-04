# Legacy worker thermal fallback

`thermal_policy.py` is a staged, pure decision helper for Android API 28 and
lower only. It is not connected to the service by itself and never starts a
model, changes a phone, changes a threshold, or changes Android/vendor thermal
protection.

When `dumpsys thermalservice` has no parseable Android 0–6 severity, callers
may read the existing `dumpsys hardware_properties` endpoint and call
`observe_legacy_worker_thermal`. A positive result is only a narrowly typed
legacy worker-admission signal. It always has `thermal_status=None`; it never
maps CPU, battery, or skin temperature to severity 0.

A positive result requires all of the following: API 1–28, a fresh timestamp,
complete finite CPU/Battery/Skin vectors with matching current/throttle/shutdown
lengths, and every current value at least 10 C below its label's vendor throttle
limit. Battery and skin are independent conservative guards. Any missing,
malformed, stale, future, physically implausible, or threshold-adjacent data is
a hold.

Integration must remain worker-only: do not allow a legacy fallback device to
become a coordinator/head, and retain existing identity, lease, idle, RAM,
runtime, recovery, and benchmark participant checks. Modern devices retain the
normal Android `thermal_status` path.
