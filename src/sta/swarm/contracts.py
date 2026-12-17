"""Immutable data contracts shared across the strategy swarm.

Every layer (experts, arena, debate, gate, judge) exchanges only these
types, so the modules stay decoupled and testable without I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

_GATE_OPS = (">=", "<=", "rank>=", "rank<=")


@dataclass(frozen=True)
class Gate:
    """One declarative filter applied to a day's cross-section.

    ``op`` is one of ``>=``, ``<=``, ``rank>=``, ``rank<=``. Rank gates
    compare the percentile rank inside the day (0..1), not the raw value.
    """

    column: str
    op: str
    value: float

    def __post_init__(self) -> None:
        if self.op not in _GATE_OPS:
            raise ValueError(f"unknown gate op {self.op!r}; use one of {_GATE_OPS}")


@dataclass(frozen=True)
class Genome:
    """A complete, testable strategy recipe proposed by one expert.

    The genome is the unit of both the arena (it can be backtested) and the
    debate (experts attack each other's genomes). ``gates`` and ``weights``
    define the entry model; the remaining fields map onto the validated exit
    rules in ``sta.live.rules``.
    """

    key: str
    expert: str
    label: str
    thesis: str
    gates: tuple[Gate, ...] = ()
    weights: tuple[tuple[str, float], ...] = ()
    top_n: int = 10
    trailing: bool = True
    trailing_atr_mult: float = 3.0
    atr_window: int = 22
    target_pct: float = 0.30
    max_hold_days: int = 40
    ma_exit_window: int | None = None
    regime_filter: str | None = None  # "bull" | "not_bear" | None


@dataclass(frozen=True)
class Evidence:
    """Everything the arena measured about one genome.

    In-sample and out-of-sample metrics come from one backtest sliced at the
    walk-forward boundary, so a strategy is never evaluated on two
    different simulations. Regime attribution uses the market regime of the
    session a return was earned in.
    """

    trades: int = 0
    sharpe: float = 0.0
    cagr: float = 0.0
    max_dd: float = 0.0
    win_rate: float = 0.0
    profit_factor: float = 0.0
    expectancy: float = 0.0
    is_sharpe: float = 0.0
    oos_sharpe: float = 0.0
    oos_cagr: float = 0.0
    recovery: float = 0.0
    stability: float = 0.0
    yearly_pnl: dict[int, float] = field(default_factory=dict)
    regime_sharpe: dict[str, float] = field(default_factory=dict)
    regime_pnl: dict[str, float] = field(default_factory=dict)
    best_trade_share: float = 0.0
    exposure: float = 0.0
    nav: pd.Series | None = field(default=None, repr=False, compare=False)

    def as_dict(self) -> dict:
        return {
            "trades": self.trades,
            "sharpe": round(self.sharpe, 4),
            "cagr": round(self.cagr, 4),
            "max_dd": round(self.max_dd, 4),
            "win_rate": round(self.win_rate, 4),
            "profit_factor": round(self.profit_factor, 4),
            "expectancy": round(self.expectancy, 4),
            "is_sharpe": round(self.is_sharpe, 4),
            "oos_sharpe": round(self.oos_sharpe, 4),
            "oos_cagr": round(self.oos_cagr, 4),
            "recovery": round(self.recovery, 4),
            "stability": round(self.stability, 4),
            "yearly_pnl": {int(k): round(v, 2) for k, v in self.yearly_pnl.items()},
            "regime_sharpe": {k: round(v, 4) for k, v in self.regime_sharpe.items()},
            "regime_pnl": {k: round(v, 2) for k, v in self.regime_pnl.items()},
            "best_trade_share": round(self.best_trade_share, 4),
            "exposure": round(self.exposure, 4),
        }


@dataclass
class Proposal:
    """An expert's live position in the debate."""

    expert: str
    genome: Genome
    evidence: Evidence
    thesis: str
    base_score: float = 0.0
    score: float = 0.0
    alive: bool = True
    revisions: int = 0
    alt: Genome | None = None
    alt_evidence: Evidence | None = None


@dataclass(frozen=True)
class Challenge:
    """One falsifiable attack on another expert's proposal."""

    challenger: str
    target: str
    kind: str        # overfit | regime_fragile | underpowered | tail_risk | ...
    claim: str
    metric: str
    value: float
    severity: float  # 0..1, higher = more damaging


@dataclass(frozen=True)
class Rebuttal:
    """The target's answer to a challenge."""

    challenge: Challenge
    response: str
    outcome: str       # "defended" | "conceded" | "revised"
    score_delta: float


@dataclass(frozen=True)
class DebateTurn:
    """One line of the debate transcript."""

    round_no: int
    challenger: str
    target: str
    kind: str
    claim: str
    response: str = ""
    outcome: str = ""


@dataclass
class Verdict:
    """The judge's final ranking and rationale."""

    winner: str
    winner_genome: str
    ranking: list[tuple[str, float]] = field(default_factory=list)
    rationale: list[str] = field(default_factory=list)
    confidence: float = 0.0
    duels: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "winner": self.winner,
            "winner_genome": self.winner_genome,
            "ranking": [(k, round(v, 4)) for k, v in self.ranking],
            "rationale": self.rationale,
            "confidence": round(self.confidence, 4),
            "duels": self.duels,
        }
