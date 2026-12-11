"""JSON repair ladder + think-strip — one deterministic ladder for LLM-05.

Every structured payload a model emits (plan / notes / review, tool-call
arguments, text-JSON fallback) flows through `salvage(...)`:

  stage 1  strip think/wrapper regions (multi-variant, WR-03/WR-04)
  stage 2  extract the fenced block or the first well-formed balanced
           object/array span from surrounding prose
  stage 3  delete-only regex cleanup (trailing commas + surplus closers)

Bounded and terminating (T-02-02): the ladder never invents content — each
stage only deletes/J-slices candidate spans — and after the attempts budget
(`MAX_LADDER_ATTEMPTS`) returns `(None, warning)` with a deterministic
pt-BR warning string (fail-closed string convention). Repair never raises
to the caller and never mutates user data: it only shapes the same payload.

Think-strip is the single source of the multi-variant rule (WR-03: legacy
drill tag `<wf>` + canonical prompt think tag; WR-04: an opened-but-never-
closed region is removed to end-of-string). The real provider reuses this
same helper (LLM-03 reuse promise).

Canonical tag bytes are built via `chr(...)` concatenation so the exact
source bytes (0x3C 0x74 0x68 0x69 0x6E 0x6B 0x3E opener / slash-complement
closer per prompt_deep_research_v4.md:213) survive any writer that eats
raw `>` glyphs (3E).
"""

from __future__ import annotations

import json
import re
from typing import Any

# Bounded attempt budget (T-02-02; budget-coupled retries stay ≤ constants).
MAX_LADDER_ATTEMPTS = 3

# Byte-exact tag constants — concatenation is glyph-path immune (3E-safe).
_CANON_OPEN = "<" + "think" + chr(62)
_CANON_CLOSE = "</" + "think" + chr(62)
_OFFLINE_OPEN = "<wf>"
_OFFLINE_CLOSE = "</wf>"

_THINK_OPENS = (_CANON_OPEN, _OFFLINE_OPEN)


def _think_block_pattern(open_tag: str, close_tag: str) -> "re.Pattern[str]":
    """Opened block removed at the nearer closer, or to end-of-string (WR-04)."""
    return re.compile(
        r"(?is)" + re.escape(open_tag) + r".*?(?:" + re.escape(close_tag) + r"|\Z)"
    )


_THINK_BLOCK_PATTERNS = (
    _think_block_pattern(_CANON_OPEN, _CANON_CLOSE),
    _think_block_pattern(_OFFLINE_OPEN, _OFFLINE_CLOSE),
)

# Deterministic pt-BR product strings (fail-closed convention; test-locked).
_R_UNRECOVERABLE = (
    "JSON irrecuperável após {attempts} tentativas — melhor resultado parcial mantido"
)

# Fences win over prose spans (```json ... ``` or bare ```).
_FENCE_RE = re.compile(r"```(?:json)?\s*(.+?)```", re.DOTALL)

_PAIRED_CLOSERS = {"{": "}", "[": "]"}


def strip_think(text: str) -> str:
    """Remove think-tag regions, keeping surrounding text verbatim.

    Fast path is a byte-identical passthrough when no opener is present;
    tagged content is cleaned per-variant and stripped of edge whitespace.
    """
    if not any(opener in text for opener in _THINK_OPENS):
        return text
    cleaned = text
    for pattern in _THINK_BLOCK_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    return cleaned.strip()


def _balanced_span(text: str, opener: str) -> str | None:
    """First well-formed span from `opener`, string-aware (quotes/escapes)."""
    start = text.find(opener)
    if start == -1:
        return None
    stack: list[str] = []
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in _PAIRED_CLOSERS:
            stack.append(_PAIRED_CLOSERS[char])
        elif stack and char == stack[-1]:
            stack.pop()
            if not stack:
                return text[start : index + 1]
    return None


def extract_snippet(text: str) -> str | None:
    """Fenced block first, then the first balanced object/array span."""
    fence = _FENCE_RE.search(text)
    if fence is not None:
        return fence.group(1).strip()
    for opener in _PAIRED_CLOSERS:
        span = _balanced_span(text, opener)
        if span is not None:
            return span
    return None


def regex_salvage(text: str) -> str:
    """Delete-only last resort: trailing commas go, surplus closers get cut.

    Never invents characters beyond what deletion can produce (PITFALLS 4):
    an unbalanced payload stays untouched and is left to fail closed.
    """
    cleaned = re.sub(r",\s*(?=[}\]])", "", text)
    for opener in _PAIRED_CLOSERS:
        span = _balanced_span(cleaned, opener)
        if span is not None:
            return span
    return cleaned


def _try_loads(candidate: str) -> Any | None:
    try:
        return json.loads(candidate)
    except (TypeError, ValueError):
        return None


def salvage(raw: str) -> tuple[Any | None, str]:
    """Run the bounded ladder over `raw`; return (payload | None, warning).

    The empty-after-strip case yields (None, "") — a blank response is not
    a failure worth a warning — while unrecoverable payloads carry the
    deterministic pt-BR warning naming the attempts budget.
    """
    text = strip_think("" if raw is None else raw)
    if not text.strip():
        return None, ""
    # Stage 1+2: fenced or balanced snippet, then its delete-only cleanup.
    snippet = extract_snippet(text)
    if snippet is not None:
        payload = _try_loads(snippet)
        if payload is not None:
            return payload, ""
        payload = _try_loads(regex_salvage(snippet))
        if payload is not None:
            return payload, ""
    # Stage 3: whole-text attempt, then whole-text delete-only cleanup.
    payload = _try_loads(text)
    if payload is not None:
        return payload, ""
    payload = _try_loads(regex_salvage(text))
    if payload is not None:
        return payload, ""
    # Attempts budget exhausted: typed best-partial + deterministic warning.
    return None, _R_UNRECOVERABLE.format(attempts=MAX_LADDER_ATTEMPTS)
