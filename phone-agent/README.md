# Herd Phone Agent

Debug-only, rootless sensor enumeration and bounded foreground sampling. Build with Android SDK 36, build-tools 36, JDK 17+ and `gradlew.bat --offline assembleDebug` when the declared Android Gradle plugin is cached. The Gradle wrapper is copied from the adjacent DistAi project; the app source is original for this agent.

Install the debug APK separately. Start a request with a unique ID:

```
adb shell am start -n com.herd.phoneagent/.MainActivity --es herd_action list_sensors --es request_id example-1
adb shell am start -n com.herd.phoneagent/.MainActivity --es herd_action sample_sensor --es request_id example-2 --ei sensor_type 1 --ei duration_ms 1000
adb exec-out run-as com.herd.phoneagent cat files/herd/example-2.json
```

Each request ID must be unique and consist of 1–64 ASCII letters, digits, hyphens or underscores. Invalid IDs produce no result file. Results are atomically written to `files/herd/<request_id>.json`; the latest 32 owned result files are retained on a best-effort basis. Poll until the exact `request_id` matches and `status` is `ok` or `error`; `running` is nonterminal. A failed launch, process kill or failed result write may leave no result or a running result; apply a caller timeout. One request at a time: use a per-device resource lock across all operations. Starting an operation foregrounds the activity and can interrupt games or other apps. This is not indefinite or silent background sampling. Durations clamp to 100–10000 ms and the event buffer is capped at 2048 entries. `timestamp_ns` is Android sensor elapsed-realtime timebase, not wall-clock. Values that cannot be represented in JSON are null. No sensitive runtime permissions are requested; restricted or missing sensors may fail or yield no samples. A successful empty sample is not proof of working sensor data. A partial wake lock expires within 15 seconds and the listener is unregistered on completion or destruction.

Debug signing is for local fleet testing only. Device-specific observations are recorded below; they do not prove behavior on every Android build.


## Wireless ADB guard

This user-enabled debug-only foreground service uses Android 11 or newer. It is disabled by default. It requires `android.permission.WRITE_SECURE_SETTINGS` granted through the authorized ADB workflow. With an already-connected authorized ADB session:

```
adb shell pm grant com.herd.phoneagent android.permission.WRITE_SECURE_SETTINGS
adb shell am start-foreground-service -n com.herd.phoneagent/.WifiAdbGuard -a com.herd.phoneagent.guard.ENABLE
adb exec-out run-as com.herd.phoneagent cat files/herd/wifi-adb-guard.json
adb shell am start-foreground-service -n com.herd.phoneagent/.WifiAdbGuard -a com.herd.phoneagent.guard.DISABLE
```

Only shell/system callers with `android.permission.DUMP` can start the exported service. An enabled guard restores only when the persisted `enabled` flag is true: after boot/package replacement where Android permits, and after a sticky-service null-intent restart. The notification Stop action first persists `enabled=false`; a null restart then stops and never re-enables the guard. It detects Wi-Fi with a usable IPv4 address through callbacks and a 45-second bounded observation. When `adb_wifi_enabled` is off it performs at most six writes per unchanged Wi-Fi network handle, with persisted 30s, 60s, 120s, 240s and 300s minimum retry delays. It does not reset this budget merely because a write was accepted: the setting must remain observed on for five continuous minutes on the same handle before the next recovery cycle receives a fresh budget. A network change, setting-off observation, or changed boot count clears that health interval. Six failed writes hold at `retry_exhausted` for one hour, then receive one new bounded retry window; this avoids both rapid write flapping and permanent disablement after transient failures. `permission_missing`, `permission_denied`, and `unsupported` never write settings. Explicit ENABLE resets the retry state. Android remains responsible for authorization, Wi-Fi trust and pairing. A successful write or `adb_wifi_setting_on` does not prove a reachable authorized ADB connection; verify it separately. The key is a platform implementation detail rather than a documented public API and behavior may differ across Android builds. Android 9/API 28 and other API levels below 30 cannot use this native TLS wireless-debugging setting and report `unsupported`; the guard does not fall back to classic TCP 5555. Missing permissions, service-start restrictions and unsupported devices are reported where possible. Process termination can prevent status updates. Disabling the guard does not change the ADB setting. Android or the user may stop the service; boot/reconnect acceptance must be checked on each device. Notification permission may affect visibility. No SSID or pairing information is stored.

The sensor request ID `wifi-adb-guard` is reserved for the status file. On Phone08, accelerometer sampling returned 12 real events with zero dropped. Its Wi-Fi guard reported permission_missing; automatic recovery after reboot is not proven.

## User-enabled Accessibility control (v3)

The control APK is a separately named debug build. Install it as an update only when its matching signing certificate is verified. In Herd Phone Agent open Android Accessibility settings and explicitly enable **Herd Phone Agent control**; users may revoke it there. The app does not grant itself this permission. Its command service requires `android.permission.DUMP`, so only authorized shell/system callers or the app itself can invoke it. It has no network listener. The service can observe active-window accessibility content and act on the screen while enabled.

```
adb shell am startservice -n com.herd.phoneagent/.ControlCommandService --es request_id EXAMPLE1 --es control_action tap --ei x 100 --ei y 200
adb exec-out run-as com.herd.phoneagent cat files/herd/control/EXAMPLE1.json
```

Actions: `tap` (`x`, `y`, optional `duration_ms` default 50); `swipe` (`x`, `y`, `x2`, `y2`, optional `duration_ms` default 300); `home`; `back`; `text` (`text` replaces the focused editable field); `screenshot`. Coordinates use pixels of the default display; magnification and touch exploration can affect gestures. Durations must be 1–10000 ms, text is limited to 4096 UTF-16 code units. Empty text can clear a field. Text is refused for nodes identified as password fields or with password input types; a third-party app can misreport its metadata. The agent does not log text, but ADB arguments and caller tooling may expose it; avoid passing secrets in command-line arguments. Android screenshots require API 30 or later and honor the platform's secure-content protections; a platform error is reported or protected content may be redacted. A successful screenshot does not establish that protected content was captured.

Choose unique request IDs of 1–64 ASCII letters, digits, `_` or `-`. Poll `files/herd/control/<request_id>.json` for the same ID and terminal `ok` or `error`, with a caller timeout. Successful screenshots are atomically stored at `files/herd/control/<request_id>.png`. Results and their associated images are retained for at most 32 recent completed requests on a best-effort basis. Access is private to the debug app's `run-as`; files may contain sensitive screen contents. One control operation at a time; use the shared per-device lease for all phone operations. `ok` on gestures means Android reported completion, not that the desired UI state changed; inspect it separately. Process death can leave a running or missing result. Sensor and WLAN-ADB guard contracts remain separate. On Phone08, the user enabled the v4 accessibility service; actual Home, Back, tap, swipe and CLI screenshot were exercised. The screenshot was a valid PNG and visually inspected. Secure-window and password-field behavior remain untested.

## User-selected exports (v4)

In another app choose its normal Share or Export command, then select **Herd-Archiv**. The app copies only content-URI streams and bounded plain shared text granted in that share into private `files/exports/<uuid>/`. It does not upload, forward, retain URI grants, inspect private databases, or execute content. Each `manifest.json` identifies the UUID, `running`, `complete` or `partial` status, copied/failed counts, and per-item fixed local file name, original provider display name if supplied, MIME, byte count and SHA-256. A null display name means the provider did not supply one. Source URIs are not stored. `complete` applies only to the received share; it does not prove a complete chat or backup. The screen displays an export ID and counts, never chat text.

Limits: at most 100 total items including shared text, 512 MiB per file, 2 GiB per export, 16,384 UTF-16 code units for text, and at least 512 MiB available space while copying. Only one share copy runs at a time. Files are created under generated names; provider names are metadata only. An item that exceeds the limit or cannot be read is marked failed; completed items remain. Temporary partial files are removed on caught errors; if cleanup fails, the manifest reports `partial_cleanup_failed`. Process death or device loss may leave a `running` manifest or `.part` file, so these must be examined rather than treated as success. Completed files are not automatically deleted. ADB retrieval from this debug app can use `run-as com.herd.phoneagent` and the manifest; archive verification and any later cleanup are separate operations. Private exports can contain sensitive personal data.

The v4 control and sensor features were exercised on Phone08 as described above. The share receiver has not been accepted with a real share yet; no completeness is claimed. Version 4 has the same debug signer as versions 2 and 3; the separately named earlier APKs remain available.

