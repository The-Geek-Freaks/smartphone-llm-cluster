# Models

No model file is part of this repository. The controller reads its
catalogue from this folder: every `.gguf` file here can be planned and
loaded, nothing else can. The phones need their own copy of a file they
are to lead or run alone.

| File | Source | Size | SHA-256 | Licence |
|---|---|---|---|---|
| `SmolLM2-135M-Instruct-Q4_K_M.gguf` | [bartowski/SmolLM2-135M-Instruct-GGUF](https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF), revision `09816acd` | 105,454,432 bytes | `2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d` | Apache-2.0 |
| `Mistral-7B-Instruct-v0.3-Q4_K_M.gguf` | [bartowski/Mistral-7B-Instruct-v0.3-GGUF](https://huggingface.co/bartowski/Mistral-7B-Instruct-v0.3-GGUF), revision `61fd4167` | 4,372,812,000 bytes | `1270d22c0fbb3d092fb725d4d96c457b7b687a5f5a715abe1e818da303e562b6` | Apache-2.0 |

SmolLM2 135M is a transport test: it answers fast and badly. Use it to
prove that phones, ports and balancer work, and for the planner's tests
(`cluster/test_controller.py` skips itself when the file is missing).
Mistral 7B is the model most figures in this repository were measured with.

## Fetch

    curl -L -o models/SmolLM2-135M-Instruct-Q4_K_M.gguf \
      https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF/resolve/09816acd5d99df7be770d85ea30822623dab342c/SmolLM2-135M-Instruct-Q4_K_M.gguf
    sha256sum models/SmolLM2-135M-Instruct-Q4_K_M.gguf

Compare the checksum with the table before you use a file.

## Put a model on a phone

    adb -s <phone address> push models/<file>.gguf \
        /storage/emulated/0/Android/data/com.distai.app/files/models/

A coordinator needs the whole file. A worker in a split needs none: it
receives its layers over RPC. A phone that runs a copy needs the whole file.

The dashboard does not move model files. It offers a model for a phone
only when the file is already there, and it leads a split from the fastest
phone that holds the file.

## Other models we ran

Two community models with a thinking phase were measured on one phone
([BENCHMARKS](../docs/BENCHMARKS.md)): a 9B model in Q4_K (5.8 GB file) and
a mixture-of-experts model (11.6 GB file, about 5.5 GB in memory). The
second needs a newer llama.cpp than the app has and ran from the adb shell
only. Check the licence of every model you fetch.
