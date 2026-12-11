# SearXNG: local instance without Docker

SearXNG is a self-hosted metasearch engine: it queries several engines and
returns results through a JSON API, with no API key. The app talks to it via
`search.searxng.base_url` in `/settings`.

## 1. Install from source (Windows, venv)

```powershell
git clone https://github.com/searxng/searxng.git
cd searxng
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 2. Configure

Copy `searx\settings.yml` to a writable location (for example `settings.yml`
in the repo root) and edit:

```yaml
use_default_settings: true

server:
  bind_address: "127.0.0.1"
  port: 8888
  secret_key: "troque-por-uma-chave-aleatoria"

search:
  # JSON output is required by the app; it is not enabled by default.
  formats:
    - html
    - json
```

Notes:

- `secret_key` is mandatory in recent versions; generate one with
  `python -c "import secrets; print(secrets.token_hex(32))"`.
- Keep it on `127.0.0.1`; a public SearXNG instance invites abuse.

## 3. Run

```powershell
$env:SEARXNG_SETTINGS_PATH = "$PWD\settings.yml"
.venv\Scripts\python.exe -m searx.webapp
```

Open <http://127.0.0.1:8888> to confirm it responds. A quick JSON check:

```powershell
Invoke-RestMethod 'http://127.0.0.1:8888/search?q=energia+solar&format=json'
```

## 4. Point the app at it

In **`/settings` → Busca**:

- Provedor ativo [active provider]: `searxng`
- SearXNG instance URL (`SearXNG: URL da instância`): `http://127.0.0.1:8888`

No key is needed. If the instance returns HTML instead of JSON, the app fails
with the typed "unexpected format" warning. That means `search.formats` is
missing `json` in `settings.yml`.
