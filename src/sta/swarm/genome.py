"""GenomeScanner: turns a declarative ``Genome`` into a Scanner.

One class serves every expert. A genome is data (gates, weights, regime
filter), so adding a strategy never means adding engine code - the swarm
can search a space of strategies without touching the execution path.

The scan is a pure function of the precomputed day frame:

1. keep symbols that are universe members that day
2. apply the genome's gates (raw value or cross-sectional percentile rank)
3. score = weighted sum of percentile ranks
4. emit the top ``top_n`` as ``ScanCandidate``

No look-ahead: the frame for day D only contains features computed from
bars up to and including D, and the engine enters at D+1's open.
"""

from __future__ import annotations

from datetime import date as Date

import numpy as np
import pandas as pd

from ..core.models import Exchange, ScanCandidate
from ..scanner.momentum import Scanner
from .contracts import Gate, Genome
from .panel import FeaturePanel


class GenomeScanner(Scanner):
    def __init__(self, panel: FeaturePanel, genome: Genome, live: bool = False):
        """``live`` makes the regime filter use only pre-session information.

        A backtest attributes a completed session to its own regime; a live
        scan must never know today's regime before placing an order.
        """
        self.panel = panel
        self.genome = genome
        self.live = live
        self._required = sorted({g.column for g in genome.gates}
                                | {c for c, _ in genome.weights})

    def scan(self, day: Date) -> list[ScanCandidate]:
        day = day.date() if isinstance(day, pd.Timestamp) else day
        feats = self.panel.frame(day)
        if feats is None or feats.empty:
            return []
        if self.genome.regime_filter:
            regime = self.panel.regime_before(day) if self.live else self.panel.regime(day)
            if not _regime_allows(self.genome.regime_filter, regime):
                return []
        missing = [c for c in self._required if c not in feats.columns]
        if missing:
            raise KeyError(f"genome {self.genome.key}: unknown factor columns {missing}")

        feats = feats[[self.panel.membership.__contains__(
            (str(r.exchange), str(r.symbol), day))
            for r in feats[["exchange", "symbol"]].itertuples(index=False)]]
        if feats.empty:
            return []
        scored = _score(feats, self.genome)
        if scored.empty:
            return []
        scored = scored.sort_values("score", ascending=False)
        return _to_candidates(scored.head(self.genome.top_n))


def _rank(series: pd.Series) -> pd.Series:
    return series.rank(pct=True, na_option="keep")


def _apply_gate(frame: pd.DataFrame, gate: Gate) -> pd.Series:
    col = frame[gate.column]
    if gate.op.startswith("rank"):
        col = _rank(col)
    if gate.op.endswith(">="):
        return col >= gate.value
    return col <= gate.value


def _score(frame: pd.DataFrame, genome: Genome) -> pd.DataFrame:
    out = frame
    for gate in genome.gates:
        out = out[_apply_gate(out, gate).fillna(False)]
    if out.empty:
        return out
    score = pd.Series(0.0, index=out.index)
    for column, weight in genome.weights:
        score = score + weight * _rank(out[column]).fillna(0.0)
    out = out.copy()
    out["score"] = score
    return out


def _to_candidates(scored: pd.DataFrame) -> list[ScanCandidate]:
    out = []
    for row in scored.itertuples(index=False):
        try:
            exchange = Exchange(str(row.exchange))
        except ValueError:
            continue
        out.append(ScanCandidate(
            symbol=str(row.symbol), exchange=exchange,
            isin=str(getattr(row, "isin", "") or ""),
            name=str(getattr(row, "name", row.symbol)),
            score=float(row.score), close=float(row.close),
            volume=int(row.volume) if np.isfinite(row.volume) else 0,
            turnover=float(getattr(row, "turnover_20d", 0.0)),
        ))
    return out


def _regime_allows(rule: str, regime: str) -> bool:
    if rule == "bull":
        return regime == "bull"
    if rule == "not_bear":
        return regime != "bear"
    if rule == "bear":
        return regime == "bear"
    raise ValueError(f"unknown regime filter {rule!r}")
