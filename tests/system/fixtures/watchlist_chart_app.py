"""Consolidated Watchlist + Instrument Chart fixture over isolated real state.

Combines the 120-stock/ETF/delisted watchlist catalog with retained ETF/stock
OHLCV bars, calendar gaps, adjustment factors, ETF NAV, etf_reference, and
margin-trading capital profile so both journeys run over one production app.
"""

from __future__ import annotations

import importlib
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
from apps.backend.tests.fixtures.fresh_runtime import create_fresh_runtime
from apps.backend.tests.fixtures.lake_v2_seed import (
    InstrumentRegistration,
    register_fixture_instrument,
    write_fixture_dataset,
)
from apps.backend.tests.fixtures.retained_payload import (
    FixtureSnapshot,
    publish_fixture_etf_nav,
    publish_fixture_market,
    retain_fixture_payload,
)
from ditto_platform.foundation import SQLiteClient, SQLitePool

from tests.system.fixtures.intraday_stub_provider import (
    SHANGHAI_TZ,
    StubIntradaySource,
    generate_day_ticks,
    install_fixture_intraday_provider,
    make_5m_bars_frame,
)

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("watchlist_chart fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("watchlist_chart fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "DITTO_WORKSTATION_SQLITE_PATH": str(_state / "workstation/workstation.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

# Instrument chart identities (no overlap with watchlist 3_000_000+ range).
ETF_ID = 2_000_001
ETF_NO_NAV_ID = 2_000_002
ETF_CROSS_BORDER_ID = 2_000_003
STOCK_ID = 1_000_001

# Watchlist catalog identities (120 active stocks -> row 115 beyond default limit 100).
STOCK_BASE_ID = 3_000_000
FAR_STOCK_INDEX = 115
FAR_STOCK_ID = STOCK_BASE_ID + FAR_STOCK_INDEX
FAR_STOCK_NAME = "目录样本股115"
WATCH_ETF_ID = 3_100_001
WATCH_ETF_NAME = "样本ETF观察"
DELISTED_ID = STOCK_BASE_ID + 121
DELISTED_NAME = "已退市样本"

_TRADING_DAYS: list[date] = []
_cursor = date(2026, 1, 5)
while len(_TRADING_DAYS) < 95:
    if _cursor.weekday() < 5:
        _TRADING_DAYS.append(_cursor)
    _cursor += timedelta(days=1)


def _bars_frame(instrument_id: int, base: float) -> pl.DataFrame:
    rows = []
    previous_close = base
    for index, day in enumerate(_TRADING_DAYS):
        if 40 <= index <= 45:
            continue
        close = round(base + ((index * 13) % 17) * 0.35 + index * 0.2, 2)
        # Preserve the retained PIT sentinels. Exercise tick precision on the
        # final ETF sessions and a distinct in-flight quote on the next morning.
        if instrument_id == ETF_ID:
            if day >= date(2026, 5, 15):
                continue  # 09:42 fixture: the May 15 close does not exist.
            close = round(4.0 + (index % 7 - 3) * 0.005, 3)
            if day == date(2026, 5, 13):
                close = 4.006
            elif day == date(2026, 5, 14):
                close = 3.978
        open_ = round(previous_close + (close - previous_close) * 0.3, 2)
        high = round(max(open_, close) + 1.2, 2)
        low = round(min(open_, close) - 1.1, 2)
        volume = (
            8_000 + ((index * 37) % 23) * 400 + (300 if close >= previous_close else 0)
        )
        rows.append(
            {
                "instrument_id": instrument_id,
                "trade_date": day.isoformat(),
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "pre_close": previous_close,
                "volume": volume,
                "amount": round(volume * close, 2),
                "turnover_rate": round((volume % 900) / 10_000, 4),
            }
        )
        previous_close = close
    return pl.DataFrame(rows)


def _adj_frame(instrument_id: int) -> pl.DataFrame:
    rows = []
    for day in _TRADING_DAYS:
        factor = 1.05 if day >= date(2026, 3, 2) else 1.0
        rows.append(
            {
                "instrument_id": instrument_id,
                "trade_date": day.isoformat(),
                "adj_factor": factor,
                "knowledge_date": day.isoformat(),
            }
        )
    return pl.DataFrame(rows)


def _seed_retained_charts(
    client: SQLiteClient, state_root: Path, calendar: pl.DataFrame
) -> None:
    retained: dict[str, tuple[FixtureSnapshot, pl.DataFrame]] = {}
    for dataset, frames in (
        ("calendar", [calendar]),
        ("etf_daily", [_bars_frame(ETF_ID, 4.0), _bars_frame(ETF_NO_NAV_ID, 3.0)]),
        ("stock_daily", [_bars_frame(STOCK_ID, 1500.0)]),
        ("adj_factor", [_adj_frame(STOCK_ID)]),
        (
            "stock_status",
            [
                calendar.filter(pl.col("is_open")).select(
                    "trade_date",
                    pl.lit(STOCK_ID).alias("instrument_id"),
                    pl.lit(False).alias("is_suspended"),
                    pl.lit(None, dtype=pl.String).alias("suspend_timing"),
                )
            ],
        ),
    ):
        frame = pl.concat(frames)
        if dataset != "calendar":
            frame = frame.with_columns(
                pl.when(pl.col("instrument_id") == ETF_ID)
                .then(pl.lit("510300.SH"))
                .when(pl.col("instrument_id") == ETF_NO_NAV_ID)
                .then(pl.lit("159915.SZ"))
                .otherwise(pl.lit("600519.SH"))
                .alias("source_ticker"),
                pl.col("trade_date").alias("event_time"),
            )
        if dataset == "etf_daily":
            frame = frame.with_columns(
                (pl.col("trade_date").cast(pl.Date) + pl.duration(days=1)).alias(
                    "knowledge_date"
                )
            )
            frame = pl.concat(
                [
                    frame,
                    pl.DataFrame(
                        {
                            "instrument_id": [ETF_ID, ETF_ID],
                            "trade_date": ["2026-03-03", "2026-03-04"],
                            "event_time": ["2026-03-03", "2026-03-04"],
                            "source_ticker": ["510300.SH", "510300.SH"],
                            "open": [123.0, 999_999.0],
                            "high": [123.5, 1_000_000.0],
                            "low": [122.5, 999_998.0],
                            "close": [123.0, 999_999.0],
                            "volume": [1.0, 1.0],
                            "amount": [123.0, 999_999.0],
                            "knowledge_date": [date(2026, 3, 4), date(2099, 1, 1)],
                            "available_at": ["2099-01-01T00:00:00Z", None],
                            "published_at": ["2099-01-01T00:00:00Z", None],
                        }
                    ),
                ],
                how="diagonal_relaxed",
            )
        receipt = retain_fixture_payload(
            client,
            state_root,
            dataset_id=dataset,
            source="recorded" if dataset == "calendar" else "tushare",
            payload=frame,
            created_at=datetime(2026, 5, 21, 9, tzinfo=UTC),
        )
        retained[dataset] = receipt, frame
    publish_fixture_market(
        state_root,
        {
            name: retained[name]
            for name in ("calendar", "stock_daily", "stock_status", "adj_factor")
        },
        asset_class="stock",
    )
    publish_fixture_market(
        state_root,
        {name: retained[name] for name in ("calendar", "etf_daily")},
        asset_class="etf",
    )


def _seed_corrected_capital(state: Path) -> None:
    days = [
        date.fromisoformat("2026-" + day)
        for day in (
            # Twelve observations available at the May 14 window end. Keep
            # May 15 and the original November series as future controls.
            "04-23",
            "04-24",
            "04-27",
            "04-28",
            "04-29",
            "04-30",
            "05-06",
            "05-07",
            "05-08",
            "05-11",
            "05-12",
            "05-13",
            "05-14",
            "05-15",
            "10-19",
            "10-20",
            "10-21",
            "10-22",
            "10-23",
            "10-26",
            "10-27",
            "10-28",
            "10-29",
            "10-30",
            "11-02",
            "11-03",
        )
    ]
    write_fixture_dataset(
        state,
        "margin_trading",
        pl.DataFrame(
            {
                "instrument_id": [STOCK_ID] * len(days),
                "trade_date": days,
                "margin_buy_balance": [100_000_000.0 + i for i in range(len(days))],
            }
        ),
    )


def _seed_watchlist_catalog(state: Path) -> None:
    for index in range(1, 121):
        ticker = 600_000 + index
        register_fixture_instrument(
            state,
            STOCK_BASE_ID + index,
            InstrumentRegistration(
                source_ticker=f"{ticker}.SH",
                ticker=str(ticker),
                name=f"目录样本股{index:03d}",
                exchange="SSE",
                asset_class="stock",
                list_date="2001-08-27",
            ),
        )
    register_fixture_instrument(
        state,
        WATCH_ETF_ID,
        InstrumentRegistration(
            source_ticker="510777.SH",
            ticker="510777",
            name=WATCH_ETF_NAME,
            exchange="SSE",
            asset_class="etf",
            list_date="2012-05-28",
        ),
    )
    register_fixture_instrument(
        state,
        DELISTED_ID,
        InstrumentRegistration(
            source_ticker="600121.SH",
            ticker="600121",
            name=DELISTED_NAME,
            exchange="SSE",
            asset_class="stock",
            list_date="2001-08-27",
            delist_date="2026-06-30",
        ),
    )


def _seed(root: Path) -> None:
    state = root / "state"
    create_fresh_runtime(state)
    pool = SQLitePool(str(state / "workstation/workstation.sqlite"))
    client = SQLiteClient(pool)
    try:
        register_fixture_instrument(
            state,
            ETF_ID,
            InstrumentRegistration(
                source_ticker="510300.SH",
                ticker="510300",
                name="沪深300ETF-图表验收",
                exchange="SSE",
                asset_class="etf",
                list_date="2012-05-28",
            ),
            etf_category="A股宽基",
        )
        register_fixture_instrument(
            state,
            STOCK_ID,
            InstrumentRegistration(
                source_ticker="600519.SH",
                ticker="600519",
                name="贵州茅台-图表验收",
                exchange="SSE",
                asset_class="stock",
                list_date="2001-08-27",
            ),
        )
        register_fixture_instrument(
            state,
            ETF_NO_NAV_ID,
            InstrumentRegistration(
                source_ticker="159915.SZ",
                ticker="159915",
                name="创业板ETF-无净值验收",
                exchange="SZSE",
                asset_class="etf",
                list_date="2011-12-09",
            ),
            etf_category="A股宽基",
        )
        register_fixture_instrument(
            state,
            ETF_CROSS_BORDER_ID,
            InstrumentRegistration(
                source_ticker="513100.SH",
                ticker="513100",
                name="跨境ETF-比较验收",
                exchange="SSE",
                asset_class="etf",
                list_date="2020-01-01",
            ),
            etf_category="跨境股票",
            settlement_cycle=0,
            nav_lag_days=1,
        )
        _seed_watchlist_catalog(state)

        tracking_days: list[date] = []
        day = date(2026, 5, 20)
        while len(tracking_days) < 253:
            if day.weekday() < 5:
                tracking_days.append(day)
            day -= timedelta(days=1)
        tracking_days.reverse()

        open_days = {day.isoformat() for day in tracking_days}
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        cursor = tracking_days[-1] + timedelta(days=1)
        while cursor <= today:
            if cursor.weekday() < 5:
                open_days.add(cursor.isoformat())
            cursor += timedelta(days=1)
        calendar_days: list[str] = []
        calendar_open: list[bool] = []
        day_cursor = tracking_days[0]
        while day_cursor <= today:
            calendar_days.append(day_cursor.isoformat())
            calendar_open.append(day_cursor.isoformat() in open_days)
            day_cursor += timedelta(days=1)
        _seed_retained_charts(
            client,
            state,
            pl.DataFrame({"trade_date": calendar_days, "is_open": calendar_open}),
        )
        nav_rows = [
            {
                "instrument_id": ETF_ID,
                "trade_date": day.isoformat(),
                "unit_nav": round(3.8 + ((index * 11) % 19) * 0.02, 4),
            }
            for index, day in enumerate(_TRADING_DAYS)
        ]
        publish_fixture_etf_nav(
            client,
            state,
            pl.DataFrame(nav_rows),
            observed=datetime(2026, 5, 21, 9, tzinfo=UTC),
        )
        _seed_corrected_capital(state)
    finally:
        pool.close_all()


_seed(_root)

app = importlib.import_module("ditto_apps.main").app
_wl_now = datetime(2026, 5, 15, 9, 42, 0, tzinfo=SHANGHAI_TZ)
_wl_closed_5m = make_5m_bars_frame(
    [
        {
            "bar_end": datetime(2026, 5, 15, 9, 35, 0, tzinfo=SHANGHAI_TZ),
            "trade_date": date(2026, 5, 15),
            "open": 100.0,
            "high": 101.2,
            "low": 99.6,
            "close": 100.9,
            "volume": 120_000.0,
            "amount": 12_100_000.0,
        },
        {
            "bar_end": datetime(2026, 5, 15, 9, 40, 0, tzinfo=SHANGHAI_TZ),
            "trade_date": date(2026, 5, 15),
            "open": 100.9,
            "high": 102.0,
            "low": 100.5,
            "close": 101.8,
            "volume": 150_000.0,
            "amount": 15_250_000.0,
        },
    ]
)
_wl_inflight_5m = make_5m_bars_frame(
    [
        {
            "bar_end": datetime(2026, 5, 15, 9, 45, 0, tzinfo=SHANGHAI_TZ),
            "trade_date": date(2026, 5, 15),
            "open": 101.8,
            "high": 103.5,
            "low": 101.5,
            "close": 103.1,
            "volume": 180_000.0,
            "amount": 18_540_000.0,
        }
    ]
)
_etf_slots = [
    {
        "bar_end": datetime(2026, 5, day, hour, minute, tzinfo=SHANGHAI_TZ),
        "trade_date": date(2026, 5, day),
        "open": op,
        "high": max(op, cl) + 0.001,
        "low": min(op, cl) - 0.001,
        "close": cl,
        "volume": 100000.0,
        "amount": cl * 100000.0,
    }
    for day, hour, minute, op, cl in [
        (14, 14, 50, 4.006, 3.991),
        (14, 14, 55, 3.991, 3.984),
        (14, 15, 0, 3.984, 3.978),
        (15, 9, 35, 3.978, 3.980),
        (15, 9, 40, 3.980, 3.981),
        (15, 9, 45, 3.981, 3.984),
    ]
]
install_fixture_intraday_provider(
    app,
    business_clock=lambda: _wl_now,
    stub=StubIntradaySource(
        now_cst=_wl_now,
        bars_by_symbol={
            "600519.SH": (_wl_closed_5m, _wl_inflight_5m),
            "510300.SH": (
                make_5m_bars_frame(_etf_slots[:-1]),
                make_5m_bars_frame(_etf_slots[-1:]),
            ),
        },
        ticks_by_key={
            ("600519.SH", date(2026, 5, 15)): generate_day_ticks(
                date(2026, 5, 15), base_price=101.5
            )
        },
        default_price_by_symbol={"600519.SH": 101.8},
    ),
    now_cst=_wl_now,
    cache_dir=_root / "cache",
    allow_outage_toggle=True,
)
