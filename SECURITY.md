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
| A web page using your local models through the proxy | The proxy refuses requests with a foreign `Origin` |
| Command or option injection | Commands run as argument lists without a shell; model names must match `^[A-Za-z0-9_][\w.\-/:@]{0,199}$` (never start with `-`) |
| Deleting the wrong files | Files are only moved to the freedesktop Trash (restorable), only from inside the scanned folders, never from `MH_EXCLUDE`; `..` and symlinks are resolved first |
| Huge requests | Dashboard requests are capped at 1 MB, proxied model requests at 64 MB |
| Clickjacking, content sniffing | `X-Frame-Options: DENY`, `frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, a same-origin Content-Security-Policy |
| Docker | Runs as your own user, all capabilities dropped, `no-new-privileges`, read-only root filesystem |

The Docker compose file deliberately uses host networking, the host process list and your home folder: Model Hub needs them to see your models and runtimes. Run it only on a machine you trust.

## Static analysis

The code is scanned with [TestForge](https://testforge.run) before each release; the latest report and how each finding was handled are in `docs/`.
