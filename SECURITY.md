# Security

## Reporting a problem

Please use GitHub's **private vulnerability reporting** on this repository (Security tab → "Report a vulnerability"). Do not open a public issue for a security problem.

## Design

Model Hub can delete models, move files to the Trash and stop processes on your machine, and it has no login. Its protections:

| Risk | Protection |
|---|---|
| Other machines on the network | Listens on `127.0.0.1` only; any other address is refused unless `MH_ALLOW_REMOTE=1` is set on purpose |
| A web page in your browser calling it (CSRF) | POST requests from another origin are refused (`Origin` check), and must be `application/json` |
| DNS rebinding (a site pointing its own name at 127.0.0.1) | The `Host` header must be `127.0.0.1`, `localhost` or `[::1]` on the right port (or listed in `MH_ALLOWED_HOSTS`) |
| A web page reading data or using your models through the proxy | The proxy refuses a foreign `Origin` and checks the `Host` header too (callers from containers add their host name to `MH_ALLOWED_HOSTS`); chunked request bodies and hop-by-hop headers are refused or dropped |
| Other sites making the hub do heavy work (hashing gigabytes) | GET requests marked `Sec-Fetch-Site: cross-site` / `same-site` or with a foreign `Origin` are refused |
| A hostile or fake Ollama | Token counts from the backend are forced to plain numbers before they are stored, and every value is escaped when shown |
| Command or option injection | Commands run as argument lists without a shell; model names must match `^[A-Za-z0-9_][\w.\-/:@]{0,199}$` (never start with `-`) |
| Deleting the wrong files | Only a model the inventory lists can be moved, only to the freedesktop Trash (restorable), only from inside the scanned folders, never from `MH_EXCLUDE`; `..` and symlinks are resolved first, and Hugging Face files are only taken from inside the cache (a symlink pointing out of it is never followed) |
| Killing the wrong processes | Only LM Studio's own headless service (and its orphaned helpers) under `MH_LMS_APP_DIR`, which must be an absolute folder below `/` |
| Huge requests | Dashboard requests are capped at 1 MB, proxied model requests at 64 MB |
| Clickjacking, content sniffing | `X-Frame-Options: DENY`, `frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, a same-origin Content-Security-Policy |
| Docker | Runs as your own user, all capabilities dropped, `no-new-privileges`, read-only root filesystem |

The Docker compose file deliberately uses host networking, the host process list, your home folder and AppArmor unconfined: Model Hub needs them to see your models, name the apps that call the proxy and stop LM Studio's service. With all capabilities dropped it can still only reach processes of your own user, but that includes reading their command lines and environment variables (`/proc/<pid>/environ`), so the container is as trusted as any program you run yourself. Run it only on a machine you trust.

Known limit: the dashboard is one HTML page with inline script, so its Content-Security-Policy allows `'unsafe-inline'`; every value is escaped before it is inserted, but moving the script into its own file would make the policy stricter.

## Static analysis

Before each release the code is scanned with [TestForge](https://testforge.run) (report in `docs/testforge-report.json`) and reviewed by hand; the 1.0.0 review and its fixes are in `docs/security-review-1.0.0.md`. The tests in `tests/` cover each protection above, several against a running server.
