# Installation and local execution (Windows)

The owner's environment is local Windows with the **python launcher (`py`)**,
host Python 3.14.4, its own venv, and **no Docker** (owner amendment
2026-10-22). If a pin has no wheel for your Python and installation fails, the
documented contingency is to install Python 3.12 and recreate the venv. The
pins remain identical.

## 1. Create the venv

```powershell
python -m venv .venv
```

On the owner's host the installed launcher is `py`, so `py -m venv .venv` has
the same effect. Activate the venv and confirm the interpreter:

```powershell
.venv\Scripts\python.exe --version
```

## 2. Install dependencies with the exact pins

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip check
```

All entries in `requirements.txt` are pinned (`==`), except
`weasyprint>=70.0` (security floor). `pip check` must come out clean.

## 3. Configure secrets and settings

```powershell
Copy-Item .env.example .env
```

`.env` holds **secrets only**: API keys, `SECRET_KEY`, and the optional
`APP_TOKEN`. See `.env.example` for the list. Generate a `SECRET_KEY`:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Set `LLM_API_KEY` (required for every run) and the key of any search provider
you intend to use. Everything else, including models per stage, search
provider, limits, budget, language, and webhook, is configured in the browser
at `/settings`, which writes `meridian.json`. See
[meridian-json.md](meridian-json.md) for the full reference. The default search
provider is DuckDuckGo and needs no key.

If `APP_TOKEN` is set in `.env`, the browser must authenticate once. Open a page
with `?token=<value>` or press **Autenticar este navegador** on `/settings`.
After that the signed session remembers the token, so normal navigation and
form submissions work without the query string.

## 4. Run the tests

```powershell
.venv\Scripts\python.exe -m pytest
```

Unit tests run without keys. Tests marked `live` use the real providers and are
skipped automatically when the live configuration is incomplete. Run them only
when you intend to spend API quota.

## 5. Run it

The local entrypoint is **Waitress** (threaded WSGI, one process,
`127.0.0.1:5000`), with no Docker:

```powershell
.venv\Scripts\python.exe wsgi.py
```

Open <http://127.0.0.1:5000>. There is no demo report; the first research run is
live. `PORT` and `HOST` are optional environment variables. The scheduler starts
in the same process.

Headless mode is available for debugging:

```powershell
.venv\Scripts\python.exe -m app.cli "research topic" --style blog --mode parallel
```

Each run writes the complete manifest to `data/runs/<id>/`: `trace.json`,
`sources.json`, `plan.json`, `article.md`, `report.html`, `report.md`,
`report.docx`, and `report.pdf` when Pango is available.

## Local launcher and logs

`tools/start_local.ps1` starts the app and the webhook receiver as detached
processes, waits for both health checks, and records the PIDs in
`logs/pids.json`:

```powershell
powershell -ExecutionPolicy Bypass -File tools\start_local.ps1
```

Stop only the processes recorded in `logs/pids.json` with:

```powershell
powershell -ExecutionPolicy Bypass -File tools\stop_local.ps1
```

The launcher skips a service whose port is already in use, so it does not kill
unrelated processes. Logs are split by process:

| Process | Main log | Raw console |
|---|---|---|
| App | `logs/app/app.log` (rotating, 5 MB, 3 backups) | `logs/app/console.out.log` and `console.err.log` |
| Webhook | `logs/webhook/webhook-YYYY-MM-DD.log` | `logs/webhook/console.out.log` and `console.err.log` |

Set `MERIDIAN_LOG_DIR` to move the app log folder. The `logs/` directory is
git-ignored.

## Completion webhook

The receiver is a stdlib-only script:

```powershell
.venv\Scripts\python.exe tools\webhook_receiver.py --port 5001 --log-dir logs\webhook
```

It answers `GET /health`, logs each POST as one summary line plus compact JSON,
and rejects invalid JSON (400), unknown paths (404), and payloads above 2 MB
(413). Set `integrations.webhook_url` in `/settings` to
`http://127.0.0.1:5001/webhook`. Use **Testar webhook** on the same page to send
a test payload without saving the form. The receiver is a local debugging tool
with no authentication; keep it on loopback.

## WeasyPrint (Pango) on Windows

The PDF uses WeasyPrint, which needs the Pango/GTK DLLs. Without them the PDF
**does not break the run**. The PDF degrades with a clear message and
print-sheet instructions while HTML, Markdown, and DOCX keep working.

MSYS2 option (GTK3 runtime):

1. Install [MSYS2](https://www.msys2.org/) and the runtime:
   `pacman -S mingw-w64-ucrt-x86_64-gtk3`
2. Point the variable to the DLL folder:

```powershell
$env:WEASYPRINT_DLL_DIRECTORIES = "C:\msys64\ucrt64\bin"
```

Persist it in `.env` or the system user environment for continuous use, then
validate with
`.venv\Scripts\python.exe -c "from weasyprint import HTML; print('ok')"`.
Validate with a run: `report.pdf` should appear in `data/runs/<id>/`. Without
Pango, the `export` stage logs the warning and the menu shows "PDF
indisponível" [PDF unavailable]. HTML, Markdown, and DOCX continue to be
generated: documented degradation, never a crash.

## POSIX parity (reference)

On Linux or macOS the equivalents below apply to `weasyprint` (Pango via the
system package):

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # edit SECRET_KEY
apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0  # Debian/Ubuntu
pytest   # unit tests; live tests are skipped without keys
```

Docker still does not exist. The docker sections of the original prompt remain
as historical record; the owner discarded container packaging.
