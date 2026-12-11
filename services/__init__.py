"""Service layer — guard chain over the provider protocols (prompt §2, D-08).

This plan-set builds top-level `services/` (NOT `app/services/`): the tier
assignment ("core = transport-agnostic primitives, app = services/agents")
is preserved per D-04 — see 02-01-PLAN.md `<layout_note>`, which records the
final layout so the PATTERNS projection and the built tree reconcile
(patterns tracked role-wise, not path-wise).

Every agent in the pipeline receives its providers already wrapped by the
guard chain built here (composition root); agents stay budget-unaware.
"""
