# Changelog

## Unreleased

- **All GPUs is back for machines with a discrete AMD card.** On some kernels, such as Omarchy's 7.3.8, the card was taken for integrated graphics, so the widget stopped offering to run on it together with another card, and picking it alone could fall back to the CPU.
- **The GPU split tuned for a pair of cards is used again when they swap places.** The order of two cards can change after a reboot, and the tuned split was then skipped for one based on VRAM alone.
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
