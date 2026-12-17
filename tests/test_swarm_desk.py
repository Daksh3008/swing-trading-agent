"""Breakout desk tests: shared market mirror, genome scan, paper fills, UI."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from sta.core.config import (
    DownloadConfig,
    LiveConfig,
    ScheduleConfig,
    Settings,
    UniverseConfig,
)
from sta.live.db import Database
from sta.live.ops import backup_db
from sta.swarm.desk import (
    DEFAULT_GENOME,
    GENOME_STATE,
    active_genome,
    desk_db,
    mirror_market_state,
    run_swarm_scan,
    run_swarm_track,
)

DAYS = 400


def _settings(tmp_path) -> Settings:
    return Settings(
        root=tmp_path,
        universe=UniverseConfig(),
        download=DownloadConfig(),
        live=LiveConfig(auto_track=True),
        schedule=ScheduleConfig(),
    )


def _history(days: int = DAYS, start_price: float = 100.0,
             drift: float = 0.15) -> pd.DataFrame:
    dates = pd.date_range("2024-01-01", periods=days, freq="D")
    close = start_price + drift * np.arange(days)
    return pd.DataFrame({
        "Date": dates, "Open": close, "High": close * 1.02,
        "Low": close * 0.98, "Close": close, "Volume": 100_000,
        "Adj_Close": close,
    })


def _seed_market(settings: Settings, symbols: list[str], day: date) -> Database:
    """A parquet cache, a membership file and the shared market database."""
    daily = settings.daily_dir
    daily.mkdir(parents=True, exist_ok=True)
    for i, symbol in enumerate(symbols):
        _history(drift=0.10 + 0.05 * i).to_parquet(daily / f"{symbol}.parquet",
                                                 index=False)
    settings.universe_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({
        "symbol": symbols, "exchange": "BSE", "mcap_cr": 100.0,
        "cap_class": "micro",
    }).to_parquet(settings.universe_dir / "membership.parquet", index=False)

    market = Database(settings.db_path).init()
    for symbol in symbols:
        market.set_sync_state(symbol, day)
    market.set_json("sync.coverage", {"day": day.isoformat(), "pct": 100,
                                      "total": len(symbols),
                                      "at_session": len(symbols)})
    market.set_state("sync.last_day", day.isoformat())
    return market


def _sessions(settings: Settings) -> tuple[date, date]:
    frame = pd.read_parquet(settings.daily_dir / "AAA.BO.parquet")
    dates = pd.to_datetime(frame["Date"]).dt.date.tolist()
    return dates[-2], dates[-1]


# --------------------------------------------------------------- market layer


def test_mirror_market_state_copies_sync_and_calendar(tmp_path):
    settings = _settings(tmp_path)
    symbols = ["AAA.BO", "BBB.BO"]
    market = _seed_market(settings, symbols, date(2025, 1, 10))
    market.upsert_days([date(2025, 1, 9), date(2025, 1, 10)])

    desk = desk_db(settings)
    copied = mirror_market_state(settings, desk)

    assert copied == 2
    assert desk.trusted_day() == "2025-01-10"
    assert len(desk.trading_days()) == 2
    # the paper book is never copied
    assert desk.open_trades() == []
    assert desk.get_state("cash") is None


def test_active_genome_defaults_and_can_be_pinned(tmp_path):
    desk = desk_db(_settings(tmp_path))
    assert active_genome(desk).key == DEFAULT_GENOME
    desk.set_state(GENOME_STATE, "momentum.mom_rs")
    assert active_genome(desk).key == "momentum.mom_rs"
    desk.set_state(GENOME_STATE, "not.a.genome")
    assert active_genome(desk).key == DEFAULT_GENOME


# ------------------------------------------------------------------ scan/track


def test_scan_then_next_open_fill(tmp_path):
    settings = _settings(tmp_path)
    symbols = [f"{name}.BO" for name in ("AAA", "BBB", "CCC", "DDD", "EEE")]
    _seed_market(settings, symbols, date(2025, 1, 1))
    scan_day, next_day = _sessions(settings)
    # the scan runs after scan_day's close
    market = Database(settings.db_path).init()
    for symbol in symbols:
        market.set_sync_state(symbol, scan_day)
    market.set_json("sync.coverage", {"day": scan_day.isoformat(), "pct": 100,
                                      "total": len(symbols),
                                      "at_session": len(symbols)})

    desk = desk_db(settings)
    outcome = run_swarm_scan(settings, desk, commit=True)

    assert outcome.day == scan_day
    assert outcome.stored > 0
    assert desk.latest_signal_day() == scan_day.isoformat()
    assert desk.get_state("swarm.regime") in ("bull", "sideways", "bear")

    # next session prints: the queued plans fill at its open
    for symbol in symbols:
        market.set_sync_state(symbol, next_day)
    market.upsert_days([scan_day, next_day])
    market.set_json("sync.coverage", {"day": next_day.isoformat(), "pct": 100,
                                      "total": len(symbols),
                                      "at_session": len(symbols)})
    days = run_swarm_track(settings, desk, catch_up=True)

    assert days
    assert desk.open_trades()
    assert desk.equity_series()


def test_scan_preview_does_not_commit(tmp_path):
    settings = _settings(tmp_path)
    symbols = ["AAA.BO", "BBB.BO", "CCC.BO"]
    _seed_market(settings, symbols, date(2025, 1, 1))
    scan_day, _ = _sessions(settings)
    market = Database(settings.db_path).init()
    for symbol in symbols:
        market.set_sync_state(symbol, scan_day)
    market.set_json("sync.coverage", {"day": scan_day.isoformat(), "pct": 100,
                                      "total": len(symbols),
                                      "at_session": len(symbols)})
    desk = desk_db(settings)
    outcome = run_swarm_scan(settings, desk, commit=False)
    assert outcome.candidates
    assert desk.latest_signal_day() is None


# --------------------------------------------------------------------- backup


def test_backup_keeps_the_two_books_apart(tmp_path):
    settings = _settings(tmp_path)
    _seed_market(settings, ["AAA.BO"], date(2025, 1, 10))
    desk_path = settings.data_dir / "swarm_desk.db"
    desk_db(settings)

    main_backup = backup_db(settings)
    desk_backup = backup_db(settings, source=desk_path, prefix="swarm")

    assert main_backup.name.startswith("app_")
    assert desk_backup.name.startswith("swarm_")


# ------------------------------------------------------------------------- UI


@pytest.fixture()
def client(tmp_path):
    from fastapi.testclient import TestClient

    from sta.swarm.desk_web import create_app

    settings = _settings(tmp_path)
    _seed_market(settings, ["AAA.BO", "BBB.BO"], date(2025, 1, 10))
    return TestClient(create_app(settings))


@pytest.mark.parametrize("path", ["/", "/tracker", "/performance", "/strategy"])
def test_web_pages_render(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert "Breakout desk" in response.text


def test_web_health_reports_the_pinned_genome(client):
    payload = client.get("/api/health").json()
    assert payload["ok"] is True
    assert payload["genome"] == DEFAULT_GENOME
