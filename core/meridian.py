"""`meridian.json` — pure schema validation, loading and secret resolution.

Pure layer (no Flask/app imports): the settings page, the Settings bridge and
the readiness check all share these primitives. Missing keys are UNDEFINED —
validation rejects wrong types and unknown providers, never absent fields, and
unknown keys survive every load/save round-trip.

Secrets are never read from the JSON: the file stores the environment variable
NAME, and `resolve_secret` looks the value up in the machine environment first,
then in the repo `.env`. An unresolved secret is `None`, which the readiness
check turns into the specific pt-BR refusal.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "meridian.schema.json"

SEARCH_PROVIDERS = ("duckduckgo", "searxng", "tavily")


class ConfigError(ValueError):
    """Invalid `meridian.json` content (parse or schema failure)."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems) or "configuração inválida")


def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return Draft202012Validator(schema)


def validate_meridian(data: Mapping) -> list[str]:
    """Return sorted schema problems; an empty list means valid."""
    if not isinstance(data, Mapping):
        return ["a raiz do meridian.json deve ser um objeto"]
    problems = [
        f"{'.'.join(str(part) for part in error.path) or '(raiz)'}: {error.message}"
        for error in _validator().iter_errors(dict(data))
    ]
    return sorted(problems)


def load_meridian(path: Path) -> dict:
    """Load and validate the file; `{}` when absent, ConfigError when invalid."""
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfigError([f"meridian.json inválido: {error}"]) from error
    problems = validate_meridian(data)
    if problems:
        raise ConfigError(problems)
    return dict(data)


def read_dotenv(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE parser (comments, blank lines, optional quotes)."""
    path = Path(path)
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, raw = stripped.partition("=")
        name = name.strip()
        if name.startswith("export "):
            name = name[len("export "):].strip()
        value = raw.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if name:
            values[name] = value
    return values


def resolve_secret(
    name: str | None,
    *,
    environ: Mapping[str, str],
    dotenv: Mapping[str, str],
) -> str | None:
    """Resolve a secret by variable NAME: environment first, then `.env`."""
    if not name:
        return None
    value = environ.get(name)
    if value:
        return value
    return dotenv.get(name) or None
