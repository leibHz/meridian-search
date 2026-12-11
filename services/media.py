"""Per-section media: chart blocks and cited-source images.

The model only marks data. `process_chapters` turns

    ```chart
    {"kind":"bar","title":"...","labels":[...],"values":[...],"source_id":"S1"}
    ```

into a `[[CHART:chart-N.svg]]` token plus a validated SVG built by
`services/charts.py` (the source URL always comes from the registry, never
from the model). A cited source with normalized images yields a
`[[SECTION_IMAGE:<sid>]]` token and downloaded, type-checked bytes in
`run_dir/images/`. Anything invalid is dropped with a pt-BR warning — the
report degrades, never crashes. The report renderer expands the tokens into
trusted figures AFTER nh3 sanitization.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.request
from pathlib import Path

from services.charts import ChartError, ChartSpec, build_chart
from services.reading import is_public_http_url

_CHART_BLOCK_RE = re.compile(r"```chart\s*\n(.*?)```", re.DOTALL)
_CITATION_RE = re.compile(r"\[S(\d+)\]")
_SECTION_RE = re.compile(r"(?m)^##\s")

_MAX_IMAGE_BYTES = 2 * 1024 * 1024


def _default_downloader(url: str) -> bytes:
    """SSRF-gated, size-capped image fetch with magic-byte validation."""
    if not is_public_http_url(url):
        raise ValueError("URL de imagem fora da política (esquema/host não público)")
    request = urllib.request.Request(url, headers={"User-Agent": "MeridianSearch/1.0"})
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        data = response.read(_MAX_IMAGE_BYTES + 1)
    if len(data) > _MAX_IMAGE_BYTES:
        raise ValueError("imagem excede o limite de 2 MB")
    if not (
        data.startswith(b"\x89PNG")
        or data.startswith(b"\xff\xd8")
        or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")
    ):
        raise ValueError("imagem não é PNG/JPEG/WebP")
    return data


def _store_image(run_dir: Path, url: str, data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        extension = ".png"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        extension = ".webp"
    else:
        extension = ".jpg"
    name = f"{hashlib.sha256(url.encode('utf-8')).hexdigest()[:24]}{extension}"
    images_dir = Path(run_dir) / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    (images_dir / name).write_bytes(data)
    index_path = images_dir / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {}
    index[url] = name
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return name


def _expand_charts(text: str, registry, run_dir: Path, warnings: list[str]) -> str:
    charts_dir = Path(run_dir) / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)
    index_path = charts_dir / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {}

    def replace(match: re.Match[str]) -> str:
        try:
            payload = json.loads(match.group(1).strip())
            source_id = str(payload.get("source_id", ""))
            source = registry.lookup(source_id) if source_id else None
            if source is None:
                raise ChartError(f"source_id desconhecido no registro: {source_id!r}")
            spec = ChartSpec(
                kind=payload.get("kind", ""),
                title=str(payload.get("title", "Gráfico")),
                labels=[str(item) for item in payload.get("labels", [])],
                values=list(payload.get("values", [])),
                unit=str(payload.get("unit", "")),
                source_id=source_id,
                source_url=source.url,
            )
        except (json.JSONDecodeError, ChartError, TypeError, ValueError) as error:
            warnings.append(f"gráfico descartado: {error}")
            return ""
        number = len(index) + 1
        name = f"chart-{number}.svg"
        (charts_dir / name).write_text(build_chart(spec), encoding="utf-8")
        index[name] = {
            "title": spec.title,
            "caption": str(payload.get("caption", "")),
            "source_id": source_id,
            "source_url": source.url,
            "kind": spec.kind,
            "labels": list(spec.labels),
            "values": list(spec.values),
            "unit": spec.unit,
        }
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        return f"[[CHART:{name}]]"

    return _CHART_BLOCK_RE.sub(replace, text)


def _expand_images(text: str, registry, run_dir: Path, downloader, warnings: list[str]) -> str:
    output: list[str] = []
    matches = list(_SECTION_RE.finditer(text))
    positions = [match.start() for match in matches]
    if not positions:
        segments = [(0, len(text))]
    else:
        if positions[0] > 0:
            output.append(text[: positions[0]])
        positions.append(len(text))
        segments = list(zip(positions[:-1], positions[1:]))
    for start, end in segments:
        section = text[start:end]
        output.append(section)
        if not section.strip():
            continue
        citations = _CITATION_RE.findall(section)
        for number in citations:
            source = registry.lookup(f"S{number}")
            images = getattr(source, "images", None) if source else None
            if not images:
                continue
            entry = images[0]
            url = entry.get("url", "")
            try:
                data = downloader(url)
                _store_image(run_dir, url, data)
            except Exception as error:  # noqa: BLE001 — degrade without the image
                warnings.append(f"imagem da fonte S{number} descartada: {error}")
                break
            meta_path = Path(run_dir) / "images" / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
            meta[f"S{number}"] = {
                "url": url,
                "caption": entry.get("caption", ""),
                "credit_url": entry.get("credit_url") or source.url,
            }
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            output.append(f"\n[[SECTION_IMAGE:S{number}]]\n")
            break
    return "".join(output)


def process_chapters(
    text: str,
    registry,
    run_dir: Path,
    *,
    images_enabled: bool = True,
    downloader=None,
) -> tuple[str, list[str]]:
    """Expand chart blocks and cited-source images into renderer tokens."""
    warnings: list[str] = []
    processed = _expand_charts(text, registry, run_dir, warnings)
    if images_enabled:
        processed = _expand_images(processed, registry, run_dir, downloader or _default_downloader, warnings)
    return processed, warnings
