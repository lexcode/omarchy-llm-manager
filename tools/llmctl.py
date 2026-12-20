#!/usr/bin/env python3
"""Backend for the lexcode.llm-manager bar widget.

  llmctl.py status [--extra-watts W] [--light]   print one JSON object
  llmctl.py start [MODE]                         launch llama-server detached
  llmctl.py run [MODE] [-- LLAMA_ARGS...]        run llama-server in the foreground (~/ai/run-llm.sh)
  llmctl.py stop                                 SIGTERM llama-server, SIGKILL after 15 s
  llmctl.py mode MODE                            remember the choice for next start
  llmctl.py model ID                             switch to another downloaded model (next start)
  llmctl.py ctx TOKENS|auto                      the context the next start uses (the card's slider)
  llmctl.py hw                                   what this machine has and which model fits
  llmctl.py models                               the catalog: what fits, what's downloaded, the suggestion
  llmctl.py modes [--model ID]                   where it can run, and whether the model fits there
  llmctl.py pi [--write|--sync]                  Pi agent provider for the installed model. --write merges it
                                                 into ~/.pi/agent/models.json; --sync does that only if Pi is
                                                 installed. start, run, mode and model sync it on their own.
  llmctl.py plan [--model ID] [--with X,Y]       the model files the installer should download (default:
                                                 the installed model, else the suggestion), with the
                                                 optional ones named by --with (draft)

MODE is cpu, all, or gpu0, gpu1, ... as listed by `llmctl.py hw`. The set depends on the machine.

Energy is metered here, not in QML, so a shell reload never loses a total:
each `status` call while the server runs adds watts x seconds-since-last-call
to today's bucket in ~/.local/state/lexcode-llm-manager/energy.json. Gaps over
MAX_GAP seconds (shell stopped, laptop asleep) are not counted rather than
guessed.
"""
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hw  # noqa: E402

HOME = hw.HOME
LOG = os.path.join(hw.AI, "server.log")
PORT = hw.PORT
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "lexcode-llm-manager")
STATE = os.path.join(STATE_DIR, "energy.json")
MAX_GAP = 60.0
KEEP_DAYS = 400


# ---------- process ----------------------------------------------------------

def find_server():
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/comm") as f:
                if f.read().strip() != "llama-server":
                    continue
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
            args = [a.decode(errors="replace") for a in args if a]
            if "--port" in args and args[args.index("--port") + 1] != str(PORT):
                continue
            return int(pid), args
        except (OSError, IndexError):
            continue
    return None, []


def devices_from_args(args):
    """The VulkanN names in a running llama-server's --device flag ('none' is CPU only)."""
    dev = args[args.index("--device") + 1] if "--device" in args[:-1] else ""
    return [d for d in dev.split(",") if d and d != "none"]


def mode_from_args(args, gpu_list, vulkan):
    """Which run mode a running llama-server is in, from its --device flag."""
    dev = args[args.index("--device") + 1] if "--device" in args[:-1] else ""
    if dev == "none":
        return "cpu"
    ids = devices_from_args(args)
    if not ids:
        return hw.default_mode(gpu_list)
    by_dev = {v: k for k, v in vulkan.items()}
    found = [by_dev.get(d) for d in ids]
    if None in found:
        return hw.default_mode(gpu_list)
    return "all" if len(found) > 1 else found[0]


def ctx_from_args(args):
    """Context size a running llama-server was started with, or None. The last -c / --ctx-size wins:
    what is passed by hand comes after the one this tool adds."""
    v = None
    for flag, value in zip(args, args[1:]):
        if flag in ("-c", "--ctx-size"):
            v = value
    return int(v) if v and v.isdigit() else None


def context_info(entry, gpu_list, gpus_live, ram, ram_free, mode, running_ctx, st, changed=False, ready=False):
    """What the card's context slider needs. The limit follows the memory that is free right now
    once the server is ready (and is remembered for the next time it is off). While it loads, the
    weights aren't in memory yet, so what is free says nothing."""
    key = f"{entry['id']}|{mode}"
    chosen, locked = hw.chosen_ctx(entry)
    sel = hw.selected(mode, gpu_list)
    remembered = key in st.get("ctxBytes", {}) and hw.measurable(sel)
    loaded = bool(running_ctx) and ready
    live = hw.live_ctx_budget(entry, sel, gpus_live, ram_free, running_ctx) if loaded else None
    if live is not None:
        avail, estimate = live, False
    elif remembered:
        avail, estimate = st["ctxBytes"][key], True
    else:
        avail, estimate = hw.estimate_ctx_budget(entry, gpu_list, ram, mode), True
    # While running: the running size, until the choice changes after the start (a server started
    # with its own -c differs from what a start would use). A difference offers the restart.
    auto = hw.default_ctx(entry, gpu_list, ram, mode, st.get("ctxBytes"))
    value = running_ctx if running_ctx and not changed else auto
    if estimate and not remembered and not chosen:
        # a guess must not call the automatic size too big (a loading server's own size doesn't count yet)
        avail = max(avail, hw.kv_bytes(entry, value if loaded else auto))
    if estimate and loaded:
        avail = max(avail, hw.kv_bytes(entry, running_ctx))   # it is loaded, so it fits
    return {"steps": hw.ctx_steps(entry), "limit": hw.ctx_limit(entry, avail), "chosen": chosen, "locked": locked,
            "value": value,
            "running": running_ctx, "memoryBound": hw.ctx_limit(entry, avail) < hw.ctx_steps(entry)[-1],
            "kibPerToken": entry["kv_kib_per_token"],
            "availMiB": int(avail // hw.MIB), "estimate": estimate, "key": key,
            "measured": None if estimate else int(avail)}


def model_from_args(args):
    """Catalog id of the model a running llama-server loaded, from its -m flag."""
    path = os.path.basename(args[args.index("-m") + 1]) if "-m" in args[:-1] else ""
    for m in hw.catalog():
        if any(os.path.basename(f["path"]) == path for f in m["files"]):
            return m["id"]
    return None


def started_at(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            ticks = int(f.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/uptime") as f:
            uptime = float(f.read().split()[0])
        return time.time() - uptime + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return 0


def health():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=0.5) as r:
            return "ready" if r.status == 200 else "loading"
    except urllib.error.HTTPError as e:
        return "loading" if e.code == 503 else "error"
    except (OSError, ValueError):
        return "starting"


def busy():
    """True while a slot is processing a request. None if /slots can't tell."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/slots", timeout=0.5) as r:
            return any(slot.get("is_processing") for slot in json.load(r))
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def idle_seconds(pid):
    """Seconds since the server last did anything. llama-server writes to its
    log for every request (but not for /health), so the log's mtime is the
    last activity; a slot still processing counts as active now."""
    if busy():
        return 0
    last = started_at(pid)
    try:
        last = max(last, os.path.getmtime(LOG))
    except OSError:
        pass
    return max(0, int(time.time() - last))


def last_speed():
    """Generation speed of the last reply, from llama-server's own timing line."""
    try:
        with open(LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 65536))
            tail = f.read().decode(errors="replace")
    except OSError:
        return None
    hits = re.findall(r"\s eval time =.*?([\d.]+) tokens per second", tail)
    return round(float(hits[-1]), 1) if hits else None


def last_error():
    try:
        with open(LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8192))
            lines = f.read().decode(errors="replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        if re.search(r"error|failed|out of memory", line, re.I):
            return line.strip()[-160:]
    return ""


# ---------- state ------------------------------------------------------------

def boot_id():
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except OSError:
        return ""


def saved_vulkan(st, gpu_list):
    """The saved VulkanN of each GPU, as {gpu id: VulkanN}. Only from this boot: Vulkan's device
    order, like the cards', can change across reboots, and a map from before isn't trusted."""
    if st.get("vulkanBoot") != boot_id() or not isinstance(st.get("vulkan"), dict):
        return {}
    return hw.id_map(st["vulkan"], gpu_list)


def save_vulkan(st, vmap_by_slot):
    st["vulkan"] = vmap_by_slot
    st["vulkanBoot"] = boot_id()


def read_state():
    """The state file, without the lock or a write: writers replace it atomically."""
    try:
        with open(STATE) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    if not isinstance(st, dict):
        st = {}
    st.setdefault("days", {})
    st.setdefault("mode", "")
    return st


def with_state(fn):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(STATE + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        st = read_state()
        result = fn(st)
        tmp = STATE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, STATE)
        return result


def meter(st, pid, watts):
    now = time.time()
    last = st.get("last")
    if pid and watts is not None:
        if last and last.get("pid") == pid and 0 < now - last["t"] <= MAX_GAP:
            wh = (last["w"] + watts) / 2 * (now - last["t"]) / 3600  # trapezoid
            day = date.today().isoformat()
            st["days"][day] = st["days"].get(day, 0) + wh
            st["sessionWh"] = st.get("sessionWh", 0) + wh
        elif not last or last.get("pid") != pid:
            st["sessionWh"] = 0
        st["last"] = {"pid": pid, "t": now, "w": watts}
    else:
        st["last"] = None
    cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    for d in [d for d in st["days"] if d < cutoff]:
        st["totalOldWh"] = st.get("totalOldWh", 0) + st["days"].pop(d)


def totals(st):
    today = date.today()
    days = st["days"]
    month = today.strftime("%Y-%m")
    week = [(today - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    return {
        "sessionWh": st.get("sessionWh", 0) if st.get("last") else 0,
        "lastSessionWh": st.get("sessionWh", 0),
        "todayWh": days.get(today.isoformat(), 0),
        "monthWh": sum(v for d, v in days.items() if d.startswith(month)),
        "totalWh": sum(days.values()) + st.get("totalOldWh", 0),
        "week": [{"date": d, "wh": days.get(d, 0)} for d in week],
    }


# ---------- commands ---------------------------------------------------------

def status(extra_watts, light):
    pid, args = find_server()
    if light and not pid:
        # The idle check while the server is off only looks for the process. Scanning the GPUs
        # runs lspci and nvidia-smi, and nvidia-smi wakes a laptop's suspended dGPU every time.
        print(json.dumps({"running": False, "pid": None, "port": PORT, "light": True,
                          "energy": totals(read_state())}))
        return
    gpu_list = hw.gpus()
    vulkan = saved_vulkan(read_state(), gpu_list)
    learned = None
    if pid and any(d not in vulkan.values() for d in devices_from_args(args)) \
            and not all(g["id"] in vulkan for g in gpu_list):
        # A server this tool didn't start (a manual llama-server, or the old run-qwen4.sh), or
        # the first since a CPU-only start: learn which VulkanN is which card, once.
        learned = vulkan = hw.vulkan_map(gpu_list)
    out = {"running": bool(pid), "pid": pid, "port": PORT, "light": light, "modes": hw.modes(gpu_list)}
    if pid:
        out.update(mode=mode_from_args(args, gpu_list, vulkan), startedAt=started_at(pid),
                   runningModel=model_from_args(args))
    if not light:
        ram = hw.ram_bytes()
        entry, _ = hw.current_model(gpu_list, ram)
        out["modelId"] = entry["id"]
        out["model"] = entry["name"]
        out["modelLocked"] = bool(hw.setting("LLM_MODEL"))      # the card can't switch it
        # Each mode says whether the chosen model fits there, so the card can warn before a start.
        out["modes"] = hw.modes_for(entry, gpu_list, ram)
        out["models"] = [{"id": m["id"], "name": m["name"], "fits": hw.fits(m, gpu_list, ram)}
                         for m in hw.catalog() if m["id"] == entry["id"] or hw.downloaded(m)]
        if pid:
            out["health"] = health()        # before the memory is read: "ready" must cover the reading
        gpus = hw.read_live(gpu_list)
        ram_free = hw.ram_available()
        # Ask again after the reading: a server that exited meanwhile has freed its weights.
        ready = out.get("health") == "ready" and health() == "ready"
        mode = out.get("mode")
        inuse = {g["id"] for g in hw.selected(mode, gpu_list)} if pid else set()
        for g in gpus:
            g["inUse"] = g["id"] in inuse
        out["gpus"] = gpus
        st0 = read_state()
        ctx_mode = hw.normalize_mode(st0["mode"], gpu_list)
        # Only a server running the chosen model says anything about that model's context.
        same = bool(pid) and out["runningModel"] == entry["id"]
        if same:
            ctx_mode = out["mode"]
        elif hw.igpu_too_small(entry, hw.selected(ctx_mode, gpu_list)):
            ctx_mode = "cpu"                # a start falls back to the CPU here; so does the slider
        out["context"] = context_info(entry, gpu_list, gpus, ram, ram_free, ctx_mode, ctx_from_args(args) if same else None, st0,
                                      changed=bool(pid) and hw.ctx_changed_at() > out["startedAt"],
                                      ready=ready)
        if pid:
            out["tokensPerSecond"] = last_speed()
            if out["health"] == "ready":
                out["idleSeconds"] = idle_seconds(pid)
            measured = [g["watts"] for g in gpus if g["inUse"] and g["watts"] is not None]
            if measured:
                out["watts"] = sum(measured) + extra_watts
            elif extra_watts > 0:
                # No sensor on the parts doing the work (a CPU-only run, or a GPU that
                # reports nothing): the "unmeasured watts" setting stands in for the whole draw.
                out["watts"] = extra_watts
                out["powerEstimated"] = True
            else:
                out["watts"] = None
        elif os.path.exists(LOG) and time.time() - os.path.getmtime(LOG) < 120:
            out["lastError"] = last_error()

    def update(st):
        if not light:
            meter(st, pid, out.get("watts"))
        if learned:
            save_vulkan(st, hw.slot_map(learned, gpu_list))
        c = out.get("context")
        if c and c["measured"]:      # remember what fits, for when it is off
            st.setdefault("ctxBytes", {})[c["key"]] = c["measured"]
        out["preferredMode"] = hw.normalize_mode(st["mode"], gpu_list)
        out["energy"] = totals(st)
    if light and not learned:
        update(read_state())                # nothing to save
    else:
        with_state(update)
    print(json.dumps(out))


def remember(info, save_mode=True):
    """Save the mode the user chose (not a one-off CPU fallback), and which VulkanN each GPU
    was. A CPU-only start doesn't look the cards up, so it keeps the map an earlier start saved.
    save_mode=False (a run from the terminal) keeps the saved mode and saves only the map."""
    def save(st):
        if save_mode:
            st["mode"] = info.get("requestedKey") or info.get("requested") or info["mode"]
        if info.get("vulkanBySlot"):
            save_vulkan(st, info["vulkanBySlot"])
    with_state(save)


def log_line(text):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as log:
        log.write(f"=== {datetime.now().isoformat(timespec='seconds')} {text}\n")


def start(mode):
    if find_server()[0]:
        return
    if not mode:
        mode = with_state(lambda st: st["mode"])
    need_server()
    try:
        argv, info = hw.build_command(mode, measured=read_state().get("ctxBytes"))
    except hw.ModelMissing as e:
        log_line(f"error: {e}")             # the widget shows the log's last error
        print(e, file=sys.stderr)
        sys.exit(1)
    remember(info)
    sync_pi(info["ctx"])
    if os.path.exists(LOG):
        os.replace(LOG, LOG + ".1")
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "ab") as log:
        log.write(f"=== {datetime.now().isoformat(timespec='seconds')} start ({info['mode']}, {info['modelName']}, ctx {info['ctx']}) ===\n".encode())
        if info["note"]:
            log.write(f"note: {info['note']}\n".encode())
        log.write(("+ " + " ".join(argv) + "\n").encode())
        log.flush()
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True, cwd=HOME)


def need_server():
    if not os.access(hw.LLAMA_SERVER, os.X_OK):
        print(f"llama-server not found at {hw.LLAMA_SERVER}. Run install.sh first.", file=sys.stderr)
        sys.exit(1)


def run(mode, extra):
    need_server()
    try:
        argv, info = hw.build_command(mode, extra, read_state().get("ctxBytes"))
    except hw.ModelMissing as e:
        print(e, file=sys.stderr)
        sys.exit(1)
    remember(info, save_mode=False)         # a run from the terminal doesn't change the widget's choice
    if "-c" not in extra and "--ctx-size" not in extra:     # a context passed by hand is a one-off
        sync_pi(info["ctx"])
    print(f"{info['modelName']} on {info['mode']}, context {info['ctx']}", file=sys.stderr)
    if info["note"]:
        print(info["note"], file=sys.stderr)
    os.execv(argv[0], argv)


def server_ctx():
    """Context the running server was started with, or None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/props", timeout=1) as r:
            return int(json.load(r)["default_generation_settings"]["n_ctx"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


PI_DIR = os.path.join(HOME, ".pi", "agent")
PI_MODELS = os.path.join(PI_DIR, "models.json")


def pi_ctx(entry):
    """Context to tell Pi: the running server's, if it runs this model; else what a start would use."""
    pid, args = find_server()
    if pid and model_from_args(args) == entry["id"]:
        ctx = server_ctx()
        if ctx:
            return ctx
    # What a start would pick, without build_command: that asks llama-server for its Vulkan
    # devices, which is seconds of waiting on every slider move.
    gl, ram = hw.gpus(), hw.ram_bytes()
    mode = hw.normalize_mode(with_state(lambda st: st["mode"]), gl)
    if hw.igpu_too_small(entry, hw.selected(mode, gl)):
        mode = "cpu"
    return hw.default_ctx(entry, gl, ram, mode, read_state().get("ctxBytes"))


def merge_provider(cur, ours):
    """Pi's llama-cpp provider with what this tool owns brought up to date: baseUrl and the
    entry for the installed model. Settings the user changed (apiKey, maxTokens, ...) and models
    they added stay; entries for other catalog models go, since the server only serves one."""
    out = dict(cur) if isinstance(cur, dict) else {}
    for k, v in ours.items():
        if k != "models":
            out.setdefault(k, v)
    out["baseUrl"] = ours["baseUrl"]
    mine = ours["models"][0]
    catalog_ids = {hw.alias(m) for m in hw.catalog()}
    models, placed = [], False
    for m in out.get("models") if isinstance(out.get("models"), list) else []:
        mid = m.get("id") if isinstance(m, dict) else None
        if mid == mine["id"]:
            merged = dict(m)
            merged.update({k: mine[k] for k in ("id", "name", "contextWindow", "input")})
            for k, v in mine.items():
                merged.setdefault(k, v)
            models.append(merged)
            placed = True
        elif mid not in catalog_ids:
            models.append(m)
    if not placed:
        models.insert(0, mine)
    out["models"] = models
    return out


def write_pi(cfg):
    """Merge our llama-cpp provider into Pi's models.json, keeping everything else in it.
    Returns True if the file changed. Refuses to touch a file it can't parse."""
    try:
        with open(PI_MODELS) as f:
            cur = json.load(f)
    except FileNotFoundError:
        cur = {}
    if not isinstance(cur, dict):
        raise ValueError(f"{PI_MODELS} isn't a JSON object")
    if not isinstance(cur.setdefault("providers", {}), dict):
        raise ValueError(f'"providers" in {PI_MODELS} isn\'t a JSON object')
    merged = merge_provider(cur["providers"].get("llama-cpp"), cfg["providers"]["llama-cpp"])
    if cur["providers"].get("llama-cpp") == merged:
        return False
    cur["providers"]["llama-cpp"] = merged
    os.makedirs(PI_DIR, exist_ok=True)
    mode = os.stat(PI_MODELS).st_mode & 0o777 if os.path.exists(PI_MODELS) else 0o600
    tmp = PI_MODELS + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as f:
        json.dump(cur, f, indent=2)
        f.write("\n")
    os.replace(tmp, PI_MODELS)
    return True


def sync_pi(ctx=None, quiet=True):
    """Keep Pi's llama-cpp entry matching the installed model, if Pi is installed.
    Never fails the command that called it: a problem is reported on stderr and skipped."""
    if not os.path.isdir(PI_DIR):
        return
    try:
        entry, _ = hw.current_model(hw.gpus(), hw.ram_bytes())
        ctx = ctx or pi_ctx(entry)
        changed = write_pi(hw.pi_provider(entry, ctx))
        if not quiet:
            print(f"llama-cpp: {entry['name']} ({hw.alias(entry)}), context {ctx}, "
                  f"{'updated' if changed else 'already up to date'} in {PI_MODELS}")
    except Exception as e:  # noqa: BLE001 -- start and run call this; nothing here may stop them
        print(f"Pi config not updated: {e}", file=sys.stderr)


def sync_pi_unless_running():
    """After a model or mode change. A running server keeps its model and context until it
    restarts, and Pi must keep naming what it serves: start() syncs Pi then."""
    if not find_server()[0]:
        sync_pi()


def pi(action):
    """`pi` prints the provider; `pi --write` merges it into Pi's config; `pi --sync` does so only if Pi is installed."""
    if action == "--sync":
        sync_pi(quiet=False)
        return 0
    entry, _ = hw.current_model(hw.gpus(), hw.ram_bytes())
    ctx = pi_ctx(entry)
    cfg = hw.pi_provider(entry, ctx)
    if action != "--write":
        print(json.dumps(cfg, indent=2))
        return 0
    try:
        changed = write_pi(cfg)
    except ValueError as e:
        print(f"not written: {e}. Fix or move the file and try again.", file=sys.stderr)
        return 1
    print(f"{'wrote' if changed else 'already up to date:'} llama-cpp ({entry['name']}, context {ctx}) in {PI_MODELS}")
    return 0


def unknown_model(model_id):
    print(f"unknown model '{model_id}'; known: " + ", ".join(m["id"] for m in hw.catalog()), file=sys.stderr)
    return 2


def plan(wanted, extras=()):
    """Lines for install.sh: `model ID`, `repo REPO`, `fits yes|no`, `file PATH SIZE SHA256` (- when
    the catalog has no hash), and last `name NAME` (the rest of the line, spaces included)."""
    gl, ram = hw.gpus(probe=True), hw.ram_bytes()
    entry = hw.find_model(wanted) if wanted else hw.install_choice(gl, ram)
    if not entry:
        return unknown_model(wanted)
    offered = [f["optional"] for f in entry["files"] if f.get("optional")]
    if set(extras) - set(offered):
        print(f"{entry['name']} has no optional '{', '.join(sorted(set(extras) - set(offered)))}'; "
              f"it has: {', '.join(offered) or 'none'}", file=sys.stderr)
        return 2
    print("model", entry["id"])
    print("repo", entry["repo"])
    print("fits", "yes" if hw.fits(entry, gl, ram) else "no")
    for f in entry["files"]:
        if not f.get("optional") or f["optional"] in extras:
            print("file", f["path"], f["size"], f.get("sha256", "-"))
    print("name", entry["name"])
    return 0


def print_models():
    r = hw.report()
    gpus = ", ".join(g["name"] + (" (integrated)" if g["integrated"] else "") for g in r["gpus"]) or "none"
    print(f"{r['cpu']['name']}, {r['cpu']['cores']} cores, {r['ramGiB']} GiB RAM; GPUs: {gpus}")
    print(f"Room for about {r['capacityGiB']} GiB of model.\n")
    for m in r["catalog"]:
        tags = [t for t, on in (("suggested", m["suggested"]), ("installed", m["current"] and m["downloaded"]),
                                ("downloaded", m["downloaded"] and not m["current"])) if on]
        tags += [f"{k} {'on' if on else 'not downloaded'}" for k, on in m["extras"].items()]
        print(f"  {m['id']:20} {m['weightsGiB']:5.1f} GiB  {'fits' if m['fits'] else 'too big':8} "
              f"{m['name']:24} {m['quant']:13} {m['arch']:18} {', '.join(tags)}")


def print_modes(model_id):
    gl, ram = hw.gpus(probe=True), hw.ram_bytes()
    entry = hw.find_model(model_id) if model_id else hw.current_model(gl, ram)[0]
    if not entry:
        return unknown_model(model_id)
    for m in hw.modes_for(entry, gl, ram):
        label = {"all": "All GPUs", "cpu": "CPU only"}.get(m["id"], m["name"] + (" (integrated)" if m.get("integrated") else ""))
        print(f"  {m['id']:6} {label:28} {m['note'] or 'fits'}")
    print(f"default {hw.normalize_mode(with_state(lambda st: st['mode']), gl)}")
    return 0


def set_model(model_id):
    entry = hw.find_model(model_id)
    if not entry:
        return unknown_model(model_id)
    if not hw.downloaded(entry):
        print(f"{entry['name']} isn't downloaded. Get it with: install.sh --model {model_id}", file=sys.stderr)
        return 1
    forced = hw.setting("LLM_MODEL")
    if forced and forced != model_id:
        # ~/ai/model would be written but never read: LLM_MODEL wins.
        print(f"LLM_MODEL={forced} is set (environment or {hw.ENV_FILE}); remove it to switch models here.",
              file=sys.stderr)
        return 1
    hw.set_model(model_id)
    sync_pi_unless_running()
    return 0


def set_ctx(value):
    """`ctx 65536` saves the slider's pick for the next start; `ctx auto` goes back to automatic."""
    entry, _ = hw.current_model(hw.gpus(), hw.ram_bytes())
    if hw.chosen_ctx(entry)[1]:     # only a number locks; anything else is ignored by a start too
        print(f"LLM_CTX is set (environment or {hw.ENV_FILE}); remove it to choose the context here.", file=sys.stderr)
        return 1
    if value == "auto":
        hw.set_ctx(None)
    elif value.isdigit() and int(value) >= 1024:
        steps = hw.ctx_steps(entry)         # the slider only has steps: round down to one
        hw.set_ctx(max([c for c in steps if c <= int(value)] or [steps[0]]))
    else:
        print("ctx takes a number of tokens or 'auto'", file=sys.stderr)
        return 2
    sync_pi_unless_running()
    return 0


def stop():
    pid, _ = find_server()
    if not pid:
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(150):
        time.sleep(0.1)
        if not os.path.exists(f"/proc/{pid}"):
            return
    os.kill(pid, signal.SIGKILL)


def mode_ids(gpu_list):
    return [m["id"] for m in hw.modes(gpu_list)]


def option(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv[:-1] else None


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "status":
        extra = 0.0
        if "--extra-watts" in argv:
            try:
                extra = max(0.0, float(argv[argv.index("--extra-watts") + 1]))
            except (ValueError, IndexError):
                pass
        status(extra, "--light" in argv)
    elif cmd == "start":
        start(argv[2] if len(argv) > 2 else "")
    elif cmd == "run":
        rest = argv[2:]
        mode = os.environ.get("LLM_GPUS", "")
        if rest and not rest[0].startswith("-"):    # a mode, maybe one an old keybind uses
            gl = hw.gpus()
            mode = hw.resolve_mode(rest[0], gl)
            if not mode:
                print(f"unknown mode '{rest[0]}'; available: " + ", ".join(mode_ids(gl)), file=sys.stderr)
                return 2
            rest.pop(0)
        if rest[:1] == ["--"]:
            rest = rest[1:]
        run(mode or with_state(lambda st: st["mode"]), rest)
    elif cmd == "stop":
        stop()
    elif cmd == "mode" and len(argv) > 2:
        gl = hw.gpus()
        ids = mode_ids(gl)
        if argv[2] not in ids:
            print("unknown mode; available: " + ", ".join(ids), file=sys.stderr)
            return 2
        with_state(lambda st: st.__setitem__("mode", hw.mode_key(argv[2], gl)))
        sync_pi_unless_running()            # the context can depend on where it runs
    elif cmd == "model" and len(argv) > 2:
        return set_model(argv[2])
    elif cmd == "ctx" and len(argv) > 2:
        return set_ctx(argv[2])
    elif cmd == "hw":
        print(json.dumps(hw.report(), indent=2))
    elif cmd == "models":
        print_models()
    elif cmd == "modes":
        return print_modes(option(argv, "--model"))
    elif cmd == "pi":
        return pi(next((a for a in argv[2:] if a in ("--write", "--sync")), None))
    elif cmd == "plan":
        return plan(option(argv, "--model"), [x for x in (option(argv, "--with") or "").split(",") if x])
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
