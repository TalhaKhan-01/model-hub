# Model Hub

**See, manage and track every local AI model on your machine.** One small dashboard for Ollama, LM Studio, the Hugging Face cache and every model file your projects downloaded, with live GPU and RAM, per-app usage, and a clean-up report.

- **Inventory**: every model on disk in one table: source, kind (LLM, speech-to-text, text-to-speech, embedding, upscaler, matting, image generation, ...), size, which project it belongs to, when it was last used.
- **Live monitor**: GPU memory, use, temperature and power (NVIDIA), RAM, processes on the GPU, and which models are loaded right now with their unload time; 24-hour charts.
- **Control**: load (with a keep-alive), unload, pull and delete Ollama models; load and unload in LM Studio and start or stop its background service.
- **GPU auto-manager** (opt-in): models load when an app calls them through the usage proxy; when one doesn't fit, the least recently used idle model is unloaded first. Idle models unload after a set time, pinned models stay, a model serving a call is never cut off, and after a heavy GPU job (a render, a training run) the guard's unloaded models come back once the GPU has stayed clear for 30 seconds. Every decision is logged.
- **Configure**: make your own variant of an installed Ollama model or a downloaded GGUF file (LM Studio, Hugging Face, any scanned folder; Model Hub imports it into Ollama). The Base list shows every downloaded model and says why the others (speech-to-text, ONNX, Hugging Face weights) cannot be a base. Set the context length, sampling, system prompt and stop words from a preset, see whether it will fit on your GPU before you create it, copy the Modelfile, and try it with a prompt (reply, tokens per second, share on the GPU).
- **Light and dark mode**: follows your system; the header button switches it and the choice is remembered. Colours and fonts match the project page.
- **Usage tracking**: a pass-through proxy in front of Ollama counts every call: model, calling app, tokens in and out, time and tokens per second.
- **Clean-up report**: identical copies (checked by SHA-256), models not read for a while and large models, with the space each frees. Files go to your system Trash, never straight to deletion.

Standard-library Python 3.10+, no pip packages, Linux. Runs on `127.0.0.1` only.

## Quick start

```bash
git clone <this repo> model-hub && cd model-hub
python3 server.py
# open http://127.0.0.1:8765
```

To count an app's model calls, point it at the proxy instead of Ollama:

```bash
# before: http://127.0.0.1:11434      after: http://127.0.0.1:8766
curl http://127.0.0.1:8766/api/generate -H 'X-Caller: my-app' -d '{"model":"qwen2.5-coder:7b","prompt":"hi"}'
```

`X-Caller` names the app; without it Model Hub finds the calling process and its working folder.

## Docker (full access)

The container sees the host the way the native app does: host network (so it reaches Ollama and serves on 127.0.0.1 only), the host's process list, your home folder at the same path, and LM Studio's app folder read-only. It runs as your own user with every Linux capability dropped and a read-only root filesystem.

```bash
MH_UID=$(id -u) MH_GID=$(id -g) docker compose up -d --build
```

With an NVIDIA GPU, install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) and add the GPU file:

```bash
MH_UID=$(id -u) MH_GID=$(id -g) docker compose -f compose.yaml -f compose.gpu.yaml up -d --build
```

Without it everything works except the GPU figures.

## Settings

Every setting is an environment variable.

| Variable | Default | What it does |
|---|---|---|
| `MH_HOST` | `127.0.0.1` | Address to listen on. Anything other than loopback is refused unless `MH_ALLOW_REMOTE=1` |
| `MH_ALLOW_REMOTE` | unset | `1` allows a non-loopback `MH_HOST`. Model Hub has no login: only do this behind a reverse proxy with authentication |
| `MH_ALLOWED_HOSTS` | unset | Extra `Host`/`Origin` values to accept (comma-separated), e.g. the name of that reverse proxy |
| `MH_PORT` | `8765` | Dashboard and API |
| `MH_PROXY_PORT` | `8766` | Ollama usage proxy |
| `MH_OLLAMA_URL` | `http://127.0.0.1:11434` | Where Ollama listens |
| `MH_OLLAMA_START_CMD`, `MH_OLLAMA_STOP_CMD`, `MH_OLLAMA_RESTART_CMD` | unset | Commands (run without a shell) behind the Start / Stop / Restart buttons, e.g. `systemctl --user restart ollama`. No buttons when unset |
| `MH_LMS_BIN` | `~/.lmstudio/bin/lms` | LM Studio's command-line tool |
| `MH_LMS_APP_DIR` | `/opt/LM-Studio` | LM Studio's install folder (used to find and stop its headless service) |
| `MH_HF_HUB` | `$HF_HUB_CACHE` or `~/.cache/huggingface/hub` | Hugging Face cache |
| `MH_SCAN_ROOTS` | `~/.cache`, `~/.local/share`, `~/.lmstudio/models`, LM Studio's bundled models, Chrome's on-device model | Folders scanned for model files (separated by `:`) |
| `MH_EXTRA_ROOTS` | unset | More folders to scan, e.g. `~/code:~/projects` |
| `MH_EXCLUDE` | unset | Folders never scanned or trashed (separated by `:`) |
| `MH_DATA` | `./data` | Where the database, inventory and settings live |
| `XDG_DATA_HOME` | `~/.local/share` | Location of the Trash (`$XDG_DATA_HOME/Trash`) |

The Clean-up limits ("unused" after N days, "large" from N GB) are set on the Settings tab.

## How it works

- One Python process. A sampler reads `nvidia-smi` and `/proc` every 5 seconds and stores a sample every 30 seconds (kept 7 days) in SQLite.
- The inventory asks Ollama for its models, reads the Hugging Face cache and walks the scan roots for weight files (`.gguf .safetensors .onnx .pt .pth .ckpt .nemo .tflite`, and `.bin` from 100 MB). Rescan from the Models tab.
- LM Studio's `lms` tool starts its background service by itself, so Model Hub only calls it when that service already runs or when you click a button.
- The Configure tab's memory estimate is weights + context memory (2 × layers × KV heads × head size × context length × bytes per value, from Ollama's model metadata) + 10 %, against the GPU memory left after non-model GPU work. Variants are created through Ollama's `/api/create`; nothing is downloaded.
- The proxy streams every response straight through and reads the token counts from the last chunk.

## Security

Model Hub can delete models and stop processes, so it only listens on loopback, checks the `Host` header (against DNS rebinding), refuses requests from other web origins, validates every model name, runs commands without a shell, and only moves files to the Trash from inside the scanned folders. See [SECURITY.md](SECURITY.md) for the details and how to report a problem.

## Website

`site/` is the project page, served as plain static files (no build step on the host; set the host's root folder to `site`). Six pages: Home, Features, How it works, Install, Security, Changelog, plus `sitemap.xml`.

- **Edit the pages in `sitegen/`**, not in `site/`: `sitegen/pages/*.html` hold each page's content, `sitegen/layout.html` the shared header and footer. Then run `python3 -I sitegen/build.py`. It writes `site/<page>/index.html` and `site/sitemap.xml`, and fails if an internal link or `#anchor` is broken. The repository URL and the site address are at the top of `build.py`.
- **Look:** a bento grid in the app's palette (paper, ink, jade, amber; light and dark, following the system, with a toggle), Familjen Grotesk and JetBrains Mono (both OFL, in `site/fonts/`). The one wow moment: on Home, the tile for each feature lights up while the narrated tour shows it (the captions file's cue ids are mapped to `data-cue` on the tiles). The small looping demos run only while visible, and not at all with "reduce motion".
- **The hero tour** (`site/media/`). To re-record it: `python3 -I video/demo_seed.py <demo-home>` (a made-up model folder and usage), start the server with `HOME=<demo-home> MH_DATA=<demo-home>/data MH_EXTRA_ROOTS=<demo-home>/projects`, voice `video/script.json` with any TTS into `video/build/` (one WAV per scene plus `durations.json`), then `cd video && npm install && node record.mjs --url http://127.0.0.1:8765 && node mix.mjs`. The capture is deterministic (a virtual clock, one screenshot per 1/60 s), so it never judders.

## Development

```bash
python3 -I -m unittest discover -s tests
```

## Licence

[MIT](LICENSE)
