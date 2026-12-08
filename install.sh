#!/bin/bash
# Installs the local Qwen4 chat on an Omarchy PC:
#   llama.cpp (Vulkan build)  -> ~/ai/llama.cpp
#   Qwen4-35B-A3B model files -> ~/ai/models   (~33 GB, downloads resume)
#   run-qwen4.sh              -> ~/ai/run-qwen4.sh
#   claude-local              -> ~/.local/bin/claude-local
#   LLM Manager bar widget    -> ~/.config/omarchy/plugins/lexcode.llm-manager (link to this repo)
#   "Qwen Chat" launcher      -> app launcher (Super+Space)
# Safe to run again: finished downloads are skipped.
set -euo pipefail

LLAMA_BUILD=b13072
LLAMA_URL="https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_BUILD/llama-$LLAMA_BUILD-bin-ubuntu-vulkan-x64.tar.gz"
HF="https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/main"
MODEL_FILES=(
  "UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf 20516282464"
  "UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf 11520258240"
  "mmproj-BF16.gguf 902822144"
)
ICON_URL="https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/qwen.png"

AI="$HOME/ai"
REPO="$(cd "$(dirname "$0")" && pwd)"
say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

say "Packages"
pkgs=(vulkan-icd-loader vulkan-tools python libnotify)
lspci | grep -qiE '(vga|3d).*(amd|ati)' && pkgs+=(vulkan-radeon)
missing=()
for p in "${pkgs[@]}"; do pacman -Qq "$p" >/dev/null 2>&1 || missing+=("$p"); done
if ((${#missing[@]})); then omarchy pkg add "${missing[@]}"; else echo "already installed"; fi
if lspci | grep -qiE '(vga|3d).*nvidia' && ! pacman -Qq nvidia-utils >/dev/null 2>&1; then
  echo "NVIDIA card found but nvidia-utils is missing. Install the NVIDIA driver first (see README)." >&2
  exit 1
fi

say "llama.cpp $LLAMA_BUILD"
if [[ -x "$AI/llama.cpp/llama-server" ]] && "$AI/llama.cpp/llama-server" --version 2>&1 | grep -q "build ${LLAMA_BUILD#b}"; then
  echo "already installed"
else
  mkdir -p "$AI/llama.cpp"
  tmp="$(mktemp -d)"
  curl -fL --progress-bar -o "$tmp/llama.tar.gz" "$LLAMA_URL"
  tar -xzf "$tmp/llama.tar.gz" -C "$tmp"
  rm -rf "$AI/llama.cpp" && mkdir -p "$AI/llama.cpp"
  # The archive holds one top-level folder; its contents go into ~/ai/llama.cpp.
  cp -a "$(find "$tmp" -name llama-server -printf '%h' -quit)"/. "$AI/llama.cpp/"
  rm -rf "$tmp"
fi

say "Model files (~33 GB)"
mkdir -p "$AI/models"
for entry in "${MODEL_FILES[@]}"; do
  read -r path size <<<"$entry"
  dest="$AI/models/$(basename "$path")"
  if [[ -f "$dest" && "$(stat -c %s "$dest")" == "$size" ]]; then
    echo "$(basename "$path"): already downloaded"
  else
    echo "$(basename "$path")"
    curl -fL -C - --progress-bar -o "$dest" "$HF/$path"
  fi
done

say "Scripts"
install -Dm755 "$REPO/bin/run-qwen4.sh" "$AI/run-qwen4.sh"
install -Dm755 "$REPO/bin/claude-local" "$HOME/.local/bin/claude-local"
echo "~/ai/run-qwen4.sh, ~/.local/bin/claude-local"

say "LLM Manager bar widget"
PLUGIN="$HOME/.config/omarchy/plugins/lexcode.llm-manager"
if [[ -e "$PLUGIN" && "$(readlink -f "$PLUGIN")" == "$REPO" ]]; then
  echo "already linked"
elif [[ -e "$PLUGIN" ]]; then
  echo "$PLUGIN already exists and isn't this repo; left as it is."
else
  mkdir -p "$(dirname "$PLUGIN")"
  ln -s "$REPO" "$PLUGIN"
  echo "linked $PLUGIN -> $REPO"
fi
if omarchy plugin list 2>/dev/null | grep -qE '^lexcode\.llm-manager +enabled'; then
  echo "already on the bar"
else
  omarchy plugin enable lexcode.llm-manager --section right
fi

say "Qwen Chat launcher"
omarchy webapp install "Qwen Chat" http://127.0.0.1:8888/ "$ICON_URL"

say "Done"
echo "Click the brain icon on the bar and press Start (or run ~/ai/run-qwen4.sh)."
echo "Then open the chat: Super+Space -> Qwen Chat, or Open chat in the widget."
echo "If the icon doesn't show up, run: omarchy restart shell"
