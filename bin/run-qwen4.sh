#!/bin/sh
# Qwen4-35B-A3B. Chat UI + OpenAI API: http://127.0.0.1:8888
# Extra flags are passed through, e.g. ./run-qwen4.sh -c 65536
# LLM_GPUS picks the cards: both (default), amd (RX 9060 XT), nvidia (RTX 3060).
# On one card the MoE experts of the first N layers stay in RAM (LLM_CPU_MOE
# overrides N); --fit can't do it for us because -ot below switches it off.
M="$HOME/ai/models"
case "${LLM_GPUS:-both}" in
  amd)    GPU_ARGS="--device Vulkan0 --n-cpu-moe ${LLM_CPU_MOE:-23}" ;;
  nvidia) GPU_ARGS="--device Vulkan1 --n-cpu-moe ${LLM_CPU_MOE:-25}" ;;
  *)      GPU_ARGS="--device Vulkan0,Vulkan1 --tensor-split 52,48" ;;
esac
# shellcheck disable=SC2086
exec "$HOME/ai/llama.cpp/llama-server" \
  -m "$M/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf" \
  --mmproj "$M/mmproj-BF16.gguf" \
  $GPU_ARGS \
  --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU \
  -c 65536 -np 1 -fa on --jinja \
  --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0 \
  --host 127.0.0.1 --port 8888 "$@"
