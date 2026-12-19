"""Bhavcopy source tests: parsing, fetch/cache, and guarded session fills."""

import io
import zipfile
from datetime import date

import pandas as pd

from sta.core.config import (
    DownloadConfig,
    LiveConfig,
    ScheduleConfig,
    Settings,
    UniverseConfig,
)
from sta.data.bhavcopy import (
    BhavcopyDay,
    fetch_day,
    fill_from_bhavcopy,
    parse_bhavcopy,
    previous_session,
)

HEADER = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,"
    "XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,"
    "LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,"
    "ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,"
    "NewBrdLotQty,Rmks,Rsvd01,Rsvd02,Rsvd03,Rsvd04"
)


def _row(ticker, *, close=102.0, prev=100.0, segment="CM", kind="STK",
         series="A", open_=101.0, high=103.0, low=100.0, volume=5000):
    return (f"2026-12-18,2026-12-18,{segment},BSE,{kind},500325,INE000000000,"
            f"{ticker},{series},,,,,Equity,{open_},{high},{low},{close},{close},"
            f"{prev},,{close},0,0,{volume},510000,1200,F1,1,,,,")


BSE_CSV = "\n".join([
    HEADER,
    _row("RELIANCE", close=1410.0, prev=1395.0),
    _row("AAA", close=102.0, prev=101.0),
    _row("SGBAUG28", kind="GB", series="GB", close=99.0),   # bond: not equity
    _row("FUTX", segment="FO", close=50.0),                 # derivative segment
])

NSE_CSV = "\n".join([
    HEADER,
    _row("DDD", close=55.0, prev=54.0),
])


def _zip(payload: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("BhavCopy_NSE_CM_0_0_0_20261218_F_0000.csv", payload)
    return buffer.getvalue()


def _settings(tmp_path) -> Settings:
    return Settings(root=tmp_path, universe=UniverseConfig(),
                    download=DownloadConfig(), live=LiveConfig(),
                    schedule=ScheduleConfig())


# --------------------------------------------------------------------- parse


def test_parse_bhavcopy_keeps_equities_and_types_numbers():
    frame = parse_bhavcopy(BSE_CSV, "BSE")
    assert set(frame["ticker"]) == {"AAA", "RELIANCE"}
    row = frame.set_index("ticker").loc["AAA"]
    assert row["close"] == 102.0
    assert row["prev_close"] == 101.0
    assert row["volume"] == 5000.0


def test_parse_bhavcopy_rejects_legacy_layout():
    try:
        parse_bhavcopy("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE\nAAA,EQ,1,2,1,2\n", "NSE")
    except ValueError as exc:
        assert "unsupported layout" in str(exc)
    else:
        raise AssertionError("legacy layout should be rejected, not guessed")


# --------------------------------------------------------------- fetch/cache


def test_fetch_day_parses_both_exchanges_and_caches(tmp_path):
    calls = []

    def http_get(url):
        calls.append(url)
        return BSE_CSV.encode() if "bseindia" in url else _zip(NSE_CSV)

    first = fetch_day(date(2026, 12, 18), tmp_path / "cache", http_get=http_get)
    assert len(calls) == 2
    assert not first.bse.empty and not first.nse.empty
    assert first.nse["ticker"].tolist() == ["DDD"]

    second = fetch_day(date(2026, 12, 18), tmp_path / "cache", http_get=http_get)
    assert len(calls) == 2          # served from the raw cache
    assert second.errors == []


def test_fetch_day_survives_one_failing_source(tmp_path):
    def http_get(url):
        if "nseindia" in url:
            raise RuntimeError("blocked")
        return BSE_CSV.encode()

    day = fetch_day(date(2026, 12, 18), tmp_path / "cache", http_get=http_get)
    assert not day.bse.empty
    assert day.nse.empty
    assert any("NSE" in error for error in day.errors)


# ---------------------------------------------------------------------- fill


def _write_history(path, last_day, closes, volume=1000):
    dates = pd.bdate_range(end=last_day, periods=len(closes))
    close = pd.Series(closes, index=dates)
    frame = pd.DataFrame({
        "Date": dates, "Open": close, "High": close * 1.02,
        "Low": close * 0.98, "Close": close, "Volume": volume,
        "Adj_Close": close,
    })
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)


def _bhav_frame(rows):
    return pd.DataFrame(rows, columns=["ticker", "isin", "series", "open", "high",
                                       "low", "close", "prev_close", "volume",
                                       "turnover"])


def _day():
    return date(2026, 12, 21)     # Monday; previous session is Friday 18 Dec


def test_fill_appends_only_validated_rows(tmp_path):
    settings = _settings(tmp_path)
    prev = date(2026, 12, 18)
    symbols = ["AAA.BO", "BBB.BO", "CCC.BO", "DDD.BO", "EEE.BO", "FFF.BO"]
    for symbol in symbols:
        _write_history(settings.daily_dir / f"{symbol}.parquet", prev,
                       [96.0, 97.0, 98.0, 99.0, 100.0])
    # FFF is a multi-session hole: the fill must not touch its middle
    _write_history(settings.daily_dir / "FFF.BO.parquet", date(2026, 12, 15),
                   [90.0, 91.0, 92.0])
    # DDD's stored level must agree with the NSE file it will be matched to
    _write_history(settings.daily_dir / "DDD.BO.parquet", prev,
                   [50.0, 51.0, 52.0, 53.0, 54.0])

    bse = _bhav_frame([
        ["AAA", "", "A", 101, 103, 100, 102, 100, 5000, 1],     # valid
        ["BBB", "", "A", 80, 82, 79, 81, 80, 5000, 1],          # prev close is 80 vs stored 100
        ["CCC", "", "A", 100, 170, 99, 160, 100, 5000, 1],      # 60% one-day jump
    ])
    nse = _bhav_frame([
        ["DDD", "", "EQ", 54, 56, 53, 55, 54, 4000, 1],         # valid via NSE file
    ])
    bhav = BhavcopyDay(day=_day(), bse=bse, nse=nse)

    result = fill_from_bhavcopy(settings, _day(), symbols=symbols, bhav=bhav)

    assert result.filled == 2
    assert result.from_bse == 1
    assert result.from_nse == 1
    assert result.skipped_mismatch == 1
    assert result.skipped_quality == 1
    assert result.skipped_missing == 2       # EEE has no row, FFF is a longer gap

    aaa = pd.read_parquet(settings.daily_dir / "AAA.BO.parquet")
    assert pd.to_datetime(aaa["Date"]).max().date() == _day()
    last = aaa.iloc[-1]
    assert last["Close"] == 102.0
    assert last["Adj_Close"] == 102.0

    fff = pd.read_parquet(settings.daily_dir / "FFF.BO.parquet")
    assert pd.to_datetime(fff["Date"]).max().date() == date(2026, 12, 15)


def test_fill_is_idempotent_and_dry_run_writes_nothing(tmp_path):
    settings = _settings(tmp_path)
    prev = date(2026, 12, 18)
    _write_history(settings.daily_dir / "AAA.BO.parquet", prev, [98.0, 99.0, 100.0])
    bsev = _bhav_frame([["AAA", "", "A", 101, 103, 100, 102, 100, 5000, 1]])
    bhav = BhavcopyDay(day=_day(), bse=bsev)

    dry = fill_from_bhavcopy(settings, _day(), symbols=["AAA.BO"], bhav=bhav,
                             dry_run=True)
    assert dry.filled == 1
    stored = pd.read_parquet(settings.daily_dir / "AAA.BO.parquet")
    assert pd.to_datetime(stored["Date"]).max().date() == prev

    real = fill_from_bhavcopy(settings, _day(), symbols=["AAA.BO"], bhav=bhav)
    assert real.filled == 1
    again = fill_from_bhavcopy(settings, _day(), symbols=["AAA.BO"], bhav=bhav)
    assert again.filled == 0
    assert again.already == 1


def test_previous_session_skips_weekends_and_holidays():
    assert previous_session(date(2026, 12, 21)) == date(2026, 12, 18)
    # 25 Dec 2026 is a declared holiday, 26-27 is a weekend
    assert previous_session(date(2026, 12, 28)) == date(2026, 12, 24)
