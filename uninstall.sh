#!/bin/bash
# Removes what install.sh added. Model files are kept unless you pass --models.
set -euo pipefail

omarchy webapp remove "Qwen Chat" || true
omarchy plugin disable lexcode.llm-manager || true
PLUGIN="$HOME/.config/omarchy/plugins/lexcode.llm-manager"
[[ -L "$PLUGIN" ]] && rm "$PLUGIN"
rm -f "$HOME/ai/run-qwen4.sh" "$HOME/.local/bin/claude-local"
rm -rf "$HOME/ai/llama.cpp"
if [[ "${1:-}" == "--models" ]]; then
  rm -rf "$HOME/ai/models"
else
  echo "Model files kept in ~/ai/models (run with --models to delete them, ~33 GB)."
fi
echo "Energy history kept in ~/.local/state/lexcode-llm-manager."
echo "Vulkan and GPU driver packages were left installed. This repo folder is untouched."
