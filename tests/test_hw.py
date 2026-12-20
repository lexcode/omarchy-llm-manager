"""Run with: python3 -m unittest discover -s tests
Simulates other machines by replacing hw.gpus / hw.ram_bytes / hw.cpu_info."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import hw  # noqa: E402


def gpu(i, vendor, name, mib, integrated=False):
    return {"id": f"gpu{i}", "index": i, "vendor": vendor, "name": name, "integrated": integrated,
            "vramTotalMiB": mib, "card": f"card{i}", "slot": f"0000:0{i + 3}:00.0"}


DESKTOP = [gpu(0, "amd", "RX 9060 XT", 16304), gpu(1, "nvidia", "RTX 3060", 12288)]
LAPTOP = [dict(gpu(0, "amd", "Vega Series", 2048, True), gttMiB=13728)]
LIST_DEVICES = """Available devices:
  Vulkan0: AMD Radeon RX 9060 XT (RADV GFX1200) (16304 MiB, 15700 MiB free)
  Vulkan1: NVIDIA GeForce RTX 3060 (12288 MiB, 12100 MiB free)
"""
LAPTOP_DEVICES = "Available devices:\n  Vulkan0: AMD Radeon Vega 8 Graphics (RADV RAVEN) (15776 MiB, 15119 MiB free)\n"


_ISOLATE = []


def setUpModule():
    # The slider's pick (~/ai/ctx) must not leak into plans built from simulated machines.
    d = tempfile.TemporaryDirectory()
    p = mock.patch.object(hw, "CTX_FILE", os.path.join(d.name, "ctx"))
    p.start()
    _ISOLATE.extend([p, d])


def tearDownModule():
    _ISOLATE[0].stop()
    _ISOLATE[1].cleanup()


def build(gpus, ram_gib, mode, env=None, model=None, on_disk=None):
    """build_command on a simulated machine. on_disk: model ids downloaded (None = all)."""
    text = LIST_DEVICES if len(gpus) == 2 else LAPTOP_DEVICES if gpus and gpus[0]["integrated"] else ""
    vmap = hw.vulkan_map_or_card_order(gpus, hw.parse_vulkan_devices(text))
    with mock.patch.object(hw, "gpus", return_value=gpus), \
         mock.patch.object(hw, "ram_bytes", return_value=int(ram_gib * hw.GIB)), \
         mock.patch.object(hw, "cpu_info", return_value={"name": "x", "threads": 8, "cores": 4}), \
         mock.patch.object(hw, "vulkan_map", return_value=vmap), \
         mock.patch.object(hw, "chosen_model_id", return_value=model), \
         mock.patch.object(hw, "downloaded", side_effect=lambda e: on_disk is None or e["id"] in on_disk), \
         mock.patch.dict(os.environ, env or {}):
        return hw.build_command(mode)


def arg(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv else None


class Parsing(unittest.TestCase):
    def test_vulkan_names_map_by_vendor_not_order(self):
        swapped = "Vulkan0: NVIDIA GeForce RTX 3060 (12288 MiB, 1 MiB free)\nVulkan1: AMD Radeon RX 9060 XT (16304 MiB, 1 MiB free)\n"
        m = hw.map_vulkan(DESKTOP, hw.parse_vulkan_devices(swapped))
        self.assertEqual(m, {"gpu0": "Vulkan1", "gpu1": "Vulkan0"})

    def test_igpu_reporting_shared_memory_still_maps(self):
        m = hw.map_vulkan(LAPTOP, hw.parse_vulkan_devices(LAPTOP_DEVICES))
        self.assertEqual(m, {"gpu0": "Vulkan0"})

    def test_igpu_and_dgpu_from_same_vendor(self):
        gl = [gpu(0, "amd", "Vega", 512, True), gpu(1, "amd", "RX 7800 XT", 16368)]
        dev = "Vulkan0: AMD Radeon RX 7800 XT (16368 MiB, 1 MiB free)\nVulkan1: AMD Radeon Graphics (RADV) (8000 MiB, 1 MiB free)\n"
        self.assertEqual(hw.map_vulkan(gl, hw.parse_vulkan_devices(dev)), {"gpu1": "Vulkan0", "gpu0": "Vulkan1"})

    def test_vendor_words_match_whole_words(self):
        # "Generation" contains "ati": that must not make an NVIDIA card a candidate for AMD.
        gl = [gpu(0, "amd", "RX 7600", 8176), gpu(1, "nvidia", "RTX 2000 Ada", 16380)]
        dev = ("Vulkan0: NVIDIA RTX 2000 Ada Generation (8176 MiB, 1 MiB free)\n"
               "Vulkan1: AMD Radeon RX 7600 (RADV NAVI33) (16380 MiB, 1 MiB free)\n")
        self.assertEqual(hw.map_vulkan(gl, hw.parse_vulkan_devices(dev)), {"gpu0": "Vulkan1", "gpu1": "Vulkan0"})

    def test_unknown_vram_comes_from_vulkan(self):
        # An NVIDIA card without nvidia-smi, or an Intel Arc: sysfs has no size, Vulkan does.
        gl = [gpu(0, "nvidia", "RTX 3060", None), gpu(1, "intel", "UHD 770", None, True)]
        hw.fill_vram(gl, hw.parse_vulkan_devices(LIST_DEVICES))
        self.assertEqual((gl[0]["vramTotalMiB"], gl[1]["vramTotalMiB"]), (12288, None))

    def test_core_ultra_arc_graphics_is_integrated(self):
        self.assertTrue(hw.is_integrated("intel", "Meteor Lake-P [Intel Arc Graphics]", "0000:00:02.0", None))
        self.assertTrue(hw.is_integrated("intel", "Lunar Lake [Intel Arc Graphics 130V / 140V]", "0000:00:02.0", None))
        self.assertFalse(hw.is_integrated("intel", "DG2 [Arc A770]", "0000:03:00.0", None))
        self.assertTrue(hw.is_integrated("intel", "Alder Lake-P GT2 [Iris Xe Graphics]", "0000:00:02.0", None))

    def test_amd_apu_with_a_big_carve_out_is_integrated(self):
        self.assertTrue(hw.is_integrated("amd", "Phoenix1", "0000:c4:00.0", 8192))
        self.assertTrue(hw.is_integrated("amd", "Strix Halo [Radeon Graphics / Radeon 8050S / Radeon 8060S]",
                                         "0000:c5:00.0", 98304))
        self.assertTrue(hw.is_integrated("amd", "Rembrandt [Radeon 680M]", "0000:e5:00.0", 4096))
        for raw in ("HawkPoint1", "HawkPoint2", "VanGogh [AMD Custom GPU 0405]"):     # as pci.ids spells them
            self.assertTrue(hw.is_integrated("amd", raw, "0000:c4:00.0", 4096), raw)
        self.assertTrue(hw.is_integrated("amd", "Device 1900", "0000:c5:00.0", 8192, apu=True))   # driver says so
        self.assertTrue(hw.is_integrated("amd", "Device 1234", "0000:05:00.0", 512))     # small carve-out
        self.assertFalse(hw.is_integrated("amd", "Navi 44 [Radeon RX 9060 XT]", "0000:05:00.0", 16304, apu=False))

    def test_amd_cards_stay_discrete(self):
        for raw, mib in (("Navi 44 [Radeon RX 9060 XT]", 16304), ("Vega 10 XT [Radeon RX Vega 64]", 8176),
                         ("Navi 31 [Radeon RX 7900 XT/7900 XTX/7900 GRE/7900M]", 24560), ("Device 7590", 16304)):
            self.assertFalse(hw.is_integrated("amd", raw, "0000:05:00.0", mib), raw)

    def test_amd_card_without_the_apu_flag_stays_discrete(self):
        # Omarchy's kernel 7.3.8 has no `apu` file, and its compute driver gives an RX 9060 XT
        # local_mem_size 0. The compute driver's files are faked so that reading them again fails here.
        dev = "/sys/class/drm/card0/device"
        ints = {f"{dev}/vendor": 0x1002, f"{dev}/mem_info_vram_total": 17095983104}
        kfd = "simd_count 64\nlocal_mem_size 0\ndrm_render_minor 128\n"
        dirs = {"/sys/class/drm": ["card0"], f"{dev}/drm": ["card0", "renderD128"],
                "/sys/class/kfd/kfd/topology/nodes": ["1"]}
        with mock.patch.object(hw, "read_int", ints.get), \
             mock.patch.object(hw, "_lspci_name", return_value="Navi 44 [Radeon RX 9050 / 9060 XT]"), \
             mock.patch("os.listdir", lambda p: dirs[p]), \
             mock.patch("builtins.open", mock.mock_open(read_data=kfd)):
            self.assertFalse(hw.gpus()[0]["integrated"])

    def test_amd_name_tells_cards_with_one_pci_id_apart(self):
        ids = "1.0.0\n7590,\tC0,\tAMD Radeon RX 9060 XT\n7590,\tC7,\tAMD Radeon RX 9060\n"
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("device", "0x7590"), ("revision", "0xc0"), ("ids", ids)):
                with open(os.path.join(d, name), "w") as f:
                    f.write(text)
            self.assertEqual(hw.short_name(hw._amd_name(d, os.path.join(d, "ids"))), "RX 9060 XT")
            self.assertEqual(hw._amd_name(d, os.path.join(d, "missing")), "")

    def test_nvidia_smi_rows_survive_missing_readings(self):
        out = "NVIDIA GeForce RTX 3060, 12288, 9000, [N/A]\n"
        hw._nvidia_smi.cache_clear()
        with mock.patch("subprocess.run", return_value=mock.Mock(stdout=out)):
            rows = hw._nvidia_smi()
        hw._nvidia_smi.cache_clear()
        self.assertEqual(rows, [{"name": "NVIDIA GeForce RTX 3060", "total": 12288, "used": 9000, "watts": None}])

    def test_short_name(self):
        self.assertEqual(hw.short_name("Navi 44 [Radeon RX 9060 XT]"), "RX 9060 XT")
        self.assertEqual(hw.short_name("NVIDIA GeForce RTX 3060"), "RTX 3060")


class VramCache(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patch = mock.patch.multiple(hw, VRAM_CACHE=os.path.join(self.dir.name, "vram.json"),
                                         LLAMA_SERVER=sys.executable)    # any executable: installed
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def arc(self):
        return [dict(gpu(0, "intel", "Arc A770", None), slot="0000:03:00.0")]

    def test_probed_size_is_reused_without_asking_again(self):
        dev = "Vulkan0: Intel(R) Arc(tm) A770 Graphics (DG2) (16288 MiB, 1 MiB free)\n"
        with mock.patch.object(hw, "list_vulkan_devices", return_value=hw.parse_vulkan_devices(dev)) as ask:
            first = self.arc()
            hw.fill_unknown_vram(first)              # a card not seen before: asked once
            again = self.arc()
            hw.fill_unknown_vram(again)              # e.g. the widget's status: from the cache
        self.assertEqual((first[0]["vramTotalMiB"], again[0]["vramTotalMiB"]), (16288, 16288))
        self.assertEqual(ask.call_count, 1)

    def test_nothing_is_remembered_before_llama_server_is_installed(self):
        with mock.patch.object(hw, "LLAMA_SERVER", os.path.join(self.dir.name, "missing")), \
                mock.patch.object(hw, "list_vulkan_devices", return_value=[]) as ask:
            for _ in range(2):
                hw.fill_unknown_vram(self.arc())
        self.assertEqual(ask.call_count, 2)

    def test_a_card_vulkan_cannot_size_is_not_asked_every_poll(self):
        with mock.patch.object(hw.os, "access", return_value=True), \
                mock.patch.object(hw, "list_vulkan_devices", return_value=[]) as ask:
            for _ in range(3):
                hw.fill_unknown_vram(self.arc())
            hw.fill_unknown_vram(self.arc(), probe=True)   # a start asks again
        self.assertEqual(ask.call_count, 2)

    def test_unknown_is_not_remembered_before_llama_server_is_installed(self):
        with mock.patch.object(hw.os, "access", return_value=False), \
                mock.patch.object(hw, "list_vulkan_devices", return_value=[]):
            hw.fill_unknown_vram(self.arc())
        self.assertFalse(os.path.exists(hw.VRAM_CACHE))


class Modes(unittest.TestCase):
    def test_desktop_offers_all_each_and_cpu(self):
        self.assertEqual([m["id"] for m in hw.modes(DESKTOP)], ["all", "gpu0", "gpu1", "cpu"])
        self.assertEqual(hw.default_mode(DESKTOP), "all")

    def test_laptop_defaults_to_cpu(self):
        self.assertEqual(hw.default_mode(LAPTOP), "cpu")
        self.assertNotIn("all", [m["id"] for m in hw.modes(LAPTOP)])

    def test_old_saved_modes_migrate(self):
        self.assertEqual(hw.normalize_mode("both", DESKTOP), "all")
        self.assertEqual(hw.normalize_mode("nvidia", DESKTOP), "gpu1")
        self.assertEqual(hw.normalize_mode("amd", LAPTOP), "gpu0")
        self.assertEqual(hw.normalize_mode("nvidia", LAPTOP), "cpu")

    def test_old_vendor_mode_means_the_graphics_card_not_the_apu(self):
        apu_first = [gpu(0, "amd", "Raphael", 512, True), gpu(1, "amd", "RX 9060 XT", 16304)]
        self.assertEqual(hw.normalize_mode("amd", apu_first), "gpu1")

    def test_resolve_mode_rejects_words_this_machine_cannot_use(self):
        self.assertEqual(hw.resolve_mode("both", DESKTOP), "all")
        self.assertEqual(hw.resolve_mode("both", LAPTOP), "cpu")
        self.assertIsNone(hw.resolve_mode("gpu1", LAPTOP))
        self.assertIsNone(hw.resolve_mode("nvidia", LAPTOP))


class PiProvider(unittest.TestCase):
    def model(self, mid):
        return next(m for m in hw.catalog() if m["id"] == mid)

    def test_vision_only_when_the_model_has_a_projector(self):
        qwen4 = hw.pi_provider(self.model("qwen4-35b-a3b"), 65536)["providers"]["llama-cpp"]["models"][0]
        qwen3 = hw.pi_provider(self.model("qwen3-4b"), 32768)["providers"]["llama-cpp"]["models"][0]
        self.assertEqual(qwen4["input"], ["text", "image"])
        self.assertEqual((qwen4["id"], qwen3["id"]), ("qwen4", "qwen3-4b"))   # ids Pi configs already use
        self.assertEqual(qwen3["input"], ["text"])
        self.assertEqual((qwen4["contextWindow"], qwen3["contextWindow"]), (65536, 32768))


class Fit(unittest.TestCase):
    def model(self, mid):
        return hw.find_model(mid)

    def test_fit_depends_on_where_it_runs(self):
        modes = {m["id"]: m for m in hw.modes_for(self.model("qwen4-35b-a3b"), DESKTOP, 32 * hw.GIB)}
        self.assertTrue(modes["all"]["fits"])
        self.assertTrue(modes["gpu0"]["fits"])          # 29 GiB of RAM + 16 GiB of VRAM
        self.assertFalse(modes["cpu"]["fits"])          # 30.7 GiB of weights in 29 GiB of RAM
        self.assertIn("may fail to load", modes["cpu"]["note"])

    def test_igpu_mode_says_it_will_use_the_cpu(self):
        m = {m["id"]: m for m in hw.modes_for(self.model("qwen3-30b-a3b-q3"), LAPTOP, int(21.4 * hw.GIB))}
        self.assertTrue(m["gpu0"]["cpuFallback"] and m["gpu0"]["fits"])
        self.assertFalse(m["cpu"]["cpuFallback"])

    def choice(self, installed, on_disk, pending=None):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "model.pending")
            if pending:
                with open(path, "w") as f:
                    f.write(pending + "\n")
            with mock.patch.object(hw, "PENDING_FILE", path), \
                 mock.patch.object(hw, "chosen_model_id", return_value=installed), \
                 mock.patch.object(hw, "downloaded", side_effect=lambda e: e["id"] in on_disk):
                return hw.install_choice(LAPTOP, int(21.4 * hw.GIB))["id"]

    def test_installer_finishes_an_interrupted_download(self):
        self.assertEqual(self.choice("qwen3-4b", {"qwen3-4b"}, pending="qwen3-8b"), "qwen3-8b")
        # Finished after all (the pending file outlived it): back to the installed model.
        self.assertEqual(self.choice("qwen3-4b", {"qwen3-4b", "qwen3-8b"}, pending="qwen3-8b"), "qwen3-4b")

    def test_installer_keeps_the_installed_model(self):
        self.assertEqual(self.choice("qwen3-4b", {"qwen3-4b"}), "qwen3-4b")

    def test_installer_suggests_when_nothing_usable_is_installed(self):
        self.assertEqual(self.choice(None, set()), "qwen3-30b-a3b-q3")
        self.assertEqual(self.choice("qwen3-4b", set()), "qwen3-30b-a3b-q3")       # chosen, never downloaded

    def test_installer_keeps_a_downloaded_model_without_a_saved_choice(self):
        # An install from before ~/ai/model existed, or a setting naming a model that's gone.
        self.assertEqual(self.choice(None, {"qwen3-4b"}), "qwen3-4b")
        self.assertEqual(self.choice("gone-model", {"qwen3-4b"}), "qwen3-4b")


class Plans(unittest.TestCase):
    def test_desktop_keeps_the_tested_setup(self):
        # The command the old run-qwen4.sh ran in "both" mode, but split by VRAM: its 52,48 ran the
        # RTX 3060 out of memory at a 98k context and was no faster.
        argv, info = build(DESKTOP, 32, "all")
        self.assertEqual(info["model"], "qwen4-35b-a3b")
        self.assertEqual(arg(argv, "--device"), "Vulkan0,Vulkan1")
        self.assertEqual(arg(argv, "--tensor-split"), "16304,12288")
        self.assertNotIn("--n-cpu-moe", argv)
        self.assertNotIn("-t", argv)
        self.assertEqual(arg(argv, "-c"), "65536")
        self.assertEqual(arg(argv, "--alias"), "qwen4")
        self.assertIn("per_layer_token_embd=CPU", argv)

    def test_tuned_split_follows_the_cards_when_their_order_changes(self):
        swapped = [gpu(0, "nvidia", "RTX 3060", 12288), gpu(1, "amd", "RX 9060 XT", 16304)]
        entry = {"id": "x", "tensor_split": {"RX 9060 XT+RTX 3060": "52,48"}}
        self.assertEqual((hw.tensor_split(entry, DESKTOP), hw.tensor_split(entry, swapped)), ("52,48", "48,52"))

    def test_other_gpu_pairs_split_by_vram(self):
        pair = [gpu(0, "nvidia", "RTX 4070", 12282), gpu(1, "nvidia", "RTX 3060", 12288)]
        self.assertEqual(arg(build(pair, 32, "all")[0], "--tensor-split"), "12282,12288")

    def test_desktop_single_card_matches_measured_values(self):
        self.assertEqual(arg(build(DESKTOP, 32, "gpu0")[0], "--n-cpu-moe"), "23")
        self.assertEqual(arg(build(DESKTOP, 32, "gpu1")[0], "--n-cpu-moe"), "25")
        self.assertEqual(arg(build(DESKTOP, 32, "gpu1")[0], "--device"), "Vulkan1")

    def test_tensor_split_override(self):
        argv, _ = build(DESKTOP, 32, "all", {"LLM_TENSOR_SPLIT": "52,48"})
        self.assertEqual(arg(argv, "--tensor-split"), "52,48")

    def test_laptop_runs_on_cpu_with_a_model_that_fits(self):
        argv, info = build(LAPTOP, 21.4, "cpu")
        self.assertEqual(info["model"], "qwen3-30b-a3b-q3")
        self.assertTrue(info["fits"])
        self.assertEqual(arg(argv, "--device"), "none")
        self.assertNotIn("-t", argv)                     # llama.cpp picks the core count itself
        self.assertIn(int(arg(argv, "-c")), (16384, 32768))

    def test_igpu_falls_back_to_cpu_when_the_model_exceeds_shared_memory(self):
        argv, info = build(LAPTOP, 21.4, "gpu0")        # 30B 3-bit: 12.9 GiB vs 13.4 GiB of GTT
        self.assertEqual((arg(argv, "--device"), info["mode"]), ("none", "cpu"))
        self.assertIn("too big", info["note"])
        self.assertEqual(info["requested"], "gpu0")      # what gets saved: the choice, not the fallback
        argv, info = build(LAPTOP, 21.4, "gpu0", model="qwen3-4b")
        self.assertEqual((arg(argv, "--device"), info["note"]), ("Vulkan0", ""))

    def test_igpu_context_fits_in_shared_memory(self):
        # 32 GiB of RAM but 16 GiB of GTT: free RAM alone would allow a 32k context (3 GiB of
        # cache) on top of 14.8 GiB of weights, more than the GTT holds.
        igpu = [dict(gpu(0, "amd", "Radeon 780M", 512, True), gttMiB=16384)]
        entry = hw.find_model("qwen3-30b-a3b-q3")
        argv, info = build(igpu, 32, "gpu0", model="qwen3-30b-a3b-q3")
        self.assertEqual(info["mode"], "gpu0")
        kv = int(arg(argv, "-c")) * entry["kv_kib_per_token"] * 1024
        self.assertLessEqual(hw.weights(entry) * 1.15 + kv, 16384 * hw.MIB)

    def test_igpu_without_room_for_any_context_falls_back(self):
        entry = hw.find_model("qwen3-30b-a3b-q3")
        just_weights = int(hw.weights(entry) * 1.15 / hw.MIB) + 1
        igpu = [dict(gpu(0, "amd", "Radeon 780M", 512, True), gttMiB=just_weights)]
        self.assertTrue(hw.igpu_too_small(entry, igpu))

    def glimmer(self, extras=(), env=None, gpus=DESKTOP):
        with mock.patch.object(hw, "on_disk", side_effect=lambda f: f.get("optional") in extras):
            return build(gpus, 32, "all", env, model="muse-glimmer-1.5-30b")

    def test_glimmer_loads_optional_files_only_when_they_are_there(self):
        argv, info = self.glimmer()
        self.assertEqual((info["model"], arg(argv, "--alias")), ("muse-glimmer-1.5-30b", "muse-glimmer"))
        self.assertIn("Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf", arg(argv, "-m"))
        self.assertNotIn("--mmproj", argv)
        self.assertNotIn("--spec-draft-model", argv)
        argv, _ = self.glimmer(("draft",))
        self.assertIn("dflash-Muse", arg(argv, "--spec-draft-model"))
        self.assertEqual(arg(argv, "--spec-type"), "draft-dflash")

    def test_optional_files_do_not_count_as_missing(self):
        entry = hw.find_model("muse-glimmer-1.5-30b")
        with mock.patch.object(hw, "on_disk", side_effect=lambda f: not f.get("optional")):
            self.assertTrue(hw.downloaded(entry))
            self.assertEqual(hw.weights(entry), 15686273440)
        with mock.patch.object(hw, "on_disk", side_effect=lambda f: bool(f.get("optional"))):
            self.assertFalse(hw.downloaded(entry))

    def test_settings_for_one_model_leave_the_others_alone(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(hw, "ENV_FILE", os.path.join(d, "llm.env")):
            with open(hw.ENV_FILE, "w") as f:
                f.write("LLM_TENSOR_SPLIT@muse-glimmer-1.5-30b=60,40\nLLM_CTX@muse-glimmer-1.5-30b=16384\n"
                        "LLM_ARGS@muse-glimmer-1.5-30b=-b 4096 -ub 1024\nLLM_THREADS=6\n")
            argv, _ = self.glimmer()
            self.assertEqual((arg(argv, "--tensor-split"), arg(argv, "-c"), arg(argv, "-ub"), arg(argv, "-t")),
                             ("60,40", "16384", "1024", "6"))
            argv, _ = build(DESKTOP, 32, "all")
            self.assertEqual((arg(argv, "--tensor-split"), arg(argv, "-c"), arg(argv, "-ub"), arg(argv, "-t")),
                             ("16304,12288", "65536", None, "6"))
            self.assertEqual(arg(self.glimmer(env={"LLM_TENSOR_SPLIT": "1,1"})[0], "--tensor-split"), "1,1")

    def test_refuses_a_model_that_is_not_downloaded(self):
        with self.assertRaises(hw.ModelMissing):
            build(LAPTOP, 21.4, "cpu", model="qwen3-4b", on_disk={"qwen3-8b"})

    def test_unknown_model_setting_uses_a_downloaded_model(self):
        _, info = build(LAPTOP, 21.4, "cpu", model="qwen3-8", on_disk={"qwen3-4b"})
        self.assertEqual(info["model"], "qwen3-4b")
        self.assertIn("isn't in the catalog", info["note"])

    def test_small_machine_gets_a_small_model_and_small_context(self):
        argv, info = build([], 12, "cpu")
        self.assertEqual(info["model"], "qwen3-8b")
        self.assertLessEqual(int(arg(argv, "-c")), 16384)

    def test_tiny_machine_still_gets_something(self):
        _, info = build([], 4, "cpu")
        self.assertEqual(info["model"], "qwen3-4b")

    def test_gpu_only_model_choice_counts_vram(self):
        # 16 GB RAM + a 24 GB card: Qwen4 fits because its experts can spill into RAM.
        self.assertEqual(build([gpu(0, "nvidia", "RTX 4090", 24564)], 16, "gpu0")[1]["model"], "qwen4-35b-a3b")
        # 12 GB RAM + an 8 GB card has room for the 3-bit 30B model but not the 4-bit one.
        self.assertEqual(build([gpu(0, "nvidia", "RTX 3070", 8192)], 12, "gpu0")[1]["model"], "qwen3-30b-a3b-q3")

    def test_threads_override(self):
        self.assertEqual(arg(build(LAPTOP, 21.4, "cpu", {"LLM_THREADS": "6"})[0], "-t"), "6")

    def test_context_override(self):
        self.assertEqual(arg(build(LAPTOP, 21.4, "cpu", {"LLM_CTX": "8192"})[0], "-c"), "8192")


class ContextSlider(unittest.TestCase):
    ENTRY = hw.find_model("qwen4-35b-a3b")

    def live(self, free):
        """Both desktop GPUs, each with `free` MiB free."""
        return [dict(g, vramUsedMiB=g["vramTotalMiB"] - free) for g in DESKTOP]

    def test_limit_follows_free_vram(self):
        sel = hw.selected("all", DESKTOP)
        small = hw.live_ctx_budget(self.ENTRY, sel, self.live(1500), 8 * hw.GIB, 65536)
        big = hw.live_ctx_budget(self.ENTRY, sel, self.live(4000), 8 * hw.GIB, 65536)
        self.assertLess(hw.ctx_limit(self.ENTRY, small), hw.ctx_limit(self.ENTRY, big))

    def test_running_cache_counts_as_available(self):
        sel = hw.selected("all", DESKTOP)
        budget = hw.live_ctx_budget(self.ENTRY, sel, self.live(0), 8 * hw.GIB, 65536)
        self.assertEqual(hw.ctx_limit(self.ENTRY, budget), 65536)

    def test_a_card_without_a_used_reading_is_unmeasured(self):
        live = [dict(g, vramUsedMiB=None) for g in DESKTOP]     # Intel, iGPU or Arc
        self.assertIsNone(hw.live_ctx_budget(self.ENTRY, hw.selected("gpu0", DESKTOP), live, 8 * hw.GIB, 8192))

    def test_a_start_ignores_a_budget_saved_for_an_unmetered_card(self):
        cards = [dict(g, metered=False) for g in DESKTOP]
        saved = {f"{self.ENTRY['id']}|all": hw.kv_bytes(self.ENTRY, 8192)}
        with mock.patch.object(hw, "chosen_ctx", return_value=(None, False)):
            self.assertEqual(hw.default_ctx(self.ENTRY, cards, 31 * hw.GIB, "all", saved), 65536)

    def test_a_pick_on_an_igpu_stays_inside_shared_memory(self):
        entry = hw.find_model("qwen3-8b")
        gtt = int((hw.weights(entry) * 1.15 + hw.kv_bytes(entry, 8192)) // hw.MIB) + 1
        with mock.patch.object(hw, "chosen_ctx", return_value=(32768, False)):
            self.assertEqual(hw.default_ctx(entry, [dict(LAPTOP[0], gttMiB=gtt)], 64 * hw.GIB, "gpu0"), 8192)

    def test_cpu_run_uses_spare_ram(self):
        budget = hw.live_ctx_budget(self.ENTRY, [], self.live(0), 6 * hw.GIB, 0)
        self.assertEqual(hw.ctx_limit(self.ENTRY, budget), 131072)     # 3 GiB / 24 KiB

    def test_model_limit_caps_the_steps(self):
        small = hw.find_model("qwen3-8b")
        self.assertEqual(hw.ctx_steps(small)[-1], 32768)      # 40960 is not a slider step
        self.assertEqual(hw.ctx_limit(small, 10 ** 12), hw.ctx_steps(small)[-1])

    def test_never_below_the_smallest_step(self):
        self.assertEqual(hw.ctx_limit(self.ENTRY, 0), hw.ctx_steps(self.ENTRY)[0])

    def test_slider_choice_is_used_and_env_wins(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(hw, "CTX_FILE", os.path.join(d, "ctx")):
            hw.set_ctx(131072)
            self.assertEqual(hw.chosen_ctx(), (131072, False))
            with mock.patch.dict(os.environ, {"LLM_CTX": "8192"}):
                self.assertEqual(hw.chosen_ctx(), (8192, True))
            with mock.patch.object(hw, "estimate_ctx_budget", return_value=64 * hw.GIB):   # as if measured to fit
                argv, _ = build(DESKTOP, 31, "all")
            self.assertEqual(arg(argv, "-c"), "131072")
            hw.set_ctx(None)
            self.assertEqual(hw.chosen_ctx(), (None, False))

    def test_saved_pick_is_clamped_to_the_model(self):
        small = hw.find_model("qwen3-8b")
        with mock.patch.object(hw, "CTX_FILE", os.path.join(tempfile.gettempdir(), "no-such-ctx")):
            with mock.patch.object(hw, "chosen_ctx", return_value=(262144, False)):
                self.assertEqual(hw.context_size(small, 0), 32768)

    def test_start_holds_a_stale_pick_to_what_fits(self):
        with mock.patch.object(hw, "chosen_ctx", return_value=(1048576, False)):
            key = f"{self.ENTRY['id']}|all"
            small = hw.default_ctx(self.ENTRY, DESKTOP, 31 * hw.GIB, "all", {key: 2 * hw.GIB})
            self.assertEqual(small, hw.ctx_limit(self.ENTRY, 2 * hw.GIB))
            self.assertLess(small, hw.ctx_steps(self.ENTRY)[-1])
        with mock.patch.object(hw, "chosen_ctx", return_value=(1048576, True)):     # LLM_CTX is never capped
            self.assertEqual(hw.default_ctx(self.ENTRY, DESKTOP, 31 * hw.GIB, "all", {key: 2 * hw.GIB}),
                             hw.ctx_steps(self.ENTRY)[-1])

    def test_automatic_size_obeys_a_measured_budget(self):
        key = f"{self.ENTRY['id']}|all"
        measured = {key: hw.kv_bytes(self.ENTRY, 8192)}
        with mock.patch.object(hw, "chosen_ctx", return_value=(None, False)):
            self.assertEqual(hw.default_ctx(self.ENTRY, DESKTOP, 31 * hw.GIB, "all"), 65536)
            self.assertEqual(hw.default_ctx(self.ENTRY, DESKTOP, 31 * hw.GIB, "all", measured), 8192)
            argv, _ = build(DESKTOP, 31, "all")
            self.assertEqual(arg(argv, "-c"), "65536")      # an estimate alone doesn't shrink a first start

    def test_stopped_estimate_is_gpu_aware(self):
        gpu_run = hw.estimate_ctx_budget(self.ENTRY, DESKTOP, 31 * hw.GIB, "all")
        self.assertLess(gpu_run, 3 * hw.GIB)
        self.assertGreater(hw.estimate_ctx_budget(self.ENTRY, DESKTOP, 64 * hw.GIB, "cpu"), 0)


if __name__ == "__main__":
    unittest.main()
