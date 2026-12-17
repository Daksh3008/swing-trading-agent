"""Mixture-of-experts gate: routes weight between experts by regime.

Each expert has a Sharpe per market regime from the arena. The gate turns
that column into a probability distribution with a temperature (softmax)
and shrinks it toward equal weight, so a single great regime cannot zero
out every other expert and a regime with no evidence stays neutral.

Live use: ``blend`` merges each expert's candidate list using the weights
of the last completed session's regime. Research use: the weights table is
written into the swarm report so the routing is auditable.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from ..core.models import ScanCandidate
from .contracts import Proposal

REGIMES = ("bull", "sideways", "bear")


@dataclass
class MixtureOfExperts:
    weights: dict[str, dict[str, float]]
    temperature: float = 0.5
    shrinkage: float = 0.25

    def weights_for(self, regime: str) -> dict[str, float]:
        if regime in self.weights:
            return self.weights[regime]
        keys: set[str] = set()
        for row in self.weights.values():
            keys.update(row)
        return {key: 1.0 / len(keys) for key in keys} if keys else {}

    def blend(self, regime: str, candidates: dict[str, list[ScanCandidate]],
              top_n: int = 10) -> list[ScanCandidate]:
        weights = self.weights_for(regime)
        pool: dict[str, tuple[ScanCandidate, float]] = {}
        for expert, cands in candidates.items():
            weight = weights.get(expert, 0.0)
            if weight <= 0:
                continue
            for cand in cands:
                key = f"{cand.exchange}:{cand.symbol}"
                weighted = cand.score * weight
                if key not in pool or weighted > pool[key][1]:
                    pool[key] = (cand, weighted)
        ordered = sorted(pool.values(),
                         key=lambda item: (-item[1], item[0].symbol))
        return [replace(cand, score=score) for cand, score in ordered[:top_n]]


def build_gate(proposals: dict[str, Proposal], temperature: float = 1.0,
               shrinkage: float = 0.30) -> MixtureOfExperts:
    alive = {key: p for key, p in proposals.items() if p.alive}
    weights = {
        regime: _softmax_shrunk(
            {key: p.evidence.regime_sharpe.get(regime, 0.0) for key, p in alive.items()},
            temperature, shrinkage)
        for regime in REGIMES
    }
    return MixtureOfExperts(weights=weights, temperature=temperature,
                            shrinkage=shrinkage)


def _softmax_shrunk(raw: dict[str, float], temperature: float,
                    shrinkage: float) -> dict[str, float]:
    """Softmax over standardized scores, shrunk toward equal weight.

    Sharpes are standardized first so the routing is invariant to the return
    scale, and a flat cohort stays uniform instead of amplifying noise.
    """
    if not raw:
        return {}
    values = list(raw.values())
    mean = sum(values) / len(values)
    std = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
    z = {key: (value - mean) / std for key, value in raw.items()} if std > 1e-9 \
        else dict.fromkeys(raw, 0.0)
    uniform = 1.0 / len(raw)
    peak = max(z.values())
    scale = max(temperature, 1e-6)
    exps = {key: math.exp((value - peak) / scale) for key, value in z.items()}
    total = sum(exps.values())
    soft = {key: value / total for key, value in exps.items()} if total else {}
    return {key: (1.0 - shrinkage) * soft.get(key, uniform) + shrinkage * uniform
            for key in raw}
