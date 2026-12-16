# TestForge scan, release 1.2.0 (2026-12-16)

Full run `0e675975` (code-scan, security, unit, load, accessibility, chaos, mutation, predictive): 24 findings, 0 critical. Every finding was checked against the code:

| Finding (severity) | Verdict | Evidence |
|---|---|---|
| Unit test coverage 0 %, low coverage, low test-to-source ratio, mutation testing needs tests (high/medium) | False positive | `tests/test_server.py`: 52 unittest tests pass (`python3 -I -W error::ResourceWarning -m unittest discover -s tests`); TestForge does not detect `unittest` |
| No environment variable usage (medium) | False positive | 13 `MH_*` settings read through `env()` in `server.py` |
| No request timeout configuration (medium) | False positive | every outbound call passes `timeout=` (27 places) |
| ~500 concurrent users, no rate limiting, no caching, no DB pooling, no cluster, no compression, no web framework, no chaos endpoints (high/medium/low) | Not applicable | single-user tool on 127.0.0.1 only; requests are size-capped (1 MB dashboard, 64 MB proxy) |
| Path traversal in `video/record.mjs`, `video/mix.mjs` (low) | False positive | output folders are fixed paths inside the repo; the only argument is `--url`; developer scripts, never served |
| `innerHTML` from a non-literal value in `site/app.js` (low) | **Fixed** | the log demo now builds rows with `createElement` + `textContent`; re-scan `41424b86` no longer reports it |
| Accessibility 100/100 (info) | Pass | |

Playwright (playwright-cli 0.1.22, Chrome), same day:
- site: 6 pages × 1440/390 px × light/dark, no overflow, 0 console errors, 0 failed requests; reduced motion leaves nothing hidden; feature tiles follow the tour video;
- dashboard: 6 tabs × 1440/390 px × light/dark, no overflow, 0 errors; Configure lists every downloaded model, previews a GGUF base (`fits`); the theme choice survives a reload.
