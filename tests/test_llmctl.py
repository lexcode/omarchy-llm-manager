"""Run with: python3 -m unittest discover -s tests
Pi's models.json handling, against a temporary directory."""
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

    def test_context_comes_from_the_server_only_if_it_runs_this_model(self):
        q4b, q30 = hw.find_model("qwen3-4b"), hw.find_model("qwen3-30b-a3b-q3")
        running = (123, ["llama-server", "-m", "/x/" + os.path.basename(q30["files"][0]["path"])])
        with mock.patch.object(llmctl, "find_server", return_value=running), \
             mock.patch.object(llmctl, "server_ctx", return_value=99999), \
             mock.patch.object(llmctl, "with_state", return_value="cpu"), \
             mock.patch.object(hw, "build_command", return_value=([], {"ctx": 32768})):
            self.assertEqual(llmctl.pi_ctx(q30), 99999)     # the running model: what the server says
            self.assertEqual(llmctl.pi_ctx(q4b), 32768)     # just switched: what its next start will use


if __name__ == "__main__":
    unittest.main()
