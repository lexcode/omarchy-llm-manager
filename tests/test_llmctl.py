"""Run with: python3 -m unittest discover -s tests
Pi's models.json handling, against a temporary directory."""
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import hw  # noqa: E402
import llmctl  # noqa: E402

CFG = hw.pi_provider(hw.find_model("qwen3-4b"), 32768)


class PiConfig(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "models.json")
        self.patch = mock.patch.multiple(llmctl, PI_DIR=self.dir.name, PI_MODELS=self.path)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def read(self):
        with open(self.path) as f:
            return json.load(f)

    def test_creates_a_private_file(self):
        self.assertTrue(llmctl.write_pi(CFG))
        self.assertEqual(self.read()["providers"]["llama-cpp"]["models"][0]["id"], "qwen3-4b")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_keeps_other_providers_and_keys(self):
        with open(self.path, "w") as f:
            json.dump({"providers": {"other": {"x": 1}}, "theme": "dark"}, f)
        llmctl.write_pi(CFG)
        cur = self.read()
        self.assertEqual((cur["providers"]["other"], cur["theme"]), ({"x": 1}, "dark"))

    def test_unchanged_entry_leaves_the_file_alone(self):
        llmctl.write_pi(CFG)
        before = os.stat(self.path).st_mtime_ns
        self.assertFalse(llmctl.write_pi(CFG))
        self.assertEqual(os.stat(self.path).st_mtime_ns, before)

    def test_never_overwrites_a_file_it_cannot_parse(self):
        with open(self.path, "w") as f:
            f.write("{ broken")
        with self.assertRaises(ValueError):
            llmctl.write_pi(CFG)
        with open(self.path) as f:
            self.assertEqual(f.read(), "{ broken")

    def test_sync_does_nothing_without_pi(self):
        with mock.patch.object(llmctl, "PI_DIR", os.path.join(self.dir.name, "missing")):
            llmctl.sync_pi(32768)
        self.assertFalse(os.path.exists(self.path))

    def test_sync_reports_a_broken_file_instead_of_failing(self):
        with open(self.path, "w") as f:
            f.write("[]")
        with mock.patch.object(hw, "current_model", return_value=(hw.find_model("qwen3-4b"), True)), \
             mock.patch("sys.stderr") as err:
            llmctl.sync_pi(32768)           # must not raise: it runs inside start
        self.assertIn("not updated", "".join(c.args[0] for c in err.write.call_args_list))

    def test_providers_that_is_not_an_object_is_refused_not_crashed_on(self):
        with open(self.path, "w") as f:
            f.write('{"providers": []}')
        with self.assertRaises(ValueError):
            llmctl.write_pi(CFG)
        with mock.patch.object(hw, "current_model", return_value=(hw.find_model("qwen3-4b"), True)), \
             mock.patch("sys.stderr"):
            llmctl.sync_pi(32768)           # start calls this before launching: must not raise

    def test_user_settings_in_our_provider_survive(self):
        old = hw.pi_provider(hw.find_model("qwen3-30b-a3b-q3"), 16384)["providers"]["llama-cpp"]
        old["apiKey"] = "secret"
        old["models"][0]["maxTokens"] = 4096
        old["models"].append({"id": "my-extra", "name": "Mine"})
        with open(self.path, "w") as f:
            json.dump({"providers": {"llama-cpp": old}}, f)
        self.assertTrue(llmctl.write_pi(CFG))          # switched to qwen3-4b
        p = self.read()["providers"]["llama-cpp"]
        self.assertEqual(p["apiKey"], "secret")
        self.assertEqual([m["id"] for m in p["models"]], ["qwen3-4b", "my-extra"])   # old catalog model gone
        llmctl.write_pi(hw.pi_provider(hw.find_model("qwen3-4b"), 8192))
        p["models"][0]["maxTokens"] = 2048
        with open(self.path, "w") as f:
            json.dump({"providers": {"llama-cpp": p}}, f)
        llmctl.write_pi(hw.pi_provider(hw.find_model("qwen3-4b"), 8192))
        m = self.read()["providers"]["llama-cpp"]["models"][0]
        self.assertEqual((m["maxTokens"], m["contextWindow"]), (2048, 8192))

    def test_context_comes_from_the_server_only_if_it_runs_this_model(self):
        q4b, q30 = hw.find_model("qwen3-4b"), hw.find_model("qwen3-30b-a3b-q3")
        running = (123, ["llama-server", "-m", "/x/" + os.path.basename(q30["files"][0]["path"])])
        with mock.patch.object(llmctl, "find_server", return_value=running), \
             mock.patch.object(llmctl, "server_ctx", return_value=99999), \
             mock.patch.object(llmctl, "with_state", return_value="cpu"), \
             mock.patch.object(hw, "gpus", return_value=[]), \
             mock.patch.object(hw, "ram_bytes", return_value=16 << 30), \
             mock.patch.object(hw, "default_ctx", return_value=32768), \
             mock.patch.object(hw, "build_command", side_effect=AssertionError("asks Vulkan")):
            self.assertEqual(llmctl.pi_ctx(q30), 99999)     # the running model: what the server says
            self.assertEqual(llmctl.pi_ctx(q4b), 32768)     # just switched: what its next start will use, no Vulkan probe


DESKTOP = [{"id": "gpu0", "index": 0, "vendor": "amd", "name": "RX 9060 XT", "integrated": False,
            "vramTotalMiB": 16304, "card": "card0", "slot": "0000:03:00.0"},
           {"id": "gpu1", "index": 1, "vendor": "nvidia", "name": "RTX 3060", "integrated": False,
            "vramTotalMiB": 12288, "card": "card1", "slot": "0000:07:00.0"}]
# The same two cards after a reboot that probed them the other way round.
SWAPPED = [dict(DESKTOP[1], id="gpu0", index=0, card="card0"), dict(DESKTOP[0], id="gpu1", index=1, card="card1")]


class Status(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patch = mock.patch.multiple(llmctl, STATE_DIR=self.dir.name,
                                         STATE=os.path.join(self.dir.name, "energy.json"))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def status(self, server, light=False, gl=DESKTOP, vmap=None):
        with mock.patch.object(llmctl, "find_server", return_value=server), \
             mock.patch.object(hw, "gpus", return_value=gl) as gpus, \
             mock.patch.object(hw, "vulkan_map", return_value=vmap or {"gpu0": "Vulkan0", "gpu1": "Vulkan1"}) as vmap, \
             mock.patch.object(hw, "read_live", side_effect=lambda gl: [dict(g, watts=None) for g in gl]), \
             mock.patch.object(llmctl, "started_at", return_value=0), \
             mock.patch.object(llmctl, "health", return_value="loading"), \
             mock.patch.object(llmctl, "last_speed", return_value=None), \
             mock.patch("builtins.print") as out:
            llmctl.status(0, light)
        return json.loads(out.call_args.args[0]), gpus, vmap

    def test_light_check_with_the_server_off_leaves_the_gpus_alone(self):
        out, gpus, _ = self.status((None, []), light=True)
        gpus.assert_not_called()                    # nvidia-smi would wake a sleeping dGPU
        self.assertFalse(out["running"])
        self.assertFalse(os.path.exists(llmctl.STATE))

    def test_server_started_elsewhere_gets_its_real_mode(self):
        # The old run-qwen4.sh, amd only, from before this tool saved a Vulkan map.
        old = (42, ["llama-server", "--device", "Vulkan0", "--port", "8888"])
        out, _, vmap = self.status(old)
        self.assertEqual(out["mode"], "gpu0")
        self.assertEqual([g["inUse"] for g in out["gpus"]], [True, False])
        out, _, vmap = self.status(old)             # learned once, then read from the state file
        vmap.assert_not_called()
        self.assertEqual(out["mode"], "gpu0")

    def test_cpu_start_keeps_the_saved_map(self):
        llmctl.remember({"mode": "all", "vulkanBySlot": {"0000:03:00.0": "Vulkan1", "0000:07:00.0": "Vulkan0"}})
        llmctl.remember({"mode": "cpu", "vulkanBySlot": {}})
        st = llmctl.read_state()
        self.assertEqual((st["mode"], llmctl.saved_vulkan(st, DESKTOP)["gpu0"]), ("cpu", "Vulkan1"))

    def test_cpu_fallback_keeps_the_chosen_mode(self):
        llmctl.remember({"mode": "cpu", "requested": "gpu0", "requestedKey": "pci:0000:03:00.0", "vulkanBySlot": {}})
        self.assertEqual(llmctl.read_state()["mode"], "pci:0000:03:00.0")

    def test_saved_choices_follow_the_card_when_the_order_changes(self):
        # Chosen and started on the RX 9060 XT, then a reboot makes it gpu1.
        llmctl.remember({"mode": "gpu0", "requestedKey": hw.mode_key("gpu0", DESKTOP),
                         "vulkanBySlot": hw.slot_map({"gpu0": "Vulkan0", "gpu1": "Vulkan1"}, DESKTOP)})
        st = llmctl.read_state()
        self.assertEqual(hw.normalize_mode(st["mode"], SWAPPED), "gpu1")
        self.assertEqual(llmctl.saved_vulkan(st, SWAPPED), {"gpu0": "Vulkan1", "gpu1": "Vulkan0"})

    def test_a_map_from_an_earlier_boot_is_learned_again(self):
        llmctl.remember({"mode": "all", "vulkanBySlot": hw.slot_map({"gpu0": "Vulkan0", "gpu1": "Vulkan1"}, DESKTOP)})
        server = (42, ["llama-server", "--device", "Vulkan0", "--port", "8888"])
        with mock.patch.object(llmctl, "boot_id", return_value="another-boot"):
            # After the reboot Vulkan0 is the RTX 3060, which is now card0.
            out, _, vmap = self.status(server, gl=SWAPPED, vmap={"gpu0": "Vulkan0", "gpu1": "Vulkan1"})
        vmap.assert_called_once()
        self.assertEqual(out["mode"], "gpu0")
        self.assertEqual([g["name"] for g in out["gpus"] if g["inUse"]], ["RTX 3060"])

    def test_old_state_saved_by_gpu_number_is_not_trusted(self):
        with open(llmctl.STATE, "w") as f:
            json.dump({"mode": "gpu1", "vulkan": {"gpu0": "Vulkan1", "gpu1": "Vulkan0"}}, f)
        self.assertEqual(llmctl.saved_vulkan(llmctl.read_state(), DESKTOP), {})


class ContextCard(unittest.TestCase):
    """What `status` tells the slider, with nothing picked."""
    ENTRY = hw.find_model("qwen4-35b-a3b")
    KEY = "qwen4-35b-a3b|all"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patch = mock.patch.multiple(llmctl, STATE_DIR=self.dir.name,
                                         STATE=os.path.join(self.dir.name, "energy.json"))
        self.patch.start()
        self.files = mock.patch.multiple(hw, CTX_FILE=os.path.join(self.dir.name, "ctx"),
                                         ENV_FILE=os.path.join(self.dir.name, "llm.env"))
        self.files.start()

    def tearDown(self):
        self.files.stop()
        self.patch.stop()
        self.dir.cleanup()

    def status(self, model=None, ctx=65536, selected=None, free=4000, gpus=DESKTOP, started=0, health="ready", on_read=lambda: None):
        """`status` with `model` running at `ctx` (None: server off) and `selected` chosen."""
        server = (None, [])
        if model:
            path = hw.find_model(model)["files"][0]["path"]
            server = (42, ["llama-server", "-m", "/x/" + os.path.basename(path), "-c", str(ctx)])
        entry = hw.find_model(selected) if selected else self.ENTRY
        live = [dict(g, watts=None, vramUsedMiB=g["vramTotalMiB"] - free if g.get("metered", True) else None)
                for g in gpus]
        with mock.patch.object(llmctl, "find_server", return_value=server), \
             mock.patch.object(hw, "gpus", return_value=gpus), \
             mock.patch.object(hw, "vulkan_map", return_value={"gpu0": "Vulkan0", "gpu1": "Vulkan1"}), \
             mock.patch.object(hw, "read_live", side_effect=lambda gl: on_read() or live), \
             mock.patch.object(hw, "current_model", return_value=(entry, "")), \
             mock.patch.object(hw, "ram_bytes", return_value=31 * hw.GIB), \
             mock.patch.object(hw, "ram_available", return_value=16 * hw.GIB), \
             mock.patch.object(hw, "chosen_ctx", return_value=(None, False)), \
             mock.patch.object(llmctl, "mode_from_args", return_value="all"), \
             mock.patch.object(llmctl, "started_at", return_value=started), \
             mock.patch.object(llmctl, "health", side_effect=health if callable(health) else lambda: health), \
             mock.patch.object(llmctl, "idle_seconds", return_value=0), \
             mock.patch.object(llmctl, "last_speed", return_value=None), \
             mock.patch("builtins.print") as out:
            llmctl.status(0, False)
        return json.loads(out.call_args.args[0])["context"]

    def remember(self, tokens):
        llmctl.with_state(lambda st: st.update(mode="all", ctxBytes={self.KEY: hw.kv_bytes(self.ENTRY, tokens)}))

    def test_another_models_server_is_not_measured_for_the_chosen_one(self):
        ctx = self.status("qwen4-35b-a3b", selected="qwen3-8b")
        self.assertEqual((ctx["running"], ctx["measured"]), (None, None))
        self.assertFalse([k for k in llmctl.read_state().get("ctxBytes", {}) if k.startswith("qwen3-8b|")])

    def test_a_loading_server_is_not_measured(self):
        self.remember(8192)
        ctx = self.status("qwen4-35b-a3b", ctx=8192, free=16000, health="loading")    # weights not in VRAM yet
        self.assertEqual((ctx["limit"], ctx["estimate"], ctx["measured"]), (8192, True, None))

    def test_a_loading_server_does_not_raise_the_limit_to_its_own_size(self):
        off = self.status()["limit"]                          # nothing measured yet
        self.assertLess(off, 262144)
        self.assertEqual(self.status("qwen4-35b-a3b", ctx=262144, health="loading")["limit"], off)
        self.remember(8192)
        self.assertEqual(self.status("qwen4-35b-a3b", ctx=262144, health="loading")["limit"], 8192)

    def test_readiness_is_checked_before_the_memory_is_read(self):
        calls = []
        self.status("qwen4-35b-a3b", health=lambda: calls.append("health") or "ready",
                    on_read=lambda: calls.append("read"))
        self.assertEqual(calls, ["health", "read", "health"])

    def test_a_server_that_exits_during_the_reading_is_not_measured(self):
        self.remember(8192)
        answers = iter(["ready", "starting"])                 # gone by the time the memory was read
        ctx = self.status("qwen4-35b-a3b", ctx=8192, free=16000, health=lambda: next(answers))
        self.assertEqual((ctx["limit"], ctx["measured"]), (8192, None))
        self.assertEqual(llmctl.read_state()["ctxBytes"][self.KEY], hw.kv_bytes(self.ENTRY, 8192))

    def test_a_server_that_is_starting_or_failing_is_not_measured(self):
        for health in ("starting", "error"):
            self.assertIsNone(self.status("qwen4-35b-a3b", ctx=8192, health=health)["measured"], health)

    def test_automatic_while_running_shows_what_a_restart_would_use(self):
        self.remember(131072)
        hw.set_ctx(None)                                      # a pick removed after the start
        ctx = self.status("qwen4-35b-a3b", ctx=8192, started=1)
        self.assertEqual((ctx["running"], ctx["value"]), (8192, 65536))

    def test_an_automatic_start_does_not_ask_for_a_restart(self):
        for free in (4000, 0, 4000):                         # other programs come and go
            ctx = self.status("qwen4-35b-a3b", ctx=65536, free=free)
            self.assertEqual(ctx["value"], ctx["running"])

    def test_off_with_a_small_measured_budget_stays_inside_it(self):
        self.remember(8192)
        ctx = self.status()
        self.assertEqual((ctx["value"], ctx["limit"]), (8192, 8192))


    def test_an_unmetered_card_is_not_measured_and_its_saved_budget_is_ignored(self):
        cards = [dict(g, metered=False) for g in DESKTOP]
        self.remember(8192)                                   # what the old code saved
        ctx = self.status("qwen4-35b-a3b", ctx=8192, gpus=cards)
        self.assertEqual((ctx["running"], ctx["measured"], ctx["estimate"]), (8192, None, True))
        self.assertEqual(ctx["value"], 8192)                  # the running size
        self.assertGreaterEqual(ctx["limit"], 8192)
        self.assertEqual(llmctl.read_state()["ctxBytes"][self.KEY], hw.kv_bytes(self.ENTRY, 8192))   # not rewritten
        self.assertEqual(self.status(gpus=cards)["value"], 65536)                                    # server off

    def test_only_a_later_change_counts_against_a_running_server(self):
        later = 4_000_000_000                                 # a server started after any file here
        hw.set_ctx(None)
        self.assertEqual(self.status("qwen4-35b-a3b", ctx=8192, started=later)["value"], 8192)
        self.assertEqual(self.status("qwen4-35b-a3b", ctx=8192, started=1)["value"], 65536)

    def test_hand_passed_context_wins_over_the_tools(self):
        self.assertEqual(llmctl.ctx_from_args(["llama-server", "-c", "65536", "--jinja", "-c", "8192"]), 8192)
        self.assertEqual(llmctl.ctx_from_args(["llama-server", "-c", "65536", "--ctx-size", "4096"]), 4096)
        self.assertIsNone(llmctl.ctx_from_args(["llama-server", "-c"]))


class ModelSwitch(unittest.TestCase):
    def test_refused_while_llm_model_picks_the_model(self):
        with mock.patch.object(hw, "downloaded", return_value=True), \
             mock.patch.object(hw, "setting", side_effect=lambda k, d=None: "qwen3-8b" if k == "LLM_MODEL" else d), \
             mock.patch.object(hw, "set_model") as saved, \
             mock.patch("sys.stderr") as err:
            self.assertEqual(llmctl.set_model("qwen3-4b"), 1)       # non-zero: the card drops the pick
        saved.assert_not_called()
        self.assertIn("LLM_MODEL=qwen3-8b", "".join(c.args[0] for c in err.write.call_args_list))


class CtxCommand(unittest.TestCase):
    def saved(self, value):
        with mock.patch.object(hw, "setting", return_value=None), \
             mock.patch.object(hw, "gpus", return_value=DESKTOP), \
             mock.patch.object(hw, "ram_bytes", return_value=31 * hw.GIB), \
             mock.patch.object(hw, "set_ctx") as save, \
             mock.patch.object(llmctl, "sync_pi_unless_running"):
            self.assertEqual(llmctl.set_ctx(value), 0)
        return save.call_args.args[0]

    def test_a_value_between_steps_rounds_down_to_a_step(self):
        self.assertEqual(self.saved("5000"), 4096)
        self.assertEqual(self.saved("30000"), 24576)
        self.assertEqual(self.saved("65536"), 65536)


    def test_only_a_usable_llm_ctx_refuses_the_pick(self):
        with mock.patch.object(hw, "setting", side_effect=lambda k, d=None: "32k" if k == "LLM_CTX" else d), \
             mock.patch.object(hw, "gpus", return_value=DESKTOP), \
             mock.patch.object(hw, "ram_bytes", return_value=31 * hw.GIB), \
             mock.patch.object(hw, "set_ctx") as save, \
             mock.patch.object(llmctl, "sync_pi_unless_running"):
            self.assertEqual(llmctl.set_ctx("32768"), 0)
        save.assert_called_once_with(32768)
        with mock.patch.object(hw, "setting", return_value="32768"), \
             mock.patch.object(hw, "set_ctx") as save, mock.patch("sys.stderr"):
            self.assertEqual(llmctl.set_ctx("8192"), 1)
        save.assert_not_called()


class PiWhileRunning(unittest.TestCase):
    def switch(self, pid, *argv):
        with mock.patch.object(llmctl, "find_server", return_value=(pid, [])), \
             mock.patch.object(llmctl, "sync_pi") as sync, \
             mock.patch.object(llmctl, "with_state"), \
             mock.patch.object(hw, "gpus", return_value=DESKTOP), \
             mock.patch.object(hw, "downloaded", return_value=True), \
             mock.patch.object(hw, "setting", return_value=None), \
             mock.patch.object(hw, "set_model"):
            self.assertEqual(llmctl.main(["llmctl.py", *argv]), 0)
        return sync

    def test_a_running_server_keeps_pi_on_what_it_serves(self):
        self.switch(42, "model", "qwen3-8b").assert_not_called()
        self.switch(42, "mode", "gpu1").assert_not_called()

    def test_with_the_server_off_pi_follows_the_choice(self):
        self.switch(None, "model", "qwen3-8b").assert_called_once()
        self.switch(None, "mode", "gpu1").assert_called_once()


class Run(unittest.TestCase):
    def main(self, *args):
        with mock.patch.object(hw, "gpus", return_value=DESKTOP[:1]), \
             mock.patch.object(llmctl, "run") as run, \
             mock.patch("sys.stderr") as err:
            code = llmctl.main(["llmctl.py", "run", *args])
        return code, run, "".join(c.args[0] for c in err.write.call_args_list)

    def test_old_keybind_word_is_a_mode_not_a_server_flag(self):
        code, run, _ = self.main("amd", "--verbose")
        self.assertEqual(code, 0)
        run.assert_called_once_with("gpu0", ["--verbose"])

    def test_unknown_mode_is_refused(self):
        code, run, err = self.main("gpu1")
        self.assertEqual(code, 2)
        run.assert_not_called()
        self.assertIn("available: gpu0, cpu", err)


class Plan(unittest.TestCase):
    def lines(self, *args):
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out, mock.patch("sys.stderr"), \
             mock.patch.object(hw, "gpus", return_value=[]):
            return llmctl.plan(*args), out.getvalue().splitlines()

    def test_optional_files_are_listed_only_when_asked_for(self):
        _, out = self.lines("muse-glimmer-1.5-30b")
        self.assertEqual([x.split()[1] for x in out if x.startswith("file ")], ["Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf"])
        _, out = self.lines("muse-glimmer-1.5-30b", ["draft"])
        self.assertEqual(len([x for x in out if x.startswith("file ")]), 2)
        self.assertEqual(self.lines("qwen3-4b", ["draft"])[0], 2)

    def test_every_file_line_has_a_hash_or_a_dash(self):
        self.assertTrue(self.lines("qwen3-4b")[1][3].endswith(" -"))


if __name__ == "__main__":
    unittest.main()
