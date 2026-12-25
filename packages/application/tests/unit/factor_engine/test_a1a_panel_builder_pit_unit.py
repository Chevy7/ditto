"""PIT & fail-closed panel builder regressions for Stage A1 Batch A1A."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market_lookup import load_cne6_lite_market_panel
from ditto_features.panel.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_store(
    tmp_path: Path,
) -> tuple[LakeQueryService, ReferenceStore, LakeCatalogStore, LakePartitionWriter]:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    days: list[tuple[date, bool]] = []
    cur = date(2025, 1, 1)
    while cur <= date(2025, 1, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", days)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=201,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=301,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=401,
                vendor_code="CN_BOND_YIELD_10Y",
                ticker="CN_BOND_YIELD_10Y",
                name="中国10年期国债收益率",
                asset_class="rate",
                exchange="CGB",
                is_active=True,
            ),
        ]
    )
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    reader = LakePartitionReader(tmp_path / "lake")
    lake = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    return lake, ref_store, cat_store, writer


@pytest.mark.unit
@pytest.mark.pit
def test_panel_builder_fails_closed_missing_adj_and_resolves_cn_bond_10y(
    tmp_path: Path,
) -> None:
    lake, ref_store, cat_store, writer = _seed_store(tmp_path)
    d1, d2 = date(2025, 1, 2), date(2025, 1, 3)

    eq_df = pl.DataFrame(
        {
            "instrument_id": [101, 101],
            "trade_date": [d1, d2],
            "open": [10.0, 11.0],
            "high": [10.5, 10.6],
            "low": [9.9, 10.0],
            "close": [10.0, 10.5],
            "pre_close": [9.8, 10.0],
            "volume": [1000.0, 1200.0],
            "amount": [10_000.0, 12_600.0],
            # d2 simulates Fuyao fallback: missing adj_factor + adj_status="MISSING"
            "adj_factor": [10.0, None],
            "up_limit": [11.0, 11.0],
            "down_limit": [9.0, 9.0],
            "limit_rule": ["main_10pct", "main_10pct"],
            "is_suspended": [False, False],
            "adj_status": ["OK", "MISSING"],
        }
    )
    writer.write_partition("eq_bar_daily", eq_df, partition_key="2025")

    cn_yield = pl.DataFrame(
        {
            "instrument_id": [401, 401],
            "trade_date": [d1, d2],
            # Percentage format (2.30%) must normalize to 0.023 decimal
            "yield_rate": [2.30, 2.30],
        }
    )
    writer.write_partition("rate_cn_yield_daily", cn_yield, partition_key="all")

    idx_val = pl.DataFrame(
        {
            "instrument_id": [301, 301],
            "trade_date": [d1, d2],
            "available_date": [d2, date(2025, 1, 6)],
            "pe": [12.5, 12.5],
            "pe_ttm": [12.5, 12.5],  # earnings yield = 0.08
            "pb": [1.3, 1.3],
            "turnover_rate": [0.01, 0.01],
            "total_market_cap": [5e13, 5e13],
            "float_market_cap": [4e13, 4e13],
        }
    )
    writer.write_dataset_frame("idx_valuation_daily", idx_val)
    lake._cache.invalidate()

    builder = FactorPanelBuilder(
        lake_query=lake, reference_store=ref_store, catalog_store=cat_store
    )
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(d2),
            start_date=d1,
            end_date=d2,
            asset_class="stock",
            dependencies=("macro.cn_10y", "macro.csi300_erp"),
        )
    ).sort("trade_date")

    assert panel["adj_close"][0] == pytest.approx(100.0)
    # Must fail closed (None), NEVER multiply by 1.0 to fabricate a -89.5% crash!
    assert panel["adj_close"][1] is None
    # d2 opens sealed at its limit price but closes below it: only the open-time
    # flag knows the open could not be bought.
    assert panel["is_open_at_limit_up"].to_list() == [False, True]
    assert not panel["is_limit_up"].any()
    assert panel["macro.cn_10y"][0] == pytest.approx(0.023)
    # T1.8: index_valuation for d1 is published post-close -> visible PRE_OPEN(d2).
    assert panel["macro.csi300_erp"][0] is None
    assert panel["macro.csi300_erp"][1] == pytest.approx(0.08 - 0.023)

    # Also verify CNE6-Lite panel lookup fails closed on missing adj_factor
    cne6_panel, _bench = load_cne6_lite_market_panel(
        lake_query=lake, start_date=d1, clock=QueryClock.post_close(d2)
    )
    cne6_sorted = cne6_panel.sort("trade_date")
    assert cne6_sorted["adj_close"][0] == pytest.approx(100.0)
    assert cne6_sorted["adj_close"][1] is None
