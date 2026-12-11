"""Console harness — the D-13 research entry (zero Flask).

`python -m app.cli "<tema>" --style blog --mode parallel` drives the SAME
PipelineRunner pytest exercises (one code path, D-13) and writes the run
folder + trace.json under `data/runs/<id>/`.

Windows-console insurance (RESEARCH pitfall P7): stdout/stderr are
reconfigured to UTF-8 with safe error replacement at ENTRY, before any
argparse/print output — pt-BR refusal strings never crash a cp1252
console. Live mode only: an incomplete .env (LLM_MODEL, LLM_API_KEY,
TAVILY_API_KEY) exits with code 2 and the specific pt-BR reason.

Argparse scope is deliberately topic + --style + --mode ONLY: the
--max-perspectives/--interview-turns/--max-sections run knobs are D-01
internal tunables wired at the PipelineRunner/RunContext constructor level
in plan 03 — never pass-through flags here (T-02-02 posture).
"""

from __future__ import annotations

import argparse
import sys

# PIPE-08/D-16 single source: the style set + default come from the preset
# loader (services/presets.py) — the CLI mirrors nothing.
from services.presets import KNOWN_STYLES, default_style_name

_MODES = ("parallel", "eco")


def main(argv: list[str] | None = None) -> int:
    """Run one live research run end-to-end; exit code 0 on clean end."""
    if hasattr(sys.stdout, "reconfigure"):  # P7: UTF-8 insurance FIRST
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        prog="[NOME]",
        description="Executa uma pesquisa profunda (modo live) sobre um tema.",
    )
    parser.add_argument("topic", help="tema da pesquisa (texto opaco)")
    parser.add_argument("--style", default=default_style_name, choices=list(KNOWN_STYLES),
                        help="estilo alvo do relatório")
    parser.add_argument("--mode", default="parallel", choices=list(_MODES),
                        help="modo de execução (eco espaça as chamadas)")
    parser.add_argument("--language", default=None,
                        help="idioma de saída (padrão: OUTPUT_LANGUAGE do .env)")
    args = parser.parse_args(argv)

    from app.config import Settings
    from app.pipeline import PipelineRunner
    from core.rules import LiveDenied

    settings = Settings()  # reads the documented owner knobs (.env/env vars)
    try:
        runner = PipelineRunner(settings=settings)
    except LiveDenied as denied:
        print(f"Configuração incompleta: {denied.decision.reason}", file=sys.stderr)
        return 2
    ctx = runner.run(
        args.topic, style=args.style, mode=args.mode, language=args.language
    )

    if ctx.briefing is None:  # best-partial run (degraded stage) — never a crash
        print(
            "Resultado parcial — escopo não validado; veja o trace.json em "
            f"{ctx.run_dir}"
        )
    else:
        print(f"Execução concluída — briefing em {ctx.run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
