# API (implemented)

JSON API at `/api/v1`. `APP_TOKEN` is optional. When it is defined in `.env`,
every API route (including `GET /api/v1/health`) and every browser write
requires it. A browser can authenticate once by opening any page with
`?token=...` or by pressing **Autenticar este navegador** on `/settings`. The
signed session then remembers the token. API clients send `X-App-Token`.
Writes also need the session CSRF token (`csrf_token` field or
`X-CSRF-Token` header). See [security.md](security.md).

## Endpoints

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/v1/health` | Service health: mode (always `live`), `live_ready`/`live_reason` (configuration complete or what is missing), daily limit and remaining calls. Never touches providers. |
| GET | `/api/v1/csrf` | Returns the session CSRF token for JSON clients. |
| POST | `/api/v1/runs` | Creates the run. JSON body: `topic`, `style` (`blog`/`technical`/`executive`), `mode` (`parallel`/`eco`), `language`, `include_images`, `profile` (`normal`/`live-test`). Returns `202` with the run, or `400` with the reason when the model, the LLM key, or the credentials required by the selected search provider are missing. |
| GET | `/api/v1/runs` | Lists runs. Accepts `?q=` to search by topic. |
| GET | `/api/v1/runs/<id>` | Detailed state: run, events, and artifacts present in the folder. |
| GET | `/api/v1/runs/<id>/report` | Returns `report.html` with the report's own CSP. |
| POST | `/api/v1/runs/<id>/cancel` | Cooperative cancellation. Sets the flag; agents stop between stages. |
| GET | `/api/v1/runs/<id>/events?after=<seq>` | Persisted events after the cursor (polling fallback for SSE). |

Errors are JSON with a direct pt-BR message that says what happened and what to
do:

```json
{"error": "Informe um tema para a pesquisa."}
```

The message above means "Provide a topic for the research."

## Real-time events (SSE)

`GET /runs/<id>/events` is a `text/event-stream` route outside `/api/v1`.
Every public stage transition of the pipeline emits a `progress` event:

```json
{"run_id": "...", "seq": 7, "stage": "scope", "state": "done",
 "message": null, "counters": {"rounds": 0, "queries": 0, "urls": 0, "calls": 1},
 "ts": 1764255000.0}
```

SQLite is the source of truth (`events` table, written by `JobRunner`), so the
stream survives a page reload. The client can resume from the last received
`seq` with `?after=<seq>`. The stream sends `event: done` when the run reaches a
terminal state. The browser uses `EventSource` with automatic reconnection and
falls back to polling `/api/v1/runs/<id>/events` every 2 s if the stream drops.

## Webhook (optional)

The completion webhook is `integrations.webhook_url` in `meridian.json`, edited
at `/settings`. When no valid `meridian.json` exists, the legacy `WEBHOOK_URL`
variable from `.env` is still honored. When a run reaches a terminal state,
`JobRunner` POSTs JSON to that URL:

```json
{"run_id": "...", "status": "completed", "topic": "...", "style": "blog",
 "mode": "parallel", "language": "pt-BR", "partial_reason": null}
```

Delivery is best effort with a 5 s timeout. A webhook failure is swallowed and
never changes the run. There is no retry and no queue (OUT-03).

### Test from the settings page

`POST /settings/test-webhook` sends a test payload to the URL typed in the form
without saving the form. The URL must start with `http://` or `https://` and
include a host. The result appears as a flash message, and the local receiver
writes the payload to `logs/webhook/`.

### Local receiver for testing

`tools/webhook_receiver.py` is a stdlib-only receiver. It listens on
`127.0.0.1:5001/webhook` by default, writes one summary line plus the compact
JSON payload to `logs/webhook/webhook-YYYY-MM-DD.log`, and replies
`200 {"ok": true}`. Invalid JSON gets 400, an unknown path gets 404, and a
payload above 2 MB gets 413. `GET /health` returns the receiver status and the
log path.

Options: `--host`, `--port`, `--path`, `--log-dir`, `--verbose`.

```powershell
# receiver only
.venv\Scripts\python.exe tools\webhook_receiver.py --port 5001 --log-dir logs\webhook

# app and receiver together, with separate log folders
powershell -ExecutionPolicy Bypass -File tools\start_local.ps1
```

Set `integrations.webhook_url` in `/settings` to
`http://127.0.0.1:5001/webhook`. You can also send a payload without spending
API quota:

```powershell
Invoke-RestMethod -Uri http://127.0.0.1:5001/webhook -Method Post `
  -ContentType 'application/json' `
  -Body '{"run_id":"teste","status":"completed","topic":"energia solar"}'
```

Keep the receiver on loopback. It has no authentication, so it is a local
debugging tool. For a real integration, point the webhook at your own HTTPS
endpoint.

## Configuration routes (browser)

| Method | Route | Purpose |
|---|---|---|
| GET/POST | `/settings` | Read and write `meridian.json` (CSRF-protected form, schema-validated, atomic save). |
| GET | `/settings/raw` | Download the current file. |
| POST | `/settings/reset` | Delete the file and return to defaults. |
| POST | `/settings/test-webhook` | Send a test payload without saving the form. |
| POST | `/auth/local` | Mark this browser session as authenticated with the `APP_TOKEN` from `.env`. Loopback clients only, still CSRF-protected. The token value is never sent to the page. |

Secrets are variable names only. See [meridian-json.md](meridian-json.md).

## Hard rules (what the API does NOT do)

- **No generic model CRUD**: the API exposes the research domain (runs), not
  databases.
- **No complex authentication**: optional `APP_TOKEN` is the only route secret.
  LLM and search keys never leave `.env`.
- **No hidden network calls**: all endpoints serve local data. `/health` never
  touches external providers.
