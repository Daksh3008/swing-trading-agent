"""Arena: backtests each genome and turns the result into Evidence.

Every genome runs through the same validated engine, cost model and rules
as the live desk, so an expert cannot "win" the debate with a strategy
that would not survive the real execution path. From one run the arena
slices:

- in-sample vs out-of-sample Sharpe at the walk-forward boundary
- per-year P&L (stability)
- per-regime Sharpe and return attribution (regime dependence)
- trade statistics and concentration (is the edge one lucky trade?)

The OOS slice is a metric of a frozen strategy, not a second fitting
pass: no parameter is re-estimated on it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date as Date

import numpy as np
import pandas as pd

from ..backtest.costs import CostModel
from ..backtest.engine import BacktestEngine, BacktestResult, StrategyParams, Trade
from .contracts import Evidence, Genome
from .genome import GenomeScanner
from .panel import FeaturePanel

log = logging.getLogger(__name__)

_TRADING_DAYS = 252.0


@dataclass(frozen=True)
class BookParams:
    """Portfolio-level knobs shared by every genome in one swarm run."""

    position_size: float = 15_000.0
    max_positions: int = 4
    stop_pct: float = 0.10


class Arena:
    def __init__(self, panel: FeaturePanel, bars: dict[str, pd.DataFrame],
                 days: list[Date], book: BookParams | None = None,
                 costs: CostModel | None = None, split: float = 0.7):
        if not 0.0 < split < 1.0:
            raise ValueError("split must be inside (0, 1)")
        self.panel = panel
        self.bars = bars
        self.days = sorted(days)
        self.book = book or BookParams()
        self.costs = costs or CostModel()
        cut = int(len(self.days) * split)
        self.split_day = self.days[min(max(cut, 1), len(self.days) - 1)]

    def evaluate(self, genome: Genome) -> Evidence:
        scanner = GenomeScanner(self.panel, genome)
        params = StrategyParams(
            position_size=self.book.position_size,
            max_positions=self.book.max_positions,
            stop_pct=self.book.stop_pct,
            target_pct=genome.target_pct,
            max_hold_days=genome.max_hold_days,
            trailing=genome.trailing,
            trailing_atr_mult=genome.trailing_atr_mult,
            atr_window=genome.atr_window,
            ma_exit_window=genome.ma_exit_window,
        )
        engine = BacktestEngine(scanner, self.bars, self.days,
                                params=params, costs=self.costs)
        result = engine.run()
        log.info("arena %s: %d days, %d trades", genome.key,
                 len(self.days), len(result.trades))
        return self._evidence(result)

    # ------------------------------------------------------------- internals

    def _evidence(self, result: BacktestResult) -> Evidence:
        nav = result.nav
        closed = [t for t in result.trades if t.exit_date is not None]
        oos_nav = nav[nav.index >= pd.Timestamp(self.split_day)]
        is_nav = nav[nav.index < pd.Timestamp(self.split_day)]
        oos = _metrics(oos_nav)
        is_ = _metrics(is_nav)
        full = _metrics(nav)

        regime_ret, regime_sharpe = self._regime_attribution(nav)
        yearly = _yearly_pnl(closed)
        stability = (sum(1 for v in yearly.values() if v > 0) / len(yearly)
                     if yearly else 0.0)
        return Evidence(
            trades=len(closed),
            sharpe=full["sharpe"],
            cagr=full["cagr"],
            max_dd=full["max_dd"],
            win_rate=_win_rate(closed),
            profit_factor=_profit_factor(closed),
            expectancy=_expectancy(closed),
            is_sharpe=is_["sharpe"],
            oos_sharpe=oos["sharpe"],
            oos_cagr=oos["cagr"],
            recovery=full["cagr"] / abs(full["max_dd"]) if full["max_dd"] else 0.0,
            stability=stability,
            yearly_pnl=yearly,
            regime_sharpe=regime_sharpe,
            regime_pnl=regime_ret,
            best_trade_share=_best_trade_share(closed),
            exposure=float(result.daily_exposure.mean()) if len(result.daily_exposure) else 0.0,
            nav=nav,
        )

    def _regime_attribution(self, nav: pd.Series) -> tuple[dict[str, float], dict[str, float]]:
        returns = nav.pct_change().dropna()
        labels = [self.panel.regime(ts.date()) for ts in returns.index]
        frame = pd.DataFrame({"ret": returns.values, "regime": labels})
        pnl: dict[str, float] = {}
        sharpes: dict[str, float] = {}
        for regime, group in frame.groupby("regime"):
            series = group["ret"]
            pnl[str(regime)] = float(series.sum())
            std = float(series.std())
            sharpes[str(regime)] = (float(series.mean()) / std * np.sqrt(_TRADING_DAYS)
                                    if len(series) >= 10 and std > 0 else 0.0)
        return pnl, sharpes


# ----------------------------------------------------------------- metrics


def _metrics(nav: pd.Series) -> dict:
    if nav is None or len(nav) < 3:
        return {"sharpe": 0.0, "cagr": 0.0, "max_dd": 0.0}
    returns = nav.pct_change().dropna()
    std = float(returns.std())
    days = max((nav.index[-1] - nav.index[0]).days, 1)
    cagr = float(nav.iloc[-1] / nav.iloc[0]) ** (365.0 / days) - 1.0
    return {
        "sharpe": float(returns.mean() / std * np.sqrt(_TRADING_DAYS)) if std > 0 else 0.0,
        "cagr": cagr,
        "max_dd": float((nav / nav.cummax() - 1.0).min()),
    }


def _win_rate(trades: list[Trade]) -> float:
    return sum(1 for t in trades if t.pnl > 0) / len(trades) if trades else 0.0


def _profit_factor(trades: list[Trade]) -> float:
    wins = sum(t.pnl for t in trades if t.pnl > 0)
    losses = abs(sum(t.pnl for t in trades if t.pnl <= 0))
    return float(wins / losses) if losses > 0 else (float("inf") if wins else 0.0)


def _expectancy(trades: list[Trade]) -> float:
    return float(np.mean([t.return_pct for t in trades])) if trades else 0.0


def _best_trade_share(trades: list[Trade]) -> float:
    wins = [t.pnl for t in trades if t.pnl > 0]
    total = sum(wins)
    return float(max(wins) / total) if wins and total > 0 else 0.0


def _yearly_pnl(trades: list[Trade]) -> dict[int, float]:
    yearly: dict[int, float] = {}
    for trade in trades:
        if trade.exit_date is None:
            continue
        year = trade.exit_date.year
        yearly[year] = yearly.get(year, 0.0) + trade.pnl
    return dict(sorted(yearly.items()))
