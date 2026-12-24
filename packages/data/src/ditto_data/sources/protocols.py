"""
Domain-level Fetcher Protocols for external data sources.

Each Protocol represents a cohesive data domain, replacing the monolithic
DataSource ABC (25 abstract methods) with focused interfaces that satisfy
the Interface Segregation Principle.

Consumers depend only on the Protocols they need, not the full DataSource.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol, TypeVar

import polars as pl

__all__ = [
    "BinanceKlinesClientPort",
    "CapitalFetcher",
    "CnBondYieldProviderPort",
    "CnBondYieldResultPort",
    "CnbcBatchQuoteClientPort",
    "EltdxEmergencyBarPort",
    "FredMacroSyncPort",
    "FundamentalFetcher",
    "FuyaoEmergencySourcePort",
    "MacroFetcher",
    "MarketFetcher",
    "MetadataFetcher",
    "SourceId",
    "SourceRegistryPort",
    "TwelveDataClientPort",
    "TwelveDataFetchResultPort",
    "YahooChartClientPort",
]

_TSource = TypeVar("_TSource")


class SourceId(StrEnum):
    """Canonical external data source identifiers registered in ``SourceRegistry``."""

    TUSHARE = "tushare"
    FRED = "fred"
    CN_BOND = "cn_bond"
    ELTDX = "eltdx"
    TENCENT = "tencent"
    BINANCE = "binance"
    CNBC = "cnbc"
    TWELVEDATA = "twelvedata"
    YAHOO = "yahoo"
    FUYAO = "fuyao"


class MetadataFetcher(Protocol):
    """Metadata and reference data source (T0, no trade_date needed)."""

    def fetch_stock_basic(self, source_ticker: str | None = None) -> pl.DataFrame:
        """获取股票基础信息."""
        ...

    def fetch_etf_basic(self) -> pl.DataFrame:
        """获取 ETF 基础信息."""
        ...

    def fetch_index_basic(self) -> pl.DataFrame:
        """获取指数基础信息."""
        ...

    def fetch_calendar(self, start_date: str, end_date: str) -> pl.DataFrame:
        """获取交易日历."""
        ...

    def fetch_sw_industry(self, level: int | None = 1) -> pl.DataFrame:
        """获取申万行业分类."""
        ...

    def fetch_csrc_industry(self) -> pl.DataFrame:
        """按需查询证监会行业分类."""
        ...

    def fetch_sw_industry_concepts(
        self,
        asof_date: str | None = None,
        level: int = 1,
        *,
        knowledge_date: date | None = None,
    ) -> pl.DataFrame:
        """获取 effective-dated 申万行业成分."""
        ...


class MarketFetcher(Protocol):
    """Market OHLCV bars, adjustment factors, and stock status."""

    def fetch_stock_daily(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取股票日线行情."""
        ...

    def fetch_etf_daily(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取 ETF 日线行情."""
        ...

    def fetch_index_daily(
        self,
        trade_date: str | None = None,
        ts_codes: list[str] | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取指数日线行情."""
        ...

    def fetch_global_index_daily(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
        *,
        observed_at: datetime | None = None,
    ) -> pl.DataFrame:
        """获取带显式可见时间的全球指数日线行情."""
        ...

    def fetch_adj_factor(self, trade_date: str) -> pl.DataFrame:
        """获取复权因子."""
        ...

    def fetch_adj_factor_by_ticker(
        self,
        ts_code: str,
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """按代码获取复权因子."""
        ...

    def fetch_fund_adj(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取基金复权因子."""
        ...

    def fetch_fund_nav(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取 ETF/基金单位净值（#483）."""
        ...

    def fetch_etf_dividend(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取 ETF 场内现金分红公告事实."""
        ...

    def fetch_stock_status(self, trade_date: str) -> pl.DataFrame:
        """获取股票交易状态."""
        ...

    def fetch_stock_limit(self, trade_date: str) -> pl.DataFrame:
        """获取全市场涨跌停价格（#517 stk_limit 单日全市场）."""
        ...

    def fetch_st_history(
        self,
        ts_code: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取 ST 状态变更历史（事件流）."""
        ...

    def fetch_limit_list(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取涨跌停/炸板名单（#519 事件型，金额元）."""
        ...

    def fetch_fund_share(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取基金份额（#522 fd_share 万份）."""
        ...

    def fetch_name_history(
        self,
        ts_code: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取证券名称变更历史（事件流）."""
        ...


class FundamentalFetcher(Protocol):
    """Financial statements and corporate actions."""

    def fetch_balance_sheet(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取资产负债表."""
        ...

    def fetch_income_statement(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取利润表."""
        ...

    def fetch_cash_flow(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取现金流量表."""
        ...

    def fetch_dividend(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取分红数据."""
        ...

    def fetch_dividend_range(self, start_date: str, end_date: str) -> pl.DataFrame:
        """Fetch each natural announcement date in the inclusive interval."""
        ...

    def fetch_corporate_actions(self, trade_date: str) -> pl.DataFrame:
        """获取公司行动数据."""
        ...

    def fetch_fina_indicator(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取官方口径财务指标（#521，118 列透传，kd=公告日）."""
        ...

    def fetch_fund_holders(self, source_ticker: str | None = None) -> pl.DataFrame:
        """Fetch public-fund identities from fund_basic, including OTC funds."""
        ...

    def fetch_earnings_forecast(
        self,
        ann_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取业绩预告（净利润上下限万元，修订版本保留）."""
        ...

    def fetch_earnings_express(
        self,
        ann_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取业绩快报（金额元，含审计状态）."""
        ...


class CapitalFetcher(Protocol):
    """Capital market data (valuation, margin trading, pledge ratio)."""

    def fetch_valuation_metrics(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取估值指标."""
        ...

    def fetch_margin_trading(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取融资融券数据."""
        ...

    def fetch_pledge_ratio(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取股权质押比例."""
        ...

    def fetch_index_weight(
        self,
        index_code: str,
        trade_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """Fetch monthly index weight observations (trade_date = observation day)."""
        ...

    def fetch_index_valuation(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取指数每日估值（市值元、股本股）."""
        ...

    def fetch_moneyflow(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取个股资金流向（#518 金额万元/量手）."""
        ...

    def fetch_cyq_perf(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取每日筹码及胜率（#523）."""
        ...

    def fetch_top_list(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取龙虎榜个股明细（#519 金额元，reason 进主键）."""
        ...

    def fetch_top_inst(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """获取龙虎榜席位明细（#519 金额元）."""
        ...


class MacroFetcher(Protocol):
    """Macro indicators, FX, commodities, and metals."""

    def fetch_macro_indicators(self, trade_date: str) -> pl.DataFrame:
        """获取宏观指标."""
        ...

    def fetch_macro_indicators_by_codes(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
        *,
        observed_on: date | None = None,
    ) -> pl.DataFrame:
        """获取带实际抓取日的中国宏观快照."""
        ...

    def fetch_fx_daily(
        self,
        ts_codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """获取外汇日线数据."""
        ...

    def fetch_commodities(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """获取商品日线数据."""
        ...

    def fetch_metal_daily(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """获取金属日线数据."""
        ...


class BinanceKlinesClientPort(Protocol):
    """Consumer-owned narrow port for UTC 1d cryptocurrency bar retrieval."""

    def fetch_daily_klines(
        self,
        symbol: str,
        *,
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        """Fetch UTC daily OHLCV bars for ``symbol`` over ``[start_date, end_date]``."""
        ...

    def close(self) -> None:
        """Release underlying HTTP transport resources."""
        ...


class YahooChartClientPort(Protocol):
    """Consumer-owned narrow port for Yahoo Finance v8 daily OHLCV retrieval."""

    def fetch_daily_bars(
        self,
        symbol: str,
        *,
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        """Fetch daily OHLCV bars for ``symbol`` over ``[start_date, end_date]``."""
        ...

    def close(self) -> None:
        """Release underlying HTTP transport resources."""
        ...


class TwelveDataFetchResultPort(Protocol):
    """Result envelope returned by ``TwelveDataClientPort.fetch_daily_bars``."""

    @property
    def frame(self) -> pl.DataFrame:
        """Normalized daily OHLC frame (may be empty on skip or degradation)."""
        ...

    @property
    def degraded_reason(self) -> str | None:
        """Machine-readable degradation reason, or ``None`` when healthy."""
        ...


class TwelveDataClientPort(Protocol):
    """Consumer-owned narrow port for Twelve Data FX & spot-metal daily bars."""

    @property
    def is_configured(self) -> bool:
        """Return whether an API key is configured and usable."""
        ...

    def fetch_daily_bars(
        self,
        symbol: str,
        *,
        start_date: date,
        end_date: date,
    ) -> TwelveDataFetchResultPort:
        """Fetch daily bars for ``symbol`` over ``[start_date, end_date]``."""
        ...

    def close(self) -> None:
        """Release underlying HTTP transport resources."""
        ...


class CnbcBatchQuoteClientPort(Protocol):
    """Consumer-owned narrow port for on-demand CNBC batch quote snapshots."""

    def fetch_batch_quotes(self, symbols: Sequence[str]) -> Sequence[object]:
        """Return latest quote snapshots for ``symbols``."""
        ...

    def close(self) -> None:
        """Release underlying HTTP transport resources."""
        ...


class FuyaoEmergencySourcePort(Protocol):
    """Consumer-owned narrow port for Fuyao emergency C0 bar fallback."""

    def fetch_stock_daily(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """Fetch stock daily bars for ``trade_date`` or ticker range."""
        ...

    def fetch_stock_daily_bars(
        self, tickers: list[str], trade_date: str
    ) -> pl.DataFrame:
        """Fetch unadjusted stock daily bars for ``tickers`` on ``trade_date``."""
        ...

    def fetch_index_daily_bars(
        self, thscodes: list[str], trade_date: str
    ) -> pl.DataFrame:
        """Fetch index daily bars for ``thscodes`` on ``trade_date``."""
        ...

    def close(self) -> None:
        """Release underlying HTTP transport resources."""
        ...


class CnBondYieldResultPort(Protocol):
    """Result envelope returned by ``CnBondYieldProviderPort.fetch``."""

    @property
    def frame(self) -> pl.DataFrame:
        """Decimal-yield DataFrame (e.g. ``0.015173`` for 1.5173%)."""
        ...

    @property
    def provider_used(self) -> str:
        """Upstream provider identifier recorded in watermark lineage."""
        ...

    @property
    def degraded_reason(self) -> str | None:
        """Optional degradation badge reason when carry-forward or fallback occurred."""
        ...


class CnBondYieldProviderPort(Protocol):
    """Consumer-owned narrow port for China sovereign bond yield curves."""

    def fetch(
        self,
        *,
        start_date: date,
        end_date: date,
        prior_frame: pl.DataFrame | None = None,
        carry_forward_days_used: int = 0,
    ) -> CnBondYieldResultPort:
        """Fetch decimal CN sovereign yields over ``[start_date, end_date]``."""
        ...


class EltdxEmergencyBarPort(Protocol):
    """Consumer-owned narrow port for local eltdx C0 emergency daily bar retrieval."""

    def fetch_daily_bars(self, symbol: str, *, count: int = 10) -> Sequence[object]:
        """Fetch trailing unadjusted daily bars for one security symbol."""
        ...


class FredMacroSyncPort(Protocol):
    """Consumer-owned narrow port for FRED/ALFRED US macro vintage retrieval."""

    def fetch_alfred_vintages(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """Fetch full historical ALFRED vintages for ``codes``."""
        ...

    def sync_alfred_incremental(
        self,
        codes: list[str],
        *,
        target_date: date,
        existing_frame: pl.DataFrame | None = None,
        last_sync_date: date | None = None,
    ) -> pl.DataFrame:
        """Incrementally sync ALFRED macro vintages up to ``target_date``."""
        ...

    def close(self) -> None:
        """Release underlying HTTP transport resources."""
        ...


class SourceRegistryPort(Protocol):
    """
    Consumer-owned narrow registry resolving external source clients by capability.

    Decouples data ingestion and services from concrete vendor client packages
    while preserving lazy instantiation, per-run client sharing (rate limiters
    and circuit breakers), and deterministic lifecycle teardown via ``close()``.
    """

    def get(self, name: str, protocol: type[_TSource]) -> _TSource:
        """Resolve ``(name, protocol)`` or raise ``ValueError`` if unregistered."""
        ...

    def try_get(self, name: str, protocol: type[_TSource]) -> _TSource | None:
        """Resolve ``(name, protocol)`` or return ``None`` if unregistered."""
        ...

    def has(self, name: str, protocol: type[object]) -> bool:
        """Return whether a source or lazy factory exists for ``(name, protocol)``."""
        ...

    def get_all(self, protocol: type[_TSource]) -> list[_TSource]:
        """Return every registered source satisfying ``protocol``."""
        ...

    def close(self) -> None:
        """Close all instantiated clients owned by this registry."""
        ...
