"""View models unique to the breakout desk UI.

The Today, Tracker and Performance pages reuse the original view builders
(they are strategy-agnostic over the database), so this module only adds
the strategy dossier: which genome is pinned, how it scored in the arena,
and how the mixture-of-experts gate routes between the experts.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..core.config import Settings
from ..live.db import Database
from ..web.pages import freshness
from .desk import MARKET_STATE, REGIME_STATE, active_genome
from .experts import build_experts

REGIME_ORDER = ("bull", "sideways", "bear")


def latest_swarm_run(settings: Settings) -> Path | None:
    """Most recent swarm report directory (the one with a verdict)."""
    root = settings.data_dir / "swarm"
    if not root.exists():
        return None
    runs = [path.parent for path in root.glob("*/verdict.json")]
    return max(runs, key=lambda path: path.stat().st_mtime) if runs else None


def strategy_view(settings: Settings, db: Database) -> dict:
    genome = active_genome(db)
    expert = next(e for e in build_experts() if e.key == genome.expert)
    run = latest_swarm_run(settings)
    evidence = _read(run / "evidence.json") if run else None
    verdict = _read(run / "verdict.json") if run else None
    gate = _read(run / "gate.json") if run else None

    routing = []
    weights = (gate or {}).get("weights", {})
    for regime in REGIME_ORDER:
        row = weights.get(regime, {})
        routing.append({
            "regime": regime,
            "experts": sorted(
                ({"expert": key, "weight": value} for key, value in row.items()),
                key=lambda item: -item["weight"]),
        })

    market = _read_state(db.get_state(MARKET_STATE))
    return {
        "page": "strategy",
        "freshness": freshness(settings, db),
        "genome": genome,
        "expert": expert,
        "regime": db.get_state(REGIME_STATE) or "unknown",
        "market": market,
        "evidence": (evidence or {}).get(genome.key, {}),
        "verdict": verdict,
        "routing": routing,
        "run": str(run) if run else None,
        "run_name": run.name if run else None,
    }


def _read(path: Path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def _read_state(raw: str | None) -> dict:
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {}
