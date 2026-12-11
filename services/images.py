"""ImageService — search-result image-metadata validation (SRC-04, D-14).

Metadata-only by phase boundary: NO byte downloads (a live-only concern,
exercised in Phase 5) and NO hero rendering (Phase 3, REPT-02). The raw
image entries arrived on the search results and were stored VERBATIM on
`Source.images[]` at registration time (plan 03 — the registry stores, it
does not judge); this service is the judging half that runs in the verify
stage (plan 06, D-14/SC3):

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
"""

from __future__ import annotations

from urllib.parse import urlparse

# The normalized entry keys persisted on Source.images[] (SC3 persistence
# shape — the raw {url, description} entries are REPLACED by these).
IMAGE_KEYS = ("url", "caption", "credit_url")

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


def _usable_text(value: object) -> str:
    """Coerce to a stripped string; '' marks an unusable value."""
    if not isinstance(value, str):
        return ""
    return value.strip()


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
