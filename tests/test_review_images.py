"""Reviewer multimodal images: attach cited source images, reject irrelevant."""

from __future__ import annotations

import base64
import json

from app.agents.reviewer import _R_IMAGE_REJECTED, ReviewerAgent
from app.config import Settings
from app.models.source import SourceRegistry
from core.providers import LLMResponse
from services.images import collect_review_images

PNG = b"\x89PNG\r\n\x1a\nfake-image-bytes"
DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")
IMAGE_URL = "https://cdn.example.org/grafico.png"


class _Trace:
    def __init__(self):
        self.events = []

    def emit(self, *args, **kwargs):
        self.events.append((args, kwargs))


class _ScriptedLLM:
    def __init__(self, payload: dict):
        self.payload = payload
        self.requests = []

    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        self.requests.append({"messages": json.loads(json.dumps(messages)), "tools": tools})
        return LLMResponse(
            content="",
            tool_calls=[
                {
                    "id": "call-review",
                    "name": "emit_review",
                    "arguments": json.dumps(self.payload, ensure_ascii=False),
                }
            ],
            reasoning_details=None,
            usage={"total_tokens": 12},
            finish_reason="tool_calls",
        )


def _payload(rejected_images=None):
    return {
        "sections": [
            {
                "section": "Contexto",
                "criteria": [
                    {"criterion": "Fonte primária", "met": True, "reason": "citada"}
                ],
                "open_subquestions": [],
            }
        ],
        "rejected_images": list(rejected_images or []),
    }


def _registry_with_image(tmp_path):
    registry = SourceRegistry(tmp_path)
    sid = registry.register(
        "https://example.org/fonte",
        title="Fonte",
        content="texto",
        images=[
            {"url": IMAGE_URL, "description": "Gráfico de custos"},
        ],
    )
    return registry, sid


def _notes(sid):
    return [
        {
            "source_id": sid,
            "sub_question": "Quanto custa?",
            "evidence": "gráfico",
            "relevance": "responde",
            "round": 1,
        }
    ]


def test_reviewer_attaches_cited_source_image_as_multimodal_message(tmp_path):
    registry, sid = _registry_with_image(tmp_path)
    llm = _ScriptedLLM(_payload())
    trace = _Trace()
    loaded = []

    def loader(url):
        loaded.append(url)
        return PNG

    reviewer = ReviewerAgent(
        stage="review",
        settings=Settings(_env_file=None),
        llm=llm,
        trace=trace,
        registry=registry,
        known_notes=_notes(sid),
        image_loader=loader,
    )

    review = reviewer.run_review()

    assert review is not None
    assert loaded == [IMAGE_URL]
    content = llm.requests[0]["messages"][0]["content"]
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    image_parts = [part for part in content if part["type"] == "image_url"]
    assert image_parts == [{"type": "image_url", "image_url": {"url": DATA_URL}}]
    labels = [part["text"] for part in content if part["type"] == "text"]
    assert any(sid in label and IMAGE_URL in label and "Gráfico de custos" in label for label in labels)
    assert registry.lookup(sid).images  # no rejection emitted
    warning = trace.events[-1][1].get("warning")
    assert not warning


def test_reviewer_rejects_irrelevant_attached_image_in_registry(tmp_path):
    registry, sid = _registry_with_image(tmp_path)
    payload = _payload(rejected_images=[IMAGE_URL, "https://non-attached.example/x.png"])
    llm = _ScriptedLLM(payload)
    trace = _Trace()
    reviewer = ReviewerAgent(
        stage="review",
        settings=Settings(_env_file=None),
        llm=llm,
        trace=trace,
        registry=registry,
        known_notes=_notes(sid),
        image_loader=lambda _url: PNG,
    )

    review = reviewer.run_review()

    assert review is not None
    assert registry.lookup(sid).images == []
    warning = trace.events[-1][1].get("warning") or ""
    assert _R_IMAGE_REJECTED.format(url=IMAGE_URL) in warning
    assert "https://non-attached.example/x.png" not in warning


def test_reviewer_keeps_plain_string_message_when_images_disabled(tmp_path):
    registry, sid = _registry_with_image(tmp_path)
    llm = _ScriptedLLM(_payload())
    loaded = []
    reviewer = ReviewerAgent(
        stage="review",
        settings=Settings(_env_file=None),
        llm=llm,
        trace=_Trace(),
        registry=registry,
        known_notes=_notes(sid),
        include_images=False,
        image_loader=lambda url: loaded.append(url) or PNG,
    )

    reviewer.run_review()

    assert loaded == []
    content = llm.requests[0]["messages"][0]["content"]
    assert isinstance(content, str)


def test_reviewer_degrades_to_warning_when_image_download_fails(tmp_path):
    registry, sid = _registry_with_image(tmp_path)
    llm = _ScriptedLLM(_payload())
    trace = _Trace()

    def broken_loader(url):
        raise OSError("download quebrado")

    reviewer = ReviewerAgent(
        stage="review",
        settings=Settings(_env_file=None),
        llm=llm,
        trace=trace,
        registry=registry,
        known_notes=_notes(sid),
        image_loader=broken_loader,
    )

    review = reviewer.run_review()

    assert review is not None
    content = llm.requests[0]["messages"][0]["content"]
    assert isinstance(content, str)
    warning = trace.events[-1][1].get("warning") or ""
    assert "não carregada para revisão" in warning
    assert "download quebrado" in warning
    assert registry.lookup(sid).images  # not rejected on download failure


def test_collect_review_images_caps_count_and_deduplicates_sources(tmp_path):
    registry = SourceRegistry(tmp_path)
    notes = []
    for index in range(6):
        sid = registry.register(
            f"https://example.org/fonte-{index}",
            images=[{"url": f"https://cdn.example.org/img-{index}.png", "description": f"Imagem {index}"}],
        )
        notes.append({"source_id": sid})
        notes.append({"source_id": sid})  # duplicate citation must not duplicate image

    loaded = []
    images, warnings = collect_review_images(
        notes, registry, loader=lambda url: loaded.append(url) or PNG, limit=4
    )

    assert len(images) == 4
    assert len(loaded) == 4
    assert warnings == []
    assert all(image["data_url"].startswith("data:image/png;base64,") for image in images)


def test_collect_review_images_accepts_already_normalized_entries(tmp_path):
    registry = SourceRegistry(tmp_path)
    sid = registry.register("https://example.org/fonte")
    registry.apply_normalized_images(
        sid,
        [
            {
                "url": IMAGE_URL,
                "caption": "Gráfico normalizado",
                "credit_url": "https://example.org/fonte",
            }
        ],
    )

    images, warnings = collect_review_images(
        [{"source_id": sid}], registry, loader=lambda _url: PNG
    )
    assert warnings == []
    assert len(images) == 1
    assert images[0]["caption"] == "Gráfico normalizado"
    assert images[0]["data_url"] == DATA_URL


def test_collect_review_images_ignores_malformed_url_without_crashing(tmp_path):
    registry = SourceRegistry(tmp_path)
    sid = registry.register(
        "https://example.org/fonte",
        images=[{"url": "http://[broken", "caption": "x"}],
    )
    images, warnings = collect_review_images([{"source_id": sid}], registry)
    assert images == []
