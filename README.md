<p align="center">
  <img src="assets/cover.png" alt="llm-manager: the white brain icon from the bar, with a power trace of the model loading, answering and going idle" width="720">
</p>

# LLM Manager

An Omarchy bar widget (`lexcode.llm-manager`) that turns the local `llama-server`
(started by `~/ai/run-llm.sh`) on and off, picks the model and which GPU(s) or
the CPU it runs on, and tracks how much electricity it uses and what that costs.

![The LLM Manager popup open below its bar icon: the model is ready at 53.5 tok/s on both GPUs, drawing 70 W](preview.png)

It also comes with an installer that sets up the server itself (llama.cpp and
a Qwen model chosen to fit the machine, or [Muse Glimmer 1.5](#muse-glimmer-15) if you pick it) and a **Qwen Chat** launcher for the
chat page. Nothing is tied to one PC: it looks at the CPU, RAM and GPUs it finds,
so the same install works on a two-GPU desktop and on a laptop with only an
integrated GPU. See [Hardware, models and run modes](#hardware-models-and-run-modes).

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

| | Tested setups | Minimum |
|---|---|---|
| OS | Omarchy (Arch + Hyprland) | Omarchy |
| Desktop | AMD RX 9060 XT 16 GB + NVIDIA RTX 3060 12 GB, 32 GB RAM | |
| Laptop | Ryzen 5 3500U (Vega 8 iGPU only), 21 GB RAM, CPU mode | |
| Memory | | 8 GB of RAM runs the 4B model, about 20 GB the 30B-A3B |
| Disk | | 3 to 35 GB free in `~/ai`, depending on the model |

The installer suggests the biggest model in `config/models.json` that fits your
RAM plus the VRAM of any discrete GPU, and lets you pick another. A GPU is
**not** required.

**GPU drivers.** The Omarchy installer already sets up drivers for any card it
finds. If you add a card later:

- AMD / Intel: `install.sh` adds `vulkan-radeon` / `vulkan-intel` itself.
- NVIDIA: install the driver first. On the tested PC that's
  `nvidia-open-dkms` and `nvidia-utils`. See the
  [Arch wiki](https://wiki.archlinux.org/title/NVIDIA). Reboot afterwards.

To check, run `vulkaninfo --summary`. Every card should be listed.

### What `install.sh` does

1. Prints what it found (CPU, RAM, GPUs) and the model list: size, whether
   it fits, and which one is **suggested**, **installed** or already
   **downloaded** (`./install.sh --list` does only this).
2. Installs packages: `vulkan-icd-loader`, `vulkan-tools`, `python`,
   `libnotify`, plus `vulkan-radeon` or `vulkan-intel` if you have that GPU.
   This goes through `omarchy pkg add`, so it may ask for your password.
3. Downloads llama.cpp release **b13072** (the Vulkan build) into
   `~/ai/llama.cpp`. The build it replaces is kept in `~/ai/llama.cpp.old`.
4. Asks which model to install. Press Enter for the default: the model you
   already have, or on a first install the suggestion. It downloads it into
   `~/ai/models` (2.5 to 33 GB). If a download is interrupted, run the script
   again and it picks up where it stopped. The choice is saved in `~/ai/model`.
5. Asks where to run it (*Run on*): every mode this machine has, each marked
   with whether the model fits there. The default is the saved choice, else
   the machine's default.
6. Copies `bin/run-llm.sh` to `~/ai/run-llm.sh` and `bin/claude-local` to
   `~/.local/bin/claude-local`. An old `~/ai/run-qwen4.sh` becomes a link to
   `run-llm.sh`, so keybinds that call it keep working.
7. Puts the widget on the bar if it isn't there yet. When run from a clone
   somewhere else, it links that clone into the plugins folder first (see
   Development).
8. Adds the **Qwen Chat** launcher (`omarchy webapp install`).

Without questions: `./install.sh --yes` takes the defaults (so does running it
without a terminal), and `--model ID` / `--mode MODE` answer them up front, e.g.
`./install.sh --model qwen3-8b --mode cpu`.

If the brain icon doesn't show up on the bar, run `omarchy restart shell`.

**On a different PC:** nothing to edit. Cards, their `VulkanN` names, the
model and the context size are all worked out when the server starts. If you
want to check what it decided, run `tools/llmctl.py hw` or look at the first
lines of `~/ai/server.log`.

## Update

```bash
omarchy plugin update lexcode.llm-manager
~/.config/omarchy/plugins/lexcode.llm-manager/install.sh
```

The second line copies any updated scripts into place and fetches a newer
llama.cpp if the update moved to one.

## Uninstall

```bash
~/.config/omarchy/plugins/lexcode.llm-manager/uninstall.sh   # add --models to delete the downloaded model files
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
- **Model:** the models you have downloaded; click one to switch. It applies
  at the next start (or **Restart to apply** while it runs). **Get more
  models** opens the installer in a terminal: it lists what fits, downloads the
  one you pick and makes it the model to run.
- **Context:** a slider for how many tokens the model can read at once. Its top
  follows the memory that is free: estimated while the server is off, measured
  while it runs (Intel GPUs don't report used memory, so there it stays an
  estimate). The knob stops at that limit and turns red when a measured limit is
  reached. **Automatic** drops your pick. A change applies at the next start, or
  with **Restart to apply**.
- **Run on:** the choices depend on the machine: *All GPUs* (only with two or
  more discrete GPUs), one entry per GPU, and *CPU only*. Each card shows its
  power in watts, its memory use, and a filled dot when the server is using it. A
  new choice applies the next time the server starts. If it's running, a
  **Restart to apply** button appears. If the model is too big for the
  choice (say *CPU only* with a model that needs the GPUs' memory too), a
  warning says so before you start. If an integrated GPU's shared memory is
  too small for it, the note says it will run on the CPU instead.
- **Electricity:** the power draw right now and its cost per hour, then energy
  and cost for this session (or the last one), today, this month and all
  time, plus a bar chart of the last 7 days (hover a bar for its numbers).

You get a notification when the model is ready, if it dies while starting, or
when auto-stop shuts it down.

## Hardware, models and run modes

`tools/llmctl.py hw` prints what the widget sees, and `llmctl.py models` shows
which catalog models fit. The server's command line is built from that every
time it starts, so nothing needs editing when you change PCs or add a card.

**Run modes** (`llmctl.py start MODE`, `~/ai/run-llm.sh MODE`):

| Mode | Meaning | Offered when |
|------|---------|--------------|
| `all` | Every discrete GPU, split by VRAM (or a split tuned for that pair) | Two or more discrete GPUs |
| `gpu0`, `gpu1`, ... | One GPU, in card order | One entry per GPU found |
| `cpu` | No GPU offload (`--device none`) | Always |

The default is `all` with two or more discrete GPUs, the one discrete GPU if
there is exactly one, and `cpu` otherwise. A GPU counts as **integrated** (an
APU's Vega, an Intel iGPU) when AMD's driver or the GPU's name says so or it
reports under 3 GB of dedicated VRAM, or for Intel when it isn't an Arc. Integrated GPUs share system RAM, so they
add nothing to the memory budget and are never chosen by default; try one with
`gpu0` and compare tok/s with `cpu`.

Old saved choices keep working: `both` becomes `all`, and `amd` / `nvidia`
become that vendor's first GPU (or the default if you no longer have one).
`LLM_GPUS=cpu ~/ai/run-llm.sh` also still works.

**Choosing a model.** `config/models.json` lists models best first. The
suggestion is the first one where `weights x 1.1 + 1 GiB` fits in
`(RAM - 3 GiB) + discrete VRAM`. MoE models can spill experts into RAM, which
is why a 24 GB card on a 16 GB PC still counts. The installer and the widget
also check each run mode on its own: *CPU only* counts RAM alone, one GPU
counts RAM plus that card. Add your own entry to the catalog to try another
model.

If sysfs doesn't give a card's memory size (an NVIDIA card without
`nvidia-smi`, an Intel Arc), the installer and the server start ask
`llama-server --list-devices` for it.

| Machine | Picked |
|---------|--------|
| 2 GPUs (28 GB VRAM) + 32 GB RAM | Qwen4 35B-A3B, 4-bit |
| 21 GB RAM, no discrete GPU | Qwen3 30B-A3B, 3-bit |
| 12 GB RAM, no discrete GPU | Qwen3 8B |
| 8 GB RAM, no discrete GPU | Qwen3 4B |

**Context size.** Left on automatic, it is picked from the memory left after the
model, using the model's KV-cache cost per token. The widget's slider (or
`llmctl.py ctx TOKENS`, `ctx auto` to go back) picks it by hand, from 4k up to
what the model supports, at most 1M. The pick is saved in `~/ai/ctx` and held to
what fits when the server starts; `LLM_CTX` wins over it and locks the slider.

**Single-GPU offload.** For models without a `cpu_moe_curve`, llama.cpp's own
`--fit` decides what goes on the GPU. Qwen4 uses `-ot per_layer_token_embd=CPU`,
which switches `--fit` off, so its `--n-cpu-moe` comes from the measured curve
in the catalog (12 GiB card: 25, 16 GiB: 23, 24 GiB and up: 0), the values
tested on the RX 9060 XT and RTX 3060 (~27.6 and ~21.8 tok/s alone, ~55 on
both).

**Overrides.** Put `KEY=VALUE` lines in `~/ai/llm.env` (or export them). To set
one for a single model, add its id: `LLM_CTX@muse-glimmer-1.5-30b=32768`. All of
them but `LLM_MODEL` can be set that way.

| Key | Effect |
|-----|--------|
| `LLM_MODEL` | Model id from the catalog, instead of the saved one |
| `LLM_CTX` | Context size in tokens |
| `LLM_THREADS` | CPU threads for generation (default: llama.cpp's own, the physical cores) |
| `LLM_CPU_MOE` | `--n-cpu-moe` for models that have a curve |
| `LLM_TENSOR_SPLIT` | e.g. `52,48`. Without it: the model's tuned split for these exact cards (Muse Glimmer on an RX 9060 XT + RTX 3060 uses `52,48`), else one proportional to VRAM. The order is the one `llmctl.py hw` lists the cards in |
| `LLM_ARGS` | Extra `llama-server` flags, e.g. `-b 4096 -ub 1024` (batch size), `-ngl 40` (GPU layers), `-ctk q8_0 -ctv q8_0` (KV cache type), `-fa off` (flash attention). They come last, so they win |

## Muse Glimmer 1.5

Meta's 30B model for coding and agents, from Meta's own
[GGUF repository](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF).
It is a dense model, so every token goes through all of it: it wants to sit
entirely in VRAM. It is never suggested on its own; you pick it.

```bash
./install.sh --model muse-glimmer-1.5-30b               # 15.7 GB
./install.sh --model muse-glimmer-1.5-30b --with draft  # and its drafter, 1.9 GB
```

The optional drafter (Meta's DFlash-2) makes replies faster by speculative
decoding. It is used whenever it is in `~/ai/models`; to turn it off, move it out
of there and restart the server. Downloads are checked against their SHA-256.

**Switching between Qwen and Glimmer.** Click the model in the widget and press
**Restart to apply**, or run `tools/llmctl.py model muse-glimmer-1.5-30b` (or
`qwen4-35b-a3b`) and restart. Both use the same address; only the model name
changes (`muse-glimmer`, `qwen4`).

**On two GPUs.** `all` puts part of the layers, and their share of the context, on
each card. The cards' memory isn't pooled, and they work one after the other, so
the second card adds room rather than speed. On an RX 9060 XT + RTX 3060 the
split is `52,48`, measured for Glimmer. To try another for Glimmer alone, put this
in `~/ai/llm.env`, in the order `llmctl.py hw` lists the cards:

```
LLM_TENSOR_SPLIT@muse-glimmer-1.5-30b=50,50
```

**Compared with Qwen4.** Measured with `tools/bench.py --ctx 98304 MODEL_ID` on an
RX 9060 XT 16 GB + RTX 3060 12 GB with 32 GB of RAM, Vulkan, llama.cpp b13072, one
run each, 20 December 2026. Glimmer had its drafter; Qwen4 has none here.

| | Qwen4 35B-A3B | Muse Glimmer 1.5 30B |
|---|---|---|
| Run on / context | all / 98304 | all / 98304 |
| Load | 166.5 s | 18.9 s |
| First token, short prompt | 0.42 s | 1.13 s |
| First token, long prompt | 2.25 s (3120 tokens) | 4.00 s (2479 tokens) |
| Prompt speed | 1421 tok/s | 656 tok/s |
| Generation speed (coding) | 54.5 tok/s | 34.6 tok/s |
| Coding answer, total time | 7.7 s (400 tokens) | 12.5 s (400 tokens) |
| Drafted tokens accepted | no drafter | 280 of 355 |
| Peak VRAM, RTX 3060 | 11.1 GiB | 9.3 GiB |
| Peak VRAM, RX 9060 XT | 11.5 GiB | 10.5 GiB |
| Peak server RAM, without the mapped model file | 1.3 GiB | 1.1 GiB |
| Tool call and answer correct | 10 of 10 | 10 of 10 |
| JSON schema followed | yes | yes |

Both got the same prompts, seeds, token limits and low reasoning effort, with
greedy sampling (temperature 1.0 for the tool calls). The long prompt is the same
text; the two count its tokens differently. The load times don't compare: they
depend on how much of the file is already in the disk cache, and Qwen4 took 24 to
167 s on this build. Qwen4 ran before the benchmark warmed up with a long prompt
as well as a short one; its other runs on this build read prompts at 1354 and
1446 tok/s. Without the drafter, Glimmer generated 19.5 tok/s in `llama-bench`.

**Known limits**

- Text only. Glimmer 1.5's image support needs a newer llama.cpp. b13548 has it,
  but on the tested PC it crashed inside NVIDIA's driver (620.85.02) while shutting
  down in 4 of 9 runs, with Qwen4 as well, so the installer stays on b13072.
- Contexts past about 100k tokens are untested here.
- The 4-bit context cache Meta describes needs a llama.cpp change that isn't
  merged yet, so the cache is 16-bit: 13 KiB per token, about 1.2 GiB at 98k.

## Electricity metering

- Each GPU reports its own power: AMD through amdgpu's `power1_average` in
  sysfs (when the card has it), NVIDIA through `nvidia-smi`.
- While the server runs, the widget counts the full draw of each card in use,
  including its normal idle draw. It adds a fixed **unmeasured watts** figure
  (default 30 W) for the CPU, RAM and power-supply losses, because the CPU's
  power counter (RAPL) can't be read without root. In `cpu` mode nothing is
  measured, so that figure is the whole estimate and the popup says so. Set it
  to what your machine really pulls under load (roughly 15 to 25 W for a
  laptop, 60 to 120 W for a desktop) for sensible costs.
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
tools/llmctl.py start [MODE]                         # cpu, all, gpu0, gpu1, ...
tools/llmctl.py stop                                 # SIGTERM, SIGKILL after 15 s
tools/llmctl.py mode MODE                            # choice for next start
tools/llmctl.py model ID                             # switch to another downloaded model
tools/llmctl.py hw                                   # what this machine has (JSON)
tools/llmctl.py models                               # the catalog: fits, downloaded, suggested
tools/llmctl.py modes [--model ID]                   # where it can run, and whether it fits there
tools/llmctl.py ctx TOKENS|auto                      # context size for the next start
tools/bench.py MODEL_ID [MODEL_ID...]                # compare models (stop the server first)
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
~/ai/run-llm.sh                      # saved or default mode; Ctrl+C stops it
~/ai/run-llm.sh cpu                  # a mode: cpu, all, gpu0, gpu1, ...
~/ai/run-llm.sh cpu -c 8192          # anything after the mode goes to llama-server
```

It's ready when the log shows `listening on http://127.0.0.1:8888`.

## Other tools on the local model

The server also offers an OpenAI-compatible API at `http://127.0.0.1:8888/v1`.

- **Claude Code:** `claude-local` runs Claude Code against the local server,
  with the model name and context size the server reports. Plain `claude` is
  not affected. If the server isn't up yet, it tells you to start it.
- **OpenCode:** add a provider to `~/.config/opencode/opencode.json`. The model
  key is the name the server serves the model under (`qwen4`, `muse-glimmer`):

  ```json
  "provider": {
    "llm-manager": {
      "npm": "@ai-sdk/openai-compatible",
      "options": { "baseURL": "http://127.0.0.1:8888/v1" },
      "models": { "qwen4": { "name": "Qwen4" }, "muse-glimmer": { "name": "Muse Glimmer 1.5" } }
    }
  }
  ```
- **Pi agent:** nothing to do. If Pi is installed (`~/.pi/agent` exists), its
  `llama-cpp` provider in `~/.pi/agent/models.json` is kept in step with the
  model: the installer writes it, and so does every start (widget or
  `run-llm.sh`) and every switch of model or *Run on*. Other providers and
  settings in the file are kept, and a file that isn't valid JSON is left
  alone with a warning. Choose the `llama-cpp` model in Pi. Its id is the
  name the server serves the model under (`qwen4` for Qwen4, as before; the
  catalog id for others). Images are offered only if the model has a vision
  projector (Qwen4 does, Qwen3 doesn't), and `contextWindow` is the context
  the server runs with. To do it by hand: `tools/llmctl.py pi` prints the
  entry, `pi --write` writes it even before Pi is installed, and `pi --sync`
  writes it only if Pi is installed.

## Troubleshooting

- **Chat window shows a connection error:** the server is off or still
  loading. Start it from the widget and wait for *Ready*.
- **Stuck on "Loading model", or the server dies while starting:** open
  **Log** in the widget (or read `~/ai/server.log`). Usually this means a
  card or the RAM is out of memory. Close games and other GPU apps, raise
  `LLM_CPU_MOE`, set a smaller `LLM_CTX`, or pick a smaller model with
  `./install.sh --model ID`. The first lines of the log show the exact command.
- **The wrong card is used, or `Vulkan0` isn't what you expect:** the widget
  matches cards to `~/ai/llama.cpp/llama-server --list-devices` by vendor name
  and memory size. Compare that output with `llmctl.py hw`.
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
`./install.sh`. If the new build misbehaves, stop the server and put the one
it replaced back:

```bash
mv ~/ai/llama.cpp ~/ai/llama.cpp.bad && mv ~/ai/llama.cpp.old ~/ai/llama.cpp
```

The next `./install.sh` installs the `LLAMA_BUILD` release again, so set the old
tag there too if you want to stay on it.

## Files

| Path | What |
|------|------|
| `manifest.json` | Plugin manifest and settings schema |
| `BarWidget.qml` | Bar pill, popup, polling, auto-stop and keep-awake |
| `tools/llmctl.py` | Finds the server, starts/stops it, reads GPU power, meters energy |
| `tools/hw.py` | Detects CPU, RAM and GPUs; picks the model; builds the llama-server command |
| `config/models.json` | The models the installer can choose from |
| `tools/bench.py` | Benchmarks catalog models under the same conditions |
| `tests/test_hw.py` | Simulates other machines against the planner (`python3 -m unittest discover -s tests`) |
| `i18n/en.json` | UI strings |
| `preview.png` | Screenshot for this README |
| `install.sh` / `uninstall.sh` | Set everything up on a PC / remove it again |
| `bin/run-llm.sh` | Launch script (calls `llmctl.py run`); installed to `~/ai/run-llm.sh` |
| `bin/claude-local` | Claude Code on the local model; installed to `~/.local/bin/claude-local` |
| `llmctl.py pi` | The Pi provider for the installed model (vision only with a projector, the server's real context); synced automatically when Pi is installed |
| `~/ai/llama.cpp/` | llama.cpp binaries (`llama.cpp.old/` is the build before the last update) |
| `~/ai/models/` | Model files |
| `~/ai/model` | Id of the installed model |
| `~/ai/ctx` | The context picked on the slider |
| `~/ai/llm.env` | Optional overrides (see above) |
| `~/ai/server.log` | Server log (`server.log.1` is the previous run) |
| `~/.local/state/lexcode-llm-manager/energy.json` | Energy totals and the saved run mode |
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
