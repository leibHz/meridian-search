"""Report rendering — the contract-faithful self-contained report (REPT-01..10).

Phase 3's core deliverable: one `report.html` built from the artifacts Phase 2
already persists (`article.md`, `sources.json`, `plan.json`, `trace.json`).

Assembly order is security-relevant (D-01): markdown → HTML body → `nh3`
sanitize (scripts, event handlers, `javascript:` stripped; `<details>`/
`<summary>` kept) → THEN the trusted shell (inline CSS, inline scroll-spy JS,
TOC, export menu, hero, stats) is assembled around it. The final document is
never re-sanitized — the only inline `<script>` is the repository's own
scroll-spy, and there is no external script and no `<form>` (contract §13.9).

Deterministic presentation decisions (D-03..D-06):

- anchors are generated in Python over the rendered `h2`/`h3`: pt-BR
  diacritics folded, spaces → hyphen, lowercase; on collision append `-2`,
  `-3`, … in document order — uniqueness comes from the generator, never
  from the title (D-04);
- the hero image comes from the registry (URLs the search actually returned,
  already normalized by `services/images.py`), preferring a local `data:` URI
  when bytes exist locally, else the registry `https:` URL (D-05). A load
  failure never breaks the page: the `alt` and caption remain;
- the three style presets differ only in density/emphasis/framing via
  `data-preset` CSS (D-06) — same layout, same tokens, same nine checks.

The renderer consumes `article.md` + `sources.json` VERBATIM: the citation
verifier already stripped invalid `[Sx]` and rebuilt references exclusively
from registry rows, so the superscript links inherit that guarantee.
"""

from __future__ import annotations

import base64
import hashlib
import html as html_module
import json
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import markdown
import nh3
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from services.presets import KNOWN_STYLES, UnknownStyleError

# Deterministic pt-BR strings (UI-SPEC locked copy — test-locked).
R_TITLE_LINE = "[NOME] · RELATÓRIO DE PESQUISA"
R_NO_SOURCES = "(nenhuma fonte registrada nesta execução)"
R_HERO_ALT = "Imagem de destaque da pesquisa"

_STATS_LABELS = {
    "duration": "DURAÇÃO",
    "rounds": "RODADAS",
    "queries": "CONSULTAS",
    "urls": "URLS ANALISADAS",
    "model": "MODELO",
    "provider": "PROVEDOR DE BUSCA",
}

# The only two icons this phase renders (contract §7, no emoji).
_ICON_DOWNLOAD = (
    '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" '
    'focusable="false" fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12"/>'
    '<path d="m7 10 5 5 5-5"/><path d="M5 21h14"/></svg>'
)
_ICON_ARROW = (
    '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" '
    'focusable="false" fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M7 17 17 7"/>'
    '<path d="M8 7h9v9"/></svg>'
)

_SCROLLSPY_JS = """
(function () {
  var links = Array.prototype.slice.call(document.querySelectorAll('.toc a'));
  if (!links.length || !('IntersectionObserver' in window)) { return; }
  var byId = {};
  links.forEach(function (link) {
    var href = link.getAttribute('href') || '';
    if (href.charAt(0) === '#') { byId[href.slice(1)] = link; }
  });
  var current = null;
  function setActive(link) {
    if (current === link) { return; }
    if (current) {
      current.classList.remove('is-active');
      current.removeAttribute('aria-current');
    }
    current = link;
    if (link) {
      link.classList.add('is-active');
      link.setAttribute('aria-current', 'true');
    }
  }
  var observer = new IntersectionObserver(function (entries) {
    entries.forEach(function (entry) {
      if (entry.isIntersecting) { setActive(byId[entry.target.id] || null); }
    });
  }, { root: null, rootMargin: '-20% 0px -70% 0px', threshold: 0 });
  var headings = document.querySelectorAll('.article h2[id], .article h3[id]');
  Array.prototype.forEach.call(headings, function (heading) {
    observer.observe(heading);
  });
})();
""".strip()

_ROOT = Path(__file__).resolve().parents[1]
_TEMPLATE_DIR = _ROOT / "app" / "templates"
_CSS_PATH = _ROOT / "app" / "static" / "report.css"


# ---------- statistics (D-12/D-13) ----------


@dataclass(frozen=True)
class ReportStats:
    """The six stats-bar measurements — real values only, never estimates.

    A field is `None` when it is not recoverable (an old run re-rendered from
    artifacts has no in-memory `analyzed_urls`): the cell is then OMITTED
    label-and-value, never rendered as `—`, `0` or an estimate (D-13).
    """

    duration_ms: int | None = None
    rounds: int | None = None
    queries: int | None = None
    urls_analyzed: int | None = None
    model: str | None = None
    search_provider: str | None = None

    def cells(self) -> list[dict[str, str]]:
        """Return only the recoverable cells, in the contract's fixed order."""
        cells: list[dict[str, str]] = []
        if self.duration_ms is not None:
            cells.append({"label": _STATS_LABELS["duration"], "value": format_duration(self.duration_ms)})
        if self.rounds is not None:
            cells.append({"label": _STATS_LABELS["rounds"], "value": str(self.rounds)})
        if self.queries is not None:
            cells.append({"label": _STATS_LABELS["queries"], "value": str(self.queries)})
        if self.urls_analyzed is not None:
            cells.append({"label": _STATS_LABELS["urls"], "value": str(self.urls_analyzed)})
        if self.model:
            cells.append({"label": _STATS_LABELS["model"], "value": self.model})
        if self.search_provider:
            cells.append({"label": _STATS_LABELS["provider"], "value": self.search_provider})
        return cells


def format_duration(duration_ms: int) -> str:
    """pt-BR duration: `12,4 s` under a minute, else `1 min 02 s`."""
    seconds = max(int(duration_ms), 0) / 1000
    if seconds < 60:
        return f"{seconds:.1f}".replace(".", ",") + " s"
    minutes = int(seconds // 60)
    rest = int(seconds % 60)
    return f"{minutes} min {rest:02d} s"


def read_trace_events(run_dir: Path) -> list[dict]:
    """Read every trace.json event (one JSON object per line)."""
    path = Path(run_dir) / "trace.json"
    if not path.is_file():
        return []
    events: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a torn last line never breaks the report
    return events


def build_stats(ctx, search_provider_name: str | None = None) -> ReportStats:
    """In-process snapshot from `RunContext` + the run's trace (D-12/D-13)."""
    events = read_trace_events(ctx.run_dir)
    duration_ms = sum(int(event.get("duration_ms") or 0) for event in events)
    rounds = 0
    queries = 0
    provider = search_provider_name
    for event in events:
        if event.get("stage") != "round":
            continue
        model = str(event.get("model") or "")
        if provider and model == provider:
            queries += 1
        elif not provider and model.endswith("Search"):
            queries += 1
        else:
            rounds += 1
    urls = len(getattr(ctx, "analyzed_urls", None) or [])
    model = str(getattr(ctx.settings, "llm_model", "") or "") or None
    return ReportStats(
        duration_ms=duration_ms,
        rounds=rounds,
        queries=queries,
        urls_analyzed=urls,
        model=model,
        search_provider=provider,
    )


def build_stats_from_artifacts(run_dir: Path) -> ReportStats:
    """Re-render snapshot for an old run: only what the artifacts carry.

    `analyzed_urls` lives only in memory during a run, so it is omitted here
    (D-13 — never estimated). Model/provider are recovered from trace events.
    """
    events = read_trace_events(run_dir)
    duration_ms = sum(int(event.get("duration_ms") or 0) for event in events)
    rounds = 0
    queries = 0
    provider: str | None = None
    model: str | None = None
    for event in events:
        stage = event.get("stage")
        event_model = str(event.get("model") or "")
        if stage == "round":
            if event_model.endswith("Search"):
                queries += 1
                provider = provider or event_model
            else:
                rounds += 1
                model = model or (event_model or None)
    return ReportStats(
        duration_ms=duration_ms,
        rounds=rounds,
        queries=queries,
        urls_analyzed=None,
        model=model,
        search_provider=provider,
    )


# ---------- article split (title / body / references) ----------


@dataclass
class ArticleParts:
    title: str
    body_markdown: str
    references_markdown: str


def split_article(text: str) -> ArticleParts:
    """Split `article.md` into title, body markdown and the references block.

    The h1 and the `## Referências` section are removed from the body: the
    title is rendered by the shell and the references are rebuilt from the
    registry (so `<li id="Sx">` anchors exist for the `[Sx]` links).
    """
    lines = (text or "").replace("\r\n", "\n").split("\n")
    title = ""
    body_start = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("# "):
            title = stripped[2:].strip()
            body_start = index + 1
            break
    body_lines = lines[body_start:]
    refs_index = None
    for index, line in enumerate(body_lines):
        if line.strip().lower() == "## referências":
            refs_index = index
            break
    if refs_index is None:
        return ArticleParts(title=title, body_markdown="\n".join(body_lines).strip(), references_markdown="")
    references = "\n".join(body_lines[refs_index + 1:]).strip()
    body = "\n".join(body_lines[:refs_index]).strip()
    return ArticleParts(title=title, body_markdown=body, references_markdown=references)


# ---------- deterministic anchors (D-04) ----------


def slugify(text: str) -> str:
    """Fold pt-BR diacritics, lowercase, spaces → hyphen, drop the rest."""
    folded = unicodedata.normalize("NFKD", text or "")
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    folded = folded.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    return slug or "secao"


@dataclass
class TocEntry:
    level: int
    text: str
    anchor: str


def assign_anchors(body_html: str) -> tuple[str, list[TocEntry]]:
    """Add unique `id`s to h2/h3 and return (html, toc entries).

    Collision handling is generator-side: a repeated slug gets `-2`, `-3`, …
    in document order — two identical headings never share an anchor.
    """
    entries: list[TocEntry] = []
    used: dict[str, int] = {}
    pattern = re.compile(r"<h([23])([^>]*)>(.*?)</h\1>", re.IGNORECASE | re.DOTALL)

    def replace(match: re.Match[str]) -> str:
        level = int(match.group(1))
        attrs = match.group(2) or ""
        inner = match.group(3)
        text = html_module.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
        base = slugify(text)
        count = used.get(base, 0) + 1
        used[base] = count
        anchor = base if count == 1 else f"{base}-{count}"
        entries.append(TocEntry(level=level, text=text, anchor=anchor))
        return f'<h{level} id="{anchor}"{attrs}>{inner}</h{level}>'

    return pattern.sub(replace, body_html), entries


# ---------- trusted post-sanitize decorations ----------


def _add_lede_class(body_html: str) -> str:
    """Mark the executive-summary paragraph (the first `<p>` before any h2)."""
    first_p = re.search(r"<p(?:\s[^>]*)?>", body_html)
    if not first_p:
        return body_html
    first_h2 = re.search(r"<h2[\s>]", body_html)
    if first_h2 and first_h2.start() < first_p.start():
        return body_html
    return body_html[: first_p.start()] + '<p class="lede">' + body_html[first_p.end():]


def _decorate_callouts(body_html: str) -> str:
    """Map sanitized labeled blockquotes to callouts.

    The class is emitted by THIS trusted post-sanitize mapping, never taken
    from the article body (D-01 boundary — nh3 already dropped every
    author-supplied class). Consecutive labeled paragraphs inside ONE
    markdown blockquote are split into separate callouts so a `Destaque`
    followed by `Atenção` renders as two distinct surfaces (contract §9).
    """
    label_re = re.compile(r"<p><strong>(Destaque|Atenção)\.?</strong>", re.IGNORECASE)
    split_re = re.compile(r"(?=<p><strong>(?:Destaque|Atenção)\.?</strong>)", re.IGNORECASE)

    def replace(match: re.Match[str]) -> str:
        inner = match.group(1)
        if not label_re.search(inner):
            return match.group(0)
        rendered: list[str] = []
        for part in split_re.split(inner):
            part = part.strip()
            if not part:
                continue
            label_match = label_re.match(part)
            if label_match is None:
                rendered.append(f"<blockquote>{part}</blockquote>")
                continue
            label = "Atenção" if label_match.group(1).lower() == "atenção" else "Destaque"
            variant = "warn" if label == "Atenção" else "accent"
            rest = part[label_match.end():]
            rendered.append(
                f'<blockquote class="callout callout--{variant}">'
                f'<p class="callout__label">{label}</p><p>{rest}'
            )
        return "".join(rendered)

    return re.sub(r"<blockquote>(.*?)</blockquote>", replace, body_html, flags=re.DOTALL)


def _wrap_tables(body_html: str) -> str:
    """Keyboard-scrollable wrapper for every table (contract §9)."""
    if "<table" not in body_html:
        return body_html
    body_html = body_html.replace(
        "<table>",
        '<div class="table-wrap" tabindex="0" role="region" aria-label="Tabela rolável"><table>',
    )
    return body_html.replace("</table>", "</table></div>")


def _link_citations(body_html: str, sources: list) -> str:
    """Turn `[Sx]` into superscript links carrying the source title."""
    by_id = {str(source.id): source for source in sources}

    def replace(match: re.Match[str]) -> str:
        number = match.group(1)
        source = by_id.get(f"S{number}")
        if source is None:
            return match.group(0)  # the verifier already removed invalid ids
        title = html_module.escape(str(source.title or source.url), quote=True)
        return (
            f'<sup class="cite"><a href="#S{number}" title="{title}">'
            f"{number}</a></sup>"
        )

    return re.sub(r"\[S(\d+)\]", replace, body_html)


def _build_toc(entries: list[TocEntry], preset: str) -> list[TocEntry]:
    """Preset-scoped TOC: blog/executive h2 only; technical h2+h3 (D-06)."""
    if preset == "technical":
        return list(entries)
    return [entry for entry in entries if entry.level == 2]


# ---------- hero (D-05) ----------


@dataclass
class Hero:
    src: str
    alt: str
    caption: str
    credit_url: str
    credit_host: str


def _image_extension(url: str) -> str:
    path = urlparse(url).path.lower()
    for extension in (".png", ".jpg", ".jpeg"):
        if path.endswith(extension):
            return extension
    return ".png"


def _sniff_image_type(data: bytes) -> str | None:
    """PNG/JPEG/WebP type check - magic bytes, never the extension."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def resolve_local_image(
    url: str,
    *,
    run_dir: Path | None = None,
    fixtures_root: Path | None = None,
    max_bytes: int = 5 * 1024 * 1024,
) -> tuple[bytes, str] | None:
    """Return (bytes, mime) for a locally stored image, else None.

    Lookup order: an explicit `images/index.json` mapping (url → filename)
    in the run folder or the assets root, then a content-addressed name
    (`sha256(url)[:24] + extension`). Only PNG/JPEG/WebP magic bytes are
    accepted (D-10); anything else is skipped with no exception — a missing image
    never breaks the report.
    """
    candidates: list[tuple[Path, Path]] = []
    for root in (run_dir, fixtures_root):
        if root is None:
            continue
        candidates.append((Path(root) / "images", Path(root) / "images" / "index.json"))
    for images_dir, index_path in candidates:
        if not images_dir.is_dir():
            continue
        filename: str | None = None
        if index_path.is_file():
            try:
                mapping = json.loads(index_path.read_text(encoding="utf-8"))
                filename = mapping.get(url)
            except (json.JSONDecodeError, OSError):
                filename = None
        if not filename:
            filename = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24] + _image_extension(url)
        candidate = images_dir / Path(filename).name
        if not candidate.is_file():
            continue
        try:
            data = candidate.read_bytes()
        except OSError:
            continue
        if len(data) > max_bytes:
            continue
        mime = _sniff_image_type(data)
        if mime is None:
            continue
        return data, mime
    return None


_CHART_TOKEN_RE = re.compile(r"<p>\[\[CHART:([^\]]+)\]\]</p>")
_SECTION_IMAGE_RE = re.compile(r"<p>\[\[SECTION_IMAGE:(S\d+)\]\]</p>")


def _expand_media_tokens(body_html: str, run_dir: Path | None, sources: list, fixtures_root: Path | None) -> str:
    """Replace media tokens with TRUSTED figures, AFTER nh3 sanitization.

    Tokens are emitted by services/media.py from validated chart specs and
    registry images. Anything the model wrote as HTML was already stripped by
    nh3; these figures are built here, from local artifacts only.
    """
    from html import escape

    def chart_replace(match: re.Match[str]) -> str:
        if run_dir is None:
            return ""
        name = match.group(1)
        path = Path(run_dir) / "charts" / name
        if not path.is_file():
            return ""
        index_path = Path(run_dir) / "charts" / "index.json"
        index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {}
        meta = index.get(name, {})
        svg = path.read_text(encoding="utf-8")
        caption = meta.get("caption") or meta.get("title", "Gráfico")
        source_url = meta.get("source_url", "")
        credit = f' — <a href="{escape(source_url, quote=True)}">fonte</a>' if source_url else ""
        encoded = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        return (
            f'<figure class="chart"><img src="data:image/svg+xml;base64,{encoded}" '
            f'alt="{escape(caption, quote=True)}"><figcaption>{escape(caption)}{credit}</figcaption></figure>'
        )

    def image_replace(match: re.Match[str]) -> str:
        sid = match.group(1)
        entry: dict = {}
        if run_dir is not None:
            meta_path = Path(run_dir) / "images" / "meta.json"
            if meta_path.is_file():
                entry = json.loads(meta_path.read_text(encoding="utf-8")).get(sid, {})
        if not entry:
            source = next((item for item in sources if item.id == sid), None)
            images = getattr(source, "images", None) if source else None
            if not images:
                return ""
            entry = images[0]
        local = resolve_local_image(entry.get("url", ""), run_dir=run_dir, fixtures_root=fixtures_root)
        if local is None:
            return ""
        data, mime = local
        caption = entry.get("caption") or "Imagem da fonte"
        credit_url = entry.get("credit_url") or entry.get("url", "")
        encoded = base64.b64encode(data).decode("ascii")
        return (
            f'<figure class="section-image"><img src="data:{mime};base64,{encoded}" '
            f'alt="{escape(caption, quote=True)}"><figcaption>{escape(caption)} — '
            f'<a href="{escape(credit_url, quote=True)}">Crédito</a></figcaption></figure>'
        )

    body_html = _CHART_TOKEN_RE.sub(chart_replace, body_html)
    return _SECTION_IMAGE_RE.sub(image_replace, body_html)


def _select_hero(sources: list, *, images_enabled: bool, run_dir: Path | None, fixtures_root: Path | None) -> Hero | None:
    if not images_enabled:
        return None
    for source in sources:
        for image in getattr(source, "images", None) or []:
            if not isinstance(image, dict):
                continue
            url = str(image.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            caption = str(image.get("caption") or "").strip()
            credit_url = str(image.get("credit_url") or "").strip()
            alt = caption or R_HERO_ALT
            local = resolve_local_image(url, run_dir=run_dir, fixtures_root=fixtures_root)
            if local is not None:
                data, mime = local
                src = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
            else:
                src = url
            host = urlparse(credit_url).netloc if credit_url else ""
            return Hero(
                src=src,
                alt=alt,
                caption=caption,
                credit_url=credit_url,
                credit_host=host or "fonte",
            )
    return None


# ---------- references ----------


def build_references_html(sources: list) -> str:
    """`<footer class="refs">` with one `<li id="Sx">` per registry row."""
    if not sources:
        return (
            '<footer class="refs"><h2 id="referencias">Referências</h2>'
            f'<p class="refs-empty">{html_module.escape(R_NO_SOURCES)}</p></footer>'
        )
    items: list[str] = []
    for source in sources:
        sid = html_module.escape(str(source.id), quote=True)
        title = html_module.escape(str(source.title or "").strip(), quote=True)
        url = html_module.escape(str(source.url), quote=True)
        items.append(
            f'<li id="{sid}"><span class="ref-id">[{sid}]</span> '
            f'{title} — <a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a></li>'
        )
    return (
        '<footer class="refs"><h2 id="referencias">Referências</h2>'
        "<ol>" + "".join(items) + "</ol></footer>"
    )


# ---------- markdown export (REPT-10) ----------


def build_markdown_report(parts: ArticleParts, sources: list, stats: ReportStats | None = None) -> str:
    """`report.md`: the article markdown plus a generated TOC and references.

    Tables, fenced code and lists are already markdown; the TOC is a plain
    list of anchor links generated from the same headings the HTML TOC uses.
    """
    entries = _markdown_headings(parts.body_markdown)
    lines: list[str] = [f"# {parts.title}", ""]
    if entries:
        lines.append("## Índice")
        lines.append("")
        for entry in entries:
            indent = "  " if entry.level == 3 else ""
            lines.append(f"{indent}- [{entry.text}](#{entry.anchor})")
        lines.append("")
    if stats is not None:
        cells = stats.cells()
        if cells:
            lines.append("## Estatísticas da execução")
            lines.append("")
            for cell in cells:
                lines.append(f"- **{cell['label']}:** {cell['value']}")
            lines.append("")
    lines.append(parts.body_markdown)
    lines.append("")
    lines.append("## Referências")
    lines.append("")
    if not sources:
        lines.append(R_NO_SOURCES)
    else:
        for source in sources:
            title = (source.title or "").strip()
            label = f"[{source.id}] {title} — {source.url}" if title else f"[{source.id}] {source.url}"
            lines.append(f"- {label}")
    return "\n".join(lines).rstrip() + "\n"


def _markdown_headings(body_markdown: str) -> list[TocEntry]:
    entries: list[TocEntry] = []
    used: dict[str, int] = {}
    outside_code = True
    for line in body_markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            outside_code = not outside_code
            continue
        if not outside_code:
            continue
        match = re.match(r"^(#{2,3})\s+(.*)$", stripped)
        if not match:
            continue
        text = match.group(2).strip()
        base = slugify(text)
        count = used.get(base, 0) + 1
        used[base] = count
        anchor = base if count == 1 else f"{base}-{count}"
        entries.append(TocEntry(level=len(match.group(1)), text=text, anchor=anchor))
    return entries


# ---------- the renderer ----------


def load_report_css() -> str:
    """The single stylesheet source of truth (D-11), read verbatim."""
    return _CSS_PATH.read_text(encoding="utf-8")


def _jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(["html"]),
        keep_trailing_newline=True,
    )


def render_report(
    *,
    article_markdown: str,
    sources: list,
    preset: str = "blog",
    stats: ReportStats | None = None,
    partial_reason: str | None = None,
    run_id: str = "",
    images_enabled: bool = True,
    run_dir: Path | None = None,
    fixtures_root: Path | None = None,
    exports: dict[str, bool] | None = None,
    title_line: str = R_TITLE_LINE,
    language: str = "pt-BR",
) -> str:
    """Render one self-contained `report.html` document string.

    `article_markdown` is the full `article.md` text (its own h1 and
    `## Referências` section included): the h1 becomes the shell title and
    the references are rebuilt from the registry so every `<li id="Sx">` is
    a real anchor target for the `[Sx]` links.

    `exports` carries the final availability flags (pdf/docx/md/html): an
    artifact not written renders `… indisponível` with `aria-disabled` and
    no `href` — a dead link is never emitted (UI-SPEC export menu).
    """
    if preset not in KNOWN_STYLES:
        raise UnknownStyleError(preset)
    exports = dict(exports or {"pdf": True, "docx": True, "md": True, "html": True})
    parts = split_article(article_markdown)
    title = parts.title or "Relatório de pesquisa profunda"
    md = markdown.Markdown(extensions=["tables", "fenced_code", "sane_lists"])
    body_html = md.convert(parts.body_markdown)
    body_html = nh3.clean(body_html)
    body_html = _expand_media_tokens(body_html, run_dir, sources, fixtures_root)
    body_html = _decorate_callouts(body_html)
    body_html = _wrap_tables(body_html)
    body_html = _link_citations(body_html, sources)
    body_html = _add_lede_class(body_html)
    body_html, toc_entries = assign_anchors(body_html)
    toc_entries = _build_toc(toc_entries, preset)

    empty_body = not re.search(r"<(p|h2|h3|ul|ol|table|pre|blockquote)[\s>]", body_html)
    hero = _select_hero(
        sources,
        images_enabled=images_enabled,
        run_dir=run_dir,
        fixtures_root=fixtures_root,
    )
    hero_data = None
    if hero is not None:
        hero_data = {
            "src": hero.src,
            "alt": hero.alt,
            "caption": hero.caption,
            "credit_url": hero.credit_url,
            "credit_host": hero.credit_host,
        }
    refs_html = build_references_html(sources)
    cells = stats.cells() if stats is not None else []
    template = _jinja_env().get_template("report.html")
    return template.render(
        title=title,
        preset=preset,
        css=Markup(load_report_css()),
        body_html=Markup(body_html),
        refs_html=Markup(refs_html),
        hero=hero_data,
        stats=cells,
        partial_reason=partial_reason or "",
        run_id=run_id,
        empty_body=empty_body,
        lede_label=preset in ("technical", "executive"),
        toc_entries=toc_entries,
        exports=exports,
        title_line=title_line,
        language=language,
        scrollspy_js=Markup(_SCROLLSPY_JS),
    )


def render_report_from_run(
    run_dir: Path,
    *,
    preset: str = "blog",
    images_enabled: bool = True,
    fixtures_root: Path | None = None,
    exports: dict[str, bool] | None = None,
    language: str = "pt-BR",
) -> str:
    """Re-render a persisted run (Phase 4's report page / history reopen)."""
    run_dir = Path(run_dir)
    article_path = run_dir / "article.md"
    article = article_path.read_text(encoding="utf-8") if article_path.is_file() else ""
    sources: list = []
    sources_path = run_dir / "sources.json"
    if sources_path.is_file():
        from app.models.source import Source

        for item in json.loads(sources_path.read_text(encoding="utf-8")):
            sources.append(Source.model_validate(item))
    stats = build_stats_from_artifacts(run_dir)
    partial = _partial_from_trace(run_dir)
    return render_report(
        article_markdown=article,
        sources=sources,
        preset=preset,
        stats=stats,
        partial_reason=partial,
        run_id=run_dir.name,
        images_enabled=images_enabled,
        run_dir=run_dir,
        fixtures_root=fixtures_root,
        exports=exports,
        language=language,
    )


def _partial_from_trace(run_dir: Path) -> str | None:
    """Recover a partial-run cap line from the trace (re-render path)."""
    for event in read_trace_events(run_dir):
        warning = str(event.get("warning") or "")
        if "resultado parcial mantido" in warning:
            return warning
    return None
