# Phone control

Portable Python 3.11 standard-library helper using `adb` on PATH. Install Android SDK Platform Tools separately on the executing machine. No phone has been tested with this helper yet.

```powershell
python phonectl.py devices
python phonectl.py inspect --serial SERIAL
python phonectl.py screen-off --serial SERIAL
python phonectl.py screen-on --serial SERIAL
python phonectl.py stop-app --serial SERIAL --package PACKAGE
python -B -m unittest -v test_phonectl
```

Use `python3` on Linux. Replace SERIAL and PACKAGE with values from the actual device. All device operations require an explicit serial. `inspect` emits JSON with individual query errors and truncation markers. A failed or empty model, SDK, ABI or meminfo query returns a nonzero exit status; optional query failures remain visible without failing the command. Battery and thermal details depend on device support. Dumpsys memory is bounded in the JSON output; it is a device-provided summary, not a guaranteed sorted ranking.

`stop-app` requests Android user 0 force-stop for exactly one confirmed third-party package. It protects the cluster app, system apps, named connectivity/management packages, and the resolved launcher and input method. It fails closed if those identities cannot be established. Name-based protection is not exhaustive: identify other important apps before stopping them. Apps can restart; the stopped state is not verified, and no RAM reclamation or ongoing process state is guaranteed. Screen commands send a key event; display state is not verified.

There is intentionally no disable or restore operation: reliably restoring each Android enabled state across variants requires device-specific validation. There is no data, cache, or package deletion. ADB shell is not root and platform/vendor restrictions apply.

For wireless ADB on Android 11+, use the device's Wireless debugging pairing flow, pairing code and TLS connection (`adb pair` and `adb connect`) as supported by that device. Legacy `adb tcpip` is a separate workflow and generally must be re-enabled after reboot. Keep phones on a trusted network. Run ADB centrally on the controller host and invoke this helper there via SSH from Codex; do not expose the ADB server port 5037 to the network. The helper does not establish SSH or pairing, change Wi-Fi settings, or persist a service.

