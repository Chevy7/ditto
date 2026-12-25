"""TDD tests for local-213 T1.1-T1.2: smart_holder_trade 6-col PK & classifier."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers.holder_trades import fetch_smart_holder_window
from ditto_data.lake.holder_trade import (
    classify_holder_trade_stage,
    filter_active_reduction_risk,
)
from ditto_data.lake.layout import get_lake_dataset_spec
from ditto_data.lake.schemas import NULLABLE_PK_COLUMNS
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_runtime import CANONICAL_BOOTSTRAP_DATASETS
from ditto_data.sources.tushare.adapters.smart_money import (
    SmartMoneyTushareAdapter,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.reference import InstrumentMasterRow


class _StubTushareClient:
    def __init__(self, frame: pl.DataFrame) -> None:
        self._frame = frame
        self.calls: list[tuple[str, str | None, dict[str, Any]]] = []

    def query(
        self,
        api_name: str,
        fields: str | None = None,
        **params: Any,
    ) -> pl.DataFrame:
        self.calls.append((api_name, fields, params))
        return self._frame


def _seed_stores(tmp_path: Path) -> tuple[ReferenceStore, LakeCatalogStore]:
    state_root = tmp_path / "state"
    store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=202,
                vendor_code="920001.BJ",
                ticker="920001",
                name="北交示例",
                asset_class="stock",
                exchange="BSE",
                board="bse",
                list_date=date(2022, 1, 10),
                delist_date=None,
                is_active=True,
            ),
        ]
    )
    store.upsert_alias(
        instrument_id=202,
        source="tushare",
        alias_code="830001.BJ",
        effective_from=date(2022, 1, 10),
    )
    days = []
    cur = date(2026, 1, 1)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    return store, cat_store


def test_smart_holder_trade_pk_and_bootstrap_membership() -> None:
    spec = get_lake_dataset_spec("corp_insider_trade_events")
    assert spec.primary_key_columns == (
        "instrument_id",
        "ann_date",
        "holder_name",
        "trade_direction",
        "begin_date",
        "close_date",
    )
    assert "begin_date" in NULLABLE_PK_COLUMNS["corp_insider_trade_events"]
    assert "corp_insider_trade_events" in CANONICAL_BOOTSTRAP_DATASETS


def test_fetch_holder_trade_requests_dates_and_handles_omitted_cur_stage() -> None:
    raw = pl.DataFrame(
        {
            "ts_code": ["600519.SH"],
            "ann_date": ["20260410"],
            "holder_name": ["股东甲"],
            "holder_type": ["C"],
            "in_de": ["DE"],
            "change_vol": [100_000.0],
            "change_ratio": [0.5],
            "after_share": [900_000.0],
            "after_ratio": [4.5],
            "avg_price": [1500.0],
            "total_share": [20_000_000.0],
            "begin_date": [None],
            "close_date": ["20260710"],
            # Simulate proxy silently dropping cur_stage
        }
    )
    client = _StubTushareClient(raw)
    adapter = SmartMoneyTushareAdapter(
        settings=DataSourceSettings(tushare_token="test"),
        _client=cast("TushareClient", client),
    )
    df = adapter.fetch_holder_trade(start_date="20260401", end_date="20260415")
    assert client.calls
    fields_arg = client.calls[0][1] or ""
    assert "begin_date" in fields_arg
    assert "close_date" in fields_arg
    assert "cur_stage" in fields_arg
    assert df.height == 1
    assert df["begin_date"].to_list() == [None]
    assert df["close_date"].to_list() == [date(2026, 7, 10)]
    assert df["cur_stage"].to_list() == [None]


def test_smart_holder_window_preserves_plan_and_actuals_and_merges_null_begin_date(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    raw = pl.DataFrame(
        {
            "ts_code": [
                "600519.SH",  # plan (begin_date=None)
                "600519.SH",  # actual 1
                "600519.SH",  # actual 2
                "600519.SH",  # exact verbatim duplicate of actual 1
                "600519.SH",  # missing close_date -> dropped + anomaly
                "830001.BJ",  # BSE alias -> 920001.BJ
            ],
            "ann_date": [
                "20260410",
                "20260410",
                "20260410",
                "20260410",
                "20260410",
                "20260410",
            ],
            "holder_name": ["股东甲", "股东甲", "股东甲", "股东甲", "股东甲", "股东乙"],
            "holder_type": ["C", "C", "C", "C", "C", "P"],
            "in_de": ["DE", "DE", "DE", "DE", "DE", "IN"],
            "change_vol": [
                500_000.0,
                100_000.0,
                150_000.0,
                100_000.0,
                10_000.0,
                50_000.0,
            ],
            "change_ratio": [2.5, 0.5, 0.75, 0.5, 0.05, 0.2],
            "after_share": [
                None,
                900_000.0,
                750_000.0,
                900_000.0,
                740_000.0,
                200_000.0,
            ],
            "after_ratio": [None, 4.5, 3.75, 4.5, 3.7, 1.0],
            "avg_price": [None, 1500.0, 1510.0, 1500.0, 1505.0, 12.0],
            "total_share": [20e6, 20e6, 20e6, 20e6, 20e6, 25e6],
            "begin_date": [
                None,
                "20260401",
                "20260405",
                "20260401",
                "20260402",
                "20260408",
            ],
            "close_date": [
                "20260710",
                "20260402",
                "20260409",
                "20260402",
                None,
                "20260409",
            ],
            "cur_stage": ["预案", "进展", "进展", "进展", "进展", "进展"],
        }
    )
    client = _StubTushareClient(raw)
    fetched = fetch_smart_holder_window(
        settings=DataSourceSettings(tushare_token="test"),
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2026, 4, 10),
        kind="trade",
        lookback_days=7,
    )
    # 3 distinct business rows for 600519 + 1 alias-mapped row for 920001.BJ
    assert fetched.height == 4
    assert fetched.filter(pl.col("instrument_id") == 101).height == 3
    assert fetched.filter(pl.col("instrument_id") == 202).height == 1

    anomalies = cat_store.list_dq_anomalies(dataset_key="corp_insider_trade_events")
    assert any(a.rule_code == "HOLDER_TRADE_MISSING_PK_DROPPED" for a in anomalies)

    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    receipt1 = writer.write_partition(
        "corp_insider_trade_events",
        fetched,
        partition_key="all",
        options=LakeWriteOptions(merge_existing=True),
    )
    assert receipt1.row_count == 4
    # Re-write with merge_existing=True to confirm nulls_equal=True keeps 4 rows
    receipt2 = writer.write_partition(
        "corp_insider_trade_events",
        fetched,
        partition_key="all",
        options=LakeWriteOptions(merge_existing=True),
    )
    assert receipt2.row_count == 4


def test_fetch_smart_holder_number_drops_null_holder_num_and_verbatim_dups(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    # 1 null placeholder out of 100 rows (<= 2% tolerance) -> dropped, no anomaly
    raw = pl.DataFrame(
        {
            "ts_code": ["600519.SH"] * 101,
            "ann_date": [f"202604{1 + (i % 20):02d}" for i in range(101)],
            "end_date": [f"202603{1 + (i % 25):02d}" for i in range(101)],
            "holder_num": [
                150000.0,
                150000.0,  # verbatim dup of row 0
                None,
                *[float(140000 + i) for i in range(98)],
            ],
        }
    )
    client = _StubTushareClient(raw)
    fetched = fetch_smart_holder_window(
        settings=DataSourceSettings(tushare_token="test"),
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2026, 4, 25),
        kind="number",
        lookback_days=30,
    )
    assert fetched["holder_count"].null_count() == 0
    assert fetched.height < 100  # duplicate and null dropped
    assert cat_store.list_dq_anomalies(dataset_key="corp_holder_count_events") == []

    # Excessive null/NaN outage (>2% or 100%) MUST record an L3 DQ anomaly
    outage_raw = pl.DataFrame(
        {
            "ts_code": ["600519.SH", "600519.SH"],
            "ann_date": ["20260410", "20260412"],
            "end_date": ["20260331", "20260410"],
            "holder_num": [None, float("nan")],
        }
    )
    outage_fetched = fetch_smart_holder_window(
        settings=DataSourceSettings(tushare_token="test"),
        client=cast("TushareClient", _StubTushareClient(outage_raw)),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2026, 4, 25),
        kind="number",
        lookback_days=30,
    )
    assert outage_fetched.is_empty()
    anomalies = cat_store.list_dq_anomalies(dataset_key="corp_holder_count_events")
    assert any(a.rule_code == "HOLDER_NUMBER_EXCESSIVE_NULL_DROPPED" for a in anomalies)


def test_classify_holder_trade_stage_four_tier_truth_table() -> None:
    frame = pl.DataFrame(
        {
            "instrument_id": [1, 1, 2, 2, 2, 3],
            "ann_date": [
                date(2026, 4, 10),
                date(2026, 4, 10),
                date(2026, 5, 10),
                date(2026, 5, 10),
                date(2026, 5, 10),
                date(2026, 5, 10),
            ],
            "holder_name": ["A", "B", "C", "C", "C", "D"],
            "trade_direction": ["decrease"] * 6,
            "begin_date": [
                date(2026, 4, 15),
                None,
                date(2026, 4, 1),  # summary covering 4/1..5/8
                date(2026, 4, 1),  # child 1
                date(2026, 5, 1),  # child 2
                date(2026, 5, 2),
            ],
            "close_date": [
                date(
                    2026, 4, 10
                ),  # <= ann_date, but disclosure_stage says 预案 -> P1 plan
                date(
                    2026, 7, 10
                ),  # disclosure_stage None, close_date > ann_date -> P2 plan
                date(2026, 5, 8),  # summary
                date(2026, 4, 5),  # child 1
                date(2026, 5, 8),  # child 2
                date(2026, 5, 9),  # plain actual
            ],
            "post_trade_shares": [100.0, None, None, 800.0, 600.0, 500.0],
            "disclosure_stage": ["减持预案", None, None, None, None, "实施进展"],
        }
    )
    classified = classify_holder_trade_stage(frame)
    assert classified["trade_stage"].to_list() == [
        "plan",
        "plan",
        "plan_summary",
        "actual",
        "actual",
        "actual",
    ]


def test_filter_active_reduction_risk_rules() -> None:
    as_of = date(2026, 5, 15)
    frame = pl.DataFrame(
        {
            "instrument_id": [1, 2, 3, 4, 5, 6, 7],
            "ann_date": [
                date(2026, 4, 1),  # 1: active plan (begin null, close future)
                date(2026, 5, 1),  # 2: far-future plan (begin > as_of + 30d)
                date(2026, 2, 1),  # 3: expired plan (close < as_of)
                date(2026, 5, 10),  # 4: recent actual reduction (close within 30d)
                date(2026, 3, 1),  # 5: old actual reduction (close > 30d ago)
                date(2026, 5, 10),  # 6: increase (IN) -> ignored
                date(2026, 5, 10),  # 7: plan_summary -> ignored
            ],
            "holder_name": ["H1", "H2", "H3", "H4", "H5", "H6", "H7"],
            "trade_direction": [
                "decrease",
                "decrease",
                "decrease",
                "decrease",
                "decrease",
                "increase",
                "decrease",
            ],
            "begin_date": [
                None,
                date(2026, 7, 1),
                date(2026, 2, 10),
                date(2026, 5, 1),
                date(2026, 2, 1),
                date(2026, 5, 1),
                date(2026, 3, 1),
            ],
            "close_date": [
                date(2026, 6, 30),
                date(2026, 9, 30),
                date(2026, 4, 30),
                date(2026, 5, 5),
                date(2026, 2, 20),
                date(2026, 5, 5),
                date(2026, 5, 5),
            ],
            "post_trade_shares": [None, None, None, 100.0, 100.0, 200.0, None],
            "disclosure_stage": ["预案", "计划", "预案", "进展", "进展", "进展", None],
            "trade_stage": [
                "plan",
                "plan",
                "plan",
                "actual",
                "actual",
                "actual",
                "plan_summary",
            ],
        }
    )
    active = filter_active_reduction_risk(frame, as_of_date=as_of, lookback_days=30)
    assert sorted(active["instrument_id"].to_list()) == [1, 4]

    # Empty frames (with & without trade_stage) and summary after_share==0 edge cases
    empty_no_stage = pl.DataFrame(
        schema={"instrument_id": pl.Int64, "ann_date": pl.Date}
    )
    assert "trade_stage" in classify_holder_trade_stage(empty_no_stage).columns
    empty_with_stage = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "ann_date": pl.Date,
            "trade_stage": pl.String,
        }
    )
    assert classify_holder_trade_stage(empty_with_stage).is_empty()
    assert filter_active_reduction_risk(
        empty_with_stage, as_of_date=as_of, lookback_days=30
    ).is_empty()

    zero_after_summary = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 1],
            "ann_date": [date(2026, 5, 10)] * 4,
            "holder_name": ["S"] * 4,
            "trade_direction": ["decrease"] * 4,
            "begin_date": [
                date(2026, 4, 1),
                date(2026, 4, 1),
                date(2026, 5, 1),
                None,
            ],
            "close_date": [
                date(2026, 5, 8),
                date(2026, 4, 5),
                date(2026, 5, 8),
                None,
            ],
            "post_trade_shares": [0.0, 500.0, 300.0, None],
            "disclosure_stage": [None, None, None, None],
        }
    )
    stages = classify_holder_trade_stage(zero_after_summary)["trade_stage"].to_list()
    assert stages == ["plan_summary", "actual", "actual", "actual"]
