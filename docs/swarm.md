# The strategy swarm

A multi-agent layer that proposes, tests, cross-examines and ranks swing-trading strategies on this repo's own data.
It is deterministic, offline and free of LLM calls: every agent is an evidence-driven process you can test and audit.
The goal is not a chatbot that talks about trading, it is a search-and-verification loop that cannot fool itself with prose.

## The problem it solves

The existing momentum strategy is profitable, so the interesting question is not "does momentum work" but "which variation survives when an adversary attacks it".
A single backtest answers that badly: it reports one number, hides its regime dependence and never gets challenged.
The swarm makes every claim falsifiable: an expert proposes a genome, the arena measures it, the other experts attack the measurements, and only what survives is allowed to route capital.

## The cast

```
FeaturePanel -> Arena -> Proposals -> Debate -> MixtureOfExperts -> Judge -> report.md
```

### Experts (`src/sta/swarm/experts.py`)

Eight agents, each with a thesis from the literature, one or two strategy genomes and a `focus` map that says which flaws it cares about.

| Expert | Thesis | Genomes |
|---|---|---|
| Momentum Purist | Relative strength persists for months | 3m RS, 6m momentum |
| Breakout Hunter | New highs are informative, not expensive | 52w breakout, Donchian 55 |
| Trend Rider | An asset's own trend persists; filter with the 200-day | 12-1 TSMOM, 6m TSMOM + MA exit |
| Low-Vol Sentinel | The market underpays high-volatility stocks | low-vol quality, calm RS |
| Reversal Sniper | Short-horizon overshoots mean-revert inside uptrends | pullback to MA50, dip in uptrend |
| Volume Scout | Volume reveals informed demand | volume thrust, surge in RS |
| Risk Manager | Momentum crashes when volatility spikes | vol-scaled momentum, low-vol 6m winners |
| Regime Oracle | Every edge is conditional on market state | momentum not-in-bear, bull only |

Adding an expert is data, not code: append an `Expert` with a thesis, a focus map and one or more `Genome` objects.

### Genome

A `Genome` is a complete strategy recipe: entry gates (raw-value or cross-sectional rank), score weights over factor ranks, top-N, and exit rules (`trailing`, `trailing_atr_mult`, `atr_window`, `target_pct`, `max_hold_days`, `ma_exit_window`, `regime_filter`).
`GenomeScanner` turns any genome into a standard `Scanner`, so the swarm reuses the exact engine, cost model and exit rules as the live desk.

### Arena (`src/sta/swarm/arena.py`)

Backtests every genome once through `BacktestEngine` and slices the single run into:

- in-sample and out-of-sample Sharpe at the walk-forward boundary (default 70/30),
- CAGR, max drawdown, win rate, profit factor, expectancy,
- per-year P&L and a stability score (share of positive years),
- per-regime Sharpe and return attribution using the market regime of each session,
- best-trade concentration (is the edge one outlier?).

No parameter is re-fitted on the OOS slice: it is a metric of a frozen strategy.
The panel is built once and reused by all genomes, which is what keeps a 16-genome arena affordable.

### Debate (`src/sta/swarm/debate.py`)

Round-based, simultaneous and evidence-only.
In each round every expert examines the same snapshot and raises its strongest objections against peers, weighted by its own `focus`, then all responses are applied.

The challenge rules are measurements, not opinions:

| Kind | Fires when | What the target must answer |
|---|---|---|
| overfit | OOS Sharpe keeps less than 60% of IS | why the edge is not sample-fitted |
| regime_fragile | one regime carries more than 55% of return | why it is not a one-regime bet |
| underpowered | fewer than 80 closed trades | why the estimate is not noise |
| tail_risk | drawdown much worse than the cohort median | why the return pays for the risk |
| redundant | daily NAV correlates above 0.85 with a peer | what distinct edge it adds |
| lucky_streak | the best trade is more than 25% of gross profit | why the edge is broad |

Responses are `defended` (the evidence holds, small score gain), `conceded` (score loss proportional to severity) or `revised` (the expert rotates to its alternative genome, which is then re-judged on its own evidence).
The moderator caps pile-ons per target and repeats per challenge kind, so the debate spreads across axes.

### Mixture-of-experts gate (`src/sta/swarm/gate.py`)

Each expert's per-regime Sharpe becomes a softmax weight per regime, shrunk 25% toward equal weight so one lucky regime cannot zero everyone else.
In research the table is written into the report; in live use `MixtureOfExperts.blend` routes today's candidate lists by the regime of the last completed session (no look-ahead).

### Judge (`src/sta/swarm/judge.py`)

Finalists duel pairwise across OOS Sharpe, Sharpe, CAGR, drawdown, profit factor, stability and trade count.
Duels break near-ties only (a composite lead above 0.10 cannot be overturned), and the rationale states the thesis, the evidence and the return pattern, so "why will it be profitable" is answered with both mechanism and data.

## The breakout desk UI

The winner of the last swarm run drives a second paper-trading desk at
`http://127.0.0.1:8001` (`python -m sta swarm-web`).

- It shares the market data layer with the original desk: the same parquet cache, the same sync state (mirrored into its own book), the same trading calendar.
- It keeps a separate SQLite book at `data/swarm_desk.db`: its own signals, trades, marks, equity and cash ledger, so the two strategies never contaminate each other's results.
- The strategy is pinned in `app_state` (`swarm.genome`, default `breakout.donchian`) and displayed in the UI, so the desk cannot silently drift.
- Pages: Today (after-hours plans with Track/Skip), Tracker (open positions and closed trades), Performance (equity, yearly P&L, exit mix), Strategy (the pinned genome, arena evidence, regime routing and the last verdict).
- `python -m sta swarm-scan --commit` ranks the latest session and stores plans; `python -m sta swarm-track --catch-up` fills the next open, ratchets stops and marks the book.
- `scripts\run_daily.ps1` and `scripts\run_catchup.ps1` now run both desks after the shared sync, and `scripts\install_startup.ps1` installs a logon launcher for both web apps (ports 8000 and 8001).

## Running it

```powershell
# full swarm on a 1,200-symbol stratified sample, 2015 to today, two debate rounds
python -m sta swarm --start 2015-01-01 --limit 1200 --rounds 2

# fast smoke run
python -m sta swarm --start 2020-01-01 --limit 150 --rounds 1

# one expert family only
python -m sta swarm --start 2015-01-01 --experts breakout,trend --rounds 2
```

Useful flags: `--limit 0` for the full universe, `--split` for the walk-forward boundary, `--seed` for the deterministic sample, `--out` for the output directory.
`--latest` additionally routes the newest session's candidates through the gate and writes the blended trade list into the report.

Every run writes to `data/swarm/<timestamp>/`:

- `report.md`: experts, arena scorecard, debate, routing table, latest picks, verdict, caveats.
- `debate.md`: the transcript alone.
- `proposals.json`, `evidence.json`, `gate.json`, `verdict.json`, `ranking.csv`: machine-readable stage outputs.

## Honest limits

- Fills are idealized and history is survivorship-biased, exactly as documented for the existing backtests; relative ordering is the usable signal, not absolute Sharpe.
- The OOS slice is used in the final ranking, so it is a robustness check rather than a pristine holdout.
- Regime labels come from the sampled universe's equal-weight index, not from Nifty.
- The agents are deterministic reasoners over evidence, not language models; they cannot invent a new hypothesis outside the genomes they were given.
- With only daily bars and no fundamentals, PEAD, value and quality theses are documented in `docs/strategy_research.md` but cannot be tested yet.
