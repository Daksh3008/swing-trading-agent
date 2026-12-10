"""D8: web smoke tests via Starlette's TestClient (no network, no browser)."""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from sta.core.config import DownloadConfig, Settings, UniverseConfig
from sta.live.db import Database
from sta.web.app import create_app
from sta.web.pages import _latest_business_day, inr, num, pct, short_symbol, weekday_label


@pytest.fixture()
def client(tmp_path):
    settings = Settings(root=tmp_path, universe=UniverseConfig(),
                        download=DownloadConfig())
    settings.ensure_dirs()

    # one cached symbol so /data and freshness have something to report
    dates = pd.bdate_range("2024-01-01", periods=30)
    frame = pd.DataFrame({
        "Date": dates, "Open": 100.0, "High": 101.0, "Low": 99.0,
        "Close": 100.0, "Volume": 1000, "Adj_Close": 100.0})
    frame.to_parquet(settings.daily_dir / "AAA.BO.parquet", index=False)
    pd.DataFrame([{"symbol": "AAA.BO", "exchange": "BSE", "mcap_cr": 900.0,
                   "cap_class": "micro"}]).to_parquet(
        settings.universe_dir / "membership.parquet", index=False)

    db = Database(settings.db_path).init()
    signal_id = db.insert_signal({
        "signal_date": "2024-02-09", "symbol": "AAA.BO", "exchange": "BSE",
        "name": "AAA", "score": 0.91, "close": 100.0, "cap_class": "micro",
        "entry_plan": 100.0, "stop_initial": 90.0, "qty": 150, "risk": 1500.0,
        "dist_high": -0.01, "action": "new"})
    db.upsert_days(["2024-02-08", "2024-02-09"])
    fresh_id = db.insert_signal({
        "signal_date": "2024-02-09", "symbol": "BBB.BO", "exchange": "BSE",
        "name": "BBB", "score": 0.88, "close": 50.0, "cap_class": "small",
        "entry_plan": 50.0, "stop_initial": 45.0, "qty": 300, "risk": 1500.0,
        "dist_high": -0.03, "action": "new"})
    trade_id = db.insert_trade({"signal_id": signal_id, "symbol": "AAA.BO",
                                "status": "open", "signal_date": "2024-02-08"})
    db.update_trade(trade_id, entry_date="2024-02-09", entry_price=100.0,
                    shares=150, stop_initial=90.0, stop_live=95.0,
                    target=130.0, high_water=112.0, entry_cost=20.0)
    db.upsert_mark(trade_id, "2024-02-09", 108.0, 95.0, 112.0, 1180.0)
    db.upsert_equity("2024-02-09", 45000.0, 16200.0, 61200.0, 1)
    db.set_state("cash", 45000.0)

    app = create_app(settings, auto_sync=False)
    with TestClient(app) as test_client:
        test_client.signal_id = fresh_id
        yield test_client


def test_pages_render(client):
    for path in ("/", "/tracker", "/performance", "/data", "/settings"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "<html" in response.text
    today = client.get("/").text
    assert "AAA" in today
    assert "Run scan" in today
    assert "Paper NAV" in today


def test_track_button_creates_suggested_trade(client):
    temp = client.post("/signals/99/track")
    assert temp.status_code == 404           # no such signal
    response = client.post(f"/signals/{client.signal_id}/track")
    assert response.status_code == 200
    assert "Queued for next open" in response.text


def test_settings_round_trip(client):
    response = client.post("/settings", data={
        "position_size": "20000", "max_positions": "3",
        "auto_track": "on", "scan_top_n": "6"}, follow_redirects=False)
    assert response.status_code == 303
    page = client.get("/settings").text
    assert "20000" in page
    assert "checked" in page


def test_settings_validation(client):
    response = client.post("/settings", data={
        "position_size": "10", "max_positions": "3",
        "scan_top_n": "6"})
    assert response.status_code == 422


def test_api_and_csv(client):
    jobs = client.get("/api/jobs").json()
    assert jobs["status"] in ("idle", "done", "error")
    health = client.get("/api/health").json()
    assert health["ok"] is True
    csv = client.get("/export/closed.csv")
    assert csv.status_code == 200
    assert "symbol,signal_date" in csv.text


def test_tracker_filters(client):
    assert client.get("/tracker?year=2024&result=win").status_code == 200
    assert client.get("/tracker?reason=stop_trailing").status_code == 200


def test_expected_session_respects_the_close():
    # before 16:00 IST the current session's close is not published yet
    assert _latest_business_day(date(2026, 11, 16),
                                datetime(2026, 11, 16, 10, 0)) == date(2026, 11, 13)
    assert _latest_business_day(date(2026, 11, 16),
                                datetime(2026, 11, 16, 18, 0)) == date(2026, 11, 16)
    # a Sunday always resolves to Friday
    assert _latest_business_day(date(2026, 11, 15),
                                datetime(2026, 11, 15, 18, 0)) == date(2026, 11, 13)


def test_indian_number_and_percent_formatting():
    assert inr(1234567) == "₹12,34,567"
    assert inr(999) == "₹999"
    assert inr(-50000) == "−₹50,000"      # U+2212, not a hyphen
    assert inr(None) == "–"                 # en dash: no em dashes in UI copy
    assert pct(0.1234) == "+12.3%"
    assert pct(-0.05) == "−5.0%"
    assert pct(0.62, 1, False) == "62.0%"
    assert pct(None) == "–"
    assert num(2.3456) == "2.35"
    assert num(None) == "–"
    assert weekday_label("2026-12-07") == "Mon 07 Dec 2026"
    assert short_symbol("BAFNAPH.BO") == "BAFNAPH"


def test_verdict_states_what_to_do_from_real_counts():
    from sta.web.pages import verdict

    full = verdict(0, 10, True, "fresh")
    assert full["headline"] == "Nothing to buy. The book is full."
    assert "10 names are queued" in full["support"]

    assert verdict(0, 0, True, "fresh")["headline"].startswith("Nothing to do")
    assert verdict(2, 5, False, "fresh")["headline"] == "Fill 2 slots. 5 names compete."
    assert verdict(1, 1, True, "fresh")["headline"] == "The rules fill 1 slot. 1 name qualifies."
    assert verdict(2, 0, True, "fresh")["headline"] == "2 slots open. Nothing qualifies."
    assert verdict(3, 3, True, "missing")["headline"] == "Sync the cache first."


def test_slot_strip_reports_filled_and_free_cells(client):
    from sta.web.pages import slot_strip

    db = client.app.state.db
    strip = slot_strip(db, 5)
    assert strip["max"] == 5
    assert len(strip["cells"]) == 5
    assert strip["cells"][0]["filled"] is True
    assert strip["cells"][0]["symbol"] == "AAA"
    assert strip["cells"][-1]["filled"] is False


def test_ratchet_geometry_handles_the_null_entry_close(client):
    from sta.web.pages import ratchet_view

    db = client.app.state.db
    trade = db.open_trades()[0]
    marks = db.marks_for(trade["id"])
    view = ratchet_view(trade, marks)

    assert view["empty"] is False
    assert view["stop_path"].startswith("M0,")
    assert view["ticks"] == []          # one mark, so the stop never moved
    assert "Entered this session" in view["caption"][0]
    assert "Stop" in view["described"]

    assert ratchet_view(trade, [])["empty"] is True


def test_coverage_meter_is_countable():
    from sta.web.pages import coverage_meter

    meter = coverage_meter({"pct": 89, "at_session": 3694, "total": 4133})
    assert meter["total"] == 20
    assert meter["lit"] == 18
    assert sum(1 for cell in meter["cells"] if cell["lit"]) == 18
    assert coverage_meter({})["lit"] == 0


def test_settings_error_rerenders_the_form(client):
    response = client.post("/settings", data={
        "position_size": "10", "max_positions": "3", "scan_top_n": "6"})
    assert response.status_code == 422
    assert "Position size must be between" in response.text
    assert 'value="10' in response.text          # the submitted value is not lost



# ------------------------------------------------- source lag and marks (E4/E6)

def test_source_lag_is_explained_instead_of_stale(client):
    from sta.core.market_calendar import latest_closed_session, session_cutoff

    db = client.app.state.db
    db.set_json("sync.coverage", {"day": "2024-02-09", "at_session": 1,
                                  "total": 1, "pct": 100})
    # deterministic: the attempt finished after the publish window for the
    # expected session, whatever the wall clock says right now
    published = session_cutoff(latest_closed_session()).replace(hour=20)
    log_id = db.start_sync_log()
    db.finish_sync_log(log_id, finished_at=published.isoformat(timespec="seconds"),
                       symbols=100, failed=0, status="ok")

    page = client.get("/").text

    assert "freshness--source_lag" in page
    assert "upstream gap" in page
    assert "Data is <strong>" not in page          # it is not called stale


def test_latest_session_uses_coverage_not_the_newest_bar(client):
    from sta.live.signals import latest_session

    db = client.app.state.db
    db.upsert_days(["2024-02-12"])                 # one symbol printed earlier
    db.set_json("sync.coverage", {"day": "2024-02-09", "at_session": 1,
                                  "total": 1, "pct": 100})

    assert latest_session(client.app.state.settings, db) == date(2024, 2, 9)


def test_stale_without_a_post_close_attempt(client):
    db = client.app.state.db
    db.set_json("sync.coverage", {"day": "2024-02-09", "at_session": 1,
                                  "total": 1, "pct": 100})

    page = client.get("/").text

    assert "freshness--stale" in page
    assert "freshness--source_lag" not in page


def test_tracker_flags_a_mark_that_lags_the_session(client):
    db = client.app.state.db
    db.set_json("sync.coverage", {"day": "2024-02-12", "at_session": 1,
                                  "total": 1, "pct": 100})

    page = client.get("/tracker").text

    assert "last close" in page
    assert "no bar for the newest session" in page
