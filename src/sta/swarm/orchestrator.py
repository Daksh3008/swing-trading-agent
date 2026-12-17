"""Swarm orchestrator: the agentic layer end to end.

    data -> feature panel -> arena -> proposals -> debate -> gate -> verdict

The orchestrator owns wiring and persistence only. Every decision is made
by a component that can be tested alone: the arena measures, the debate
cross-questions, the gate routes, the judge ranks.

Outputs land in ``data/swarm/<timestamp>/``: machine-readable JSON for
every stage plus a human-readable ``report.md`` that answers "which
strategy is best and why will it be profitable" with the evidence the
agents actually argued over.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ..core.config import Settings
from ..data.store import ParquetBarStore
from ..data.universe import membership_spans
from .arena import Arena, BookParams
from .contracts import DebateTurn, Evidence, Proposal, Verdict
from .debate import Debate
from .experts import Expert, build_experts
from .gate import MixtureOfExperts, build_gate
from .genome import GenomeScanner
from .judge import judge
from .panel import FeaturePanel
from .scoring import composite_scores, raw_composite

log = logging.getLogger(__name__)

MIN_BARS = 300


@dataclass
class SwarmReport:
    verdict: Verdict
    proposals: dict[str, Proposal]
    turns: list[DebateTurn]
    gate: MixtureOfExperts
    evidence: dict[str, Evidence]
    experts: list[Expert]
    days: int
    symbols: int
    split_day: Date
    start: Date
    end: Date
    out_dir: Path | None = None
    regime_mix: dict[str, float] = field(default_factory=dict)
    latest: dict | None = None


def run_swarm(settings: Settings, start: str = "2015-01-01",
              end: str | None = None, limit: int | None = 1200,
              rounds: int = 2, expert_keys: list[str] | None = None,
              split: float = 0.7, seed: int = 7,
              out_dir: str | Path | None = None,
              book: BookParams | None = None,
              latest: bool = False) -> SwarmReport:
    start_d = _parse(start)
    end_d = _parse(end) if end else Date.today()
    membership_path = settings.universe_dir / "membership.parquet"
    if not membership_path.exists():
        raise RuntimeError("membership.parquet missing - run `python -m sta universe` first")
    membership = pd.read_parquet(membership_path)

    symbols = sample_symbols(membership, limit, seed)
    histories = _load_histories(settings, symbols)
    if len(histories) < 20:
        raise RuntimeError(f"only {len(histories)} usable histories - need at least 20")

    panel = FeaturePanel(histories, membership_spans(membership, histories),
                         start_d, end_d)
    days = [day for day in panel.days if start_d <= day <= end_d]
    if len(days) < 200:
        raise RuntimeError(f"only {len(days)} trading days in range - widen --start/--end")

    arena = Arena(panel, histories, days, book=book, split=split)
    experts = build_experts(expert_keys)
    genomes = [genome for expert in experts for genome in expert.genomes]
    evidence = {genome.key: arena.evaluate(genome) for genome in genomes}

    proposals = _proposals(experts, evidence)
    _seed_scores(proposals)
    turns = Debate(experts, proposals, rounds=rounds).run()
    gate = build_gate(proposals)
    verdict = judge(proposals, turns)
    latest_view = _latest_picks(panel, gate, proposals) if latest else None

    report = SwarmReport(
        verdict=verdict, proposals=proposals, turns=turns, gate=gate,
        evidence=evidence, experts=experts, days=len(days),
        symbols=len(histories), split_day=arena.split_day,
        start=start_d, end=end_d,
        regime_mix={str(k): float(v) for k, v in
                    panel.regimes.value_counts(normalize=True).items()},
        latest=latest_view)
    target = Path(out_dir) if out_dir else (
        settings.data_dir / "swarm" / datetime.now().strftime("%Y%m%d_%H%M%S"))
    write_report(report, target)
    report.out_dir = target
    return report


# ------------------------------------------------------------------ universe


def sample_symbols(membership: pd.DataFrame, limit: int | None,
                   seed: int = 7) -> list[str]:
    """Deterministic stratified sample across cap classes.

    The arena does not need every symbol to rank strategies, but it must not
    silently become a micro-cap-only experiment: the sample keeps the
    universe's cap mix.
    """
    frame = membership.drop_duplicates("symbol")
    symbols = sorted(frame["symbol"].astype(str))
    if limit is None or limit <= 0 or limit >= len(symbols):
        return symbols
    rng = np.random.default_rng(seed)
    groups = {str(cls): sorted(set(group["symbol"].astype(str)))
              for cls, group in frame.groupby("cap_class")}
    total = sum(len(group) for group in groups.values())
    quotas = _class_quotas(groups, limit, total)
    picked: list[str] = []
    for cls in sorted(groups):
        want = min(quotas.get(cls, 0), len(groups[cls]))
        if want:
            picked.extend(rng.choice(groups[cls], size=want, replace=False).tolist())
    remaining = sorted(set(symbols) - set(picked))
    if len(picked) < limit and remaining:
        extra = min(limit - len(picked), len(remaining))
        picked.extend(rng.choice(remaining, size=extra, replace=False).tolist())
    return sorted(picked)


def _class_quotas(groups: dict[str, list[str]], limit: int,
                  total: int) -> dict[str, int]:
    """Largest-remainder allocation that always sums to ``limit``.

    Every class gets at least one seat when there is room, then seats are
    handed to whichever class is furthest below its proportional share.
    """
    if limit < len(groups):
        biggest = sorted(groups, key=lambda c: (-len(groups[c]), c))[:limit]
        return {cls: 1 for cls in biggest}
    quotas = {cls: 1 for cls in groups}
    ideal = {cls: limit * len(group) / total for cls, group in groups.items()}
    seats = limit - len(quotas)
    while seats > 0:
        available = [cls for cls in groups if quotas[cls] < len(groups[cls])]
        if not available:
            break
        cls = max(available, key=lambda c: (ideal[c] - quotas[c], c))
        quotas[cls] += 1
        seats -= 1
    return quotas


def _load_histories(settings: Settings,
                    symbols: list[str]) -> dict[str, pd.DataFrame]:
    store = ParquetBarStore(settings.data_dir)
    histories: dict[str, pd.DataFrame] = {}
    for i, symbol in enumerate(symbols, 1):
        hist = store.load_symbol(symbol)
        if hist is not None and len(hist) >= MIN_BARS:
            histories[symbol] = hist
        if i % 250 == 0:
            log.info("loaded %d/%d histories", i, len(symbols))
    log.info("loaded %d usable histories", len(histories))
    return histories


# ----------------------------------------------------------------- proposals


def _proposals(experts: list[Expert],
               evidence: dict[str, Evidence]) -> dict[str, Proposal]:
    proposals: dict[str, Proposal] = {}
    for expert in experts:
        ranked = sorted(expert.genomes,
                        key=lambda g: (-raw_composite(evidence[g.key]), g.key))
        primary = ranked[0]
        alt = ranked[1] if len(ranked) > 1 else None
        proposals[expert.key] = Proposal(
            expert=expert.key, genome=primary, evidence=evidence[primary.key],
            thesis=expert.thesis,
            alt=alt, alt_evidence=evidence[alt.key] if alt else None)
    return proposals


def _seed_scores(proposals: dict[str, Proposal]) -> None:
    normalized = composite_scores(
        {key: proposal.evidence for key, proposal in proposals.items()})
    for key, proposal in proposals.items():
        proposal.base_score = normalized[key]
        proposal.score = normalized[key]


def _latest_picks(panel: FeaturePanel, gate: MixtureOfExperts,
                  proposals: dict[str, Proposal], top_n: int = 10) -> dict:
    """Route the newest session's candidates through the learned gate.

    Live scans use the regime known before the session (no look-ahead) and
    each genome's own regime filter in live mode.
    """
    day = panel.days[-1]
    regime = panel.regime_before(day)
    by_expert = {
        key: GenomeScanner(panel, proposal.genome, live=True).scan(day)
        for key, proposal in proposals.items() if proposal.alive
    }
    picks = gate.blend(regime, by_expert, top_n=top_n)
    return {
        "day": day.isoformat(),
        "regime": regime,
        "per_expert": {key: len(cands) for key, cands in by_expert.items()},
        "picks": [{
            "symbol": cand.symbol, "exchange": cand.exchange.value,
            "score": round(cand.score, 4), "close": round(cand.close, 2),
        } for cand in picks],
    }


# ------------------------------------------------------------------- outputs


def write_report(report: SwarmReport, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    _dump(target / "proposals.json", {
        key: {
            "genome": p.genome.key, "label": p.genome.label,
            "thesis": p.thesis, "score": p.score, "base_score": p.base_score,
            "revisions": p.revisions, "evidence": p.evidence.as_dict(),
        } for key, p in report.proposals.items()})
    _dump(target / "evidence.json",
          {key: ev.as_dict() for key, ev in report.evidence.items()})
    _dump(target / "gate.json",
          {"weights": report.gate.weights,
           "temperature": report.gate.temperature,
           "shrinkage": report.gate.shrinkage})
    _dump(target / "verdict.json", report.verdict.as_dict())
    with open(target / "ranking.csv", "w", encoding="utf-8") as fh:
        fh.write("expert,score\n")
        for expert, score in report.verdict.ranking:
            fh.write(f"{expert},{score:.6f}\n")
    (target / "debate.md").write_text(_render_debate(report), encoding="utf-8")
    (target / "report.md").write_text(_render_report(report), encoding="utf-8")


def _dump(path: Path, payload) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(_json_safe(payload), fh, indent=2, ensure_ascii=False)


def _json_safe(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


# ------------------------------------------------------------------ markdown


def _render_debate(report: SwarmReport) -> str:
    lines = [f"# Debate transcript ({report.start} to {report.end})", ""]
    rounds = sorted({turn.round_no for turn in report.turns})
    for round_no in rounds:
        lines.append(f"## Round {round_no}")
        lines.append("")
        for turn in (t for t in report.turns if t.round_no == round_no):
            lines.append(f"- **{turn.challenger} -> {turn.target}** `{turn.kind}`: "
                         f"{turn.claim}")
            lines.append(f"  - Response: {turn.response}")
            lines.append(f"  - Outcome: **{turn.outcome}**")
        lines.append("")
    return "\n".join(lines) + "\n"


def _render_report(report: SwarmReport) -> str:
    verdict = report.verdict
    lines = [
        "# Strategy Swarm Report",
        "",
        f"- Period: {report.start} to {report.end} ({report.days} sessions).",
        f"- Universe sample: {report.symbols} symbols, walk-forward split at "
        f"{report.split_day}.",
        f"- Experts: {len(report.experts)}; genomes tested: {len(report.evidence)}.",
        "- Regime mix: " + ", ".join(
            f"{name} {share:.0%}" for name, share in sorted(report.regime_mix.items())),
        f"- Generated: {datetime.now().isoformat(timespec='seconds')}.",
        "",
        "## Verdict",
        "",
    ]
    lines.extend(f"- {line}" for line in verdict.rationale)
    lines.append(f"- Confidence: {verdict.confidence:.0%} of duel points.")
    lines.append("")
    lines.append("| Rank | Expert | Final score |")
    lines.append("|---|---|---|")
    for rank, (expert, score) in enumerate(verdict.ranking, 1):
        lines.append(f"| {rank} | {expert} | {score:.3f} |")
    lines.append("")

    lines.extend(["## Experts and theses", ""])
    for expert in report.experts:
        proposal = report.proposals[expert.key]
        lines.append(f"### {expert.name} (`{expert.key}`)")
        lines.append("")
        lines.append(expert.thesis)
        lines.append("")
        lines.append(f"- Genome: `{proposal.genome.key}` - {proposal.genome.label}")
        lines.append(f"- Literature: {'; '.join(expert.citations)}")
        lines.append("")

    lines.extend(["## Arena scorecard", "",
                  "| Genome | Expert | Sharpe | IS | OOS | CAGR | OOS CAGR "
                  "| Max DD | PF | Trades | Stability |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"])
    for key in sorted(report.evidence):
        ev = report.evidence[key]
        expert = key.split(".")[0]
        lines.append(
            f"| `{key}` | {expert} | {ev.sharpe:.2f} | {ev.is_sharpe:.2f} "
            f"| {ev.oos_sharpe:.2f} | {ev.cagr:.1%} | {ev.oos_cagr:.1%} "
            f"| {ev.max_dd:.0%} | {ev.profit_factor:.2f} | {ev.trades} "
            f"| {ev.stability:.0%} |")
    lines.append("")

    lines.extend(["## Debate", ""])
    rounds = sorted({turn.round_no for turn in report.turns})
    for round_no in rounds:
        lines.append(f"### Round {round_no}")
        lines.append("")
        for turn in (t for t in report.turns if t.round_no == round_no):
            lines.append(f"- **{turn.challenger} -> {turn.target}** "
                         f"`{turn.kind}`: {turn.claim}")
            lines.append(f"  - {turn.response} ({turn.outcome})")
        lines.append("")

    lines.extend(["## Mixture-of-experts routing", "",
                  "| Regime | " +
                  " | ".join(sorted(report.gate.weights.get("bull", {}))) + " |",
                  "|---|" + "---|" * len(report.gate.weights.get("bull", {}))])
    for regime in ("bull", "sideways", "bear"):
        weights = report.gate.weights.get(regime, {})
        cells = " | ".join(f"{weights[k]:.2f}" for k in sorted(weights))
        lines.append(f"| {regime} | {cells} |")
    lines.append("")

    if report.latest:
        latest = report.latest
        lines.extend([
            "## Latest session routing",
            "",
            f"- Session: {latest['day']}; regime known at the open: "
            f"{latest['regime']}.",
            "- Expert candidate counts: " + ", ".join(
                f"{key} {count}" for key, count in sorted(latest["per_expert"].items())),
            "",
        ])
        if latest["picks"]:
            lines.append("| Symbol | Exchange | Blend score | Close |")
            lines.append("|---|---|---|---|")
            for pick in latest["picks"]:
                lines.append(f"| {pick['symbol']} | {pick['exchange']} "
                             f"| {pick['score']:.3f} | {pick['close']:.2f} |")
        else:
            lines.append("No candidate survived the regime gate on this session.")
        lines.append("")

    lines.extend(["## Literature behind the theses", ""])
    seen: set[str] = set()
    for expert in report.experts:
        for citation in expert.citations:
            if citation not in seen:
                seen.add(citation)
                lines.append(f"- {citation}")
    lines.append("")

    lines.extend([
        "## Caveats",
        "",
        "- Fills are idealized (stops at the stop price, entries at the next open); "
        "absolute Sharpes are optimistic, relative ordering is the usable signal.",
        "- yfinance history is survivorship-biased: delisted losers are absent, so "
        "every expert inherits an upward bias.",
        "- The last 30% of the sample is used as an OOS metric in the final ranking, "
        "so it is a robustness check, not a pristine holdout.",
        "- Regime labels come from the sampled universe's equal-weight index, not "
        "from Nifty, so they describe this tradeable set.",
        "- No fundamentals or earnings dates are available locally, so PEAD, value "
        "and quality factors are documented but not testable here.",
        "",
    ])
    return "\n".join(lines) + "\n"


def _parse(text: str) -> Date:
    return datetime.strptime(text[:10], "%Y-%m-%d").date()
