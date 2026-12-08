#!/usr/bin/env python3
"""Backend for the lexcode.llm-manager bar widget.

  llmctl.py status [--extra-watts W] [--light]   print one JSON object
  llmctl.py start [both|amd|nvidia]              launch ~/ai/run-qwen4.sh detached
  llmctl.py stop                                 SIGTERM llama-server, SIGKILL after 15 s
  llmctl.py mode both|amd|nvidia                 remember the GPU choice for next start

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

HOME = os.path.expanduser("~")
SCRIPT = os.path.join(HOME, "ai", "run-qwen4.sh")
LOG = os.path.join(HOME, "ai", "server.log")
PORT = 8888
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "lexcode-llm-manager")
STATE = os.path.join(STATE_DIR, "energy.json")
MAX_GAP = 60.0
MODES = ("both", "amd", "nvidia")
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


def mode_from_args(args):
    dev = args[args.index("--device") + 1] if "--device" in args else ""
    if "," in dev:
        return "both"
    if dev == "Vulkan0":
        return "amd"
    if dev == "Vulkan1":
        return "nvidia"
    return "both"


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


# ---------- GPUs -------------------------------------------------------------

def read_int(path):
    try:
        with open(path) as f:
            return int(f.read().strip(), 0)
    except (OSError, ValueError):
        return None


def amd_gpu():
    for card in sorted(os.listdir("/sys/class/drm")):
        dev = f"/sys/class/drm/{card}/device"
        if not re.fullmatch(r"card\d+", card) or read_int(f"{dev}/vendor") != 0x1002:
            continue
        watts = None
        hw = f"{dev}/hwmon"
        for h in os.listdir(hw) if os.path.isdir(hw) else []:
            uw = read_int(f"{hw}/{h}/power1_average") or read_int(f"{hw}/{h}/power1_input")
            if uw is not None:
                watts = uw / 1e6
        used, total = read_int(f"{dev}/mem_info_vram_used"), read_int(f"{dev}/mem_info_vram_total")
        return {"id": "amd", "name": "RX 9060 XT", "watts": watts,
                "vramUsedMiB": used // 1048576 if used else None,
                "vramTotalMiB": total // 1048576 if total else None}
    return {"id": "amd", "name": "RX 9060 XT", "watts": None, "vramUsedMiB": None, "vramTotalMiB": None}


def nvidia_gpu():
    out = {"id": "nvidia", "name": "RTX 3060", "watts": None, "vramUsedMiB": None, "vramTotalMiB": None}
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=power.draw,memory.used,memory.total",
                            "--format=csv,noheader,nounits", "-i", "0"],
                           capture_output=True, text=True, timeout=3)
        w, used, total = [x.strip() for x in r.stdout.strip().split(",")]
        out.update(watts=float(w), vramUsedMiB=int(used), vramTotalMiB=int(total))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return out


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
        st.setdefault("mode", "both")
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
    out = {"running": bool(pid), "pid": pid, "port": PORT}
    if pid:
        out.update(mode=mode_from_args(args), startedAt=started_at(pid))
    if not light:
        gpus = [amd_gpu(), nvidia_gpu()]
        mode = out.get("mode")
        for g in gpus:
            g["inUse"] = bool(pid) and (mode == "both" or mode == g["id"])
        out["gpus"] = gpus
        if pid:
            out["health"] = health()
            out["tokensPerSecond"] = last_speed()
            if out["health"] == "ready":
                out["idleSeconds"] = idle_seconds(pid)
            measured = [g["watts"] for g in gpus if g["inUse"] and g["watts"] is not None]
            out["watts"] = (sum(measured) + extra_watts) if measured else None
        elif os.path.exists(LOG) and time.time() - os.path.getmtime(LOG) < 120:
            out["lastError"] = last_error()

    def update(st):
        if not light:
            meter(st, pid, out.get("watts"))
        out["preferredMode"] = st["mode"]
        out["energy"] = totals(st)
    with_state(update)
    print(json.dumps(out))


def start(mode):
    if find_server()[0]:
        return
    if mode not in MODES:
        mode = with_state(lambda st: st["mode"])
    with_state(lambda st: st.__setitem__("mode", mode))
    if os.path.exists(LOG):
        os.replace(LOG, LOG + ".1")
    env = dict(os.environ, LLM_GPUS=mode)
    with open(LOG, "ab") as log:
        log.write(f"=== {datetime.now().isoformat(timespec='seconds')} start ({mode}) ===\n".encode())
        log.flush()
        subprocess.Popen([SCRIPT], env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True, cwd=HOME)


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
    elif cmd == "stop":
        stop()
    elif cmd == "mode" and len(argv) > 2 and argv[2] in MODES:
        with_state(lambda st: st.__setitem__("mode", argv[2]))
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
