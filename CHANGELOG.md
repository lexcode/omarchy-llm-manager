# Changelog

## Unreleased

- **Muse Glimmer 1.5 30B,** Meta's model for coding and agents, can be installed next to Qwen: `./install.sh --model muse-glimmer-1.5-30b`. Add `--with draft` for faster replies. It is text only for now, and is never picked on its own, because it is slow without the VRAM to hold it.
- **Get more models** in the widget opens the installer, to pick and download another model.
- **Settings for one model only.** A line such as `LLM_CTX@muse-glimmer-1.5-30b=32768` in `~/ai/llm.env` leaves the other models alone, and the new `LLM_ARGS` passes any extra flag to `llama-server`.
- **A llama.cpp update can be undone.** When the installer fetches a newer build, it checks that it runs and keeps the one it replaces in `~/ai/llama.cpp.old`.
- **`tools/bench.py` compares models** under the same conditions: speed, memory, tool calls and structured output.
- **All GPUs is back for machines with a discrete AMD card.** On some kernels, such as Omarchy's 7.3.8, the card was taken for integrated graphics, so the widget stopped offering to run on it together with another card, and picking it alone could fall back to the CPU.
- **Qwen4 on an RX 9060 XT + RTX 3060 is split by VRAM,** like on any other pair. The split tuned for those cards was no faster, and ran the RTX 3060 out of memory at a 98k context.
- **AMD cards show their exact name.** Some share an ID with another card, so an RX 9060 XT could be listed as an RX 9050, and miss the split tuned for it.

## 1.4.0

- **Works on any machine, not only a two-GPU desktop.** The widget and the installer look at the CPU, RAM and GPUs they find, and suggest the biggest model in the catalog that fits. A laptop with only an integrated GPU runs on the CPU instead of crashing with a lost Vulkan device, and the card says so before you start.
- **Choose the model and where it runs.** The installer lists the models with whether each fits, and asks which to install and where to run it (`--yes`, `--model ID` and `--mode MODE` skip the questions). The widget has a **Model** section for the models you have downloaded; a change applies at the next start, or with **Restart to apply**. Run modes are `cpu`, `gpuN` and `all`; the old saved `both`, `amd` and `nvidia` choices carry over.
- **A context slider** on the card. Its knob stops where the memory free now runs out, the line under it says so, and it turns red when a measured limit is reached. The pick is kept in `~/ai/ctx`; **Automatic** goes back to the largest that fits, and a numeric `LLM_CTX` still wins and locks it. Intel cards aren't measured, so their limit stays an estimate.
- While a model is loading, the context limit is no longer shown as a measured number.
- **Pi's `llama-cpp` provider stays in step** with the installed model and the running server, if Pi is installed. A `models.json` that isn't valid JSON is never overwritten.
- `~/ai/run-qwen4.sh` is now `run-llm.sh`. The installer leaves a link at the old name, so keybinds keep working.
- Interrupted installs resume where they stopped.
- The widget card is wider, so the mode buttons fit.

## 1.3.0

The first version: turns `llama-server` on and off from the bar, meters its power and what it costs, and an installer sets up the server.
