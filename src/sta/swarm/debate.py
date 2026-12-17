"""Cross-examination protocol: agents challenge each other's evidence.

A round is simultaneous: every expert inspects the same snapshot, raises
its strongest falsifiable objections (weighted by its own focus), and only
then are the responses applied. That simultaneity is what makes the agents
independent - nobody reacts to a rebuttal before it is spoken.

Challenges are derived from measurements, never from prose. Each rule
maps one piece of evidence to a severity in 0..1, so "why will it be
profitable" is answered with data the target must defend.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .contracts import Challenge, DebateTurn, Proposal, Rebuttal
from .experts import Expert
from .scoring import raw_composite


@dataclass(frozen=True)
class _Finding:
    kind: str
    metric: str
    value: float
    severity: float
    claim: str


def _clip(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    if not np.isfinite(value):
        return 0.0
    return max(lo, min(hi, value))


_Finder = Callable[[Proposal, dict[str, Proposal]], _Finding | None]


# --------------------------------------------------------------- challenge rules


def _overfit(p: Proposal, _: dict[str, Proposal]) -> _Finding | None:
    ev = p.evidence
    if ev.trades < 10 or ev.is_sharpe <= 0.2:
        return None
    ratio = ev.oos_sharpe / ev.is_sharpe
    if ratio >= 0.6:
        return None
    return _Finding(
        "overfit", "oos_vs_is_sharpe", ratio, _clip(1.0 - ratio),
        f"In-sample Sharpe {ev.is_sharpe:.2f} decays to {ev.oos_sharpe:.2f} out of "
        f"sample ({ratio:.0%} retained) - is the edge fitted to the early sample?")


def _regime_fragile(p: Proposal, _: dict[str, Proposal]) -> _Finding | None:
    ev = p.evidence
    positives = {k: v for k, v in ev.regime_pnl.items() if v > 0}
    total = sum(positives.values())
    if not positives or total <= 0 or ev.trades < 20:
        return None
    regime, best = max(positives.items(), key=lambda kv: kv[1])
    share = best / total
    if share <= 0.55:
        return None
    bear = ev.regime_sharpe.get("bear", 0.0)
    return _Finding(
        "regime_fragile", "best_regime_share", share,
        _clip((share - 0.55) / 0.45),
        f"{share:.0%} of your net return came from the {regime} regime; your "
        f"bear-regime Sharpe is {bear:.2f}.")


def _underpowered(p: Proposal, _: dict[str, Proposal]) -> _Finding | None:
    ev = p.evidence
    if ev.trades >= 80:
        return None
    return _Finding(
        "underpowered", "trades", float(ev.trades), _clip(1.0 - ev.trades / 80.0),
        f"Only {ev.trades} closed trades - the Sharpe estimate sits inside the noise band.")


def _tail_risk(p: Proposal, cohort: dict[str, Proposal]) -> _Finding | None:
    ev = p.evidence
    dds = [q.evidence.max_dd for q in cohort.values()
           if q.expert != p.expert and q.evidence.trades >= 20]
    if not dds or ev.trades < 20:
        return None
    median = float(np.median(dds))
    if median >= 0 or ev.max_dd >= median * 1.2:
        return None
    return _Finding(
        "tail_risk", "max_drawdown", ev.max_dd,
        _clip((median - ev.max_dd) / abs(median)),
        f"Max drawdown {ev.max_dd:.0%} against a cohort median of {median:.0%} - "
        "the return does not pay for the risk.")


def _redundant(p: Proposal, cohort: dict[str, Proposal]) -> _Finding | None:
    corr, peer = _max_corr(p, cohort)
    if peer is None or corr <= 0.85:
        return None
    return _Finding(
        "redundant", "nav_correlation", corr, _clip((corr - 0.85) / 0.15),
        f"Your daily NAV correlates {corr:.2f} with {peer}'s - are you adding a "
        "distinct edge or a second copy?")


def _lucky_streak(p: Proposal, _: dict[str, Proposal]) -> _Finding | None:
    ev = p.evidence
    if ev.trades < 10 or ev.best_trade_share <= 0.25:
        return None
    share = ev.best_trade_share
    return _Finding(
        "lucky_streak", "best_trade_share", share, _clip((share - 0.25) / 0.50),
        f"Your single best trade produced {share:.0%} of gross profit - the edge "
        "may be one outlier.")


_RULES: tuple[_Finder, ...] = (
    _overfit, _regime_fragile, _underpowered, _tail_risk, _redundant, _lucky_streak,
)


def _max_corr(p: Proposal, cohort: dict[str, Proposal]) -> tuple[float, str | None]:
    nav = p.evidence.nav
    if nav is None:
        return 0.0, None
    best, peer = 0.0, None
    for q in cohort.values():
        if q.expert == p.expert or q.evidence.nav is None:
            continue
        joined = pd.concat([nav, q.evidence.nav], axis=1, join="inner").dropna()
        if len(joined) < 20:
            continue
        corr = joined.iloc[:, 0].pct_change().corr(joined.iloc[:, 1].pct_change())
        if np.isfinite(corr) and corr > best:
            best, peer = float(corr), q.expert
    return best, peer


# ---------------------------------------------------------------------- debate


class Debate:
    def __init__(self, experts: list[Expert], proposals: dict[str, Proposal],
                 rounds: int = 2):
        self.experts = experts
        self.proposals = proposals
        self.rounds = rounds
        self.turns: list[DebateTurn] = []
        self._asked: set[tuple[str, str]] = set()

    def run(self) -> list[DebateTurn]:
        for round_no in range(1, self.rounds + 1):
            pool: list[tuple[float, Challenge]] = []
            for expert in self.experts:
                pool.extend(self._ranked_challenges(expert))
            for challenge in _select(pool, set(self.proposals)):
                self._respond(challenge, round_no)
        return self.turns

    # ---------------------------------------------------------------- rounds

    def _ranked_challenges(self, expert: Expert) -> list[tuple[float, Challenge]]:
        ranked: list[tuple[float, Challenge]] = []
        for target in self.proposals.values():
            if target.expert == expert.key or not target.alive:
                continue
            for rule in _RULES:
                finding = rule(target, self.proposals)
                if finding is None:
                    continue
                if (target.expert, finding.kind) in self._asked:
                    continue
                affinity = expert.focus.get(finding.kind, 0.5)
                ranked.append((finding.severity * (0.5 + affinity), Challenge(
                    challenger=expert.key, target=target.expert, kind=finding.kind,
                    claim=finding.claim, metric=finding.metric,
                    value=finding.value, severity=finding.severity)))
        return ranked

    def _respond(self, challenge: Challenge, round_no: int) -> None:
        self._asked.add((challenge.target, challenge.kind))
        proposal = self.proposals[challenge.target]
        rebuttal = _rebut(challenge, proposal, self.proposals)
        proposal.score = max(0.0, proposal.score + rebuttal.score_delta)
        if rebuttal.outcome == "revised" and proposal.alt is not None:
            proposal.genome = proposal.alt
            proposal.evidence = proposal.alt_evidence
            proposal.alt = None
            proposal.alt_evidence = None
            proposal.revisions += 1
            # the revised genome is a new claim: it may be questioned afresh
            self._asked = {item for item in self._asked
                           if item[0] != challenge.target}
        self.turns.append(DebateTurn(
            round_no=round_no, challenger=challenge.challenger,
            target=challenge.target, kind=challenge.kind,
            claim=challenge.claim, response=rebuttal.response,
            outcome=rebuttal.outcome))


def _select(pool: list[tuple[float, Challenge]],
            targets: set[str], per_target: int = 2,
            per_kind: int = 3) -> list[Challenge]:
    """Choose a round's challenges: coverage first, then severity.

    Every proposal gets its strongest objection before anyone gets a
    second one, so the leaders cannot hide behind the weakest member.
    Repeats of the same challenge kind are capped in the fill pass; a
    question that was already answered is never asked again.
    """
    ordered = sorted(pool, key=lambda item: (-item[0], item[1].target,
                                             item[1].kind, item[1].challenger))
    kept: list[Challenge] = []
    target_count: dict[str, int] = {}
    kind_count: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()

    def take(challenge: Challenge) -> None:
        kept.append(challenge)
        seen.add((challenge.target, challenge.kind))
        target_count[challenge.target] = target_count.get(challenge.target, 0) + 1
        kind_count[challenge.kind] = kind_count.get(challenge.kind, 0) + 1

    covered: set[str] = set()
    for _, challenge in ordered:
        if challenge.target in covered or challenge.target not in targets:
            continue
        take(challenge)
        covered.add(challenge.target)
    for _, challenge in ordered:
        if (challenge.target, challenge.kind) in seen:
            continue
        if target_count.get(challenge.target, 0) >= per_target:
            continue
        if kind_count.get(challenge.kind, 0) >= per_kind:
            continue
        take(challenge)
    return kept


# -------------------------------------------------------------------- rebuttal


def _rebut(challenge: Challenge, proposal: Proposal,
           cohort: dict[str, Proposal]) -> Rebuttal:
    ev = proposal.evidence
    kind = challenge.kind

    if kind == "overfit":
        ratio = ev.oos_sharpe / max(ev.is_sharpe, 0.1)
        if ev.oos_sharpe > 0.3 and ratio >= 0.5:
            return Rebuttal(
                challenge,
                f"I defend it: OOS Sharpe {ev.oos_sharpe:.2f} is {ratio:.0%} of the "
                f"in-sample figure over {ev.trades} trades. Decay, not collapse.",
                "defended", 0.02)
        return _concede_or_revise(
            challenge, proposal,
            f"I concede the decay: OOS Sharpe {ev.oos_sharpe:.2f} against in-sample "
            f"{ev.is_sharpe:.2f}.")

    if kind == "regime_fragile":
        positives = sorted((v for v in ev.regime_pnl.values() if v > 0), reverse=True)
        second = positives[1] if len(positives) > 1 else 0.0
        if positives and second > 0.3 * positives[0]:
            return Rebuttal(
                challenge,
                f"A second regime also paid ({second:.2f} vs {positives[0]:.2f}); the "
                "edge is not one regime.",
                "defended", 0.02)
        return _concede_or_revise(
            challenge, proposal,
            f"I concede that the {max(ev.regime_pnl, key=ev.regime_pnl.get, default='unknown')} "
            "regime carries the result.")

    if kind == "underpowered":
        if ev.profit_factor >= 2.0 and ev.trades >= 40:
            return Rebuttal(
                challenge,
                f"Selective by design: {ev.trades} trades at profit factor "
                f"{ev.profit_factor:.1f}. More trades would mostly add noise.",
                "defended", 0.02)
        return _concede_or_revise(
            challenge, proposal,
            f"I concede: {ev.trades} trades at profit factor {ev.profit_factor:.1f} "
            "is thin evidence.")

    if kind == "tail_risk":
        recoveries = [q.evidence.recovery for q in cohort.values()
                      if q.expert != proposal.expert and q.evidence.trades >= 20]
        median = float(np.median(recoveries)) if recoveries else 0.0
        if ev.recovery >= median:
            return Rebuttal(
                challenge,
                f"My recovery factor {ev.recovery:.2f} beats the cohort median "
                f"{median:.2f}; the drawdown is paid for by the return.",
                "defended", 0.02)
        return _concede_or_revise(
            challenge, proposal,
            f"I concede the tail: recovery factor {ev.recovery:.2f} against a median "
            f"{median:.2f}.")

    if kind == "redundant":
        corr, peer = _max_corr(proposal, cohort)
        if peer is None or corr < 0.80:
            return Rebuttal(
                challenge,
                f"Re-checked: the highest daily-return correlation is {corr:.2f} - "
                "below the crowding line.",
                "defended", 0.02)
        return _concede_or_revise(
            challenge, proposal,
            f"I concede the overlap: {corr:.2f} correlation with {peer}.")

    if kind == "lucky_streak":
        if ev.profit_factor >= 2.5 and ev.best_trade_share < 0.40:
            return Rebuttal(
                challenge,
                f"The edge is broad: profit factor {ev.profit_factor:.1f} with the "
                f"best trade at only {ev.best_trade_share:.0%} of gross profit.",
                "defended", 0.02)
        return _concede_or_revise(
            challenge, proposal,
            f"I concede the concentration: one trade is {ev.best_trade_share:.0%} of "
            "gross profit.")

    return Rebuttal(challenge, "No response.", "conceded",
                    -0.05 * challenge.severity)


def _concede_or_revise(challenge: Challenge, proposal: Proposal,
                       text: str) -> Rebuttal:
    if (proposal.alt is not None and proposal.alt_evidence is not None
            and proposal.revisions == 0
            and raw_composite(proposal.alt_evidence) > raw_composite(proposal.evidence)):
        delta = 0.5 * (raw_composite(proposal.alt_evidence)
                       - raw_composite(proposal.evidence)) - 0.01
        return Rebuttal(
            challenge, text + f" I rotate to my alternative genome '{proposal.alt.label}'.",
            "revised", delta)
    return Rebuttal(challenge, text + " I keep the strategy but lose this exchange.",
                    "conceded", -0.08 * challenge.severity)
