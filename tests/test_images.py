"""ImageService matrix — services/images.py + the SC3 persistence (02-06 Task 1).

SRC-04/D-14 as built: metadata-only validation (NO byte downloads, NO
rendering — Phase 5/Phase 3 concerns), the no-images contract (a source
with zero image entries is a no-op success), rejection with pt-BR
warnings for broken/out-of-scope entries, and the credit link DERIVED
from the registered page (a forged credit field inside untrusted search
metadata never lands — T-02-02).

Persistence (SC3): the verify stage runs the service over every
registry row and writes the normalized (url, caption, credit_url)
entries back into sources.json THROUGH the SourceRegistry
(`apply_normalized_images` — models own persistence; the service never
touches the file). The run-level test round-trips the file from disk:
the matching source id holds a normalized entry with caption and
credit_url pointing at the originating page URL, and the rejected entry
is absent from the persisted record.

Unit level only: no network, no provider, no fixture transcript.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.models.source import Source, SourceRegistry  # noqa: E402
from services.images import (  # noqa: E402
    IMAGE_KEYS,
    R_IMAGE_BAD_SCHEME,
    R_IMAGE_BAD_SHAPE,
    R_IMAGE_NO_DESCRIPTION,
    R_IMAGE_NO_URL,
    ImageService,
)

_PAGE_URL = "https://exemplo-offline.local/artigos/pagina-imagens"


def _source(images: list) -> Source:
    """A registry-shaped Source carrying raw image entries verbatim."""
    return Source(
        id="S1",
        url=_PAGE_URL,
        normalized=_PAGE_URL,
        title="Página com imagens",
        content="Conteúdo da página.",
        images=list(images),
    )


# ---------- accept: the normalized triple ----------


def test_validate_accepts_well_formed_entries() -> None:
    service = ImageService()
    source = _source(
        [
            {
                "url": "https://exemplo-offline.local/imagens/fig1.jpg",
                "description": "Figura de exemplo: painéis residenciais",
            }
        ]
    )
    normalized, warnings = service.validate_source(source)
    assert normalized == [
        {
            "url": "https://exemplo-offline.local/imagens/fig1.jpg",
            "caption": "Figura de exemplo: painéis residenciais",
            "credit_url": _PAGE_URL,  # the credit links at the ORIGINATING page
        }
    ]
    assert warnings == []
    assert tuple(normalized[0].keys()) == IMAGE_KEYS  # exactly the SC3 shape


def test_validate_prefers_a_clean_raw_caption_over_the_description() -> None:
    service = ImageService()
    source = _source(
        [
            {
                "url": "https://exemplo-offline.local/imagens/fig2.jpg",
                "description": "Descrição longa da figura para busca",
                "caption": "Legenda curta fornecida pelo resultado",
            }
        ]
    )
    normalized, _ = service.validate_source(source)
    assert normalized[0]["caption"] == "Legenda curta fornecida pelo resultado"


# ---------- reject: broken/out-of-scope entries never crash ----------


def test_validate_rejects_entry_without_usable_url() -> None:
    service = ImageService()
    source = _source(
        [
            {"description": "Sem URL nenhuma"},
            {"url": "   ", "description": "URL em branco"},
        ]
    )
    normalized, warnings = service.validate_source(source)
    assert normalized == []
    assert warnings == [
        R_IMAGE_NO_URL.format(sid="S1", index=0),
        R_IMAGE_NO_URL.format(sid="S1", index=1),
    ]


def test_validate_rejects_non_http_schemes() -> None:
    service = ImageService()
    evil_url = "javascript:alert('xss')"
    source = _source(
        [
            {"url": evil_url, "description": "Figura maliciosa"},
            {"url": "data:image/png;base64,AAAA", "description": "Figura inline"},
        ]
    )
    normalized, warnings = service.validate_source(source)
    assert normalized == []  # scheme games never reach the persisted pair
    assert warnings == [
        R_IMAGE_BAD_SCHEME.format(sid="S1", url=evil_url),
        R_IMAGE_BAD_SCHEME.format(sid="S1", url="data:image/png;base64,AAAA"),
    ]


def test_validate_rejects_entry_without_description() -> None:
    service = ImageService()
    url = "https://exemplo-offline.local/imagens/sem-descricao.jpg"
    source = _source([{"url": url}, {"url": url, "description": "   "}])
    normalized, warnings = service.validate_source(source)
    assert normalized == []
    assert warnings == [
        R_IMAGE_NO_DESCRIPTION.format(sid="S1", url=url),
        R_IMAGE_NO_DESCRIPTION.format(sid="S1", url=url),
    ]


def test_validate_never_crashes_on_garbage_entries() -> None:
    """Garbage shapes answer with warnings, never an exception. The
    Source MODEL itself types images as list[dict], so the truly shapeless
    cases ride a Bare row (the registry never persists them; the service
    still degrades every input deterministically)."""
    service = ImageService()

    class Bare:
        id = "S1"
        url = _PAGE_URL
        images = [None, "uma string", 42, {}, {"url": 123, "description": "url não-string"}]

    normalized, warnings = service.validate_source(Bare())
    assert normalized == []
    assert len(warnings) == 5  # every broken shape answered, none raised
    assert warnings[0] == R_IMAGE_BAD_SHAPE.format(sid="S1", index=0)
    assert warnings[4] == R_IMAGE_NO_URL.format(sid="S1", index=4)


def test_validate_reject_count_survives_beside_valid_entries() -> None:
    service = ImageService()
    good = "https://exemplo-offline.local/imagens/boa.jpg"
    source = _source(
        [
            {"url": good, "description": "Figura boa"},
            {"url": "javascript:x", "description": "Figura ruim"},
        ]
    )
    normalized, warnings = service.validate_source(source)
    assert [entry["url"] for entry in normalized] == [good]
    assert warnings == [R_IMAGE_BAD_SCHEME.format(sid="S1", url="javascript:x")]


# ---------- the no-images contract (D-14) ----------


def test_validate_zero_images_is_a_noop_success() -> None:
    service = ImageService()
    normalized, warnings = service.validate_source(_source([]))
    assert normalized == []
    assert warnings == []


def test_validate_source_without_images_attribute() -> None:
    """A registry row always carries `images` — but the service degrades
    to the zero-images no-op for any shapeless input, never a crash."""
    service = ImageService()

    class Bare:
        id = "S9"
        url = "https://exemplo.com/pagina"

    normalized, warnings = service.validate_source(Bare())
    assert normalized == []
    assert warnings == []


# ---------- T-02-02: the credit link is never untrusted input ----------


def test_forged_credit_link_never_lands() -> None:
    """The raw entry carries a forged `credit_url`/`page_url` pointing at
    an attacker page: the normalized credit STILL points at the registered
    originating page — untrusted metadata never contributes the credit."""
    service = ImageService()
    source = _source(
        [
            {
                "url": "https://exemplo-offline.local/imagens/fig3.jpg",
                "description": "Figura com crédito forjado",
                "credit_url": "https://evil.example.com/credito-falso",
                "page_url": "https://evil.example.com/pagina-falsa",
            }
        ]
    )
    normalized, warnings = service.validate_source(source)
    assert warnings == []
    assert normalized[0]["credit_url"] == _PAGE_URL  # the registry row's URL wins


# ---------- the SourceRegistry write-back (SC3 persistence) ----------


def test_apply_normalized_images_persists_and_replaces(tmp_path: Path) -> None:
    registry = SourceRegistry(tmp_path)
    sid = registry.register(
        _PAGE_URL,
        title="Página com imagens",
        images=[{"url": "https://exemplo-offline.local/imagens/bruta.jpg",
                 "description": "Entrada cruda"},
                {"url": "javascript:x", "description": "Entrada quebrada"}],
    )
    service = ImageService()
    source = registry.lookup(sid)
    normalized, _warnings = service.validate_source(source)
    registry.apply_normalized_images(sid, normalized)

    # Round-trip FROM DISK: the persisted record holds ONLY the survivor.
    persisted = json.loads((tmp_path / "sources.json").read_text(encoding="utf-8"))
    assert persisted[0]["images"] == [
        {
            "url": "https://exemplo-offline.local/imagens/bruta.jpg",
            "caption": "Entrada cruda",
            "credit_url": _PAGE_URL,
        }
    ]
    assert "Entrada quebrada" not in json.dumps(persisted)

    # Idempotent: applying the same normalized list again writes the same bytes.
    first = (tmp_path / "sources.json").read_text(encoding="utf-8")
    registry.apply_normalized_images(sid, normalized)
    assert (tmp_path / "sources.json").read_text(encoding="utf-8") == first


def test_apply_normalized_images_refuses_unknown_source(tmp_path: Path) -> None:
    registry = SourceRegistry(tmp_path)
    try:
        registry.apply_normalized_images("S99", [])
    except LookupError:
        pass  # the typed refusal — the write-back only takes registry rows
    else:
        raise AssertionError("unknown source id must raise LookupError")

