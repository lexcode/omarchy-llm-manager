#!/bin/bash
# Installs a local Qwen chat on an Omarchy PC, sized to the machine it runs on:
#   llama.cpp (Vulkan build)  -> ~/ai/llama.cpp
#   the best model that fits  -> ~/ai/models   (2.5-33 GB depending on your RAM and GPUs; downloads resume)
#   run-llm.sh                -> ~/ai/run-llm.sh (and ~/ai/run-qwen4.sh, kept as a link for old keybinds)
#   claude-local              -> ~/.local/bin/claude-local
#   LLM Manager bar widget    -> ~/.config/omarchy/plugins/lexcode.llm-manager (link to this repo)
#   "Qwen Chat" launcher      -> app launcher (Super+Space)
# Safe to run again: finished downloads are skipped, and the installed model stays unless you pick another.
#   ./install.sh                  show what fits this machine, ask for the model and where to run it
#   ./install.sh --yes            take the defaults without asking (also when there's no terminal)
#   ./install.sh --list           show what fits this machine, and exit
#   ./install.sh --model qwen3-8b install a specific model from config/models.json
#   ./install.sh --model muse-glimmer-1.5-30b --with draft   also its optional file
#   ./install.sh --mode cpu       run on: cpu, all, gpu0, gpu1, ... (see the list it prints)
set -euo pipefail

LLAMA_BUILD=b13072
LLAMA_URL="https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_BUILD/llama-$LLAMA_BUILD-bin-ubuntu-vulkan-x64.tar.gz"
ICON_URL="https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/qwen.png"

AI="$HOME/ai"
REPO="$(cd "$(dirname "$0")" && pwd)"
CTL=(python3 "$REPO/tools/llmctl.py")
say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

# Everything from here on asks tools/llmctl.py about the machine, so Python comes first.
if ! command -v python3 >/dev/null 2>&1; then
  say "Python"
  omarchy pkg add python
fi

WANTED="" MODE="" WITH="" ASK=1
[[ -t 0 ]] || ASK=0
while (($#)); do
  case "$1" in
    --list)  "${CTL[@]}" models; exit 0 ;;
    --model) WANTED="${2:?--model needs an id (see --list)}"; shift 2 ;;
    --with)  WITH="${2:?--with needs the optional file: draft}"; shift 2 ;;
    --mode)  MODE="${2:?--mode needs cpu, all, gpu0, ...}"; shift 2 ;;
    --yes)   ASK=0; shift ;;
    *)       echo "usage: $0 [--list] [--yes] [--model ID] [--with draft] [--mode MODE]" >&2; exit 2 ;;
  esac
done

# Check --mode now, not after a download that can take an hour.
if [[ -n "$MODE" ]]; then
  valid=($("${CTL[@]}" modes | grep -v '^default ' | awk '{print $1}'))
  if [[ " ${valid[*]} " != *" $MODE "* ]]; then
    echo "unknown --mode '$MODE'; this machine has: ${valid[*]}" >&2
    exit 2
  fi
fi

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
  mkdir -p "$AI"
  # Inside ~/ai, so that the swap below is a rename and can't stop halfway.
  tmp="$(mktemp -d "$AI/llama.cpp.XXXXXX")"
  curl -fL --progress-bar -o "$tmp/llama.tar.gz" "$LLAMA_URL"
  tar -xzf "$tmp/llama.tar.gz" -C "$tmp"
  # The archive holds one top-level folder, which becomes ~/ai/llama.cpp.
  new="$(find "$tmp" -name llama-server -printf '%h' -quit)"
  if ! "$new/llama-server" --version >/dev/null 2>&1; then
    echo "The new llama.cpp doesn't run on this machine; the installed one was left as it is." >&2
    rm -rf "$tmp"
    exit 1
  fi
  if [[ -d "$AI/llama.cpp" ]]; then
    # Kept, so that a build that misbehaves can be undone without a download (see the README).
    rm -rf "$AI/llama.cpp.old"
    mv "$AI/llama.cpp" "$AI/llama.cpp.old"
  fi
  mv "$new" "$AI/llama.cpp"
  rm -rf "$tmp"
fi

# Reads `llmctl.py plan` into MODEL_ID, MODEL_NAME, MODEL_REPO, FITS, FILES and total.
plan() {
  MODEL_ID="" MODEL_NAME="" MODEL_REPO="" FITS="" FILES=() total=0
  local kind a b c
  while read -r kind a b c; do
    case "$kind" in
      model) MODEL_ID="$a" ;;
      name)  MODEL_NAME="$a${b:+ $b}${c:+ $c}" ;;
      repo)  MODEL_REPO="$a" ;;
      fits)  FITS="$a" ;;
      file)  FILES+=("$a $b $c"); total=$((total + b)) ;;
    esac
  done < <("${CTL[@]}" plan "$@" ${WITH:+--with "$WITH"})
  [[ -n "$MODEL_ID" ]]
}

say "Model"
plan ${WANTED:+--model "$WANTED"} || exit 1
if [[ -z "$WANTED" ]] && ((ASK)); then
  # The default is an interrupted download, else the model already installed, else the
  # suggestion for this machine.
  "${CTL[@]}" models | tail -n +4
  default="$MODEL_ID"
  while :; do
    read -rp "Model to install [$default]: " answer
    plan --model "${answer:-$default}" && break
  done
fi
echo "$MODEL_NAME ($((total / 1000000000)) GB)"
if [[ "$FITS" == no ]]; then
  echo "Warning: this is bigger than the memory this machine can spare. It may not load, or will swap badly." >&2
  echo "Pick a smaller one with: $0 --model ID   (see --list)" >&2
fi
HF="https://huggingface.co/$MODEL_REPO/resolve/main"
mkdir -p "$AI/models"
# Remembered until the download finishes, so a re-run after an interruption offers it again.
echo "$MODEL_ID" > "$AI/model.pending"
for entry in "${FILES[@]}"; do
  read -r path size sha <<<"$entry"
  dest="$AI/models/$(basename "$path")"
  if [[ -f "$dest" && "$(stat -c %s "$dest")" == "$size" ]]; then
    echo "$(basename "$path"): already downloaded"
  else
    echo "$(basename "$path")"
    curl -fL -C - --progress-bar -o "$dest" "$HF/$path"
    if [[ "$sha" != - ]] && ! sha256sum --status -c <<<"$sha  $dest"; then
      # At its full size a damaged file would pass for a finished download next time.
      rm -f "$dest"
      echo "$(basename "$path") doesn't match its checksum, so it was removed. Run this again to download it again." >&2
      exit 1
    fi
  fi
done
echo "$MODEL_ID" > "$AI/model"
rm -f "$AI/model.pending"

say "Run on"
modes="$("${CTL[@]}" modes --model "$MODEL_ID")"
grep -v '^default ' <<<"$modes"
DEFAULT_MODE="$(sed -n 's/^default //p' <<<"$modes")"
ids=($(grep -v '^default ' <<<"$modes" | awk '{print $1}'))
if [[ -z "$MODE" ]] && ((ASK)) && ((${#ids[@]} > 1)); then
  while :; do
    read -rp "Run on [$DEFAULT_MODE]: " MODE
    MODE="${MODE:-$DEFAULT_MODE}"
    [[ " ${ids[*]} " == *" $MODE "* ]] && break
    echo "Choose one of: ${ids[*]}"
  done
fi
MODE="${MODE:-$DEFAULT_MODE}"
"${CTL[@]}" mode "$MODE"
echo "$MODE (change it any time in the widget)"
if [[ -d "$HOME/.pi/agent" ]]; then
  say "Pi agent"
  # Kept in step from now on: starting the server or switching model or mode updates it too.
  "${CTL[@]}" pi --sync
fi

say "Scripts"
install -Dm755 "$REPO/bin/run-llm.sh" "$AI/run-llm.sh"
install -Dm755 "$REPO/bin/claude-local" "$HOME/.local/bin/claude-local"
echo "~/ai/run-llm.sh, ~/.local/bin/claude-local"
if [[ -e "$AI/run-qwen4.sh" && ! -L "$AI/run-qwen4.sh" ]]; then
  # An older install's launcher: keep the name working for keybinds and scripts (LLM_GPUS still works).
  ln -sf run-llm.sh "$AI/run-qwen4.sh"
  echo "~/ai/run-qwen4.sh now points to run-llm.sh"
fi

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
# A newly linked plugin is unknown to a running shell until it rescans its plugins folder.
omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true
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
