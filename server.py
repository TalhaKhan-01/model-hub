#!/usr/bin/env python3
"""Model Hub: see, manage and track every local AI model on one machine.

Standard library only (Python 3.10+, Linux). Two listeners, both on loopback by default:
  MH_PORT       (8765) dashboard + JSON API
  MH_PROXY_PORT (8766) pass-through proxy in front of Ollama; point apps here to have their calls counted
Sources: the Ollama API, LM Studio (`lms`, called only on a click or when its service already runs), the
Hugging Face cache, model weight files on disk, nvidia-smi and /proc. Data lives in MH_DATA (SQLite).
Every setting is an environment variable; see README.md.
"""
import hashlib
import http.client
import ipaddress
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# `python3 -I` leaves the script's folder off sys.path; add only that folder (never the working directory)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tour  # noqa: E402
import configure  # noqa: E402

VERSION = "1.2.0"
HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
env = os.environ.get


def _paths(value):
    return [os.path.expanduser(p) for p in (value or "").split(os.pathsep) if p.strip()]


HOST = env("MH_HOST", "127.0.0.1")
PORT = int(env("MH_PORT", "8765"))
PROXY_PORT = int(env("MH_PROXY_PORT", "8766"))
OLLAMA = env("MH_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
LMS = os.path.expanduser(env("MH_LMS_BIN", "~/.lmstudio/bin/lms"))
LMS_APP = env("MH_LMS_APP_DIR", "/opt/LM-Studio").rstrip("/")
if not LMS_APP or not os.path.isabs(LMS_APP) or LMS_APP.count("/") < 2:
    raise SystemExit("MH_LMS_APP_DIR must be an absolute folder below / (e.g. /opt/LM-Studio)")
DATA = os.path.expanduser(env("MH_DATA", os.path.join(HERE, "data")))
HF_HUB = os.path.expanduser(env("MH_HF_HUB", env("HF_HUB_CACHE", "~/.cache/huggingface/hub")))
SCAN_ROOTS = _paths(env("MH_SCAN_ROOTS", os.pathsep.join([
    "~/.cache", "~/.local/share", "~/.lmstudio/models", "~/.lmstudio/.internal/bundled-models",
    "~/.config/google-chrome/OptGuideOnDeviceModel"]))) + _paths(env("MH_EXTRA_ROOTS"))
EXCLUDE = tuple(os.path.realpath(p) for p in _paths(env("MH_EXCLUDE")))
# optional commands (run without a shell) that start/stop/restart Ollama, e.g. "systemctl --user restart ollama"
OLLAMA_CMDS = {a: shlex.split(env(f"MH_OLLAMA_{a.upper()}_CMD", "")) for a in ("start", "stop", "restart")}
ALLOWED_HOSTS = {h.strip().lower() for h in env("MH_ALLOWED_HOSTS", "").split(",") if h.strip()}
TRASH_DIR = os.path.join(os.path.expanduser(env("XDG_DATA_HOME", "~/.local/share")), "Trash")
DB_PATH = os.path.join(DATA, "hub.db")
INV_PATH = os.path.join(DATA, "inventory.json")
SETTINGS_PATH = os.path.join(DATA, "settings.json")
MAX_BODY = 1 << 20          # dashboard API requests
MAX_PROXY_BODY = 64 << 20   # proxied model requests (embeddings, images)

DEFAULT_SETTINGS = {
    "unused_days": 60, "large_gb": 1.0,
    "guard_enabled": False,       # GPU guard: off until switched on
    "guard_names": ["blender"],   # a GPU process whose name contains one of these triggers it
    "guard_other_mib": 1024,      # ...or any other non-model GPU process using at least this much
    "guard_free_mib": 512,        # ...or free GPU memory below this while a non-model job (>= 256 MiB) runs
    "auto_enabled": False,        # GPU auto-manager (includes the guard): off until switched on
    "auto_ttl_min": 10,           # unload an Ollama model idle this long (0 = never)
    "auto_reserve_mib": 512,      # GPU memory always left free
    "auto_pins": [],              # models never unloaded to make room or for idleness
}
IGNORE_GPU = ("gnome-remote-desktop", "Xorg", "Xwayland", "gnome-shell", "kwin")


def valid_setting(k, v):
    d = DEFAULT_SETTINGS.get(k)
    if d is None or type(v) is not type(d):
        return False
    if isinstance(v, bool):
        return True
    if k == "auto_pins":
        return len(v) <= 20 and all(isinstance(x, str) and MODEL_NAME.match(x) for x in v)
    if isinstance(v, list):
        return len(v) <= 20 and all(isinstance(x, str) and re.match(r"^[\w.\- ]{1,40}$", x) for x in v)
    return 0 <= v <= 100000
# GPU processes that belong to the model runtimes themselves (marked in the GPU process list)
RUNTIME_MARKERS = ("ollama", ".lmstudio", "LM-Studio", "lm-studio", "llmster", "llama-server", "vllm")
WEIGHT_EXT = {".gguf", ".safetensors", ".onnx", ".pt", ".pth", ".ckpt", ".nemo", ".bin", ".tflite", ".mlmodel"}
SKIP_DIRS = {"node_modules", ".git", "site-packages", "dist-packages", "__pycache__", "huggingface", "ollama",
             "google-chrome", "chromium", "mozilla", "optimization_guide_model_store", "ms-playwright", "pip",
             "Trash", "mesa_shader_cache"}
MIN_FILE = 20 * 1024 * 1024
MIN_BIN = 100 * 1024 * 1024  # .bin is generic: only count big ones
MODEL_NAME = re.compile(r"^[A-Za-z0-9_][\w.\-/:@]{0,199}$")  # never starts with "-": no option injection

KINDS = [  # (keyword in path/name, kind)
    ("kokoro", "text-to-speech"), ("piper", "text-to-speech"), ("tts", "text-to-speech"),
    ("whisper", "speech-to-text"), ("parakeet", "speech-to-text"), ("asr", "speech-to-text"),
    ("embed", "embedding"), ("bge-", "embedding"), ("e5-", "embedding"), ("clip", "vision-text embedding"), ("clap", "audio-text embedding"),
    ("esrgan", "upscaler"), ("realplksr", "upscaler"), ("swinir", "upscaler"), ("bsrgan", "upscaler"),
    ("dat_", "upscaler"), ("hat_", "upscaler"), ("drunet", "restoration"), ("fbcnn", "restoration"),
    ("eres2net", "speaker recognition"), ("3dspeaker", "speaker recognition"),
    ("birefnet", "matting"), ("vitmatte", "matting"), ("sam", "segmentation"), ("yolo", "detection"),
    ("stable-diffusion", "image generation"), ("sdxl", "image generation"), ("flux", "image generation"),
    ("optguide", "on-device LLM (Chrome)"), (".gguf", "LLM"),
]


def kind_of(text):
    t = text.lower()
    return next((k for key, k in KINDS if key in t), "other")


def excluded(path):
    return bool(EXCLUDE) and os.path.realpath(path).startswith(EXCLUDE)


# ---------------------------------------------------------------- storage
_db_lock = threading.Lock()


def db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    os.makedirs(DATA, mode=0o700, exist_ok=True)
    with _db_lock, db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS samples(ts REAL, gpu_util REAL, vram_used REAL, vram_total REAL, temp REAL,
            power REAL, ram_used REAL, ram_total REAL);
        CREATE TABLE IF NOT EXISTS usage(ts REAL, model TEXT, caller TEXT, endpoint TEXT, status INTEGER,
            prompt_tokens INTEGER, completion_tokens INTEGER, duration_ms REAL, tps REAL);
        CREATE TABLE IF NOT EXISTS events(ts REAL, kind TEXT, detail TEXT);
        CREATE INDEX IF NOT EXISTS i_s ON samples(ts); CREATE INDEX IF NOT EXISTS i_u ON usage(ts);
        """)


def write(sql, args=()):
    with _db_lock, db() as c:
        c.execute(sql, args)


def rows(sql, args=()):
    with db() as c:
        return [dict(r) for r in c.execute(sql, args)]


def event(kind, detail):
    write("INSERT INTO events VALUES(?,?,?)", (time.time(), kind, str(detail)[:500]))


def settings():
    s = dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_PATH) as f:
            saved = json.load(f)
        s.update({k: v for k, v in saved.items() if valid_setting(k, v)})
    except (OSError, ValueError, AttributeError):
        pass
    return s


# ---------------------------------------------------------------- helpers
def run(cmd, timeout=30):
    """Run a command as an argument list (never through a shell)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


def ollama(path, body=None, method=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(OLLAMA + path, data, {"Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec B310: MH_OLLAMA_URL is set by the owner
        txt = r.read().decode()
    return json.loads(txt) if txt.strip() else {}


def check_model(name):
    if not isinstance(name, str) or not MODEL_NAME.match(name):
        raise ValueError("bad model name")
    return name


def _procs():
    """(pid, ppid, cmdline) for every process we can see."""
    out = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
            with open(f"/proc/{pid}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        out.append((int(pid), ppid, cmd))
    return out


def lms_service_pids():
    """Headless LM Studio service (what `lms` starts by itself) and the llmster daemon."""
    return [p for p, _, c in _procs() if c.startswith(f"{LMS_APP}/lm-studio --run-as-service") or
            os.path.basename(c.split(" ")[0]) == "llmster"]


def lms_running():
    return bool(lms_service_pids())


def lms_stop_service():
    """`lms daemon down` refuses when the service runs as part of LM Studio, and that process ignores SIGTERM and
    SIGINT, so it gets SIGKILL after a 3 s grace. Only the headless --run-as-service process is touched; an
    LM Studio window runs without that flag."""
    pids = [p for p, _, c in _procs() if c.startswith(f"{LMS_APP}/lm-studio --run-as-service")]
    for sig in (15, 9):
        for p in pids:
            try:
                os.kill(p, sig)
            except OSError:
                pass
        for _ in range(6):
            if not any(os.path.exists(f"/proc/{p}") for p in pids):
                break
            time.sleep(0.5)
    # its helpers (zygotes, crash reporter) linger with parent 1; clean them only if no LM Studio main process is left
    left = [(p, pp, c) for p, pp, c in _procs() if c.startswith(f"{LMS_APP}/")]
    if not any(c.startswith(f"{LMS_APP}/lm-studio") and "--type=" not in c for _, _, c in left):
        for p, pp, _ in left:
            if pp == 1:
                try:
                    os.kill(p, 9)
                except OSError:
                    pass
    return not lms_running()


def lms_ps():
    # only when the service is already up: any `lms` call starts it otherwise
    if not lms_running() or not os.path.exists(LMS):
        return []
    code, out, _ = run([LMS, "ps", "--json"], 20)
    try:
        return json.loads(out) if code == 0 else []
    except ValueError:
        return []


def gpu():
    if not shutil.which("nvidia-smi"):
        return None, []
    code, out, _ = run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,"
                        "power.draw,memory.free", "--format=csv,noheader,nounits"], 10)
    g = None
    if code == 0 and out.strip():
        f = [x.strip() for x in out.strip().splitlines()[0].split(",")]
        num = lambda v: float(v) if re.match(r"^[\d.]+$", v) else None  # noqa: E731
        g = {"name": f[0], "util": num(f[1]), "vram_used": num(f[2]), "vram_total": num(f[3]),
             "temp": num(f[4]), "power": num(f[5]), "vram_free": num(f[6])}
    procs = []
    code, out, _ = run(["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory",
                        "--format=csv,noheader,nounits"], 10)
    for line in out.strip().splitlines() if code == 0 else []:
        try:
            pid, name, mem = [x.strip() for x in line.split(",", 2)]
            procs.append({"pid": int(pid), "name": name, "mib": float(mem) if mem.replace(".", "").isdigit() else 0,
                          "runtime": any(m in name for m in RUNTIME_MARKERS)})
        except ValueError:
            continue
    return g, procs


def ram():
    m = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":")
            m[k] = int(v.split()[0]) / 1024 / 1024
    return {"used": round(m["MemTotal"] - m["MemAvailable"], 2), "total": round(m["MemTotal"], 2)}


# ---------------------------------------------------------------- GPU guard (optional, off by default)
guard = {"active": False, "since": None, "reason": "", "unloaded": [], "pid": None}
RESTORE_AFTER = 30  # seconds the GPU must stay clear before the auto-manager reloads what the guard unloaded


def guard_check(procs, g=None):
    """While heavy GPU work runs, keep Ollama and LM Studio models unloaded so it gets the GPU memory."""
    s = settings()
    if not (s["guard_enabled"] or s["auto_enabled"]):
        guard.update(active=False, reason="", pid=None)
        return
    free = (g or {}).get("vram_free")  # the driver's figure: total - used overstates it
    hit = None
    # hold while the job that triggered it runs: once models are unloaded the memory rule no longer matches
    held = next((p for p in procs if guard["active"] and p["pid"] == guard["pid"]), None)
    if held:
        hit = guard["reason"]
    for p in [] if held else procs:
        if p["runtime"] or any(x in p["name"] for x in IGNORE_GPU):
            continue
        base = os.path.basename(p["name"]).lower()
        squeezed = free is not None and free < s["guard_free_mib"] and p["mib"] >= 256
        if any(n.lower() in base for n in s["guard_names"]) or p["mib"] >= s["guard_other_mib"] or squeezed:
            hit = f'{os.path.basename(p["name"])} (pid {p["pid"]}, {p["mib"]:.0f} MiB)'
            guard["pid"] = p["pid"]
            break
    if hit:
        unloaded = unload_all(skip_busy=s["auto_enabled"])  # keeps enforcing while the job runs
        if not guard["active"]:
            guard.update(active=True, since=time.time(), reason=hit, unloaded=[])
            event("guard", f"triggered by {hit}")
        guard["unloaded"] = sorted(set(guard["unloaded"]) | set(unloaded))
    elif guard["active"]:
        guard.update(active=False, reason="", pid=None, cleared=time.time())
        event("guard", "cleared")
    elif s["auto_enabled"] and guard["unloaded"] and time.time() - guard.get("cleared", 0) >= RESTORE_AFTER:
        # the manager brings back what the guard took away, once the GPU has stayed clear (renders come in bursts)
        threading.Thread(target=act, args=("/api/guard/reload", {}), daemon=True).start()
        guard["cleared"] = float("inf")  # once


# ---------------------------------------------------------------- GPU auto-manager (optional, off by default)
auto = {"last_used": {}, "inflight": {}, "seen": {}, "measured": {}, "spill_warned": set(), "expires": {}}
_auto_lock = threading.Lock()


def tag(name):
    return name if ":" in name else name + ":latest"


def pinned(name, s):
    return tag(name) in {tag(p) for p in s["auto_pins"]}


def need_bytes(name):
    """GPU bytes a model takes: Ollama's own figure from its last load, else the configurator's estimate."""
    if tag(name) in auto["measured"]:
        return auto["measured"][tag(name)]
    try:
        info = ollama_base(name)
        return configure.estimate(info["size"], info["model_info"], 2048)["total"]
    except (OSError, ValueError):
        return None


def make_room(model):
    """Before a call loads `model`: unload least-recently-used, idle, unpinned Ollama models until it fits."""
    s = settings()
    if not s["auto_enabled"] or not MODEL_NAME.match(model or ""):
        return
    loaded = ollama("/api/ps", timeout=3).get("models", [])
    if any(m["name"] == tag(model) for m in loaded):
        return
    need = need_bytes(model)
    budget = model_budget(*gpu())
    if need is None or budget is None:
        return
    lms_bytes = sum(m.get("sizeBytes", 0) for m in lms_ps())  # LM Studio models count as used; they are left alone
    free = budget - s["auto_reserve_mib"] * 2**20 - lms_bytes - sum(m.get("size_vram", 0) for m in loaded)
    with _auto_lock:
        idle = sorted((m for m in loaded if not auto["inflight"].get(m["name"]) and not pinned(m["name"], s)),
                      key=lambda m: auto["last_used"].get(m["name"], auto["seen"].get(m["name"], 0)))
    while need > free and idle:
        m = idle.pop(0)
        ollama("/api/generate", {"model": m["name"], "keep_alive": 0}, timeout=30)
        free += m.get("size_vram", 0)
        since = auto["last_used"].get(m["name"], auto["seen"].get(m["name"]))
        event("auto", f"unloaded {m['name']} ({'idle ' + str(round((time.time() - since) / 60)) + ' min' if since else 'idle'}) "
                      f"to fit {model} ({need / 1e9:.1f} GB)")
    if need > free:
        event("auto", f"{model} needs {need / 1e9:.1f} GB but {max(free, 0) / 1e9:.1f} GB is free: part of it will run from RAM")


def auto_tick():
    """From the sampler: learn real sizes, unload idle models, note spills."""
    s = settings()
    if not s["auto_enabled"]:
        return
    now = time.time()
    try:
        loaded = ollama("/api/ps", timeout=3).get("models", [])
    except OSError:  # Ollama stopped: nothing to manage
        return
    names = {m["name"] for m in loaded}
    for k in [k for k in auto["seen"] if k not in names]:
        auto["seen"].pop(k)
        auto["spill_warned"].discard(k)
        auto["expires"].pop(k, None)
    for m in loaded:
        n = m["name"]
        auto["seen"].setdefault(n, now)
        exp = m.get("expires_at")
        if exp and auto["expires"].get(n) not in (None, exp):  # Ollama moves it on every call, including ones that skip the proxy
            with _auto_lock:
                auto["last_used"][n] = now
        auto["expires"][n] = exp
        auto["measured"][n] = m.get("size") or auto["measured"].get(n)
        if m.get("size") and m.get("size_vram", 0) < m["size"] * 0.99 and n not in auto["spill_warned"]:
            auto["spill_warned"].add(n)
            event("auto", f"{n} runs {round(m.get('size_vram', 0) / m['size'] * 100)} % on the GPU, the rest from RAM: "
                          "a smaller context or quantization would fit (Configure tab)")
        with _auto_lock:
            busy = auto["inflight"].get(n)
        last = max(auto["last_used"].get(n, 0), auto["seen"][n])
        forever = str(m.get("expires_at", ""))[:4] > str(time.gmtime().tm_year + 50)  # loaded with keep_alive -1 on purpose
        if s["auto_ttl_min"] and not busy and not forever and not pinned(n, s) and now - last > s["auto_ttl_min"] * 60:
            ollama("/api/generate", {"model": n, "keep_alive": 0}, timeout=30)
            event("auto", f"unloaded {n} (idle {round((now - last) / 60)} min)")


def track(model, delta):
    """Proxy bookkeeping: calls in flight and last use, per model."""
    n = tag(model)
    with _auto_lock:
        auto["inflight"][n] = max(auto["inflight"].get(n, 0) + delta, 0)
        auto["last_used"][n] = time.time()


def unload_all(skip_busy=False):
    """Unload every model; with skip_busy (auto-manager) a model serving a call stays until the call ends."""
    out = []
    try:
        for m in ollama("/api/ps", timeout=3).get("models", []):
            if skip_busy and auto["inflight"].get(m["name"]):
                continue
            ollama("/api/generate", {"model": m["name"], "keep_alive": 0}, timeout=30)
            out.append("ollama:" + m["name"])
    except OSError:
        pass
    for m in lms_ps():
        key = m.get("identifier") or m.get("modelKey") or ""
        if MODEL_NAME.match(key) and run([LMS, "unload", key], 30)[0] == 0:
            out.append("lmstudio:" + key)
    return out


def sampler():
    last_store = 0
    while True:
        try:
            g, procs = gpu()
            r = ram()
            if time.time() - last_store >= 30:
                last_store = time.time()
                write("INSERT INTO samples VALUES(?,?,?,?,?,?,?,?)", (time.time(), *(
                    (g or {}).get(k) for k in ("util", "vram_used", "vram_total", "temp", "power")), r["used"], r["total"]))
                write("DELETE FROM samples WHERE ts < ?", (time.time() - 7 * 86400,))
                write("DELETE FROM usage WHERE ts < ?", (time.time() - 90 * 86400,))
                write("DELETE FROM events WHERE ts < ?", (time.time() - 90 * 86400,))
                for k in [k for k, j in jobs.items() if not j["status"].startswith(("starting", "pulling", "downloading", "verifying"))][:-20]:
                    jobs.pop(k, None)
            guard_check(procs, g)
            auto_tick()
        except Exception as e:  # the loop must survive anything
            event("error", f"sampler: {e}")
        time.sleep(5)


# ---------------------------------------------------------------- inventory
_scan = {"running": False, "at": None}
_hash_cache = {}


def project_of(path):
    """The first folder under the scan root that holds the file, e.g. ~/code/<project>/models/x.onnx."""
    if "google-chrome" in path:
        return "Chrome"
    if ".lmstudio" in path:
        return "LM Studio"
    for root in sorted(SCAN_ROOTS, key=len, reverse=True):
        pre = root.rstrip("/") + "/"
        if path.startswith(pre):
            return path[len(pre):].split("/")[0]
    return ""


def walk_weights():
    for root in SCAN_ROOTS:
        for d, dirs, files in os.walk(root):
            if excluded(d):
                dirs[:] = []
                continue
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            for f in files:
                p = os.path.join(d, f)
                ext = os.path.splitext(f)[1].lower()
                if ext not in WEIGHT_EXT or os.path.islink(p):
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if st.st_size < (MIN_BIN if ext == ".bin" else MIN_FILE):
                    continue
                yield p, st


def hf_models():
    out = []
    for name in sorted(os.listdir(HF_HUB)) if os.path.isdir(HF_HUB) else []:
        if not name.startswith(("models--", "datasets--")):
            continue
        root = os.path.join(HF_HUB, name)
        blobs, newest = {}, 0
        for d, _, files in os.walk(root):
            for f in files:
                real = os.path.realpath(os.path.join(d, f))
                try:
                    st = os.stat(real)
                except OSError:
                    continue
                blobs[real] = st.st_size
                newest = max(newest, st.st_atime)
        rid = name.split("--", 1)[1].replace("--", "/")
        out.append({"source": "Hugging Face", "name": rid, "kind": kind_of(rid), "size": sum(blobs.values()),
                    "path": root, "project": "HF cache", "last_read": newest, "blobs": list(blobs)})
    return out


def scan_inventory():
    if _scan["running"]:
        return
    _scan["running"] = True
    try:
        items = []
        try:
            loaded = {m["name"] for m in ollama("/api/ps", timeout=3).get("models", [])}
            for m in ollama("/api/tags", timeout=5).get("models", []):
                det = m.get("details", {})
                items.append({"source": "Ollama", "name": m["name"], "kind": "LLM", "size": m["size"],
                              "path": "Ollama model store", "project": "ollama", "modified": m.get("modified_at"),
                              "detail": f'{det.get("parameter_size", "")} {det.get("quantization_level", "")}'.strip(),
                              "loaded": m["name"] in loaded})
        except OSError:
            event("error", "inventory: Ollama not reachable")
        items += [m for m in hf_models() if not excluded(m["path"])]
        for p, st in walk_weights():
            src = "LM Studio" if ".lmstudio" in p else "Chrome" if "google-chrome" in p else "File"
            items.append({"source": src, "name": os.path.basename(p), "kind": kind_of(p), "size": st.st_size,
                          "path": p, "project": project_of(p), "last_read": st.st_atime, "mtime": st.st_mtime})
        with open(INV_PATH + ".tmp", "w") as f:
            json.dump({"at": time.time(), "items": items}, f)
        os.replace(INV_PATH + ".tmp", INV_PATH)
        _scan["at"] = time.time()
    finally:
        _scan["running"] = False


def inventory():
    try:
        with open(INV_PATH) as f:
            inv = json.load(f)
    except (OSError, ValueError):
        inv = {"at": None, "items": []}
    inv["home"] = os.path.expanduser("~")  # the page shows it as ~, so screenshots don't carry a user name
    last = {r["model"]: r["ts"] for r in rows("SELECT model, MAX(ts) ts FROM usage GROUP BY model")}
    for it in inv["items"]:
        it.pop("blobs", None)
        if it["source"] == "Ollama":
            it["last_used"] = last.get(it["name"])
    inv["scanning"] = _scan["running"]
    return inv


def sha256(path):
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime)
    if key not in _hash_cache:
        if len(_hash_cache) > 5000:
            _hash_cache.clear()
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        _hash_cache[key] = h.hexdigest()
    return _hash_cache[key]


def cleanup_report():
    s = settings()
    everything = inventory()["items"]
    by_size = {}
    for f in everything:
        if f["source"] in ("File", "LM Studio", "Chrome"):
            by_size.setdefault(f["size"], []).append(f)
    dups = []
    for same in by_size.values():
        if len(same) < 2:
            continue
        by_hash = {}
        for f in same:
            try:
                by_hash.setdefault(sha256(f["path"]), []).append(f)
            except OSError:
                pass
        for group in by_hash.values():
            if len(group) > 1:
                dups.append({"size": group[0]["size"], "save": group[0]["size"] * (len(group) - 1),
                             "paths": [g["path"] for g in group]})
    cutoff = time.time() - s["unused_days"] * 86400
    unused = [i for i in everything if i.get("last_read") and i["last_read"] < cutoff]
    large = [i for i in everything if i["size"] >= s["large_gb"] * 1e9]
    return {"duplicates": dups, "unused": unused, "large": large, "unused_days": s["unused_days"],
            "duplicate_savings": sum(d["save"] for d in dups)}


def _trash_one(path):
    """Freedesktop Trash spec: move into $XDG_DATA_HOME/Trash/files and write the matching .trashinfo."""
    files, info = os.path.join(TRASH_DIR, "files"), os.path.join(TRASH_DIR, "info")
    os.makedirs(files, mode=0o700, exist_ok=True)
    os.makedirs(info, mode=0o700, exist_ok=True)
    base = os.path.basename(path.rstrip("/"))
    stem, ext = os.path.splitext(base)
    name, n = base, 1
    while True:
        try:  # O_EXCL claims the name atomically, so two trashes never collide
            fd = os.open(os.path.join(info, name + ".trashinfo"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            n += 1
            name = f"{stem}.{n}{ext}"
    with os.fdopen(fd, "w") as f:
        f.write(f"[Trash Info]\nPath={urllib.parse.quote(os.path.abspath(path))}\n"
                f"DeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
    try:
        os.rename(path, os.path.join(files, name))  # same filesystem only: never copies gigabytes
    except OSError as e:
        os.remove(os.path.join(info, name + ".trashinfo"))
        raise ValueError(f"cannot move {path} to the Trash ({e.strerror}); it is probably on another disk") from e
    return os.path.join(files, name)


def trash(path):
    """Move a model file/folder to the Trash (restorable), refusing anything outside the scanned model places."""
    if not isinstance(path, str) or not path:
        raise ValueError("path required")
    real = os.path.realpath(path)
    listed = {os.path.realpath(i["path"]) for i in inventory()["items"] if i["source"] != "Ollama"}
    allowed = [os.path.realpath(r) for r in SCAN_ROOTS + [HF_HUB]]
    # only a model the inventory lists, and only inside the scanned folders
    if real not in listed or excluded(real) or not any(real.startswith(a + "/") for a in allowed) or not os.path.exists(real):
        raise ValueError("path is not a model listed in the inventory (rescan if it is new)")
    if real.startswith(os.path.realpath(TRASH_DIR) + "/"):
        raise ValueError("already in the Trash")
    targets = [real]
    if real.startswith(os.path.realpath(HF_HUB) + "/models--"):  # also the blobs no other model links to
        models = hf_models()
        mine = set(next((m["blobs"] for m in models if os.path.realpath(m["path"]) == real), []))
        others = {b for m in models if os.path.realpath(m["path"]) != real for b in m["blobs"]}
        hub = os.path.realpath(HF_HUB) + "/"
        targets += sorted(b for b in mine - others if b.startswith(hub))  # a symlink out of the cache is never followed
    moved = [_trash_one(t) for t in targets if os.path.exists(t)]
    event("trash", real)
    return moved


# ---------------------------------------------------------------- jobs (pulls)
jobs = {}


def pull_job(model):
    jobs[model] = {"status": "starting", "done": 0, "total": 0}
    try:
        req = urllib.request.Request(OLLAMA + "/api/pull", json.dumps({"model": model}).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3600) as r:  # nosec B310: owner-set URL
            for line in r:
                d = json.loads(line)
                if "error" in d:
                    raise ValueError(d["error"])
                jobs[model].update(status=d.get("status", ""), done=d.get("completed", jobs[model]["done"]),
                                   total=d.get("total", jobs[model]["total"]))
        jobs[model]["status"] = "success"
        event("pull", model)
        threading.Thread(target=scan_inventory, daemon=True).start()
    except Exception as e:
        jobs[model]["status"] = f"error: {e}"


# ---------------------------------------------------------------- usage proxy
LOGGED = ("/api/generate", "/api/chat", "/api/embed", "/api/embeddings", "/v1/chat/completions", "/v1/completions",
          "/v1/embeddings")


def caller_of(client_port, header):
    """Name the calling app: the X-Caller header, else the local process that owns the client socket."""
    if header:
        return re.sub(r"[^\w .:@()/\-]", "", header)[:80] or "unknown"
    if not shutil.which("ss"):
        return "unknown"
    _, out, _ = run(["ss", "-Htnp", "src", f"127.0.0.1:{int(client_port)}"], 3)
    m = re.search(r'users:\(\("([^"]+)",pid=(\d+)', out)
    if not m:
        return "unknown"
    name, pid = m.group(1), m.group(2)
    try:  # ss cuts names at 15 characters; the executable is exact
        name = os.path.basename(os.readlink(f"/proc/{pid}/exe"))
    except OSError:
        pass
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")
        proj = os.path.basename(cwd.rstrip("/"))
        if proj and cwd != HOME:
            return f"{proj} ({name})"
    except OSError:
        pass
    return name


def parse_usage(body_tail, streamed):
    """Token counts from an Ollama native or OpenAI-style response (the final chunk when streamed)."""
    pt = ct = 0
    dur = None
    lines = [x for x in body_tail.decode("utf-8", "replace").splitlines() if x.strip()]
    for line in reversed(lines) if streamed else ["\n".join(lines)]:
        line = line[5:].strip() if line.startswith("data:") else line
        if line == "[DONE]":
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if "eval_count" in d or "prompt_eval_count" in d:
            pt, ct = d.get("prompt_eval_count", 0), d.get("eval_count", 0)
            dur = d.get("eval_duration")
            break
        if isinstance(d.get("usage"), dict):
            pt, ct = d["usage"].get("prompt_tokens", 0), d["usage"].get("completion_tokens", 0)
            break
    if streamed and not ct:
        ct = sum(1 for x in lines if x.startswith("data:") and "[DONE]" not in x)  # about one token per chunk
    return _int(pt), _int(ct), (_int(dur) or None)


def _int(v):
    """A backend's numbers are untrusted: anything that is not a plain non-negative number becomes 0."""
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e15 else 0


def is_loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def host_ok(host_header, port):
    """DNS-rebinding guard: the Host header must name this machine on this port (or be in MH_ALLOWED_HOSTS)."""
    h = (host_header or "").strip().lower()
    if h in ALLOWED_HOSTS:
        return True
    try:
        u = urllib.parse.urlsplit("//" + h)
        return bool(u.hostname) and is_loopback(u.hostname) and u.port in (None, port)
    except ValueError:
        return False


def origin_ok(origin, port):
    """Browsers send Origin on cross-site requests; only pages served by this hub may drive it."""
    if not origin:
        return True
    u = urllib.parse.urlsplit(origin)
    return (u.hostname and is_loopback(u.hostname) and u.port == port) or u.netloc.lower() in ALLOWED_HOSTS


HOP_BY_HOP = {"host", "connection", "keep-alive", "te", "trailer", "transfer-encoding", "upgrade", "proxy-authorization",
              "proxy-authenticate", "proxy-connection", "x-caller", "origin"}


class Proxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _any(self):
        # a web page elsewhere must not use the local models through the proxy
        if not origin_ok(self.headers.get("Origin"), PROXY_PORT) or not host_ok(self.headers.get("Host"), PROXY_PORT):
            self.send_error(403, "cross-origin request refused (callers from containers: add their Host to MH_ALLOWED_HOSTS)")
            return
        if self.headers.get("Transfer-Encoding"):
            self.send_error(411, "send a Content-Length (chunked request bodies are not supported)")
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.send_error(400, "bad Content-Length")
            return
        if n > MAX_PROXY_BODY or n < 0:
            self.send_error(413, "request too large")
            return
        body = self.rfile.read(n) if n else None
        t0 = time.time()
        path = self.path.split("?")[0]
        # look the caller up now: by the time the reply is done it may have disconnected
        who = caller_of(self.client_address[1], self.headers.get("X-Caller")) if self.command == "POST" and path in LOGGED else ""
        model = ""
        if self.command == "POST" and path in LOGGED:
            try:
                model = json.loads(body or b"{}").get("model") or ""
            except (ValueError, AttributeError):
                pass
        if not (isinstance(model, str) and MODEL_NAME.match(model)):
            return self._forward(body, t0, path, who)
        try:
            make_room(model)
        except Exception as e:  # the call must go through even if the manager fails
            event("error", f"auto-manager: {e}")
        track(model, 1)
        try:
            self._forward(body, t0, path, who)
        finally:
            track(model, -1)

    def _forward(self, body, t0, path, who):
        u = urllib.parse.urlsplit(OLLAMA)
        conn = (http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection)(
            u.hostname, u.port, timeout=3600)
        hdrs = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        try:
            conn.request(self.command, self.path, body, hdrs)
            r = conn.getresponse()
        except OSError:
            self.send_error(502, "Ollama unreachable")
            return
        self.send_response(r.status)
        if self.command == "HEAD" or r.status in (204, 304):
            for k, v in r.getheaders():
                if k.lower() != "connection":
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            conn.close()
            return
        for k, v in r.getheaders():
            if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        tail = b""
        ctype = r.getheader("Content-Type") or ""
        streamed = "stream" in ctype or "ndjson" in ctype
        while True:
            chunk = r.read1(65536)
            if not chunk:
                break
            tail = (tail + chunk)[-262144:]
            try:
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            except OSError:
                break
        try:
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass
        conn.close()
        if self.command == "POST" and path in LOGGED:
            try:
                model = str(json.loads(body or b"{}").get("model", "?"))[:200]
            except (ValueError, AttributeError):
                model = "?"
            ms = (time.time() - t0) * 1000
            pt, ct, dur = parse_usage(tail, streamed)
            tps = ct / (dur / 1e9) if dur else (ct / (ms / 1000) if ct and ms else None)
            write("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?)", (time.time(), model, who, path, r.status, pt, ct, round(ms), tps))

    do_GET = do_POST = do_DELETE = do_PUT = do_HEAD = _any


# ---------------------------------------------------------------- dashboard API
def live():
    g, procs = gpu()
    try:
        loaded = ollama("/api/ps", timeout=3).get("models", [])
        up = True
    except OSError:
        loaded, up = [], False
    lr = lms_running()
    return {"version": VERSION, "gpu": g, "procs": procs, "ram": ram(), "guard": guard,
            "ollama": {"up": up, "loaded": loaded, "url": OLLAMA,
                       "controls": [a for a, c in OLLAMA_CMDS.items() if c]},
            "lmstudio": {"installed": os.path.exists(LMS), "up": lr, "loaded": lms_ps() if lr else [],
                         # in a container `lms` would have to launch the desktop app there: start it on the host
                         "can_start": not os.path.exists("/.dockerenv")},
            "jobs": jobs, "proxy": f"http://127.0.0.1:{PROXY_PORT}", "settings": settings()}


USAGE_BY_MODEL = """SELECT model k, COUNT(*) n, SUM(prompt_tokens) pt, SUM(completion_tokens) ct, AVG(tps) tps,
    AVG(duration_ms) ms, SUM(status>=400) errors, MAX(ts) last FROM usage WHERE ts>=? GROUP BY model ORDER BY n DESC"""
USAGE_BY_CALLER = """SELECT caller k, COUNT(*) n, SUM(prompt_tokens) pt, SUM(completion_tokens) ct, AVG(tps) tps,
    AVG(duration_ms) ms, SUM(status>=400) errors, MAX(ts) last FROM usage WHERE ts>=? GROUP BY caller ORDER BY n DESC"""


def usage_summary(days):
    since = time.time() - min(max(days, 0), 3650) * 86400
    return {"by_model": rows(USAGE_BY_MODEL, (since,)), "by_caller": rows(USAGE_BY_CALLER, (since,)),
            "recent": rows("SELECT * FROM usage ORDER BY ts DESC LIMIT 50")}


# ---------------------------------------------------------------- configurator (Ollama variants)
def configure_bases():
    """Every downloaded model for the Base list: Ollama models and GGUF files can be picked, the rest say why not."""
    out = []
    for it in inventory()["items"]:
        why = configure.base_reason(it)
        out.append({"value": it["name"] if it["source"] == "Ollama" else "file:" + it["path"], "label": it["name"],
                    "source": it["source"], "kind": it.get("kind"), "size": it.get("size"), "ok": why is None, "why": why})
    return sorted(out, key=lambda b: (not b["ok"], b["source"] != "Ollama", b["source"], b["label"].lower()))


def resolve_base(value):
    """(name or GGUF path, is_file). A file must be a usable GGUF the inventory found: never an arbitrary path."""
    if isinstance(value, str) and value.startswith("file:"):
        path = value[5:]
        it = next((i for i in inventory()["items"] if i["source"] != "Ollama" and i["path"] == path), None)
        if not it or configure.base_reason(it) or not os.path.isfile(path):
            raise ValueError("not a GGUF file from the inventory")
        return path, True
    return check_model(value), False


_digests = {}


def gguf_digest(path):
    """sha256 of a GGUF file, cached by (path, size, mtime): hashing a few GB takes a while."""
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime)
    if key not in _digests:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        _digests[key] = "sha256:" + h.hexdigest()
    return _digests[key]


def ollama_import(path):
    """Upload a GGUF file to Ollama as a blob (skipped if Ollama has it already); returns its digest."""
    d = gguf_digest(path)
    try:
        urllib.request.urlopen(urllib.request.Request(OLLAMA + "/api/blobs/" + d, method="HEAD"), timeout=10)  # nosec B310
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        with open(path, "rb") as f:
            req = urllib.request.Request(OLLAMA + "/api/blobs/" + d, f, {"Content-Length": str(os.path.getsize(path))}, method="POST")
            urllib.request.urlopen(req, timeout=3600).close()  # nosec B310
    return d


def ollama_base(model):
    """Size, details and architecture numbers of a base (installed Ollama model or GGUF file), for the Configure tab."""
    m, is_file = resolve_base(model)
    if is_file:
        with open(m, "rb") as f:
            info = configure.gguf_info(f)
        a = configure.arch_numbers(info)
        return {"model": m, "size": os.path.getsize(m), "file": True,
                "details": {"format": "gguf", "family": info.get("general.architecture", ""), "parameter_size": info.get("general.size_label", "")},
                "capabilities": [], "license": str(info.get("general.license") or ""), "parameters": "", "system": "",
                "native_ctx": a[3] if a else None, "model_info": info}
    tags = {t["name"]: t for t in ollama("/api/tags", timeout=5).get("models", [])}
    if m not in tags:
        raise ValueError("not an installed Ollama model")
    sh = ollama("/api/show", {"model": m}, timeout=10)
    info = {k: v for k, v in (sh.get("model_info") or {}).items() if isinstance(v, (int, float, str)) and len(str(v)) < 200}
    a = configure.arch_numbers(info)
    return {"model": m, "size": tags[m].get("size", 0), "details": sh.get("details", {}),
            "capabilities": sh.get("capabilities", []), "license": (sh.get("license") or "")[:2000],
            "parameters": sh.get("parameters") or "", "system": sh.get("system") or "",
            "native_ctx": a[3] if a else None, "model_info": info}


def configure_request(b):
    """Validated (base, params, system, template, cache) from a Configure tab request."""
    base, _ = resolve_base(b.get("base"))
    params = configure.check_params(b.get("parameters") or {})
    system = configure.check_text("system", b.get("system"), configure.MAX_SYSTEM)
    template = configure.check_text("template", b.get("template"), configure.MAX_TEMPLATE)
    cache = b.get("cache", "f16")
    if cache not in configure.KV_BYTES:
        raise ValueError("cache: one of " + ", ".join(configure.KV_BYTES))
    return base, params, system, template, cache


def model_budget(g, procs):
    """GPU bytes models can use: total minus non-model GPU work (loaded models count as available: they get swapped out)."""
    if not g or g.get("vram_total") is None:
        return None
    other = sum(p["mib"] for p in procs if not p["runtime"])
    return int(max(g["vram_total"] - other, 0) * 2**20)


def configure_preview(b):
    base, params, system, template, cache = configure_request(b)
    info = ollama_base(b.get("base"))  # the raw value: a resolved file path is not a model name
    g, procs = gpu()
    free = model_budget(g, procs)
    ctx = params.get("num_ctx") or 2048  # shortcut: assumes Ollama's 2048 default when unset; newer Ollama may size it from VRAM
    return {"modelfile": configure.modelfile(base, params, system, template),
            "estimate": configure.estimate(info["size"], info["model_info"], ctx, cache, free),
            "num_ctx": ctx, "native_ctx": info["native_ctx"]}


def act(path, b):
    if not isinstance(b, dict):
        raise ValueError("JSON object expected")
    if path == "/api/ollama/pull":
        m = check_model(b.get("model"))
        if m not in jobs or not jobs[m]["status"].startswith(("starting", "pulling", "downloading", "verifying")):
            threading.Thread(target=pull_job, args=(m,), daemon=True).start()
        return {"started": m}
    if path == "/api/ollama/delete":
        m = check_model(b.get("model"))
        ollama("/api/delete", {"model": m}, method="DELETE")
        event("delete", m)
        threading.Thread(target=scan_inventory, daemon=True).start()
        return {"deleted": m}
    if path == "/api/ollama/load":
        m = check_model(b.get("model"))
        ka = b.get("keep_alive", "5m")
        if not (ka == -1 or (isinstance(ka, str) and re.match(r"^\d{1,4}[smh]$", ka))):
            raise ValueError("keep_alive must be like 5m, 2h or -1")
        ollama("/api/generate", {"model": m, "keep_alive": ka}, timeout=600)
        event("load", f"{m} keep_alive={ka}")
        return {"loaded": m}
    if path == "/api/ollama/unload":
        m = check_model(b.get("model"))
        ollama("/api/generate", {"model": m, "keep_alive": 0}, timeout=60)
        event("unload", m)
        return {"unloaded": m}
    if path in ("/api/lms/load", "/api/lms/unload"):
        verb = path.rsplit("/", 1)[1]
        m = b.get("model")
        if not os.path.exists(LMS):
            raise ValueError("LM Studio's lms command was not found (set MH_LMS_BIN)")
        code, out, err = run([LMS, verb, check_model(m)] if m else [LMS, verb, "--all"], 600)
        if code:
            raise ValueError((err or out).strip()[-300:] or f"lms {verb} failed")
        event(verb, f"lmstudio {m or 'all'}")
        return {"ok": True}
    if path == "/api/runtime":
        name, action = b.get("name"), b.get("action")
        if name == "ollama" and OLLAMA_CMDS.get(action):
            code, out, err = run(OLLAMA_CMDS[action], 120)
            if code:
                raise ValueError((err or out).strip()[-300:] or f"ollama {action} failed")
        elif name == "lmstudio" and action in ("start", "stop") and os.path.exists(LMS):
            code, out, err = run([LMS, "daemon", "up" if action == "start" else "down"], 120)
            if code and action == "stop" and "part of LM Studio" in (err + out):
                code = 0 if lms_stop_service() else 1
            if code:
                raise ValueError((err or out).strip()[-300:] or "LM Studio did not stop")
        else:
            raise ValueError("this runtime action is not available")
        event("runtime", f"{name} {action}")
        return {"ok": True}
    if path == "/api/configure/preview":
        return configure_preview(b)
    if path == "/api/configure/create":
        base, params, system, template, _ = configure_request(b)
        is_file = base.startswith("/")
        name = check_model(b.get("name"))
        tag = lambda n: n if ":" in n else n + ":latest"  # noqa: E731
        if not is_file and tag(name) == tag(base):
            raise ValueError("pick a new name: the variant must not replace its base model")
        if tag(name) in {t["name"] for t in ollama("/api/tags", timeout=5).get("models", [])} and b.get("replace") is not True:
            raise ValueError(f"{name} already exists (tick Replace to overwrite it)")
        req = {"model": name, "stream": False, "parameters": params}
        if is_file:  # Ollama copies the file into its store: about its size again on disk
            req["files"] = {os.path.basename(base): ollama_import(base)}
        else:
            req["from"] = base
        if system:
            req["system"] = system
        if template:
            req["template"] = template
        ollama("/api/create", req, timeout=600)
        event("create", f"{name} from {os.path.basename(base) if is_file else base}")
        threading.Thread(target=scan_inventory, daemon=True).start()
        return {"created": name}
    if path == "/api/configure/try":
        m = check_model(b.get("model"))
        prompt = b.get("prompt")
        if not isinstance(prompt, str) or not 0 < len(prompt) <= 4000:
            raise ValueError("prompt: 1-4000 characters")
        r = ollama("/api/generate", {"model": m, "prompt": prompt, "stream": False,
                                     "options": {"num_predict": 512}}, timeout=600)
        ns = lambda k: (r.get(k) or 0) / 1e9  # noqa: E731
        loaded = next((x for x in ollama("/api/ps", timeout=3).get("models", []) if x["name"] in (m, m + ":latest")), {})
        return {"response": r.get("response", ""), "tokens": r.get("eval_count", 0),
                "tps": round(r["eval_count"] / ns("eval_duration"), 1) if r.get("eval_count") and r.get("eval_duration") else None,
                "first_token_s": round(ns("load_duration") + ns("prompt_eval_duration"), 2), "total_s": round(ns("total_duration"), 2),
                "on_gpu": round(loaded["size_vram"] / loaded["size"], 2) if loaded.get("size") else None}
    if path == "/api/tour":
        return {"seen": tour.mark_seen(DATA, b.get("seen") is True)}
    if path == "/api/guard/reload":
        done = []
        for item in list(guard["unloaded"]):
            src, name = item.split(":", 1)
            if not MODEL_NAME.match(name):
                continue
            if src == "ollama":
                ollama("/api/generate", {"model": name, "keep_alive": "5m"}, timeout=600)
            elif os.path.exists(LMS):
                run([LMS, "load", name], 600)
            done.append(item)
        guard["unloaded"] = []
        event("guard", f"reloaded {done}")
        return {"reloaded": done}
    if path == "/api/files/trash":
        return {"trashed": trash(b.get("path"))}
    if path == "/api/inventory/scan":
        threading.Thread(target=scan_inventory, daemon=True).start()
        return {"started": True}
    if path == "/api/settings":
        s = settings()
        for k, v in b.items():
            if valid_setting(k, v):
                s[k] = v
        with open(SETTINGS_PATH + ".tmp", "w") as f:
            json.dump(s, f, indent=1)
        os.replace(SETTINGS_PATH + ".tmp", SETTINGS_PATH)
        return s
    raise LookupError(path)


SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' "
                               "'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
}


class Hub(BaseHTTPRequestHandler):
    server_version = "ModelHub"
    sys_version = ""

    def log_message(self, *a):
        pass

    def send(self, code, obj, ctype="application/json"):
        data = obj if isinstance(obj, bytes) else json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not host_ok(self.headers.get("Host"), PORT):
            return self.send(403, {"error": "unknown Host header"})
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none") or \
                not origin_ok(self.headers.get("Origin"), PORT):
            return self.send(403, {"error": "cross-site request refused"})
        u = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        try:
            if u.path in ("/", "/index.html"):
                with open(os.path.join(HERE, "static", "index.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            if u.path in ("/fonts/familjen-grotesk.woff2", "/fonts/jetbrains-mono.woff2"):  # fixed list: no path from the URL
                with open(os.path.join(HERE, "static", u.path.lstrip("/")), "rb") as f:
                    return self.send(200, f.read(), "font/woff2")
            if u.path == "/api/live":
                return self.send(200, live())
            if u.path == "/api/history":
                hours = min(max(float(q.get("hours", 24)), 0), 24 * 7)
                return self.send(200, rows("SELECT * FROM samples WHERE ts>=? ORDER BY ts", (time.time() - hours * 3600,)))
            if u.path == "/api/inventory":
                return self.send(200, inventory())
            if u.path == "/api/usage":
                return self.send(200, usage_summary(float(q.get("days", 7))))
            if u.path == "/api/cleanup":
                return self.send(200, cleanup_report())
            if u.path == "/api/events":
                return self.send(200, rows("SELECT * FROM events ORDER BY ts DESC LIMIT 100"))
            if u.path == "/api/tour":
                return self.send(200, tour.state(DATA))
            if u.path == "/api/configure":
                return self.send(200, {"params": {k: v[1:] for k, v in configure.PARAMS.items()},
                                       "presets": configure.PRESETS, "caches": list(configure.KV_BYTES)})
            if u.path == "/api/configure/bases":
                return self.send(200, configure_bases())
            if u.path == "/api/configure/base":
                return self.send(200, ollama_base(q.get("model")))
            if u.path == "/health":
                return self.send(200, {"ok": True, "version": VERSION})
            self.send(404, {"error": "not found"})
        except ValueError:
            self.send(400, {"error": "bad request"})
        except Exception as e:
            event("error", f"GET {u.path}: {e}")
            self.send(500, {"error": "internal error"})

    def do_POST(self):
        # same-origin only: a web page elsewhere must not drive deletes or pulls
        if not host_ok(self.headers.get("Host"), PORT) or not origin_ok(self.headers.get("Origin"), PORT):
            return self.send(403, {"error": "cross-origin request refused"})
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self.send(415, {"error": "Content-Type must be application/json"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > MAX_BODY:
                return self.send(413, {"error": "request too large"})
            b = json.loads(self.rfile.read(n) or b"{}")
            self.send(200, act(urllib.parse.urlsplit(self.path).path, b))
        except LookupError:
            self.send(404, {"error": "not found"})
        except ValueError as e:
            self.send(400, {"error": str(e)})
        except OSError as e:
            self.send(502, {"error": f"backend unavailable: {e.__class__.__name__}"})
        except Exception as e:
            event("error", f"POST {self.path}: {e}")
            self.send(500, {"error": "internal error"})


def main():
    if not is_loopback(HOST) and env("MH_ALLOW_REMOTE") != "1":
        raise SystemExit(f"Refusing to listen on {HOST}: Model Hub has no login. Keep it on 127.0.0.1, or set "
                         "MH_ALLOW_REMOTE=1 if a trusted reverse proxy with authentication sits in front of it.")
    init_db()
    threading.Thread(target=sampler, daemon=True).start()
    if not os.path.exists(INV_PATH):
        threading.Thread(target=scan_inventory, daemon=True).start()
    threading.Thread(target=ThreadingHTTPServer((HOST, PROXY_PORT), Proxy).serve_forever, daemon=True).start()
    print(f"Model Hub {VERSION} on http://{HOST}:{PORT}  (Ollama usage proxy on :{PROXY_PORT})", flush=True)
    ThreadingHTTPServer((HOST, PORT), Hub).serve_forever()


if __name__ == "__main__":
    main()
