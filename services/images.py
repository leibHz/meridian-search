"""ImageService — search-result image-metadata validation (SRC-04, D-14).

Metadata-only by phase boundary: the verify stage does NO byte downloads (a
live-only concern, exercised in Phase 5) and NO hero rendering (Phase 3,
REPT-02). The raw image entries arrived on the search results and were stored
VERBATIM on `Source.images[]` at registration time (plan 03 — the registry
stores, it does not judge); this service is the judging half that runs in the
verify stage (plan 06, D-14/SC3):

- `description` present and materially usable (shape-level check: a
  non-blank string — not a semantic net; lexical-overlap relevance stays
  out of scope by A6);
- `caption` available, defaulting from the description when clean (a raw
  caption wins when it is a usable non-blank string);
- `credit_url` points at the ORIGINATING PAGE URL — the registered
  source's own URL, never a value contributed by the untrusted entry
  (T-02-02: a forged `credit_url`/`page_url` field inside search-result
  metadata can never land; the credit link is derived from the registry
  row by construction);
- image `url` must be a non-empty http(s) URL (shape check) — javascript:/
  data: scheme games are rejected before the persisted pair ever reaches
  Phase 3's renderer;
- broken/out-of-scope entries are REJECTED with a deterministic pt-BR
  warning — never a crash;
- a source with ZERO images is a no-op success: the run completes
  unaffected (the no-images contract, D-14).

Persistence (SC3): the normalized `(url, caption, credit_url)` entries
are written back onto the run's sources.json through a `SourceRegistry`
method (`apply_normalized_images`) — models own their persistence; this
service never touches the file itself. The persisted caption+credit pair
is exactly what Phase 3's REPT-02 hero consumes.

`collect_review_images` (reviewer stage) builds bounded multimodal previews
for cited source images: SSRF-gated download, size/type checks (PNG/JPEG/
WebP), base64 data URLs, and deterministic pt-BR warnings on any failure.
"""

from __future__ import annotations

import base64
import urllib.request
from urllib.parse import urlparse

from services.reading import is_public_http_url

# The normalized entry keys persisted on Source.images[] (SC3 persistence
# shape — the raw {url, description} entries are REPLACED by these).
IMAGE_KEYS = ("url", "caption", "credit_url")

# Reviewer vision bounds: one image per cited source, capped in count/size.
MAX_REVIEW_IMAGES = 4
MAX_REVIEW_IMAGE_BYTES = 1_000_000
REVIEW_IMAGE_TIMEOUT = 10

# Deterministic pt-BR product strings (fail-closed convention, test-locked).
R_IMAGE_BAD_SHAPE = (
    "entrada de imagem descartada (formato inválido) — fonte {sid}, índice {index}"
)
R_IMAGE_NO_URL = (
    "entrada de imagem descartada (URL ausente ou ilegível) — fonte {sid}, índice {index}"
)
R_IMAGE_BAD_SCHEME = (
    "entrada de imagem descartada (esquema não http(s)) — fonte {sid}: {url}"
)
R_IMAGE_NO_DESCRIPTION = (
    "entrada de imagem descartada (descrição ausente) — fonte {sid}: {url}"
)
R_REVIEW_IMAGE_FAILED = (
    "imagem da fonte {sid} não carregada para revisão: {detail}"
)


def _usable_text(value: object) -> str:
    """Coerce to a stripped string; '' marks an unusable value."""
    if not isinstance(value, str):
        return ""
    return value.strip()


def _is_http_url_shape(url: str) -> bool:
    try:
        return urlparse(url).scheme.lower() in ("http", "https")
    except ValueError:
        return False


def image_mime_type(data: bytes) -> str | None:
    """Return the image MIME from magic bytes (PNG/JPEG/WebP only)."""
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _download_review_image(url: str) -> bytes:
    """SSRF-gated, size-capped image preview download for the reviewer."""
    if not is_public_http_url(url):
        raise ValueError("URL de imagem fora da política (esquema/host não público)")
    request = urllib.request.Request(
        url, headers={"User-Agent": "MeridianSearch/1.0"}
    )
    with urllib.request.urlopen(
        request, timeout=REVIEW_IMAGE_TIMEOUT
    ) as response:  # noqa: S310
        data = response.read(MAX_REVIEW_IMAGE_BYTES + 1)
    if len(data) > MAX_REVIEW_IMAGE_BYTES:
        raise ValueError("imagem excede o limite de tamanho da revisão")
    return data


def collect_review_images(
    notes,
    registry,
    *,
    include_images: bool = True,
    loader=None,
    limit: int = MAX_REVIEW_IMAGES,
) -> tuple[list[dict], list[str]]:
    """Build multimodal image parts for the reviewer from cited sources.

    One normalized image per source cited in `notes` (first valid survivor,
    matching what the report later selects), capped by `limit`. Metadata is
    normalized through `ImageService` (public http(s) URL, caption derived
    from the registry/description). Returns `(images, warnings)` where each
    image carries `source_id`, `url`, `caption` and a base64 `data_url`.
    Broken downloads degrade to a deterministic pt-BR warning, never raise.
    """
    if not include_images or registry is None:
        return [], []
    service = ImageService()
    loader = loader or _download_review_image
    selected: list[dict] = []
    warnings: list[str] = []
    seen_sources: set[str] = set()
    seen_urls: set[str] = set()
    for note in notes or []:
        if not isinstance(note, dict):
            continue
        sid = str(note.get("source_id") or "").strip()
        if not sid or sid in seen_sources:
            continue
        seen_sources.add(sid)
        source = registry.lookup(sid)
        if source is None:
            continue
        normalized, _warnings = service.validate_source(source)
        if not normalized:
            # Tolerate already-normalized verify-shaped entries too (url +
            # caption), so direct callers/tests seeding normalized rows work.
            normalized = [
                {
                    "url": _usable_text(entry.get("url")),
                    "caption": _usable_text(entry.get("caption")),
                    "credit_url": str(getattr(source, "url", "")),
                }
                for entry in (getattr(source, "images", None) or [])
                if isinstance(entry, dict)
                and _usable_text(entry.get("url"))
                and _usable_text(entry.get("caption"))
                and _is_http_url_shape(_usable_text(entry.get("url")))
            ]
        if not normalized:
            continue
        entry = normalized[0]
        url = entry["url"]
        if url in seen_urls:
            continue
        if len(selected) >= max(int(limit), 0):
            break
        seen_urls.add(url)
        try:
            data = loader(url)
            if len(data) > MAX_REVIEW_IMAGE_BYTES:
                raise ValueError("imagem excede o limite de tamanho da revisão")
            mime = image_mime_type(data)
            if mime is None:
                raise ValueError("formato de imagem não suportado (PNG/JPEG/WebP)")
        except Exception as error:  # noqa: BLE001 — degradation, never crash
            warnings.append(
                R_REVIEW_IMAGE_FAILED.format(sid=sid, detail=str(error)[:200])
            )
            continue
        encoded = base64.b64encode(data).decode("ascii")
        selected.append(
            {
                "source_id": sid,
                "url": url,
                "caption": entry.get("caption", ""),
                "data_url": f"data:{mime};base64,{encoded}",
            }
        )
    return selected, warnings


class ImageService:
    """Validate/normalize one registered source's raw image entries (D-14)."""

    def validate_source(self, source) -> tuple[list[dict], list[str]]:
        """Return (normalized_entries, warnings) for one registry source.

        `normalized_entries` are `{'url', 'caption', 'credit_url'}` dicts
        in entry order (only the survivors); `warnings` carries one
        deterministic pt-BR line per rejected entry. A source with zero
        images returns `([], [])` — no-op success, never an error (D-14).
        The `source` argument is the registry row itself, so the credit
        link always matches a registered page URL by construction.
        """
        raw_entries = list(getattr(source, "images", None) or [])
        if not raw_entries:
            return [], []  # zero images ⇒ the run continues unaffected
        sid = str(getattr(source, "id", "?"))
        page_url = str(getattr(source, "url", ""))
        normalized: list[dict] = []
        warnings: list[str] = []
        for index, entry in enumerate(raw_entries):
            if not isinstance(entry, dict):
                warnings.append(R_IMAGE_BAD_SHAPE.format(sid=sid, index=index))
                continue
            url = _usable_text(entry.get("url"))
            if not url:
                warnings.append(R_IMAGE_NO_URL.format(sid=sid, index=index))
                continue
            try:
                scheme = urlparse(url).scheme.lower()
            except ValueError:
                scheme = ""
            if scheme not in ("http", "https"):
                warnings.append(R_IMAGE_BAD_SCHEME.format(sid=sid, url=url))
                continue
            description = _usable_text(entry.get("description"))
            if not description:
                warnings.append(R_IMAGE_NO_DESCRIPTION.format(sid=sid, url=url))
                continue
            # Caption: a usable raw caption wins; otherwise it defaults from
            # the (clean, non-blank) description.
            caption = _usable_text(entry.get("caption")) or description
            # credit_url is DERIVED from the registered page — a forged
            # credit/page field inside the untrusted entry never lands (T-02-02).
            normalized.append(
                {"url": url, "caption": caption, "credit_url": page_url}
            )
        return normalized, warnings
