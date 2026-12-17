# Web interface (`undo-ai ui`)

`undo-ai ui` opens a local web page for browsing checkpoints, changes and diffs, and for undo, redo and snap. It is a standard-library HTTP server with no network access beyond your own machine.

```bash
undo-ai ui                          # free port, opens the browser
undo-ai ui --no-open                # print the URL only
undo-ai ui --port 8765 --no-open    # fixed port (0 = any free port, the default)
```

Example output (from a real run):

```
undo-ai ui: http://127.0.0.1:33629/?t=<TOKEN>
Listening on 127.0.0.1:33629 only. Press Ctrl+C to stop.
```

Stop it with Ctrl+C. The project must already be initialized (`undo-ai init`).

## Security model

The UI changes files, so it is locked down. Each rule below was checked with requests against a running server.

| Rule | Behaviour |
|---|---|
| **Loopback only** | The server binds to `127.0.0.1`. Nothing else can reach it, including other machines on your network. |
| **Random token per start** | A new token (`secrets.token_urlsafe(32)`) is minted every time the server starts. It is never reused. |
| **Token in the URL, once** | Opening `/?t=TOKEN` sets an `HttpOnly; SameSite=Strict` cookie and redirects (HTTP 302) to the page without the token in the address bar. The cookie is named `undo_ai_<port>`. |
| **Token on every API call** | Requests need the cookie, or the header `X-Undo-Token`. Without them the answer is `403`. A wrong token is refused. |
| **Host check (DNS rebinding)** | `Host` must be `127.0.0.1:PORT` or `localhost:PORT`. Anything else gets `403` (checked with `Host: evil.example`). |
| **Origin and Fetch-Site check (CSRF)** | A foreign `Origin` header gets `403` (checked). `Sec-Fetch-Site` must be `same-origin` or `none` when present. |
| **Write requests are POST and JSON only** | Changing routes (`/api/undo`, `/api/redo`, `/api/snap`) reject GET with `405`, a non-JSON `Content-Type` with `415` (checked with `text/plain`), and bodies over 64 KB with `413`. |
| **Strict CSP** | Every response sends `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'`. No inline script or style runs. |
| **More headers** | `X-Content-Type-Options: nosniff` and `Cross-Origin-Resource-Policy: same-origin`. |
| **Same safety as the CLI** | Undo and redo from the page use the same repository logic as the CLI, so the safety checkpoint, re-verification before each write and reversible redo still apply. `/api/undo` and `/api/redo` default to `dry_run: true`. |

Read endpoints: `GET /api/log`, `/api/status`, `/api/changes`, `/api/diff`. Write endpoints: `POST /api/snap`, `/api/undo`, `/api/redo`.

## Things to know

- **Port in use.** A fixed `--port` that is already taken stops with a Python `OSError` traceback. Pick another port or use `--port 0`.
- **Do not share the URL.** The URL carries the token for this run. Anyone with it, on this machine, can use the page until you stop the server.
- **Not a remote dashboard.** Because the server only listens on loopback, you cannot open it from a phone or another computer. Use `undo-ai report` for a static HTML page you can share.
- **Keep it running only while needed.** Stopping the server invalidates the token.
