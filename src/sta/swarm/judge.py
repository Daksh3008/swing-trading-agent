"""Judge: pairwise duels over the final evidence, then a reasoned verdict.

The judge never trusts a single metric. Every pair among the finalists is
compared dimension by dimension (out-of-sample Sharpe first, then risk),
the duel winner collects the point, and the rationale explains both the
mechanism (the thesis) and the evidence pattern (where the money came
from) so the answer to "why will it be profitable" is auditable.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable

from .contracts import DebateTurn, Evidence, Proposal, Verdict
from .scoring import composite_scores

_DIMENSIONS: tuple[tuple[str, Callable[[Evidence], float]], ...] = (
    ("OOS Sharpe", lambda ev: ev.oos_sharpe),
    ("Sharpe", lambda ev: ev.sharpe),
    ("CAGR", lambda ev: ev.cagr),
    ("Max drawdown", lambda ev: ev.max_dd),
    ("Profit factor", lambda ev: min(ev.profit_factor, 10.0)),
    ("Stability", lambda ev: ev.stability),
    ("Trade count", lambda ev: min(float(ev.trades), 150.0)),
)


def judge(proposals: dict[str, Proposal], turns: list[DebateTurn],
          top_k: int = 3) -> Verdict:
    alive = [p for p in proposals.values() if p.alive]
    if not alive:
        raise ValueError("no surviving proposals to judge")
    normalized = composite_scores({p.expert: p.evidence for p in alive})
    final = {
        p.expert: normalized[p.expert] + (p.score - p.base_score)
        for p in alive
    }
    ranking = sorted(final.items(), key=lambda kv: (-kv[1], kv[0]))

    finalists = [proposals[key] for key, _ in ranking[:top_k]]
    points: dict[str, float] = defaultdict(float)
    duel_lines: list[str] = []
    duels = 0
    for i in range(len(finalists)):
        for j in range(i + 1, len(finalists)):
            a, b = finalists[i], finalists[j]
            a_wins, b_wins = _duel(a.evidence, b.evidence)
            duels += 1
            if a_wins > b_wins:
                points[a.expert] += 1.0
            elif b_wins > a_wins:
                points[b.expert] += 1.0
            duel_lines.append(
                f"{a.expert} vs {b.expert}: {a_wins}-{b_wins} dimensions")

    winner = ranking[0][0]
    if duels:
        order = {key: i for i, (key, _) in enumerate(ranking)}
        best = max(points.values(), default=0.0)
        leader = min((key for key, pts in points.items() if pts == best),
                     key=lambda key: order[key])
        # duels break near-ties; they cannot overturn a clear composite lead
        if best > 0 and ranking[0][1] - final[leader] <= 0.10:
            winner = leader
    confidence = points[winner] / duels if duels else 0.5
    if winner != ranking[0][0]:
        ranking = [(winner, final[winner])] + [
            (key, score) for key, score in ranking if key != winner]

    rationale = _rationale(proposals[winner], ranking, points, turns)
    return Verdict(
        winner=winner,
        winner_genome=proposals[winner].genome.key,
        ranking=ranking,
        rationale=rationale,
        confidence=confidence,
        duels=duel_lines,
    )


def _duel(a: Evidence, b: Evidence) -> tuple[int, int]:
    a_wins = b_wins = 0
    for _, getter in _DIMENSIONS:
        va, vb = getter(a), getter(b)
        if va > vb:
            a_wins += 1
        elif vb > va:
            b_wins += 1
    return a_wins, b_wins


def _rationale(winner: Proposal, ranking: list[tuple[str, float]],
               points: dict[str, float], turns: list[DebateTurn]) -> list[str]:
    ev = winner.evidence
    defended = sum(1 for t in turns if t.target == winner.expert and t.outcome == "defended")
    conceded = sum(1 for t in turns if t.target == winner.expert and t.outcome == "conceded")
    revised = sum(1 for t in turns if t.target == winner.expert and t.outcome == "revised")
    runner = ranking[1][0] if len(ranking) > 1 else None
    lines = [
        f"Winner: {winner.expert} with '{winner.genome.label}' ({winner.genome.key}).",
        f"Thesis: {winner.thesis}",
        f"Evidence: OOS Sharpe {ev.oos_sharpe:.2f} (in-sample {ev.is_sharpe:.2f}), "
        f"OOS CAGR {ev.oos_cagr:.1%}, full-period Sharpe {ev.sharpe:.2f}, "
        f"CAGR {ev.cagr:.1%}, max drawdown {ev.max_dd:.0%}, profit factor "
        f"{ev.profit_factor:.2f} over {ev.trades} trades.",
        f"Return pattern: {_why_profitable(ev)}",
        f"Debate record: {defended} defended, {conceded} conceded, "
        f"{revised} revised; {points.get(winner.expert, 0):.0f} duel points.",
    ]
    if runner:
        lines.append(f"Head-to-head: {points.get(winner.expert, 0):.0f} duel points "
                     f"against the other finalists, ahead of {runner}.")
    return lines


def _why_profitable(ev: Evidence) -> str:
    years = ev.yearly_pnl
    positive = sum(1 for v in years.values() if v > 0)
    regimes = ", ".join(
        f"{name} Sharpe {ev.regime_sharpe.get(name, 0.0):.2f}"
        for name in ("bull", "sideways", "bear"))
    return (f"positive in {positive} of {len(years)} years "
            f"({', '.join(str(y) for y, v in years.items() if v > 0) or 'none'}); "
            f"by regime: {regimes}. The mechanism is the thesis above; the "
            "regime spread is what the gate routes on.")
