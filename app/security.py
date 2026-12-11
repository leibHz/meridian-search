"""Security posture for the local Flask app (APP-09/APP-10).

Local personal tool, bound to 127.0.0.1 — but the posture is still closed:

- CSRF: every browser write (form POST) carries a per-session signed token;
  the token is also accepted as `X-CSRF-Token` so the JSON API can be used
  from the same origin without weakening form protection.
- APP_TOKEN: when configured, every write route and every /api/v1 route
  requires the token (header `X-App-Token` or `?token=`).
- Path confinement: downloads resolve only inside `data/runs/<id>/` with a
  strict run-id shape and an allow-list of artifact names — nothing outside
  the run folder can ever be served.
- Security headers on every response; the report page replaces the default
  CSP with its own (inline system-generated scripts/styles, https:/data:
  images, no forms, no frames).
- Rate limit on run-creating routes: a small in-memory sliding window per
  client (one process, one owner — no Redis, no new dependency).
"""

from __future__ import annotations

import hmac
import hashlib
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path

from flask import request, session

RUN_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}")

# Artifacts a browser may download from a run folder (allow-list, never a
# free-form path).
DOWNLOADABLE = frozenset(
    {
        "report.html",
        "report.pdf",
        "report.docx",
        "report.md",
        "article.md",
        "sources.json",
        "plan.json",
        "trace.json",
    }
)

DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: https:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

# The report is a self-contained system-generated document: inline CSS/JS are
# the document itself, images are data:/https:, and it has no forms.
REPORT_CSP = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "img-src data: https:; "
    "font-src 'self'; "
    "connect-src 'none'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def get_csrf_token() -> str:
    """Return the per-session CSRF token, creating it on first use."""
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["csrf_token"] = token
    return token


def validate_csrf() -> bool:
    """Constant-time check of the form/header token against the session."""
    session_token = session.get("csrf_token")
    if not session_token:
        return False
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
    return bool(sent) and hmac.compare_digest(str(session_token), str(sent))


def _token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def remember_app_token(settings) -> None:
    """Mark this browser session as authenticated (server-side, no token echo)."""
    expected = getattr(settings, "app_token", "") or ""
    if expected:
        session["app_token_fingerprint"] = _token_fingerprint(expected)


def app_token_authenticated(settings) -> bool:
    """True when this browser session already proved the APP_TOKEN."""
    expected = getattr(settings, "app_token", "") or ""
    if not expected:
        return True
    stored = session.get("app_token_fingerprint")
    return bool(stored) and hmac.compare_digest(
        str(stored), _token_fingerprint(expected)
    )


def app_token_valid(settings) -> bool:
    """True when APP_TOKEN is unset, the session is authenticated, or the
    request presents the right token.

    A valid token (header ``X-App-Token`` or ``?token=``) is remembered in
    the signed session, so the browser UI keeps working without repeating
    the query string on every link and form.
    """
    expected = getattr(settings, "app_token", "") or ""
    if not expected:
        return True
    if app_token_authenticated(settings):
        return True
    sent = request.headers.get("X-App-Token") or request.args.get("token") or ""
    if sent and hmac.compare_digest(expected, str(sent)):
        remember_app_token(settings)
        return True
    return False


def is_write_request() -> bool:
    return request.method in ("POST", "PUT", "PATCH", "DELETE")


def confined_run_dir(data_root: Path, run_id: str) -> Path:
    """Resolve `data_root/runs/<run_id>` or raise (path confinement)."""
    if not RUN_ID_RE.fullmatch(str(run_id)):
        raise ValueError("id de execução inválido")
    runs_root = (Path(data_root) / "runs").resolve()
    candidate = (runs_root / run_id).resolve()
    if candidate.parent != runs_root:
        raise ValueError("id de execução fora da pasta de runs")
    return candidate


def safe_download_name(name: str) -> str:
    """Allow-list a downloadable artifact name (never a path)."""
    if name not in DOWNLOADABLE:
        raise ValueError("artefato não disponível para download")
    return name


class AppRateLimiter:
    """In-memory sliding-window limiter (single-process local app)."""

    def __init__(self, *, limit: int = 10, window: int = 60) -> None:
        self.limit = int(limit)
        self.window = int(window)
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and now - bucket[0] > self.window:
                bucket.popleft()
            if len(bucket) >= self.limit:
                return False
            bucket.append(now)
            return True

    def retry_after(self, key: str) -> int:
        with self._lock:
            bucket = self._hits.get(key)
            if not bucket:
                return 1
            return max(1, int(self.window - (time.monotonic() - bucket[0])) + 1)
