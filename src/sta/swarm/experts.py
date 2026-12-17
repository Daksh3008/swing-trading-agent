"""The expert roster: eight independent strategy theses.

Each expert is an agent with its own thesis, its own genome (a fully
testable strategy recipe) and its own cross-examination focus. The theses
are grounded in the published record, and every claim they make is
falsifiable by the arena's evidence:

- Momentum Purist   : cross-sectional price momentum
- Breakout Hunter   : 52-week high / Donchian breakouts
- Trend Rider       : time-series momentum with a long regime filter
- Low-Vol Sentinel  : the low-volatility anomaly, momentum-screened
- Reversal Sniper   : short-term reversal / pullback entries in uptrends
- Volume Scout      : volume-confirmed continuation
- Risk Manager      : volatility-scaled momentum
- Regime Oracle     : breadth/trend overlay that stands aside in bears

Adding an expert is pure data: a thesis, a focus map and one or more
genomes. No engine code changes.
"""

from __future__ import annotations

from dataclasses import dataclass

from .contracts import Gate, Genome

# Shared building blocks so the theses stay readable and DRY.
_MOMENTUM_GATES = (Gate("trend_ok", ">=", 1.0), Gate("ret_3m", "rank>=", 0.85))
_MOMENTUM_WEIGHTS = (("ret_3m", 0.5), ("pct_from_high", 0.3), ("vol_ratio", 0.2))
_TRAIL = {"trailing": True, "trailing_atr_mult": 3.0, "atr_window": 22}


@dataclass(frozen=True)
class Expert:
    """One debating agent: thesis, strategy genomes and cross-exam focus.

    ``focus`` maps challenge kinds to how much this expert cares about them
    (0..1). Two experts with the same evidence raise different challenges,
    which is the point of a swarm: independent priors over what matters.
    """

    key: str
    name: str
    thesis: str
    citations: tuple[str, ...]
    focus: dict[str, float]
    genomes: tuple[Genome, ...]


def build_experts(keys: list[str] | None = None) -> list[Expert]:
    experts = _ROSTER
    if keys:
        wanted = {k.strip() for k in keys}
        experts = [e for e in experts if e.key in wanted]
        if not experts:
            raise ValueError(f"no expert matched {sorted(wanted)}")
    return list(experts)


_ROSTER: tuple[Expert, ...] = (
    Expert(
        key="momentum",
        name="Momentum Purist",
        thesis=("Relative strength persists. Past winners keep winning over one to twelve "
                "months because information diffuses slowly, so I rank the market by "
                "trailing return and buy the strongest names inside an intact MA structure."),
        citations=(
            "Jegadeesh & Titman (1993), Returns to Buying Winners and Selling Losers",
            "Wiest (2023), Momentum: 30 years after Jegadeesh and Titman",
            "Raju (2023), The 52-Week High Effect and Momentum Investing: Evidence from India",
        ),
        focus={"overfit": 0.6, "regime_fragile": 0.7, "underpowered": 0.4,
               "tail_risk": 0.8, "redundant": 0.5, "lucky_streak": 0.9},
        genomes=(
            Genome(key="momentum.mom_rs", expert="momentum", label="3-month relative strength",
                   thesis="Buy the top 15% of 3-month return inside a rising MA structure.",
                   gates=_MOMENTUM_GATES, weights=_MOMENTUM_WEIGHTS, **_TRAIL),
            Genome(key="momentum.mom_6m", expert="momentum", label="6-month momentum",
                   thesis="Buy 6-month winners that are still moving this month.",
                   gates=(Gate("trend_ok", ">=", 1.0), Gate("ret_6m", "rank>=", 0.90),
                          Gate("ret_1m", "rank>=", 0.50)),
                   weights=(("ret_6m", 0.4), ("ret_1m", 0.3), ("mom_quality", 0.3)),
                   **_TRAIL),
        ),
    ),
    Expert(
        key="breakout",
        name="Breakout Hunter",
        thesis=("New highs are not expensive, they are informative. Near the 52-week high "
                "there is no overhead supply of trapped sellers, and anchoring bias makes "
                "the market treat the old high as a ceiling to adjust through slowly."),
        citations=(
            "George & Hwang (2004), The 52-Week High and Momentum Investing",
            "Marshall & Cahan (2010), 52-week high momentum in international markets",
            "Raju (2023), the 52-week high effect in India",
        ),
        focus={"overfit": 0.7, "regime_fragile": 0.6, "underpowered": 0.7,
               "tail_risk": 0.6, "redundant": 0.6, "lucky_streak": 0.8},
        genomes=(
            Genome(key="breakout.break_52w", expert="breakout", label="52-week high breakout",
                   thesis="Within 3% of the 52-week high on 1.5x volume inside an uptrend.",
                   gates=(Gate("pct_from_high", ">=", -0.03), Gate("vol_ratio", ">=", 1.5),
                          Gate("trend_ok", ">=", 1.0)),
                   weights=(("pct_from_high", 0.4), ("vol_ratio", 0.3), ("ret_3m", 0.3)),
                   **_TRAIL),
            Genome(key="breakout.donchian", expert="breakout", label="55-day Donchian breakout",
                   thesis="Turtle-style 55-day channel break with a liquidity floor.",
                   gates=(Gate("donchian_55", ">=", -0.02), Gate("ret_1m", ">=", 0.0),
                          Gate("turnover_20d", "rank>=", 0.30)),
                   weights=(("donchian_55", 0.5), ("volume_z", 0.3), ("mom_quality", 0.2)),
                   **_TRAIL),
        ),
    ),
    Expert(
        key="trend",
        name="Trend Rider",
        thesis=("An asset's own past return predicts its future return across futures, "
                "currencies, commodities and equity indices. The 200-day filter tells me "
                "whether I am riding a trend or swimming against the tide."),
        citations=(
            "Moskowitz, Ooi & Pedersen (2012), Time Series Momentum",
            "Faber (2007), A Quantitative Approach to Tactical Asset Allocation",
        ),
        focus={"overfit": 0.5, "regime_fragile": 0.9, "underpowered": 0.5,
               "tail_risk": 0.7, "redundant": 0.5, "lucky_streak": 0.6},
        genomes=(
            Genome(key="trend.tsmom_12", expert="trend", label="12-month time-series momentum",
                   thesis="Long only when 12-1 momentum is positive above the 200-day MA.",
                   gates=(Gate("ret_12_1", ">=", 0.0), Gate("above_ma200", ">=", 1.0),
                          Gate("trend_ok", ">=", 1.0)),
                   weights=(("ret_12_1", 0.5), ("slope_150", 0.3), ("accel", 0.2)),
                   **_TRAIL),
            Genome(key="trend.tsmom_ma_exit", expert="trend", label="6-month TSMOM, MA exit",
                   thesis="6-month momentum with a 50-day MA exit instead of a chandelier.",
                   gates=(Gate("ret_6m", ">=", 0.0), Gate("above_ma200", ">=", 1.0),
                          Gate("ret_1m", ">=", 0.0)),
                   weights=(("ret_6m", 0.5), ("up_ratio_60", 0.3), ("mom_quality", 0.2)),
                   trailing=True, trailing_atr_mult=3.0, atr_window=22,
                   max_hold_days=60, ma_exit_window=50),
        ),
    ),
    Expert(
        key="lowvol",
        name="Low-Vol Sentinel",
        thesis=("The market pays too little for high-volatility stocks: the low-volatility "
                "anomaly survives across markets and is strongest when combined with "
                "positive momentum. I buy calm uptrends and refuse lottery tickets."),
        citations=(
            "Ang, Hodrick, Xing & Zhang (2006), The Cross-Section of Volatility and Returns",
            "Blitz & van Vliet (2007), The Volatility Effect",
        ),
        focus={"overfit": 0.5, "regime_fragile": 0.6, "underpowered": 0.6,
               "tail_risk": 0.9, "redundant": 0.5, "lucky_streak": 0.5},
        genomes=(
            Genome(key="lowvol.quality", expert="lowvol", label="Low-vol quality momentum",
                   thesis="Bottom 40% volatility with 6-month momentum and a smooth path.",
                   gates=(Gate("vol_60", "rank<=", 0.40), Gate("ret_6m", ">=", 0.0),
                          Gate("trend_ok", ">=", 1.0)),
                   weights=(("mom_quality", 0.5), ("up_ratio_60", 0.3),
                            ("pct_from_high", 0.2)),
                   **_TRAIL),
            Genome(key="lowvol.calm", expert="lowvol", label="Calm relative strength",
                   thesis="Bottom 30% short-term volatility with top-40% 3-month return.",
                   gates=(Gate("vol_20", "rank<=", 0.30), Gate("ret_3m", "rank>=", 0.60)),
                   weights=(("ret_3m", 0.4), ("vol_60", -0.4), ("up_ratio_60", 0.2)),
                   **_TRAIL),
        ),
    ),
    Expert(
        key="reversal",
        name="Reversal Sniper",
        thesis=("Over days to weeks, recent losers bounce and recent winners cool off. "
                "Inside a long-term uptrend that overshoot is a discount, so I buy the "
                "dip at support instead of chasing the breakout."),
        citations=(
            "Jegadeesh (1990), Evidence of Predictable Behavior of Security Returns",
            "Lehmann (1990), Fads, Martingales, and Market Efficiency",
            "Da, Liu & Schaumburg (2013), A Closer Look at the Short-Term Return Reversal",
        ),
        focus={"overfit": 0.6, "regime_fragile": 0.6, "underpowered": 0.8,
               "tail_risk": 0.9, "redundant": 0.5, "lucky_streak": 0.7},
        genomes=(
            Genome(key="reversal.pullback_ma50", expert="reversal",
                   label="Pullback to the 50-day MA",
                   thesis="Buy a dip that lands within 3% of a rising 50-day MA.",
                   gates=(Gate("trend_ok", ">=", 1.0), Gate("dist_ma50", ">=", -0.03),
                          Gate("dist_ma50", "<=", 0.03), Gate("above_ma200", ">=", 1.0)),
                   weights=(("reversal_5", 0.4), ("mom_quality", 0.4),
                            ("up_ratio_60", 0.2)),
                   trailing=False, target_pct=0.15, max_hold_days=15),
            Genome(key="reversal.dip_in_uptrend", expert="reversal",
                   label="Short-term dip in an uptrend",
                   thesis="Buy the bottom 15% of the 5-day return while the trend holds.",
                   gates=(Gate("trend_ok", ">=", 1.0), Gate("ret_5d", "rank<=", 0.15)),
                   weights=(("mom_quality", 0.4), ("ret_6m", 0.3), ("reversal_5", 0.3)),
                   **_TRAIL),
        ),
    ),
    Expert(
        key="volume",
        name="Volume Scout",
        thesis=("Volume is the footprint of informed demand. Abnormal volume with price "
                "strength predicts continuation, and the high-volume return premium is "
                "strongest exactly where attention is scarce: small caps."),
        citations=(
            "Lee & Swaminathan (2000), Price Momentum and Trading Volume",
            "Gervais, Kaniel & Mingelgrin (2001), The High-Volume Return Premium",
        ),
        focus={"overfit": 0.6, "regime_fragile": 0.5, "underpowered": 0.5,
               "tail_risk": 0.6, "redundant": 0.6, "lucky_streak": 0.9},
        genomes=(
            Genome(key="volume.thrust", expert="volume", label="Volume thrust",
                   thesis="Volume z-score above 1.5 while price is moving up.",
                   gates=(Gate("volume_z", ">=", 1.5), Gate("ret_1m", ">=", 0.0),
                          Gate("trend_ok", ">=", 1.0)),
                   weights=(("volume_z", 0.4), ("ret_3m", 0.3), ("pct_from_high", 0.3)),
                   **_TRAIL),
            Genome(key="volume.surge_rs", expert="volume", label="Surge in relative strength",
                   thesis="2x volume on a top-30% 3-month winner.",
                   gates=(Gate("vol_ratio", ">=", 2.0), Gate("turnover_20d", "rank>=", 0.30),
                          Gate("ret_3m", "rank>=", 0.70)),
                   weights=(("vol_ratio", 0.4), ("ret_3m", 0.3), ("up_ratio_60", 0.3)),
                   **_TRAIL),
        ),
    ),
    Expert(
        key="riskmanaged",
        name="Risk Manager",
        thesis=("Momentum crashes when volatility spikes. Scaling exposure by inverse "
                "volatility, and preferring low-vol winners, cuts the left tail without "
                "giving up the edge. Risk is a factor, not a footnote."),
        citations=(
            "Barroso & Santa-Clara (2015), Momentum has its moments",
            "Daniel & Moskowitz (2016), Momentum crashes",
        ),
        focus={"overfit": 0.6, "regime_fragile": 0.7, "underpowered": 0.5,
               "tail_risk": 0.9, "redundant": 0.5, "lucky_streak": 0.6},
        genomes=(
            Genome(key="riskmanaged.rm_mom", expert="riskmanaged",
                   label="Vol-scaled momentum",
                   thesis="Top 20% momentum but only the calmer half of the market.",
                   gates=(Gate("trend_ok", ">=", 1.0), Gate("ret_3m", "rank>=", 0.80),
                          Gate("vol_60", "rank<=", 0.50)),
                   weights=(("ret_3m", 0.4), ("mom_quality", 0.4), ("vol_60", -0.2)),
                   **_TRAIL),
            Genome(key="riskmanaged.rm_6m", expert="riskmanaged",
                   label="Low-vol 6-month winners",
                   thesis="Top 15% 6-month momentum restricted to the calmest 40%.",
                   gates=(Gate("ret_6m", "rank>=", 0.85), Gate("vol_20", "rank<=", 0.40)),
                   weights=(("mom_quality", 0.6), ("ret_6m", 0.4)),
                   **_TRAIL),
        ),
    ),
    Expert(
        key="regime",
        name="Regime Oracle",
        thesis=("Every edge is conditional. Breadth and the 200-day trend tell me when "
                "momentum pays and when it gets paid back. Standing aside in bear "
                "markets is the cheapest alpha in Indian small caps."),
        citations=(
            "Faber (2007), A Quantitative Approach to Tactical Asset Allocation",
            "Cooper, Gutierrez & Hameed (2004), Market States and Momentum",
        ),
        focus={"overfit": 0.5, "regime_fragile": 0.9, "underpowered": 0.5,
               "tail_risk": 0.7, "redundant": 0.7, "lucky_streak": 0.5},
        genomes=(
            Genome(key="regime.not_bear", expert="regime", label="Momentum, stand aside in bears",
                   thesis="The validated momentum entry, skipped when the market is bearish.",
                   gates=_MOMENTUM_GATES, weights=_MOMENTUM_WEIGHTS,
                   regime_filter="not_bear", **_TRAIL),
            Genome(key="regime.bull_only", expert="regime", label="Momentum, bull only",
                   thesis="The validated momentum entry, only when breadth and trend agree.",
                   gates=_MOMENTUM_GATES, weights=_MOMENTUM_WEIGHTS,
                   regime_filter="bull", **_TRAIL),
        ),
    ),
)
