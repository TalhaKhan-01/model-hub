"""Demo seed: a made-up home folder with model files, plus a few days of usage, for screenshots and the hero video.

    python3 -I video/demo_seed.py /path/to/demo-home
    HOME=/path/to/demo-home MH_DATA=/path/to/demo-home/data python3 -I server.py

Model files are sparse (they show their full size but take no disk space). Usage rows and auto-manager
decisions are invented; GPU, RAM and Ollama data stay live. Nothing outside the given folder is touched.
"""
import json
import os
import random
import sqlite3
import sys
import time

GB, MB, DAY = 10**9, 10**6, 86400
FILES = [  # path under the demo home, size, days since last read
    (".cache/huggingface/hub/models--openai--whisper-large-v3", 3_087 * MB, 2),
    (".cache/huggingface/hub/models--BAAI--bge-m3", 2_271 * MB, 5),
    ("projects/podcast-app/models/whisper-large-v3.safetensors", 3_087 * MB, 9),
    ("projects/meeting-notes/models/whisper-large-v3.safetensors", 3_087 * MB, 21),  # the same file twice
    ("projects/photo-tools/weights/birefnet-general.onnx", 973 * MB, 3),
    ("projects/photo-tools/weights/RealESRGAN_x4plus.pth", 67 * MB, 3),
    ("projects/voice-bot/models/kokoro-v1.0.onnx", 325 * MB, 1),
    ("projects/voice-bot/models/eres2net-speaker.onnx", 26 * MB, 1),
    (".lmstudio/models/lmstudio-community/Qwen3-4B-GGUF/Qwen3-4B-Q4_K_M.gguf", 2_497 * MB, 14),
    ("projects/old-experiments/sdxl-base-1.0.safetensors", 6_938 * MB, 97),
]
CALLERS = {"notes-app": "qwen2.5:7b", "code-review-bot": "qwen2.5-coder:7b", "obsidian-copilot": "qwen2.5:7b",
           "voice-bot": "qwen2.5:7b"}
DECISIONS = [
    (40, "unloaded qwen2.5:7b (idle 11 min)"),
    (25, "unloaded qwen2.5:7b (idle 3 min) to fit qwen2.5-coder:7b (5.3 GB)"),
    (12, "qwen2.5-coder:7b runs 86 % on the GPU, the rest from RAM: a smaller context or quantization would fit "
         "(Configure tab)"),
]


def sparse(path, size, days):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)
    t = time.time() - days * DAY
    os.utime(path, (t, t))


def hf(root, size, days):
    blob = os.path.join(root, "blobs", "9f2c" + str(size))
    sparse(blob, size, days)
    snap = os.path.join(root, "snapshots", "main")
    os.makedirs(snap, exist_ok=True)
    link = os.path.join(snap, "model.safetensors")
    if not os.path.islink(link):
        os.symlink(os.path.relpath(blob, snap), link)


def main(home):
    home = os.path.abspath(home)
    for rel, size, days in FILES:
        (hf if "huggingface/hub/models--" in rel else sparse)(os.path.join(home, rel), size, days)
    data = os.path.join(home, "data")
    os.makedirs(data, exist_ok=True)
    rnd, now = random.Random(7), time.time()
    db = sqlite3.connect(os.path.join(data, "hub.db"))
    db.executescript("""
        CREATE TABLE IF NOT EXISTS usage(ts REAL, model TEXT, caller TEXT, endpoint TEXT, status INTEGER,
            prompt_tokens INTEGER, completion_tokens INTEGER, duration_ms REAL, tps REAL);
        CREATE TABLE IF NOT EXISTS events(ts REAL, kind TEXT, detail TEXT);
        DELETE FROM usage; DELETE FROM events;""")
    for _ in range(160):
        caller = rnd.choice(list(CALLERS))
        model = CALLERS[caller]
        ct, tps = rnd.randint(40, 600), round(rnd.uniform(8.5, 12.5), 1)
        db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?)",
                   (now - rnd.uniform(60, 7 * DAY), model, caller, "/api/chat", 200, rnd.randint(80, 2400), ct,
                    round(ct / tps * 1000), tps))
    for mins, detail in DECISIONS:
        db.execute("INSERT INTO events VALUES(?,?,?)", (now - mins * 60, "auto", detail))
    db.commit()
    db.close()
    with open(os.path.join(data, "settings.json"), "w") as f:
        json.dump({"auto_enabled": False, "auto_ttl_min": 10, "auto_pins": ["qwen2.5-coder:7b"]}, f)  # the video switches it on
    with open(os.path.join(data, "tour.json"), "w") as f:
        json.dump({"seen": True}, f)
    print("demo home ready:", home)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
