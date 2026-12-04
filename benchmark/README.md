# Measuring

The tools we measured with and the raw output they produced. The figures
are explained in [docs/BENCHMARKS.md](../docs/BENCHMARKS.md).

## Tools

The tools talk to the dashboard or to one phone over adb. For the Python
tools that use the dashboard (`dash.py`, `pool_load.py`, `batch.py`,
`split_chat.py`, `split_worker_watch.py`, `route_probe.py`) set
`CLUSTER_DASHBOARD=http://<controller>:47832` first. The shell scripts take
a phone's adb address or slot name and expect to run on the controller,
with the cluster in `~/.local/share/phone-cluster`.

| Tool | What it does |
|---|---|
| `model_eval.py` | twelve checkable tasks against one model server; a fixed rule checks each answer |
| `run_shell_eval.sh`, `run_model_series.sh`, `run_cutoff_reruns.sh` | run that task set for several models from a cool start, with a heat log |
| `run_mistral_baseline.sh`, `run_model_compare.sh` | the earlier form of the same comparison, with the model loaded through the dashboard |
| `tools/dash.py` | `state`, `action`, `wait`, `get`, `post` against the dashboard |
| `tools/pool_load.py` | load test through the balancer: `DEVICE CONCURRENCY TOTAL [MAX_TOKENS]` |
| `tools/batch.py` | a file of prompts through the copies, one JSON line per answer, resumable |
| `tools/split_chat.py` | time requests through a split model and show why one was refused |
| `tools/split_worker_watch.py` | worker state, client count and thermal status during and after a request |
| `tools/route_probe.py` | live check of the question switch |
| `tools/phone_probe.sh` | one speed probe plus everything that decides its speed: screen, core group, threads, mask, clock caps |
| `tools/screen_ab.sh`, `tools/screen_ab_fleet.sh` | the app-in-front comparison, one phone or all |
| `tools/tuning_ab.sh` | thread and poll settings against each other on one phone |
| `tools/shell_server_ab.sh`, `tools/shell_runner_fleet.sh` | server inside the app against server from the adb shell |
| `tools/split_probe.sh`, `tools/split_net_share.sh` | a split with a given layer list (`LAYERS=`), and how much of a token is network |
| `tools/think_ab.py` | the same tasks with and without the thinking phase |
| `tools/gguf_keys.py` | header fields of a model file |
| `tools/fetch_gated_model.sh` | fetch one file of a gated Hugging Face repository; the token is read from standard input, kept in a private file on memory-backed storage and removed afterwards; the model lands in `models-extra/` under the cluster's root |
| `tools/copy_bench.py` | one phone, one model, 1, 2 and 4 parallel requests |
| `tools/fleet_app_state.sh`, `tools/keeper_live_test.sh` | is the cluster app running everywhere; does the app keeper bring it back |

The scripts that wake screens honour `state/never-wake.json`. They were
written for our rack: read one before you run it.

## Results

`results/` holds the logs as they were written on 4 December 2026, with
our network addresses replaced by examples. Nothing else was edited.

| File | Content |
|---|---|
| `screen-state-fleet-20261204.log`, `screen-state-pixel-20261204.log` | speed per screen and foreground state |
| `split-front-20261204.log` | split layouts with the apps in front, and the network share |
| `pixel-thread-settings-20261204-part*.log` | thread and poll settings in the app |
| `pixel-shell-server-settings-20261204.log` | server started from the adb shell |
| `pixel-thermal-series-20261204.log` | 22 requests in a row with temperature and clock caps |
| `series-*.json`, `series-*.thermal.log`, `model-series*.log` | the twelve tasks per model, with every answer and the heat log |
| `think-ab-qwythos-pixel-20261204.log` | thinking on and off |

`model-comparison-pixel-20261204.md` is our own summary of the model runs,
in German.
