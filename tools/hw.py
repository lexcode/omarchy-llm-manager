"""Hardware detection and launch planning for lexcode.llm-manager.

Nothing here is specific to one PC. It looks at the CPU, RAM and GPUs of the
machine it runs on, picks the best model in config/models.json that fits, and
builds the llama-server command line for a run mode:

  cpu     no GPU offload (the right choice on a laptop with only an iGPU)
  gpuN    one GPU, N counted in sysfs card order
  all     every discrete GPU (offered only when there are two or more)

Overrides live in ~/ai/llm.env as KEY=VALUE lines (or in the environment). All but LLM_MODEL can
be set for one model only, as KEY@MODEL_ID=VALUE:
  LLM_MODEL         model id from config/models.json
  LLM_CTX           context size in tokens
  LLM_THREADS       CPU threads for generation
  LLM_CPU_MOE       --n-cpu-moe for models that have a cpu_moe_curve
  LLM_TENSOR_SPLIT  e.g. 52,48 when running on several GPUs (a model can carry tuned splits for
                    known card pairs; otherwise the split follows VRAM)
  LLM_ARGS          extra llama-server flags, e.g. -b 4096 -ub 1024
"""
import json
import os
import re
import shlex
import subprocess
from functools import lru_cache

HOME = os.path.expanduser("~")
AI = os.path.join(HOME, "ai")
LLAMA_SERVER = os.path.join(AI, "llama.cpp", "llama-server")
MODEL_DIR = os.path.join(AI, "models")
MODEL_FILE = os.path.join(AI, "model")
CTX_FILE = os.path.join(AI, "ctx")                  # the context picked on the widget's slider
PENDING_FILE = os.path.join(AI, "model.pending")    # install.sh's pick while it downloads
ENV_FILE = os.path.join(AI, "llm.env")
VRAM_CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.join(HOME, ".cache")),
                          "lexcode-llm-manager", "vram.json")
CATALOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "models.json")
PORT = 8888

GIB = 1 << 30
MIB = 1 << 20
OS_RESERVE = 3 * GIB          # what the desktop and the OS keep for themselves
VENDORS = {0x1002: "amd", 0x10DE: "nvidia", 0x8086: "intel"}
VENDOR_WORDS = {"amd": ("amd", "radeon", "ati"),
                "nvidia": ("nvidia", "geforce", "rtx", "gtx"),
                "intel": ("intel",)}
VENDOR_RE = {v: re.compile(r"\b(" + "|".join(ws) + r")\b") for v, ws in VENDOR_WORDS.items()}
CTX_STEPS = (4096, 8192, 16384, 32768, 65536)      # what an automatic start picks from
SLIDER_STEPS = (4096, 8192, 16384, 24576, 32768, 49152, 65536, 98304, 131072, 196608, 262144, 393216, 524288, 1048576)
GPU_RESERVE = 768 * (1 << 20)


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


def model_setting(key, entry):
    """`setting` for one model: the environment, then KEY@MODEL_ID in llm.env, then KEY."""
    return os.environ.get(key) or setting(f"{key}@{entry['id']}") or setting(key)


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


def _amd_name(dev, path="/usr/share/libdrm/amdgpu.ids"):
    """The card's exact name from libdrm's list ('7590,\tC0,\tAMD Radeon RX 9060 XT'), or "". One PCI
    id can cover several cards, which lspci then names together: 'Radeon RX 9050 / 9060 XT'."""
    ids = (read_int(f"{dev}/device"), read_int(f"{dev}/revision"))
    if None in ids:
        return ""
    try:
        with open(path) as f:
            for line in f:
                parts = [x.strip() for x in line.split(",", 2)]
                if len(parts) == 3 and (parts[0].upper(), parts[1].upper()) == (f"{ids[0]:04X}", f"{ids[1]:02X}"):
                    return parts[2]
    except OSError:
        pass
    return ""


def _num(text, kind):
    try:
        return kind(text)
    except ValueError:            # "[N/A]", "[Not Supported]"
        return None


@lru_cache(maxsize=1)
def _nvidia_smi():
    """[{name, total, used, watts}] in nvidia-smi order, or []. Asked once per process: the
    card list and the live readings come from the same call, so a status poll wakes the
    driver once, not twice."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used,power.draw",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in r.stdout.strip().splitlines():
        parts = [x.strip() for x in line.rsplit(",", 3)]
        if len(parts) != 4:
            continue
        name, total, used, watts = parts
        rows.append({"name": name, "total": _num(total, int), "used": _num(used, int), "watts": _num(watts, float)})
    return rows


# lspci names of AMD integrated graphics: APU codenames, and the "Radeon 780M"-style brands.
AMD_APU = re.compile(r"\b(kaveri|kabini|mullins|carrizo|stoney|bristol|raven|picasso|dali|pollock|renoir|"
                     r"cezanne|lucienne|barcelo|rembrandt|mendocino|van ?gogh|raphael|phoenix|hawk ?point|"
                     r"strix|krackan|granite ridge)(?![a-z])|radeon \d{3,4}[ms]\b|radeon (vega )?graphics", re.I)


def _pci_bus(slot):
    """'0000:05:00.0' -> 5, or None."""
    m = re.fullmatch(r"[0-9a-f]{4}:([0-9a-f]{2}):[0-9a-f]{2}\.[0-7]", slot, re.I)
    return int(m.group(1), 16) if m else None


def _amd_apu(dev):
    """amdgpu's own `apu` flag, None where the kernel has none (Omarchy's 7.3.8, for one). The compute
    driver's local_mem_size can't stand in for it: it reads 0 on discrete cards too."""
    flag = read_int(f"{dev}/apu")
    return None if flag is None else flag == 1


def is_integrated(vendor, raw_name, slot, vram_mib, apu=None):
    """Whether a GPU shares system RAM rather than having its own memory.

    Intel: its iGPU always sits on PCI bus 0; a discrete Arc card sits behind a PCIe port.
    The name can't tell them apart: Core Ultra iGPUs are called "Intel Arc Graphics" too.
    AMD: an APU's "VRAM" is a carve-out of RAM the BIOS sets, from 512 MiB up to 96 GiB
    on Strix Halo, so its size proves nothing past a few GiB. `apu` is what the driver
    says (True/False, None if it doesn't); without it, the codename, then a small
    carve-out."""
    if vendor == "nvidia":
        return False
    if vendor == "intel":
        bus = _pci_bus(slot)
        if bus is not None:
            return bus == 0
        return not re.search(r"\b[AB]\d{3}\b", raw_name)        # Arc A770, B580: discrete
    if apu is not None:
        return apu
    return bool(AMD_APU.search(raw_name)) or vram_mib is None or vram_mib < 3072


def gpus(probe=False):
    """Every GPU the kernel exposes, in card order, from sysfs (fast, no llama.cpp needed).

    A discrete card whose memory size sysfs doesn't give (NVIDIA without nvidia-smi, Intel Arc)
    gets it from `llama-server --list-devices`. That takes a second or two, so the answer is
    cached per PCI slot and asked again only for a card not seen before, or with probe=True.
    Every caller (status, starts, Pi's config) so sees the same sizes."""
    base = "/sys/class/drm"
    try:
        cards = sorted((c for c in os.listdir(base) if re.fullmatch(r"card\d+", c)), key=lambda c: int(c[4:]))
    except OSError:
        return []
    nv_seen = 0
    out = []
    for card in cards:
        dev = f"{base}/{card}/device"
        vendor = VENDORS.get(read_int(f"{dev}/vendor"))
        if not vendor:
            continue
        slot = os.path.basename(os.path.realpath(dev))
        raw = _lspci_name(slot)
        name = short_name(raw)
        vram = read_int(f"{dev}/mem_info_vram_total")
        vram_mib = vram // MIB if vram else None
        apu, smi_row = None, None
        if vendor == "nvidia":
            smi = _nvidia_smi()
            if nv_seen < len(smi):
                smi_row = smi[nv_seen]
                name = short_name(smi_row["name"])
                vram_mib = smi_row["total"] or vram_mib
            nv_seen += 1
        elif vendor == "amd":
            apu = _amd_apu(dev)
            name = short_name(_amd_name(dev)) or name
        integrated = is_integrated(vendor, raw, slot, vram_mib, apu)
        gtt = read_int(f"{dev}/mem_info_gtt_total")
        out.append({"id": f"gpu{len(out)}", "index": len(out), "vendor": vendor, "name": name or vendor.upper(),
                    "integrated": integrated, "vramTotalMiB": vram_mib, "card": card, "slot": slot,
                    "metered": bool(smi_row and smi_row["used"] is not None) if vendor == "nvidia"
                               else os.path.exists(f"{dev}/mem_info_{'gtt' if integrated else 'vram'}_used"),
                    "gttMiB": gtt // MIB if gtt else None})
    fill_unknown_vram(out, probe)
    return out


def _read_vram_cache():
    try:
        with open(VRAM_CACHE) as f:
            c = json.load(f)
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def fill_unknown_vram(gpu_list, probe=False):
    """Memory sizes sysfs lacks: from the cache, or (new card, or probe) from Vulkan."""
    missing = [g for g in gpu_list if g["vramTotalMiB"] is None and not g["integrated"]]
    if not missing:
        return
    cache = _read_vram_cache()
    if probe or any(g["slot"] not in cache for g in missing):
        vdevs = list_vulkan_devices()
        fill_vram(gpu_list, vdevs)
        if not os.access(LLAMA_SERVER, os.X_OK):
            return                  # llama-server isn't installed (yet): don't remember "unknown"
        # Also remembers a card Vulkan can't size (None), so the probe doesn't repeat every poll.
        cache.update({g["slot"]: g["vramTotalMiB"] for g in missing})
        try:
            os.makedirs(os.path.dirname(VRAM_CACHE), exist_ok=True)
            with open(VRAM_CACHE + ".tmp", "w") as f:
                json.dump(cache, f)
            os.replace(VRAM_CACHE + ".tmp", VRAM_CACHE)
        except OSError:
            pass
    else:
        for g in missing:
            g["vramTotalMiB"] = cache[g["slot"]]


def fill_vram(gpu_list, vdevs):
    """Give discrete cards with an unknown memory size the size Vulkan reports for them."""
    for gid, dev in map_vulkan(gpu_list, vdevs).items():
        g = next(g for g in gpu_list if g["id"] == gid)
        if g["vramTotalMiB"] is None and not g["integrated"]:
            g["vramTotalMiB"] = next(d["mib"] for d in vdevs if d["dev"] == dev)


def read_live(gpu_list):
    """Fill in watts and memory use. Returns copies; the input is untouched."""
    nv = _nvidia_smi() if any(g["vendor"] == "nvidia" for g in gpu_list) else []
    out, nv_i = [], 0
    for g in gpu_list:
        g = dict(g, watts=None, vramUsedMiB=None)
        dev = f"/sys/class/drm/{g['card']}/device"
        if g["vendor"] == "nvidia":
            if nv_i < len(nv):
                row = nv[nv_i]
                g["watts"], g["vramUsedMiB"] = row["watts"], row["used"]
                g["vramTotalMiB"] = row["total"] or g["vramTotalMiB"]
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
        cands = [d for d in free if VENDOR_RE[g["vendor"]].search(d["name"].lower())]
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


# gpuN follows the kernel's card order, which can change between boots on a machine with
# two GPUs. What is saved names the card by its PCI slot instead ("pci:0000:03:00.0").

def mode_key(mode, gpu_list):
    """The form of `mode` to save: a GPU by its PCI slot, anything else as it is."""
    g = next((g for g in gpu_list if g["id"] == mode), None)
    return f"pci:{g['slot']}" if g and g.get("slot") else mode


def slot_map(vmap, gpu_list):
    """{gpu id: VulkanN} -> {PCI slot: VulkanN}, for saving."""
    by_id = {g["id"]: g.get("slot") or g["id"] for g in gpu_list}
    return {by_id[k]: v for k, v in vmap.items() if k in by_id}


def id_map(saved, gpu_list):
    """A saved {PCI slot: VulkanN} -> {gpu id: VulkanN} for this boot's card order."""
    return {g["id"]: saved[g.get("slot") or g["id"]] for g in gpu_list if (g.get("slot") or g["id"]) in saved}


def resolve_mode(word, gpu_list):
    """A mode id for `word`: one of modes(), a saved 'pci:SLOT', or a word a past version saved
    ('both', 'amd', 'nvidia'). None when it means nothing on this machine."""
    ids = {m["id"] for m in modes(gpu_list)}
    if word in ids:
        return word
    if word and word.startswith("pci:"):
        return next((g["id"] for g in gpu_list if g.get("slot") == word[4:]), None)
    if word == "both":
        return "all" if "all" in ids else default_mode(gpu_list)
    # Old 'amd' / 'nvidia' meant the graphics card, so prefer a discrete GPU over an APU.
    for g in sorted(gpu_list, key=lambda g: g["integrated"]):
        if word == g["vendor"]:
            return g["id"]
    return None


def normalize_mode(saved, gpu_list):
    """Accept anything a past version or the user saved; fall back to the machine's default."""
    return resolve_mode(saved, gpu_list) or default_mode(gpu_list)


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


def on_disk(f):
    """Whether a catalog file is in ~/ai/models at its full size."""
    try:
        return os.path.getsize(os.path.join(MODEL_DIR, os.path.basename(f["path"]))) == f["size"]
    except OSError:
        return False


def model_files(entry):
    """The files a start loads: the required ones, and the optional ones (install.sh --with) on disk."""
    return [f for f in entry["files"] if not f.get("optional") or on_disk(f)]


def weights(entry):
    return sum(f["size"] for f in model_files(entry))


def capacity(gpu_list, ram, mode=None):
    """Bytes of model this machine can hold: spare RAM plus the VRAM of the discrete GPUs in
    `mode` (None = every discrete GPU, the most the machine can do). An iGPU adds nothing:
    its memory is the same RAM."""
    gl = discrete(gpu_list) if mode is None else [g for g in selected(mode, gpu_list) if not g["integrated"]]
    return max(0, ram - OS_RESERVE) + sum((g["vramTotalMiB"] or 0) * MIB for g in gl)


def fits(entry, gpu_list, ram, mode=None):
    return weights(entry) * 1.1 + GIB <= capacity(gpu_list, ram, mode)


def igpu_gtt(sel):
    """Shared memory (GTT) bytes when every GPU of `sel` is integrated, else 0."""
    if not sel or not all(g["integrated"] for g in sel):
        return 0
    return sum(g.get("gttMiB") or 0 for g in sel) * MIB


def igpu_room(entry, sel):
    """What an iGPU's GTT leaves for the context once `entry`'s weights are in, or None when
    `sel` isn't an iGPU run (or its GTT is unknown)."""
    gtt = igpu_gtt(sel)
    return gtt - weights(entry) * 1.15 if gtt else None


def igpu_too_small(entry, sel):
    """An iGPU holds the model and its context in shared memory (GTT), which is much smaller
    than RAM. Past that limit the GPU queue dies ("Not enough memory for command submission").
    Returns GTT bytes when `entry` with the smallest context won't fit in the iGPU(s) of `sel`,
    else 0."""
    room = igpu_room(entry, sel)
    smallest = CTX_STEPS[0] * entry["kv_kib_per_token"] * 1024
    return igpu_gtt(sel) if room is not None and room < smallest else 0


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
    """True when every file `entry` can't run without is in ~/ai/models at its full size."""
    return all(on_disk(f) for f in entry["files"] if not f.get("optional"))


def install_choice(gpu_list, ram):
    """What install.sh offers by default: the model already installed (so re-running the
    installer never swaps it behind your back), else a model already downloaded, else the
    suggestion for this machine. A pick whose download was cut off comes first, so a re-run
    finishes it."""
    pending = find_model(_read_id(PENDING_FILE) or "")
    if pending and not downloaded(pending):
        return pending                      # an interrupted download: finish it
    current = find_model(chosen_model_id() or "")
    if current and downloaded(current):
        return current
    # An install from before ~/ai/model existed: keep what is on disk, as a start would.
    return downloaded_choice(gpu_list, ram) or suggested_model(gpu_list, ram)


def downloaded_choice(gpu_list, ram):
    """The best downloaded model that fits, else the smallest downloaded one, else None."""
    have = [m for m in catalog() if downloaded(m)]
    return next((m for m in have if fits(m, gpu_list, ram)), min(have, key=weights, default=None))


def chosen_model_id():
    wanted = setting("LLM_MODEL")
    if wanted:
        return wanted
    return _read_id(MODEL_FILE)


def _read_id(path):
    try:
        with open(path) as f:
            return f.read().strip() or None
    except OSError:
        return None


def current_model(gpu_list, ram):
    """(entry, fits) for the model the server will run: LLM_MODEL or ~/ai/model when it names a
    catalog entry; otherwise a downloaded model (the best that fits, else the smallest), else
    the suggestion."""
    entry = find_model(chosen_model_id() or "") or downloaded_choice(gpu_list, ram)
    return pick_model(gpu_list, ram, entry and entry["id"])


class ModelMissing(Exception):
    """The model a start would run isn't downloaded."""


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


def chosen_ctx(entry=None):
    """(tokens, locked): LLM_CTX wins and locks the slider; else the slider's pick in ~/ai/ctx."""
    want = model_setting("LLM_CTX", entry) if entry else setting("LLM_CTX")
    if want and want.isdigit():
        return int(want), True
    saved = _read_id(CTX_FILE)
    return (int(saved), False) if saved and saved.isdigit() and int(saved) > 0 else (None, False)


def set_ctx(tokens):
    """Save the slider's pick; None goes back to the automatic size. That is written too, not
    deleted, so ctx_changed_at() sees it."""
    with open(CTX_FILE + ".tmp", "w") as f:
        f.write("auto\n" if tokens is None else f"{int(tokens)}\n")
    os.replace(CTX_FILE + ".tmp", CTX_FILE)


def ctx_changed_at():
    """When the context choice last changed: the slider, or llm.env (LLM_CTX). 0 if never."""
    times = [0]
    for path in (CTX_FILE, ENV_FILE):
        try:
            times.append(os.path.getmtime(path))
        except OSError:
            pass
    return max(times)


def context_size(entry, headroom, cap=None, measured=False):
    """`cap` (tokens) limits the slider's pick, and the automatic size too when it was `measured`
    (an estimate is too rough to shrink that); LLM_CTX is the user's word and is never capped."""
    want, locked = chosen_ctx(entry)
    if want:
        want = min(want, ctx_steps(entry)[-1])
        return want if locked or cap is None else min(want, max(cap, ctx_steps(entry)[0]))
    budget = max(0, headroom) * 0.6
    top = entry.get("max_ctx", CTX_STEPS[-1])
    if measured and cap is not None:
        top = min(top, cap)
    fit = [c for c in CTX_STEPS if c <= top and c * entry["kv_kib_per_token"] * 1024 <= budget]
    return fit[-1] if fit else CTX_STEPS[0]


def kv_bytes(entry, tokens):
    return tokens * entry["kv_kib_per_token"] * 1024


def ctx_steps(entry):
    """The sizes the slider offers: up to what the model supports."""
    top = entry.get("max_ctx", SLIDER_STEPS[-1])
    return [c for c in SLIDER_STEPS if c <= top] or [SLIDER_STEPS[0]]


def ctx_limit(entry, avail_bytes):
    """The biggest slider step whose KV cache fits in `avail_bytes` (never below the smallest)."""
    steps = ctx_steps(entry)
    return max([c for c in steps if kv_bytes(entry, c) <= avail_bytes] or [steps[0]])


def measurable(sel):
    """Whether every card of `sel` reports the memory in use (Intel's don't), so that what fits
    can be measured. A CPU run (no cards) always can."""
    return all(g.get("metered", True) for g in sel)


def live_ctx_budget(entry, sel, gpu_live, ram_available, running_ctx):
    """Bytes the KV cache could use right now, from what is free: the running server's own cache
    plus the free memory it could grow into. The cache sits with the GPU layers, so on a GPU run
    it is the free VRAM (less GPU_RESERVE per card for compute buffers); on the CPU it is spare RAM.
    None when a card doesn't say what is in use: unmeasured, not full and not empty."""
    mine = kv_bytes(entry, running_ctx or 0)
    cards = [g for g in gpu_live if g["id"] in {s["id"] for s in sel}]
    if any(g["vramUsedMiB"] is None or not g["vramTotalMiB"] for g in cards):
        return None
    if cards and all(g["integrated"] for g in cards):
        free = sum(max(0, (g["vramTotalMiB"] or 0) - (g["vramUsedMiB"] or 0)) for g in cards) * MIB - GPU_RESERVE
    elif cards:
        free = sum(max(0, ((g["vramTotalMiB"] or 0) - (g["vramUsedMiB"] or 0)) * MIB - GPU_RESERVE) for g in cards)
    else:
        free = ram_available - OS_RESERVE
    return mine + max(0, free)


def estimate_ctx_budget(entry, gpu_list, ram, mode):
    """KV-cache bytes when nothing is running yet. The cache sits with the GPU layers, so on a GPU
    run it is what the card(s) have left after the weights (most of them: part may sit in RAM);
    on the CPU it is spare RAM. Rough on purpose: the first run replaces it with a measurement."""
    cards = [g for g in selected(mode, gpu_list) if not g["integrated"]]
    if not cards:
        budget = max(0, capacity(gpu_list, ram, mode) - weights(entry)) * 0.6
        room = igpu_room(entry, selected(mode, gpu_list))       # an iGPU is held to its GTT too
        return budget if room is None else max(0, min(budget, room))
    vram = sum((g["vramTotalMiB"] or 0) for g in cards) * MIB
    return max(0, vram - min(weights(entry) * 1.05, vram * 0.9) - GPU_RESERVE * len(cards))


def ram_available():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def default_ctx(entry, gpu_list, ram, mode, measured=None):
    """The context a start would use for `mode` on this machine (the slider's pick, else automatic).
    A pick made for another model or mode is held to what fits here: `measured` (bytes per
    "model|mode", from earlier runs) or else the estimate. The automatic size obeys `measured` too."""
    sel = selected(mode, gpu_list)
    headroom = capacity(gpu_list, ram, mode) - weights(entry)
    room = igpu_room(entry, sel)
    if room is not None:
        headroom = min(headroom, room)
    # A budget saved for a card that can't be measured is not a measurement: ignore it.
    avail = (measured or {}).get(f"{entry['id']}|{mode}") if measurable(sel) else None
    known = avail is not None
    if not known:
        avail = estimate_ctx_budget(entry, gpu_list, ram, mode)
    return context_size(entry, headroom, ctx_limit(entry, avail), known)


def build_command(mode, extra=(), measured=None):
    """The full llama-server argv for `mode` on this machine. Returns (argv, info)."""
    gl = gpus(probe=True)
    ram = ram_bytes()
    requested = mode = normalize_mode(mode, gl)
    entry, _ = current_model(gl, ram)
    if not downloaded(entry):
        raise ModelMissing(f"{entry['name']} isn't downloaded. Get it with: install.sh --model {entry['id']}")
    ok, note = mode_fit(entry, mode, gl, ram)
    wanted = chosen_model_id()
    if wanted and wanted != entry["id"]:
        note = f"model '{wanted}' isn't in the catalog; using {entry['name']}. " + note
    if igpu_too_small(entry, selected(mode, gl)):
        mode = "cpu"                        # for this start only: the choice stays `requested`
    sel = selected(mode, gl)
    vmap = vulkan_map(gl) if sel else {}

    first = next(f for f in entry["files"] if not f.get("mmproj"))
    argv = [LLAMA_SERVER, "-m", os.path.join(MODEL_DIR, os.path.basename(first["path"]))]
    for f in model_files(entry):
        path = os.path.join(MODEL_DIR, os.path.basename(f["path"]))
        if f.get("mmproj"):
            argv += ["--mmproj", path]
        elif f.get("optional") == "draft":
            argv += ["--spec-draft-model", path] + entry["draft_args"]

    if not sel:
        argv += ["--device", "none"]
    else:
        argv += ["--device", ",".join(vmap[g["id"]] for g in sel)]
        real = [g for g in sel if not g["integrated"]]
        if len(sel) > 1:
            argv += ["--tensor-split", tensor_split(entry, sel)]
        if real and entry.get("cpu_moe_curve"):
            vram_gib = sum((g["vramTotalMiB"] or 0) for g in real) / 1024
            n = model_setting("LLM_CPU_MOE", entry) or str(max(0, min(entry["layers"], round(interp(entry["cpu_moe_curve"], vram_gib)))))
            if n != "0":            # 0 is llama.cpp's default: leave the flag out
                argv += ["--n-cpu-moe", n]
    threads = model_setting("LLM_THREADS", entry)
    if threads:                     # llama.cpp already defaults to the physical core count
        argv += ["-t", threads]

    ctx = default_ctx(entry, gl, ram, mode, measured)
    s = entry["sampling"]
    argv += ["-c", str(ctx), "-np", "1", "-fa", "on", "--jinja",
             "--temp", str(s["temp"]), "--top-p", str(s["top_p"]), "--top-k", str(s["top_k"]), "--min-p", str(s["min_p"]),
             "--alias", alias(entry), "--host", "127.0.0.1", "--port", str(PORT)] + entry["args"]
    argv += shlex.split(model_setting("LLM_ARGS", entry) or "") + list(extra)     # last, so they win
    return argv, {"mode": mode, "requested": requested, "requestedKey": mode_key(requested, gl),
                  "vulkanBySlot": slot_map(vmap, gl), "model": entry["id"], "modelName": entry["name"], "fits": ok,
                  "ctx": ctx, "vulkan": vmap, "note": note}


def tensor_split(entry, sel):
    """LLM_TENSOR_SPLIT, else a split the model's catalog entry tuned for exactly these cards
    (Muse Glimmer: 52,48 for an RX 9060 XT + RTX 3060), else one proportional to VRAM. The kernel can list
    the same cards in another order after a reboot, so a tuned split is matched card by card."""
    forced = model_setting("LLM_TENSOR_SPLIT", entry)
    if forced:
        return forced
    names = [g["name"] for g in sel]
    for cards, split in entry.get("tensor_split", {}).items():
        share = list(zip(cards.split("+"), split.split(",")))
        if sorted(n for n, _ in share) == sorted(names):
            return ",".join(share.pop(next(i for i, (n, _) in enumerate(share) if n == name))[1] for name in names)
    return ",".join(str(g["vramTotalMiB"] or 1) for g in sel)


# ---------- other tools ------------------------------------------------------

def pi_provider(entry, ctx):
    """The Pi agent provider for the local server, described from the installed model."""
    vision = any(f.get("mmproj") for f in model_files(entry))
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
                     "quant": m["quant"], "arch": m["arch"],
                     "extras": {f["optional"]: on_disk(f) for f in m["files"] if f.get("optional")},
                     "fits": fits(m, gl, ram), "downloaded": downloaded(m),
                     "suggested": m["id"] == best["id"], "current": m["id"] == entry["id"]}
                    for m in catalog()],
    }
