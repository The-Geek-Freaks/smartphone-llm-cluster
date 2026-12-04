#!/usr/bin/env python3
"""Small, explicitly targeted ADB helper; no device discovery is used for mutations."""
import argparse
import json
import re
import subprocess
import sys

SERIAL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
PACKAGE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")
# Conservative names protect common connectivity and management components.
PROTECTED = re.compile(r"(?:^|[._])(?:vpn|wireguard|tailscale|zerotier|openvpn|network|wifi|wi-fi|bluetooth|launcher|keyboard|inputmethod|deviceadmin|devicepolicy|mdm|management|remote|teamviewer|anydesk)(?:[._]|$)", re.I)


def adb(args, serial=None, timeout=20):
    if serial is not None and not SERIAL.fullmatch(serial):
        raise ValueError("Invalid serial; only letters, digits, dot, underscore, colon and hyphen are accepted")
    cmd = ["adb"] + (["-s", serial] if serial else []) + args
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError(f"ADB failed ({result.returncode}): {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def validate_package(package):
    if not PACKAGE.fullmatch(package):
        raise ValueError("Invalid Android package name")
    if package.lower() == "com.distai.app" or PROTECTED.search(package):
        raise ValueError("Protected package")


def packages(output):
    return {line.removeprefix("package:").strip() for line in output.splitlines() if line.startswith("package:")}


def check_stop(serial, package):
    validate_package(package)
    user_packages = packages(adb(["shell", "pm", "list", "packages", "-3", "--user", "0"], serial))
    system_packages = packages(adb(["shell", "pm", "list", "packages", "-s", "--user", "0"], serial))
    if package not in user_packages or package in system_packages:
        raise ValueError("Package is not a confirmed third-party package for user 0")
    launcher = adb(["shell", "cmd", "package", "resolve-activity", "--brief", "-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME"], serial)
    ime = adb(["shell", "settings", "get", "secure", "default_input_method"], serial)
    # Fail closed if either identity is unavailable or output cannot be understood.
    components = re.findall(r"(?m)^\s*([A-Za-z][A-Za-z0-9_.]*)/[A-Za-z0-9_.$]+\s*$", launcher)
    ime_match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_.]*)/[A-Za-z0-9_.$]+", ime)
    if not components or not ime_match:
        raise RuntimeError("Cannot establish current launcher and input method; refusing to stop")
    if package in components or package == ime_match.group(1):
        raise ValueError("Current launcher or input method is protected")


def inspect(serial):
    queries = {
        "model": ["shell", "getprop", "ro.product.model"],
        "sdk": ["shell", "getprop", "ro.build.version.sdk"],
        "abi": ["shell", "getprop", "ro.product.cpu.abilist"],
        "memory": ["shell", "cat", "/proc/meminfo"],
        "storage_data": ["shell", "df", "-k", "/data"],
        "storage_sdcard": ["shell", "df", "-k", "/sdcard"],
        "battery": ["shell", "dumpsys", "battery"],
        "thermal": ["shell", "dumpsys", "thermalservice"],
        "memory_processes": ["shell", "dumpsys", "meminfo"],
        "user_packages": ["shell", "pm", "list", "packages", "-3", "--user", "0"],
        "stay_on": ["shell", "settings", "get", "global", "stay_on_while_plugged_in"],
        "doze_allowlist": ["shell", "dumpsys", "deviceidle", "whitelist"],
        "display": ["shell", "dumpsys", "display"],
    }
    result = {"serial": serial}
    for name, args in queries.items():
        try:
            value = adb(args, serial, timeout=30)
            result[name] = {"value": value[:16000], "truncated": len(value) > 16000}
        except (RuntimeError, ValueError, subprocess.TimeoutExpired, OSError) as exc:
            result[name] = {"error": str(exc)}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("devices")
    for name in ("inspect", "screen-off", "screen-on", "stop-app"):
        p = sub.add_parser(name)
        p.add_argument("--serial", required=True)
        if name == "stop-app":
            p.add_argument("--package", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "devices":
            print(adb(["devices", "-l"]))
        elif args.command == "inspect":
            if not SERIAL.fullmatch(args.serial):
                raise ValueError("Invalid serial")
            report = inspect(args.serial)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            if any("error" in report[name] or not report[name].get("value", "").strip() for name in ("model", "sdk", "abi", "memory")):
                return 1
        elif args.command == "stop-app":
            check_stop(args.serial, args.package)
            adb(["shell", "am", "force-stop", "--user", "0", args.package], args.serial)
            print("Force-stop command accepted; the app may restart.")
        else:
            adb(["shell", "input", "keyevent", "KEYCODE_SLEEP" if args.command == "screen-off" else "KEYCODE_WAKEUP"], args.serial)
            print("Key event accepted; display state was not verified.")
        return 0
    except (ValueError, RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

