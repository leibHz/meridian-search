"""SourceRegistry + URL normalization matrix — the D-12/SRC-01 identity layer.

Proven behaviors of app/models/source.py:
- normalization strips the fragment and EXACTLY the mandated UTM-style
  noise parameters (utm_* variants + gclid/fbclid/mc_cid/mc_eid), keeping
  everything else byte-identical (no lowercasing, no host folding, no
  trailing-slash games — parameter aliasing is the only dedup, T-02-01);
- stable S-ids assigned at FIRST registration in registration order;
  re-registering an already-registered normalized URL returns the existing
  id with no duplicate row (append-only, never renumbered — D-12 one-way);
- image entries ride onto Source.images VERBATIM at registration (the
  registry stores, it does not judge — plan-06's verify-stage ImageService
  validates them later); registration without images defaults to [];
- sources.json is persisted append-first per registration; a registry
  rebuilt over the same run folder rehydrates and dedups against the
  persisted state (round-trip);
- lookup(id) and list() expose the registration order for the later
  citation/review stages.

Offline only: pure functions + UTF-8 JSON file persistence under tmp_path.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.models.source import SourceRegistry, normalize_url

# ---------- normalization: the exact strip list (T-02-01 pin) ----------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # fragment removed
        ("https://x.org/artigo#seção-2", "https://x.org/artigo"),
        # each tracked utm_* variant stripped
        ("https://x.org/p?a=1&utm_source=nl", "https://x.org/p?a=1"),
        ("https://x.org/p?a=1&utm_medium=email", "https://x.org/p?a=1"),
        ("https://x.org/p?a=1&utm_campaign=v2", "https://x.org/p?a=1"),
        ("https://x.org/p?a=1&utm_term=k", "https://x.org/p?a=1"),
        ("https://x.org/p?a=1&utm_content=b", "https://x.org/p?a=1"),
        ("https://x.org/p?a=1&utm_id=9", "https://x.org/p?a=1"),
        # the four tracked click/campaign ids stripped
        ("https://x.org/p?a=1&gclid=abc", "https://x.org/p?a=1"),
        ("https://x.org/p?a=1&fbclid=xyz", "https://x.org/p?a=1"),
        ("https://x.org/p?a=1&mc_cid=123", "https://x.org/p?a=1"),
        ("https://x.org/p?a=1&mc_eid=456", "https://x.org/p?a=1"),
        # several noise params at once; query dies when all params are noise
        (
            "https://x.org/p?utm_source=a&utm_medium=b&gclid=c",
            "https://x.org/p",
        ),
        # case-insensitive parameter NAME match, value untouched
        ("https://x.org/p?a=1&UTM_Source=NL", "https://x.org/p?a=1"),
        # non-noise parameters are KEPT verbatim
        (
            "https://x.org/p?q=energia&page=2&utm_source=x",
            "https://x.org/p?q=energia&page=2",
        ),
    ],
)
def test_normalize_url_strips_exactly_the_mandated_noise(raw: str, expected: str) -> None:
    assert normalize_url(raw) == expected


@pytest.mark.parametrize(
    "clean",
    [
        "https://exemplo-offline.local/artigos/sintese-verificada",
        "http://X.org/PaTh?Keep=1",
        "https://x.org/a/b/c",
    ],
)
def test_clean_urls_stay_byte_identical(clean: str) -> None:
    """No lowercasing, no host folding, no trailing-slash strip: the ONLY
    transformations are the fragment + the exact noise list (D-12)."""
    assert normalize_url(clean) == clean


# ---------- registration: stable ids, dedup, order, images ----------


def test_register_assigns_stable_ids_in_first_registration_order() -> None:
    registry = SourceRegistry()
    first = registry.register("https://a.org/um", title="Um")
    second = registry.register("https://b.org/dois", title="Dois")
    third = registry.register("https://c.org/tres")
    assert (first, second, third) == ("S1", "S2", "S3")
    assert [source.id for source in registry.list()] == ["S1", "S2", "S3"]


def test_reregistering_normalized_url_returns_existing_id_without_duplicate() -> None:
    registry = SourceRegistry()
    first = registry.register("https://a.org/um?utm_source=nl#topo", title="original")
    again = registry.register("https://a.org/um#outro-fragmento", title="tentativa-tardia")
    assert again == first == "S1"
    assert len(registry) == 1  # no duplicate row (append-only, D-12)
    assert registry.lookup("S1").title == "original"  # first registration wins


def test_register_records_images_verbatim_at_registration() -> None:
    registry = SourceRegistry()
    raw_images = [
        {"url": "https://a.org/img/f.jpg", "description": "Figura F"},
        {"url": "https://a.org/img/g.png", "description": "Figura G", "extra": "campo-livre"},
    ]
    registry.register("https://a.org/um", images=raw_images)
    stored = registry.lookup("S1").images
    assert stored == raw_images  # verbatim — registry stores, does not judge
    stored[0]["description"] = "mutado"
    assert raw_images[0]["description"] == "Figura F"  # defensive copy, no aliasing


def test_register_without_images_defaults_to_empty_list() -> None:
    registry = SourceRegistry()
    registry.register("https://a.org/sem-imagens")
    assert registry.lookup("S1").images == []


def test_lookup_unknown_id_returns_none() -> None:
    assert SourceRegistry().lookup("S99") is None


# ---------- persistence: sources.json round-trip (SRC-01) ----------


def test_sources_json_persisted_append_first_per_registration(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    registry = SourceRegistry(run_dir)
    registry.register("https://a.org/um?utm_source=x", title="Um")
    path = run_dir / "sources.json"
    assert path.is_file()  # file exists after the FIRST registration
    first_snapshot = json.loads(path.read_text(encoding="utf-8"))
    assert [row["id"] for row in first_snapshot] == ["S1"]

    registry.register("https://b.org/dois")
    second_snapshot = json.loads(path.read_text(encoding="utf-8"))
    assert [row["id"] for row in second_snapshot] == ["S1", "S2"]  # append-first
    assert second_snapshot[0] == first_snapshot[0]  # prior rows byte-stable


def test_registry_round_trip_over_the_same_run_folder(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    first = SourceRegistry(run_dir)
    first.register("https://a.org/um#frag", title="Um", content="texto")
    first.register("https://b.org/dois?gclid=z", title="Dois")

    rebuilt = SourceRegistry(run_dir)  # fresh instance over the same folder
    assert len(rebuilt) == 2
    assert rebuilt.register("https://a.org/um?utm_source=novo") == "S1"  # dedup vs disk
    assert rebuilt.register("https://c.org/tres") == "S3"  # order continues, no renumber
    assert rebuilt.lookup("S2").title == "Dois"
    assert rebuilt.lookup("S1").normalized == "https://a.org/um"  # stored normalized


def test_in_memory_registry_writes_nothing(tmp_path: Path) -> None:
    registry = SourceRegistry()
    registry.register("https://a.org/um")
    assert registry.path is None
    assert not (tmp_path / "sources.json").exists()
