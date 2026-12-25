"""Task 2 (02-01): contract tests for `core.repair` — JSON repair ladder + think-strip.

The ladder is deterministic and bounded (MAX_LADDER_ATTEMPTS=3):
(1) think-strip + direct parse, (2) fenced block or first balanced span,
(3) delete-only regex cleanup. Think-strip covers the offline fake tag and
the canonical think-opener variant, including unterminated tails removed
to end of string. Empty-after-strip yields (None, "") — never a failure
warning for a blank response — while unrecoverable payloads carry the
deterministic pt-BR warning with the 3-attempt count.

Canonical tag strings are built via concatenation so the exact source bytes
(3C 74 ... 3E per prompt_deep_research_v4.md:213) are pinned independently
of their display rendering.
"""

from __future__ import annotations

repair = None
try:
    from core import repair as _repair  # type: ignore[no-redef]

    repair = _repair
except ImportError:
    repair = None

# Byte-exact canonical tokens: opener = "<think>" (0x3C 0x74 0x68 0x69 0x6E 0x6B 0x3E),
# closer = "</think>". Concatenation keeps the exact bytes regardless of rendering.
_CANON_OPEN = "<" + "think" + chr(62)
_CANON_CLOSE = "</" + "think" + chr(62)


def _require_repair() -> None:
    assert repair is not None, "core.repair ainda não implementado — RED scaffold"
    assert MAX_LADDER_ATTEMPTS() == 3, "MAX_LADDER_ATTEMPTS deve ser 3"
    for name in ("strip_think", "extract_snippet", "regex_salvage", "salvage"):
        assert hasattr(repair, name), f"core.repair sem {name} — contrato quebrado"


def MAX_LADDER_ATTEMPTS() -> int:
    return repair.MAX_LADDER_ATTEMPTS


# ---------- strip_think ----------


def test_strip_think_blocks_covers_offline_and_canonical_variants() -> None:
    _require_repair()
    offline = repair.strip_think("antes <wf>segredo off</wf> depois")
    assert "segredo off" not in offline
    assert "antes" in offline and "depois" in offline
    assert "<wf>" not in offline

    canonical = repair.strip_think(
        "antes " + _CANON_OPEN + "plano oculto" + _CANON_CLOSE + " depois"
    )
    assert "plano oculto" not in canonical
    assert "antes" in canonical and "depois" in canonical
    assert _CANON_OPEN not in canonical
    assert _CANON_CLOSE not in canonical


def test_strip_think_blocks_unterminated_tail_removed_to_end_of_string() -> None:
    _require_repair()
    raw = 'Final {"a": 1} ' + _CANON_OPEN + " raciocínio sem fechamento..."
    stripped = repair.strip_think(raw)
    assert stripped == 'Final {"a": 1}'
    assert _CANON_OPEN not in stripped


def test_strip_think_blocks_content_without_tags_untouched() -> None:
    _require_repair()
    raw = "Conteúdo normal com } colchetes ] e sem marcadores."
    assert repair.strip_think(raw) == raw  # fast path: byte-identical passthrough


# ---------- salvage: happy paths ----------


def test_salvage_direct_valid_json() -> None:
    _require_repair()
    payload, warning = repair.salvage('{"a": 1}')
    assert payload == {"a": 1}
    assert warning == ""


def test_salvage_strips_wrapped_reasoning() -> None:
    _require_repair()
    wrapped = _CANON_OPEN + "log interno" + _CANON_CLOSE + ' {"a": 1} '
    payload, warning = repair.salvage(wrapped)
    assert payload == {"a": 1}
    assert warning == ""


def test_salvage_fenced_json_in_prose() -> None:
    _require_repair()
    payload, warning = repair.salvage('Abaixo:\n```json\n{"a": 1}\n```\nfim')
    assert payload == {"a": 1}
    assert warning == ""


def test_salvage_first_balanced_span_wins() -> None:
    _require_repair()
    payload, warning = repair.salvage('Opinião: {"a": {"b": 1}} [nota] e {"c": 2}')
    assert payload == {"a": {"b": 1}}
    assert warning == ""


def test_salvage_trailing_comma_delete_only() -> None:
    _require_repair()
    cases = (
        ('{"objective": "x",}', {"objective": "x"}),
        ('{"a": [1,]}', {"a": [1]}),
        ('{"mindmap": {"a": 1},}', {"mindmap": {"a": 1}}),
    )
    for raw, expected in cases:
        payload, warning = repair.salvage(raw)
        assert payload == expected, raw
        assert warning == "", raw


# ---------- helpers under test ----------


def test_regex_salvage_delete_only_surplus_closers() -> None:
    _require_repair()
    assert repair.regex_salvage('{"a": 1} } }').strip() == '{"a": 1}'
    # delete-only: unchanged bytes when nothing needs deleting
    assert repair.regex_salvage('{"a": 1}') == '{"a": 1}'


def test_extract_snippet_fence_first_and_string_aware_balanced() -> None:
    _require_repair()
    assert repair.extract_snippet('x\n```json\n{"a": 1}\n```\ny') == '{"a": 1}'
    assert repair.extract_snippet("sem json por perto") is None

    tricky = '{"chave com } dentro da string": 1}'
    assert repair.extract_snippet("Dados: " + tricky + " sufixo livre") == tricky

    # fence wins over the balanced span when both are present
    assert repair.extract_snippet('{"z": 9} ```json\n{"f": 1}\n```') == '{"f": 1}'


# ---------- empty / unrecoverable / unterminated ----------


def test_salvage_empty_after_strip_yields_none_with_empty_warning() -> None:
    _require_repair()
    empty_cases = (
        "",
        "   ",
        _CANON_OPEN + _CANON_CLOSE,  # nothing inside the pair
        "<wf></wf>",
        "<wf>" + '{"a": 1}',  # opener swallows everything to EOS
    )
    for raw in empty_cases:
        payload, warning = repair.salvage(raw)
        assert payload is None, repr(raw)
        assert warning == "", repr(raw)


def test_salvage_returns_none_with_deterministic_warning_when_unrecoverable() -> None:
    _require_repair()
    expected = (
        f"JSON irrecuperável após {MAX_LADDER_ATTEMPTS()} tentativas — "
        "melhor resultado parcial mantido"
    )
    for raw in ("não há json aqui", "{", "[" * 50 + "]", '{"a": [1}'):
        payload, warning = repair.salvage(raw)
        assert payload is None, repr(raw)
        assert warning == expected, repr(raw)


def test_salvage_unterminated_think_tail_json_before_survives() -> None:
    _require_repair()
    raw = 'Resposta {"a": 1} ' + _CANON_OPEN + " raciocínio à toa"
    payload, warning = repair.salvage(raw)
    assert payload == {"a": 1}
    assert warning == ""
