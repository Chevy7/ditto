"""TDD tests for local-213 T1.4: FactorPanelBuilder minefield readiness guard."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.factor_engine.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_data.catalog.lake_catalog_store import (
    IngestionRunInput,
    LakeCatalogStore,
)
from ditto_data.errors.integrity import DatasetNotReadyError
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _setup_lake(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakeCatalogStore, LakeQueryService, LakePartitionWriter]:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="600001.SH",
                ticker="600001",
                name="测试股",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2020, 1, 2),
                delist_date=None,
                is_active=True,
            )
        ]
    )
    days = []
    cur = date(2026, 1, 1)
    while cur <= date(2026, 6, 30):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", days)

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 5, 11)],
                "ticker": ["600001.SH"],
                "board": ["main"],
                "open": [10.0],
                "high": [10.5],
                "low": [9.8],
                "close": [10.2],
                "pre_close": [10.0],
                "volume": [100000.0],
                "amount": [1020000.0],
                "adj_factor": [1.0],
                "up_limit": [11.0],
                "down_limit": [9.0],
                "limit_rule": ["main_10pct"],
                "limit_source": ["exchange"],
                "is_suspended": [False],
                "is_st": [False],
                "is_limit_up": [False],
                "is_limit_down": [False],
                "is_one_word_limit": [False],
                "adj_status": ["OK"],
                "source": ["tushare"],
            }
        ),
        partition_key="2026",
    )
    reader = LakePartitionReader(lake_root=lake_root)
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    return ref_store, cat_store, query, writer


def test_minefield_guard_raises_strict_and_degrades_in_signal_mode(
    tmp_path: Path,
) -> None:
    ref_store, cat_store, query, _writer = _setup_lake(tmp_path)
    builder = FactorPanelBuilder(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    clock = QueryClock.post_close(date(2026, 5, 11))
    mask_cfg = TradableMaskConfig(exclude_recent_holder_reduce_30d=True)

    # Strict mode: smart_holder_trade has 0 rows / no watermark -> DatasetNotReadyError
    with pytest.raises(DatasetNotReadyError, match="corp_insider_trade_events"):
        builder.build_panel(
            PanelBuildRequest(
                clock=clock,
                start_date=date(2026, 5, 11),
                end_date=date(2026, 5, 11),
                mask_config=mask_cfg,
            )
        )

    # Signal mode: degraded_datasets_out records smart_holder_trade & skips False mask
    degraded: list[str] = []
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=date(2026, 5, 11),
            end_date=date(2026, 5, 11),
            mask_config=mask_cfg,
            degraded_datasets_out=degraded,
        )
    )
    assert "corp_insider_trade_events" in degraded
    assert "has_recent_holder_reduce_30d" not in panel.columns


def test_minefield_guard_fails_closed_when_watermark_failed_despite_stale_parquet(
    tmp_path: Path,
) -> None:
    ref_store, cat_store, query, writer = _setup_lake(tmp_path)
    # Write a non-empty stale historical row to smart_holder_trade
    writer.write_partition(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600001.SH"],
                "ann_date": [date(2026, 3, 1)],
                "holder_name": ["旧股东"],
                "holder_type": ["C"],
                "trade_direction": ["decrease"],
                "change_shares": [1000.0],
                "change_ratio": [0.001],
                "post_trade_shares": [10000.0],
                "post_trade_holding_ratio": [0.01],
                "avg_price": [10.0],
                "total_shares": [1_000_000.0],
                "begin_date": [date(2026, 2, 1)],
                "close_date": [date(2026, 2, 20)],
                "disclosure_stage": ["实施完成"],
            }
        ),
        partition_key="all",
    )
    # Mark watermark failed -> must STILL fail closed despite non-empty stale Parquet!
    cat_store.record_ingestion_run(
        IngestionRunInput(
            wave="wave3",
            dataset_key="corp_insider_trade_events",
            status="failed",
            update_watermark_status="failed",
            error_message="upstream timeout",
        )
    )
    builder = FactorPanelBuilder(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    clock = QueryClock.post_close(date(2026, 5, 11))
    mask_cfg = TradableMaskConfig(exclude_recent_holder_reduce_30d=True)

    with pytest.raises(DatasetNotReadyError, match="corp_insider_trade_events"):
        builder.build_panel(
            PanelBuildRequest(
                clock=clock,
                start_date=date(2026, 5, 11),
                end_date=date(2026, 5, 11),
                mask_config=mask_cfg,
            )
        )

    degraded: list[str] = []
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=date(2026, 5, 11),
            end_date=date(2026, 5, 11),
            mask_config=mask_cfg,
            degraded_datasets_out=degraded,
        )
    )
    assert "corp_insider_trade_events" in degraded
    assert "has_recent_holder_reduce_30d" not in panel.columns
