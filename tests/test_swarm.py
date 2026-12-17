"""Unit and integration tests for the strategy swarm (offline, synthetic)."""

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from sta.core.models import Exchange, ScanCandidate
from sta.swarm.arena import Arena, BookParams
from sta.swarm.contracts import Challenge, Evidence, Gate, Genome, Proposal
from sta.swarm.debate import Debate, _overfit, _rebut
from sta.swarm.experts import build_experts
from sta.swarm.gate import MixtureOfExperts, build_gate
from sta.swarm.genome import GenomeScanner
from sta.swarm.judge import judge
from sta.swarm.orchestrator import _latest_picks, sample_symbols
from sta.swarm.panel import FeaturePanel
from sta.swarm.scoring import component, composite_scores, raw_composite

# ------------------------------------------------------------------ fixtures


def _history(symbol, days=420, drift=0.10, vol=100_000, start=date(2024, 1, 1),
             noise=0.0, seed=0):
    rng = np.random.default_rng(seed)
    steps = drift * np.arange(days) + rng.normal(0, noise, days).cumsum()
    px = 100.0 + steps
    px = np.maximum(px, 1.0)
    vol_arr = np.full(days, vol, dtype=np.int64)
    idx = pd.DatetimeIndex([start + timedelta(days=i) for i in range(days)],
                          name="date")
    return pd.DataFrame({
        "symbol": symbol, "exchange": "BSE", "isin": "INE000000000",
        "open": px, "high": px * 1.02, "low": px * 0.98, "close": px,
        "prev_close": np.roll(px, 1), "volume": vol_arr, "value": px * vol_arr,
        "name": symbol,
    }, index=idx)


def _membership(symbols, start=date(2023, 1, 1), end=date(2026, 12, 31)):
    return pd.DataFrame([{
        "symbol": s, "exchange": "BSE", "isin": "INE000000000",
        "start": pd.Timestamp(start), "end": pd.Timestamp(end),
        "cap_class": "micro",
    } for s in symbols])


def _panel(symbols=("AAA", "BBB", "CCC"), start=date(2024, 6, 1),
           end=date(2025, 6, 1)):
    histories = {
        sym: _history(sym, drift=0.10 + 0.05 * i, seed=i)
        for i, sym in enumerate(symbols)
    }
    return FeaturePanel(histories, _membership(symbols), start, end), histories


def _proposal(expert="a", *, is_sharpe=2.0, oos_sharpe=1.5, nav=None,
              alt=None, alt_evidence=None, regime_sharpe=None):
    return Proposal(
        expert=expert,
        genome=Genome(key=f"{expert}.g", expert=expert, label="g", thesis="t"),
        evidence=Evidence(trades=120, sharpe=1.5, cagr=0.2, max_dd=-0.1,
                          profit_factor=2.5, is_sharpe=is_sharpe,
                          oos_sharpe=oos_sharpe, stability=0.8,
                          regime_sharpe=regime_sharpe or {"bull": 1.0,
                                                          "bear": 0.0,
                                                          "sideways": 0.5},
                          regime_pnl={"bull": 10.0, "bear": -1.0,
                                      "sideways": 3.0},
                          nav=nav),
        thesis="t", base_score=0.5, score=0.5,
        alt=alt, alt_evidence=alt_evidence,
    )


# ---------------------------------------------------------------- genome scan


def test_rank_gate_selects_the_strongest_symbol():
    panel, _ = _panel()
    genome = Genome(
        key="t.g", expert="t", label="g", thesis="t",
        gates=(Gate("ret_3m", "rank>=", 0.9),),
        weights=(("ret_3m", 1.0),))
    day = panel.days[-1]
    cands = GenomeScanner(panel, genome).scan(day)
    assert [c.symbol for c in cands] == ["CCC"]  # the strongest drift


def test_genome_unknown_factor_raises():
    panel, _ = _panel()
    genome = Genome(key="t.g", expert="t", label="g", thesis="t",
                    weights=(("not_a_factor", 1.0),))
    with pytest.raises(KeyError):
        GenomeScanner(panel, genome).scan(panel.days[-1])


def test_regime_filter_blocks_the_wrong_regime():
    panel, _ = _panel()
    day = panel.days[-1]
    assert panel.regime(day) in ("bull", "sideways", "bear")
    always_bear = Genome(key="t.g", expert="t", label="g", thesis="t",
                         weights=(("ret_3m", 1.0),), regime_filter="bear")
    current = panel.regime(day)
    cands = GenomeScanner(panel, always_bear).scan(day)
    assert (cands == []) == (current != "bear")


def test_regime_labels_follow_trend_and_breadth():
    index = pd.date_range("2024-01-01", periods=4, freq="D")
    market = pd.DataFrame({
        "trend": [0.05, -0.10, 0.0, 0.0],
        "breadth": [0.60, 0.50, 0.30, 0.45],
    }, index=index)
    labels = FeaturePanel._label_regimes(market).tolist()
    assert labels == ["bull", "bear", "bear", "sideways"]


# ---------------------------------------------------------------- arena


def test_arena_scores_a_genome_end_to_end():
    panel, histories = _panel()
    days = panel.days
    arena = Arena(panel, histories, days, book=BookParams(max_positions=2),
                  split=0.6)
    genome = Genome(key="t.g", expert="t", label="g", thesis="t",
                    gates=(Gate("ret_3m", "rank>=", 0.5),),
                    weights=(("ret_3m", 1.0),),
                    trailing=False, target_pct=0.02, max_hold_days=10)
    ev = arena.evaluate(genome)
    assert ev.nav is not None and len(ev.nav) == len(days)
    assert ev.trades > 0
    assert np.isfinite(ev.sharpe)
    assert ev.yearly_pnl
    assert set(ev.regime_sharpe) <= {"bull", "bear", "sideways"}
    # the OOS slice is strictly after the split
    oos = ev.nav[ev.nav.index >= pd.Timestamp(arena.split_day)]
    assert len(oos) > 10


# ------------------------------------------------------------------ debate


def test_overfit_rule_fires_on_oos_decay():
    target = _proposal(is_sharpe=2.0, oos_sharpe=0.2)
    finding = _overfit(target, {target.expert: target})
    assert finding is not None
    assert finding.kind == "overfit"
    assert finding.severity > 0.5
    healthy = _proposal(is_sharpe=1.0, oos_sharpe=0.8)
    assert _overfit(healthy, {healthy.expert: healthy}) is None


def test_rebuttal_defends_a_healthy_oos_ratio():
    target = _proposal(is_sharpe=1.0, oos_sharpe=0.8)
    ch = Challenge(challenger="b", target=target.expert, kind="overfit",
                   claim="c", metric="m", value=0.2, severity=0.5)
    reb = _rebut(ch, target, {target.expert: target})
    assert reb.outcome == "defended"
    assert reb.score_delta > 0


def test_rebuttal_revises_to_a_better_alternative():
    alt_genome = Genome(key="a.alt", expert="a", label="alt", thesis="t")
    alt_ev = Evidence(trades=200, sharpe=2.0, cagr=0.3, max_dd=-0.1,
                      profit_factor=3.0, is_sharpe=2.0, oos_sharpe=1.8,
                      stability=0.9)
    target = _proposal(is_sharpe=2.0, oos_sharpe=0.1, alt=alt_genome,
                       alt_evidence=alt_ev)
    ch = Challenge(challenger="b", target=target.expert, kind="overfit",
                   claim="c", metric="m", value=0.1, severity=0.9)
    debate = Debate(build_experts(["momentum"]), {target.expert: target},
                    rounds=1)
    debate._respond(ch, 1)
    assert target.genome.key == "a.alt"
    assert target.revisions == 1
    assert debate.turns[-1].outcome == "revised"


def test_debate_round_is_deterministic():
    proposals = {"a": _proposal("a", is_sharpe=2.0, oos_sharpe=0.1),
                 "b": _proposal("b", is_sharpe=1.0, oos_sharpe=0.9)}
    experts = build_experts(["momentum", "lowvol"])
    first = Debate(experts, {k: _copy(p) for k, p in proposals.items()},
                   rounds=2).run()
    second = Debate(experts, {k: _copy(p) for k, p in proposals.items()},
                    rounds=2).run()
    assert [(t.round_no, t.challenger, t.target, t.kind, t.outcome) for t in first] \
        == [(t.round_no, t.challenger, t.target, t.kind, t.outcome) for t in second]


def _copy(proposal: Proposal) -> Proposal:
    return Proposal(expert=proposal.expert, genome=proposal.genome,
                    evidence=proposal.evidence, thesis=proposal.thesis,
                    base_score=proposal.base_score, score=proposal.score,
                    alt=proposal.alt, alt_evidence=proposal.alt_evidence)


def test_debate_covers_every_target_and_never_repeats_a_question():
    bad = _proposal("bad", is_sharpe=0.5, oos_sharpe=-0.5)
    bad.evidence = Evidence(trades=100, sharpe=0.1, cagr=0.0, max_dd=-0.8,
                            profit_factor=0.9, is_sharpe=0.5, oos_sharpe=-0.5,
                            stability=0.2, best_trade_share=0.2,
                            regime_pnl={"bull": 1.0})
    good = _proposal("good", is_sharpe=1.0, oos_sharpe=1.0)
    good.evidence = Evidence(trades=300, sharpe=2.0, cagr=0.3, max_dd=-0.05,
                             profit_factor=5.0, is_sharpe=1.0, oos_sharpe=1.0,
                             stability=1.0, best_trade_share=0.6,
                             regime_pnl={"bull": 10.0, "bear": 5.0,
                                          "sideways": 5.0})
    turns = Debate(build_experts(), {"bad": _copy(bad), "good": _copy(good)},
                   rounds=3).run()
    assert {turn.target for turn in turns} == {"bad", "good"}
    asked = [(turn.target, turn.kind) for turn in turns]
    assert len(asked) == len(set(asked))


# --------------------------------------------------------------------- gate


def test_gate_weights_normalize_and_favor_the_regime_leader():
    proposals = {
        "a": _proposal("a", regime_sharpe={"bull": 2.5, "bear": 0.1,
                                          "sideways": 0.5}),
        "b": _proposal("b", regime_sharpe={"bull": 0.1, "bear": 1.5,
                                          "sideways": 0.5}),
    }
    gate = build_gate(proposals, temperature=0.5, shrinkage=0.0)
    assert abs(sum(gate.weights["bull"].values()) - 1.0) < 1e-9
    assert gate.weights["bull"]["a"] > gate.weights["bull"]["b"]
    assert gate.weights["bear"]["b"] > gate.weights["bear"]["a"]


def test_gate_blend_dedupes_and_weights():
    gate = MixtureOfExperts(weights={"bull": {"a": 0.8, "b": 0.2}},
                            shrinkage=0.0)
    cand_a = ScanCandidate(symbol="X", exchange=Exchange.BSE, isin="", score=1.0)
    cand_b = ScanCandidate(symbol="X", exchange=Exchange.BSE, isin="", score=0.5)
    other = ScanCandidate(symbol="Y", exchange=Exchange.BSE, isin="", score=0.9)
    blended = gate.blend("bull", {"a": [cand_a], "b": [cand_b, other]}, top_n=5)
    assert [c.symbol for c in blended] == ["X", "Y"]
    assert blended[0].score == pytest.approx(0.8)
    assert blended[1].score == pytest.approx(0.2 * 0.9)


def test_latest_picks_routes_the_newest_session():
    panel, _ = _panel()
    proposal = _proposal("a")
    proposal.genome = Genome(key="a.g", expert="a", label="g", thesis="t",
                             weights=(("ret_3m", 1.0),))
    gate = MixtureOfExperts(
        weights={regime: {"a": 1.0} for regime in ("bull", "sideways", "bear")},
        shrinkage=0.0)
    view = _latest_picks(panel, gate, {"a": proposal})
    assert view["day"] == panel.days[-1].isoformat()
    assert view["regime"] in ("bull", "sideways", "bear")
    assert view["per_expert"]["a"] > 0
    assert view["picks"]
    assert {"symbol", "exchange", "score", "close"} <= set(view["picks"][0])


# -------------------------------------------------------------------- judge


def test_judge_prefers_the_stronger_evidence():
    weak = _proposal("weak", is_sharpe=0.3, oos_sharpe=0.1)
    weak.evidence = Evidence(trades=40, sharpe=0.2, cagr=0.02, max_dd=-0.4,
                             profit_factor=1.1, is_sharpe=0.3, oos_sharpe=0.1,
                             stability=0.4)
    strong = _proposal("strong", is_sharpe=1.8, oos_sharpe=1.5)
    strong.evidence = Evidence(trades=150, sharpe=1.8, cagr=0.30, max_dd=-0.08,
                               profit_factor=3.0, is_sharpe=1.8, oos_sharpe=1.5,
                               stability=0.9)
    verdict = judge({"weak": weak, "strong": strong}, [])
    assert verdict.winner == "strong"
    assert verdict.ranking[0][0] == "strong"
    assert verdict.rationale
    again = judge({"weak": weak, "strong": strong}, [])
    assert verdict.as_dict() == again.as_dict()


# -------------------------------------------------------------- sampling


def test_sample_symbols_is_stratified_and_deterministic():
    membership = pd.DataFrame({
        "symbol": [f"S{i}" for i in range(100)],
        "exchange": "BSE",
        "cap_class": ["micro"] * 70 + ["small"] * 25 + ["mid"] * 5,
    })
    picked = sample_symbols(membership, 30, seed=7)
    assert len(picked) == 30
    assert picked == sample_symbols(membership, 30, seed=7)
    assert set(picked) <= set(membership["symbol"])
    classes = membership.set_index("symbol").loc[picked, "cap_class"]
    assert set(classes) == {"micro", "small", "mid"}


# ------------------------------------------------------------------ scoring


def test_composite_scores_normalize_to_unit_interval():
    good = Evidence(trades=200, sharpe=2.0, cagr=0.4, max_dd=-0.1,
                    profit_factor=4.0, is_sharpe=2.0, oos_sharpe=1.6,
                    stability=1.0, recovery=4.0)
    bad = Evidence(trades=10, sharpe=-0.5, cagr=-0.2, max_dd=-0.6,
                   profit_factor=0.5, is_sharpe=-0.2, oos_sharpe=-0.4,
                   stability=0.0)
    scores = composite_scores({"good": good, "bad": bad})
    assert scores["good"] == pytest.approx(1.0)
    assert scores["bad"] == pytest.approx(0.0)
    assert 0.0 < raw_composite(good) < 1.0


def test_infinite_profit_factor_scores_max_not_zero():
    ev = Evidence(trades=100, profit_factor=float("inf"))
    assert component("profit_factor", ev) == 1.0
