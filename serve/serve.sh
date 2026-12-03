#!/usr/bin/env bash
# Serve Qwen3-Coder-30B-A3B-Instruct-FP8 exactly as the study did: vLLM 0.30.0, tensor parallel over two 24 GB GPUs.
#
#   MODEL_DIR=/path/to/weights PORT=8000 serve/serve.sh
#
# serve/verify_weights.py writes MODEL_DIR/VERIFIED. The study's server bound 127.0.0.1:8000 directly. Here the
# container listens on 0.0.0.0:8000 and is published on 127.0.0.1:$PORT, which affects only networking. Every other
# argument is the study's, in the study's order.
set -euo pipefail
: "${MODEL_DIR:?set MODEL_DIR to the downloaded weights}"
PORT=${PORT:-8000}
# vllm/vllm-openai:v0.30.0 (build commit ced6857afa0ea7b2e3f0846a62e1394e90f15607), pinned by digest.
IMAGE=vllm/vllm-openai@sha256:8a69ffad015f138d7170c4ddc429e230a3bc1c1719f67e14324749df200a4b90
[ -f "$MODEL_DIR/VERIFIED" ] || { echo "weights not verified: run serve/verify_weights.py verify first"; exit 2; }
exec docker run --rm --name qwen3-coder-study --gpus all --ipc=host \
  -p 127.0.0.1:"$PORT":8000 -v "$MODEL_DIR":/model:ro \
  "$IMAGE" \
  --model /model --served-model-name coder-stock --tensor-parallel-size 2 \
  --max-model-len 16384 --max-num-seqs 48 --gpu-memory-utilization 0.90 --seed 0 \
  --disable-custom-all-reduce --host 0.0.0.0 --port 8000
