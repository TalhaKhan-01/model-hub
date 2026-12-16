"""First-visit tour: the steps shown over the dashboard, and whether this machine has seen them.

The page asks GET /api/tour on load; when `seen` is false it walks the steps (switching tabs and highlighting
each target). Finishing or skipping calls POST /api/tour {"seen": true}; the Tour button in the header replays it.
"""
import json
import os
import re
import time

# (tab, CSS selector of the highlighted element or "" for a centred card, title, text)
STEPS = [
    ("overview", "", "Welcome to Model Hub",
     "Every AI model on this machine in one place: what is on disk, what is loaded, who uses it and what to clean up. "
     "This short tour shows where everything is. You can replay it any time with the Tour button."),
    ("overview", "#gauges", "Live GPU and memory",
     "GPU memory, use, temperature and RAM, refreshed every 5 seconds. Charts of the last 24 hours are further down."),
    ("overview", "#loaded", "Loaded right now",
     "Models that sit in memory at this moment, how much of each is on the GPU and when it unloads by itself. "
     "Unload frees the memory straight away."),
    ("overview", "#guardCard", "GPU guard",
     "The guard unloads your models whenever a render, training run or other heavy GPU job starts. The auto-manager goes "
     "further: it loads models on demand, makes room, unloads idle ones and brings them back after the job. Both start off."),
    ("overview", "#runtimes", "Runtimes",
     "Ollama and LM Studio: whether they run, and buttons to start or stop them where that is possible."),
    ("models", "#inv", "Every model on disk",
     "Ollama, LM Studio, the Hugging Face cache and model files inside your projects, with kind, size and project. "
     "Sort by any column, filter by name or source, load, delete or move a file to the Trash."),
    ("models", "#pullRow", "Get a new model",
     "Type an Ollama model name, for example qwen2.5-coder:7b, and Pull. Progress shows next to the button."),
    ("configure", "#cfgCard", "Make your own variant",
     "Pick any downloaded language model (an Ollama model or a GGUF file), start from a preset, set the context length, sampling and a system prompt. "
     "The memory bar shows if it will fit on your GPU before you create it; Try it answers a test prompt with its speed."),
    ("usage", "#proxyNote", "Track which app uses what",
     "Point an app at the usage proxy instead of Ollama and every call is counted here: model, app, tokens and speed."),
    ("cleanup", "#dupCard", "Free up space",
     "Identical copies, models nobody read for a while and the largest ones, with the space each would free. "
     "Files go to your Trash, so they can be restored."),
    ("settings", "#settingsCard", "Settings",
     "The GPU guard's triggers and the clean-up limits live here. That's it: enjoy Model Hub."),
]
SELECTOR = re.compile(r"^(#[A-Za-z][\w-]*)?$")
TABS = {"overview", "models", "configure", "usage", "cleanup", "settings"}


def steps():
    return [{"tab": t, "target": sel, "title": title, "text": text} for t, sel, title, text in STEPS]


def _path(data_dir):
    return os.path.join(data_dir, "tour.json")


def is_seen(data_dir):
    try:
        with open(_path(data_dir)) as f:
            return bool(json.load(f).get("seen"))
    except (OSError, ValueError, AttributeError):
        return False


def mark_seen(data_dir, seen=True):
    os.makedirs(data_dir, mode=0o700, exist_ok=True)
    tmp = _path(data_dir) + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"seen": bool(seen), "at": time.time()}, f)
    os.replace(tmp, _path(data_dir))
    return bool(seen)


def state(data_dir):
    return {"seen": is_seen(data_dir), "steps": steps()}


def check():
    """Every step names a known tab and a simple id selector (the page looks them up with querySelector)."""
    for t, sel, title, text in STEPS:
        assert t in TABS, t
        assert SELECTOR.match(sel), sel
        assert title and text
    return True
