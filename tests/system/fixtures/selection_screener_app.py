"""Visual screener journey fixture: conditions and factor weights (#740).

The production app runs without mocks. Deterministic instrument registry,
a whole-market universe, and Lake v2 stock_daily/adj_factor/status/calendar
partitions are seeded so the visual screening journey (catalog -> conditions ->
weights -> saved fixed run -> replay same identity -> exclusion reasons) can be
accepted through the real UI, real API and real persistence.
"""

from __future__ import annotations

import importlib
import os
from datetime import date, timedelta
from pathlib import Path

import polars as pl
from apps.backend.tests.fixtures.lake_v2_seed import (
    lake_version_id,
    register_fixture_instrument,
    write_fixture_dataset,
)
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_data.models.metadata import InstrumentRegistration
from ditto_data.state.universe_store import UniverseWriter
from ditto_platform.foundation import (
    DataCache,
    SQLiteClient,
    SQLitePool,
)

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("selection screener fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("selection screener fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "SQLITE_PATH": str(_state / "metadata/metadata.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

# 固定最近完整交易日并覆盖筛选默认的完整回看区间。
ANCHOR_DATE = date(2026, 11, 10)
FIRST_TRADE_DATE = ANCHOR_DATE - timedelta(days=400)
UNIVERSE_ID = "csi_a_share"
UNIVERSE_NAME = "筛选固定样例全市场"

# 三只样本股以 20 日动量严格分层：A 强动量、B 居中、C 下跌。
STOCKS: tuple[tuple[int, str, str, float], ...] = (
    (1_420_001, "600791.SH", "筛选样本A", 10.0),  # 上涨趋势
    (1_420_002, "600792.SH", "筛选样本B", 10.0),  # 温和
    (1_420_003, "600793.SH", "筛选样本C", 10.0),  # 下跌趋势
)

_TRADING_DAYS: list[date] = []
_cursor = FIRST_TRADE_DATE
while _cursor <= ANCHOR_DATE:
    if _cursor.weekday() < 5:
        _TRADING_DAYS.append(_cursor)
    _cursor += timedelta(days=1)


def _close_series(index: int, base: float) -> list[float]:
    """Deterministic per-stock closes with clearly separated 20d momentum."""
    closes: list[float] = []
    previous = base
    for _ in range(len(_TRADING_DAYS)):
        if index == 0:  # A: 每交易日 +0.7%（约 20 日 +15%）
            close = round(previous * 1.007, 4)
        elif index == 1:  # B: 每交易日 +0.1%（约 20 日 +2%）
            close = round(previous * 1.001, 4)
        else:  # C: 每交易日 -0.6%（约 20 日 -11%）
            close = round(previous * 0.994, 4)
        closes.append(close)
        previous = close
    return closes


def _bars_frame() -> pl.DataFrame:
    records: list[dict[str, object]] = []
    for stock_index, (instrument_id, ticker, _name, base) in enumerate(STOCKS):
        closes = _close_series(stock_index, base)
        previous_close = base
        for day, close in zip(_TRADING_DAYS, closes, strict=True):
            open_ = round((previous_close + close) / 2, 4)
            high = round(max(open_, close) * 1.004, 4)  # 不贴收盘极值：避免涨跌停分类
            low = round(min(open_, close) * 0.996, 4)
            volume = 1_000_000.0
            records.append(
                {
                    "instrument_id": instrument_id,
                    "source_ticker": ticker,
                    "trade_date": day.isoformat(),
                    "knowledge_date": day.isoformat(),
                    "open": open_,
                    "high": high,
                    "low": low,
                    "close": close,
                    "pre_close": previous_close,
                    "volume": volume,
                    "amount": round(volume * close / 1000.0, 2),  # 千元单位（万元存储）
                    "source": "tushare",
                }
            )
            previous_close = close
    return pl.DataFrame(records)


def _seed() -> str:
    create_fresh_runtime(_state)
    for instrument_id, ticker, name, _base in STOCKS:
        register_fixture_instrument(
            _state,
            instrument_id,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker.partition(".")[0],
                name=name,
                exchange="SSE",
                asset_class="stock",
                list_date="2015-03-10",
            ),
        )
    pool = SQLitePool(str(_state / "metadata/metadata.sqlite"))
    client = SQLiteClient(pool)
    try:
        universe = UniverseWriter(client, DataCache())
        universe.create_universe(UNIVERSE_ID, UNIVERSE_NAME)
        universe.add_constituents(
            UNIVERSE_ID,
            [
                {
                    "instrument_id": instrument_id,
                    "effective_from": FIRST_TRADE_DATE.isoformat(),
                    "source": "synthetic",
                }
                for instrument_id, *_ in STOCKS
            ],
        )
    finally:
        pool.close_all()

    # 日历快照：自然日全覆盖（周末闭市），覆盖全部交易日。
    calendar_days: list[str] = []
    calendar_open: list[bool] = []
    open_days = {day.isoformat() for day in _TRADING_DAYS}
    cursor = FIRST_TRADE_DATE - timedelta(days=14)
    while cursor <= ANCHOR_DATE:
        calendar_days.append(cursor.isoformat())
        calendar_open.append(cursor.isoformat() in open_days)
        cursor += timedelta(days=1)
    write_fixture_dataset(
        _state,
        "calendar",
        pl.DataFrame({"trade_date": calendar_days, "is_open": calendar_open}),
    )

    bars = _bars_frame()
    write_fixture_dataset(_state, "stock_daily", bars)
    factors = bars.select("instrument_id", "source_ticker", "trade_date").with_columns(
        pl.col("trade_date").alias("knowledge_date"),
        pl.lit(1.0).alias("adj_factor"),
    )
    write_fixture_dataset(_state, "adj_factor", factors)
    status = bars.select("instrument_id", "source_ticker", "trade_date").with_columns(
        pl.lit(False).alias("is_suspended"),
        pl.lit("").alias("suspend_timing"),
        pl.lit(False).alias("is_st"),
        pl.lit(None, dtype=pl.String).alias("st_type"),
        pl.lit("L").alias("list_status"),
    )
    write_fixture_dataset(_state, "stock_status", status)
    return lake_version_id(_state, "equity_daily")


_seed()

app = importlib.import_module("ditto_apps.main").app
