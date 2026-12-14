#!/bin/bash
# Installs a local Qwen chat on an Omarchy PC, sized to the machine it runs on:
#   llama.cpp (Vulkan build)  -> ~/ai/llama.cpp
#   the best model that fits  -> ~/ai/models   (2.5-33 GB depending on your RAM and GPUs; downloads resume)
#   run-llm.sh                -> ~/ai/run-llm.sh
#   claude-local              -> ~/.local/bin/claude-local
#   LLM Manager bar widget    -> ~/.config/omarchy/plugins/lexcode.llm-manager (link to this repo)
#   "Qwen Chat" launcher      -> app launcher (Super+Space)
# Safe to run again: finished downloads are skipped.
#   ./install.sh                  pick the model automatically
#   ./install.sh --list           show what fits this machine, and exit
#   ./install.sh --model qwen3-8b install a specific model from config/models.json
set -euo pipefail

LLAMA_BUILD=b13072
LLAMA_URL="https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_BUILD/llama-$LLAMA_BUILD-bin-ubuntu-vulkan-x64.tar.gz"
ICON_URL="https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/qwen.png"

AI="$HOME/ai"
REPO="$(cd "$(dirname "$0")" && pwd)"
CTL=(python3 "$REPO/tools/llmctl.py")
say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

WANTED=""
while (($#)); do
  case "$1" in
    --list)  "${CTL[@]}" models; exit 0 ;;
    --model) WANTED="${2:?--model needs an id (see --list)}"; shift 2 ;;
    *)       echo "usage: $0 [--list] [--model ID]" >&2; exit 2 ;;
  esac
done

say "This machine"
"${CTL[@]}" models

say "Packages"
pkgs=(vulkan-icd-loader vulkan-tools python libnotify)
lspci | grep -qiE '(vga|3d).*(amd|ati)' && pkgs+=(vulkan-radeon)
lspci | grep -qiE '(vga|3d).*intel' && pkgs+=(vulkan-intel)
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

say "Model"
MODEL_ID="" MODEL_NAME="" MODEL_REPO="" FITS="" FILES=() total=0
while read -r kind a b; do
  case "$kind" in
    model) MODEL_ID="$a"; MODEL_NAME="${b//_/ }" ;;
    repo)  MODEL_REPO="$a" ;;
    fits)  FITS="$a" ;;
    file)  FILES+=("$a $b"); total=$((total + b)) ;;
  esac
done < <("${CTL[@]}" plan ${WANTED:+--model "$WANTED"})
[[ -n "$MODEL_ID" ]] || { echo "Could not choose a model." >&2; exit 1; }
echo "$MODEL_NAME ($((total / 1000000000)) GB)${WANTED:+, as requested}"
if [[ "$FITS" == no ]]; then
  echo "Warning: this is bigger than the memory this machine can spare. It may not load, or will swap badly." >&2
  echo "Pick a smaller one with: $0 --model ID   (see --list)" >&2
fi
HF="https://huggingface.co/$MODEL_REPO/resolve/main"
mkdir -p "$AI/models"
for entry in "${FILES[@]}"; do
  read -r path size <<<"$entry"
  dest="$AI/models/$(basename "$path")"
  if [[ -f "$dest" && "$(stat -c %s "$dest")" == "$size" ]]; then
    echo "$(basename "$path"): already downloaded"
  else
    echo "$(basename "$path")"
    curl -fL -C - --progress-bar -o "$dest" "$HF/$path"
  fi
done
echo "$MODEL_ID" > "$AI/model"

say "Scripts"
install -Dm755 "$REPO/bin/run-llm.sh" "$AI/run-llm.sh"
install -Dm755 "$REPO/bin/claude-local" "$HOME/.local/bin/claude-local"
echo "~/ai/run-llm.sh, ~/.local/bin/claude-local"
[[ -e "$AI/run-qwen4.sh" ]] && echo "Note: ~/ai/run-qwen4.sh from an older install is still there; run-llm.sh replaces it."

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
echo "Click the brain icon on the bar and press Start (or run ~/ai/run-llm.sh)."
echo "Then open the chat: Super+Space -> Qwen Chat, or Open chat in the widget."
echo "If the icon doesn't show up, run: omarchy restart shell"
