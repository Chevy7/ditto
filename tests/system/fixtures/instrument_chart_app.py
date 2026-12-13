"""Production app over a seeded isolated market store; no mocks inside the app."""

from __future__ import annotations

import importlib
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
from apps.backend.tests.fixtures.lake_v2_seed import (
    register_fixture_instrument,
    write_fixture_dataset,
)
from apps.backend.tests.fixtures.retained_payload import (
    FixtureSnapshot,
    publish_fixture_etf_nav,
    publish_fixture_market,
    retain_fixture_payload,
)
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_data.models.metadata import InstrumentRegistration
from ditto_platform.foundation import (
    SQLiteClient,
    SQLitePool,
)

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("instrument chart fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("instrument chart fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "SQLITE_PATH": str(_state / "metadata/metadata.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

ETF_ID = 2_000_001
ETF_NO_NAV_ID = 2_000_002
ETF_CROSS_BORDER_ID = 2_000_003
STOCK_ID = 1_000_001
# 固定日历：2026-01-05 起 95 个交易日（跳过周末），索引 40–45 挖空演示断口。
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
        # 索引 40–45 的交易日整体缺席（API Bar 合同不携带 null OHLC，
        # partial 以日历缺口表达）。
        if 40 <= index <= 45:
            continue
        close = round(base + ((index * 13) % 17) * 0.35 + index * 0.2, 2)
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
    # 2026-03-02 起因子 1.0 → 1.05：qfq 会把此前的价格整体下修 ~4.76%。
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
            # A session's bar is known from its own knowledge day (ADR 0020): a
            # late receipt for a past session is visible, while a bar whose
            # knowledge day has not come stays a gap even when it is extreme.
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
    """Seed Lake v2 margin-trading facts for the browser profile; twelve days."""
    days = [
        date.fromisoformat("2026-" + day)
        for day in (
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


def _seed(root: Path) -> None:
    state = root / "state"
    create_fresh_runtime(state)
    pool = SQLitePool(str(state / "metadata/metadata.sqlite"))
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
        tracking_days: list[date] = []
        day = date(2026, 5, 20)
        while len(tracking_days) < 253:
            if day.weekday() < 5:
                tracking_days.append(day)
            day -= timedelta(days=1)
        tracking_days.reverse()

        reference = "snapshot:recorded:etf-system"
        reference_rows: list[dict[str, object]] = [
            {
                "instrument_id": iid,
                "field": field,
                "value": value,
                "unit": unit,
                "observed_on": observed_on,
                "published_at": "2026-05-21T09:00:00Z",
                "effective_from": observed_on,
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": reference,
            }
            for iid, field, value, unit, observed_on in (
                (ETF_ID, "tracking_index", "000300.SH", "index", "2025-01-01"),
                (ETF_NO_NAV_ID, "tracking_index", "000300.SH", "index", "2025-01-01"),
                (ETF_CROSS_BORDER_ID, "tracking_index", "NDX", "index", "2025-01-01"),
                (ETF_ID, "asset_class", "A股宽基", "text", "2026-01-01"),
                (ETF_NO_NAV_ID, "asset_class", "A股宽基", "text", "2026-01-01"),
                (ETF_CROSS_BORDER_ID, "asset_class", "跨境股票", "text", "2026-01-01"),
                (ETF_ID, "management_fee", "0.5", "%/year", "2026-01-01"),
                (ETF_NO_NAV_ID, "management_fee", "0.2", "%/year", "2026-01-01"),
                (ETF_ID, "aum", "500000000", "CNY", "2026-05-20"),
                (ETF_CROSS_BORDER_ID, "price_close", "1.2", "CNY", "2026-05-20"),
                (ETF_CROSS_BORDER_ID, "nav", "1.1", "CNY", "2026-05-18"),
            )
        ]
        reference_rows.extend(
            {
                "instrument_id": ETF_ID,
                "field": field,
                "value": str(100 * 1.01**index),
                "unit": unit,
                "observed_on": tracking_day.isoformat(),
                "published_at": "2026-05-21T09:00:00Z",
                "effective_from": tracking_day.isoformat(),
                "effective_to": None,
                "source": "recorded",
                "source_snapshot_id": reference,
            }
            for index, tracking_day in enumerate(tracking_days)
            for field, unit in (
                ("nav_total_return", "CNY:nav_total_return"),
                ("benchmark_total_return", "CNY:index_total_return:000300.SH"),
            )
        )
        write_fixture_dataset(
            state,
            "etf_reference",
            pl.DataFrame(
                reference_rows,
                schema={
                    "instrument_id": pl.Int64,
                    "field": pl.String,
                    "value": pl.String,
                    "unit": pl.String,
                    "observed_on": pl.String,
                    "published_at": pl.String,
                    "effective_from": pl.String,
                    "effective_to": pl.String,
                    "source": pl.String,
                    "source_snapshot_id": pl.String,
                },
            ),
        )

        # ETF candidate comparison and chart use the same retained calendar.
        open_days = {day.isoformat() for day in tracking_days}
        # 页面默认研究日期/截至日期按交易所时区的"今天"（上海比 UTC 早 8 小时，
        # UTC 傍晚运行时上海已滚到次日）；日历必须覆盖服务端按上海日期钳制后的
        # end_date 才有完整权威，否则图表 fail closed。
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        cursor = tracking_days[-1] + timedelta(days=1)
        while cursor <= today:
            if cursor.weekday() < 5:
                open_days.add(cursor.isoformat())
            cursor += timedelta(days=1)
        # 与生产 trade_cal 一致，payload 覆盖区间内每个自然日（周末为闭市行）。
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
        # 第一只 ETF 有净值(可得路径), 第二只不播净值(不可得降级路径)；
        # 净值作为 etf_daily 列叠加，必须在 etf_daily 发布后写入。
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
