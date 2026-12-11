"""Shared Flask test helpers (Phase 4 E2E).

The app now builds the real (live) providers exactly as in production. Tests
that submit a run therefore need real credentials and are marked `live`;
tests that only exercise routing/security keep working without them.
"""

from __future__ import annotations

import re
from pathlib import Path

from app import create_app
from app.config import Settings


def make_app(tmp_path: Path, **overrides):
    """App with a temp data root and synchronous jobs.

    `live=True` reads the real `.env`/environment (used by live tests);
    the default is a hermetic, unconfigured Settings so refusal-path tests
    never depend on the host configuration.
    """
    live = overrides.pop("live", False)
    settings = overrides.pop(
        "settings", Settings() if live else Settings(_env_file=None)
    )
    synchronous = overrides.pop("synchronous", True)
    return create_app(
        settings=settings,
        data_root=tmp_path / "data",
        db_path=tmp_path / "data" / "app.db",
        config_root=overrides.pop("config_root", tmp_path),
        synchronous=synchronous,
        **overrides,
    )


def csrf_from(client) -> str:
    """Fetch the home page and extract the per-session CSRF token."""
    response = client.get("/")
    assert response.status_code == 200
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.get_data(as_text=True))
    assert match, "CSRF token missing from the home form"
    return match.group(1)


def create_run(client, *, topic: str = "energia solar no Brasil", style: str = "blog", mode: str = "parallel", profile: str = "normal") -> str:
    """Submit a run through the form and return its id."""
    token = csrf_from(client)
    response = client.post(
        "/runs",
        data={
            "csrf_token": token,
            "topic": topic,
            "style": style,
            "mode": mode,
            "language": "pt-BR",
            "include_images": "yes",
            "profile": profile,
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.get_data(as_text=True)[:300]
    return response.headers["Location"].rsplit("/", 1)[-1]
