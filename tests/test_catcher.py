import importlib.util, json, os, sys, tempfile, types, unittest
from pathlib import Path

# Stub the oci SDK: config validation and error classification need no cloud.
sys.modules.setdefault("oci", types.ModuleType("oci"))

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("catcher", ROOT / "catcher.py")
# catcher.py runs its loop at import; load only the pure helpers by
# executing the definitions above the sentinel check.
src = (ROOT / "catcher.py").read_text()
helpers = src.split("\nC = load_config()")[0]
ns = {'__file__': str(ROOT / 'catcher.py')}
exec(compile(helpers, "catcher.py", "exec"), ns)

class ClassifyTest(unittest.TestCase):
    def test_capacity(self):
        self.assertEqual(ns["classify_error"](500, "InternalError", "Out of host capacity"), "capacity")
        self.assertEqual(ns["classify_error"](503, "", ""), "capacity")
    def test_rate_limit(self):
        self.assertEqual(ns["classify_error"](429, "TooManyRequests", ""), "rate-limit")
    def test_fatal(self):
        self.assertEqual(ns["classify_error"](400, "InvalidParameter", "bad image"), "fatal")
        self.assertEqual(ns["classify_error"](404, "NotAuthorizedOrNotFound", ""), "fatal")

class ShapeSizeTest(unittest.TestCase):
    def test_flex_shape_sends_size(self):
        self.assertEqual(ns["shape_size"]({"ocpus": 2, "memory_gbs": 12}), (2.0, 12.0))
        self.assertEqual(ns["shape_size"]({"ocpus": 4}), (4.0, 12.0))
        self.assertEqual(ns["shape_size"]({"memory_gbs": 24}), (2.0, 24.0))
    def test_fixed_shape_sends_no_size(self):
        self.assertIsNone(ns["shape_size"]({"shape": "VM.Standard.E2.1.Micro"}))
        self.assertIsNone(ns["shape_size"]({}))

class ConfigTest(unittest.TestCase):
    def test_missing_keys_reported(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"; p.write_text(json.dumps({"shape": "x"}))
            with self.assertRaises(SystemExit) as ctx:
                ns["load_config"](str(p))
            self.assertIn("instance_name", str(ctx.exception))


class DiscoverPickTest(unittest.TestCase):
    def _load(self):
        src = (ROOT / "discover.py").read_text()
        helpers = src.split("def main(")[0]
        ns = {"__file__": str(ROOT / "discover.py")}
        exec(compile(helpers, "discover.py", "exec"), ns)
        return ns

    def test_pick_subnet_skips_private(self):
        ns = self._load()
        priv = types.SimpleNamespace(prohibit_public_ip_on_vnic=True)
        pub = types.SimpleNamespace(prohibit_public_ip_on_vnic=False)
        self.assertIs(ns["pick_subnet"]([priv, pub]), pub)
        self.assertIsNone(ns["pick_subnet"]([priv]))

    def test_size_fields_fixed_shape_omitted(self):
        ns = self._load()
        self.assertEqual(ns["size_fields"]("VM.Standard.E2.1.Micro", 2, 12), {})
        self.assertEqual(ns["size_fields"]("VM.Standard.A1.Flex", 2, 12),
                         {"ocpus": 2, "memory_gbs": 12})

    def test_pick_image_newest(self):
        ns = self._load()
        old = types.SimpleNamespace(time_created="2026-01-01")
        new = types.SimpleNamespace(time_created="2026-06-01")
        self.assertIs(ns["pick_image"]([old, new]), new)
        self.assertIsNone(ns["pick_image"]([]))

class DiscoverLookupTest(unittest.TestCase):
    def _load(self):
        src = (ROOT / "discover.py").read_text()
        helpers = src.split("def main(")[0]
        ns = {"__file__": str(ROOT / "discover.py")}
        exec(compile(helpers, "discover.py", "exec"), ns)
        return ns

    def test_find_oci_config_prefers_local(self):
        ns = self._load()
        with tempfile.TemporaryDirectory() as d:
            local = Path(d) / "oci_config"; local.write_text("x")
            cwd = os.getcwd(); os.chdir(d)
            try:
                self.assertEqual(ns["find_oci_config"](), "oci_config")
                self.assertEqual(ns["find_oci_config"]("/explicit"), "/explicit")
            finally:
                os.chdir(cwd)

    def test_fix_key_file_rewrites_dead_path(self):
        ns = self._load()
        with tempfile.TemporaryDirectory() as d:
            pem = Path(d) / "key.pem"; pem.write_text("x")
            cfg = Path(d) / "oci_config"
            cfg.write_text("[DEFAULT]\nkey_file=/nonexistent/key.pem\n")
            self.assertEqual(ns["fix_key_file"](str(cfg)), str(pem))
            self.assertIn(str(pem), cfg.read_text())
            self.assertIsNone(ns["fix_key_file"](str(cfg)))

class ExistingCheckFrequencyTest(unittest.TestCase):
    def test_first_and_every_twenty(self):
        check = ns["should_check_existing"]
        self.assertTrue(check(1, False))
        for attempt in range(2, 21):
            self.assertFalse(check(attempt, False), attempt)
        self.assertTrue(check(21, False))
        self.assertFalse(check(22, False))
        self.assertTrue(check(41, False))
    def test_ambiguous_always_checks(self):
        check = ns["should_check_existing"]
        for attempt in (2, 3, 20, 100):
            self.assertTrue(check(attempt, True), attempt)

class JitterTest(unittest.TestCase):
    def test_jitter_range(self):
        self.assertEqual(ns["jittered"](180, lambda a, b: a), 126)
        self.assertEqual(ns["jittered"](180, lambda a, b: b), 234)
        self.assertEqual(ns["jittered"](180, lambda a, b: (a + b) / 2), 180)
    def test_startup_jitter_toggle(self):
        enabled = ns["startup_jitter_enabled"]
        self.assertTrue(enabled({}, {}))
        self.assertFalse(enabled({"startup_jitter": False}, {}))
        self.assertFalse(enabled({}, {"CATCHER_STARTUP_JITTER": "0"}))
        self.assertTrue(enabled({}, {"CATCHER_STARTUP_JITTER": "1"}))

class RateLimitWaitTest(unittest.TestCase):
    def test_progressive_sequence_and_cap(self):
        wait = ns["rate_limit_wait"]
        mid = lambda a, b: (a + b) / 2  # jitter factor 1.0
        self.assertEqual([wait(180, n, mid) for n in range(1, 7)],
                         [270, 540, 900, 900, 900, 900])
    def test_jitter_applies_before_cap(self):
        wait = ns["rate_limit_wait"]
        self.assertEqual(wait(180, 1, lambda a, b: a), 189)
        self.assertEqual(wait(180, 1, lambda a, b: b), 351)
        self.assertEqual(wait(180, 5, lambda a, b: b), 900)
    def test_streak_reset_is_cheap_again(self):
        # Loop resets the streak on a capacity response; the next 429
        # is streak 1 again, not a continuation of the old sequence.
        wait = ns["rate_limit_wait"]
        mid = lambda a, b: (a + b) / 2
        streak = 0
        waits = []
        for kind in ("rate-limit", "rate-limit", "capacity", "rate-limit"):
            if kind == "capacity":
                streak = 0
            else:
                streak += 1
                waits.append(wait(180, streak, mid))
        self.assertEqual(waits, [270, 540, 270])

if __name__ == "__main__":
    unittest.main()
