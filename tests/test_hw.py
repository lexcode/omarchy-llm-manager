"""Run with: python3 -m unittest discover -s tests
Simulates other machines by replacing hw.gpus / hw.ram_bytes / hw.cpu_info."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import hw  # noqa: E402


def gpu(i, vendor, name, mib, integrated=False):
    return {"id": f"gpu{i}", "index": i, "vendor": vendor, "name": name, "integrated": integrated,
            "vramTotalMiB": mib, "card": f"card{i}"}


DESKTOP = [gpu(0, "amd", "RX 9060 XT", 16304), gpu(1, "nvidia", "RTX 3060", 12288)]
LAPTOP = [dict(gpu(0, "amd", "Vega Series", 2048, True), gttMiB=13728)]
LIST_DEVICES = """Available devices:
  Vulkan0: AMD Radeon RX 9060 XT (RADV GFX1200) (16304 MiB, 15700 MiB free)
  Vulkan1: NVIDIA GeForce RTX 3060 (12288 MiB, 12100 MiB free)
"""
LAPTOP_DEVICES = "Available devices:\n  Vulkan0: AMD Radeon Vega 8 Graphics (RADV RAVEN) (15776 MiB, 15119 MiB free)\n"


def build(gpus, ram_gib, mode, env=None, model=None):
    text = LIST_DEVICES if len(gpus) == 2 else LAPTOP_DEVICES if gpus and gpus[0]["integrated"] else ""
    vmap = hw.map_vulkan(gpus, hw.parse_vulkan_devices(text))
    for g in gpus:                      # the same fallback vulkan_map() applies
        vmap.setdefault(g["id"], f"Vulkan{g['index']}")
    with mock.patch.object(hw, "gpus", return_value=gpus), \
         mock.patch.object(hw, "ram_bytes", return_value=int(ram_gib * hw.GIB)), \
         mock.patch.object(hw, "cpu_info", return_value={"name": "x", "threads": 8, "cores": 4}), \
         mock.patch.object(hw, "vulkan_map", return_value=vmap), \
         mock.patch.object(hw, "chosen_model_id", return_value=model), \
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

    def test_short_name(self):
        self.assertEqual(hw.short_name("Navi 44 [Radeon RX 9060 XT]"), "RX 9060 XT")
        self.assertEqual(hw.short_name("NVIDIA GeForce RTX 3060"), "RTX 3060")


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


class PiProvider(unittest.TestCase):
    def model(self, mid):
        return next(m for m in hw.catalog() if m["id"] == mid)

    def test_vision_only_when_the_model_has_a_projector(self):
        qwen4 = hw.pi_provider(self.model("qwen4-35b-a3b"), 65536)["providers"]["llama-cpp"]["models"][0]
        qwen3 = hw.pi_provider(self.model("qwen3-4b"), 32768)["providers"]["llama-cpp"]["models"][0]
        self.assertEqual(qwen4["input"], ["text", "image"])
        self.assertEqual(qwen3["input"], ["text"])
        self.assertEqual((qwen4["contextWindow"], qwen3["contextWindow"]), (65536, 32768))


class Plans(unittest.TestCase):
    def test_desktop_keeps_the_tested_setup(self):
        argv, info = build(DESKTOP, 32, "all")
        self.assertEqual(info["model"], "qwen4-35b-a3b")
        self.assertEqual(arg(argv, "--device"), "Vulkan0,Vulkan1")
        self.assertEqual(arg(argv, "--n-cpu-moe"), "0")
        self.assertEqual(arg(argv, "-c"), "65536")
        self.assertIn("per_layer_token_embd=CPU", argv)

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
        self.assertEqual(arg(argv, "-t"), "4")
        self.assertIn(int(arg(argv, "-c")), (16384, 32768))

    def test_igpu_falls_back_to_cpu_when_the_model_exceeds_shared_memory(self):
        argv, info = build(LAPTOP, 21.4, "gpu0")        # 30B 3-bit: 12.9 GiB vs 13.4 GiB of GTT
        self.assertEqual((arg(argv, "--device"), info["mode"]), ("none", "cpu"))
        self.assertIn("too big", info["note"])
        argv, info = build(LAPTOP, 21.4, "gpu0", model="qwen3-4b")
        self.assertEqual((arg(argv, "--device"), info["note"]), ("Vulkan0", ""))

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

    def test_context_override(self):
        self.assertEqual(arg(build(LAPTOP, 21.4, "cpu", {"LLM_CTX": "8192"})[0], "-c"), "8192")


if __name__ == "__main__":
    unittest.main()
