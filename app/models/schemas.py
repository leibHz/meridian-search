"""Emit_* structured-output contracts — the pydantic validation layer (D-04).

Every forced tool call (`emit_plan` / `emit_notes` / `emit_review`) and the
text-JSON fallback path validates its payload against one of the models here
(prompt §9.3; IRC-05: malformed payloads answer with a clear error and at
most 2 retries inside the plan-04 loop — this module never retries; it only
refuses, and `pydantic.ValidationError` is the catchable type callers
classify as retryable).

Mandated key names (SRC-02 / D-05 / D-06, byte-locked in tests):
- notes bind `(source_id, sub_question)` on EVERY note (provenance);
- review criteria carry strictly-bool `met` with a non-blank `reason`
  whenever `met` is false (booleans-with-reasons, D-06);
- plan is a hierarchical outline with per-section subquestions and the
  objective's success criteria (PIPE-03 shape consumed by plan 03).

Schema helpers (D-04): `tool_parameters` / `tool_function` generate the
OpenAI-compatible tool JSON Schemas via `model_json_schema()`; plan-04's
tool router and plan-03's planner consume these verbatim.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class EmitNote(BaseModel):
    """One research note, bound to its (source_id, sub_question) provenance."""

    model_config = ConfigDict(extra="forbid")

    source_id: str
    sub_question: str
    evidence: str
    why_relevant: str


class EmitNotes(BaseModel):
    """Batched emit_notes payload — `[{source_id, sub_question, evidence, why_relevant}]`.

    An empty list validates (PIPE-04 defines the empty-extraction outcome),
    but every present note carries the full provenance pair (SRC-02).
    """

    model_config = ConfigDict(extra="forbid")

    notes: list[EmitNote]


class Criterion(BaseModel):
    """One review criterion — strictly-bool `met` + reason (D-06)."""

    model_config = ConfigDict(extra="forbid")

    criterion: str
    met: bool = Field(strict=True)  # 1 / "true" are NOT booleans (strict gate)
    reason: str

    @model_validator(mode="after")
    def _reason_required_when_unmet(self) -> "Criterion":
        if not self.met and not self.reason.strip():
            raise ValueError("reason obrigatório (não vazio) quando met=false — D-06")
        return self


class EmitReviewItem(BaseModel):
    """Per-section review block: criteria list + its open subquestions.

    `criteria` carries >= 1 item (LLM-05/D-06; T-02-02): an evaporated
    zero-criteria block is schema-illegal, so it can no longer ride the
    validator into a vacuously-true "all criteria met" stop.
    """

    model_config = ConfigDict(extra="forbid")

    section: str
    criteria: list[Criterion] = Field(min_length=1)
    open_subquestions: list[str]


class EmitReview(BaseModel):
    """Batched emit_review payload — `[{section, criteria, open_subquestions}]` (D-06).

    `sections` carries >= 1 item (LLM-05/D-06; T-02-02): an evaporated
    empty review can no longer validate through the schema (same posture as
    `Outline.sections` below — a payload that names no section never
    reaches the stop gate as "validated").
    `rejected_images` carries URLs of attached source images the reviewer
    judged unrelated to the source/section (optional; empty when all fit).
    """

    model_config = ConfigDict(extra="forbid")

    sections: list[EmitReviewItem] = Field(min_length=1)
    rejected_images: list[str] = Field(default_factory=list)


class OutlineSection(BaseModel):
    """One planned section: title + its per-section subquestions (D-05/PIPE-03)."""

    model_config = ConfigDict(extra="forbid")

    title: str
    subquestions: list[str]


class Outline(BaseModel):
    """Ordered hierarchical outline; at least one section (PIPE-03)."""

    model_config = ConfigDict(extra="forbid")

    sections: list[OutlineSection] = Field(min_length=1)


class EmitPlan(BaseModel):
    """Forced emit_plan payload: objective + success criteria + outline (PIPE-03)."""

    model_config = ConfigDict(extra="forbid")

    objective: str
    success_criteria: list[str]
    outline: Outline


class Briefing(BaseModel):
    """Scope-stage briefing: objective/audience/scope + ≤2 skippable questions (PIPE-01)."""

    model_config = ConfigDict(extra="forbid")

    objective: str
    audience: str
    scope: str
    clarifying_questions: list[str] = Field(default_factory=list, max_length=2)

    @field_validator("scope", mode="before")
    @classmethod
    def _fold_structured_scope(cls, value: object) -> object:
        """Fold structured scope payloads into the locked string shape.

        Real models sometimes answer `scope` as an object (`inclui`/`exclui`
        lists) or as a bare list instead of prose. Folding is deterministic:
        list items join with "; ", dict sections become "chave: itens".
        """
        if isinstance(value, list):
            return "; ".join(str(item) for item in value if str(item).strip())
        if isinstance(value, dict):
            parts = []
            for key, items in value.items():
                if isinstance(items, list):
                    text = "; ".join(str(item) for item in items if str(item).strip())
                else:
                    text = str(items)
                if text.strip():
                    parts.append(f"{key}: {text}")
            return ". ".join(parts)
        return value

    @field_validator("clarifying_questions", mode="before")
    @classmethod
    def _fold_structured_questions(cls, value: object) -> object:
        """Fold the richer {question, default_answer} shape real models emit
        into the locked string shape — deterministic, nothing invented.

        The scope prompt asks each question to carry a reasonable default
        answer "embutida" so the user may skip it; models may emit structured
        objects instead of plain strings. Both
        readings are legitimate: a dict item folds to ONE string with the
        default answer embedded (exactly the skip-without-penalty shape the
        schema models), strings pass through untouched, empty items drop.
        """
        if not isinstance(value, list):
            return value
        folded: list[str] = []
        for item in value:
            if isinstance(item, dict):
                question = str(
                    item.get("question") or item.get("pergunta") or ""
                ).strip()
                if not question:
                    continue
                default = str(
                    item.get("default_answer")
                    or item.get("resposta_padrao")
                    or item.get("default")
                    or ""
                ).strip()
                folded.append(
                    f"{question} (resposta padrão: {default})" if default else question
                )
            elif isinstance(item, str) and item.strip():
                folded.append(item)
        # NO truncation: the locked Briefing cap (max_length=2) stays the
        # authority — 3 questions (strings or folded dicts) still raise the
        # ValidationError the scope stage degrades on. The fold only changes
        # the ITEM SHAPE, never the count (fail-closed D-04/D-05).
        return folded


# ---------- Tool-schema helpers (D-04 — consumed by plan 03/04) ----------


def tool_parameters(model_cls: type[BaseModel]) -> dict:
    """JSON Schema for one emit tool's `parameters` (via `model_json_schema`)."""
    return model_cls.model_json_schema()


def tool_function(name: str, description: str, model_cls: type[BaseModel]) -> dict:
    """OpenAI-compatible function dict for one emit tool (prompt §9.3 shape)."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": tool_parameters(model_cls),
        },
    }
