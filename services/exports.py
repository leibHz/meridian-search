"""Multi-format exports — report.md / report.docx / report.pdf (REPT-07..10).

Every export is best-effort: a failure is a typed `ExportStatus` with the
locked pt-BR copy and a trace warning, NEVER a run crash (D-08/D-10). The
HTML/Markdown/DOCX artifacts still generate when the PDF path degrades
(missing Pango is the documented case — the recovery line tells the owner to
print from the browser).

- `export_markdown` — article markdown + generated TOC + references (tables,
  fenced code and lists are already markdown);
- `export_docx` — python-docx projection: headings → Word heading styles,
  lists → real list styles, tables → real tables, images embedded only when
  LOCAL bytes exist (PNG/JPEG magic, 5 MB per image, D-10); no colors are
  invented — Word defaults govern the DOCX surface;
- `export_pdf` — WeasyPrint over the SAME `report.html` string, so the
  `@media print` sheet in `app/static/report.css` is the single source of
  truth for what the PDF shows (contract §10).
"""

from __future__ import annotations

import io
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from services.report import (
    ArticleParts,
    ReportStats,
    build_markdown_report,
    resolve_local_image,
    split_article,
)

# Locked pt-BR export-failure copy (UI-SPEC — verbatim, test-locked).
R_PDF_FAILED = "Não foi possível gerar o PDF. O relatório em HTML está disponível."
R_PDF_RECOVERY = (
    "Para gerar o PDF, abra o relatório no navegador e use Imprimir, "
    "escolhendo Salvar como PDF."
)

# D-10: per-image cap for DOCX embedding.
MAX_IMAGE_BYTES = 5 * 1024 * 1024


class ExportFailed(Exception):
    """One export could not be produced — degradation, never a crash."""

    def __init__(self, artifact: str, message: str, *, cause: BaseException | None = None) -> None:
        super().__init__(message)
        self.artifact = artifact
        self.message = message
        self.cause = cause


@dataclass(frozen=True)
class ExportStatus:
    """Per-artifact outcome recorded in the export trace event (D-08)."""

    artifact: str
    ok: bool
    detail: str = ""

    def label(self) -> str:
        return f"{self.artifact}={'ok' if self.ok else 'falhou'}"


def _atomic_write_text(path: Path, payload: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


# ---------- Markdown ----------


def export_markdown(
    run_dir: Path,
    *,
    sources: list,
    stats: ReportStats | None = None,
) -> Path:
    """Write `report.md` (article + TOC + references); return its path."""
    run_dir = Path(run_dir)
    article_path = run_dir / "article.md"
    article = article_path.read_text(encoding="utf-8") if article_path.is_file() else ""
    parts: ArticleParts = split_article(article)
    payload = build_markdown_report(parts, sources, stats)
    path = run_dir / "report.md"
    _atomic_write_text(path, payload)
    return path


# ---------- DOCX ----------


def _plain_inline(text: str) -> str:
    """Reduce inline markdown to plain text for the DOCX surface."""
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 — \2", text)
    text = re.sub(r"(\*\*|__)(.*?)\1", r"\2", text)
    text = re.sub(r"(\*|_)(.*?)\1", r"\2", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    return text.strip()


def _is_table_separator(line: str) -> bool:
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells if cell)


def _split_table_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _docx_image_bytes(data: bytes, mime: str) -> bytes:
    """Word embeds PNG/JPEG reliably; WebP is converted to PNG first."""
    if mime != "image/webp":
        return data
    from PIL import Image

    with Image.open(io.BytesIO(data)) as image:
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


def _add_charts(document, run_dir: Path) -> list[str]:
    """Embed every chart as its PNG twin (SVG is the HTML-only shape)."""
    from docx.shared import Inches

    from services.charts import ChartSpec
    from services.charts_raster import chart_png

    warnings: list[str] = []
    index_path = Path(run_dir) / "charts" / "index.json"
    if not index_path.is_file():
        return warnings
    index = json.loads(index_path.read_text(encoding="utf-8"))
    for name, meta in index.items():
        try:
            spec = ChartSpec(
                kind=meta["kind"],
                title=meta["title"],
                labels=list(meta["labels"]),
                values=list(meta["values"]),
                unit=meta.get("unit", ""),
                source_id=meta["source_id"],
                source_url=meta["source_url"],
            )
            data = chart_png(spec)
            document.add_picture(io.BytesIO(data), width=Inches(5.8))
            document.paragraphs[-1].alignment = 1
            caption = meta.get("caption") or meta["title"]
            paragraph = document.add_paragraph(f"{caption} — fonte: {meta['source_url']}")
            paragraph.runs[0].font.name = "Consolas"
        except Exception as error:  # noqa: BLE001 — chart failure never breaks DOCX
            warnings.append(f"gráfico ignorado no DOCX ({name}): {error}")
    return warnings


def _add_images(document, run_dir: Path, sources: list, fixtures_root: Path | None) -> list[str]:
    """Embed every image whose bytes exist locally (hero first), D-10."""
    from docx.shared import Inches

    warnings: list[str] = []
    seen: set[str] = set()
    for source in sources:
        for image in getattr(source, "images", None) or []:
            if not isinstance(image, dict):
                continue
            url = str(image.get("url") or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            local = resolve_local_image(
                url, run_dir=run_dir, fixtures_root=fixtures_root, max_bytes=MAX_IMAGE_BYTES
            )
            if local is None:
                warnings.append(f"imagem sem bytes locais ignorada no DOCX: {url}")
                continue
            data, mime = local
            try:
                document.add_picture(io.BytesIO(_docx_image_bytes(data, mime)), width=Inches(5.8))
                document.paragraphs[-1].alignment = 1  # center the image paragraph
            except Exception as error:  # noqa: BLE001 — image failure never breaks DOCX
                warnings.append(f"imagem ignorada no DOCX ({url}): {error}")
            caption = str(image.get("caption") or "").strip()
            if caption:
                paragraph = document.add_paragraph(caption)
                paragraph.runs[0].font.name = "Consolas"
    return warnings


def export_docx(
    run_dir: Path,
    *,
    sources: list,
    stats: ReportStats | None = None,
    fixtures_root: Path | None = None,
) -> Path:
    """Write `report.docx`; return its path.

    Headings/lists/tables map onto real Word constructs; images are embedded
    only when local bytes exist and are PNG/JPEG (D-10). Word defaults are
    used throughout — the design contract governs HTML/PDF, not DOCX.
    """
    from docx import Document
    from docx.shared import Inches, Pt

    run_dir = Path(run_dir)
    article_path = run_dir / "article.md"
    article = article_path.read_text(encoding="utf-8") if article_path.is_file() else ""
    parts = split_article(article)
    document = Document()
    document.add_heading(parts.title or "Relatório de pesquisa profunda", level=1)

    _add_images(document, run_dir, sources, fixtures_root)
    _add_charts(document, run_dir)

    lines = parts.body_markdown.splitlines()
    paragraph_buffer: list[str] = []
    index = 0

    def flush_paragraph() -> None:
        nonlocal paragraph_buffer
        if paragraph_buffer:
            text = _plain_inline(" ".join(part.strip() for part in paragraph_buffer))
            if text:
                paragraph = document.add_paragraph(text)
                paragraph.paragraph_format.space_after = Pt(6)
            paragraph_buffer = []

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            index += 1
            continue
        if stripped.startswith("```"):
            flush_paragraph()
            index += 1
            code_lines: list[str] = []
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code_lines.append(lines[index])
                index += 1
            index += 1  # closing fence
            paragraph = document.add_paragraph("\n".join(code_lines))
            paragraph.runs[0].font.name = "Consolas"
            paragraph.runs[0].font.size = Pt(9)
            continue
        heading = re.match(r"^(#{2,4})\s+(.*)$", stripped)
        if heading:
            flush_paragraph()
            level = min(len(heading.group(1)) - 1, 3)
            document.add_heading(_plain_inline(heading.group(2)), level=level)
            index += 1
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            flush_paragraph()
            rows: list[list[str]] = []
            while index < len(lines):
                row_line = lines[index].strip()
                if not (row_line.startswith("|") and row_line.endswith("|")):
                    break
                if not _is_table_separator(row_line):
                    rows.append(_split_table_row(row_line))
                index += 1
            if rows:
                columns = max(len(row) for row in rows)
                table = document.add_table(rows=0, cols=columns)
                table.style = "Table Grid"
                for row_index, row in enumerate(rows):
                    cells = table.add_row().cells
                    for cell_index in range(columns):
                        value = row[cell_index] if cell_index < len(row) else ""
                        cells[cell_index].text = _plain_inline(value)
                        if row_index == 0:
                            for run in cells[cell_index].paragraphs[0].runs:
                                run.bold = True
            continue
        if re.match(r"^[-*+]\s+", stripped):
            flush_paragraph()
            document.add_paragraph(_plain_inline(stripped[2:]), style="List Bullet")
            index += 1
            continue
        if re.match(r"^\d+\.\s+", stripped):
            flush_paragraph()
            document.add_paragraph(_plain_inline(re.sub(r"^\d+\.\s+", "", stripped)), style="List Number")
            index += 1
            continue
        if stripped.startswith(">"):
            flush_paragraph()
            paragraph = document.add_paragraph(_plain_inline(stripped.lstrip("> ")))
            paragraph.runs[0].italic = True
            paragraph.paragraph_format.left_indent = Pt(18)
            index += 1
            continue
        paragraph_buffer.append(line)
        index += 1
    flush_paragraph()

    # References (the markdown block Phase 2 wrote) as plain paragraphs.
    if parts.references_markdown.strip():
        document.add_heading("Referências", level=2)
        for line in parts.references_markdown.splitlines():
            line = line.strip()
            if line:
                document.add_paragraph(_plain_inline(line), style="List Bullet")

    path = run_dir / "report.docx"
    document.save(str(path))
    return path


# ---------- PDF ----------


def export_pdf(run_dir: Path, html: str) -> Path:
    """Write `report.pdf` from the same HTML string (contract §10).

    Any failure — WeasyPrint missing, Pango/GTK absent, a malformed document
    — raises `ExportFailed` with the locked copy. The caller records the
    warning and keeps the other artifacts (D-08).
    """
    run_dir = Path(run_dir)
    path = run_dir / "report.pdf"
    try:
        from weasyprint import HTML  # noqa: PLC0415 — optional at runtime

        HTML(string=html, base_url=str(run_dir)).write_pdf(str(path))
    except Exception as error:  # noqa: BLE001 — Pango absence is a degradation
        raise ExportFailed("pdf", R_PDF_FAILED, cause=error) from error
    if not path.is_file() or path.stat().st_size == 0:
        raise ExportFailed("pdf", R_PDF_FAILED)
    return path
