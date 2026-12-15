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
        self.assertEqual(s, {"unused_days": 30, "large_gb": 1.0})
        self.assertEqual(server.act("/api/settings", {"unused_days": -5})["unused_days"], 30)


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
