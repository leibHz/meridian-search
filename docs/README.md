# Documentation index

This index covers everything the owner asked to be documented (prompt §10).
Documentation is in **English**, code and names are in **English**, and the
product UI is in **pt-BR**. Literal UI strings quoted here stay in pt-BR, with
English glosses in brackets where useful.

The project follows a docs-first rule: documentation is delivered before the
application code that implements it. A feature is not complete until its docs
are updated in the same period.

## Files

1. [architecture.md](architecture.md): MVC layers, the pipeline, and the
   execution flow, with diagrams and a map of where each responsibility lives.
2. [decisions.md](decisions.md): architecture decision record (ADRs),
   including the owner's amendments from 2026-10-22.
3. [how-it-works.md](how-it-works.md): the full pipeline, from the typed topic
   to the exported report.
4. [llm-integration.md](llm-integration.md): reasoning, function calling, the
   tool loop, and the live model rule.
5. [live-test.md](live-test.md): step-by-step of the final live test, run by
   the owner, never by the build.
6. [cost-control.md](cost-control.md): budget, call limits, eco mode, and what
   happens when a limit is reached.
7. [report-design.md](report-design.md): anatomy of the self-contained visual
   report and of the PDF, DOCX, and Markdown outputs.
8. [api.md](api.md): JSON API contract (`/api/v1`), the SSE channel, the
   completion webhook, and the browser configuration routes.
9. [security.md](security.md): local security posture and the rules for
   untrusted web content.
10. [setup.md](setup.md): installation and local execution on Windows (venv,
    WeasyPrint/Pango), the launcher, logs, and webhook testing.
11. [meridian-json.md](meridian-json.md): configuration file reference, schema,
    secret resolution, and provider setup.
12. [searxng.md](searxng.md): run a local SearXNG instance without Docker.
13. [inspirations.md](inspirations.md): credits to inspiration sources and the
    originality statement.
