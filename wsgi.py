"""Single-command local entrypoint (RUNT-06).

    python wsgi.py

Serves the app on http://127.0.0.1:5000 via Waitress (threaded WSGI, ONE
process — the single-process invariant the owner's local-run contract
mandates; no Docker, no gunicorn). The app runs in live mode only: fill
LLM_MODEL, LLM_API_KEY and TAVILY_API_KEY in `.env` before starting a
research. The scheduler starts in the same process.

Logs: ``logs/app/app.log`` (rotating, timestamped) and the console. Override
the folder with ``MERIDIAN_LOG_DIR``. ``tools/start_local.ps1`` starts this
entrypoint together with the webhook receiver and keeps the raw console
output in the same folder.
"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app import create_app

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def configure_logging() -> Path:
    """File + console logging for the app process; returns the log file path."""
    log_dir = Path(os.environ.get("MERIDIAN_LOG_DIR", "logs/app"))
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "app.log"

    formatter = logging.Formatter(LOG_FORMAT)
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    has_file = any(isinstance(handler, logging.FileHandler) for handler in root.handlers)
    if not has_file:
        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=5_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    if not any(type(handler) is logging.StreamHandler for handler in root.handlers):
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)

    logging.getLogger("waitress").setLevel(logging.INFO)
    return log_file


def main() -> int:
    log_file = configure_logging()
    logger = logging.getLogger("meridian")
    port = int(os.environ.get("PORT", "5000"))
    host = os.environ.get("HOST", "127.0.0.1")

    app = create_app()
    app.config["SCHEDULE_SERVICE"].start()
    logger.info("Meridian Search em http://%s:%s (Ctrl+C para encerrar)", host, port)
    logger.info("Log da aplicação: %s", log_file)
    try:
        from waitress import serve

        serve(app, host=host, port=port, threads=8)
    except KeyboardInterrupt:
        logger.info("Encerrando Meridian Search (Ctrl+C)")
    finally:
        app.config["SCHEDULE_SERVICE"].shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
