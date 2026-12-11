"""Live end-to-end pipeline contracts (real LLM + real Tavily).

One real research run backs the assertions below. The suite is marked
`live` at module level and is skipped automatically when `LLM_MODEL`,
`LLM_API_KEY` or `TAVILY_API_KEY` is missing.

This file replaces the former fixture-scenario suites (scope/plan/interview/
researcher/reviewer/writer/skeleton): with scripted transcripts gone, the
only honest way to exercise those stages is against the real providers.
"""

from __future__ import annotations

import json
import re

import pytest

from app.pipeline import PipelineRunner
from services.citations import verify

pytestmark = pytest.mark.live

STAGES = (
    "scope",
    "interview",
    "plan",
    "round",
    "review",
    "write",
    "polish",
    "verify",
    "export",
)


@pytest.fixture(scope="module")
def live_run(tmp_path_factory, live_settings):
    """One real run shared by the module (cost control: a single execution)."""
    root = tmp_path_factory.mktemp("live-run")
    runner = PipelineRunner(settings=live_settings, data_root=root / "data")
    ctx = runner.run(topic="energia solar residencial no Brasil", style="blog")
    return ctx, runner


def _events(ctx) -> list[dict]:
    return [
        json.loads(line)
        for line in (ctx.run_dir / "trace.json").read_text(encoding="utf-8").splitlines()
    ]


def test_live_run_completes_and_records_every_stage(live_run) -> None:
    ctx, _runner = live_run
    assert ctx.briefing is not None
    assert ctx.plan is not None
    assert ctx.review is not None
    assert ctx.notes  # at least one researched note
    events = _events(ctx)
    seen = {event["stage"] for event in events}
    assert set(STAGES) <= seen
    assert not any("stage pending implementation" in (e.get("warning") or "") for e in events)


def test_live_run_writes_the_artifact_set(live_run) -> None:
    ctx, _runner = live_run
    for name in (
        "trace.json",
        "sources.json",
        "plan.json",
        "article.md",
        "report.html",
        "report.md",
        "report.docx",
    ):
        assert (ctx.run_dir / name).is_file(), name
    # PDF may legitimately degrade when Pango is unavailable on the host;
    # in that case the export event carries the typed failure status.
    if not (ctx.run_dir / "report.pdf").is_file():
        export_event = next(e for e in _events(ctx) if e["stage"] == "export")
        assert "pdf=falhou" in export_event["model"]


def test_live_sources_are_stable_registry_rows(live_run) -> None:
    ctx, _runner = live_run
    sources = json.loads((ctx.run_dir / "sources.json").read_text(encoding="utf-8"))
    assert sources
    assert [source["id"] for source in sources] == [
        f"S{index}" for index in range(1, len(sources) + 1)
    ]
    for source in sources:
        assert source["url"].startswith(("http://", "https://"))
        assert source["normalized"].startswith(("http://", "https://"))
        assert "#" not in source["normalized"]  # fragments stripped at intake


def test_live_article_citations_are_all_registry_backed(live_run) -> None:
    ctx, _runner = live_run
    article = (ctx.run_dir / "article.md").read_text(encoding="utf-8")
    audit = verify(article, ctx.registry)
    assert audit.invalid_occurrences == ()
    assert audit.valid_occurrences  # the writer cites real sources
    assert article.count("## Referências") == 1


def test_live_report_is_self_contained(live_run) -> None:
    ctx, _runner = live_run
    html = (ctx.run_dir / "report.html").read_text(encoding="utf-8")
    assert '<html lang="pt-BR">' in html
    assert "<style>" in html
    assert not re.search(r"<script[^>]+src\s*=", html, flags=re.IGNORECASE)


def test_live_budget_counters_stay_within_the_daily_limit(live_run, live_settings) -> None:
    from contextlib import closing

    from app.db import connect

    ctx, _runner = live_run
    with closing(connect(ctx.run_dir.parent.parent / "app.db")) as connection:
        row = connection.execute(
            "SELECT COALESCE(SUM(llm_calls), 0), COALESCE(SUM(search_calls), 0) FROM counters"
        ).fetchone()
    llm_calls, search_calls = int(row[0]), int(row[1])
    assert llm_calls <= live_settings.daily_llm_call_limit
    assert search_calls >= 1


def test_live_plan_has_at_least_one_section(live_run) -> None:
    ctx, _runner = live_run
    plan = json.loads((ctx.run_dir / "plan.json").read_text(encoding="utf-8"))
    assert plan["outline"]["sections"]
    assert all(section["title"].strip() for section in plan["outline"]["sections"])
