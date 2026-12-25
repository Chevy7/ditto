"""FactorPanelBuilder PIT tests proving Defects D, E, and F are eliminated."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.intervals import build_sw_pit_industry_intervals
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_features.panel.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, TaxonomySectorRow


def _seed_panel_env(
    tmp_path: Path,
    *,
    bar_dates: list[date],
) -> tuple[ReferenceStore, LakeCatalogStore, LakePartitionWriter, LakeQueryService]:
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2010, 1, 1),
                delist_date=None,
                is_active=True,
            ),
        ]
    )
    cal_days: list[tuple[date, bool]] = []
    cur = date(2023, 1, 1)
    while cur <= date(2026, 12, 31):
        cal_days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_days)

    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    bars = pl.DataFrame(
        {
            "instrument_id": [1] * len(bar_dates),
            "trade_date": bar_dates,
            "open": [10.0] * len(bar_dates),
            "high": [10.5] * len(bar_dates),
            "low": [9.8] * len(bar_dates),
            "close": [10.2] * len(bar_dates),
            "pre_close": [10.0] * len(bar_dates),
            "volume": [1_000_000.0] * len(bar_dates),
            "amount": [10_000_000.0] * len(bar_dates),
            "adj_factor": [1.0] * len(bar_dates),
            "up_limit": [11.0] * len(bar_dates),
            "down_limit": [9.0] * len(bar_dates),
            "limit_rule": ["main_10pct"] * len(bar_dates),
            "limit_source": ["exchange"] * len(bar_dates),
            "is_suspended": [False] * len(bar_dates),
            "adj_status": ["OK"] * len(bar_dates),
        }
    )
    writer.write_yearly_frame("eq_bar_daily", bars)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    qsvc = LakeQueryService(cache=cache, reference_store=ref_store)
    return ref_store, cat_store, writer, qsvc


@pytest.mark.unit
@pytest.mark.pit
def test_panel_builder_eliminates_defects_d_e_and_f(tmp_path: Path) -> None:
    """Verify margin Left Equi-Join, forecast revision cancel, and 2yr unlock."""
    d_jun01 = date(2026, 6, 1)  # Mon
    d_jun02 = date(2026, 6, 2)  # Tue
    d_jun03 = date(2026, 6, 3)  # Wed
    d_jun15 = date(2026, 6, 15)  # Mon
    d_jun25 = date(2026, 6, 25)  # Thu (unlock_date)
    bar_dates = [d_jun01, d_jun02, d_jun03, d_jun15, d_jun25]

    ref_store, cat_store, writer, qsvc = _seed_panel_env(tmp_path, bar_dates=bar_dates)

    # Defect D: Stock present in eq_margin_daily ONLY on Jun 1, removed Jun 2 onward.
    writer.write_partition(
        "eq_margin_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [d_jun01],
                "available_date": [d_jun02],
                "margin_buy_balance": [2.5e8],
                "short_sell_balance": [1.0e7],
                "margin_buy_amount": [3.0e7],
                "short_sell_volume": [5_000.0],
            }
        ),
        partition_key="2026",
    )

    # Defect E: Earnings loss forecast on Jun 1 (avail Jun 2), revised upward to profit
    # on Jun 12 (avail Jun 15) -> is_earnings_loss_flag flips True -> False on Jun 15!
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "event_type": ["forecast", "forecast"],
                "period_end_date": [date(2026, 6, 30), date(2026, 6, 30)],
                "ann_date": [d_jun01, date(2026, 6, 12)],
                "available_date": [d_jun02, d_jun15],
                "event_key": ["earn-1", "earn-1"],
                "event_stage": ["forecast", "forecast"],
                "is_cancelled": [False, False],
                "superseded_date": [d_jun15, date(9999, 12, 31)],
                "update_flag": [0, 1],
                "net_profit_min": [-4e7, 5e7],
                "net_profit_max": [-2e7, 7e7],
                "net_profit_yoy_min": [-0.70, 0.30],
                "net_profit_yoy_max": [-0.50, 0.50],
                "total_revenue": [None, None],
                "net_profit_parent": [None, None],
                "summary": ["首亏", "预增"],
            }
        ),
        partition_key="all",
    )

    # Defect F: Share unlock announced 2 years ago (2024-06-03), unlock 2026-06-25.
    # Window is [-15, +30] around unlock_date: Jun 15 and Jun 25 must be True.
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [date(2024, 6, 3)],
                "available_date": [date(2024, 6, 4)],
                "event_key": ["unlock-1"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "unlock_date": [d_jun25],
                "unlock_shares": [5e7],
                "unlock_share_ratio": [0.12],
                "holder_name": ["首发大股东"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
        partition_key="all",
    )

    builder = FactorPanelBuilder(
        lake_query=qsvc,
        reference_store=ref_store,
        catalog_store=cat_store,
    )
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(d_jun25),
            start_date=d_jun01,
            end_date=d_jun25,
            dependencies=("eq.margin_buy_balance",),
            instrument_ids=(1,),
            mask_config=TradableMaskConfig(
                min_listing_days=1,
                exclude_recent_unlock_30d=True,
                exclude_recent_earnings_loss_30d=True,
            ),
        )
    ).sort("trade_date")

    by_date = {row["trade_date"]: row for row in panel.to_dicts()}

    # Defect D: Jun 2 sees Jun 1 margin; Jun 3/15/25 MUST be None (no zombie carry!)
    assert by_date[d_jun01]["eq.margin_buy_balance"] is None
    assert by_date[d_jun02]["eq.margin_buy_balance"] == pytest.approx(2.5e8)
    assert by_date[d_jun03]["eq.margin_buy_balance"] is None
    assert by_date[d_jun15]["eq.margin_buy_balance"] is None

    # Defect E: Jun 1 False (not yet available), Jun 2/3 True (loss warning),
    # Jun 15/25 False (superseded by upward profit revision!)
    assert by_date[d_jun01]["has_recent_earnings_loss_30d"] is False
    assert by_date[d_jun02]["has_recent_earnings_loss_30d"] is True
    assert by_date[d_jun03]["has_recent_earnings_loss_30d"] is True
    assert by_date[d_jun15]["has_recent_earnings_loss_30d"] is False
    assert by_date[d_jun25]["has_recent_earnings_loss_30d"] is False

    # Defect F: 2-year-old unlock is NOT dropped by ann_date lookback!
    assert by_date[d_jun15]["has_recent_unlock_30d"] is True
    assert by_date[d_jun25]["has_recent_unlock_30d"] is True


@pytest.mark.unit
@pytest.mark.pit
def test_panel_builder_resolves_sw2014_sector_names_across_sw_pit_cutover(
    tmp_path: Path,
) -> None:
    """sw_2014-only sector codes resolve to Chinese names pre-2021-12-13."""
    d_pre = date(2021, 12, 10)
    d_post = date(2021, 12, 13)
    ref_store, cat_store, writer, query = _seed_panel_env(
        tmp_path, bar_dates=[d_pre, d_post]
    )
    ref_store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_2014",
                sector_code="801020.SI",
                sector_name="采掘",
                level=1,
            ),
            TaxonomySectorRow(
                taxonomy="sw_2021",
                sector_code="801950.SI",
                sector_name="煤炭",
                level=1,
            ),
        ]
    )
    sw2014 = pl.DataFrame(
        {
            "instrument_id": [1],
            "l1_code": ["801020.SI"],
            "l2_code": [None],
            "l3_code": ["801020.SI"],
            "effective_from": [date(2018, 1, 1)],
            "effective_to": [None],
        },
        schema_overrides={"l2_code": pl.String, "effective_to": pl.Date},
    )
    sw2021 = pl.DataFrame(
        {
            "instrument_id": [1],
            "l1_code": ["801950.SI"],
            "l2_code": [None],
            "l3_code": ["801950.SI"],
            "effective_from": [date(2021, 12, 13)],
            "effective_to": [None],
        },
        schema_overrides={"l2_code": pl.String, "effective_to": pl.Date},
    )
    writer.write_partition(
        "ref_industry_intervals",
        build_sw_pit_industry_intervals(sw2014, sw2021),
        partition_key="all",
    )
    builder = FactorPanelBuilder(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(d_post),
            start_date=d_pre,
            end_date=d_post,
            dependencies=("industry",),
            instrument_ids=(1,),
        )
    ).sort("trade_date")
    assert panel["industry"].to_list() == ["采掘", "煤炭"]
