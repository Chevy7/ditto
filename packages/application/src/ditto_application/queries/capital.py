"""Capital query facade — Data Layer v2 + QueryClock capital & smart-money reads."""

from __future__ import annotations

from datetime import date

import polars as pl
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError
from ditto_application.queries._maturity_gate import assert_query_datasets_allowed
from ditto_application.queries.pledge_history import read_pledge_history

__all__ = ["CapitalQueryFacade"]

_MARGIN_TRADING_DATASET = "margin_trading"
_PLEDGE_RATIO_DATASET = "pledge_ratio"
_VALUATION_METRICS_DATASET = "valuation_metrics"
_MONEYFLOW_DATASET = "moneyflow"
_CYQ_PERF_DATASET = "cyq_perf"
_TOP_LIST_DATASET = "top_list"
_TOP_INST_DATASET = "top_inst"
_INDEX_VALUATION_DATASET = "index_valuation"


class CapitalQueryFacade:
    """
    Capital 域查询 facade (Data Layer v2).

    基于 ``CapitalStore`` 与 ``LakeMarketReader``，仅保留 Data Layer v2 现役资金数据集。
    """

    def __init__(
        self,
        capital_store: CapitalStore,
        *,
        lake_market: LakeMarketReader | None = None,
    ) -> None:
        self._service = capital_store
        self._lake_market = lake_market

    def get_margin_trading(
        self,
        instrument_id: int,
        as_of_date: date,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询单标的 PIT 融资融券数据（D+1 PRE_OPEN 可见性由 Lake 层强制）。"""
        self._assert_dataset_allowed(
            _MARGIN_TRADING_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        effective_clock = clock or QueryClock.post_close(as_of_date)
        return self._service.get_margin_trading(
            clock=effective_clock,
            instrument_ids=[instrument_id],
            end=as_of_date,
        )

    def get_margin_trading_range(
        self,
        instrument_id: int,
        start: str,
        end: str,
        as_of_date: date | None = None,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """逐标的两融窗口读（显式 clock/as_of_date 为 PIT，None 时按水位截断）。"""
        self._assert_dataset_allowed(
            _MARGIN_TRADING_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        effective_clock = (
            clock
            if clock is not None
            else (QueryClock.post_close(as_of_date) if as_of_date is not None else None)
        )
        return self._service.get_margin_trading(
            clock=effective_clock,
            instrument_ids=[instrument_id],
            start=start,
            end=end,
        )

    def get_pledge_ratio(
        self,
        instrument_id: int,
        as_of_date: date,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询单标的 PIT 质押比例历史（``smart_pledge_margin`` 质押行）。"""
        self._assert_dataset_allowed(
            _PLEDGE_RATIO_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        effective_clock = clock or QueryClock.post_close(as_of_date)
        if self._lake_market is not None:
            return read_pledge_history(
                self._lake_market,
                instrument_id,
                effective_clock,
            )
        rows = self._service.get_pledge_ratio(
            clock=effective_clock,
            instrument_ids=[instrument_id],
        )
        if rows.is_empty():
            return rows
        return (
            rows.sort("trade_date", descending=True)
            .unique("trade_date", keep="first")
            .with_columns(
                pl.col("trade_date").alias("report_date"),
                pl.col("trade_date").alias("effective_from"),
                pl.lit(None, dtype=pl.Date).alias("effective_to"),
            )
            .sort("report_date", descending=True)
        )

    def get_moneyflows(
        self,
        *,
        start: str,
        end: str,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询全市场资金流向帧（``equity_moneyflow``，单位人民币元）。"""
        self._assert_dataset_allowed(
            _MONEYFLOW_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._service.get_moneyflow(clock=clock, start=start, end=end)

    def get_moneyflow(
        self,
        instrument_id: int,
        start: str,
        end: str,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """逐标的资金流窗口读（``equity_moneyflow``）。"""
        self._assert_dataset_allowed(
            _MONEYFLOW_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._service.get_moneyflow(
            clock=clock,
            instrument_ids=[instrument_id],
            start=start,
            end=end,
        )

    def get_cyq_perfs(
        self,
        *,
        start: str,
        end: str,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询全市场每日筹码及胜率帧（``equity_cyq_perf``）。"""
        self._assert_dataset_allowed(
            _CYQ_PERF_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._service.get_cyq_perf(clock=clock, start=start, end=end)

    def get_top_list(
        self,
        instrument_id: int,
        start: str,
        end: str,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """逐标的龙虎榜窗口读（``smart_top_list_inst``）。"""
        self._assert_dataset_allowed(
            _TOP_LIST_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._service.get_top_list_inst(
            clock=clock,
            instrument_ids=[instrument_id],
            start=start,
            end=end,
        )

    def get_top_inst(
        self,
        instrument_id: int,
        start: str,
        end: str,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """逐标的龙虎榜机构席位窗口读（``smart_top_list_inst``）。"""
        self._assert_dataset_allowed(
            _TOP_INST_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        return self._service.get_top_list_inst(
            clock=clock,
            instrument_ids=[instrument_id],
            start=start,
            end=end,
        )

    def get_valuation_metrics(
        self,
        instrument_id: int,
        as_of_date: date,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询单标的 PIT 每日估值指标（``equity_daily_basic``）。"""
        self._assert_dataset_allowed(
            _VALUATION_METRICS_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        effective_clock = clock or QueryClock.post_close(as_of_date)
        return self._service.get_valuation_metrics(
            clock=effective_clock,
            instrument_ids=[instrument_id],
            end=as_of_date,
        )

    def get_index_valuation(
        self,
        instrument_id: int,
        start: str,
        end: str,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """逐指数估值窗口读（``index_valuation``，市值单位元）。"""
        self._assert_dataset_allowed(
            _INDEX_VALUATION_DATASET,
            allow_experimental_data=allow_experimental_data,
        )
        index_codes: list[str] | None = None
        if self._lake_market is not None:
            master = self._lake_market.reference_store.get_instrument(instrument_id)
            if master is None:
                raise AppQueryError(f"unknown index instrument_id={instrument_id}")
            index_codes = [master.ts_code]
        return self._service.get_index_valuation(
            clock=clock,
            index_codes=index_codes,
            start=start,
            end=end,
        )

    def _assert_dataset_allowed(
        self,
        dataset_id: str,
        *,
        allow_experimental_data: bool,
    ) -> None:
        assert_query_datasets_allowed(
            (dataset_id,),
            allow_experimental_data=allow_experimental_data,
            context=f"capital query {dataset_id}",
        )
