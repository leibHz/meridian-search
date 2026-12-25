"""Local webhook receiver for Meridian Search completion notifications.

Stdlib only, bound to 127.0.0.1:5001 by default. Start it in a second
terminal (or with ``tools/start_local.ps1``):

    python tools/webhook_receiver.py

Every POST to ``/webhook`` is logged (timestamped, JSON) to
``logs/webhook/webhook-YYYY-MM-DD.log`` and echoed to the console. Payloads
are answered with ``200 {"ok": true}``; invalid requests get an explicit
error so debugging does not require guessing.

The app's webhook delivery is best-effort: if this receiver is not running,
the run still completes normally (the failure is swallowed by design).
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HOST = "127.0.0.1"
PORT = 5001
PATH = "/webhook"
DEFAULT_LOG_DIR = Path("logs") / "webhook"
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024


def _timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class WebhookLog:
    """Daily append-only log file plus console echo. Logging never raises."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self.directory / f"webhook-{datetime.now():%Y-%m-%d}.log"

    def write(self, level: str, message: str) -> None:
        line = f"{_timestamp()} {level:<7} {message}"
        with self._lock:
            try:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except OSError as error:  # pragma: no cover — disk failure path
                print(f"[webhook] erro ao gravar log: {error}", file=sys.stderr, flush=True)
        print(line, flush=True)


def _send_json(handler: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def make_handler(log: WebhookLog, webhook_path: str, verbose: bool):
    """Handler bound to one log sink and one webhook path."""

    class WebhookHandler(BaseHTTPRequestHandler):
        server_version = "MeridianWebhook/1.1"

        def _route(self) -> str:
            return urlsplit(self.path).path

        def do_GET(self) -> None:  # noqa: N802 — stdlib handler naming
            route = self._route()
            if route in ("/", "/health"):
                _send_json(
                    self,
                    200,
                    {
                        "ok": True,
                        "service": "meridian-webhook",
                        "webhook_path": webhook_path,
                        "log_file": str(log.path),
                    },
                )
                return
            log.write("WARN", f"GET {route} — rota desconhecida (404)")
            _send_json(self, 404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802 — stdlib handler naming
            route = self._route()
            client = self.client_address[0] if self.client_address else "?"
            if route != webhook_path:
                log.write("WARN", f"POST {route} de {client} — rota desconhecida (404)")
                _send_json(self, 404, {"ok": False, "error": "not found"})
                return

            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > MAX_PAYLOAD_BYTES:
                log.write("WARN", f"POST {route} de {client} — payload {length} B excede o limite")
                _send_json(self, 413, {"ok": False, "error": "payload too large"})
                return
            raw = self.rfile.read(length) if length else b""
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                log.write("WARN", f"POST {route} de {client} — JSON inválido: {error}")
                _send_json(self, 400, {"ok": False, "error": "invalid JSON"})
                return

            compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            summary = ""
            if isinstance(payload, dict):
                parts = [
                    f"{key}={payload[key]}"
                    for key in ("run_id", "status", "event")
                    if key in payload
                ]
                summary = " " + " ".join(parts) if parts else ""
            log.write("INFO", f"POST {route} de {client}{summary}")
            log.write("INFO", f"payload {compact}")

            _send_json(
                self,
                200,
                {"ok": True, "received_at": _timestamp()},
            )

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            """Route stdlib access logs through our sink (only when verbose)."""
            if verbose:
                log.write("DEBUG", format % args)

    return WebhookHandler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Receptor local de webhooks do Meridian Search")
    parser.add_argument("--host", default=HOST, help=f"endereço de escuta (padrão: {HOST})")
    parser.add_argument("--port", type=int, default=PORT, help=f"porta (padrão: {PORT})")
    parser.add_argument("--path", default=PATH, help=f"caminho do webhook (padrão: {PATH})")
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=DEFAULT_LOG_DIR,
        help=f"pasta de logs (padrão: {DEFAULT_LOG_DIR})",
    )
    parser.add_argument("--verbose", action="store_true", help="registra cada requisição HTTP")
    args = parser.parse_args(argv)

    log = WebhookLog(args.log_dir)
    try:
        server = ThreadingHTTPServer(
            (args.host, args.port),
            make_handler(log, args.path, args.verbose),
        )
    except OSError as error:
        log.write("ERROR", f"não foi possível escutar em {args.host}:{args.port} — {error}")
        return 1

    log.write("INFO", f"webhook receiver ativo em http://{args.host}:{args.port}{args.path}")
    log.write("INFO", f"logs em {log.path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.write("INFO", "encerrando (Ctrl+C)")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
