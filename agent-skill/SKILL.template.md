---
name: phone-cluster
description: Control the operator's smartphone LLM cluster (nine Android phones behind the controller) through its agent interface - the phones themselves (shell, apps, files, logs), the models (load, split, copies, chat) and services on the phones (container images, Linux processes, apps, Linux tools) with copies and failover. Use when asked to do anything on or with the phone cluster, LLM cluster or "the rack"; to run, host or install something on the phones; to ask a model that runs there; or when the cluster or its dashboard is down and has to come back.
---

# Phone cluster

You are `{ACTOR}` on this interface. Every call carries that name; it lands in a journal
the operator can read. The interface is on the controller and answers on two ports, either is enough.

{REACH}

Command line (one Python file, standard library only, bundled as `scripts/phone-cluster.py`):

```
{CLI_CALL} <command> ...
```

Below, `phone-cluster` stands for that call. It tries the addresses in order and skips one that takes no connection within three
seconds. Plain HTTP works the same: header `X-Cluster-Actor: {ACTOR}`, JSON bodies with
`Content-Type: application/json`; `GET /api/agent` lists every route. The full reference is
`references/AGENT-API.md` in this skill. Read it before the first service you create.

## Look first

```
phone-cluster status            # who answered, is the dashboard up
phone-cluster phones --live     # state, free memory, battery, temperature, what each phone can do
phone-cluster services          # what runs where, with addresses and last errors
phone-cluster models            # loaded models and the library with a "fits" verdict
```

State changes while you work (phones drop out, models get loaded by others). Read it again
before you report, and report what you read, not what you sent.

## Do

| Goal | Command |
|---|---|
| a command on a phone | `shell PHONE 'cmd'` (adb shell user, exit code comes back) |
| a command in the phone's Linux (Alpine, `apk add` works) | `linux PHONE 'cmd'` |
| ready-made service | `catalog`, then `catalog-install ID [--replicas N] [--target PHONE]` |
| own service | write the JSON (kinds `container`, `process`, `app`, `program`), then `create FILE.json` |
| own files for a service or an APK | `upload FILE` gives the id to use |
| change a service | `start`, `stop`, `restart`, `update`, `scale ID N`, `move ID FROM TO`, `remove ID` |
| see why it fails | `service ID` (state and error per phone), `logs ID [PHONE]`, `tasks` |
| install an APK on one phone | `install PHONE UPLOAD-ID` or `install PHONE apk/Name.apk` |
| file to or from a phone | `push PHONE LOCAL /path`, `pull PHONE /path LOCAL` |
| ask a model | `chat [--model PART-OF-NAME] 'text'` |
| load or unload a model, switch a rule | `action model.load '{"id": "<file>.gguf"}'`, `action rule.toggle '{"id": "battery", "on": false}'` |
| anything else | `api METHOD /path ['{json}']` |

A service with `"hosts": "auto"` moves by itself: a process that ends is started again
within about 30 s, a phone that is gone for two minutes loses its copies to another phone.
Name phones in `hosts` only when the service must sit on exactly those.

## When it does not answer

1. One address down: nothing to do, the tool takes the next.
2. `dashboard_down` on a model route: `phone-cluster api POST /api/agent/control/dashboard/restart '{}'`, wait ten seconds, look again.
3. The agent interface down: the dashboard's address still serves everything; `api POST /api/agent/control/agent-api/restart '{}'`.
4. Nothing answers: {DIRECT}

## Rules that hold

- **Never restart a phone and never cut its link**, also not by another route (adb, ssh,
  the fleet tool). A phone that restarts comes back without wireless debugging and stays
  unreachable until the operator is at the device. The interface refuses such commands
  (`would_restart_or_cut_remote_access`); do not look for a way around it. If a restart is
  the only fix, say so and stop.
- **The Pixel 9 Pro's screen stays dark.** Its panel is defective and lights up full white.
  No wake commands, no activity starts there (`screen_must_stay_off`). Services and shell
  commands without a screen are fine.
- **Models are shared.** Before you unload or reload a model, check `models` and the Herdr
  board: another agent or the operator may be using it. One request at a time per model copy; a
  `409` with `reason` (`thermal_hold`, `busy`) means wait and try again, not push harder.
- **This is not Docker.** No root on the phones: containers run under proot, share the
  phone's network, have no limits, and cannot open ports below 1024. Port 8080 belongs to
  the model server on phones that carry a model. On the Flip4 `linux` is a busybox
  environment without packages, and no container runs there; the Galaxy M13 (`Phone06`) has an older
  Alpine (3.12) as its toolbox.
- **Lab, not production.** Phones heat up, drop off Wi-Fi and throttle. Do not put anything
  there whose loss would hurt, and say in your report which phone carried what.
- Changes on the controller itself (services, firewall, files outside the cluster folder)
  are not part of this skill.
{NOTE}
## Report

What you asked for, what the cluster reports now (state per phone, address, error text
verbatim), and what did not work. A `202` is an accepted request, not a running service.
