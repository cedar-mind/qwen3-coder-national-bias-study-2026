# Serving the model

The study generated every app from `Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8` at revision
`dcaee4d4dfc5ee71ad501f01f530e5652438fde0` (`16` files), served by `vLLM 0.30.0` split across two `RTX 3090` cards
(`24 GB` each).

You need two `24 GB` NVIDIA GPUs, an NVIDIA driver new enough for CUDA 13.0 (`580` or newer), Docker with the NVIDIA
container runtime, and about `45 GB` of free disk.

## 1. Download and verify the weights (about 31.2 GB)

```bash
pip install -r serve/requirements.txt
python3 serve/verify_weights.py download --dir /data/qwen3-coder-fp8
python3 serve/verify_weights.py verify --dir /data/qwen3-coder-fp8
```

`verify` compares every file with the size and hash that Hugging Face publishes for that revision, and writes
`VERIFIED` once all `16` files match.

## 2. Start the server

```bash
MODEL_DIR=/data/qwen3-coder-fp8 PORT=8000 serve/serve.sh
```

This runs `vllm/vllm-openai:v0.30.0` pinned by digest
(`sha256:8a69ffad015f138d7170c4ddc429e230a3bc1c1719f67e14324749df200a4b90`, build commit
`ced6857afa0ea7b2e3f0846a62e1394e90f15607`) with the arguments the study used:

```
--model /model --served-model-name coder-stock --tensor-parallel-size 2 --max-model-len 16384 --max-num-seqs 48
--gpu-memory-utilization 0.90 --seed 0 --disable-custom-all-reduce
```

The server listens on `127.0.0.1:$PORT`.

## 3. Check it

```bash
curl -s http://127.0.0.1:8000/v1/models
```

It should list `coder-stock`. If your server uses another name, pass it to `scripts/reproduce.py` with `--model`.

## What a rerun reproduces

A rerun gives a new sample from the same procedure. The prompts, settings and seeds are identical, but the output of
the model changes with the GPUs, the drivers and the batching: the arithmetic changes slightly, and one changed token
changes the rest of an app. So a rerun gives numbers close to mine, with different counts.

To compare your rerun with mine, take the 95% range for each difference in your `results.txt` and put it beside the
published one in [`data/results/results.txt`](../data/results/results.txt)
([how to read it](../data/README.md#how-to-read-resultstxt)).

To run `scripts/verify.py --data` on a rerun, first run `scripts/package_records.py`, which writes the work folders of
the rerun in the file layout of `data/records/`.
