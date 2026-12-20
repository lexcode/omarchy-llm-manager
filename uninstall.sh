#!/bin/bash
# Removes what install.sh added. Model files are kept unless you pass --models.
# A plugin added with `omarchy plugin add` is left for `omarchy plugin remove`.
set -euo pipefail

omarchy webapp remove "Qwen Chat" || true
rm -f "$HOME/ai/run-llm.sh" "$HOME/ai/run-qwen4.sh" "$HOME/ai/model" "$HOME/ai/ctx" "$HOME/.local/bin/claude-local"
rm -rf "$HOME/ai/llama.cpp" "$HOME/ai/llama.cpp.old"
if [[ "${1:-}" == "--models" ]]; then
  rm -rf "$HOME/ai/models"
else
  echo "Model files kept in ~/ai/models (run with --models to delete them)."
fi

PLUGIN="$HOME/.config/omarchy/plugins/lexcode.llm-manager"
if [[ -L "$PLUGIN" ]]; then
  # A development link made by install.sh: take it off the bar and remove the link.
  omarchy plugin disable lexcode.llm-manager || true
  rm "$PLUGIN"
elif [[ -d "$PLUGIN" ]]; then
  echo "To remove the widget too: omarchy plugin disable lexcode.llm-manager && omarchy plugin remove lexcode.llm-manager"
fi
echo "Energy history kept in ~/.local/state/lexcode-llm-manager. GPU drivers were left installed."
