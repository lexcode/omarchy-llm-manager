#!/bin/sh
# Starts the local llama-server in the foreground. Chat UI + OpenAI API: http://127.0.0.1:8888
# The command line is built for this machine by tools/llmctl.py: the model that fits, the
# devices to use, the context size. See `llmctl.py hw` for what it sees.
#   ~/ai/run-llm.sh                 saved choice (or the machine's default)
#   ~/ai/run-llm.sh cpu             a run mode: cpu, all, gpu0, gpu1, ...
#   ~/ai/run-llm.sh cpu -c 8192     anything after the mode goes straight to llama-server
# Overrides (environment or ~/ai/llm.env): LLM_MODEL LLM_CTX LLM_THREADS LLM_CPU_MOE LLM_TENSOR_SPLIT
exec python3 "$HOME/.config/omarchy/plugins/lexcode.llm-manager/tools/llmctl.py" run "$@"
