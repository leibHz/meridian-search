"""Per-section charts and images: model marks, code validates and embeds."""

from __future__ import annotations

import json
from pathlib import Path

from app.models.source import SourceRegistry
from services.media import process_chapters

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c626460e85e000c0082008602a70292a5de2a510000000049454e44ae426082"
)


def _registry(tmp_path: Path) -> SourceRegistry:
    registry = SourceRegistry(tmp_path / "reg")
    registry.register("https://exemplo.local/custos", title="Custos")
    registry.register("https://exemplo.local/outra", title="Outra")
    return registry


def test_chart_block_becomes_token_and_svg_file(tmp_path):
    registry = _registry(tmp_path)
    text = (
        "## Custos\n\nTexto [S1].\n\n```chart\n"
        '{"kind":"bar","title":"Custo","labels":["a"],"values":[1.0],"source_id":"S1"}\n```\n'
    )
    processed, warnings = process_chapters(text, registry, tmp_path, images_enabled=False)
    assert "[[CHART:chart-1.svg]]" in processed
    svg = (tmp_path / "charts" / "chart-1.svg").read_text(encoding="utf-8")
    assert svg.startswith("<svg")
    assert "https://exemplo.local/custos" in svg  # URL vem do registro
    index = json.loads((tmp_path / "charts" / "index.json").read_text(encoding="utf-8"))
    assert index["chart-1.svg"]["source_id"] == "S1"


def test_chart_with_unknown_source_is_dropped(tmp_path):
    registry = _registry(tmp_path)
    text = (
        "## Custos\n\n```chart\n"
        '{"kind":"bar","title":"x","labels":["a"],"values":[1.0],"source_id":"S99"}\n```\n'
    )
    processed, warnings = process_chapters(text, registry, tmp_path, images_enabled=False)
    assert "[[CHART:" not in processed
    assert warnings


def test_invalid_chart_values_are_dropped(tmp_path):
    registry = _registry(tmp_path)
    text = (
        "## Custos\n\n```chart\n"
        '{"kind":"bar","title":"x","labels":["a","b"],"values":[1.0],"source_id":"S1"}\n```\n'
    )
    processed, warnings = process_chapters(text, registry, tmp_path, images_enabled=False)
    assert "[[CHART:" not in processed
    assert warnings


def test_section_with_cited_image_gets_token_and_bytes(tmp_path):
    registry = _registry(tmp_path)
    registry.apply_normalized_images(
        "S1",
        [{
            "url": "https://exemplo.local/img.png",
            "caption": "Painéis",
            "credit_url": "https://exemplo.local/custos",
        }],
    )
    text = "## Custos\n\nTexto com evidência [S1].\n"
    processed, _warnings = process_chapters(
        text,
        registry,
        tmp_path,
        images_enabled=True,
        downloader=lambda url: PNG,
    )
    assert "[[SECTION_IMAGE:S1]]" in processed
    index = json.loads((tmp_path / "images" / "index.json").read_text(encoding="utf-8"))
    assert index["https://exemplo.local/img.png"]
    filename = index["https://exemplo.local/img.png"]
    assert (tmp_path / "images" / filename).read_bytes() == PNG


def test_images_disabled_produces_no_image_tokens(tmp_path):
    registry = _registry(tmp_path)
    registry.apply_normalized_images(
        "S1", [{"url": "https://exemplo.local/img.png", "caption": "x", "credit_url": "https://exemplo.local/custos"}]
    )
    text = "## Custos\n\nTexto [S1].\n"
    processed, _warnings = process_chapters(text, registry, tmp_path, images_enabled=False)
    assert "[[SECTION_IMAGE:" not in processed


def test_download_failure_degrades_without_image(tmp_path):
    registry = _registry(tmp_path)
    registry.apply_normalized_images(
        "S1", [{"url": "https://exemplo.local/img.png", "caption": "x", "credit_url": "https://exemplo.local/custos"}]
    )

    def broken(url):
        raise OSError("falhou")

    text = "## Custos\n\nTexto [S1].\n"
    processed, warnings = process_chapters(text, registry, tmp_path, images_enabled=True, downloader=broken)
    assert "[[SECTION_IMAGE:" not in processed
    assert warnings
