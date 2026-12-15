# Security review, 1.0.0 (2026-12-14)

**TestForge** (Tier 1 static analysis): 0 critical, 0 high, 0 medium, 0 low security findings, OWASP coverage 80 %, supply chain 100 (no dependencies). Its analysers read 3 of the 8 files natively and found no endpoints in a standard-library `http.server` app, so the clean result was backed by a manual review.

**Manual review** (independent reviewer, code reading): no critical or high findings. Every finding was fixed and has a test:

| # | Severity | Finding | Fix |
|---|---|---|---|
| 1 | Medium | The proxy had no `Host` check, so DNS rebinding could read the model list through it | `Host` checked on the proxy too |
| 2 | Medium | A fake Ollama could store markup in token counts that the page showed unescaped | numbers forced to integers on the server; values escaped in the page |
| 3 | Low/medium | Trashing a Hugging Face model followed symlinks out of the cache | only files inside the cache are moved |
| 4 | Low | Any file under `~/.cache` or `~/.local/share` could be trashed | only models listed in the inventory |
| 5 | Low | Cross-site GETs could make the hub hash large files | `Sec-Fetch-Site` and `Origin` checked on GET |
| 6 | Low | Chunked requests could hang a proxy thread; hop-by-hop headers were forwarded | 411 for chunked bodies; hop-by-hop headers dropped |
| 7 | Low | A bad `MH_LMS_APP_DIR` (e.g. `/`) would widen the process match | refused at start |
| 8 | Low | Settings were written in place | atomic write |
| info | — | Content-Type matched as a substring; tables and caches grew without limit; compose fell back to uid 1000 | exact media type; 90-day pruning and caps; `MH_UID`/`MH_GID` required |

Documented rather than changed: the Docker compose's deliberate host access (see SECURITY.md) and the dashboard's inline-script CSP.
