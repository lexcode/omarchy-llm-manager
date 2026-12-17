# llm-manager: conventions

An Omarchy bar widget (Quickshell, QML) that controls a local `llama-server`, with Python tools for hardware detection and the server command. `python3 -m unittest discover -s tests` runs every test that needs no GPU, server or shell; it must pass before a commit, and CI runs it on every PR. QML has no automated tests: restart the shell (`omarchy-restart-shell`) to see a QML change, and say in the PR what still needs someone to look at in a running shell.

## How it fits together

- `BarWidget.qml` is the whole widget (bar icon and card); its strings come from `i18n/en.json`.
- `tools/hw.py` detects the CPU, RAM and GPUs and builds the `llama-server` command; `tools/llmctl.py` is what the widget and `bin/run-llm.sh` call. Standard library only.
- `config/models.json` is the model catalog, best first; the suggested model is the first that fits.
- `install.sh` sets the server up and can be run again; `uninstall.sh` takes it away.

## Rules that are easy to break

- A change to what the installer does has to leave an existing install working when run again.
- Match the surrounding comment voice: plain sentences saying why, not what.
- Commits follow `git log`: `fix: ...`, `feat: ...`, `docs: ...`, one change each.

## Releasing

Releases are batched. `omarchy plugin update` pulls the default branch and ignores tags, so a merge to `main` already reaches users and `main` has to stay working; a release names and announces what they can get.

- A `feat:` or `fix:` PR adds its line under `## Unreleased` in `CHANGELOG.md`, written for the listener: what they see, not what the code does.
- Suggest a release when there is something worth announcing (a notable feature, or a few fixes together), and at once for a fix to something badly broken or a change that makes installs do something by hand. The maintainer decides.
- To release, open a `docs: release X.Y.Z` PR that renames `## Unreleased` to `## X.Y.Z` and sets `version` in `manifest.json`. A fix raises Z, a feature Y, and a change that makes installs do something by hand raises X.
- After that PR is merged, ask before publishing: `gh release create vX.Y.Z --target main --title X.Y.Z`, with that version's `CHANGELOG.md` section as the notes.
