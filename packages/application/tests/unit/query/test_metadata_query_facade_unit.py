"""Tests for MetadataQueryFacade — 封装 MetadataService，隐藏 SecurityQuery."""

from __future__ import annotations

from unittest.mock import MagicMock

import polars as pl
from ditto_application.queries.metadata import MetadataQueryFacade


def test_list_industries_passes_through_optional_source() -> None:
    service = MagicMock()
    service.instrument.find_industries.return_value = pl.DataFrame()
    facade = MetadataQueryFacade(metadata_service=service)

    facade.list_industries(industry_level="L3", source="sw")

    service.instrument.find_industries.assert_called_once_with(
        clock=None, source="sw", level="L3"
    )
    facade.list_industries()
    service.instrument.find_industries.assert_called_with(
        clock=None, source="sw", level=None
    )


class TestMetadataQueryFacadeGetInstrument:
    """MetadataQueryFacade.get_instrument — 委托到 MetadataService.instrument."""

    def test_returns_dict_when_found(self) -> None:
        service = MagicMock()
        service.instrument.get_instrument.return_value = {
            "instrument_id": 1,
            "ticker": "000001",
        }
        facade = MetadataQueryFacade(metadata_service=service)

        result = facade.get_instrument(1)

        assert result == {"instrument_id": 1, "ticker": "000001"}
        service.instrument.get_instrument.assert_called_once_with(1)

    def test_returns_none_when_not_found(self) -> None:
        service = MagicMock()
        service.instrument.get_instrument.return_value = None
        facade = MetadataQueryFacade(metadata_service=service)

        result = facade.get_instrument(999)

        assert result is None


class TestMetadataQueryFacadeFindSecurities:
    """MetadataQueryFacade.find_securities — 内部构造 SecurityQuery 参数."""

    def test_passes_keyword_args_to_service(self) -> None:
        service = MagicMock(spec=["find_securities"])
        service.find_securities.return_value = pl.DataFrame({"instrument_id": [1]})
        facade = MetadataQueryFacade(metadata_service=service)

        result = facade.find_securities(
            instrument_ids=[1],
            asset_class="stock",
            exchange="SSE",
            is_active=True,
            source_tickers=["000001.SZ"],
        )

        assert len(result) == 1
        service.find_securities.assert_called_once_with(
            instrument_ids=[1],
            source_tickers=["000001.SZ"],
            asset_class="stock",
            exchange="SSE",
            is_active=True,
            search=None,
            asof=None,
        )

    def test_default_is_active_true(self) -> None:
        service = MagicMock(spec=["find_securities"])
        service.find_securities.return_value = pl.DataFrame()
        facade = MetadataQueryFacade(metadata_service=service)

        facade.find_securities()

        service.find_securities.assert_called_once_with(
            instrument_ids=None,
            source_tickers=None,
            asset_class=None,
            exchange=None,
            is_active=True,
            search=None,
            asof=None,
        )


class TestMetadataQueryFacadeResolveInstrumentIdentifier:
    """MetadataQueryFacade.resolve_instrument_identifier — 返回 int | None."""

    def test_returns_int_when_found(self) -> None:
        service = MagicMock()
        # Service.instrument returns InstrumentId (NewType of int)
        service.instrument.resolve_instrument_identifier.return_value = 42
        facade = MetadataQueryFacade(metadata_service=service)

        result = facade.resolve_instrument_identifier(
            ticker="000001",
            source="tushare",
        )

        assert result == 42
        assert isinstance(result, int)

    def test_returns_none_when_not_found(self) -> None:
        service = MagicMock()
        service.instrument.resolve_instrument_identifier.return_value = None
        facade = MetadataQueryFacade(metadata_service=service)

        result = facade.resolve_instrument_identifier(
            ticker="999999",
            source="tushare",
        )

        assert result is None


class TestMetadataQueryFacadeResolveSourceTicker:
    """MetadataQueryFacade.resolve_source_ticker — 委托到 MetadataService.instrument."""

    def test_delegates_to_service(self) -> None:
        service = MagicMock()
        service.find_securities.return_value = pl.DataFrame(
            {"instrument_id": [1001], "ticker": ["000001"], "ts_code": ["000001.SZ"]}
        )
        service.instrument.resolve_source_ticker.return_value = "000001.SZ"
        facade = MetadataQueryFacade(metadata_service=service)

        result = facade.resolve_source_ticker(
            ticker="000001",
            asset_class="stock",
            source="tushare",
        )

        assert result == "000001.SZ"
        service.instrument.resolve_source_ticker.assert_called_once_with(
            1001,
            source="tushare",
        )


class TestMetadataQueryFacadeCalendar:
    """MetadataQueryFacade — 交易日历方法."""

    def test_is_trading_day(self) -> None:
        service = MagicMock(spec=["is_trading_day"])
        service.is_trading_day.return_value = True
        facade = MetadataQueryFacade(metadata_service=service)

        result = facade.is_trading_day("2024-01-02")

        assert result is True
        service.is_trading_day.assert_called_once_with("2024-01-02")

    def test_get_last_trading_day(self) -> None:
        service = MagicMock(spec=["get_last_trading_day"])
        service.get_last_trading_day.return_value = "2024-01-02"
        facade = MetadataQueryFacade(metadata_service=service)

        # Fail-closed without explicit asof or lake_market (never wall-clock today)
        assert facade.get_last_trading_day() is None

        result = facade.get_last_trading_day(asof="2024-01-02")

        assert result == "2024-01-02"
        service.get_last_trading_day.assert_called_once_with("2024-01-02")

    def test_get_last_trading_day_returns_none(self) -> None:
        service = MagicMock(spec=["get_last_trading_day"])
        service.get_last_trading_day.return_value = None
        facade = MetadataQueryFacade(metadata_service=service)

        result = facade.get_last_trading_day()

        assert result is None
