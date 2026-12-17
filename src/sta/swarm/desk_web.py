"""FastAPI app for the breakout desk: a second UI on its own port.

Same offline, single-user assumptions as the original app (127.0.0.1, no
auth, server-rendered Jinja + HTMX), but its own visual identity, its own
SQLite book and its own strategy. The shared market data layer stays owned
by the original desk; this app mirrors its state and can trigger a sync
through it.
"""

from __future__ import annotations

import json
import logging
from datetime import date as Date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..core.config import Settings, load_settings
from ..data.sync import DataSync
from ..live.db import Database
from ..live.ops import check_sync_health, setup_file_logging
from ..web.jobs import JobManager
from ..web.pages import (
    closed_csv,
    day_label,
    inr,
    num,
    pct,
    performance_view,
    reason_label,
    short_day,
    short_symbol,
    signal_view,
    today_view,
    tracker_view,
    weekday_label,
)
from .desk import (
    MARKET_STATE,
    REGIME_STATE,
    active_genome,
    desk_db,
    mirror_market_state,
    run_swarm_scan,
    run_swarm_track,
)
from .desk_views import strategy_view

log = logging.getLogger(__name__)

HERE = Path(__file__).parent
TEMPLATES = HERE / "templates"
DESK_STATIC = HERE / "static"
SHARED_STATIC = HERE.parent / "web" / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    settings.ensure_dirs()
    db = desk_db(settings)
    jobs = JobManager()

    app = FastAPI(title="Breakout desk", docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.db = db
    app.state.jobs = jobs

    app.mount("/static", StaticFiles(directory=str(SHARED_STATIC)), name="shared")
    app.mount("/desk", StaticFiles(directory=str(DESK_STATIC)), name="desk")

    templates = Jinja2Templates(directory=str(TEMPLATES))
    templates.env.filters.update(
        money=inr, pct=pct, num=num, day=day_label, short_day=short_day,
        weekday=weekday_label, sym=short_symbol, reason=reason_label)
    templates.env.globals["today"] = lambda: Date.today().isoformat()
    templates.env.globals["asset_version"] = lambda name: int(
        (DESK_STATIC / name).stat().st_mtime) if (DESK_STATIC / name).exists() else 0

    def render(request: Request, name: str, context: dict, status: int = 200):
        return templates.TemplateResponse(request, name, context,
                                          status_code=status)

    def job_banner(request: Request, started: bool):
        return render(request, "partials/job.html",
                      {"job": jobs.snapshot(), "rejected": not started})

    # ------------------------------------------------------------------ pages

    @app.get("/", response_class=HTMLResponse)
    def today(request: Request):
        context = today_view(settings, db, jobs.snapshot())
        context["regime"] = db.get_state(REGIME_STATE) or "unknown"
        context["genome"] = active_genome(db)
        try:
            context["market"] = json.loads(db.get_state(MARKET_STATE) or "{}")
        except json.JSONDecodeError:
            context["market"] = {}
        return render(request, "today.html", context)

    @app.get("/tracker", response_class=HTMLResponse)
    def tracker_page(request: Request, year: str | None = None,
                     reason: str | None = None, result: str | None = None):
        return render(request, "tracker.html",
                      tracker_view(settings, db, year=year, reason=reason,
                                   result=result, job=jobs.snapshot()))

    @app.get("/performance", response_class=HTMLResponse)
    def performance(request: Request):
        return render(request, "performance.html",
                      performance_view(settings, db))

    @app.get("/strategy", response_class=HTMLResponse)
    def strategy(request: Request):
        return render(request, "strategy.html", strategy_view(settings, db))

    # ------------------------------------------------------------ interactions

    @app.post("/signals/{signal_id}/track", response_class=HTMLResponse)
    def track_signal(request: Request, signal_id: int):
        row = db.signal(signal_id)
        if row is None:
            raise HTTPException(404, "signal not found")
        if db.trade_for_signal(signal_id) is None:
            db.set_signal_action(signal_id, "track")
            db.insert_trade({"signal_id": signal_id, "symbol": row["symbol"],
                             "exchange": row["exchange"], "status": "suggested",
                             "signal_date": row["signal_date"]})
        return render(request, "partials/signal_row.html",
                      {"row": signal_view(db, row)})

    @app.post("/signals/{signal_id}/skip", response_class=HTMLResponse)
    def skip_signal(request: Request, signal_id: int):
        row = db.signal(signal_id)
        if row is None:
            raise HTTPException(404, "signal not found")
        db.set_signal_action(signal_id, "skip")
        trade = db.trade_for_signal(signal_id)
        if trade and trade["status"] == "suggested":
            db.update_trade(trade["id"], status="cancelled")
        return render(request, "partials/signal_row.html",
                      {"row": signal_view(db, row)})

    # ------------------------------------------------------------------- jobs

    @app.post("/runs/scan", response_class=HTMLResponse)
    def start_scan(request: Request):
        started = jobs.start(
            "scan", "Ranking the session with the breakout genome",
            lambda: run_swarm_scan(settings, db, commit=True).as_dict())
        return job_banner(request, started)

    @app.post("/runs/track", response_class=HTMLResponse)
    def start_track(request: Request):
        started = jobs.start("track", "Replaying missed sessions", lambda: _track(settings, db))
        return job_banner(request, started)

    @app.post("/runs/sync", response_class=HTMLResponse)
    def start_sync(request: Request):
        started = jobs.start("sync", "Refreshing price history",
                             lambda: _sync(settings, db, jobs.report))
        return job_banner(request, started)

    @app.get("/partials/job", response_class=HTMLResponse)
    def job_partial(request: Request, poll: int = 0):
        snapshot = jobs.snapshot()
        response = render(request, "partials/job.html", {"job": snapshot})
        if poll and snapshot["status"] in ("done", "error"):
            response.headers["HX-Refresh"] = "true"
        return response

    @app.get("/api/jobs")
    def api_jobs():
        return JSONResponse(jobs.snapshot())

    @app.get("/api/health")
    def api_health():
        return JSONResponse({"ok": True, "db": db.path,
                             "genome": active_genome(db).key})

    # ----------------------------------------------------------------- export

    @app.get("/export/closed.csv")
    def export_closed():
        content = closed_csv(db.closed_trades())
        return Response(content, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition":
                                 'attachment; filename="breakout-closed-trades.csv"'})

    return app


# ---------------------------------------------------------------------- jobs


def _track(settings: Settings, db: Database) -> dict:
    days = run_swarm_track(settings, db, catch_up=True)
    assert isinstance(days, list)
    return {"days": len(days), "last": days[-1].as_dict() if days else None}


def _sync(settings: Settings, db: Database, progress=None) -> dict:
    """Sync the shared cache through the main book, then mirror and replay."""
    market = Database(settings.db_path).init()
    result = DataSync(settings, market, progress=progress).run()
    check_sync_health(settings, result)
    mirror_market_state(settings, db)
    tracked = _track(settings, db)
    return {"sync": result.as_dict(), "tracker": tracked}


# --------------------------------------------------------------------- serve


def serve(settings: Settings | None = None, host: str = "127.0.0.1",
          port: int = 8001) -> None:
    import socket

    import uvicorn

    settings = settings or load_settings()
    setup_file_logging(settings)
    logging.getLogger("sta").setLevel(logging.INFO)

    with socket.socket() as probe:
        probe.settimeout(0.5)
        if probe.connect_ex((host, port)) == 0:
            logging.getLogger("sta").error(
                "port %d on %s is already in use", port, host)
            raise SystemExit(
                f"port {port} on {host} is already in use. Open http://{host}:{port}")

    logging.getLogger("sta").info("breakout desk on http://%s:%d", host, port)
    uvicorn.run(create_app(settings), host=host, port=port, log_level="info")
