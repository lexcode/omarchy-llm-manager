#!/usr/bin/env python3
"""Backend for the lexcode.llm-manager bar widget.

  llmctl.py status [--extra-watts W] [--light]   print one JSON object
  llmctl.py start [MODE]                         launch llama-server detached
  llmctl.py run [MODE] [-- LLAMA_ARGS...]        run llama-server in the foreground (~/ai/run-llm.sh)
  llmctl.py stop                                 SIGTERM llama-server, SIGKILL after 15 s
  llmctl.py mode MODE                            remember the choice for next start
  llmctl.py hw                                   what this machine has and which model fits
  llmctl.py models                               the catalog, marking the pick for this machine
  llmctl.py pi [--write]                         Pi agent provider for the installed model (--write merges it
                                                 into ~/.pi/agent/models.json)
  llmctl.py plan [--model ID]                    the model files the installer should download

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

HOME = os.path.expanduser("~")
LOG = os.path.join(HOME, "ai", "server.log")
PORT = 8888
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


def mode_from_args(args, gpu_list, vulkan):
    """Which run mode a running llama-server is in, from its --device flag."""
    dev = args[args.index("--device") + 1] if "--device" in args else ""
    if dev == "none":
        return "cpu"
    ids = [d for d in dev.split(",") if d]
    if not ids:
        return hw.default_mode(gpu_list)
    by_dev = {v: k for k, v in vulkan.items()}
    found = [by_dev.get(d) for d in ids]
    if None in found:
        return hw.default_mode(gpu_list)
    return "all" if len(found) > 1 else found[0]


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

def with_state(fn):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(STATE + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(STATE) as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        st.setdefault("days", {})
        st.setdefault("mode", "")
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
    gpu_list = hw.gpus()
    snap = with_state(lambda st: {"mode": st["mode"], "vulkan": dict(st.get("vulkan", {}))})
    out = {"running": bool(pid), "pid": pid, "port": PORT, "modes": hw.modes(gpu_list)}
    if pid:
        out.update(mode=mode_from_args(args, gpu_list, snap["vulkan"]), startedAt=started_at(pid))
    if not light:
        gpus = hw.read_live(gpu_list)
        mode = out.get("mode")
        inuse = {g["id"] for g in hw.selected(mode, gpu_list)} if pid else set()
        for g in gpus:
            g["inUse"] = g["id"] in inuse
        out["gpus"] = gpus
        if pid:
            out["health"] = health()
            out["tokensPerSecond"] = last_speed()
            out["model"] = model_name()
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
        out["preferredMode"] = hw.normalize_mode(st["mode"], gpu_list)
        out["energy"] = totals(st)
    with_state(update)
    print(json.dumps(out))


def model_name():
    try:
        return hw.pick_model(hw.gpus(), hw.ram_bytes(), hw.chosen_model_id())[0]["name"]
    except (OSError, ValueError, KeyError):
        return "Local LLM"


def start(mode):
    if find_server()[0]:
        return
    if not mode:
        mode = with_state(lambda st: st["mode"])
    if not os.access(hw.LLAMA_SERVER, os.X_OK):
        print(f"llama-server not found at {hw.LLAMA_SERVER}. Run install.sh first.", file=sys.stderr)
        sys.exit(1)
    argv, info = hw.build_command(mode)
    with_state(lambda st: st.update(mode=info["mode"], vulkan=info["vulkan"]))
    if os.path.exists(LOG):
        os.replace(LOG, LOG + ".1")
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "ab") as log:
        log.write(f"=== {datetime.now().isoformat(timespec='seconds')} start ({info['mode']}, {info['modelName']}, ctx {info['ctx']}) ===\n".encode())
        if info["note"]:
            log.write(f"note: {info['note']}\n".encode())
        if not info["fits"]:
            log.write(b"warning: this model is larger than the memory this machine can spare.\n")
        log.write(("+ " + " ".join(argv) + "\n").encode())
        log.flush()
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True, cwd=HOME)


def run(mode, extra):
    argv, info = hw.build_command(mode, extra)
    with_state(lambda st: st.update(mode=info["mode"], vulkan=info["vulkan"]))
    print(f"{info['modelName']} on {info['mode']}, context {info['ctx']}", file=sys.stderr)
    os.execv(argv[0], argv)


def server_ctx():
    """Context the running server was started with, or None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/props", timeout=1) as r:
            return int(json.load(r)["default_generation_settings"]["n_ctx"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def pi(write):
    """Pi provider JSON for the installed model: vision only if it has a projector, and the real context."""
    gl = hw.gpus()
    entry, _ = hw.pick_model(gl, hw.ram_bytes(), hw.chosen_model_id())
    ctx = server_ctx() or hw.build_command(with_state(lambda st: st["mode"]))[1]["ctx"]
    cfg = hw.pi_provider(entry, ctx)
    if not write:
        print(json.dumps(cfg, indent=2))
        return
    path = os.path.join(HOME, ".pi", "agent", "models.json")
    try:
        with open(path) as f:
            cur = json.load(f)
    except (OSError, ValueError):
        cur = {}
    cur.setdefault("providers", {})["llama-cpp"] = cfg["providers"]["llama-cpp"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(cur, f, indent=2)
    os.replace(path + ".tmp", path)
    print(f"wrote llama-cpp ({entry['name']}, context {ctx}) to {path}")


def plan(wanted):
    """Lines for install.sh: `model ID NAME-WITH-DASHES`, `repo REPO`, `file PATH SIZE`, `fits yes|no`."""
    gl, ram = hw.gpus(), hw.ram_bytes()
    entry, ok = hw.pick_model(gl, ram, wanted)
    if wanted and entry["id"] != wanted:
        print(f"unknown model '{wanted}'; known: " + ", ".join(m["id"] for m in hw.catalog()), file=sys.stderr)
        return 2
    print("model", entry["id"], entry["name"].replace(" ", "_"))
    print("repo", entry["repo"])
    print("fits", "yes" if ok else "no")
    for f in entry["files"]:
        print("file", f["path"], f["size"])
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
        known = {m["id"] for m in hw.modes(hw.gpus())}
        mode = rest.pop(0) if rest and rest[0] in known else os.environ.get("LLM_GPUS", "")
        if rest[:1] == ["--"]:
            rest = rest[1:]
        run(mode or with_state(lambda st: st["mode"]), rest)
    elif cmd == "stop":
        stop()
    elif cmd == "mode" and len(argv) > 2:
        gl = hw.gpus()
        if argv[2] not in {m["id"] for m in hw.modes(gl)}:
            print("unknown mode; available: " + ", ".join(m["id"] for m in hw.modes(gl)), file=sys.stderr)
            return 2
        with_state(lambda st: st.__setitem__("mode", argv[2]))
    elif cmd == "hw":
        print(json.dumps(hw.report(), indent=2))
    elif cmd == "models":
        r = hw.report()
        print(f"{r['cpu']['cores']} cores, {r['ramGiB']} GiB RAM, {len(r['gpus'])} GPU(s); room for {r['capacityGiB']} GiB of model")
        for m in r["catalog"]:
            print(f"{'*' if m['id'] == r['model']['id'] else ' '} {m['id']:20} {m['weightsGiB']:5.1f} GiB  "
                  f"{'fits' if m['fits'] else 'too big':8} {m['name']}")
    elif cmd == "pi":
        pi("--write" in argv)
    elif cmd == "plan":
        wanted = argv[argv.index("--model") + 1] if "--model" in argv[:-1] else None
        return plan(wanted)
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
