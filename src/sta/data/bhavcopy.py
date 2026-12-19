"""Official BSE/NSE bhavcopy: a second, authoritative price source.

Yahoo's ``.BO`` feed can lag a session for most of the universe, which freezes
the scan and the tracker even though the exchange has published the day. The
bhavcopy files are the exchange's own end-of-day record, so they are the right
source to repair exactly that hole.

Guards, borrowed from the NSE cross-list repair:

1. only a single-session hole is filled (the stored last bar must be the
   session immediately before the missing day);
2. the row must exist in the official file for that exchange;
3. the official previous close must agree with the stored last close (a
   corporate action or a wrong scrip match shows up as a mismatch);
4. OHLC sanity and the same one-day move limit the sync uses;
5. the write is atomic and stored bars are never rewritten.

Both exchanges publish the UDiFF layout today
(``TckrSymb, SctySrs, OpnPric, HghPric, LwPric, ClsPric, PrvsClsgPric, ...``);
the legacy layouts are rejected with a clear message rather than guessed at.
"""

from __future__ import annotations

import io
import logging
import time
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from ..core.config import Settings
from ..core.market_calendar import is_session
from .sync import SUSPICIOUS_MOVE, read_history, write_history_atomic

log = logging.getLogger(__name__)

BSE_URL = ("https://www.bseindia.com/download/BhavCopy/Equity/"
           "BhavCopy_BSE_CM_0_0_0_{day}_F_0000.CSV")
NSE_URL = ("https://nsearchives.nseindia.com/content/cm/"
           "BhavCopy_NSE_CM_0_0_0_{day}_F_0000.csv.zip")

MAX_PREV_DIFF = 0.03   # official previous close vs stored last close
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

HttpGet = Callable[[str], bytes]

_FIELDS = {
    "ticker": "TCKRSYMB",
    "isin": "ISIN",
    "series": "SCTYSRS",
    "open": "OPNPRIC",
    "high": "HGHPRIC",
    "low": "LWPRIC",
    "close": "CLSPRIC",
    "prev_close": "PRVSCLSGPRIC",
    "volume": "TTLTRADGVOL",
    "turnover": "TTLTRFVAL",
}
_NUMERIC = ("open", "high", "low", "close", "prev_close", "volume", "turnover")


@dataclass
class BhavcopyDay:
    """One session's official rows, per exchange (empty when unavailable)."""

    day: Date
    bse: pd.DataFrame = field(default_factory=lambda: _empty())
    nse: pd.DataFrame = field(default_factory=lambda: _empty())
    errors: list[str] = field(default_factory=list)


@dataclass
class BhavcopyFillResult:
    day: Date
    candidates: int = 0
    filled: int = 0
    already: int = 0
    skipped_mismatch: int = 0
    skipped_quality: int = 0
    skipped_missing: int = 0
    from_bse: int = 0
    from_nse: int = 0
    dry_run: bool = False
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "day": self.day.isoformat(),
            "candidates": self.candidates,
            "filled": self.filled,
            "already": self.already,
            "skipped_mismatch": self.skipped_mismatch,
            "skipped_quality": self.skipped_quality,
            "skipped_missing": self.skipped_missing,
            "from_bse": self.from_bse,
            "from_nse": self.from_nse,
            "dry_run": self.dry_run,
            "errors": self.errors[:20],
        }


# --------------------------------------------------------------------- fetch


def fetch_day(day: Date, cache_dir: Path,
              http_get: HttpGet | None = None) -> BhavcopyDay:
    """Download (once) and parse both exchanges' files for ``day``.

    A failure on one exchange leaves the other usable; the errors are
    reported instead of raised so a sync can keep going.
    """
    getter = http_get or _http_get
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    stamp = day.strftime("%Y%m%d")
    out = BhavcopyDay(day=day)
    for source, url, target in (
            ("BSE", BSE_URL.format(day=stamp), "bse"),
            ("NSE", NSE_URL.format(day=stamp), "nse")):
        path = cache_dir / f"{stamp}_{source}.raw"
        try:
            if not path.exists():
                payload = getter(url)
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(payload)
                tmp.replace(path)
            payload = path.read_bytes()
            if source == "NSE":
                payload = _unzip(payload)
            frame = parse_bhavcopy(payload, source)
        except Exception as exc:  # noqa: BLE001 - one source failing is survivable
            out.errors.append(f"{source} {day}: {exc}")
            log.warning("%s bhavcopy for %s unavailable: %s", source, day, exc)
            continue
        setattr(out, target, frame)
        log.info("%s bhavcopy %s: %d equity rows", source, day, len(frame))
    return out


def _http_get(url: str, attempts: int = 3, timeout: int = 30) -> bytes:
    """Fetch with browser-like headers; the exchanges block bare clients."""
    referer = "https://www.bseindia.com/" if "bseindia" in url else "https://www.nseindia.com/"
    headers = {"User-Agent": _UA, "Accept": "*/*",
               "Accept-Language": "en-US,en;q=0.9", "Referer": referer}
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except Exception as exc:  # noqa: BLE001 - retry then report
            last = exc
            time.sleep(1.5 * attempt)
    raise RuntimeError(f"could not fetch {url}: {last}")


def _unzip(payload: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        name = next((n for n in archive.namelist() if n.lower().endswith(".csv")), None)
        if name is None:
            raise ValueError("zip contains no csv")
        return archive.read(name)


# --------------------------------------------------------------------- parse


def parse_bhavcopy(payload: bytes | str, exchange: str = "") -> pd.DataFrame:
    """Normalize a UDiFF bhavcopy into one row per equity ticker.

    Columns: ticker, isin, series, open, high, low, close, prev_close,
    volume, turnover. Non-equity instruments and zero-price rows are dropped.
    """
    text = payload.decode("utf-8-sig", errors="replace") if isinstance(payload, bytes) else payload
    if not text.strip():
        return _empty()
    frame = pd.read_csv(io.StringIO(text), dtype=str, on_bad_lines="skip")
    columns = {str(c).strip().upper(): c for c in frame.columns}
    missing = [src for src in _FIELDS.values() if src not in columns]
    if missing:
        raise ValueError(f"{exchange or 'bhavcopy'}: unsupported layout, "
                         f"missing columns {missing[:5]}")
    mask = pd.Series(True, index=frame.index)
    if "SGMT" in columns:
        mask &= frame[columns["SGMT"]].astype(str).str.upper().eq("CM")
    if "FININSTRMTP" in columns:
        mask &= frame[columns["FININSTRMTP"]].astype(str).str.upper().eq("STK")
    frame = frame[mask]

    out = pd.DataFrame({name: frame[columns[src]]
                        for name, src in _FIELDS.items()})
    for name in _NUMERIC:
        out[name] = pd.to_numeric(out[name], errors="coerce")
    out["ticker"] = out["ticker"].astype(str).str.strip().str.upper()
    out["series"] = out["series"].fillna("").astype(str).str.strip().str.upper()
    out = out[(out["close"] > 0) & out["ticker"].ne("")
              & out["ticker"].ne("NAN")]
    return out.drop_duplicates("ticker", keep="last").reset_index(drop=True)


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=["ticker", "isin", "series", "open", "high",
                                 "low", "close", "prev_close", "volume",
                                 "turnover"])


# ---------------------------------------------------------------------- fill


def fill_from_bhavcopy(settings: Settings, day: Date, *, db=None,
                       symbols: list[str] | None = None,
                       bhav: BhavcopyDay | None = None,
                       dry_run: bool = False,
                       limit: int | None = None) -> BhavcopyFillResult:
    """Append ``day`` to every eligible symbol using the official files."""
    result = BhavcopyFillResult(day=day, dry_run=dry_run)
    data = bhav or fetch_day(day, settings.data_dir / "bhavcopy")
    result.errors.extend(data.errors)
    if data.bse.empty and data.nse.empty:
        return result
    prev = previous_session(day)
    if prev is None:
        result.errors.append("no previous session found")
        return result

    bse = data.bse.set_index("ticker") if not data.bse.empty else _empty().set_index("ticker")
    nse = data.nse.set_index("ticker") if not data.nse.empty else _empty().set_index("ticker")
    universe = symbols if symbols is not None else _membership(settings)
    if limit:
        universe = universe[:limit]

    for symbol in universe:
        path = settings.daily_dir / f"{symbol}.parquet"
        if not path.exists():
            continue
        try:
            newest = _newest_day(path)
        except Exception:  # noqa: BLE001 - unreadable cache behaves as missing
            continue
        if newest is None:
            continue
        if newest >= day:
            result.already += 1
            continue
        if newest != prev:
            # a longer hole is the normal sync's job; filling its middle
            # would hide the missing bars
            result.skipped_missing += 1
            continue
        result.candidates += 1
        ticker = symbol[:-3] if symbol.endswith(".BO") else symbol
        row, source = _lookup(bse, nse, ticker)
        if row is None:
            result.skipped_missing += 1
            continue
        old = read_history(path)
        if old is None or old.empty:
            result.skipped_missing += 1
            continue
        last_close = float(old["Close"].iloc[-1])
        verdict = _validate(row, last_close)
        if verdict == "mismatch":
            result.skipped_mismatch += 1
            continue
        if verdict != "ok":
            result.skipped_quality += 1
            continue
        if not dry_run:
            patch = _bar(row, day)
            merged = pd.concat([old, patch])
            merged = merged[~merged.index.duplicated(keep="last")].sort_index()
            write_history_atomic(merged, path)
            if db is not None:
                current = db.sync_state(symbol)
                status = ("suspicious" if current and current["status"] == "suspicious"
                          else "ok")
                db.set_sync_state(symbol, day, bars=len(merged), status=status,
                                  error=f"session {day} filled from {source} bhavcopy")
        result.filled += 1
        if source == "BSE":
            result.from_bse += 1
        else:
            result.from_nse += 1

    log.info("bhavcopy %s: %d filled (%d BSE, %d NSE), %d mismatch, %d quality, "
             "%d missing%s", day, result.filled, result.from_bse, result.from_nse,
             result.skipped_mismatch, result.skipped_quality,
             result.skipped_missing, " (dry run)" if dry_run else "")
    return result


def previous_session(day: Date, holidays=None) -> Date | None:
    """Newest session strictly before ``day``."""
    probe = day - timedelta(days=1)
    for _ in range(30):
        if is_session(probe, holidays):
            return probe
        probe -= timedelta(days=1)
    return None


def refresh_coverage(db, day: Date) -> dict | None:
    """Recompute the coverage record after a backfill.

    The sync writes coverage itself, but a manual bhavcopy fill is a data
    update too: without this the app would keep showing the previous session
    even though the cache now has the day. The 50% majority floor is the
    same one the sync uses.
    """
    states = db.sync_states()
    total = len(states)
    if not total:
        return None
    at_session = sum(1 for row in states
                     if row["last_date"] and str(row["last_date"])[:10] >= day.isoformat())
    pct = round(100 * at_session / total)
    db.upsert_days([day])
    if pct < 50:
        return {"day": day.isoformat(), "at_session": at_session,
                "total": total, "pct": pct, "committed": False}
    coverage = {"day": day.isoformat(), "at_session": at_session,
                "total": total, "pct": pct}
    db.set_json("sync.coverage", coverage)
    db.set_state("sync.last_day", day.isoformat())
    return coverage | {"committed": True}


# ------------------------------------------------------------------ internals


def _newest_day(path: Path) -> Date | None:
    frame = pd.read_parquet(path, columns=["Date"])
    if frame.empty:
        return None
    return pd.to_datetime(frame["Date"]).max().date()


def _lookup(bse: pd.DataFrame, nse: pd.DataFrame,
            ticker: str) -> tuple[pd.Series | None, str]:
    if ticker in bse.index:
        return bse.loc[ticker], "BSE"
    if ticker in nse.index:
        return nse.loc[ticker], "NSE"
    return None, ""


def _validate(row: pd.Series, last_close: float) -> str:
    close = float(row["close"])
    if not np.isfinite(close) or close <= 0:
        return "missing"
    open_, high, low = float(row["open"]), float(row["high"]), float(row["low"])
    if not all(np.isfinite(v) and v > 0 for v in (open_, high, low)):
        return "missing"
    if low > min(open_, close) * 1.001 or high < max(open_, close) * 0.999:
        return "quality"
    if last_close > 0 and abs(close / last_close - 1.0) > SUSPICIOUS_MOVE:
        return "quality"
    prev = float(row["prev_close"])
    if np.isfinite(prev) and prev > 0 and abs(prev / last_close - 1.0) > MAX_PREV_DIFF:
        return "mismatch"
    return "ok"


def _bar(row: pd.Series, day: Date) -> pd.DataFrame:
    close = float(row["close"])
    volume = float(row["volume"]) if np.isfinite(row["volume"]) else 0.0
    return pd.DataFrame({
        "Open": [float(row["open"])], "High": [float(row["high"])],
        "Low": [float(row["low"])], "Close": [close], "Volume": [volume],
        # a single official bar has no adjustment factor; the raw close is
        # the honest value and leaves the stored adjusted series untouched
        "Adj_Close": [close],
    }, index=pd.DatetimeIndex([pd.Timestamp(day)], name="Date"))


def _membership(settings: Settings) -> list[str]:
    path = settings.universe_dir / "membership.parquet"
    if not path.exists():
        return sorted(p.stem for p in settings.daily_dir.glob("*.parquet"))
    return sorted(set(pd.read_parquet(path)["symbol"].astype(str)))
