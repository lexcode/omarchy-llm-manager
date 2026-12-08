# LLM Manager

An Omarchy bar widget (`lexcode.llm-manager`) that turns the local `llama-server`
(started by `~/ai/run-qwen4.sh`) on and off, picks which GPU(s) it runs on, and
tracks how much electricity it uses and what that costs.

![The LLM Manager popup open below its bar icon: the model is ready at 53.5 tok/s on both GPUs, drawing 70 W](preview.png)

It also comes with an installer that sets up the server itself (llama.cpp and
the Qwen4-35B-A3B model) and a **Qwen Chat** launcher for the chat page.

Everything runs on your machine. The server only listens on `127.0.0.1`, so
nothing on your network can reach it.

## Install

```bash
omarchy plugin add https://github.com/lexcode/omarchy-llm-manager --enable
~/.config/omarchy/plugins/lexcode.llm-manager/install.sh
```

The first line adds the widget to the bar, on the right by default. The
second sets up the model server it controls. You can run it again at any
time, because it skips anything that's already done.

If you already run your own `llama-server` on port 8888, you only need the
first line. The widget picks up a server you started yourself.

### What you need

| | Tested setup | Minimum |
|---|---|---|
| OS | Omarchy (Arch + Hyprland) | Omarchy |
| GPUs | AMD RX 9060 XT 16 GB + NVIDIA RTX 3060 12 GB | ~28 GB of VRAM across your cards, or one 12 GB+ card in single-GPU mode |
| RAM | 32 GB | 32 GB |
| Disk | | ~35 GB free in `~/ai` |

**GPU drivers.** The Omarchy installer already sets up drivers for any card it
finds. If you add a card later:

- AMD: `install.sh` adds `vulkan-radeon` itself.
- NVIDIA: install the driver first. On the tested PC that's
  `nvidia-open-dkms` and `nvidia-utils`. See the
  [Arch wiki](https://wiki.archlinux.org/title/NVIDIA). Reboot afterwards.

To check, run `vulkaninfo --summary`. Every card should be listed.

### What `install.sh` does

1. Installs packages: `vulkan-icd-loader`, `vulkan-tools`, `python`,
   `libnotify`, and `vulkan-radeon` if you have an AMD card. This goes through
   `omarchy pkg add`, so it may ask for your password.
2. Downloads llama.cpp release **b13072** (the Vulkan build) into
   `~/ai/llama.cpp`.
3. Downloads the model files (~33 GB) from
   [unsloth/Qwen4-35B-A3B-GGUF](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF)
   into `~/ai/models`. If a download is interrupted, run the script again and
   it picks up where it stopped.
   - `UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf` and
     `-00002-of-00002.gguf`: the model.
   - `mmproj-BF16.gguf`: lets the model read images.
4. Copies `bin/run-qwen4.sh` to `~/ai/run-qwen4.sh` and `bin/claude-local` to
   `~/.local/bin/claude-local`.
5. Puts the widget on the bar if it isn't there yet. When run from a clone
   somewhere else, it links that clone into the plugins folder first (see
   Development).
6. Adds the **Qwen Chat** launcher (`omarchy webapp install`).

If the brain icon doesn't show up on the bar, run `omarchy restart shell`.

**On a different PC:** `amd` and `nvidia` mean `Vulkan0` and `Vulkan1`, which
is the order on the tested PC. Check yours with
`~/ai/llama.cpp/llama-server --list-devices`. If it differs, or you have only
one card, edit the `case` lines in `bin/run-qwen4.sh` and run `install.sh`
again. The card names are in `tools/llmctl.py` and `i18n/en.json`.

## Update

```bash
omarchy plugin update lexcode.llm-manager
~/.config/omarchy/plugins/lexcode.llm-manager/install.sh
```

The second line copies any updated scripts into place and fetches a newer
llama.cpp if the update moved to one.

## Uninstall

```bash
~/.config/omarchy/plugins/lexcode.llm-manager/uninstall.sh   # add --models to delete the 33 GB of model files
omarchy plugin disable lexcode.llm-manager
omarchy plugin remove lexcode.llm-manager
```

`uninstall.sh` removes llama.cpp, the scripts and the Qwen Chat launcher. It
leaves the GPU drivers and your energy history
(`~/.local/state/lexcode-llm-manager/`) in place.

## Using it

The widget is the brain icon (󰧑) on the right of the bar.

- **Left-click** opens the popup.
- **Right-click** starts or stops the server without opening anything.

The icon is dimmed when the server is off, pulses while it starts, loads or
stops, and turns the accent colour when it's ready. While it runs, the bar
shows the current power draw (or today's cost, or nothing; see settings).

### The popup

- **Status line:** Off / Starting / Loading model / Ready, how long it has been
  up, and the generation speed of the last reply (tok/s).
- **Auto-stop countdown** and a **"Keeping the PC awake"** line when they apply.
- **Start / Stop**, **Open chat** (the llama.cpp web UI at
  `http://127.0.0.1:8888`, shown when ready) and **Log** (opens a terminal
  following `~/ai/server.log`).
- **GPUs:** pick *Both*, *RX 9060 XT* or *RTX 3060*. Each card shows its power
  in watts, its VRAM use, and a filled dot when the server is using it. A
  new choice applies the next time the server starts. If it's running, a
  **Restart to apply** button appears.
- **Electricity:** the power draw right now and its cost per hour, then energy
  and cost for this session (or the last one), today, this month and all
  time, plus a bar chart of the last 7 days (hover a bar for its numbers).

You get a notification when the model is ready, if it dies while starting, or
when auto-stop shuts it down.

## GPU modes

`run-qwen4.sh` reads the `LLM_GPUS` environment variable, which the widget
sets on start:

| Mode     | `LLM_GPUS` | llama.cpp flags                                   | Measured speed | VRAM used        |
|----------|------------|---------------------------------------------------|----------------|------------------|
| Both     | `both` (or unset) | `--device Vulkan0,Vulkan1 --tensor-split 52,48` | ~55 tok/s   | 14.7 + 9.5 GB    |
| RX 9060 XT | `amd`    | `--device Vulkan0 --n-cpu-moe 23`                 | ~27.6 tok/s    | 14.9 of 16 GB    |
| RTX 3060 | `nvidia`   | `--device Vulkan1 --n-cpu-moe 25`                 | ~21.8 tok/s    | 11.4 of 12 GB    |

Vulkan0 is the RX 9060 XT and Vulkan1 is the RTX 3060
(`~/ai/llama.cpp/llama-server --list-devices`).

**Single-GPU mode.** The model doesn't fit on one card, so the mixture-of-experts
(MoE) weights of the first N layers stay in system RAM. llama.cpp's automatic
`--fit` can't work this out on its own, because the script's
`-ot per_layer_token_embd=CPU` flag switches it off. That's why N is set by
hand. Override it with `LLM_CPU_MOE` if you change context size or model: a
lower N is faster but uses more VRAM. The RX 9060 XT also drives the display,
so leave it about 1 GB of headroom.

Running `run-qwen4.sh` with no `LLM_GPUS` behaves exactly like the original
script. A copy of the original is at `~/ai/run-qwen4.sh.bak`.

## Electricity metering

- Each GPU reports its own power: the RX 9060 XT through amdgpu's
  `power1_average` in sysfs, the RTX 3060 through `nvidia-smi`.
- While the server runs, the widget counts the full draw of each card in use,
  including its normal idle draw. It adds a fixed **unmeasured watts** figure
  (default 30 W) for the CPU, RAM and power-supply losses, because the CPU's
  power counter (RAPL) can't be read without root.
- Energy is added up every 3 s (the average of two readings × the time between
  them). A gap of more than 60 s, such as the shell being stopped or the PC
  asleep, is skipped rather than guessed.
- Cost is energy × the **unit price** (default €0.3727 per kWh, one flat rate).
- Totals are kept per day in `~/.local/state/lexcode-llm-manager/energy.json`,
  so they survive shell restarts. Days older than 400 days are folded into
  the all-time total.

## Auto-stop after idle

The server stops on its own after it has answered nothing for **30 minutes**
(change it in settings; `0` turns it off).

"Idle" is measured from the last activity:

- `llama-server` writes to its log for every request, but not for `/health`
  checks. So the log's last-modified time marks the last request.
- A request that is still being processed (`/slots` → `is_processing`) always
  counts as active, so a long answer is never cut off.

The popup shows the countdown ("Auto-stop in 24m", or "Working…" during a
request). When it stops, a notification says how much per hour it saved.

## Keep-awake

While the server is **busy**, the widget blocks suspend with a systemd
inhibitor (`systemd-inhibit --what=sleep --mode=block`). Busy means it is
loading the model, answering, or has answered in the last 2 minutes. The
2-minute window covers the gaps between an agent's requests.

- It blocks **suspend only**. The screen still locks on idle as usual, so
  leaving the PC is still safe.
- The block is lifted when the server goes quiet, stops, or the setting is
  turned off. Check it with `systemd-inhibit --list` (who: *LLM Manager*).

Together: after 2 quiet minutes the PC may suspend again, and after 30 the
server shuts itself off.

## Settings

Change these in the widget's settings, or from a terminal with
`omarchy bar set lexcode.llm-manager <key> <value>`.

| Key               | Default  | Meaning |
|-------------------|----------|---------|
| `unitPrice`       | `0.3727` | Price of one kWh |
| `currency`        | `€`      | Currency symbol |
| `extraWatts`      | `30`     | Watts added for parts that don't report power (CPU, RAM, PSU loss) |
| `autoStopMinutes` | `30`     | Stop after this many idle minutes; `0` = never |
| `keepAwake`       | `true`   | Block suspend while the server is busy |
| `barLabel`        | `Watts`  | What the bar shows while running: `Watts`, `Cost today` or `Icon only` |

## Command line

```bash
# From the shell (IPC)
omarchy-shell lexcode.llm-manager start | stop | toggle | open | close

# The helper directly
tools/llmctl.py status [--extra-watts W] [--light]   # JSON status
tools/llmctl.py start [both|amd|nvidia]
tools/llmctl.py stop                                 # SIGTERM, SIGKILL after 15 s
tools/llmctl.py mode both|amd|nvidia                 # GPU choice for next start
```

`start` moves the previous log to `~/ai/server.log.1` and starts the server
detached from the shell, so a shell restart doesn't kill it. The widget also
notices a server started from a terminal, as long as it listens on port 8888.

## Qwen Chat launcher

Press **Super+Space** and choose **Qwen Chat**, or click **Open chat** in the
widget. Either way, it opens `http://127.0.0.1:8888/` in its own window. The
launcher only opens the page; it doesn't start the model. If you see a
connection error, start the server first.

Hotkey (optional): add this line to `~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + SHIFT + Q", "Qwen Chat", { webapp = "http://127.0.0.1:8888/", focus = true })
```

## Without the widget

```bash
~/ai/run-qwen4.sh                    # both GPUs; Ctrl+C stops it
LLM_GPUS=amd ~/ai/run-qwen4.sh       # one card
~/ai/run-qwen4.sh -c 32768           # extra flags go straight to llama-server
```

It's ready when the log shows `listening on http://127.0.0.1:8888`.

## Other tools on the local model

The server also offers an OpenAI-compatible API at `http://127.0.0.1:8888/v1`.

- **Claude Code:** `claude-local` runs Claude Code against the local server.
  Plain `claude` is not affected. If the server isn't up yet, it tells you to
  start it.
- **Pi agent:** merge `config/pi-models.json` into the `providers` section of
  `~/.pi/agent/models.json`, then choose the `llama-cpp` / `qwen4` model.

## Troubleshooting

- **Chat window shows a connection error:** the server is off or still
  loading. Start it from the widget and wait for *Ready*.
- **Stuck on "Loading model", or the server dies while starting:** open
  **Log** in the widget (or read `~/ai/server.log`). Usually this means a
  card is out of memory. Close games and other GPU apps, or raise
  `LLM_CPU_MOE` in single-GPU mode.
- **A GPU shows no watts, or is missing:** `vulkaninfo --summary` and
  `nvidia-smi` should both list it. A missing NVIDIA card usually means its
  driver isn't installed, or the PC hasn't been rebooted since it was.
- **`radv is not a conformant Vulkan implementation` warning:** harmless. You
  can ignore it.
- **The widget doesn't change after you edit its files:** run
  `omarchy restart shell` (see Development).

## Updating llama.cpp

Change `LLAMA_BUILD` in `install.sh` to a release tag from the
[releases page](https://github.com/ggml-org/llama.cpp/releases), then run
`./install.sh`. If the new build misbehaves, set the old tag back and run it
again.

## Files

| Path | What |
|------|------|
| `manifest.json` | Plugin manifest and settings schema |
| `BarWidget.qml` | Bar pill, popup, polling, auto-stop and keep-awake |
| `tools/llmctl.py` | Finds the server, starts/stops it, reads GPU power, meters energy |
| `i18n/en.json` | UI strings |
| `preview.png` | Screenshot for this README |
| `install.sh` / `uninstall.sh` | Set everything up on a PC / remove it again |
| `bin/run-qwen4.sh` | Launch script (reads `LLM_GPUS`, `LLM_CPU_MOE`); installed to `~/ai/run-qwen4.sh` |
| `bin/claude-local` | Claude Code on the local model; installed to `~/.local/bin/claude-local` |
| `config/pi-models.json` | Pi provider for the local server |
| `~/ai/llama.cpp/` | llama.cpp binaries |
| `~/ai/models/` | Model files (~33 GB) |
| `~/ai/server.log` | Server log (`server.log.1` is the previous run) |
| `~/.local/state/lexcode-llm-manager/energy.json` | Energy totals and the saved GPU choice |
| `~/.local/share/applications/Qwen Chat.desktop` | Launcher entry |

**Edit the scripts in `bin/`, not the installed copies.** Then run
`install.sh` to copy them over.

## Development

To work on the plugin, clone it outside the plugins folder and let
`install.sh` link it in:

```bash
git clone git@github.com:lexcode/omarchy-llm-manager.git ~/code/omarchy-llm-manager
~/code/omarchy-llm-manager/install.sh
```

The plugin then lives in `~/code/omarchy-llm-manager` and is symlinked to
`~/.config/omarchy/plugins/lexcode.llm-manager`. Because of the symlink, saving
a file does **not** reload it. Run `omarchy restart shell` after an edit.
`omarchy plugin validate` refuses the symlink, so validate the real folder:

```bash
omarchy plugin validate ~/code/omarchy-llm-manager
```

## License

MIT. See [LICENSE](LICENSE).
