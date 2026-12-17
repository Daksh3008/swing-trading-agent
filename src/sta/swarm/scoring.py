"""Shared scoring of Evidence.

One place decides how raw metrics become a 0..1 quality score, so the
debate, the gate and the judge cannot disagree about what "better" means.

Each component is bounded before weighting. The bounds are deliberately
generous: a Sharpe of 5 is excellent, not a hundred times better than 0.5,
and a drawdown beyond 80% is catastrophic regardless of the return.
"""

from __future__ import annotations

import math

from .contracts import Evidence

COMPONENTS: tuple[tuple[str, float], ...] = (
    ("oos_sharpe", 0.30),
    ("sharpe", 0.15),
    ("cagr", 0.10),
    ("max_dd", 0.15),
    ("profit_factor", 0.10),
    ("stability", 0.10),
    ("recovery", 0.05),
    ("trades", 0.05),
)


def _clip(value: float, lo: float, hi: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return max(lo, min(hi, value))


def component(name: str, ev: Evidence) -> float:
    if name == "oos_sharpe":
        return _clip((ev.oos_sharpe + 1.0) / 5.0, 0.0, 1.0)
    if name == "sharpe":
        return _clip((ev.sharpe + 1.0) / 6.0, 0.0, 1.0)
    if name == "cagr":
        return _clip((ev.cagr + 0.5) / 2.0, 0.0, 1.0)
    if name == "max_dd":
        return 1.0 - _clip(abs(ev.max_dd) / 0.8, 0.0, 1.0)
    if name == "profit_factor":
        if math.isinf(ev.profit_factor):
            return 1.0 if ev.profit_factor > 0 else 0.0
        return _clip(ev.profit_factor / 6.0, 0.0, 1.0)
    if name == "stability":
        return _clip(ev.stability, 0.0, 1.0)
    if name == "recovery":
        return _clip(ev.recovery / 5.0, 0.0, 1.0)
    if name == "trades":
        return _clip(ev.trades / 150.0, 0.0, 1.0)
    raise KeyError(f"unknown component {name!r}")


def raw_composite(ev: Evidence) -> float:
    """Weighted, bounded quality score in 0..1 (no cohort normalization)."""
    return sum(weight * component(name, ev) for name, weight in COMPONENTS)


def normalize(values: dict[str, float]) -> dict[str, float]:
    """Min-max normalize across a cohort; a flat cohort scores all 0.5."""
    if not values:
        return {}
    lo, hi = min(values.values()), max(values.values())
    if hi - lo < 1e-12:
        return {key: 0.5 for key in values}
    return {key: (value - lo) / (hi - lo) for key, value in values.items()}


def composite_scores(evidences: dict[str, Evidence]) -> dict[str, float]:
    """Cohort-normalized quality per expert (0 = worst, 1 = best)."""
    return normalize({key: raw_composite(ev) for key, ev in evidences.items()})
