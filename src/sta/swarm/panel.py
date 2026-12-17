"""Feature panel: one pass over history -> per-day cross-sections + regime.

Building the panel once and reusing it across every genome is what makes an
arena of many strategies affordable: each expert only re-filters and
re-ranks the same day frame.

The regime label is derived from the equal-weight market index built from
the sampled universe:

- ``bull``     : index above its 200-day average by more than 2% and
                 breadth (share of symbols above their 50-day average) > 50%
- ``bear``     : index below its 200-day average by more than 2% or
                 breadth < 35%
- ``sideways`` : everything else

Attribution uses the regime of the session a return was earned in; live
gating uses the last completed session's regime (no look-ahead).
"""

from __future__ import annotations

import logging
from datetime import date as Date
from datetime import timedelta

import numpy as np
import pandas as pd

from .factors import swarm_features

log = logging.getLogger(__name__)

WARMUP_DAYS = 400  # calendar days of history needed before the first evaluated day


class MembershipIndex:
    """Half-open membership spans: symbol was tradeable inside [start, end]."""

    def __init__(self, membership: pd.DataFrame):
        self._spans: dict[tuple[str, str], list[tuple[Date, Date]]] = {}
        if membership is None or membership.empty:
            return
        for row in membership.itertuples(index=False):
            start = _as_date(row.start)
            end = _as_date(row.end)
            self._spans.setdefault((str(row.exchange), str(row.symbol)), []).append(
                (start, end))

    def __contains__(self, key: tuple[str, str, Date]) -> bool:
        exchange, symbol, day = key
        return any(start <= day <= end
                   for start, end in self._spans.get((exchange, symbol), ()))


class FeaturePanel:
    """Date-indexed factor panel for one swarm run."""

    def __init__(self, histories: dict[str, pd.DataFrame],
                 membership: pd.DataFrame, start: Date, end: Date):
        self._by_day: dict[str, pd.DataFrame] = {}
        self._build(histories, start, end)
        self.membership = MembershipIndex(membership)
        self.market = self._build_market()
        self.regimes = self._label_regimes(self.market)

    # ------------------------------------------------------------------ build

    def _build(self, histories: dict[str, pd.DataFrame], start: Date,
               end: Date) -> None:
        warmup = pd.Timestamp(start) - timedelta(days=WARMUP_DAYS)
        frames = []
        for symbol, hist in histories.items():
            if hist.empty:
                continue
            feats = swarm_features(hist)
            feats["symbol"] = symbol
            feats["close"] = hist["close"].values
            feats["volume"] = hist["volume"].values
            feats["name"] = hist["name"].iloc[0]
            frames.append(feats)
        if not frames:
            return
        out = pd.concat(frames)
        out.index.name = "date"
        out = out.reset_index()
        out = out[(out["date"] >= warmup) & (out["date"] <= pd.Timestamp(end))]
        # float32 halves the panel's memory; ranks do not need double precision
        for col in out.columns:
            if out[col].dtype == np.float64:
                out[col] = out[col].astype(np.float32)
        out["date"] = pd.to_datetime(out["date"]).dt.date
        self._by_day = {str(day): frame.reset_index(drop=True)
                        for day, frame in out.groupby("date")}
        log.info("feature panel: %d symbols, %d days", len(histories),
                 len(self._by_day))

    # ---------------------------------------------------------------- market

    def _build_market(self) -> pd.DataFrame:
        rows = []
        for day, frame in sorted(self._by_day.items()):
            ret = frame["ret_1d"].fillna(0.0)
            rows.append({
                "date": pd.Timestamp(day),
                "mkt_ret": float(ret.mean()),
                "breadth": float(frame["above_ma50"].mean()),
                "med_vol": float(frame["vol_20"].median()),
            })
        market = pd.DataFrame(rows).set_index("date").sort_index()
        market["index"] = (1.0 + market["mkt_ret"]).cumprod()
        ma200 = market["index"].rolling(200, min_periods=100).mean()
        market["trend"] = market["index"] / ma200 - 1.0
        market["vol_ann"] = market["mkt_ret"].rolling(20).std() * np.sqrt(252.0)
        return market

    @staticmethod
    def _label_regimes(market: pd.DataFrame) -> pd.Series:
        labels = []
        for trend, breadth in zip(market["trend"], market["breadth"], strict=False):
            if not np.isfinite(trend):
                labels.append("sideways")
            elif trend < -0.02 or breadth < 0.35:
                labels.append("bear")
            elif trend > 0.02 and breadth > 0.50:
                labels.append("bull")
            else:
                labels.append("sideways")
        return pd.Series(labels, index=market.index, name="regime")

    # ------------------------------------------------------------------- read

    @property
    def days(self) -> list[Date]:
        return sorted(pd.Timestamp(day).date() for day in self._by_day)

    def frame(self, day: Date) -> pd.DataFrame | None:
        return self._by_day.get(str(day))

    def regime(self, day: Date) -> str:
        """Regime of a completed session (attribution)."""
        try:
            return str(self.regimes.loc[pd.Timestamp(day)])
        except KeyError:
            return "sideways"

    def regime_before(self, day: Date) -> str:
        """Regime as known at the open of ``day`` (live gating, no look-ahead)."""
        prior = self.regimes[self.regimes.index < pd.Timestamp(day)]
        return str(prior.iloc[-1]) if len(prior) else "sideways"

    def market_stats(self, day: Date) -> dict:
        try:
            row = self.market.loc[pd.Timestamp(day)]
        except KeyError:
            return {"trend": 0.0, "breadth": 0.0, "vol_ann": 0.0}
        return {"trend": float(row["trend"]) if np.isfinite(row["trend"]) else 0.0,
                "breadth": float(row["breadth"]),
                "vol_ann": float(row["vol_ann"]) if np.isfinite(row["vol_ann"]) else 0.0}


def _as_date(value) -> Date:
    return value.date() if hasattr(value, "date") else value
