"""Pipeline agents — BaseAgent machinery + per-stage agent subclasses.

Each stage owns one module: `base.py` holds the shared machinery (prompt
loading/rendering, per-stage reasoning resolution, the single-plan-01-chain
call path), per-stage agents subclass it (scope.py arrives plan 02-02 Task 2;
planner/notes/review/writer arrive plans 03–06). Agents never touch budget,
rate limiting or cache directly — the wrapped guard chain is the ONE
charging site per call (agents stay budget-unaware, D-08/D-09).
"""

from __future__ import annotations

from app.agents.base import BaseAgent, resolve_stage_reasoning

__all__ = ["BaseAgent", "resolve_stage_reasoning"]
