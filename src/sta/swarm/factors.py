"""Extended per-symbol factors for the strategy swarm.

The live scanner's feature set (``sta.scanner.features``) is reused as the
base and joined with the factors each expert thesis needs:

- medium/long-horizon momentum: ``ret_1m``, ``ret_6m``, ``ret_12_1`` (12-1)
- risk: ``vol_20``, ``vol_60``, ``atr_pct``, ``skew_60``
- breakout: ``donchian_20``, ``donchian_55``
- volume: ``volume_z``
- mean reversion: ``ret_5d``, ``reversal_5``, ``dist_ma50``
- quality of the trend: ``mom_quality``, ``up_ratio_60``
- regime inputs: ``above_ma50``, ``above_ma200``, ``ret_1d``

Everything is vectorized and purely a function of one symbol's history.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..scanner.features import compute_features

_ANN = np.sqrt(252.0)


def _true_range(hist: pd.DataFrame) -> pd.Series:
    prev = hist["close"].shift(1)
    return np.maximum(
        hist["high"] - hist["low"],
        np.maximum((hist["high"] - prev).abs(), (hist["low"] - prev).abs()),
    )


def swarm_features(hist: pd.DataFrame) -> pd.DataFrame:
    """Base scanner features plus the swarm's extended factor family."""
    base = compute_features(hist, include_alt_gates=False)
    close, high, volume = hist["close"], hist["high"], hist["volume"]
    ret = close.pct_change()

    ma50 = close.rolling(50).mean()
    ma200 = close.rolling(200).mean()
    vol_mean = volume.rolling(20).mean()
    vol_std = volume.rolling(20).std().replace(0.0, np.nan)

    extra = pd.DataFrame({
        "ret_1d": ret,
        "ret_5d": close.pct_change(5),
        "ret_1m": close.pct_change(21),
        "ret_6m": close.pct_change(126),
        "ret_12_1": close.shift(21).pct_change(252),
        "vol_20": ret.rolling(20).std() * _ANN,
        "vol_60": ret.rolling(60).std() * _ANN,
        "atr_pct": _true_range(hist).ewm(alpha=1.0 / 22, adjust=False).mean() / close,
        "skew_60": ret.rolling(60).skew(),
        "donchian_20": close / high.rolling(20).max() - 1.0,
        "donchian_55": close / high.rolling(55).max() - 1.0,
        "volume_z": (volume - vol_mean) / vol_std,
        "reversal_5": -ret.rolling(5).sum(),
        "dist_ma50": close / ma50 - 1.0,
        "mom_quality": close.pct_change(126) / (ret.rolling(60).std() * _ANN),
        "up_ratio_60": (ret > 0).rolling(60).mean(),
        "above_ma50": close > ma50,
        "above_ma200": close > ma200,
    }, index=hist.index)
    return base.join(extra)


FACTOR_COLUMNS = (
    "ret_1d", "ret_5d", "ret_1m", "ret_3m", "ret_6m", "ret_12_1",
    "vol_20", "vol_60", "atr_pct", "skew_60",
    "donchian_20", "donchian_55", "volume_z", "vol_ratio", "reversal_5",
    "dist_ma50", "mom_quality", "up_ratio_60", "pct_from_high",
    "turnover_20d", "slope_50", "slope_150", "accel",
)
