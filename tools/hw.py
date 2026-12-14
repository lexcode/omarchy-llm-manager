"""Hardware detection and launch planning for lexcode.llm-manager.

Nothing here is specific to one PC. It looks at the CPU, RAM and GPUs of the
machine it runs on, picks the best model in config/models.json that fits, and
builds the llama-server command line for a run mode:

  cpu     no GPU offload (the right choice on a laptop with only an iGPU)
  gpuN    one GPU, N counted in sysfs card order
  all     every discrete GPU (offered only when there are two or more)

Overrides live in ~/ai/llm.env as KEY=VALUE lines (or in the environment):
  LLM_MODEL         model id from config/models.json
  LLM_CTX           context size in tokens
  LLM_THREADS       CPU threads for generation
  LLM_CPU_MOE       --n-cpu-moe for models that have a cpu_moe_curve
  LLM_TENSOR_SPLIT  e.g. 52,48 when running on several GPUs (a model can carry tuned splits for
                    known card pairs; otherwise the split follows VRAM)
"""
import json
import os
import re
import subprocess
from functools import lru_cache

HOME = os.path.expanduser("~")
AI = os.path.join(HOME, "ai")
LLAMA_SERVER = os.path.join(AI, "llama.cpp", "llama-server")
MODEL_DIR = os.path.join(AI, "models")
MODEL_FILE = os.path.join(AI, "model")
ENV_FILE = os.path.join(AI, "llm.env")
CATALOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "models.json")
PORT = 8888

GIB = 1 << 30
MIB = 1 << 20
OS_RESERVE = 3 * GIB          # what the desktop and the OS keep for themselves
VENDORS = {0x1002: "amd", 0x10DE: "nvidia", 0x8086: "intel"}
VENDOR_WORDS = {"amd": ("amd", "radeon", "ati"),
                "nvidia": ("nvidia", "geforce", "rtx", "gtx"),
                "intel": ("intel",)}
CTX_STEPS = (4096, 8192, 16384, 32768, 65536)


# ---------- settings ---------------------------------------------------------

def setting(key, default=None):
    """Environment first, then ~/ai/llm.env."""
    if os.environ.get(key):
        return os.environ[key]
    try:
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    if k.strip() == key and v.strip():
                        return v.strip().strip("'\"")
    except OSError:
        pass
    return default


def read_int(path):
    try:
        with open(path) as f:
            return int(f.read().strip(), 0)
    except (OSError, ValueError):
        return None


# ---------- CPU and RAM ------------------------------------------------------

def ram_bytes():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return 8 * GIB


def cpu_info():
    name, pairs, phys = "", set(), "0"
    threads = os.cpu_count() or 1
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                k, _, v = line.partition(":")
                k, v = k.strip(), v.strip()
                if k == "model name" and not name:
                    name = v
                elif k == "physical id":
                    phys = v
                elif k == "core id":
                    pairs.add((phys, v))
    except OSError:
        pass
    return {"name": name or "CPU", "threads": threads, "cores": len(pairs) or threads}


# ---------- GPUs -------------------------------------------------------------

def _lspci_name(slot):
    try:
        out = subprocess.run(["lspci", "-mm", "-s", slot], capture_output=True, text=True, timeout=3).stdout
        fields = re.findall(r'"([^"]*)"', out)
        return fields[2] if len(fields) >= 3 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def short_name(raw):
    """'Navi 44 [Radeon RX 9060 XT]' -> 'RX 9060 XT'; 'NVIDIA GeForce RTX 3060' -> 'RTX 3060'."""
    m = re.search(r"\[([^\]]+)\]", raw)
    name = (m.group(1) if m else raw).split(" / ")[0]
    name = re.sub(r"^(NVIDIA |AMD |Intel )?(GeForce |Radeon |Graphics )?", "", name).strip()
    return name or raw


def _nvidia_smi():
    """[(name, total MiB)] in nvidia-smi order, or []."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=3)
        rows = []
        for line in r.stdout.strip().splitlines():
            name, total = [x.strip() for x in line.rsplit(",", 1)]
            rows.append((name, int(total)))
        return rows
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def gpus(probe=False):
    """Every GPU the kernel exposes, in card order, from sysfs (fast, no llama.cpp needed).

    With probe=True, a discrete card whose memory size sysfs doesn't give (NVIDIA without
    nvidia-smi, Intel Arc) gets it from `llama-server --list-devices`. That takes a second
    or two, so the widget's frequent status calls don't ask for it."""
    base = "/sys/class/drm"
    try:
        cards = sorted((c for c in os.listdir(base) if re.fullmatch(r"card\d+", c)), key=lambda c: int(c[4:]))
    except OSError:
        return []
    smi = None
    nv_seen = 0
    out = []
    for card in cards:
        dev = f"{base}/{card}/device"
        vendor = VENDORS.get(read_int(f"{dev}/vendor"))
        if not vendor:
            continue
        name = short_name(_lspci_name(os.path.basename(os.path.realpath(dev))))
        vram = read_int(f"{dev}/mem_info_vram_total")
        vram_mib = vram // MIB if vram else None
        if vendor == "nvidia":
            smi = _nvidia_smi() if smi is None else smi
            if nv_seen < len(smi):
                name, vram_mib = short_name(smi[nv_seen][0]), smi[nv_seen][1]
            nv_seen += 1
            integrated = False
        elif vendor == "amd":
            # An APU carves a small slice of RAM out as "VRAM"; a real card has gigabytes.
            integrated = vram_mib is None or vram_mib < 3072
        else:
            integrated = "arc" not in name.lower()
        gtt = read_int(f"{dev}/mem_info_gtt_total")
        out.append({"id": f"gpu{len(out)}", "index": len(out), "vendor": vendor, "name": name or vendor.upper(),
                    "integrated": integrated, "vramTotalMiB": vram_mib, "card": card,
                    "gttMiB": gtt // MIB if gtt else None})
    if probe and any(g["vramTotalMiB"] is None and not g["integrated"] for g in out):
        fill_vram(out, list_vulkan_devices())
    return out


def fill_vram(gpu_list, vdevs):
    """Give discrete cards with an unknown memory size the size Vulkan reports for them."""
    for gid, dev in map_vulkan(gpu_list, vdevs).items():
        g = next(g for g in gpu_list if g["id"] == gid)
        if g["vramTotalMiB"] is None and not g["integrated"]:
            g["vramTotalMiB"] = next(d["mib"] for d in vdevs if d["dev"] == dev)


def read_live(gpu_list):
    """Fill in watts and memory use. Returns copies; the input is untouched."""
    nv = {}
    if any(g["vendor"] == "nvidia" for g in gpu_list):
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=index,power.draw,memory.used,memory.total",
                                "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3)
            for line in r.stdout.strip().splitlines():
                i, w, used, total = [x.strip() for x in line.split(",")]
                nv[int(i)] = (float(w), int(used), int(total))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    out, nv_i = [], 0
    for g in gpu_list:
        g = dict(g, watts=None, vramUsedMiB=None)
        dev = f"/sys/class/drm/{g['card']}/device"
        if g["vendor"] == "nvidia":
            if nv_i in nv:
                g["watts"], g["vramUsedMiB"], g["vramTotalMiB"] = nv[nv_i]
            nv_i += 1
        else:
            hw = f"{dev}/hwmon"
            for h in os.listdir(hw) if os.path.isdir(hw) else []:
                uw = read_int(f"{hw}/{h}/power1_average") or read_int(f"{hw}/{h}/power1_input")
                if uw is not None:
                    g["watts"] = uw / 1e6
            # An iGPU keeps the model in shared memory (GTT), not in its small carve-out.
            kind = "gtt" if g["integrated"] else "vram"
            used, total = read_int(f"{dev}/mem_info_{kind}_used"), read_int(f"{dev}/mem_info_{kind}_total")
            g["vramUsedMiB"] = used // MIB if used is not None else None
            g["vramTotalMiB"] = total // MIB if total else g["vramTotalMiB"]
        out.append(g)
    return out


def parse_vulkan_devices(text):
    """Lines of `llama-server --list-devices`: '  Vulkan0: AMD Radeon ... (16304 MiB, 15700 MiB free)'."""
    devs = []
    for m in re.finditer(r"^\s*(Vulkan\d+):\s*(.+?)\s*\((\d+)\s*MiB", text, re.M):
        devs.append({"dev": m.group(1), "name": m.group(2), "mib": int(m.group(3))})
    return devs


def map_vulkan(gpu_list, vdevs):
    """{gpu id: 'VulkanN'}. Matches by vendor name, nearest memory size on ties; discrete cards first."""
    free, out = list(vdevs), {}
    for g in sorted(gpu_list, key=lambda g: g["integrated"]):
        cands = [d for d in free if any(w in d["name"].lower() for w in VENDOR_WORDS[g["vendor"]])]
        if not cands:
            continue
        want = g.get("vramTotalMiB") or 0
        d = min(cands, key=lambda d: abs(d["mib"] - want))
        out[g["id"]] = d["dev"]
        free.remove(d)
    return out


@lru_cache(maxsize=1)
def _list_devices_text():
    try:
        r = subprocess.run([LLAMA_SERVER, "--list-devices"], capture_output=True, text=True, timeout=20)
        return r.stdout + r.stderr
    except (OSError, subprocess.TimeoutExpired):
        return ""


def list_vulkan_devices():
    """What the installed llama-server sees (asked once per process); [] if it isn't installed."""
    return parse_vulkan_devices(_list_devices_text())


def vulkan_map_or_card_order(gpu_list, vdevs):
    """map_vulkan, with card order for any GPU it couldn't match."""
    found = map_vulkan(gpu_list, vdevs)
    for g in gpu_list:
        found.setdefault(g["id"], f"Vulkan{g['index']}")
    return found


def vulkan_map(gpu_list):
    """Ask the installed llama-server which VulkanN is which card. Falls back to card order."""
    return vulkan_map_or_card_order(gpu_list, list_vulkan_devices())


# ---------- modes ------------------------------------------------------------

def discrete(gpu_list):
    return [g for g in gpu_list if not g["integrated"]]


def modes(gpu_list):
    out = []
    if len(discrete(gpu_list)) >= 2:
        out.append({"id": "all", "name": "All GPUs"})
    for g in sorted(gpu_list, key=lambda g: g["integrated"]):
        out.append({"id": g["id"], "name": g["name"], "integrated": g["integrated"]})
    out.append({"id": "cpu", "name": "CPU"})
    return out


def default_mode(gpu_list):
    d = discrete(gpu_list)
    return "all" if len(d) >= 2 else d[0]["id"] if d else "cpu"


def normalize_mode(saved, gpu_list):
    """Accept anything a past version or the user saved; fall back to the machine's default."""
    ids = {m["id"] for m in modes(gpu_list)}
    if saved in ids:
        return saved
    if saved == "both" and "all" in ids:
        return "all"
    for g in gpu_list:                      # old 'amd' / 'nvidia' choices
        if saved == g["vendor"]:
            return g["id"]
    return default_mode(gpu_list)


def selected(mode, gpu_list):
    if mode == "cpu":
        return []
    if mode == "all":
        return discrete(gpu_list)
    return [g for g in gpu_list if g["id"] == mode]


# ---------- models -----------------------------------------------------------

def catalog():
    with open(CATALOG) as f:
        return json.load(f)["models"]


def weights(entry):
    return sum(f["size"] for f in entry["files"])


def capacity(gpu_list, ram, mode=None):
    """Bytes of model this machine can hold: spare RAM plus the VRAM of the discrete GPUs in
    `mode` (None = every discrete GPU, the most the machine can do). An iGPU adds nothing:
    its memory is the same RAM."""
    gl = discrete(gpu_list) if mode is None else [g for g in selected(mode, gpu_list) if not g["integrated"]]
    return max(0, ram - OS_RESERVE) + sum((g["vramTotalMiB"] or 0) * MIB for g in gl)


def fits(entry, gpu_list, ram, mode=None):
    return weights(entry) * 1.1 + GIB <= capacity(gpu_list, ram, mode)


def igpu_too_small(entry, sel):
    """An iGPU holds the model in shared memory (GTT), which is much smaller than RAM. Past that
    limit the GPU queue dies ("Not enough memory for command submission"). Returns GTT bytes
    when `entry` won't fit in the iGPU(s) of `sel`, else 0."""
    if not sel or not all(g["integrated"] for g in sel):
        return 0
    gtt = sum(g.get("gttMiB") or 0 for g in sel) * MIB
    return gtt if gtt and weights(entry) * 1.15 > gtt else 0


def mode_fit(entry, mode, gpu_list, ram):
    """(fits, note) for running `entry` in `mode`; the note says what will happen instead."""
    gtt = igpu_too_small(entry, selected(mode, gpu_list))
    if gtt:
        return fits(entry, gpu_list, ram, "cpu"), \
            f"{entry['name']} is too big for the iGPU's shared memory ({gtt / GIB:.1f} GiB); using the CPU."
    if not fits(entry, gpu_list, ram, mode):
        return False, f"{entry['name']} needs more memory than this leaves free; it may fail to load or swap."
    return True, ""


def suggested_model(gpu_list, ram):
    """The best catalog entry that fits this machine, else the smallest."""
    models = catalog()
    return next((m for m in models if fits(m, gpu_list, ram)), min(models, key=weights))


def find_model(model_id):
    return next((m for m in catalog() if m["id"] == model_id), None)


def pick_model(gpu_list, ram, wanted=None):
    """(entry, fits). `wanted` is a model id; otherwise the best entry that fits, else the smallest."""
    entry = (find_model(wanted) if wanted else None) or suggested_model(gpu_list, ram)
    return entry, fits(entry, gpu_list, ram)


def downloaded(entry):
    """True when every file of `entry` is in ~/ai/models at its full size."""
    for f in entry["files"]:
        try:
            if os.path.getsize(os.path.join(MODEL_DIR, os.path.basename(f["path"]))) != f["size"]:
                return False
        except OSError:
            return False
    return True


def install_choice(gpu_list, ram):
    """What install.sh offers by default: the model already installed (so re-running the
    installer never swaps it behind your back), else the suggestion for this machine."""
    current = find_model(chosen_model_id() or "")
    if current and downloaded(current):
        return current
    return suggested_model(gpu_list, ram)


def chosen_model_id():
    wanted = setting("LLM_MODEL")
    if wanted:
        return wanted
    try:
        with open(MODEL_FILE) as f:
            return f.read().strip() or None
    except OSError:
        return None


def current_model(gpu_list, ram):
    """(entry, fits) for the model the server will run: LLM_MODEL, ~/ai/model, or the suggestion."""
    return pick_model(gpu_list, ram, chosen_model_id())


def set_model(model_id):
    with open(MODEL_FILE + ".tmp", "w") as f:
        f.write(model_id + "\n")
    os.replace(MODEL_FILE + ".tmp", MODEL_FILE)


def alias(entry):
    """The model name clients send (Pi, claude-local); kept stable across versions."""
    return entry.get("alias", entry["id"])


# ---------- command line -----------------------------------------------------

def interp(curve, x):
    pts = sorted(curve)
    if x <= pts[0][0]:
        (x0, y0), (x1, y1) = pts[0], pts[1]
        return y0 + (x0 - x) * (y0 - y1) / (x1 - x0)      # smaller card: more layers on the CPU
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (x - x0) * (y1 - y0) / (x1 - x0)
    return pts[-1][1]


def context_size(entry, headroom):
    want = setting("LLM_CTX")
    if want and want.isdigit():
        return int(want)
    budget = max(0, headroom) * 0.6
    fit = [c for c in CTX_STEPS if c <= entry.get("max_ctx", CTX_STEPS[-1]) and c * entry["kv_kib_per_token"] * 1024 <= budget]
    return fit[-1] if fit else CTX_STEPS[0]


def build_command(mode, extra=()):
    """The full llama-server argv for `mode` on this machine. Returns (argv, info)."""
    gl = gpus(probe=True)
    ram = ram_bytes()
    mode = normalize_mode(mode, gl)
    entry, _ = current_model(gl, ram)
    ok, note = mode_fit(entry, mode, gl, ram)
    if igpu_too_small(entry, selected(mode, gl)):
        mode = "cpu"
    sel = selected(mode, gl)
    vmap = vulkan_map(gl) if sel else {}

    first = next(f for f in entry["files"] if not f.get("mmproj"))
    argv = [LLAMA_SERVER, "-m", os.path.join(MODEL_DIR, os.path.basename(first["path"]))]
    for f in entry["files"]:
        if f.get("mmproj"):
            argv += ["--mmproj", os.path.join(MODEL_DIR, os.path.basename(f["path"]))]

    if not sel:
        argv += ["--device", "none"]
    else:
        argv += ["--device", ",".join(vmap[g["id"]] for g in sel)]
        real = [g for g in sel if not g["integrated"]]
        if len(sel) > 1:
            argv += ["--tensor-split", tensor_split(entry, sel)]
        if real and entry.get("cpu_moe_curve"):
            vram_gib = sum((g["vramTotalMiB"] or 0) for g in real) / 1024
            n = setting("LLM_CPU_MOE") or str(max(0, min(entry["layers"], round(interp(entry["cpu_moe_curve"], vram_gib)))))
            if n != "0":            # 0 is llama.cpp's default: leave the flag out
                argv += ["--n-cpu-moe", n]
    if setting("LLM_THREADS"):      # llama.cpp already defaults to the physical core count
        argv += ["-t", setting("LLM_THREADS")]

    ctx = context_size(entry, capacity(gl, ram, mode) - weights(entry))
    s = entry["sampling"]
    argv += ["-c", str(ctx), "-np", "1", "-fa", "on", "--jinja",
             "--temp", str(s["temp"]), "--top-p", str(s["top_p"]), "--top-k", str(s["top_k"]), "--min-p", str(s["min_p"]),
             "--alias", alias(entry), "--host", "127.0.0.1", "--port", str(PORT)] + entry["args"] + list(extra)
    return argv, {"mode": mode, "model": entry["id"], "modelName": entry["name"], "fits": ok,
                  "ctx": ctx, "vulkan": vmap, "note": note}


def tensor_split(entry, sel):
    """LLM_TENSOR_SPLIT, else a split the model's catalog entry tuned for exactly these cards
    (e.g. 52,48 for an RX 9060 XT + RTX 3060), else one proportional to VRAM."""
    names = "+".join(g["name"] for g in sel)
    return (setting("LLM_TENSOR_SPLIT") or entry.get("tensor_split", {}).get(names)
            or ",".join(str(g["vramTotalMiB"] or 1) for g in sel))


# ---------- other tools ------------------------------------------------------

def pi_provider(entry, ctx):
    """The Pi agent provider for the local server, described from the installed model."""
    vision = any(f.get("mmproj") for f in entry["files"])
    return {"providers": {"llama-cpp": {
        "api": "openai-completions",
        "apiKey": "local",
        "baseUrl": f"http://127.0.0.1:{PORT}/v1",
        "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
        "models": [{"id": alias(entry), "name": entry["name"], "contextWindow": ctx, "maxTokens": 8192,
                    "input": ["text", "image"] if vision else ["text"], "reasoning": True}]}}}


# ---------- report -----------------------------------------------------------

def modes_for(entry, gpu_list, ram):
    """modes() with whether `entry` fits each one, and what happens if it doesn't."""
    out = []
    for m in modes(gpu_list):
        ok, note = mode_fit(entry, m["id"], gpu_list, ram)
        out.append(dict(m, fits=ok, note=note, cpuFallback=bool(igpu_too_small(entry, selected(m["id"], gpu_list)))))
    return out


def report(probe=True):
    gl = gpus(probe=probe)
    ram = ram_bytes()
    entry, ok = current_model(gl, ram)
    best = suggested_model(gl, ram)
    return {
        "cpu": cpu_info(),
        "ramGiB": round(ram / GIB, 1),
        "gpus": gl,
        "modes": modes_for(entry, gl, ram),
        "defaultMode": default_mode(gl),
        "capacityGiB": round(capacity(gl, ram) / GIB, 1),
        "model": {"id": entry["id"], "name": entry["name"], "fits": ok, "weightsGiB": round(weights(entry) / GIB, 1)},
        "suggested": best["id"],
        "catalog": [{"id": m["id"], "name": m["name"], "weightsGiB": round(weights(m) / GIB, 1),
                     "fits": fits(m, gl, ram), "downloaded": downloaded(m),
                     "suggested": m["id"] == best["id"], "current": m["id"] == entry["id"]}
                    for m in catalog()],
    }
