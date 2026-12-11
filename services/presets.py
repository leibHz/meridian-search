"""Style presets — the D-16 loader/validator for app/prompts/styles/*.md.

Three output-style presets (blog default, technical, executive) live as
repo-local markdown files: a tiny `name`/`description` frontmatter fenced
by `---` lines, followed by a markdown body carrying the style's output
instructions (D-16; prompt §6 semantics — blog = narrative default,
technical = denser/spec-leaning, executive = brief/high-signal).

Zero-dependency contract (the pinned stack has no dedicated YAML library,
and the owner prompt §2 mandates "sem dependência desnecessária"): the
frontmatter reader is a strict two-key `chave: valor` parser — exactly
`name` and `description`, one `---` fence at each end, nothing else.
Fail-closed per the plan's threat model (preset files → prompts boundary):

- `load_style(name)` serves ONLY the three known style names; anything
  else raises the typed pt-BR `UnknownStyleError`;
- a preset file whose frontmatter is missing, unclosed, blank, carrying
  an unknown key, or whose `name` value disagrees with the requested
  style raises the typed pt-BR `MalformedPresetError` — malformed repo
  content NEVER flows into a stage prompt;
- the body must be non-blank (a style without instructions is not a
  style);
- `default_style_name` is "blog" — the single default consumed by the CLI
  and the runner (D-16).

`StylePreset.body` is the text injected into the writer/polish prompts
through the `{style_preset}` placeholder (PIPE-08): the body, not the
frontmatter, is the instruction surface the model sees.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# Presets live beside the app package: app/prompts/styles/<name>.md (D-16).
_STYLES_ROOT = Path(__file__).resolve().parents[1] / "app" / "prompts" / "styles"

# The locked D-16 style set (CLI choices and the runner's fail-closed
# membership check consume this tuple — single source).
KNOWN_STYLES = ("blog", "technical", "executive")

# The D-16 default (consumed by app/cli.py and PipelineRunner.run).
default_style_name = "blog"


class UnknownStyleError(ValueError):
    """Typed pt-BR refusal for a style name outside the D-16 set."""

    def __init__(self, name: str) -> None:
        joined = ", ".join(KNOWN_STYLES)
        super().__init__(f"estilo desconhecido: {name!r} — use um dentre: {joined}")
        self.name = name


class MalformedPresetError(ValueError):
    """Typed pt-BR refusal for a preset file violating the frontmatter contract."""

    def __init__(self, name: str, detail: str) -> None:
        super().__init__(f"preset de estilo malformado ({name}): {detail}")
        self.name = name
        self.detail = detail


@dataclass(frozen=True)
class StylePreset:
    """One validated style preset (D-16): frontmatter identity + body."""

    name: str
    description: str
    body: str


def load_style(name: str) -> StylePreset:
    """Load+validate one style preset (fail-closed on every contract breach).

    Unknown names never reach the filesystem: the D-16 membership check
    raises first. A known name whose file violates the frontmatter/body
    contract raises `MalformedPresetError` — the loader never repairs,
    never guesses, never serves malformed content into a prompt.
    """
    if name not in KNOWN_STYLES:
        raise UnknownStyleError(name)
    path = _STYLES_ROOT / f"{name}.md"
    if not path.is_file():
        raise MalformedPresetError(name, f"arquivo ausente: {path}")
    return _parse(path.read_text(encoding="utf-8"), name)


def _parse(text: str, name: str) -> StylePreset:
    """Strict two-key frontmatter parse (the zero-dependency D-16 contract).

    Shape, exactly: `---`, one or more `chave: valor` lines holding ONLY
    `name` and `description` (both required, values non-blank), `---`, then
    a non-blank markdown body. The `name` value must equal the requested
    style — a file serving under the wrong identity is malformed by
    definition (id confusion is exactly what the strictness forbids).
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise MalformedPresetError(name, "frontmatter ausente (linha inicial '---' exigida)")
    fields: dict[str, str] = {}
    closer = -1
    for index in range(1, len(lines)):
        stripped = lines[index].strip()
        if stripped == "---":
            closer = index
            break
        if not stripped:
            raise MalformedPresetError(name, "linha em branco dentro do frontmatter")
        if ":" not in stripped:
            raise MalformedPresetError(name, f"linha sem 'chave: valor': {stripped!r}")
        key, _, value = stripped.partition(":")
        key, value = key.strip(), value.strip()
        if key not in ("name", "description"):
            raise MalformedPresetError(name, f"chave desconhecida no frontmatter: {key!r}")
        if key in fields:
            raise MalformedPresetError(name, f"chave duplicada no frontmatter: {key!r}")
        if not value:
            raise MalformedPresetError(name, f"valor vazio para a chave {key!r}")
        fields[key] = value
    if closer == -1:
        raise MalformedPresetError(name, "frontmatter não fechado (linha '---' final ausente)")
    body = "\n".join(lines[closer + 1:]).strip()
    if set(fields) != {"name", "description"}:
        missing = {"name", "description"} - set(fields)
        raise MalformedPresetError(name, f"chave ausente no frontmatter: {sorted(missing)}")
    if fields["name"] != name:
        raise MalformedPresetError(
            name, f"identidade divergente: frontmatter declara {fields['name']!r}"
        )
    if not body:
        raise MalformedPresetError(name, "corpo do preset vazio (instruções ausentes)")
    return StylePreset(name=name, description=fields["description"], body=body)
