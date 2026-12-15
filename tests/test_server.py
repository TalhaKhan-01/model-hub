"""Self-checks: python3 -I -m unittest discover -s tests   (uses temporary folders only)"""
import json
import os
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="model-hub-test-")
ROOT = os.path.join(TMP, "models")
os.makedirs(os.path.join(ROOT, "myproject", "weights"))
os.makedirs(os.path.join(ROOT, "secret"))
os.environ.update(MH_DATA=os.path.join(TMP, "data"), XDG_DATA_HOME=os.path.join(TMP, "share"),
                  MH_SCAN_ROOTS=ROOT, MH_EXCLUDE=os.path.join(ROOT, "secret"), MH_HF_HUB=os.path.join(TMP, "hf"),
                  MH_OLLAMA_URL="http://127.0.0.1:9")  # nothing listens there
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402

server.init_db()


class Usage(unittest.TestCase):
    def test_native_stream(self):
        tail = b'{"response":"a","done":false}\n{"done":true,"prompt_eval_count":12,"eval_count":40,"eval_duration":2000000000}\n'
        self.assertEqual(server.parse_usage(tail, True), (12, 40, 2000000000))

    def test_openai_plain(self):
        body = json.dumps({"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 7}}).encode()
        self.assertEqual(server.parse_usage(body, False)[:2], (5, 7))

    def test_openai_stream_counts_chunks(self):
        tail = b'data: {"choices":[{"delta":{"content":"a"}}]}\n\ndata: {"choices":[{"delta":{"content":"b"}}]}\n\ndata: [DONE]\n'
        self.assertEqual(server.parse_usage(tail, True)[1], 2)

    def test_garbage_is_harmless(self):
        self.assertEqual(server.parse_usage(b'[1,2]\nnot json\n"x"', True)[:2], (0, 0))

    def test_caller_header_is_sanitised(self):
        self.assertEqual(server.caller_of(1, "app<script>"), "appscript")


class Guards(unittest.TestCase):
    def test_host_header(self):
        P = server.PORT
        for ok in (f"127.0.0.1:{P}", f"localhost:{P}", f"[::1]:{P}", "127.0.0.1"):
            self.assertTrue(server.host_ok(ok, P), ok)
        for bad in (f"evil.example:{P}", "evil.example", f"127.0.0.1:{P + 1}", "", "192.168.1.5:" + str(P), "a:b:c"):
            self.assertFalse(server.host_ok(bad, P), bad)

    def test_origin(self):
        P = server.PORT
        self.assertTrue(server.origin_ok(None, P))
        self.assertTrue(server.origin_ok(f"http://127.0.0.1:{P}", P))
        self.assertFalse(server.origin_ok("http://evil.example", P))
        self.assertFalse(server.origin_ok(f"http://127.0.0.1:{P + 1}", P))

    def test_model_names(self):
        for ok in ("qwen2.5-coder:7b", "library/llama3:8b", "hf.co/org/model:Q4_K_M"):
            self.assertEqual(server.check_model(ok), ok)
        for bad in ("--all", "-rf", "a b", "a;rm", "", None, 5, "x" * 300):
            with self.assertRaises(ValueError):
                server.check_model(bad)

    def test_act_rejects_bad_input(self):
        for path, body in (("/api/ollama/pull", {"model": "--help"}), ("/api/ollama/load", {"model": "x", "keep_alive": "1y"}),
                           ("/api/runtime", {"name": "ollama", "action": "start"}), ("/api/files/trash", {})):
            with self.assertRaises(ValueError):
                server.act(path, body)
        with self.assertRaises(LookupError):
            server.act("/api/nope", {})

    def test_settings_types_and_bounds(self):
        s = server.act("/api/settings", {"unused_days": 30, "large_gb": "9", "evil": 1, "unused_days_x": 2})
        self.assertEqual((s["unused_days"], s["large_gb"]), (30, 1.0))
        self.assertNotIn("evil", s)
        self.assertEqual(server.act("/api/settings", {"unused_days": -5})["unused_days"], 30)


class Guard(unittest.TestCase):
    def setUp(self):
        self.real_unload = server.unload_all
        server.unload_all = lambda: ["ollama:fake"]
        server.guard.update(active=False, since=None, reason="", unloaded=[], pid=None)

    def tearDown(self):
        server.unload_all = self.real_unload
        server.act("/api/settings", {"guard_enabled": False})

    def test_off_by_default_and_when_off(self):
        self.assertFalse(server.DEFAULT_SETTINGS["guard_enabled"])
        server.act("/api/settings", {"guard_enabled": False})
        server.guard_check([{"pid": 2, "name": "/opt/blender/blender", "mib": 3000, "runtime": False}])
        self.assertFalse(server.guard["active"])

    def test_on_triggers_holds_and_clears(self):
        server.act("/api/settings", {"guard_enabled": True})
        runtime = {"pid": 1, "name": "/x/ollama/llama-server", "mib": 3000, "runtime": True}
        server.guard_check([runtime])
        self.assertFalse(server.guard["active"])  # the model runtime itself never triggers it
        server.guard_check([runtime, {"pid": 2, "name": "/opt/blender/blender", "mib": 300, "runtime": False}])
        self.assertTrue(server.guard["active"])
        self.assertEqual(server.guard["unloaded"], ["ollama:fake"])
        server.guard_check([])
        self.assertFalse(server.guard["active"])
        small = {"pid": 4, "name": "python3", "mib": 600, "runtime": False}
        server.guard_check([small], {"vram_free": 2000})
        self.assertFalse(server.guard["active"])  # plenty free: no pressure
        server.guard_check([small], {"vram_free": 200})
        self.assertTrue(server.guard["active"])  # squeezed by a loaded model
        server.guard_check([small], {"vram_free": 3000})
        self.assertTrue(server.guard["active"])  # held while that job runs
        server.guard_check([], {"vram_free": 3800})
        self.assertFalse(server.guard["active"])

    def test_bad_guard_settings_refused(self):
        s = server.act("/api/settings", {"guard_enabled": "yes", "guard_names": ["ok", "bad;name"], "guard_other_mib": True})
        self.assertFalse(s["guard_enabled"])
        self.assertEqual(s["guard_names"], ["blender"])
        self.assertEqual(s["guard_other_mib"], 1024)


class Tour(unittest.TestCase):
    def test_steps_are_valid(self):
        self.assertTrue(server.tour.check())
        self.assertGreaterEqual(len(server.tour.steps()), 5)

    def test_seen_round_trip(self):
        d = tempfile.mkdtemp(dir=TMP)
        self.assertFalse(server.tour.state(d)["seen"])
        server.tour.mark_seen(d)
        self.assertTrue(server.tour.is_seen(d))
        server.tour.mark_seen(d, False)
        self.assertFalse(server.tour.is_seen(d))

    def test_api(self):
        self.assertTrue(server.act("/api/tour", {"seen": True})["seen"])
        self.assertFalse(server.act("/api/tour", {"seen": "true"})["seen"])  # only a real true counts

    def test_page_has_every_target(self):
        with open(os.path.join(os.path.dirname(server.__file__), "static", "index.html")) as f:
            html = f.read()
        for s in server.tour.steps():
            if s["target"]:
                self.assertIn('id="%s"' % s["target"][1:], html, s["target"])


class Inventory(unittest.TestCase):
    def test_scan_finds_files_and_skips_excluded(self):
        with open(os.path.join(ROOT, "myproject", "weights", "kokoro-v1.0.onnx"), "wb") as f:
            f.truncate(server.MIN_FILE + 1)
        with open(os.path.join(ROOT, "secret", "private.gguf"), "wb") as f:
            f.truncate(server.MIN_FILE + 1)
        server.scan_inventory()
        items = server.inventory()["items"]
        names = {i["name"]: i for i in items}
        self.assertIn("kokoro-v1.0.onnx", names)
        self.assertEqual(names["kokoro-v1.0.onnx"]["kind"], "text-to-speech")
        self.assertEqual(names["kokoro-v1.0.onnx"]["project"], "myproject")
        self.assertNotIn("private.gguf", names)

    def test_kind(self):
        self.assertEqual(server.kind_of("Systran/faster-whisper-small"), "speech-to-text")
        self.assertEqual(server.kind_of("x/model.gguf"), "LLM")


class Trash(unittest.TestCase):
    def test_trash_follows_freedesktop_spec(self):
        p = os.path.join(ROOT, "myproject", "weights", "old.onnx")
        with open(p, "wb") as f:
            f.write(b"x")
        moved = server.trash(p)
        self.assertFalse(os.path.exists(p))
        self.assertTrue(os.path.exists(moved[0]))
        info = os.path.join(os.environ["XDG_DATA_HOME"], "Trash", "info", os.path.basename(moved[0]) + ".trashinfo")
        with open(info) as f:
            text = f.read()
        self.assertIn("[Trash Info]", text)
        self.assertIn("Path=" + p.replace(" ", "%20"), text)
        self.assertIn("DeletionDate=", text)

    def test_same_name_gets_a_number(self):
        for _ in range(2):
            p = os.path.join(ROOT, "myproject", "weights", "dup.onnx")
            with open(p, "wb") as f:
                f.write(b"x")
            last = server.trash(p)[0]
        self.assertTrue(last.endswith("dup.2.onnx"))

    def test_refuses_outside_and_excluded(self):
        outside = os.path.join(TMP, "elsewhere.onnx")
        open(outside, "w").close()
        for bad in (outside, os.path.join(ROOT, "secret"), os.path.join(ROOT, "myproject", "weights", "..", "..", "..", "elsewhere.onnx"),
                    os.path.expanduser("~/.bashrc"), ROOT, "/etc/passwd"):
            with self.assertRaises(ValueError, msg=bad):
                server.trash(bad)
        self.assertTrue(os.path.exists(outside))


if __name__ == "__main__":
    unittest.main()
