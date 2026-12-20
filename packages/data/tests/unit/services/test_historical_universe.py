"""Historical observation pools retain failures and exclude future evidence."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.historical_universe import (
    project_historical_universe,
    project_historical_universe_from_lake,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_calendar(store: ReferenceStore) -> None:
    days: list[tuple[date, bool]] = []
    for day_num in range(1, 32):
        d = date(2026, 1, day_num)
        days.append((d, d.weekday() < 5))
    store.upsert_trading_calendar("SSE", days)


def _build_env(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakePartitionWriter, LakeQueryService]:
    state_root = tmp_path / "state"
    store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    _seed_calendar(store)
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    query_service = LakeQueryService(cache=cache, reference_store=store)
    return store, writer, query_service


def _equity_bar_row(
    *,
    instrument_id: int,
    trade_date: date,
    ts_code: str,
    is_suspended: bool = False,
) -> dict[str, object]:
    return {
        "instrument_id": instrument_id,
        "trade_date": trade_date,
        "ticker": ts_code,
        "board": "main",
        "open": 10.0,
        "high": 10.5,
        "low": 9.8,
        "close": 10.2,
        "pre_close": 10.0,
        "volume": 0.0 if is_suspended else 100_000.0,
        "amount": 0.0 if is_suspended else 1_000_000.0,
        "adj_factor": 1.0,
        "up_limit": 11.0,
        "down_limit": 9.0,
        "limit_rule": "MAIN_10",
        "is_suspended": is_suspended,
        "is_st": False,
        "is_limit_up": False,
        "is_limit_down": False,
        "is_one_word_limit": False,
        "adj_status": "OK",
        "source": "tushare",
    }


def _etf_bar_row(
    *,
    instrument_id: int,
    trade_date: date,
    ts_code: str,
    volume: float = 500_000.0,
) -> dict[str, object]:
    return {
        "instrument_id": instrument_id,
        "trade_date": trade_date,
        "ticker": ts_code,
        "etf_category": "broad_cn",
        "open": 4.0,
        "high": 4.1,
        "low": 3.95,
        "close": 4.05,
        "pre_close": 4.0,
        "volume": volume,
        "amount": volume * 4.0,
        "adj_factor": 1.0,
        "adj_status": "OK",
        "unit_nav": 4.04,
        "accum_nav": 4.04,
        "nav_as_of_date": trade_date,
        "nav_available_date": trade_date,
        "nav_premium_rate": 0.0025,
        "lagged_premium_rate": 0.0025,
        "fund_shares": 1_000_000.0,
        "share_as_of_date": trade_date,
        "share_change_1d": 0.0,
        "est_net_flow_cny": 0.0,
        "settlement_cycle": 1,
        "price_limit_rate": 0.1,
        "source": "tushare",
    }


@pytest.mark.pit
def test_delisting_boundary_retains_observation_and_future_revision_does_not_leak(
    tmp_path: Path,
) -> None:
    store, writer, lake_query = _build_env(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ts_code="000001.SZ",
                ticker="000001",
                name="退市样本",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2020, 1, 1),
                delist_date=date(2026, 1, 15),
                is_active=False,
            ),
            InstrumentMasterRow(
                instrument_id=1_000_002,
                ts_code="000002.SZ",
                ticker="000002",
                name="正常样本",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2020, 1, 1),
                delist_date=None,
                is_active=True,
            ),
        ]
    )
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            [
                _equity_bar_row(
                    instrument_id=1_000_001,
                    trade_date=date(2026, 1, 14),
                    ts_code="000001.SZ",
                    is_suspended=False,
                ),
                _equity_bar_row(
                    instrument_id=1_000_002,
                    trade_date=date(2026, 1, 14),
                    ts_code="000002.SZ",
                    is_suspended=False,
                ),
                _equity_bar_row(
                    instrument_id=1_000_001,
                    trade_date=date(2026, 1, 15),
                    ts_code="000001.SZ",
                    is_suspended=False,
                ),
                _equity_bar_row(
                    instrument_id=1_000_002,
                    trade_date=date(2026, 1, 15),
                    ts_code="000002.SZ",
                    is_suspended=False,
                ),
                # Future day (Jan 16): security 2 suspended; must not leak to Jan 15.
                _equity_bar_row(
                    instrument_id=1_000_002,
                    trade_date=date(2026, 1, 16),
                    ts_code="000002.SZ",
                    is_suspended=True,
                ),
            ]
        ),
        partition_key="2026",
    )

    # Day before delisting: both securities investable
    before = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.post_close(date(2026, 1, 14)),
    )
    assert before["investable"].to_list() == [True, True]

    # Delisting date: security 1 retained (DELISTED); Jan 16 suspension must not leak
    on_delist = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.post_close(date(2026, 1, 15)),
    )
    assert on_delist.select(
        "instrument_id", "investable", "exclusion_reasons"
    ).rows() == [
        (1_000_001, False, ["DELISTED"]),
        (1_000_002, True, []),
    ]

    # Jan 16 PRE_OPEN: Jan 16 bar still hidden; security 2 still investable
    pre_open_16 = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.pre_open(date(2026, 1, 16)),
    )
    assert pre_open_16.filter(pl.col("instrument_id") == 1_000_002)[
        "investable"
    ].to_list() == [True]

    # Jan 16 POST_CLOSE: Jan 16 suspension becomes visible
    post_close_16 = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.post_close(date(2026, 1, 16)),
    )
    assert post_close_16.filter(pl.col("instrument_id") == 1_000_002)[
        "exclusion_reasons"
    ].to_list() == [["SUSPENDED"]]


@pytest.mark.pit
def test_index_intervals_and_future_members_do_not_rewrite_observation_roster(
    tmp_path: Path,
) -> None:
    store, writer, lake_query = _build_env(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ts_code="000001.SZ",
                ticker="000001",
                name="旧成分",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2020, 1, 1),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=1_000_002,
                ts_code="000002.SZ",
                ticker="000002",
                name="新成分",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2020, 1, 1),
                is_active=True,
            ),
        ]
    )
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            [
                _equity_bar_row(instrument_id=iid, trade_date=day, ts_code=code)
                for day in (date(2026, 1, 14), date(2026, 1, 15), date(2026, 1, 16))
                for iid, code in ((1_000_001, "000001.SZ"), (1_000_002, "000002.SZ"))
            ]
        ),
        partition_key="2026",
    )
    # index_weights uses next_pre_open visibility on obs_date:
    # - obs_date=Jan 13 ({1}) visible from PRE_OPEN(Jan 14)
    # - obs_date=Jan 14 ({3}, neither 1 nor 2) visible from PRE_OPEN(Jan 15)
    # - obs_date=Jan 15 ({2}) visible from PRE_OPEN(Jan 16)
    writer.write_partition(
        "idx_constituent_weights_monthly",
        pl.DataFrame(
            {
                "index_code": ["csi300", "csi300", "csi300"],
                "instrument_id": [1_000_001, 1_000_003, 1_000_002],
                "ticker": ["000001.SZ", "000003.SZ", "000002.SZ"],
                "obs_date": [
                    date(2026, 1, 13),
                    date(2026, 1, 14),
                    date(2026, 1, 15),
                ],
                "weight": [0.5, 0.5, 0.5],
            }
        ),
        partition_key="2026",
    )

    day14 = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.post_close(date(2026, 1, 14)),
        index_id="csi300",
    )
    assert day14["investable"].to_list() == [True, False]

    # On Jan 15 POST_CLOSE, Jan 15 obs_date ({2}) is NOT YET visible (next_pre_open);
    # both securities remain in the observation roster with NOT_INDEX_MEMBER.
    boundary = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.post_close(date(2026, 1, 15)),
        index_id="csi300",
    )
    assert boundary["instrument_id"].to_list() == [1_000_001, 1_000_002]
    assert boundary["exclusion_reasons"].to_list() == [
        ["NOT_INDEX_MEMBER"],
        ["NOT_INDEX_MEMBER"],
    ]

    # On Jan 16 PRE_OPEN, Jan 15 obs_date ({2}) becomes visible.
    day16 = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.pre_open(date(2026, 1, 16)),
        index_id="csi300",
    )
    assert day16["investable"].to_list() == [False, True]


@pytest.mark.pit
def test_unknown_status_is_excluded_and_unproven_history_is_rejected(
    tmp_path: Path,
) -> None:
    store, writer, lake_query = _build_env(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ts_code="000001.SZ",
                ticker="000001",
                name="有状态",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2020, 1, 1),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=1_000_002,
                ts_code="000002.SZ",
                ticker="000002",
                name="缺状态",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2020, 1, 1),
                is_active=True,
            ),
        ]
    )
    # Only instrument 1 has trading status bar; instrument 2 must fail closed.
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            [
                _equity_bar_row(
                    instrument_id=1_000_001,
                    trade_date=date(2026, 1, 15),
                    ts_code="000001.SZ",
                    is_suspended=False,
                )
            ]
        ),
        partition_key="2026",
    )

    result = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.post_close(date(2026, 1, 15)),
    )
    assert result["exclusion_reasons"].to_list() == [[], ["TRADING_STATUS_MISSING"]]
    assert result["investable"].to_list() == [True, False]

    master = pl.DataFrame(
        {
            "instrument_id": [1_000_001],
            "list_date": [date(2020, 1, 1)],
            "delist_date": [None],
        },
        schema_overrides={"delist_date": pl.Date},
    )
    status = pl.DataFrame({"instrument_id": [1_000_001], "is_suspended": [False]})

    with pytest.raises(ValueError, match="HISTORY_FIELDS_MISSING"):
        project_historical_universe(
            master.drop("list_date"),
            status,
            clock=QueryClock.post_close(date(2026, 1, 15)),
        )

    with pytest.raises(TypeError, match="QueryClock"):
        project_historical_universe(
            master,
            status,
            clock=cast(Any, date(2026, 1, 15)),
        )


@pytest.mark.pit
def test_master_gap_cannot_silently_remove_a_failed_security(tmp_path: Path) -> None:
    store, writer, lake_query = _build_env(tmp_path)
    # Inactive/delisted security in instrument_master must remain in historical roster
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ts_code="000001.SZ",
                ticker="000001",
                name="已退市标的",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2020, 1, 1),
                delist_date=date(2026, 1, 20),
                is_active=False,
            ),
            InstrumentMasterRow(
                instrument_id=1_000_002,
                ts_code="000002.SZ",
                ticker="000002",
                name="存续标的",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2020, 1, 1),
                delist_date=None,
                is_active=True,
            ),
        ]
    )
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            [
                _equity_bar_row(
                    instrument_id=1_000_001,
                    trade_date=date(2026, 1, 15),
                    ts_code="000001.SZ",
                ),
                _equity_bar_row(
                    instrument_id=1_000_002,
                    trade_date=date(2026, 1, 15),
                    ts_code="000002.SZ",
                ),
            ]
        ),
        partition_key="2026",
    )

    before_delist = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.post_close(date(2026, 1, 15)),
    )
    assert before_delist["instrument_id"].to_list() == [1_000_001, 1_000_002]
    assert before_delist["investable"].to_list() == [True, True]

    # Missing list_date or invalid delist_date <= list_date fails closed
    status = pl.DataFrame(
        {"instrument_id": [1_000_001, 1_000_002], "is_suspended": [False, False]}
    )
    missing_list = pl.DataFrame(
        {
            "instrument_id": [1_000_001, 1_000_002],
            "list_date": [None, date(2020, 1, 1)],
            "delist_date": [None, None],
        },
        schema_overrides={"list_date": pl.Date, "delist_date": pl.Date},
    )
    with pytest.raises(ValueError, match="LISTING_HISTORY_MISSING"):
        project_historical_universe(
            missing_list,
            status,
            clock=QueryClock.post_close(date(2026, 1, 15)),
        )

    invalid_interval = pl.DataFrame(
        {
            "instrument_id": [1_000_001, 1_000_002],
            "list_date": [date(2026, 1, 10), date(2020, 1, 1)],
            "delist_date": [date(2026, 1, 10), None],
        },
        schema_overrides={"list_date": pl.Date, "delist_date": pl.Date},
    )
    with pytest.raises(ValueError, match="LISTING_INTERVAL_INVALID"):
        project_historical_universe(
            invalid_interval,
            status,
            clock=QueryClock.post_close(date(2026, 1, 15)),
        )


@pytest.mark.pit
def test_etf_tracking_change_obeys_effective_and_knowledge_boundaries(
    tmp_path: Path,
) -> None:
    # 1. Direct ETF tracking_index boundary semantics
    status = pl.DataFrame({"instrument_id": [2_000_001], "is_suspended": [False]})
    before_master = pl.DataFrame(
        {
            "instrument_id": [2_000_001],
            "list_date": [date(2020, 1, 1)],
            "delist_date": [None],
            "tracking_index": ["csi300"],
        },
        schema_overrides={"delist_date": pl.Date},
    )
    after_master = before_master.with_columns(pl.lit("csi500").alias("tracking_index"))
    missing_tracking = before_master.with_columns(
        pl.lit(None, dtype=pl.String).alias("tracking_index")
    )

    assert project_historical_universe(
        before_master,
        status,
        clock=QueryClock.post_close(date(2026, 1, 14)),
        index_id="csi300",
    )["investable"].to_list() == [True]
    assert project_historical_universe(
        after_master,
        status,
        clock=QueryClock.post_close(date(2026, 1, 15)),
        index_id="csi300",
    )["exclusion_reasons"].to_list() == [["OTHER_TRACKING_INDEX"]]
    assert project_historical_universe(
        missing_tracking,
        status,
        clock=QueryClock.post_close(date(2026, 1, 15)),
        index_id="csi300",
    )["exclusion_reasons"].to_list() == [["TRACKING_RELATION_MISSING"]]

    with pytest.raises(ValueError, match="TRACKING_RELATION_MISSING"):
        project_historical_universe(
            before_master.drop("tracking_index"),
            status,
            clock=QueryClock.post_close(date(2026, 1, 15)),
            index_id="csi300",
        )

    # 2. Lake-backed ETF universe obeys PRE_OPEN/POST_CLOSE & zero-volume suspension
    store, writer, lake_query = _build_env(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2_000_001,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2012, 5, 28),
                is_active=True,
                etf_category="broad_cn",
            ),
            InstrumentMasterRow(
                instrument_id=2_000_002,
                ts_code="510500.SH",
                ticker="510500",
                name="停牌ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2013, 3, 15),
                is_active=True,
                etf_category="broad_cn",
            ),
        ]
    )
    writer.write_partition(
        "etf_bars_nav_daily",
        pl.DataFrame(
            [
                _etf_bar_row(
                    instrument_id=2_000_001,
                    trade_date=date(2026, 1, 15),
                    ts_code="510300.SH",
                    volume=500_000.0,
                ),
                _etf_bar_row(
                    instrument_id=2_000_002,
                    trade_date=date(2026, 1, 15),
                    ts_code="510500.SH",
                    volume=0.0,
                ),
            ]
        ),
        partition_key="2026",
    )

    # PRE_OPEN(Jan 15): Jan 15 bars not visible yet -> TRADING_STATUS_MISSING
    pre_open = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.pre_open(date(2026, 1, 15)),
        asset_class="etf",
    )
    assert pre_open["exclusion_reasons"].to_list() == [
        ["TRADING_STATUS_MISSING"],
        ["TRADING_STATUS_MISSING"],
    ]

    # POST_CLOSE(Jan 15): 510300 investable, zero-volume 510500 excluded as SUSPENDED
    post_close = project_historical_universe_from_lake(
        lake_query=lake_query,
        reference_store=store,
        clock=QueryClock.post_close(date(2026, 1, 15)),
        asset_class="etf",
    )
    assert post_close.select(
        "instrument_id", "investable", "exclusion_reasons"
    ).rows() == [
        (2_000_001, True, []),
        (2_000_002, False, ["SUSPENDED"]),
    ]
