"""Stream 3 behavioral coverage tests for MetadataQueryFacade and MarketQueryFacade."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.market import MarketQueryFacade, _parse_optional_date
from ditto_application.queries.metadata import MetadataQueryFacade, _standard_to_ts_code
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, TaxonomySectorRow
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_etf_bars,
)


def _mock_market_service() -> MagicMock:
    service = MagicMock(
        spec=[
            "get_stock_bars",
            "get_etf_bars",
            "get_index_bars",
            "get_fx_commodity_bars",
            "get_limit_list",
            "get_fund_share",
        ]
    )
    service.get_stock_bars.return_value = pl.DataFrame(
        {"trade_date": [date(2026, 6, 2)], "close": [10.0]}
    )
    service.get_etf_bars.return_value = pl.DataFrame(
        {"trade_date": [date(2026, 6, 2)], "close": [4.2]}
    )
    service.get_index_bars.return_value = pl.DataFrame(
        {"trade_date": [date(2026, 6, 2)], "close": [3500.0]}
    )
    service.get_fx_commodity_bars.return_value = pl.DataFrame(
        {"trade_date": [date(2026, 6, 2)], "close": [7.2]}
    )
    service.get_limit_list.return_value = pl.DataFrame(
        {"trade_date": [date(2026, 6, 2)], "instrument_id": [1_000_001]}
    )
    service.get_fund_share.return_value = pl.DataFrame(
        {"trade_date": [date(2026, 6, 2)], "instrument_id": [2_000_001]}
    )
    return service


# ---------------------------------------------------------------------------
# MetadataQueryFacade
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_metadata_list_industries_filters_and_service_enrichment() -> None:
    service = MagicMock()
    service.instrument.find_industries.return_value = pl.DataFrame()
    facade = MetadataQueryFacade(metadata_service=service)

    assert facade.list_industries(source="citic").is_empty()
    assert facade.list_industries(industry_level="L4").is_empty()
    assert facade.list_industries(is_active=False).is_empty()
    service.instrument.find_industries.assert_not_called()
    assert facade.list_industries().is_empty()

    service.instrument.find_industries.return_value = pl.DataFrame(
        {"industry_id": ["801780.SI"], "industry_name": ["银行"]}
    )
    enriched = facade.list_industries(industry_level="L2", source="sw")
    assert enriched.to_dicts() == [
        {
            "industry_id": "801780.SI",
            "industry_name": "银行",
            "industry_level": "L2",
            "parent_id": None,
            "source": "sw",
            "is_active": 1,
        }
    ]
    assert facade.list_industries()["industry_level"].to_list() == ["L1"]


@pytest.mark.unit
def test_metadata_list_industries_from_lake_variants(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="meta_ind")
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 25), date(2026, 6, 10))
    service = MagicMock()
    facade = MetadataQueryFacade(metadata_service=service, lake_market=fx.lake_market)

    no_lake_facade = MetadataQueryFacade(metadata_service=service, lake_market=None)
    assert no_lake_facade._list_industries_from_lake(
        industry_level=None, clock=None
    ).is_empty()
    assert facade.list_industries().is_empty()
    assert facade.list_industries(
        clock=QueryClock.post_close(date(2026, 6, 2))
    ).is_empty()

    fx.reference_store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_pit",
                sector_code="801780.SI",
                sector_name="银行",
                level=1,
            ),
            TaxonomySectorRow(
                taxonomy="sw_pit",
                sector_code="801010.SI",
                sector_name="农林牧渔",
                level=1,
            ),
        ]
    )
    fx.writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit", "sw_pit", "sw_pit"],
                "instrument_id": [1_000_001, 1_000_002, 1_000_003],
                "l1_code": ["801780.SI", "801010.SI", "801780.SI"],
                "raw_effective_from": [date(2020, 1, 1)] * 3,
                "effective_from": [date(2020, 1, 1)] * 3,
                "effective_to": [date(9999, 12, 31)] * 3,
                "available_date": [date(2020, 1, 1)] * 3,
            }
        ),
    )
    from_lake = facade.list_industries(
        industry_level="L1",
        clock=QueryClock.post_close(date(2026, 6, 2)),
    )
    assert from_lake["industry_id"].to_list() == ["801010.SI", "801780.SI"]
    assert from_lake["industry_name"].to_list() == ["农林牧渔", "银行"]

    mock_lake = MagicMock(spec=LakeMarketReader)
    mock_lake.resolve_clock.return_value = QueryClock.post_close(date(2026, 6, 2))
    mock_lake.reference_store = MagicMock()
    mock_lake.reference_store.list_taxonomy_sectors.return_value = []
    mock_lake.query_dataset.return_value = pl.DataFrame({"l1_code": ["801150.SI"]})
    l1_facade = MetadataQueryFacade(metadata_service=service, lake_market=mock_lake)
    l1_df = l1_facade.list_industries()
    assert l1_df["industry_id"].to_list() == ["801150.SI"]

    mock_lake.query_dataset.return_value = pl.DataFrame({"unrelated": ["x"]})
    assert l1_facade.list_industries().is_empty()


@pytest.mark.unit
def test_metadata_names_st_status_etf_wrappers_and_source_tickers() -> None:
    service = MagicMock()
    service.instrument.get_stock_names.return_value = {1_000_001: "平安银行"}
    service.instrument.get_instrument.return_value = {"instrument_id": 1_000_001}
    service.instrument.get_st_status_batch.return_value = {
        1_000_001: False,
        1_000_002: True,
    }
    service.instrument.get_source_ticker.return_value = "000001.SZ"
    service.instrument.list_etf_reference_snapshots.return_value = [
        {"snapshot_id": "snap-1"}
    ]
    service.instrument.find_etf_reference.return_value = pl.DataFrame()
    facade = MetadataQueryFacade(metadata_service=service)

    assert facade.get_instrument(1_000_001) == {"instrument_id": 1_000_001}
    assert facade.list_etf_reference_snapshots(cutoff="2026-06-02T08:00:00Z") == [
        "snap-1"
    ]
    assert (
        facade.list_etf_candidates(
            asof="2026-06-02",
            cutoff="2026-06-02T08:00:00Z",
            source_snapshot_id="snap-1",
        )
        == []
    )
    assert facade.get_stock_names(
        [1_000_001], asof="2026-06-02", cutoff="2026-06-02T08:00:00Z"
    ) == {1_000_001: "平安银行"}

    explicit_clock = QueryClock.pre_open(date(2026, 6, 2))
    res_clock = facade.get_st_status([1_000_001, 1_000_002], clock=explicit_clock)
    assert res_clock == {1_000_001: {"is_st": False}, 1_000_002: {"is_st": True}}
    assert (
        service.instrument.get_st_status_batch.call_args.kwargs["clock"]
        == explicit_clock
    )

    facade.get_st_status([1_000_001], cutoff="2026-06-02T08:00:00Z")
    assert service.instrument.get_st_status_batch.call_args.kwargs[
        "clock"
    ] == QueryClock.post_close(date(2026, 6, 2))

    facade.get_st_status([1_000_001], asof="2026-06-02T00:00:00Z")
    assert service.instrument.get_st_status_batch.call_args.kwargs[
        "clock"
    ] == QueryClock.post_close(date(2026, 6, 2))

    facade.get_st_status([1_000_001])
    assert service.instrument.get_st_status_batch.call_args.kwargs["clock"] is None

    assert (
        facade.get_source_ticker(1_000_001, source="tushare", asof="2026-06-02")
        == "000001.SZ"
    )
    assert facade.get_source_tickers(1_000_001, asofs=None) == {}
    assert facade.get_source_tickers(
        1_000_001, asofs=["2026-06-01", "2026-06-02"], cutoff="2026-06-02T08:00:00Z"
    ) == {"2026-06-01": "000001.SZ", "2026-06-02": "000001.SZ"}


@pytest.mark.unit
def test_metadata_identifier_resolution_and_standard_ticker_conversion() -> None:
    assert _standard_to_ts_code("600001.XSHG") == "600001.SH"
    assert _standard_to_ts_code("000001.XSHE") == "000001.SZ"
    assert _standard_to_ts_code("920001.XBSE") == "920001.BJ"
    assert _standard_to_ts_code("600001.SH") == "600001.SH"

    service = MagicMock()
    service.instrument.get_instrument.side_effect = lambda iid: (
        {"instrument_id": 1_000_001, "asset_class": "stock"}
        if iid == 1_000_001
        else None
    )
    facade = MetadataQueryFacade(metadata_service=service)

    assert facade.resolve_instrument_identifier() is None
    assert (
        facade.resolve_instrument_identifier(
            instrument_id=1_000_001, asset_class="stock"
        )
        == 1_000_001
    )
    assert (
        facade.resolve_instrument_identifier(instrument_id=1_000_001, asset_class="etf")
        is None
    )
    assert facade.resolve_instrument_identifier(instrument_id=9_999_999) is None

    service.instrument.resolve_instrument_id.return_value = 1_000_001
    assert (
        facade.resolve_instrument_identifier(standard_ticker=" 600001.SH ") == 1_000_001
    )

    service.instrument.resolve_instrument_id.side_effect = [None, 1_000_001]
    assert (
        facade.resolve_instrument_identifier(
            standard_ticker="600001.XSHG", asset_class="stock"
        )
        == 1_000_001
    )

    service.instrument.resolve_instrument_id.side_effect = None
    service.instrument.resolve_instrument_id.return_value = None
    service.instrument.resolve_instrument_identifier.return_value = 1_000_001
    assert (
        facade.resolve_instrument_identifier(standard_ticker="600001.SH") == 1_000_001
    )

    service.instrument.resolve_instrument_identifier.return_value = None
    assert (
        facade.resolve_instrument_identifier(
            standard_ticker="999999.SH", asset_class="stock"
        )
        is None
    )
    assert facade.resolve_instrument_identifier(standard_ticker="999999.SH") is None

    # Plain ticker: exact match, non-exact fallback with asset_class, and None class
    service.find_securities.return_value = pl.DataFrame(
        {"instrument_id": [1_000_002], "ticker": ["600002"], "ts_code": ["600002.SH"]}
    )
    assert facade.resolve_instrument_identifier(ticker="600002") == 1_000_002
    service.instrument.resolve_instrument_identifier.return_value = 1_000_001
    assert (
        facade.resolve_instrument_identifier(ticker="600001", asset_class="stock")
        == 1_000_001
    )
    assert facade.resolve_instrument_identifier(ticker="600001") == 1_000_001


@pytest.mark.unit
def test_metadata_resolve_source_ticker_calendar_and_summary(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="meta_cal")
    service = MagicMock()
    service.find_securities.return_value = pl.DataFrame()
    service.instrument.resolve_instrument_identifier.return_value = None
    service.instrument.get_instrument.return_value = None
    service.is_trading_day.return_value = True
    facade = MetadataQueryFacade(metadata_service=service, lake_market=fx.lake_market)

    assert facade.is_trading_day("2026-06-02") is True
    with pytest.raises(AppQueryError, match="unable to resolve"):
        facade.resolve_source_ticker(ticker="UNKNOWN")

    service.instrument.get_instrument.return_value = {
        "instrument_id": 1_000_001,
        "asset_class": "stock",
    }
    service.instrument.resolve_source_ticker.return_value = None
    with pytest.raises(AppQueryError, match="no source_ticker registered"):
        facade.resolve_source_ticker(instrument_id=1_000_001)

    service.instrument.resolve_source_ticker.return_value = "600001.SH"
    assert facade.resolve_source_ticker(instrument_id=1_000_001) == "600001.SH"

    service.calendar.list_calendar_range.return_value = pl.DataFrame(
        schema={"trade_date": pl.String, "is_open": pl.Boolean}
    )
    assert facade.calendar_status("2026-06-02") == "missing"

    service.calendar.list_calendar_range.return_value = pl.DataFrame(
        {"trade_date": ["2026-06-02"], "is_open": [None]}
    )
    assert facade.calendar_status("2026-06-02") == "missing"

    service.calendar.list_calendar_range.return_value = pl.DataFrame(
        {"trade_date": ["2026-06-02"], "is_open": [True]}
    )
    assert facade.calendar_status("2026-06-02") == "open"

    service.calendar.list_calendar_range.return_value = pl.DataFrame(
        {"trade_date": ["2026-06-06"], "is_open": [False]}
    )
    assert facade.calendar_status("2026-06-06") == "closed"

    service.calendar.list_calendar_range.return_value = pl.DataFrame(
        {"trade_date": ["2026-06-05", "2026-06-06"], "is_open": [True, False]}
    )
    open_only = facade.list_calendar_range(
        start="2026-06-05", end="2026-06-06", only_open=True
    )
    assert open_only["trade_date"].to_list() == ["2026-06-05"]

    service.calendar.previous_session_or_gap.return_value = (date(2026, 6, 1), False)
    assert facade.previous_session_or_gap(date(2026, 6, 2)) == (date(2026, 6, 1), False)
    service.list_trading_days.return_value = ["2026-06-01", "2026-06-02"]
    assert facade.list_trading_days("2026-06-01", "2026-06-02") == [
        "2026-06-01",
        "2026-06-02",
    ]


@pytest.mark.unit
def test_metadata_last_trading_day_and_summarize_instruments(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="meta_ltd")
    service = MagicMock()
    service.get_last_trading_day.return_value = "2026-06-04"
    facade = MetadataQueryFacade(metadata_service=service, lake_market=fx.lake_market)
    no_lake = MetadataQueryFacade(metadata_service=service, lake_market=None)

    assert no_lake.get_last_trading_day() is None
    assert no_lake.get_last_trading_day(asof="2026-06-04") == "2026-06-04"
    assert facade.get_last_trading_day() is None

    seed_weekday_calendar(fx.reference_store, date(2026, 6, 1), date(2026, 6, 5))
    assert facade.get_last_trading_day() == "2026-06-05"

    mock_lake = MagicMock(spec=LakeMarketReader)
    mock_lake.latest_business_date.return_value = date(2026, 6, 4)
    wm_facade = MetadataQueryFacade(metadata_service=service, lake_market=mock_lake)
    assert wm_facade.get_last_trading_day() == "2026-06-04"

    service.instrument.exchange_counts.return_value = {"SSE": 2, "SZSE": 3}
    assert facade.summarize_instruments(asset_class="stock") == (
        5,
        {"SSE": 2, "SZSE": 3},
    )

    service.find_securities.return_value = pl.DataFrame(
        {"instrument_id": [1, 2, 3], "exchange": ["SSE", "SSE", None]}
    )
    assert facade.summarize_instruments(exchange="SSE") == (3, {"SSE": 2})

    service.find_securities.return_value = pl.DataFrame()
    assert facade.summarize_instruments(exchange="BSE") == (0, {})


# ---------------------------------------------------------------------------
# MarketQueryFacade
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_market_parse_date_and_bar_routing_and_error_wrapping(tmp_path: Path) -> None:
    assert _parse_optional_date(None) is None
    assert _parse_optional_date(date(2026, 6, 2)) == date(2026, 6, 2)
    assert _parse_optional_date("2026-06-02T15:00:00Z") == date(2026, 6, 2)

    fx = build_lake_fixture(tmp_path, name="mkt_route")
    seed_instruments(
        fx.reference_store,
        [3_000_001],
        asset_class="index",
        ts_codes={3_000_001: "000300.SH"},
    )
    seed_instruments(
        fx.reference_store,
        [2_000_001],
        asset_class="etf",
        ts_codes={2_000_001: "510300.SH"},
    )
    seed_instruments(
        fx.reference_store,
        [1_000_001],
        asset_class="stock",
        ts_codes={1_000_001: "600001.SH"},
    )
    service = _mock_market_service()
    facade = MarketQueryFacade(market_service=service, lake_market=fx.lake_market)

    with pytest.raises(AppQueryError, match="adj must be one of"):
        facade.find_bars(instrument_ids=[1_000_001], adj="invalid")

    assert len(facade.list_bars(instrument_ids=[1_000_001], limit=1)) == 1

    facade.find_bars(
        instrument_ids=[3_000_001],
        start="2026-06-01",
        end="2026-06-02",
        asset_class="index",
    )
    service.get_index_bars.assert_called_once_with(
        clock=None,
        index_codes=["000300.SH"],
        start="2026-06-01",
        end="2026-06-02",
    )

    facade.find_bars(instrument_ids=None, asset_class="fx")
    facade.find_bars(instrument_ids=[5_999_999], asset_class="commodity")
    assert service.get_fx_commodity_bars.call_count == 2

    facade.find_bars(instrument_ids=[2_000_001])
    service.get_etf_bars.assert_called_once()

    facade.find_bars(instrument_ids=[1_000_001, 2_000_001])
    no_lake_facade = MarketQueryFacade(market_service=service, lake_market=None)
    no_lake_facade.find_bars(instrument_ids=[1_000_001, 1_000_002])
    no_lake_facade.find_bars(instrument_ids=[42])
    no_lake_facade.find_bars(instrument_ids=None, market_wide=True)

    service.get_stock_bars.side_effect = ValueError("bad clock")
    with pytest.raises(AppQueryError, match="bad clock"):
        facade.find_bars(instrument_ids=[1_000_001], asset_class="stock")


@pytest.mark.unit
def test_market_maturity_gates_status_limits_adj_and_global_indices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _mock_market_service()
    facade = MarketQueryFacade(market_service=service)

    facade.assert_bars_allowed(
        asset_class="stock", instrument_id=1_000_001, allow_experimental_data=False
    )
    with pytest.raises(AppQueryError, match="Unsupported market bars asset_class"):
        facade.assert_bars_allowed(
            asset_class="crypto",
            instrument_id=1_000_001,
            allow_experimental_data=False,
        )

    facade.assert_adjustment_allowed(allow_experimental_data=False)
    with pytest.raises(AppQueryError, match="requires experimental dataset maturity"):
        facade.assert_adjustment_allowed(
            allow_experimental_data=False, datasets=("limit_list",)
        )

    with pytest.raises(AppQueryError, match="limit_list"):
        facade.get_limit_list("2026-06-01", "2026-06-02")
    assert (
        len(
            facade.get_limit_list(
                "2026-06-01", "2026-06-02", allow_experimental_data=True
            )
        )
        == 1
    )

    with pytest.raises(AppQueryError, match="fund_share"):
        facade.get_fund_share("2026-06-01", "2026-06-02")
    assert (
        len(
            facade.get_fund_share(
                "2026-06-01", "2026-06-02", allow_experimental_data=True
            )
        )
        == 1
    )

    with pytest.raises(AppQueryError, match="stock-limit query"):
        facade.get_stock_limits(start="2026-06-01", end="2026-06-02")

    service.get_stock_bars.return_value = pl.DataFrame(
        {
            "instrument_id": [1_000_001],
            "trade_date": [date(2026, 6, 2)],
            "ts_code": ["600001.SH"],
            "is_suspended": [False],
            "is_st": [True],
            "adj_factor": [1.25],
            "adj_status": ["OK"],
            "up_limit": [11.0],
            "down_limit": [9.0],
            "limit_rule": ["10pct"],
            "extra": [99],
        }
    )
    assert (
        "is_st" in facade.get_stock_status(start="2026-06-01", end="2026-06-02").columns
    )
    assert (
        "adj_factor"
        in facade.get_adj_factors(start="2026-06-01", end="2026-06-02").columns
    )
    assert (
        "up_limit"
        in facade.get_stock_limits(
            start="2026-06-01", end="2026-06-02", allow_experimental_data=True
        ).columns
    )

    service.get_stock_bars.return_value = pl.DataFrame({"other": [1]})
    assert facade.get_stock_status(start="2026-06-01", end="2026-06-02").columns == [
        "other"
    ]
    assert facade.get_adj_factors(start="2026-06-01", end="2026-06-02").columns == [
        "other"
    ]
    assert facade.get_stock_limits(
        start="2026-06-01", end="2026-06-02", allow_experimental_data=True
    ).columns == ["other"]

    service.get_index_bars.return_value = pl.DataFrame()
    assert facade.get_global_index_bars("2026-06-01", "2026-06-02").is_empty()
    service.get_index_bars.return_value = pl.DataFrame({"index_code": ["SPX"]})
    assert facade.get_global_index_bars("2026-06-01", "2026-06-02").height == 1
    service.get_index_bars.return_value = pl.DataFrame(
        {"index_code": ["000300.SH", "IXIC", "HSI"], "market": ["CN", "US", "HK"]}
    )
    assert facade.get_global_index_bars("2026-06-01", "2026-06-02")[
        "index_code"
    ].to_list() == ["IXIC", "HSI"]

    monkeypatch.setattr(
        "ditto_application.queries.market.blocked_catalog_datasets",
        lambda dataset_ids, *, allow_experimental_data=False: (
            tuple(f"{d}=experimental" for d in dataset_ids)
            if not allow_experimental_data
            else ()
        ),
    )
    with pytest.raises(AppQueryError, match="market bars query requires"):
        facade.find_bars(instrument_ids=[1_000_001], asset_class="stock")
    with pytest.raises(AppQueryError, match="stock_status query requires"):
        facade.get_stock_status(start="2026-06-01", end="2026-06-02")
    with pytest.raises(AppQueryError, match="adjustment-factor query requires"):
        facade.get_adj_factors(start="2026-06-01", end="2026-06-02")
    with pytest.raises(AppQueryError, match="index-weight query requires"):
        facade.get_index_weights(index_id="000300.SH", as_of_date="2026-06-02")


@pytest.mark.unit
def test_market_preflight_constituents_weights_overlays_and_etf_nav(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="mkt_full")
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 25), date(2026, 6, 10))
    fx.reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=3_000_001,
                ts_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            )
        ]
    )
    fx.writer.write_partition(
        "idx_constituent_weight_monthly",
        pl.DataFrame(
            {
                "index_instrument_id": [3_000_001, 3_000_001],
                "obs_date": [date(2026, 6, 1), date(2026, 6, 1)],
                "available_date": [date(2026, 6, 2), date(2026, 6, 2)],
                "instrument_id": [1_000_001, 1_000_002],
                "weight": [60.0, 40.0],
            }
        ),
        partition_key="2026",
    )
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [2_000_001],
                "ticker": ["510300.SH"],
                "trade_date": [date(2026, 6, 2)],
                "close": [4.2],
                "unit_nav": [4.18],
                "nav_as_of_date": [date(2026, 6, 2)],
                "nav_available_date": [date(2026, 6, 2)],
            }
        ),
    )

    service = _mock_market_service()
    facade = MarketQueryFacade(market_service=service, lake_market=fx.lake_market)

    service.get_stock_bars.return_value = pl.DataFrame(
        {
            "instrument_id": [1_000_001, 1_000_001, 1_000_002],
            "trade_date": [date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 2)],
            "adj_factor": [None, 1.0, None],
            "up_limit": [11.0, 8.0, 11.0],
            "down_limit": [9.0, 10.0, 9.0],
            "is_suspended": [False, False, True],
        }
    )
    report = facade.preflight(
        tmp_path, "2026-06-01", "2026-06-02", trading_from="2026-06-02"
    )
    assert report["input_rows"] == 3
    assert report["missing_adj_factor"] == {
        "count": 2,
        "top": [
            {"instrument_id": 1_000_001, "count": 1},
            {"instrument_id": 1_000_002, "count": 1},
        ],
    }
    assert report["invalid_limits"] == {
        "count": 1,
        "top": [{"instrument_id": 1_000_001, "count": 1}],
    }
    assert report["suspended_rows"] == {
        "count": 1,
        "top": [{"instrument_id": 1_000_002, "count": 1}],
    }

    service.get_stock_bars.return_value = pl.DataFrame()
    empty_report = facade.preflight(tmp_path, "2026-06-01", "2026-06-02")
    assert empty_report["missing_adj_factor"] == {"count": 0, "top": []}

    assert facade.get_constituents(3_999_999, as_of_date="2026-06-02").is_empty()
    basket = facade.get_constituents(3_000_001, as_of_date="2026-06-02")
    assert basket["instrument_id"].to_list() == [1_000_001, 1_000_002]
    assert (
        facade.get_index_weights(
            index_id="000300.SH", clock=QueryClock.post_close(date(2026, 6, 2))
        ).height
        == 2
    )

    no_lake = MarketQueryFacade(market_service=service, lake_market=None)
    with pytest.raises(AppQueryError, match="lake_market reader is not configured"):
        no_lake.get_index_weights(index_id="000300.SH", as_of_date="2026-06-02")
    with pytest.raises(AppQueryError, match="requires clock or as_of_date"):
        facade.get_index_weights(index_id="000300.SH")
    with pytest.raises(AppQueryError, match="as_of_date must be ISO"):
        facade.get_index_weights(index_id="000300.SH", as_of_date="bad-date")

    bad_lake = MagicMock(spec=LakeMarketReader)
    bad_lake.query_dataset.side_effect = ValueError("corrupt weights")
    bad_facade = MarketQueryFacade(market_service=service, lake_market=bad_lake)
    with pytest.raises(AppQueryError, match="corrupt weights"):
        bad_facade.get_index_weights(index_id="000300.SH", as_of_date="2026-06-02")

    with pytest.raises(AppQueryError, match="unsupported overlays"):
        facade.indicator_series(instrument_id=1_000_001, include={"unknown_overlay"})
    service.get_stock_bars.return_value = pl.DataFrame()
    assert facade.indicator_series(instrument_id=1_000_001, ma_windows=(2,)).is_empty()

    service.get_stock_bars.return_value = pl.DataFrame(
        {
            "trade_date": [
                date(2026, 6, 1),
                date(2026, 6, 2),
                date(2026, 6, 3),
                date(2026, 6, 4),
            ],
            "high": [10.5, 11.0, 11.5, 12.0],
            "low": [9.5, 10.0, 10.5, 11.0],
            "close": [10.0, 10.5, 11.0, 11.5],
        }
    )
    ind_df = facade.indicator_series(
        instrument_id=1_000_001, ma_windows=(2,), include={"ma"}
    )
    assert ind_df.columns == ["trade_date", "ma_2"]
    assert ind_df.height == 4

    nav_df = facade.get_etf_nav(
        instrument_id=2_000_001,
        start="2026-06-01",
        end="2026-06-05",
        clock=QueryClock.pre_open(date(2026, 6, 3)),
    )
    assert nav_df.height == 1
    nav_display = facade.get_etf_nav_display(
        instrument_id=2_000_001,
        cutoff=datetime(2026, 6, 3, 8, 0, tzinfo=UTC),
    )
    assert nav_display.rows.height == 1
