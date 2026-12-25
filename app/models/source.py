"""Source model + SourceRegistry — the evidence domain's identity layer (SRC-01/D-12).

Models own persistence (MVC-without-DAO decision): `Source` is the record
shape and `SourceRegistry` owns its own `sources.json` file inside the run
folder — no DAO/Repository layer anywhere.

Locked invariants (D-12, one-way reversibility — S-ids get baked into
produced articles and are NEVER renumbered):

- append-only by NORMALIZED url: `register()` strips the fragment plus the
  UTM-style parameter noise (every `utm_*` variant plus gclid, fbclid,
  mc_cid, mc_eid) before keying. Everything else about the URL stays
  byte-identical — no lowercasing, no host folding, no trailing-slash
  games: parameter aliasing is the ONLY dedup performed (T-02-01 makes
  id-aliasing through parameter games detectable because the strip list is
  exact and test-pinned);
- stable ids S1..Sn assigned at FIRST registration in registration order;
  re-registering an already-known normalized url returns the existing id
  with no duplicate row (first registration's title/content/images win —
  the registry is append-only);
- `sources.json` is updated append-first per registration; every write is
  atomic (temp file + os.replace) so the file always reflects the registry
  state as of the last successful registration (crash-safe by
  construction, mirroring the trace.json append-all posture);
- image entries ride onto `Source.images` VERBATIM at registration — the
  registry stores, it does not judge: validation/normalization belongs to
  plan-06's ImageService in the verify stage (the SC3 persistence pairing;
  D-14 keeps acquisition out of this layer).

No randomness anywhere: ids derive from list length, normalization is a
pure function, persistence is deterministic UTF-8 JSON.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

# The mandated noise-parameter strip list (D-12/T-02-01): every `utm_*`
# variant plus the four tracked click/campaign ids. Matched
# case-insensitively against the parameter NAME only — values are never
# inspected (the registry stores, it does not judge).
_NOISE_PREFIXES = ("utm_",)
_NOISE_NAMES = frozenset({"gclid", "fbclid", "mc_cid", "mc_eid"})


def _is_noise_param(kv: str) -> bool:
    """True when the `name=value` pair carries one of the noise params."""
    name = kv.split("=", 1)[0].strip().lower()
    return name in _NOISE_NAMES or name.startswith(_NOISE_PREFIXES)


def normalize_url(url: str) -> str:
    """Strip the fragment + UTM-style noise; keep everything else verbatim.

    Pure function (no I/O, no randomness): the fragment is removed, noise
    parameters are dropped from the query string, and the remaining URL —
    scheme, host, path, surviving parameters, casing — is byte-identical
    to the input. A query that loses ALL its parameters loses the `?` too.
    """
    base = url.split("#", 1)[0]
    scheme, sep, rest = base.partition("://")
    if "?" in rest:
        path, _, query = rest.partition("?")
        kept = [kv for kv in query.split("&") if not _is_noise_param(kv)]
        rest = path + ("?" + "&".join(kept) if kept else "")
    return f"{scheme}://{rest}" if sep else rest


class Source(BaseModel):
    """One registered evidence source (D-12) — the record + its own file.

    `images` holds the search-result page's raw image metadata EXACTLY as
    received at registration time (verbatim entries, no validation —
    plan-06's verify-stage ImageService judges them later and persists the
    normalized url/caption/credit_url triple back into sources.json).
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    url: str
    normalized: str
    title: str = ""
    content: str = ""
    images: list[dict] = Field(default_factory=list)


class SourceRegistry:
    """Append-only url→S-id registry owning its sources.json (D-12).

    Constructed with the run folder it persists into (None keeps the
    registry in-memory — tests and non-persisting callers); when the file
    already exists the constructor loads it first, so a registry rebuilt
    over the same run folder dedups against the persisted state.
    """

    def __init__(self, run_dir: Path | None = None) -> None:
        self._run_dir = Path(run_dir) if run_dir is not None else None
        self._by_url: dict[str, str] = {}  # normalized url -> S-id
        self._sources: list[Source] = []  # append-only; registration order
        self._load()

    # ---------- the registration path (the ONE id-assignment site) ----------

    def register(
        self,
        url: str,
        *,
        title: str = "",
        content: str = "",
        images: list[dict] | None = None,
    ) -> str:
        """Return the stable S-id for `url`, registering it on first sight.

        Idempotent per normalized url: a repeat registration (even with a
        different fragment/noise wrapper or different metadata) returns the
        EXISTING id and writes nothing — append-only, never renumbered.
        """
        key = normalize_url(url)
        existing = self._by_url.get(key)
        if existing is not None:
            return existing
        source = Source(
            id=f"S{len(self._sources) + 1}",
            url=url,
            normalized=key,
            title=title,
            content=content,
            images=list(images or []),
        )
        self._by_url[key] = source.id
        self._sources.append(source)
        self._save()
        return source.id

    # ---------- read paths for the later stages (citations, review) ----------

    def lookup(self, source_id: str) -> Source | None:
        """Return the Source carrying `source_id`, or None (unknown id)."""
        for source in self._sources:
            if source.id == source_id:
                return source
        return None

    def list(self) -> list[Source]:
        """All sources in first-registration (S-id) order."""
        return list(self._sources)

    def __len__(self) -> int:
        return len(self._sources)

    # ---------- image write-back (SC3 persistence — verify stage, plan 06) ----------

    def apply_normalized_images(self, source_id: str, images: list[dict]) -> None:
        """Replace one source's raw image entries with the verify-stage
        normalized `(url, caption, credit_url)` dicts and re-persist
        sources.json (SC3: the persisted caption+credit pair is what
        Phase 3's REPT-02 hero consumes).

        The ONLY writer for this mutation: the verify stage calls it once
        per registry row with the ImageService's normalized output — the
        service itself never touches the file (models own persistence,
        no DAO). The raw list is REPLACED, never merged, so rejected
        entries cannot survive in the persisted record; the write is the
        same atomic temp+os.replace as every registry save. Idempotent:
        applying the same normalized list twice writes identical bytes.
        """
        source = self.lookup(source_id)
        if source is None:
            raise LookupError(f"unknown source id: {source_id!r}")
        source.images = [dict(entry) for entry in images]
        self._save()

    def reject_images(self, urls: list[str] | set[str]) -> list[tuple[str, str]]:
        """Remove images whose URL is in `urls`; return `[(source_id, url)]`.

        The reviewer's multimodal pass uses this to drop images it judged
        unrelated to the source/section. Only listed URLs are removed; the
        next persistence is the same atomic write. Unknown URLs are a no-op
        (never an error).
        """
        wanted = {str(url).strip() for url in urls if str(url).strip()}
        if not wanted:
            return []
        removed: list[tuple[str, str]] = []
        changed = False
        for source in self._sources:
            kept: list[dict] = []
            for entry in source.images:
                url = str(entry.get("url", "")).strip() if isinstance(entry, dict) else ""
                if url and url in wanted:
                    removed.append((source.id, url))
                    changed = True
                    continue
                kept.append(entry)
            if len(kept) != len(source.images):
                source.images = kept
        if changed:
            self._save()
        return removed

    # ---------- persistence (models own their file; no DAO) ----------

    @property
    def path(self) -> Path | None:
        """The sources.json path, or None for an in-memory registry."""
        return self._run_dir / "sources.json" if self._run_dir is not None else None

    def _save(self) -> None:
        """Append-first atomic write: temp file, then os.replace."""
        path = self.path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            [source.model_dump() for source in self._sources],
            ensure_ascii=False,
            indent=2,
        )
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)

    def _load(self) -> None:
        """Rehydrate from an existing sources.json (idempotent bootstrap)."""
        path = self.path
        if path is None or not path.is_file():
            return
        raw = json.loads(path.read_text(encoding="utf-8"))
        for item in raw:
            source = Source.model_validate(item)
            if source.normalized in self._by_url:
                continue  # corrupted duplicate rows never renumber ids
            self._by_url[source.normalized] = source.id
            self._sources.append(source)
