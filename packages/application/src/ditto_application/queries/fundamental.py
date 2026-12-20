"""Fundamental query facade — Data Layer v2 + QueryClock fundamental reads."""

from __future__ import annotations

from datetime import date

import polars as pl
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError
from ditto_application.queries._financial_history import read_financial_history
from ditto_application.queries._maturity_gate import assert_query_datasets_allowed
from ditto_application.queries.financial_indicators import financial_indicators_as_of

__all__ = ["FundamentalQueryFacade"]

_BALANCE_SHEET_DATASET = "balance_sheet"
_INCOME_STATEMENT_DATASET = "income_statement"
_CASH_FLOW_DATASET = "cash_flow"
_DIVIDEND_DATASET = "dividend"
_CORPORATE_ACTIONS_DATASET = "corporate_actions"
_FINANCIAL_INDICATOR_DATASET = "fina_indicator"
_EARNINGS_EXPRESS_DATASET = "earnings_express"
_EARNINGS_FORECAST_DATASET = "earnings_forecast"


class FundamentalQueryFacade:
    """
    Fundamental 域查询 facade (Data Layer v2).

    基于 ``FundamentalStore`` 与 ``LakeMarketReader`` 读取
    ``equity_financial_ttm`` / ``equity_financial_raw`` /
    ``equity_earnings_events`` / ``ref_dividend``。
    """

    def __init__(
        self,
        fundamental_store: FundamentalStore,
        *,
        lake_market: LakeMarketReader | None = None,
    ) -> None:
        self._service = fundamental_store
        self._lake_market = lake_market

    def get_balance_sheet(
        self,
        instrument_id: int,
        as_of_date: date,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame | None:
        """查询 PIT 合并资产负债表（``equity_financial_raw``）。"""
        self._assert_dataset_allowed(
            _BALANCE_SHEET_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._statement(
            _BALANCE_SHEET_DATASET,
            instrument_id,
            clock or QueryClock.post_close(as_of_date),
        )

    def get_income_statement(
        self,
        instrument_id: int,
        as_of_date: date,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame | None:
        """查询 PIT 合并利润表（``equity_financial_raw``）。"""
        self._assert_dataset_allowed(
            _INCOME_STATEMENT_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._statement(
            _INCOME_STATEMENT_DATASET,
            instrument_id,
            clock or QueryClock.post_close(as_of_date),
        )

    def get_cash_flow(
        self,
        instrument_id: int,
        as_of_date: date,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame | None:
        """查询 PIT 合并现金流量表（``equity_financial_raw``）。"""
        self._assert_dataset_allowed(
            _CASH_FLOW_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._statement(
            _CASH_FLOW_DATASET,
            instrument_id,
            clock or QueryClock.post_close(as_of_date),
        )

    def _statement(
        self,
        dataset: str,
        instrument_id: int,
        clock: QueryClock,
    ) -> pl.DataFrame | None:
        if self._lake_market is not None:
            return read_financial_history(
                self._lake_market, dataset, instrument_id, clock
            )
        stmt_map = {
            _BALANCE_SHEET_DATASET: "balance",
            _INCOME_STATEMENT_DATASET: "income",
            _CASH_FLOW_DATASET: "cashflow",
        }
        df = self._service.get_financial_raw(
            clock=clock,
            statement_type=stmt_map.get(dataset, dataset),
            instrument_ids=[instrument_id],
        )
        return None if df.is_empty() else df

    def get_dividend(
        self,
        instrument_id: int,
        as_of_date: date,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame | None:
        """查询 PIT 股息分红数据（``ref_dividend``）。"""
        self._assert_dataset_allowed(
            _DIVIDEND_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        effective_clock = clock or QueryClock.post_close(as_of_date)
        df = self._service.get_dividend(
            clock=effective_clock,
            instrument_ids=[instrument_id],
            end=as_of_date,
            include_raw_stages=True,
        )
        return None if df.is_empty() else df

    def list_corporate_actions(
        self,
        instrument_id: int,
        start_date: date,
        end_date: date,
        as_of_date: date | None = None,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询 PIT 公司行动/分红送转数据（``ref_dividend``）。"""
        self._assert_dataset_allowed(
            _CORPORATE_ACTIONS_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        effective_clock = (
            clock
            if clock is not None
            else (QueryClock.post_close(as_of_date) if as_of_date is not None else None)
        )
        return self._service.get_dividend(
            clock=effective_clock,
            instrument_ids=[instrument_id],
            start=start_date,
            end=end_date,
            include_raw_stages=True,
        )

    def get_fina_indicator(
        self,
        instrument_id: int,
        start: str,
        end: str,
        as_of: str | None = None,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询 PIT 单季与 TTM 财务指标（``equity_financial_ttm``）。"""
        self._assert_dataset_allowed(
            _FINANCIAL_INDICATOR_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        effective_clock = (
            clock
            if clock is not None
            else (
                QueryClock.post_close(date.fromisoformat(as_of[:10]))
                if as_of is not None
                else None
            )
        )
        if effective_clock is not None and self._lake_market is not None:
            try:
                return financial_indicators_as_of(
                    self._lake_market,
                    clock=effective_clock,
                    instrument_ids=[instrument_id],
                    start=date.fromisoformat(start[:10]),
                    end=date.fromisoformat(end[:10]),
                )
            except ValueError as error:
                raise AppQueryError(str(error)) from error
        return self._service.get_financial_ttm(
            clock=effective_clock,
            instrument_ids=[instrument_id],
            start=start,
            end=end,
        )

    def get_earnings_express(
        self,
        source_ticker: str,
        start: str,
        end: str,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """逐标的业绩快报窗口读（``equity_earnings_events``）。"""
        self._assert_dataset_allowed(
            _EARNINGS_EXPRESS_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._earnings_events("express", source_ticker, start, end, clock=clock)

    def get_earnings_forecast(
        self,
        source_ticker: str,
        start: str,
        end: str,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """逐标的业绩预告窗口读（``equity_earnings_events``）。"""
        self._assert_dataset_allowed(
            _EARNINGS_FORECAST_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._earnings_events("forecast", source_ticker, start, end, clock=clock)

    def _earnings_events(
        self,
        event_type: str,
        source_ticker: str,
        start: str,
        end: str,
        *,
        clock: QueryClock | None,
    ) -> pl.DataFrame:
        instrument_ids: list[int] | None = None
        if self._lake_market is not None:
            resolved = self._lake_market.reference_store.resolve_instrument_id(
                source_ticker
            )
            if resolved is not None:
                instrument_ids = [resolved]
        df = self._service.get_earnings_events(
            clock=clock,
            event_type=event_type,
            instrument_ids=instrument_ids,
            start=start,
            end=end,
        )
        if not df.is_empty() and instrument_ids is None:
            if "ticker" in df.columns:
                df = df.filter(pl.col("ticker") == source_ticker)
            elif "ts_code" in df.columns:
                df = df.filter(pl.col("ts_code") == source_ticker)
            else:
                df = df.head(0)
        return df

    def _assert_dataset_allowed(
        self,
        dataset_id: str,
        *,
        allow_experimental_data: bool,
    ) -> None:
        assert_query_datasets_allowed(
            (dataset_id,),
            allow_experimental_data=allow_experimental_data,
            context=f"fundamental query {dataset_id}",
        )
