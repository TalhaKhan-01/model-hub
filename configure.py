"""Model configurator: validate Ollama parameters, write the Modelfile, estimate GPU memory.

Pure functions (no I/O) so they can be tested without Ollama.
"""
import json
import os
import re
import struct

# name: (type, min, max, one-line help shown in the page)
PARAMS = {
    "num_ctx": (int, 256, 1048576, "Context length: how many tokens the model sees at once. Memory grows with it."),
    "temperature": (float, 0.0, 2.0, "Randomness. 0 = always the most likely word; 1 = varied; above 1 = wild."),
    "top_p": (float, 0.0, 1.0, "Only sample from the smallest set of words whose chances add up to this."),
    "top_k": (int, 0, 1000, "Only sample from the k most likely words (0 = off)."),
    "min_p": (float, 0.0, 1.0, "Drop words less likely than this share of the top word."),
    "repeat_penalty": (float, 0.5, 2.5, "Above 1 discourages repeating itself."),
    "repeat_last_n": (int, -1, 32768, "How far back the repeat penalty looks (-1 = whole context)."),
    "seed": (int, 0, 2**31 - 1, "Fixed seed: same prompt + same settings = same answer."),
    "num_predict": (int, -2, 131072, "Maximum tokens in a reply (-1 = no limit, -2 = fill the context)."),
    "num_gpu": (int, 0, 999, "Layers on the GPU (0 = CPU only). Leave empty to let Ollama decide."),
    "num_thread": (int, 1, 512, "CPU threads. Leave empty to let Ollama decide."),
}
MAX_STOPS, MAX_STOP_LEN = 8, 64
MAX_SYSTEM, MAX_TEMPLATE = 8000, 16000

PRESETS = {
    "Coding": {"temperature": 0.2, "top_p": 0.9, "repeat_penalty": 1.05},
    "Chat": {"temperature": 0.7, "top_p": 0.9},
    "Creative": {"temperature": 1.0, "top_p": 0.95, "min_p": 0.05},
    "Deterministic": {"temperature": 0.0, "seed": 42, "top_k": 1},
    "Long documents": {"num_ctx": 16384, "temperature": 0.3},
}

KV_BYTES = {"f16": 2.0, "q8_0": 1.0, "q4_0": 0.5}  # bytes per cached value (Ollama's OLLAMA_KV_CACHE_TYPE)


def check_params(p):
    """Return a clean {name: value} dict or raise ValueError naming the bad field."""
    if not isinstance(p, dict):
        raise ValueError("parameters must be an object")
    out = {}
    for k, v in p.items():
        if v is None or v == "":
            continue
        if k == "stop":
            if not isinstance(v, list) or len(v) > MAX_STOPS or \
                    not all(isinstance(s, str) and 0 < len(s) <= MAX_STOP_LEN for s in v):
                raise ValueError(f"stop: up to {MAX_STOPS} strings of 1-{MAX_STOP_LEN} characters")
            out[k] = v
            continue
        if k not in PARAMS:
            raise ValueError(f"unknown parameter: {k}")
        typ, lo, hi, _ = PARAMS[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or (typ is int and v != int(v)):
            raise ValueError(f"{k}: must be a{'n integer' if typ is int else ' number'}")
        v = typ(v)
        if not lo <= v <= hi:
            raise ValueError(f"{k}: must be between {lo} and {hi}")
        out[k] = v
    return out


def check_text(name, v, limit):
    if v in (None, ""):
        return ""
    if not isinstance(v, str) or len(v) > limit:
        raise ValueError(f"{name}: text up to {limit} characters")
    if '"""' in v:  # a Modelfile can't express it, and the page offers the Modelfile for copying
        raise ValueError(f'{name}: may not contain """')
    return v


def modelfile(base, params, system="", template=""):
    """The Modelfile equivalent of a create request, for preview and copying."""
    lines = [f"FROM {base}"]
    for k, v in params.items():
        for s in (v if k == "stop" else [v]):
            lines.append(f"PARAMETER {k} {json.dumps(s) if k == 'stop' else v}")
    if system:
        lines.append(f'SYSTEM """{system}"""')
    if template:
        lines.append(f'TEMPLATE """{template}"""')
    return "\n".join(lines) + "\n"


def arch_numbers(model_info):
    """(layers, kv_heads, head_dim, native_ctx) from /api/show model_info, or None if it lacks them."""
    arch = model_info.get("general.architecture", "")
    g = lambda k: model_info.get(f"{arch}.{k}")  # noqa: E731
    layers, heads, kv, emb = g("block_count"), g("attention.head_count"), g("attention.head_count_kv"), g("embedding_length")
    if not all(isinstance(x, int) and x > 0 for x in (layers, heads, emb)):
        return None
    kv = kv if isinstance(kv, int) and kv > 0 else heads
    head_dim = g("attention.key_length") or emb // heads
    return layers, kv, head_dim, g("context_length")


def kv_cache_bytes(model_info, num_ctx, cache="f16"):
    """KV cache = 2 (K and V) x layers x kv_heads x head_dim x context x bytes per value."""
    a = arch_numbers(model_info)
    if not a:
        return None
    layers, kv, head_dim, _ = a
    return int(2 * layers * kv * head_dim * num_ctx * KV_BYTES[cache])


def estimate(weights_bytes, model_info, num_ctx, cache="f16", free_bytes=None):
    """Weights + KV cache + 10 % overhead, and a verdict against free GPU memory."""
    kv = kv_cache_bytes(model_info, num_ctx, cache)
    total = int((weights_bytes + (kv or 0)) * 1.10)
    verdict = None
    if free_bytes is not None:
        verdict = "fits" if total <= free_bytes * 0.9 else "tight" if total <= free_bytes else "spills"
    return {"weights": weights_bytes, "kv_cache": kv, "total": total, "free": free_bytes, "verdict": verdict}


# ---------------------------------------------------------------- GGUF files as a base
_FIXED = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}  # GGUF value types


def gguf_info(f):
    """Scalar metadata (architecture, layers, heads, context...) from an open GGUF file's header, like /api/show model_info."""
    rd = lambda fmt: struct.unpack("<" + fmt, f.read(struct.calcsize(fmt)))[0]  # noqa: E731

    def text(limit):
        n = rd("Q")
        if n > limit:
            raise ValueError("GGUF: string too long")
        return f.read(n).decode("utf-8", "replace")

    def value(t):
        if t in _FIXED:
            return rd(_FIXED[t])
        if t == 8:
            return text(1 << 24)
        if t == 9:  # arrays (tokenizer vocab...) are skipped, not kept
            et, n = rd("I"), rd("Q")
            if et in _FIXED:
                f.seek(n * struct.calcsize(_FIXED[et]), 1)
            else:
                for _ in range(n):
                    value(et)
            return None
        raise ValueError(f"GGUF: unknown value type {t}")

    if f.read(4) != b"GGUF":
        raise ValueError("not a GGUF file")
    if rd("I") not in (2, 3):
        raise ValueError("unsupported GGUF version")
    rd("Q")  # tensor count
    n = rd("Q")
    if n > 100000:
        raise ValueError("GGUF: too many keys")
    info = {}
    for _ in range(n):
        k = text(1024)
        v = value(rd("I"))
        if isinstance(v, (int, float, str)) and len(str(v)) < 200:
            info[k] = v
    return info


SPLIT = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.I)


def base_reason(item):
    """None if Ollama can build a variant from this inventory item, else why not (shown greyed out in the list)."""
    if item.get("source") == "Ollama":
        return None
    p = item.get("path", "").lower()
    if p.endswith(".gguf"):
        if "mmproj" in os.path.basename(p):
            return "vision projector, needs its language model"
        if SPLIT.search(p):
            return "split GGUF part: merge it first"
        return None
    if item.get("source") == "Hugging Face" or p.endswith(".safetensors"):
        return "Hugging Face weights: only Ollama models and GGUF files can be a base"
    return f"{item.get('kind') or 'this format'} runs outside Ollama"
