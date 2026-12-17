# Strategy research: what the literature actually documents

This note seeds the expert theses in `src/sta/swarm/experts.py`.
Every claim below is a paper's documented finding, not a promise about this market.
The swarm's job is to test each thesis on this repo's own data and let the debate reject the ones that do not survive.

Context from this repo's own record (README, `tasks.md`, git history, `data/backtest_*` summaries):

- The validated strategy is momentum (52-week-high proximity, top-15% 3-month RS, 2x volume surge, rising MA structure) exited by a 3xATR(22) chandelier stop.
- Full universe 2020-06 to 2026-10, net of costs: trailing Sharpe 4.90, CAGR 59.5%, max drawdown -13.0% versus Sharpe 2.03, CAGR 31.0%, drawdown -21.6% for the fixed-target baseline.
- Gate experiments (KAMA, RMA) were rejected out of sample: the exit carried the edge, not the MA flavor.
- Caveats recorded there apply to every new result: idealized fills and survivorship-biased history inflate absolute numbers.

## 1. Cross-sectional momentum

**Jegadeesh & Titman (1993), Returns to Buying Winners and Selling Losers.**
Ranking stocks on 3 to 12 month returns and holding winners minus losers for 3 to 12 months earned about 1% per month in US data, well beyond transaction-cost estimates of the time.
The effect is strongest at medium horizons and partially reverse after roughly a year.

**Wiest (2023), Momentum: what do we know 30 years after Jegadeesh and Titman.**
The review confirms momentum across asset classes and countries and documents the main refinements: time-series momentum, residual momentum and risk-managed momentum.
It also documents momentum crashes in market rebounds after crises, which motivates the risk-managed and regime experts.

**Can Small Investors Gain from Momentum Trading in India (Journal of Commerce and Accounting Research).**
With Indian transaction costs and shorting restrictions, the long-only momentum strategy remained profitable for short formation and holding periods.
The paper found that medium and long-horizon momentum was not clearly rewarded in India, which supports the swarm's bias toward 1 to 6 month horizons.

**Raju (2023), The 52-Week High Effect and Momentum Investing: Evidence from India (SSRN).**
Over 2004 to 2023, stocks near their 52-week high delivered higher returns and Sharpe ratios than academic momentum portfolios, even after controlling for size.
It also found weaker long-term reversal for the 52-week high strategy than for momentum.

## 2. 52-week high and breakout

**George & Hwang (2004), The 52-Week High and Momentum Investing.**
The ratio of price to the 52-week high explained a large portion of momentum profits and dominated past individual and industry returns as a predictor.
Returns forecast this way did not reverse in the long run, which supports anchoring-and-adjustment as the mechanism.

**Marshall & Cahan (2010), the 52-week high momentum strategy in international markets.**
The strategy produced profits in 18 of 20 stock markets and was statistically significant in 10, independent of Jegadeesh-Titman momentum.
That is the strongest cross-market evidence for the breakout thesis used here.

## 3. Time-series momentum

**Moskowitz, Ooi & Pedersen (2012), Time Series Momentum.**
Across 58 liquid futures markets, an asset's own 12-month excess return predicted its next month's return in every market studied.
A diversified, volatility-scaled portfolio had a Sharpe near 1.0, roughly 2.5x buy-and-hold equities over 1985 to 2009, and delivered crisis alpha in equity downturns.
Momentum weakened and then reversed beyond a 12-month lookback.

## 4. Residual and risk-managed momentum

**Blitz, Huij & Martens (2011), Residual Momentum.**
Regressing returns on the three-factor model and ranking the residual produced risk-adjusted profits about twice those of total-return momentum.
The interpretation is that firm-specific drift, not factor exposure, is the edge.

**Barroso & Santa-Clara (2015), Momentum has its moments.**
Momentum's volatility varies enormously and its negative skew is concentrated in high-volatility rebounds.
Scaling momentum exposure by realized volatility roughly doubled its Sharpe and slashed its crash risk.

**Daniel & Moskowitz (2016), Momentum crashes.**
Momentum crashes occur in panic states followed by market rebounds, when the short leg of losers snaps back.
The paper proposes dynamic risk management conditioned on market state, which is the TSMOM-plus-regime combination the swarm tests.

## 5. Low volatility

**Ang, Hodrick, Xing & Zhang (2006), The Cross-Section of Volatility and Returns.**
Stocks with high idiosyncratic volatility earned puzzlingly low returns: the low-volatility anomaly.
This is the opposite of what a textbook risk-return trade-off predicts and is robust across the US cross-section.

**Blitz & van Vliet (2007), The Volatility Effect.**
A low-volatility portfolio matched the market's return with about two-thirds of its risk in global equities.
Combining low vol with momentum is the standard way to avoid buying value traps that happen to be calm.

## 6. Short-term reversal

**Jegadeesh (1990) and Lehmann (1990).**
One-month returns reversed strongly in US data, consistent with liquidity provision and overreaction at short horizons.
Reversal is the mirror image of momentum and needs a different exit (fast target, tight time stop), which is why the Reversal Sniper's genome uses the fixed-target exit instead of the chandelier.

**Da, Liu & Schaumburg (2013), A Closer Look at the Short-Term Return Reversal.**
The reversal is concentrated in stocks with high investor attention and is largely absent elsewhere.
This is a caution for micro caps with low attention: the effect may be weaker than in the US sample.

## 7. Volume

**Lee & Swaminathan (2000), Price Momentum and Trading Volume.**
Past winners with high volume continued to outperform, while low-volume winners behaved like losers over longer horizons: volume tells apart continuation from reversal.

**Gervais, Kaniel & Mingelgrin (2001), The High-Volume Return Premium.**
Stocks with unusually high volume earned higher subsequent returns independent of the price move, a premium strongest where attention is scarce.

## 8. Market state and timing

**Cooper, Gutierrez & Hameed (2004), Market States and Momentum.**
Momentum profits were positive after UP markets and negative after DOWN markets, so the market state conditions the edge.

**Faber (2007), A Quantitative Approach to Tactical Asset Allocation.**
A 10-month moving-average filter on each asset class cut drawdowns dramatically at a small cost in return.
Applied to this repo, it is the simplest testable version of the Regime Oracle.

## 9. Documented but not testable in this repo

- **Post-earnings announcement drift** (Ball & Brown 1968; Bernard & Thomas 1989): the repo has no earnings dates or fundamentals, so drift cannot be measured.
- **Value and quality** (Fama & French; Asness, Frazzini & Pedersen QMJ): without book value, profitability or leverage data these factors cannot be built.
- **Overnight versus intraday decomposition**: daily bars here are session aggregates, so the split cannot be recovered.

If fundamental or earnings data is ever added, each of these becomes a new expert with a genome, no engine change.

## 10. How the swarm uses this

Each numbered section maps to an expert:

| Section | Expert | Genomes |
|---|---|---|
| Momentum | Momentum Purist | 3m RS, 6m momentum |
| 52-week high | Breakout Hunter | 52w breakout, Donchian 55 |
| Time-series momentum | Trend Rider | 12-1 TSMOM, 6m TSMOM with MA exit |
| Risk-managed | Risk Manager | vol-scaled momentum, low-vol 6m winners |
| Low volatility | Low-Vol Sentinel | low-vol quality, calm RS |
| Reversal | Reversal Sniper | pullback to MA50, dip in uptrend |
| Volume | Volume Scout | volume thrust, surge in RS |
| Market state | Regime Oracle | momentum not-in-bear, bull only |

The arena backtests every genome on the same engine, costs and rules as the live desk.
The debate then attacks each proposal with the evidence, and the gate learns which expert deserves weight in which regime.
