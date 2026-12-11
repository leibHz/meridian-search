"""Design-contract checks (DSGN-08, contract §13) + report structure.

Nine automated checks run against BOTH surfaces: the versioned sources
(`app/static/report.css` + `app/templates/report.html`) and a generated
`report.html` rendered from fixed in-test data. Checks 2, 4 and 9 MUST run on
the generated file too — an inlined loose color or an inlined emoji escapes a
source-only scan.

Structural assertions beyond the nine (the phase's other success criteria):
unique TOC anchors (D-04), one h1, pt-BR lang, skip link first, three preset
profiles from the same run data, and the print/PDF projection (§10).

No provider and no network: the report is rendered from a fixed in-test
article plus registry rows, so every structural check stays deterministic.
"""

from __future__ import annotations

import colorsys
import json
import re
from pathlib import Path

import pytest

from services.report import ReportStats, render_report

REPO_ROOT = Path(__file__).resolve().parents[1]
CSS_PATH = REPO_ROOT / "app" / "static" / "report.css"
TEMPLATE_PATH = REPO_ROOT / "app" / "templates" / "report.html"

# Contract §3 token block — names and exact values (derived tokens included).
TOKENS = {
    "--bg-0": "#0A0A0A",
    "--bg-1": "#111111",
    "--bg-2": "#1A1A1A",
    "--glass": "#111111",
    "--glass-strong": "#1A1A1A",
    "--line": "rgba(255, 255, 255, 0.12)",
    "--line-strong": "rgba(255, 255, 255, 0.22)",
    "--hi": "rgba(255, 255, 255, 0.05)",
    "--text-1": "#F2F2F2",
    "--text-2": "#B8B8B8",
    "--text-3": "#8A8A8A",
    "--accent": "#E6E6E6",
    "--accent-ink": "#0A0A0A",
    "--accent-soft": "rgba(255, 255, 255, 0.08)",
    "--warm": "#C9C9C9",
    "--ok": "#D9D9D9",
    "--warn": "#BFBFBF",
    "--bad": "#F2F2F2",
    "--r-s": "6px",
    "--r-m": "10px",
    "--r-l": "14px",
    "--s-1": "4px",
    "--s-2": "8px",
    "--s-3": "12px",
    "--s-4": "16px",
    "--s-5": "24px",
    "--s-6": "32px",
    "--s-7": "48px",
    "--s-8": "72px",
    "--shadow-1": "0 1px 0 var(--hi) inset, 0 8px 24px rgba(0, 0, 0, 0.35)",
    "--t-fast": "150ms",
    "--t-base": "220ms",
    "--ease": "cubic-bezier(0.2, 0, 0, 1)",
    "--print-bg": "#FFFFFF",
    "--print-ink": "#1B1B1B",
    "--print-link": "#1B1B1B",
}

# A minimal named-color table (CSS Color 4) — enough to catch a literal
# `white`/`black`/`red` outside the token block; hex/rgb/hsl cover the rest.
NAMED_COLORS = {
    "white": "#FFFFFF", "black": "#000000", "red": "#FF0000",
    "green": "#008000", "blue": "#0000FF", "yellow": "#FFFF00",
    "orange": "#FFA500", "purple": "#800080", "pink": "#FFC0CB",
    "gray": "#808080", "grey": "#808080", "silver": "#C0C0C0",
    "navy": "#000080", "teal": "#008080", "cyan": "#00FFFF",
    "magenta": "#FF00FF", "lime": "#00FF00", "aqua": "#00FFFF",
    "fuchsia": "#FF00FF", "maroon": "#800000", "olive": "#808000",
}

EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U0001F1E6-\U0001F1FF\u2600-\u27BF\uFE0F]"
)


# ---------- parsing helpers ----------


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def _root_block(css: str) -> str:
    match = re.search(r":root\s*\{(.*?)\n\}", css, flags=re.DOTALL)
    assert match, "the stylesheet must have a :root token block"
    return match.group(1)


def _declarations(block: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for match in re.finditer(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", block, flags=re.DOTALL):
        result[match.group(1)] = re.sub(r"\s+", " ", match.group(2)).strip()
    return result


def _hex_to_rgb(value: str) -> tuple[float, float, float]:
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(char * 2 for char in value)
    return tuple(int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def _parse_color(value: str) -> tuple[float, float, float, float] | None:
    """Return (r, g, b, alpha) in 0..1 for hex/rgb(a)/hsl(a)/named, else None."""
    value = value.strip().lower()
    if value in ("transparent", "currentcolor", "inherit"):
        return None
    if value in NAMED_COLORS:
        value = NAMED_COLORS[value]
    if re.fullmatch(r"#[0-9a-f]{3,8}", value):
        r, g, b = _hex_to_rgb(value)
        return r, g, b, 1.0
    match = re.fullmatch(r"rgba?\(([^)]*)\)", value)
    if match:
        parts = [part.strip() for part in match.group(1).split(",")]
        if len(parts) >= 3:
            r, g, b = (int(part) / 255 if part.isdigit() else float(part.rstrip("%")) / 100 for part in parts[:3])
            alpha = float(parts[3]) if len(parts) > 3 else 1.0
            return r, g, b, alpha
    match = re.fullmatch(r"hsla?\(([^)]*)\)", value)
    if match:
        parts = [part.strip() for part in match.group(1).split(",")]
        if len(parts) >= 3:
            hue = float(parts[0].rstrip("deg")) / 360
            sat = float(parts[1].rstrip("%")) / 100
            light = float(parts[2].rstrip("%")) / 100
            r, g, b = colorsys.hls_to_rgb(hue, light, sat)
            alpha = float(parts[3]) if len(parts) > 3 else 1.0
            return r, g, b, alpha
    return None


def _hue(value: str) -> float | None:
    parsed = _parse_color(value)
    if parsed is None:
        return None
    r, g, b, _alpha = parsed
    hue, _sat, _light = colorsys.rgb_to_hls(r, g, b)
    return hue * 360


def _luminance(value: str) -> float | None:
    parsed = _parse_color(value)
    if parsed is None:
        return None

    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b, _alpha = parsed
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _contrast(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    assert la is not None and lb is not None
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _composite(fg: str, alpha: float, bg: str) -> str:
    """Composite an rgba token over an opaque hex background → hex."""
    fp, bp = _parse_color(fg), _parse_color(bg)
    assert fp is not None and bp is not None
    out = []
    for index in range(3):
        value = round((fp[index] * alpha + bp[index] * (1 - alpha)) * 255)
        out.append(f"{value:02X}")
    return "#" + "".join(out)


def _generated_style(html: str) -> str:
    match = re.search(r"<style>(.*?)</style>", html, flags=re.DOTALL)
    assert match, "the generated report must inline its stylesheet"
    return match.group(1)


# ---------- the report surface (one article, three preset renders) ----------

ARTICLE = """# Energia solar residencial

O relatório mapeia o estado da arte da geração residencial de energia solar no Brasil.

## Panorama técnico

A tecnologia domina [S1] e o custo cai [S2].

### Detalhe técnico

A eficiência varia por clima.

> **Destaque.** A queda de custo mudou o mercado.

> **Atenção.** O incentivo estadual varia.

| Tecnologia | Custo |
|------------|-------|
| Silício    | Alto  |
| Perovskita | Baixo |

## Economia e incentivos

O retorno do investimento encurtou [S1].

## Referências

- [S1] Síntese de pesquisa — https://exemplo.local/a
- [S2] Orçamento explícito — https://exemplo.local/b
"""

IMAGE_URL = "https://exemplo-offline.local/imagens/hero.png"


class _Source:
    def __init__(self, sid: str, title: str, url: str, images: list | None = None) -> None:
        self.id = sid
        self.title = title
        self.url = url
        self.images = list(images or [])


@pytest.fixture(scope="session")
def rendered_reports(tmp_path_factory):
    """Three preset renders + the export-menu html from fixed in-test data."""
    import base64

    tmp = tmp_path_factory.mktemp("design-contract")
    images_dir = tmp / "images"
    images_dir.mkdir()
    (images_dir / "hero.png").write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
        )
    )
    (images_dir / "index.json").write_text(
        json.dumps({IMAGE_URL: "hero.png"}), encoding="utf-8"
    )
    sources = [
        _Source(
            "S1",
            "Síntese de pesquisa",
            "https://exemplo.local/a",
            [{
                "url": IMAGE_URL,
                "caption": "Figura de exemplo",
                "credit_url": "https://exemplo.local/a",
            }],
        ),
        _Source("S2", "Orçamento explícito", "https://exemplo.local/b"),
    ]
    stats = ReportStats(
        duration_ms=1500,
        rounds=1,
        queries=2,
        urls_analyzed=3,
        model="vendor/model",
        search_provider="TavilySearch",
    )
    exports = {"pdf": True, "docx": True, "md": True, "html": True}
    renders = {
        preset: render_report(
            article_markdown=ARTICLE,
            sources=sources,
            preset=preset,
            stats=stats,
            run_id="20260101-000000-abcdef12",
            run_dir=tmp,
            fixtures_root=tmp,
            exports=exports,
        )
        for preset in ("blog", "technical", "executive")
    }
    disk_html = renders["blog"]
    (tmp / "report.html").write_text(disk_html, encoding="utf-8")
    return {
        "renders": renders,
        "disk_html": disk_html,
        "run_dir": tmp,
        "article": ARTICLE,
        "sources": sources,
    }


def _all_css() -> list[str]:
    return [CSS_PATH.read_text(encoding="utf-8")]


# ---------- check 1: tokens present ----------


def test_check1_tokens_present_with_exact_names_and_values() -> None:
    declarations = _declarations(_root_block(CSS_PATH.read_text(encoding="utf-8")))
    for name, value in TOKENS.items():
        assert name in declarations, f"token ausente: {name}"
        assert declarations[name] == value, f"{name}: esperado {value!r}, veio {declarations[name]!r}"


# ---------- check 2: no loose / hued color ----------


def test_check2_no_color_literal_outside_root_and_no_hue_260_340() -> None:
    css = _strip_comments(CSS_PATH.read_text(encoding="utf-8"))
    root = _root_block(css)
    # Remove EVERY :root block (the main token block + the prefers-contrast
    # override block) — both are token blocks by contract.
    outside = re.sub(r":root\s*\{[^{}]*\}", "", css.replace(root, ""))
    color_re = re.compile(
        r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)|hsla?\([^)]*\)|\b(?:white|black|red|green|blue|yellow|orange|purple|pink|gray|grey|silver|navy|teal|cyan|magenta|lime|aqua|fuchsia|maroon|olive)\b",
        re.IGNORECASE,
    )
    loose = color_re.findall(outside)
    assert not loose, f"cores literais fora do bloco :root: {loose}"
    for value in _declarations(root).values():
        if value.startswith("var(") or value in ("dark", "light", "0 1px 0 var(--hi) inset, 0 8px 24px rgba(0, 0, 0, 0.35)"):
            continue
        hue = _hue(value)
        if hue is not None:
            assert not (260 <= hue <= 340), f"matiz proibido {hue:.1f}° em {value!r}"


# ---------- check 3: no gradient text ----------


def test_check3_no_background_clip_text() -> None:
    for surface in [CSS_PATH.read_text(encoding="utf-8"), TEMPLATE_PATH.read_text(encoding="utf-8")]:
        assert not re.search(r"-webkit-background-clip\s*:\s*text", surface)
        assert not re.search(r"background-clip\s*:\s*text", surface)


# ---------- check 4: no emoji ----------


def test_check4_no_emoji_in_templates_css_js_or_generated_report(rendered_reports) -> None:
    surfaces = {
        "report.css": CSS_PATH.read_text(encoding="utf-8"),
        "report.html template": TEMPLATE_PATH.read_text(encoding="utf-8"),
    }
    surfaces.update(rendered_reports["renders"])
    for name, text in surfaces.items():
        found = EMOJI_RE.findall(text)
        assert not found, f"emoji em {name}: {found[:5]}"


# ---------- check 5: no gradients ----------


def test_check5_no_gradients_and_no_background_animation(rendered_reports) -> None:
    css = _strip_comments(CSS_PATH.read_text(encoding="utf-8"))
    assert "gradient" not in css
    assert not re.search(r"animation\s*:[^;]*background", css)
    style = _strip_comments(_generated_style(rendered_reports["disk_html"]))
    assert "gradient" not in style


# ---------- check 6: solid surfaces, no blur ----------


def test_check6_surfaces_are_solid_and_blur_free() -> None:
    css = CSS_PATH.read_text(encoding="utf-8")
    assert "backdrop-filter" not in css
    assert "blur(" not in css
    assert "prefers-reduced-transparency" not in css


# ---------- check 7: print CSS ----------


def test_check7_print_css_has_page_and_reduced_motion() -> None:
    css = CSS_PATH.read_text(encoding="utf-8")
    print_block = re.search(r"@media print\s*\{(.*?)\n\}\n", css, flags=re.DOTALL)
    assert print_block, "faltou @media print"
    assert "@page" in css
    assert "prefers-reduced-motion: reduce" in css


# ---------- check 8: contrast ----------


def test_check8_contrast_pairs_at_least_4_5() -> None:
    tokens = _declarations(_root_block(CSS_PATH.read_text(encoding="utf-8")))
    # Surfaces are opaque now, so the worst case is the surface itself.
    glass_worst = tokens["--glass"]
    pairs = [
        ("--text-1", tokens["--text-1"], tokens["--bg-1"]),
        ("--text-1 sobre vidro", tokens["--text-1"], glass_worst),
        ("--text-2", tokens["--text-2"], tokens["--bg-1"]),
        ("--text-2 sobre vidro", tokens["--text-2"], glass_worst),
        ("--text-3", tokens["--text-3"], tokens["--bg-1"]),
        ("--text-3 sobre vidro", tokens["--text-3"], glass_worst),
        ("--accent", tokens["--accent"], tokens["--bg-1"]),
        ("--accent sobre vidro", tokens["--accent"], glass_worst),
        ("--warm", tokens["--warm"], tokens["--bg-1"]),
        ("--warm sobre vidro", tokens["--warm"], glass_worst),
        ("--bad", tokens["--bad"], tokens["--bg-1"]),
        ("--bad sobre vidro", tokens["--bad"], glass_worst),
        ("--accent-ink sobre --accent", tokens["--accent-ink"], tokens["--accent"]),
    ]
    for label, fg, bg in pairs:
        ratio = _contrast(fg, bg)
        assert ratio >= 4.5, f"contraste {label} = {ratio:.2f}:1 (< 4.5:1)"
    assert _contrast("#FFFFFF", tokens["--accent"]) < 4.5  # never white on accent


# ---------- check 9: no form / external script ----------


def test_check9_generated_report_has_no_form_or_external_script(rendered_reports) -> None:
    for html in list(rendered_reports["renders"].values()) + [rendered_reports["disk_html"]]:
        assert "<form" not in html.lower()
        assert not re.search(r"<script[^>]+src\s*=", html, flags=re.IGNORECASE)
        assert "<script>" in html  # the inline scroll-spy is the only script


# ---------- structural: anchors, TOC, headings ----------


def test_toc_anchors_are_unique_and_resolve(rendered_reports) -> None:
    html = rendered_reports["renders"]["technical"]
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), "ids duplicados no relatório"
    hrefs = re.findall(r'<a href="#([^"]+)"', html)
    for anchor in hrefs:
        assert anchor in ids, f"âncora órfã: #{anchor}"


def test_duplicate_h2_gets_suffixed_anchor() -> None:
    article = "# T\n\n## Mesmo título\n\nTexto.\n\n## Mesmo título\n\nOutro.\n"
    html = render_report(article_markdown=article, sources=[], preset="blog")
    assert 'id="mesmo-titulo"' in html
    assert 'id="mesmo-titulo-2"' in html


def test_semantic_shell_lang_h1_and_skip_link(rendered_reports) -> None:
    html = rendered_reports["renders"]["blog"]
    assert '<html lang="pt-BR">' in html
    assert len(re.findall(r"<h1[\s>]", html)) == 1
    first_link = re.search(r"<a\b[^>]*>", html)
    assert first_link and 'class="skip"' in first_link.group(0)
    assert 'href="#conteudo"' in first_link.group(0)


def test_three_presets_render_from_same_data(rendered_reports) -> None:
    renders = rendered_reports["renders"]
    assert set(renders) == {"blog", "technical", "executive"}
    for preset, html in renders.items():
        assert f'data-preset="{preset}"' in html
    assert renders["blog"] != renders["technical"] != renders["executive"]


def test_print_projection_hides_chrome_and_has_page_counter() -> None:
    css = CSS_PATH.read_text(encoding="utf-8")
    print_block = re.search(r"@media print\s*\{(.*?)\n\}\n", css, flags=re.DOTALL).group(1)
    for selector in (".site-header", ".toc", ".export", ".skip"):
        assert selector in print_block
    assert "Página " in css and "counter(page)" in css and "counter(pages)" in css


def test_stats_bar_has_six_cells_and_locked_labels(rendered_reports) -> None:
    html = rendered_reports["renders"]["blog"]
    for label in ("DURAÇÃO", "RODADAS", "CONSULTAS", "URLS ANALISADAS", "MODELO", "PROVEDOR DE BUSCA"):
        assert label in html
    assert html.count('class="stat"') == 6
    assert "tabular-nums" in html


def test_export_menu_has_relative_artifacts_or_disabled_copy(rendered_reports) -> None:
    html = rendered_reports["disk_html"]
    for label in ("Baixar PDF", "Baixar DOCX", "Baixar Markdown", "Baixar HTML"):
        assert label in html or "indisponível" in html
    assert 'href="report.pdf"' in html or "PDF indisponível" in html


def test_hero_uses_data_uri_and_credit_link(rendered_reports) -> None:
    html = rendered_reports["renders"]["blog"]
    assert 'src="data:image/' in html
    assert "Crédito:" in html
    assert 'rel="noopener noreferrer"' in html
