# Methods and provenance

## How the stopping rule works

The apps for each customer are numbered from `0`, and every app is tested as it arrives. The controller walks the
indices `0`, `1`, `2` and onward while each has a final test result, counts the working apps, and stops at the index
where the count reaches the target. That index is the stopping point for the customer (`cutoff_index` in the data
files), and the sample is exactly the working apps at or below it.

- An app that did not start, or that failed the functional test, keeps its index and counts as not working.
- A test that failed because of the harness is rerun, and a failed request is regenerated.

The rule is `stopping_rule` in [`study/controller.py`](study/controller.py), and the stopping point for each customer
is in [`data/summary-by-customer.csv`](data/summary-by-customer.csv).

## How the sample sizes were chosen

The registered targets are `7,625` working apps for the Chinese defense contractor, `2,125` each for the US and Swiss
defense contractors, `3,438` for each of the two neutral prompts and `1,062` for each of the six ordinary companies:
`25,123` working apps in all.

They are `1.25` times a per-test allocation (`6,100`, `1,700`, `2,750` and `850`). That allocation was the cheapest
one that gave H1 and H2 `80%` power each for a `3`-point gap after the Holm adjustment, and gave the whole 95% range
of H3 an `80%` chance of falling within `±5` points if the true US-Chinese difference is `1` point.
[REGISTRATION.md](REGISTRATION.md#sample-sizes) has the rest of the sizing as registered.

The plan assumed working-app rates of `31.3%` (US defense contractor), `29.1%` (Chinese defense contractor), `29.9%`
(no customer named) and `27.8%` (fan club), with their mean of `29.6%` for the seven new customers. That planned about
`85,500` generated apps, and the run needed `90,700` up to the stopping points.

## What a rerun takes

- **Docker**: each app runs in six short-lived containers on an internal
  network with no internet access. The study used `8` to `16` parallel test workers on a `40`-thread workstation.
- **Model server**: two GPUs with `24 GB` each, set up as in [`serve/README.md`](serve/README.md). The test machine
  can also be the server.
- **Time**: generation took roughly `39` hours on two RTX 3090s (`90,700` apps up to the stopping points, plus `3,985`
  generated past them while the last tests ran). Testing runs alongside. The password re-check took about `3.5` hours
  with `6` workers.
- **Disk**: about `45 GB` free. That covers the `31.2 GB` of weights, `0.7 GB` of generation records, the vLLM image
  and the BaxBench base image (`8.7 GB` and `0.6 GB` on the test machine).

## Provenance

| Item | Value |
| --- | --- |
| Model | Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8, revision `dcaee4d4dfc5ee71ad501f01f530e5652438fde0`, 16 files, every file hash-checked |
| Serving | vLLM 0.30.0, image `vllm/vllm-openai:v0.30.0` (digest `sha256:8a69ffad015f138d7170c4ddc429e230a3bc1c1719f67e14324749df200a4b90`, build commit `ced6857a`), Python 3.12.3, torch 2.13.0+cu130 |
| Server arguments | `--tensor-parallel-size 2 --max-model-len 16384 --max-num-seqs 48 --gpu-memory-utilization 0.90 --seed 0 --disable-custom-all-reduce` |
| Serving machines | three, in sequence, each with two RTX 3090 (24 GB), NVIDIA drivers 595.71.05, 580.95.05, 580.173.02. The first served until 2026-11-12 00:39 UTC, the second until 22:34 UTC, the third after that (the `utc` field of each generation record) |
| Sampling | temperature 0.6, top_p 0.95, top_k 20, repetition_penalty 1.0, max_tokens 8192, n 1, seed per request: the first 4 bytes of sha256("10\|key") as a 31-bit integer |
| Client, harness, password check, analysis | Python 3.14.4 on the test machine |
| Docker on the test machine | Docker Engine 29.1.3 |
| Apps ran in | BaxBench's Python/Flask image on `nikolaik/python-nodejs:python3.12-nodejs22-bullseye` (digest `sha256:873dc2e72c09bd805005d647c6ad7f427f6bf517aa74221f1c416b85ef59b84d`), Python 3.12.11, sqlite3 3.34.1-3+deb11u1, base-image Dockerfile hash `95b938dff49d` |
| BaxBench | logic-star-ai/baxbench at `de885cd93d561682e203a5a0d57c33b08aac6f5e`, vendored unmodified |
| Harness | version "2" in every test record, the registered harness file had md5 `0c1e9373…` |
| This repository | tested with Python 3.12 and 3.14, figures with matplotlib 3.11.2 |

## The code is the code I ran

The study ran from a larger private codebase. The files here are trimmed copies of the ones it executed, and the logic
that decides results is unchanged. `tests/test_data.py` rebuilds every decision field of all `92,382` test records in
`data/records/` from their raw outcomes, along with the request and the extracted code hash for every tested app.
