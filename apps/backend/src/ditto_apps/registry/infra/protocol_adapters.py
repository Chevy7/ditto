"""
Protocol adapters — bridge concrete infrastructure types to Protocol interfaces.

Data Layer v2 composition root: zero ``ditto_data.storage.*`` imports, zero
cross-package re-exports in ``__all__``.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import polars as pl
from dishka import Provider, Scope, provide
from ditto_application.queries.source import SourceDataPort
from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.quality.protocols import (
    ComparisonStoreProtocol,
    FinancialReconcileContextProtocol,
    InstrumentStoreProtocol,
    SecondaryAdjustmentEventsSourceProtocol,
    SecondaryBarsSourceProtocol,
    SecondaryFinancialsSourceProtocol,
    SecondaryFundNavSourceProtocol,
    SecondaryIndexBarsSourceProtocol,
)
from ditto_data.services.source_accessor import SourceAccessor
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import logger

__all__ = [
    "FuyaoAdjustmentEventsSource",
    "LakeComparisonStore",
    "LakeFinancialReconcileContext",
    "LakeInstrumentStore",
    "ProtocolAdapterProvider",
    "latest_fuyao_dump",
]


def latest_fuyao_dump(data_root: Path, kind: str) -> Path | None:
    """Fuyao dumps 目录下指定 kind 的最新快照（YYYYMMDD 文件名字典序 = 时间序）."""
    dump_dir = Path(data_root) / "fuyao" / "dumps" / kind
    if not dump_dir.is_dir():
        return None
    dumps = sorted(dump_dir.glob("*.parquet"))
    return dumps[-1] if dumps else None


class FuyaoAdjustmentEventsSource:
    """fuyao 复权因子事件辅源：本地 adjustment-factors dump 最新快照."""

    def __init__(self, data_root: Path) -> None:
        self._data_root = data_root

    def fetch_adjustment_events(self, trade_date: str) -> pl.DataFrame:
        """读取最新 dump 并过滤目标交易日除权事件."""
        dump = latest_fuyao_dump(self._data_root, "adjustment-factors")
        if dump is None:
            raise RuntimeError(
                "fuyao adjustment-factors dump not found: run 'ditto fuyao "
                + "dump-adjustment-factors' before adj_factor reconciliation"
            )
        target = date.fromisoformat(trade_date)
        try:
            dump_date = datetime.strptime(dump.stem, "%Y%m%d").date()
        except ValueError as error:
            raise RuntimeError(
                "fuyao adjustment-factors dump has unexpected name "
                + f"'{dump.name}' (expected YYYYMMDD.parquet)"
            ) from error
        if dump_date < target:
            raise RuntimeError(
                f"fuyao adjustment-factors dump {dump.name} predates target "
                + f"date {trade_date}"
            )
        logger.info(
            "adj_factor reconciliation using fuyao adjustment-factors dump",
            event="reconciliation_events_dump",
            dump=str(dump),
            trade_date=trade_date,
        )
        frame = FuyaoSource.adjustment_factors_frame(dump)
        return frame.filter(pl.col("trade_date") == target)


class LakeFinancialReconcileContext:
    """财务对账主源上下文（Data Layer v2）：从 Tier 1 Lake 读取 PIT 报表行."""

    def __init__(
        self,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
    ) -> None:
        self._lake = lake_query
        self._store = reference_store

    def latest_statements(
        self, dataset: str, as_of: str, tickers: list[str] | None = None
    ) -> pl.DataFrame:
        """查询截至 ``as_of`` 的 PIT 原始财务报表行."""
        stmt_map = {
            "income_statement": "income",
            "balance_sheet": "balance",
            "cash_flow": "cashflow",
        }
        stmt_type = stmt_map.get(dataset)
        if stmt_type is None:
            raise RuntimeError(f"unsupported financial dataset: {dataset}")
        clock = QueryClock.post_close(date.fromisoformat(as_of))
        iids: list[int] | None = None
        if tickers:
            resolved = [
                iid
                for t in tickers
                if (iid := self._store.resolve_instrument_id(t)) is not None
            ]
            if not resolved:
                return pl.DataFrame()
            iids = resolved
        frame = self._lake.query(
            "fin_statement_vintages",
            clock=clock,
            instrument_ids=iids,
        )
        if frame.is_empty():
            return frame
        if "statement_type" in frame.columns:
            if stmt_type == "balance":
                frame = frame.filter(
                    pl.col("statement_type").is_in(["balance", "balancesheet"])
                )
            else:
                frame = frame.filter(pl.col("statement_type") == stmt_type)
        return frame


class LakeComparisonStore:
    """Persist cross-source reconciliation anomalies into Tier 2 ``dq_anomalies``."""

    def __init__(self, catalog_store: LakeCatalogStore) -> None:
        self._store = catalog_store

    def write_comparison(
        self,
        trade_date: str,
        comparison_df: pl.DataFrame,
        dataset: str,
    ) -> None:
        """Record non-empty comparison rows as L3 anomalies in Tier 2 control store."""
        if comparison_df.is_empty():
            return
        parsed_date = date.fromisoformat(trade_date[:10])
        self._store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key=dataset,
                trade_date=parsed_date,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="CROSS_SOURCE_COMPARISON",
                reason=f"Cross-source comparison recorded {comparison_df.height} rows",
                disposition="open",
            )
        )


class LakeInstrumentStore:
    """Enrich frames with ``ticker`` from Tier 2 ``instrument_master``."""

    def __init__(self, reference_store: ReferenceReaderPort) -> None:
        self._store = reference_store

    def enrich_with_ticker(self, df: pl.DataFrame) -> pl.DataFrame:
        """Attach ``ticker`` column via ``instrument_id`` lookup."""
        if df.is_empty() or "instrument_id" not in df.columns:
            return df
        mapping = {
            item.instrument_id: item.ts_code.split(".", 1)[0]
            for item in self._store.list_instruments()
        }
        return df.with_columns(
            pl.col("instrument_id")
            .replace_strict(mapping, default=None, return_dtype=pl.String)
            .alias("ticker")
        )


class ProtocolAdapterProvider(Provider):
    """Bridges concrete infrastructure types to Protocol interfaces."""

    scope = Scope.APP

    @provide
    def secondary_bars_source_protocol(
        self,
        fuyao_source: FuyaoSource | None,
    ) -> SecondaryBarsSourceProtocol:
        """对账辅源：fuyao."""
        if fuyao_source is not None:
            return fuyao_source
        raise RuntimeError("secondary bars source is unconfigured: set FUYAO_API_KEY")

    @provide
    def secondary_adjustment_events_source_protocol(
        self,
        data_root: Path,
    ) -> SecondaryAdjustmentEventsSourceProtocol:
        """adj_factor 对账辅源：fuyao 本地事件 dump."""
        return FuyaoAdjustmentEventsSource(Path(data_root))

    @provide
    def secondary_index_bars_source_protocol(
        self,
        fuyao_source: FuyaoSource | None,
    ) -> SecondaryIndexBarsSourceProtocol:
        """index_daily 对账辅源：fuyao."""
        if fuyao_source is not None:
            return fuyao_source
        raise RuntimeError("secondary index source is unconfigured: set FUYAO_API_KEY")

    @provide
    def secondary_financials_source_protocol(
        self,
        fuyao_source: FuyaoSource | None,
    ) -> SecondaryFinancialsSourceProtocol:
        """财务三表对账辅源：fuyao."""
        if fuyao_source is not None:
            return fuyao_source
        raise RuntimeError(
            "secondary financials source is unconfigured: set FUYAO_API_KEY"
        )

    @provide
    def secondary_fund_nav_source_protocol(
        self,
        fuyao_source: FuyaoSource | None,
    ) -> SecondaryFundNavSourceProtocol:
        """etf_nav 对账辅源：fuyao."""
        if fuyao_source is not None:
            return fuyao_source
        raise RuntimeError(
            "secondary fund NAV source is unconfigured: set FUYAO_API_KEY"
        )

    @provide
    def financial_reconcile_context(
        self,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
    ) -> FinancialReconcileContextProtocol:
        """财务对账主源上下文（Tier 1 Lake）."""
        return LakeFinancialReconcileContext(lake_query, reference_store)

    @provide
    def comparison_store_protocol(
        self,
        catalog_store: LakeCatalogStore,
    ) -> ComparisonStoreProtocol:
        """对账结果持久化协议 → LakeCatalogStore."""
        return LakeComparisonStore(catalog_store)

    @provide
    def instrument_store_protocol(
        self,
        reference_store: ReferenceReaderPort,
    ) -> InstrumentStoreProtocol:
        """证券代码补充协议 → ReferenceReaderPort."""
        return LakeInstrumentStore(reference_store)

    @provide
    def source_data_port(self, accessor: SourceAccessor) -> SourceDataPort:
        """SourceAccessor.tushare → SourceDataPort."""
        return accessor.tushare
