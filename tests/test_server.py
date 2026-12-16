"""Self-checks: python3 -I -m unittest discover -s tests   (uses temporary folders only)"""
import json
import os
import sys
import tempfile
import time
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

    def test_backend_numbers_are_sanitised(self):
        tail = b'{"done":true,"prompt_eval_count":"<img src=x onerror=alert(1)>","eval_count":true,"eval_duration":-5}'
        self.assertEqual(server.parse_usage(tail, True), (0, 0, None))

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
        server.unload_all = lambda skip_busy=False: ["ollama:fake"]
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


def model_file(name):
    """A sparse file big enough to be listed, then rescan so the inventory knows it."""
    p = os.path.join(ROOT, "myproject", "weights", name)
    with open(p, "wb") as f:
        f.truncate(server.MIN_FILE + 1)
    server.scan_inventory()
    return p


class Trash(unittest.TestCase):
    def test_trash_follows_freedesktop_spec(self):
        p = model_file("old.onnx")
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
            last = server.trash(model_file("dup.onnx"))[0]
        self.assertTrue(last.endswith("dup.2.onnx"))

    def test_refuses_files_the_inventory_does_not_list(self):
        p = os.path.join(ROOT, "myproject", "notes.txt")
        with open(p, "w") as f:
            f.write("keep me")
        with self.assertRaises(ValueError):
            server.trash(p)
        self.assertTrue(os.path.exists(p))

    def test_hf_symlink_out_of_the_cache_is_not_followed(self):
        victim = os.path.join(TMP, "thesis.pdf")
        with open(victim, "w") as f:
            f.write("precious")
        snap = os.path.join(server.HF_HUB, "models--org--evil", "snapshots", "abc")
        os.makedirs(snap, exist_ok=True)
        os.symlink(victim, os.path.join(snap, "model.safetensors"))
        server.scan_inventory()
        server.trash(os.path.join(server.HF_HUB, "models--org--evil"))
        self.assertTrue(os.path.exists(victim))

    def test_refuses_outside_and_excluded(self):
        outside = os.path.join(TMP, "elsewhere.onnx")
        open(outside, "w").close()
        for bad in (outside, os.path.join(ROOT, "secret"), os.path.join(ROOT, "myproject", "weights", "..", "..", "..", "elsewhere.onnx"),
                    os.path.expanduser("~/.bashrc"), ROOT, "/etc/passwd"):
            with self.assertRaises(ValueError, msg=bad):
                server.trash(bad)
        self.assertTrue(os.path.exists(outside))


class LiveServer(unittest.TestCase):
    """Starts server.py for real on free ports and checks the HTTP-level guards."""

    @classmethod
    def setUpClass(cls):
        import socket
        import subprocess
        import time
        ports = []
        for _ in range(2):
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            ports.append(s.getsockname()[1])
            s.close()
        cls.hub, cls.proxy = ports
        env = dict(os.environ, MH_PORT=str(cls.hub), MH_PROXY_PORT=str(cls.proxy), MH_DATA=tempfile.mkdtemp(dir=TMP))
        cls.p = subprocess.Popen([sys.executable, "-I", os.path.join(os.path.dirname(server.__file__), "server.py")],
                                 env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", cls.hub), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.p.terminate()
        cls.p.wait(5)

    def req(self, port, method="GET", path="/health", headers=None, body=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.putrequest(method, path, skip_host=bool(headers and "Host" in headers))
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        if body is not None:
            c.putheader("Content-Length", str(len(body)))
        c.endheaders(body)
        r = c.getresponse()
        r.read()
        return r.status

    def test_health(self):
        self.assertEqual(self.req(self.hub), 200)

    def test_dashboard_refuses_rebinding_and_cross_site(self):
        self.assertEqual(self.req(self.hub, headers={"Host": f"evil.example:{self.hub}"}), 403)
        self.assertEqual(self.req(self.hub, path="/api/inventory", headers={"Sec-Fetch-Site": "cross-site"}), 403)
        self.assertEqual(self.req(self.hub, path="/api/inventory", headers={"Sec-Fetch-Site": "same-origin"}), 200)

    def test_post_needs_exact_json_and_same_origin(self):
        self.assertEqual(self.req(self.hub, "POST", "/api/tour", {"Content-Type": "text/plain;application/json"}, b"{}"), 415)
        self.assertEqual(self.req(self.hub, "POST", "/api/tour", {"Content-Type": "application/json", "Origin": "http://evil.example"}, b"{}"), 403)
        self.assertEqual(self.req(self.hub, "POST", "/api/tour", {"Content-Type": "application/json"}, b'{"seen": true}'), 200)

    def test_proxy_guards(self):
        self.assertEqual(self.req(self.proxy, path="/api/tags", headers={"Host": f"evil.example:{self.proxy}"}), 403)
        self.assertEqual(self.req(self.proxy, path="/api/tags", headers={"Origin": "http://evil.example"}), 403)
        self.assertEqual(self.req(self.proxy, "POST", "/api/generate", {"Transfer-Encoding": "chunked"}), 411)

    def test_bad_lms_app_dir_refused_at_start(self):
        import subprocess
        for bad in ("/", "", "relative/dir"):
            env = dict(os.environ, MH_LMS_APP_DIR=bad, MH_PORT="0")
            r = subprocess.run([sys.executable, "-I", os.path.join(os.path.dirname(server.__file__), "server.py")],
                               env=env, capture_output=True, text=True, timeout=10)
            if bad == "":
                continue  # empty means "use the default"
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertIn("MH_LMS_APP_DIR", r.stderr)


if __name__ == "__main__":
    unittest.main()


QWEN = {"general.architecture": "qwen2", "qwen2.block_count": 28, "qwen2.attention.head_count": 28,
        "qwen2.attention.head_count_kv": 4, "qwen2.embedding_length": 3584, "qwen2.context_length": 32768}


class Configure(unittest.TestCase):
    def setUp(self):
        self.real = server.ollama
        self.calls = []

        def fake(path, body=None, method=None, timeout=10):
            self.calls.append((path, body))
            if path == "/api/tags":
                return {"models": [{"name": "qwen2.5-coder:7b", "size": 4683087332}]}
            if path == "/api/show":
                return {"model_info": QWEN, "details": {"quantization_level": "Q4_K_M"}}
            return {}
        server.ollama = fake

    def tearDown(self):
        server.ollama = self.real

    def test_kv_cache_matches_the_formula(self):
        # 2 x 28 layers x 4 kv heads x 128 head dim x 8192 ctx x 2 bytes
        self.assertEqual(server.configure.kv_cache_bytes(QWEN, 8192), 469762048)
        self.assertEqual(server.configure.kv_cache_bytes(QWEN, 8192, "q8_0"), 234881024)
        self.assertIsNone(server.configure.kv_cache_bytes({}, 8192))

    def test_estimate_verdicts(self):
        e = server.configure.estimate(4 * 10**9, QWEN, 2048, free_bytes=6 * 10**9)
        self.assertEqual(e["verdict"], "fits")
        self.assertEqual(server.configure.estimate(4 * 10**9, QWEN, 32768, free_bytes=6 * 10**9)["verdict"], "spills")

    def test_parameters_are_whitelisted_and_ranged(self):
        c = server.configure.check_params
        self.assertEqual(c({"temperature": 0.2, "num_ctx": 8192, "seed": None, "stop": ["</s>"]}),
                         {"temperature": 0.2, "num_ctx": 8192, "stop": ["</s>"]})
        for bad in ({"temperature": 3}, {"num_ctx": 1.5}, {"evil": 1}, {"top_k": True}, {"stop": ["x" * 65]}, {"seed": "1"}):
            with self.assertRaises(ValueError):
                c(bad)

    def test_modelfile_text(self):
        mf = server.configure.modelfile("qwen2.5-coder:7b", {"temperature": 0.2, "stop": ["<|im_end|>"]}, "Be brief.")
        self.assertEqual(mf, 'FROM qwen2.5-coder:7b\nPARAMETER temperature 0.2\nPARAMETER stop "<|im_end|>"\n'
                             'SYSTEM """Be brief."""\n')
        with self.assertRaises(ValueError):
            server.configure.check_text("system", 'a """ b', 100)

    def test_create_sends_validated_request_and_refuses_base_name(self):
        r = server.act("/api/configure/create", {"base": "qwen2.5-coder:7b", "name": "coder-strict",
                                                 "parameters": {"temperature": 0.2}, "system": "Be brief."})
        self.assertEqual(r, {"created": "coder-strict"})
        self.assertIn(("/api/create", {"model": "coder-strict", "from": "qwen2.5-coder:7b", "stream": False,
                                       "parameters": {"temperature": 0.2}, "system": "Be brief."}), self.calls)
        for name in ("qwen2.5-coder:7b", "-rm", "a b"):
            with self.assertRaises(ValueError):
                server.act("/api/configure/create", {"base": "qwen2.5-coder:7b", "name": name})
        with self.assertRaises(ValueError):  # base must be installed
            server.act("/api/configure/preview", {"base": "not-here:1b"})


class Budget(unittest.TestCase):
    def test_budget_excludes_other_gpu_work_but_not_models(self):
        g = {"vram_total": 6144}
        procs = [{"mib": 3000, "runtime": True}, {"mib": 1024, "runtime": False}]
        self.assertEqual(server.model_budget(g, procs), 5120 * 2**20)
        self.assertIsNone(server.model_budget(None, []))


class Auto(unittest.TestCase):
    GB = 10**9

    def setUp(self):
        self.saved = (server.ollama, server.gpu, server.lms_ps)
        self.unloaded, self.ps = [], []

        def fake(path, body=None, method=None, timeout=10):
            if path == "/api/ps":
                return {"models": [m for m in self.ps if m["name"] not in self.unloaded]}
            if path == "/api/generate" and body.get("keep_alive") == 0:
                self.unloaded.append(body["model"])
            return {}
        server.ollama = fake
        server.gpu = lambda: ({"vram_total": 6 * 1024}, [])  # 6 GiB, nothing else on the GPU
        server.lms_ps = lambda: []
        server.auto.update(last_used={}, inflight={}, seen={}, measured={"b:latest": 4 * self.GB}, spill_warned=set(), expires={})
        server.act("/api/settings", {"auto_enabled": True, "auto_ttl_min": 10, "auto_reserve_mib": 512, "auto_pins": []})

    def tearDown(self):
        server.ollama, server.gpu, server.lms_ps = self.saved
        server.act("/api/settings", {"auto_enabled": False, "auto_pins": []})

    def loaded(self, *names):
        self.ps = [{"name": n, "size": 4 * self.GB, "size_vram": 4 * self.GB, "expires_at": "2026-12-15T12:00:00Z"} for n in names]

    def test_direct_ollama_use_keeps_model_loaded(self):
        # an app calling Ollama on 11434 never passes the proxy; Ollama's expires_at moving forward still counts as use
        self.loaded("a:latest")
        server.auto_tick()
        server.auto["seen"]["a:latest"] = time.time() - 11 * 60
        self.ps[0]["expires_at"] = "2026-12-15T12:05:00Z"
        server.auto_tick()
        self.assertEqual(self.unloaded, [])
        server.auto["last_used"]["a:latest"] = time.time() - 11 * 60  # then really idle: unloads
        server.auto_tick()
        self.assertEqual(self.unloaded, ["a:latest"])

    def test_off_does_nothing(self):
        server.act("/api/settings", {"auto_enabled": False})
        self.loaded("a:latest")
        server.make_room("b")
        self.assertEqual(self.unloaded, [])

    def test_evicts_least_recently_used_idle_model_to_fit(self):
        self.loaded("a:latest", "c:latest")
        server.auto["last_used"].update({"a:latest": 100.0, "c:latest": 200.0})
        server.make_room("b")  # 8 GB loaded on a 6 GiB budget: a (older) goes first; then 4 + 4 still > budget, so c too
        self.assertEqual(self.unloaded, ["a:latest", "c:latest"])

    def test_busy_and_pinned_models_stay(self):
        self.loaded("a:latest", "c:latest")
        server.track("a", 1)
        server.act("/api/settings", {"auto_pins": ["c"]})
        server.make_room("b")
        self.assertEqual(self.unloaded, [])
        server.track("a", -1)
        self.assertEqual(server.auto["inflight"]["a:latest"], 0)

    def test_already_loaded_needs_nothing(self):
        self.loaded("b:latest", "a:latest")
        server.make_room("b")
        self.assertEqual(self.unloaded, [])

    def test_idle_ttl_unloads_but_not_pinned_or_forever(self):
        self.loaded("old:latest", "pin:latest", "keep:latest")
        self.ps[2]["expires_at"] = "2318-01-01T00:00:00Z"
        server.act("/api/settings", {"auto_pins": ["pin"]})
        server.auto["seen"].update({n: 0.0 for n in ("old:latest", "pin:latest", "keep:latest")})
        server.auto_tick()
        self.assertEqual(self.unloaded, ["old:latest"])

    def test_spill_is_reported_once(self):
        self.ps = [{"name": "big:latest", "size": 8 * self.GB, "size_vram": 4 * self.GB, "expires_at": ""}]
        server.auto_tick()
        server.auto_tick()
        spills = [r for r in server.rows("SELECT * FROM events WHERE kind='auto'") if "big:latest runs 50 %" in r["detail"]]
        self.assertEqual(len(spills), 1)
        self.assertEqual(server.auto["measured"]["big:latest"], 8 * self.GB)

    def test_pins_setting_is_validated(self):
        self.assertTrue(server.valid_setting("auto_pins", ["qwen2.5-coder:7b", "hf.co/x/y:Q4_K_M"]))
        self.assertFalse(server.valid_setting("auto_pins", ["-rm"]))


class AutoGuard(unittest.TestCase):
    def setUp(self):
        self.saved = (server.ollama, server.lms_ps, server.act)
        self.unloaded, self.reloads = [], []

        def fake(path, body=None, method=None, timeout=10):
            if path == "/api/ps":
                return {"models": [{"name": "busy:latest"}, {"name": "idle:latest"}]}
            if path == "/api/generate" and body.get("keep_alive") == 0:
                self.unloaded.append(body["model"])
            return {}
        server.ollama, server.lms_ps = fake, lambda: []
        server.auto["inflight"] = {"busy:latest": 1}
        server.guard.update(active=False, since=None, reason="", unloaded=[], pid=None, cleared=0)
        self.saved_settings = server.settings
        server.settings = lambda: dict(server.DEFAULT_SETTINGS, auto_enabled=True)

    def tearDown(self):
        server.ollama, server.lms_ps, server.act = self.saved
        server.settings = self.saved_settings
        server.auto["inflight"] = {}

    def test_guard_in_auto_mode_leaves_a_busy_model_alone(self):
        self.assertEqual(server.unload_all(skip_busy=True), ["ollama:idle:latest"])
        self.assertEqual(self.unloaded, ["idle:latest"])

    def test_restore_waits_until_the_gpu_stayed_clear(self):
        job = [{"pid": 9, "name": "/opt/blender/blender", "mib": 3000, "runtime": False}]
        server.act = lambda path, b: self.reloads.append(path)
        server.guard_check(job)
        self.assertTrue(server.guard["active"])
        server.guard_check([])            # job ended: cleared, but not restored yet
        server.guard_check([])
        self.assertEqual(self.reloads, [])
        server.guard["cleared"] -= server.RESTORE_AFTER
        server.guard_check([])
        import time as t
        t.sleep(0.1)                      # the reload runs in a thread
        self.assertEqual(self.reloads, ["/api/guard/reload"])
        server.guard_check([])
        t.sleep(0.1)
        self.assertEqual(self.reloads, ["/api/guard/reload"])  # only once


class Home(unittest.TestCase):
    def test_inventory_names_the_home_folder_for_display(self):
        self.assertEqual(server.inventory()["home"], os.path.expanduser("~"))


def tiny_gguf(path):
    """A minimal GGUF v3 header: a few scalars, one string and one string array (like a tokenizer vocab)."""
    import struct
    s = lambda t: struct.pack("<Q", len(t)) + t.encode()  # noqa: E731
    kv = [("general.architecture", 8, s("qwen2")), ("qwen2.block_count", 4, struct.pack("<I", 28)),
          ("qwen2.attention.head_count", 4, struct.pack("<I", 28)), ("qwen2.attention.head_count_kv", 4, struct.pack("<I", 4)),
          ("qwen2.embedding_length", 4, struct.pack("<I", 3584)), ("qwen2.context_length", 4, struct.pack("<I", 32768)),
          ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 2) + s("a") + s("bc")),
          ("tokenizer.ggml.scores", 9, struct.pack("<IQ", 6, 2) + struct.pack("<ff", 0.5, 0.25))]
    with open(path, "wb") as f:
        f.write(b"GGUF" + struct.pack("<IQQ", 3, 0, len(kv)))
        for k, t, v in kv:
            f.write(s(k) + struct.pack("<I", t) + v)
        f.write(b"\0" * 64)


class GGUFBase(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(TMP, "models", "tiny-q4.gguf")
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tiny_gguf(self.path)
        self.real = server.ollama, server.inventory, server.ollama_import
        self.calls = []
        server.ollama = lambda path, body=None, method=None, timeout=10: self.calls.append((path, body)) or {}
        server.inventory = lambda: {"items": [
            {"source": "LM Studio", "name": "tiny-q4.gguf", "kind": "LLM", "size": 10, "path": self.path},
            {"source": "File", "name": "mmproj-x.gguf", "kind": "LLM", "size": 5, "path": "/m/mmproj-x.gguf"},
            {"source": "Hugging Face", "name": "Systran/faster-whisper", "kind": "speech-to-text", "size": 9, "path": "/hf/w"},
            {"source": "File", "name": "voice.onnx", "kind": "text-to-speech", "size": 3, "path": "/m/voice.onnx"},
            {"source": "Ollama", "name": "qwen2.5-coder:7b", "kind": "LLM", "size": 4, "path": "Ollama model store"}]}
        server.ollama_import = lambda p: "sha256:" + "0" * 64

    def tearDown(self):
        server.ollama, server.inventory, server.ollama_import = self.real

    def test_header_gives_the_numbers_the_memory_estimate_needs(self):
        with open(self.path, "rb") as f:
            info = server.configure.gguf_info(f)
        self.assertEqual(server.configure.arch_numbers(info), (28, 4, 128, 32768))
        self.assertNotIn("tokenizer.ggml.tokens", info)
        with self.assertRaises(ValueError), open(__file__, "rb") as f:
            server.configure.gguf_info(f)

    def test_every_model_is_listed_and_only_usable_ones_can_be_picked(self):
        b = {x["label"]: x for x in server.configure_bases()}
        self.assertEqual(len(b), 5)
        self.assertEqual([x["label"] for x in server.configure_bases()][:2], ["qwen2.5-coder:7b", "tiny-q4.gguf"])
        self.assertTrue(b["tiny-q4.gguf"]["ok"])
        self.assertEqual(b["tiny-q4.gguf"]["value"], "file:" + self.path)
        for name in ("mmproj-x.gguf", "Systran/faster-whisper", "voice.onnx"):
            self.assertFalse(b[name]["ok"])
            self.assertTrue(b[name]["why"])

    def test_a_file_base_must_be_an_inventory_gguf(self):
        self.assertEqual(server.resolve_base("file:" + self.path), (self.path, True))
        for bad in ("file:/etc/passwd", "file:/m/voice.onnx", "file:/m/mmproj-x.gguf", "file:" + self.path + "x"):
            with self.assertRaises(ValueError):
                server.resolve_base(bad)

    def test_create_from_gguf_imports_the_file(self):
        server.act("/api/configure/create", {"base": "file:" + self.path, "name": "tiny-chat", "parameters": {"num_ctx": 4096}})
        self.assertIn(("/api/create", {"model": "tiny-chat", "stream": False, "parameters": {"num_ctx": 4096},
                                       "files": {"tiny-q4.gguf": "sha256:" + "0" * 64}}), self.calls)
        pv = server.configure_preview({"base": "file:" + self.path, "parameters": {"num_ctx": 4096}})
        self.assertTrue(pv["modelfile"].startswith("FROM " + self.path))
        self.assertEqual(pv["native_ctx"], 32768)
        p = server.ollama_base("file:" + self.path)
        self.assertTrue(p["file"])
        self.assertEqual(p["native_ctx"], 32768)

    def test_digest_is_the_files_sha256(self):
        import hashlib
        with open(self.path, "rb") as f:
            self.assertEqual(server.gguf_digest(self.path), "sha256:" + hashlib.sha256(f.read()).hexdigest())
