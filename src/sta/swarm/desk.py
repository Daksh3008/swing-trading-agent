"""Breakout desk: the swarm winner as a second, independent paper book.

The desk shares the market data layer with the original paper desk (same
parquet cache, same sync state) but keeps its own SQLite book, its own
tracker cursor and its own cash ledger. The two strategies can therefore
run side by side without one contaminating the other's results.

Daily workflow, identical in shape to the original desk:

1. after the close, sync the shared cache (the existing task does this)
2. ``swarm-scan``: rank the session with the pinned genome, store plans
3. ``swarm-track``: fill next-day opens, ratchet stops, mark the book

The genome is pinned in ``app_state`` (``swarm.genome``) and shown in the UI,
so the desk cannot silently drift to a different strategy.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import date as Date
from datetime import timedelta
from pathlib import Path

from ..core.config import Settings
from ..live.db import Database
from ..live.settings import LiveSettings, load_live_settings
from ..live.signals import ScanOutcome, latest_session, run_scan
from ..live.tracker import DayOutcome, Tracker
from .contracts import Genome
from .experts import build_experts
from .genome import GenomeScanner
from .panel import WARMUP_DAYS, FeaturePanel

log = logging.getLogger(__name__)

DESK_DB_NAME = "swarm_desk.db"
GENOME_STATE = "swarm.genome"
REGIME_STATE = "swarm.regime"
MARKET_STATE = "swarm.market"
DEFAULT_GENOME = "breakout.donchian"


# ------------------------------------------------------------------- wiring


def desk_db(settings: Settings) -> Database:
    """The breakout desk's own book, initialized on first use."""
    return Database(settings.data_dir / DESK_DB_NAME).init()


def all_genomes() -> dict[str, Genome]:
    return {genome.key: genome for expert in build_experts()
            for genome in expert.genomes}


def active_genome(db: Database) -> Genome:
    genomes = all_genomes()
    key = db.get_state(GENOME_STATE, DEFAULT_GENOME) or DEFAULT_GENOME
    return genomes.get(key, genomes[DEFAULT_GENOME])


def mirror_market_state(settings: Settings, desk: Database) -> int:
    """Copy the shared market layer (sync state, calendar, coverage) into the desk.

    The desk never syncs prices itself: the original desk and the scheduled
    task own that. Copying the state keeps ``trusted_day``, freshness and the
    flagged-symbol guard working exactly as they do on the main desk.
    """
    market_path = Path(settings.db_path)
    if not market_path.exists():
        return 0
    with desk.connect() as conn:
        conn.execute("ATTACH DATABASE ? AS market", (str(market_path),))
        try:
            rows = conn.execute(
                "INSERT OR REPLACE INTO sync_state SELECT * FROM market.sync_state"
            ).rowcount
            conn.execute("INSERT OR IGNORE INTO days SELECT * FROM market.days")
            conn.execute(
                """INSERT OR REPLACE INTO app_state
                   SELECT * FROM market.app_state
                   WHERE key IN ('sync.coverage', 'sync.last_day')""")
            conn.execute(
                """INSERT OR REPLACE INTO sync_log
                   SELECT * FROM market.sync_log ORDER BY id DESC LIMIT 50""")
            conn.commit()  # DETACH refuses to run inside an open transaction
        finally:
            conn.execute("DETACH DATABASE market")
    return rows


# --------------------------------------------------------------------- scan


def run_swarm_scan(settings: Settings, db: Database,
                   live: LiveSettings | None = None,
                   day: Date | str | None = None, top_n: int | None = None,
                   commit: bool = True) -> ScanOutcome:
    """Rank one session with the pinned genome and store the trade plans."""
    live = live or load_live_settings(settings, db)
    mirror_market_state(settings, db)
    day = _as_day(day) or latest_session(settings, db)
    if day is None:
        return ScanOutcome(day=None, missing_data=True)
    genome = active_genome(db)
    captured: dict[str, FeaturePanel] = {}

    def factory(histories, spans, top: int) -> GenomeScanner:
        panel = FeaturePanel(histories, spans, day - timedelta(days=WARMUP_DAYS), day)
        captured["panel"] = panel
        return GenomeScanner(panel, replace(genome, top_n=top), live=True)

    outcome = run_scan(settings, db, live, day=day, top_n=top_n, commit=commit,
                       scanner_factory=factory)
    db.set_state(GENOME_STATE, genome.key)
    if "panel" in captured:
        panel = captured["panel"]
        db.set_state(REGIME_STATE, panel.regime_before(day))
        db.set_state(MARKET_STATE, json.dumps(panel.market_stats(day)))
    log.info("breakout scan %s: %d candidates with %s", day,
             len(outcome.candidates), genome.key)
    return outcome


# -------------------------------------------------------------------- track


def run_swarm_track(settings: Settings, db: Database,
                    day: Date | str | None = None,
                    catch_up: bool = False) -> DayOutcome | list[DayOutcome]:
    """Advance the breakout paper book through every supported session."""
    mirror_market_state(settings, db)
    tracker = Tracker(settings, db)
    if catch_up:
        return tracker.catch_up(day)
    day = _as_day(day) or db.get_state("sync.last_day") or db.last_day()
    if day is None:
        raise ValueError("no trading day known - run `python -m sta sync` first")
    return tracker.update_day(day)


def run_swarm_daily(settings: Settings, db: Database) -> dict:
    """After-hours sequence for the scheduler: scan, then replay the book."""
    scan = run_swarm_scan(settings, db, commit=True)
    days = run_swarm_track(settings, db, catch_up=True)
    assert isinstance(days, list)
    return {"scan": scan.as_dict(), "tracked": len(days),
            "last": days[-1].as_dict() if days else None}


def _as_day(value: Date | str | None) -> Date | None:
    if value is None:
        return None
    if isinstance(value, str):
        return Date.fromisoformat(value[:10])
    return value
