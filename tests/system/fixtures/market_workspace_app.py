"""Market workspace journey fixture: post-market observation over isolated real state.

The production app runs without mocks. Deterministic metadata, retained
calendar/price payloads, ETF NAV publications, and an active close baseline are
seeded so the post-market journey (observation anchor -> watchlist quotes ->
anchored instrument chart -> back) can be accepted through the real UI and API.
"""

from __future__ import annotations

import importlib
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.ingestion.ingestion_log_store import IngestionLogStore
from ditto_data.models.ingestion import IngestionLog, IngestionStatus
from ditto_data.models.metadata import InstrumentRegistration
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.storage.metadata.instrument.instrument_writer import InstrumentWriter
from ditto_data.storage.runtime.ingestion.ingestion_log_reader import IngestionLogReader
from ditto_data.storage.runtime.ingestion.ingestion_log_writer import IngestionLogWriter
from ditto_platform.foundation import SQLiteClient, SQLitePool

from tests.system.fixtures.retained_payload import (
    publish_fixture_market,
    retain_fixture_payload,
)

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("market workspace fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("market workspace fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "SQLITE_PATH": str(_state / "metadata/metadata.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

STOCK_ID = 4_000_001
STOCK_NAME = "盘后样本股"
ETF_ID = 4_100_001
ETF_NAME = "盘后样本ETF"
DELISTED_ID = 4_000_002
DELISTED_NAME = "盘后退市样本"
# 长停牌复牌样本：仅两根日 K（2026-08-21 与锚点日，相距 81 个自然日），
# 45 天行情窄窗拿不到前一根——覆盖自选行情窗自适应前扩的表图同口径路径。
SUSPENDED_ID = 4_000_003
SUSPENDED_NAME = "盘后停牌样本"
SUSPENDED_RESUMPTION_GAP_FROM = date(2026, 8, 21)

# 固定最近完整交易日 2026-11-10（周二）。价格/日历证据自锚点日前一整年
# （2025-11-10，周一）起全覆盖，使观察日锚定的图表窗口（锚点-1 年 →
# 锚点）没有前置缺失交易日；锚点早于任何真实运行时刻，之后不再延伸。
ANCHOR_DATE = date(2026, 11, 10)
FIRST_TRADE_DATE = date(2025, 11, 10)
_TRADING_DAYS: list[date] = []
_cursor = FIRST_TRADE_DATE
while _cursor <= ANCHOR_DATE:
    if _cursor.weekday() < 5:
        _TRADING_DAYS.append(_cursor)
    _cursor += timedelta(days=1)


def _bars_frame(instrument_id: int, base: float) -> pl.DataFrame:
    rows = []
    previous_close = base
    for index, day in enumerate(_TRADING_DAYS):
        close = round(base + ((index * 7) % 11) * 0.4 + index * 0.15, 2)
        open_ = round(previous_close + (close - previous_close) * 0.4, 2)
        high = round(max(open_, close) + 0.9, 2)
        low = round(min(open_, close) - 0.8, 2)
        volume = (
            6_000 + ((index * 29) % 19) * 300 + (200 if close >= previous_close else 0)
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
                "turnover_rate": round((volume % 700) / 10_000, 4),
            }
        )
        previous_close = close
    return pl.DataFrame(rows)


def _seed(root: Path) -> None:
    create_fresh_runtime(root / "state")
    pool = SQLitePool(str(root / "state/metadata/metadata.sqlite"))
    client = SQLiteClient(pool)
    writer = InstrumentWriter(client=client, cache=None)
    writer.register(
        STOCK_ID,
        InstrumentRegistration(
            source_ticker="600779.SH",
            ticker="600779",
            name=STOCK_NAME,
            exchange="SSE",
            asset_class="stock",
            list_date="2001-02-26",
        ),
    )
    writer.register(
        ETF_ID,
        InstrumentRegistration(
            source_ticker="510888.SH",
            ticker="510888",
            name=ETF_NAME,
            exchange="SSE",
            asset_class="etf",
            list_date="2013-03-25",
        ),
    )
    # 退市样本：保留在目录中且本地行情库无可见日 K（行情不可得的诚实路径）。
    writer.register(
        DELISTED_ID,
        InstrumentRegistration(
            source_ticker="600780.SH",
            ticker="600780",
            name=DELISTED_NAME,
            exchange="SSE",
            asset_class="stock",
            list_date="2001-03-12",
            delist_date="2026-06-30",
        ),
    )
    writer.register(
        SUSPENDED_ID,
        InstrumentRegistration(
            source_ticker="600781.SH",
            ticker="600781",
            name=SUSPENDED_NAME,
            exchange="SSE",
            asset_class="stock",
            list_date="2001-04-16",
        ),
    )

    # 保留行情和日历回执，供两组标准图表发布。
    retained: dict[str, tuple[ProviderSnapshot, pl.DataFrame]] = {}
    observed = datetime(2026, 11, 10, 15, 30, tzinfo=UTC)
    stock_ticker = "600779.SH"
    suspended_ticker = "600781.SH"
    etf_ticker = "510888.SH"
    suspended_frame = _bars_frame(SUSPENDED_ID, 20.0).filter(
        pl.col("trade_date").is_in(
            [SUSPENDED_RESUMPTION_GAP_FROM.isoformat(), ANCHOR_DATE.isoformat()]
        )
    )
    for dataset, frame in (
        ("stock_daily", pl.concat([_bars_frame(STOCK_ID, 60.0), suspended_frame])),
        ("etf_daily", _bars_frame(ETF_ID, 3.5)),
    ):
        payload = frame.with_columns(
            pl.when(pl.col("instrument_id") == STOCK_ID)
            .then(pl.lit(stock_ticker))
            .when(pl.col("instrument_id") == SUSPENDED_ID)
            .then(pl.lit(suspended_ticker))
            .otherwise(pl.lit(etf_ticker))
            .alias("source_ticker"),
            pl.col("trade_date").alias("event_time"),
        )
        receipt = retain_fixture_payload(
            client,
            root / "state",
            dataset_id=dataset,
            source="tushare",
            payload=payload,
            created_at=observed,
        )
        retained[dataset] = receipt, payload

    # 单位净值与行情分别发布。净值图通过标准版本读取实际披露。
    nav_rows = [
        {
            "instrument_id": ETF_ID,
            "trade_date": day,
            "unit_nav": round(3.4 + ((index * 13) % 17) * 0.015, 4),
        }
        for index, day in enumerate(_TRADING_DAYS)
    ]
    nav = pl.DataFrame(nav_rows)
    receipt = retain_fixture_payload(
        client,
        root / "state",
        dataset_id="etf_nav",
        source="tushare",
        payload=nav,
        created_at=observed,
    )
    canonical = CanonicalDataService(root / "state/canonical")
    canonical.publish(
        {
            "etf_nav": CanonicalDataset(
                nav.with_columns(
                    pl.col("trade_date").alias("disclosed_on"),
                    pl.lit(ANCHOR_DATE).alias("knowledge_date"),
                    pl.lit(observed).alias("available_at"),
                    pl.lit(receipt.snapshot_id).alias("source_snapshot_id"),
                ),
                "trade_date",
                ("instrument_id", "trade_date"),
            )
        },
        PublicationInputs(
            scope_key="etf_nav",
            source_observations=(receipt.snapshot_id,),
            source_cutoff=observed,
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            context={
                "measured_start": str(FIRST_TRADE_DATE),
                "measured_end": str(ANCHOR_DATE),
                "missing_acc_nav": 0,
                "unknown_disclosures": 0,
            },
            limitations=(),
        ),
    )

    # 日历：自然日全覆盖（周末闭市）至锚点日，与生产 trade_cal 形状一致；
    # 起点前移两周，为图表窗口的日历权威留出边界余量。
    calendar_days: list[str] = []
    calendar_open: list[bool] = []
    open_days = {day.isoformat() for day in _TRADING_DAYS}
    day_cursor = _TRADING_DAYS[0] - timedelta(days=14)
    while day_cursor <= ANCHOR_DATE:
        calendar_days.append(day_cursor.isoformat())
        calendar_open.append(day_cursor.isoformat() in open_days)
        day_cursor += timedelta(days=1)
    calendar = pl.DataFrame({"trade_date": calendar_days, "is_open": calendar_open})
    calendar_receipt = retain_fixture_payload(
        client,
        root / "state",
        dataset_id="calendar",
        source="recorded",
        payload=calendar,
        created_at=observed,
    )
    retained["calendar"] = calendar_receipt, calendar
    # 有报价的日期有可交易观察，空格按缺失状态留存。
    status = (
        retained["stock_daily"][1]
        .select("instrument_id", "source_ticker", "trade_date")
        .with_columns(
            pl.lit(False).alias("is_suspended"),
            pl.lit(None, dtype=pl.String).alias("suspend_timing"),
        )
    )
    status_receipt = retain_fixture_payload(
        client,
        root / "state",
        dataset_id="stock_status",
        source="tushare",
        payload=status,
        created_at=observed,
    )
    retained["stock_status"] = status_receipt, status
    stock_release = publish_fixture_market(
        root / "state",
        {name: retained[name] for name in ("calendar", "stock_daily", "stock_status")},
        asset_class="stock",
    )
    publish_fixture_market(
        root / "state",
        {name: retained[name] for name in ("calendar", "etf_daily")},
        asset_class="etf",
    )
    etf_release = publish_fixture_market(
        root / "state",
        {name: retained[name] for name in ("calendar", "etf_daily")},
        asset_class="etf",
        scope_key="csi_etf_broad",
    )
    baseline = canonical.stage_workstation_baseline(
        {"csi_a_share": stock_release, "csi_etf_broad": etf_release}
    )
    canonical.activate_workstation_baseline(baseline.baseline_id, previous=None)
    client.executemany(
        "INSERT OR IGNORE INTO trading_calendar (trade_date, is_open) VALUES (?, 1)",
        [[day] for day in sorted(open_days)],
    )
    # 日历摄取终点可能远晚于实际收盘日。
    log_store = IngestionLogStore(
        IngestionLogReader(client), IngestionLogWriter(client)
    )
    log_store.save_log(
        IngestionLog(
            dataset="calendar",
            source="tushare",
            trade_date="2027-12-31",
            status=IngestionStatus.SUCCESS,
            checksum=f"fixture:calendar:{ANCHOR_DATE.isoformat()}",
            rows=len(calendar_days),
            first_attempt_at="2026-11-10T15:30:00Z",
            last_attempt_at="2026-11-10T15:30:00Z",
        )
    )
    client.commit()
    pool.close_all()


_seed(_root)

app = importlib.import_module("ditto_apps.main").app
