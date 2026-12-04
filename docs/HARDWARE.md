# The rack

Nine phones that were lying around. None is rooted, none runs a custom
ROM. Chip, Android version and memory were read from the phones over adb
on 4 December 2026; the REDMAGIC was offline at that moment, its row is
from earlier readings and the maker's data.

| Slot | Phone | Chip | Android | Memory | Role in the cluster |
|---|---|---|---|---|---|
| Pixel9Pro | Google Pixel 9 Pro | Google Tensor G4 | 17 | 16 GB | whole models and copies, started from the adb shell; its screen is broken and stays dark |
| OnePlus8Pro | OnePlus 8 Pro (IN2023) | Snapdragon 865 (SM8250) | 13 | 8 GB | leads splits, copies |
| Flip4 | Samsung Galaxy Z Flip4 (SM-F721B) | Snapdragon 8+ Gen 1 (SM8475) | 15 | 8 GB | worker in splits, copies |
| LGV30 | LG V30 (LG-H930) | Snapdragon 835 (MSM8998) | 9 | 4 GB | worker only |
| Blackview | Blackview BL8800 Pro | Dimensity 700 (MT6833) | 11 | 8 GB | worker in splits, copies |
| Phone06 | Samsung Galaxy M13 (SM-M135F) | Exynos 850 | 13, 32-bit | 4 GB | worker only, with the 32-bit patches |
| Phone07 | Nubia REDMAGIC 6 (NX669J) | Snapdragon 888 | 11 | 12 GB or more (8.7 GB free was read) | fastest phone and the only one with a fan; dropped off the network twice in one day |
| Phone08 | Xiaomi POCO M3 Pro 5G (M2103K19PG) | Dimensity 700 (MT6833) | 12 | 6 GB | worker in splits, copies |
| Phone09 | ZTE Blade V1000 | MediaTek MT6771 | 9 | 4 GB | worker only |

Slot names are what the registry and every tool use. The first five are
the template's names; the others were added as the phones arrived.

## What each phone taught us

- **Pixel 9 Pro.** Most memory, but Android allows the app only three of
  its four fast cores, and without a fan it is the first to throttle. Its
  panel shows full white when switched on, so nothing here may wake it:
  it is in `state/never-wake.json`, and its models run from the adb shell.
- **OnePlus 8 Pro.** Reports severe warmth for about 15 seconds after
  every answer, at 35 °C battery temperature. Refused shell settings for a
  morning and accepted them in the afternoon.
- **Galaxy Z Flip4.** Two displays: reading which app is in front has to
  look at both. A server started from the shell was unstable here.
- **LG V30.** Android 9: wireless adb through `adb tcpip` after a cable
  session. Does not wake by command.
- **Blackview BL8800 Pro and POCO M3 Pro.** MediaTek: the same speed with
  a dark screen as with the app in front. The rule that keeps screens on
  skips them.
- **Galaxy M13.** 32-bit userspace on a 64-bit chip. Works as an RPC
  worker with two extra patches, cannot lead.
- **REDMAGIC 6.** With the app in front the fastest phone by far. Also the
  one that left the network twice without a restart of its own.
- **POCO M3 Pro (MIUI).** The shell may not change settings or grant
  permissions without a Mi account, so its Bluetooth heartbeat cannot send.
- **ZTE Blade V1000.** Android stops the cluster app here from time to
  time; the app keeper brings it back.

## Around the phones

- One home router with two 5 GHz radios. All phones in one network.
- A controller: a small Linux VM with Python 3.13 and adb 37. It also ran
  the downloads and the tests.
- No fan yet.

## If you choose phones for this

- Memory first. A 4 GB phone is a worker and nothing else.
- Snapdragon phones were the fastest here, once the app was in front.
- A phone with a fan is worth more than a newer phone without one.
- Avoid phones whose vendor locks the adb shell, or accept that some
  switches have to be set by hand.
- A phone with a broken screen is fine as long as its debugging was
  authorised before the screen broke.
