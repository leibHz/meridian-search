"""Export pipeline contracts (REPT-08/09/10, D-07/D-08/D-10)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from services.article import confirm_full_manifest, confirm_phase2_manifest
from services.exports import (
    MAX_IMAGE_BYTES,
    R_PDF_FAILED,
    R_PDF_RECOVERY,
    ExportFailed,
    ExportStatus,
    export_docx,
    export_markdown,
    export_pdf,
)
from services.report import ReportStats

ARTICLE = """# Relatório de teste

Resumo executivo do relatório.

## Seção um

Texto com [S1].

- item um
- item dois

| Coluna A | Coluna B |
|----------|----------|
| 1        | 2        |

## Referências

- [S1] Fonte um — https://exemplo.local/a
"""


class _Source:
    def __init__(self, sid: str, title: str, url: str) -> None:
        self.id = sid
        self.title = title
        self.url = url
        self.images: list[dict] = []


def _write_run(tmp_path: Path) -> list[_Source]:
    (tmp_path / "article.md").write_text(ARTICLE, encoding="utf-8")
    (tmp_path / "sources.json").write_text(
        json.dumps([{"id": "S1", "url": "https://exemplo.local/a",
                     "normalized": "https://exemplo.local/a", "title": "Fonte um",
                     "content": "", "images": []}]),
        encoding="utf-8",
    )
    return [_Source("S1", "Fonte um", "https://exemplo.local/a")]


def test_export_markdown_writes_toc_and_references(tmp_path: Path) -> None:
    sources = _write_run(tmp_path)
    path = export_markdown(tmp_path, sources=sources, stats=ReportStats(duration_ms=1000))
    text = path.read_text(encoding="utf-8")
    assert path.name == "report.md"
    assert "## Índice" in text
    assert "(#secao-um)" in text
    assert "## Referências" in text
    assert "https://exemplo.local/a" in text


def test_export_docx_has_headings_lists_table_and_image(tmp_path: Path) -> None:
    import base64

    sources = _write_run(tmp_path)
    source = sources[0]
    image_url = "https://exemplo-offline.local/imagens/fig-sintese.png"
    source.images = [{
        "url": image_url,
        "caption": "Figura de exemplo",
        "credit_url": "https://exemplo.local/a",
    }]
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    (images_dir / "hero.png").write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
        )
    )
    (images_dir / "index.json").write_text(
        json.dumps({image_url: "hero.png"}), encoding="utf-8"
    )
    path = export_docx(tmp_path, sources=sources, fixtures_root=tmp_path)
    from docx import Document

    document = Document(str(path))
    texts = [paragraph.text for paragraph in document.paragraphs]
    assert "Relatório de teste" in texts
    assert "Seção um" in texts
    assert "item um" in texts
    assert any(paragraph.style.name.startswith("List") for paragraph in document.paragraphs)
    assert len(document.tables) == 1
    assert document.tables[0].rows[0].cells[0].text == "Coluna A"
    assert len(document.inline_shapes) == 1


def test_export_docx_skips_image_without_local_bytes(tmp_path: Path) -> None:
    sources = _write_run(tmp_path)
    sources[0].images = [{
        "url": "https://exemplo.local/sem-bytes.png",
        "caption": "sem bytes",
        "credit_url": "https://exemplo.local/a",
    }]
    path = export_docx(tmp_path, sources=sources)
    from docx import Document

    assert len(Document(str(path)).inline_shapes) == 0


def test_export_pdf_success_or_skip(tmp_path: Path) -> None:
    try:
        pytest.importorskip("weasyprint")
    except OSError:
        pytest.skip("Pango/GTK ausente neste host - degradação prevista")
    sources = _write_run(tmp_path)
    html = "<html><body><h1>Teste</h1><p>Corpo</p></body></html>"
    try:
        path = export_pdf(tmp_path, html)
    except ExportFailed:
        pytest.skip("Pango/GTK ausente neste host — degradação prevista")
    assert path.is_file() and path.stat().st_size > 0
    assert path.read_bytes().startswith(b"%PDF")


def test_export_pdf_failure_raises_typed_export_failed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "weasyprint", None)  # type: ignore[arg-type]
    with pytest.raises(ExportFailed) as excinfo:
        export_pdf(tmp_path, "<html><body>x</body></html>")
    assert excinfo.value.artifact == "pdf"
    assert excinfo.value.message == R_PDF_FAILED


def test_export_status_label() -> None:
    assert ExportStatus("pdf", True).label() == "pdf=ok"
    assert ExportStatus("docx", False).label() == "docx=falhou"


def test_export_docx_embeds_charts_as_png(tmp_path: Path) -> None:
    import zipfile

    sources = _write_run(tmp_path)
    charts = tmp_path / "charts"
    charts.mkdir()
    (charts / "index.json").write_text(
        json.dumps({
            "chart-1.svg": {
                "title": "Custo",
                "caption": "Custo por ano",
                "source_id": "S1",
                "source_url": "https://exemplo.local/custos",
                "kind": "bar",
                "labels": ["2023", "2024"],
                "values": [4.2, 3.8],
                "unit": "R$ mil",
            }
        }),
        encoding="utf-8",
    )
    path = export_docx(tmp_path, sources=sources)
    with zipfile.ZipFile(path) as archive:
        media = [name for name in archive.namelist() if name.startswith("word/media/")]
        assert any(name.endswith(".png") for name in media)
        document_xml = archive.read("word/document.xml").decode("utf-8")
    assert "Custo por ano" in document_xml


def test_webp_is_converted_to_png_for_docx() -> None:
    import io

    from PIL import Image
    from services.exports import _docx_image_bytes

    with Image.new("RGB", (2, 2), "white") as image:
        buffer = io.BytesIO()
        image.save(buffer, format="WEBP")
    converted = _docx_image_bytes(buffer.getvalue(), "image/webp")
    assert converted.startswith(b"\x89PNG\r\n\x1a\n")


def test_full_manifest_distinguishes_expected_pdf_absence(tmp_path: Path) -> None:
    for name in ("trace.json", "sources.json", "plan.json", "article.md", "report.html", "report.md", "report.docx"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    missing, degraded = confirm_full_manifest(tmp_path)
    assert missing == []
    assert degraded == ["report.pdf"]
    assert confirm_phase2_manifest(tmp_path) == []
    (tmp_path / "report.pdf").write_text("%PDF", encoding="utf-8")
    assert confirm_full_manifest(tmp_path) == ([], [])
