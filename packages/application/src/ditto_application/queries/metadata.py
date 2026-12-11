"""Metadata query facade — 封装 MetadataService，隐藏 SecurityQuery 等内部类型."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.provider_payload import ProviderPayloadReader
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_data.services.metadata.calendar import session_from_flags
from ditto_data.services.metadata_service import MetadataService

from ditto_application.published_history import ETF_BASIC_DATASET
from ditto_application.queries.etf_candidates import ETFCandidate, ETFCandidateQuery
from ditto_application.queries.published_etf_listings import read_etf_listings
from ditto_application.queries.snapshot_readiness import SnapshotReadinessQuery

__all__ = ["MetadataQueryFacade"]


class MetadataQueryFacade:
    """
    Metadata 域查询 facade.

    封装 MetadataService，隐藏 SecurityQuery 等内部查询类型，
    对外只暴露原始参数和 pl.DataFrame 返回值。
    """

    def __init__(
        self,
        metadata_service: MetadataService,
        readiness: SnapshotReadinessQuery | None = None,
        snapshots: ProviderSnapshotReader | None = None,
        payloads: ProviderPayloadReader | None = None,
        canonical: CanonicalDataService | None = None,
    ) -> None:
        self._service = metadata_service
        self._readiness = readiness
        self._snapshots = snapshots
        self._payloads = payloads
        self._canonical = canonical

    def list_etf_reference_snapshots(self, *, cutoff: str) -> list[str]:
        """List ETF reference source snapshots visible at the cutoff."""
        return ETFCandidateQuery(
            self._service, self._readiness, self._snapshots, self._payloads
        ).snapshots(cutoff=cutoff)

    def list_etf_candidates(
        self,
        *,
        asof: str,
        cutoff: str,
        source_snapshot_id: str,
        exposure: str | None = None,
        asset_exposure: str | None = None,
        search: str | None = None,
        sort_field: str = "ticker",
    ) -> list[ETFCandidate]:
        """Compare ETF candidates at one exact reference snapshot."""
        return ETFCandidateQuery(
            self._service, self._readiness, self._snapshots, self._payloads
        ).list_candidates(
            asof=asof,
            cutoff=cutoff,
            source_snapshot_id=source_snapshot_id,
            exposure=exposure,
            asset_exposure=asset_exposure,
            search=search,
            sort_field=sort_field,
        )

    def list_industries(
        self,
        *,
        is_active: bool = True,
        industry_level: str | None = None,
        source: str | None = None,
    ) -> pl.DataFrame:
        """Read stored industry definitions and their parent IDs."""
        return self._service.instrument.find_industries(
            is_active=is_active,
            industry_level=industry_level,
            source=source,
        )

    def get_stock_names(
        self, instrument_ids: list[int], *, asof: str, cutoff: str
    ) -> dict[int, str]:
        """Observed historical names; absence never falls back to today's name."""
        return self._service.instrument.get_stock_names(
            instrument_ids, asof, cutoff=cutoff
        )

    def get_st_status(
        self, instrument_ids: list[int], *, asof: str, cutoff: str
    ) -> dict[int, dict[str, object]]:
        """Historical ST evidence; missing keys remain unknown."""
        return self._service.instrument.get_st_status_batch(
            instrument_ids, asof, cutoff=cutoff
        )

    def get_instrument(self, instrument_id: int) -> dict[str, Any] | None:
        """
        获取单个证券信息.

        Args:
            instrument_id: 标的 ID

        Returns:
            证券信息字典，不存在返回 None

        """
        row = self._service.instrument.get_instrument(instrument_id)
        if row is None or row.get("asset_class") != "etf" or self._canonical is None:
            return row
        return self._with_etf_listing_status(pl.DataFrame([row])).row(0, named=True)

    def get_source_ticker(
        self,
        instrument_id: int,
        *,
        source: str,
        asof: str,
        cutoff: str | None = None,
    ) -> str | None:
        """Resolve the PIT-visible provider identity of one instrument."""
        return self._service.instrument.get_source_ticker(
            instrument_id, source=source, asof=asof, cutoff=cutoff
        )

    def get_source_tickers(
        self,
        instrument_id: int,
        *,
        source: str,
        asofs: list[str],
        cutoff: str,
    ) -> dict[str, str | None]:
        """Resolve PIT-visible provider identities for multiple dates in one query."""
        return self._service.instrument.get_source_tickers(
            instrument_id, source=source, asofs=asofs, cutoff=cutoff
        )

    def find_securities(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = True,
        source_tickers: list[str] | None = None,
        search: str | None = None,
    ) -> pl.DataFrame:
        """
        多维查询证券数据.

        Args:
            asset_class: 资产类别过滤
            exchange: 交易所过滤
            is_active: 活跃状态过滤
            source_tickers: 源代码列表
            search: 名称/裸代码/源代码子串检索

        Returns:
            证券数据 DataFrame

        """
        resolve_etfs = self._canonical is not None and asset_class in (None, "etf")
        instruments = self._service.find_securities(
            source_tickers=source_tickers,
            asset_class=asset_class,
            exchange=exchange,
            is_active=None if resolve_etfs else is_active,
            search=search,
        )
        if not resolve_etfs or instruments.is_empty():
            return instruments
        instruments = self._with_etf_listing_status(instruments)
        if is_active is not None:
            instruments = instruments.filter(
                pl.col("is_active").cast(pl.Boolean) == is_active
            )
        return instruments

    def _with_etf_listing_status(self, instruments: pl.DataFrame) -> pl.DataFrame:
        """Apply the current ETF roster to matching exchange listing identities."""
        canonical = self._canonical
        if canonical is None or not (instruments["asset_class"] == "etf").any():
            return instruments
        version_id = canonical.current_version_id(ETF_BASIC_DATASET)
        if version_id is None:
            return instruments
        publication = canonical.bind(version_id, scope_key=ETF_BASIC_DATASET)
        now = datetime.now(UTC)
        facts = read_etf_listings(canonical, publication, cutoff=now)
        if facts.is_empty():
            return instruments
        day = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
        keys = ("asset_class", "exchange", "ticker", "list_date")
        active = (
            (pl.col("list_date") <= day)
            & ((pl.col("list_status") == "L") | (pl.col("delist_date") > day))
        ).fill_null(False)
        statuses = facts.select(
            pl.lit("etf").alias("asset_class"),
            "exchange",
            "ticker",
            pl.col("list_date").cast(instruments.schema["list_date"]),
            active.cast(instruments.schema["is_active"]).alias("_etf_is_active"),
        )
        return (
            instruments.join(
                statuses, on=keys, how="left", validate="m:1", maintain_order="left"
            )
            .with_columns(pl.coalesce("_etf_is_active", "is_active").alias("is_active"))
            .drop("_etf_is_active")
        )

    def resolve_instrument_identifier(
        self,
        *,
        instrument_id: int | None = None,
        standard_ticker: str | None = None,
        ticker: str | None = None,
        asset_class: str | None = None,
        source: str = "tushare",
        asof: str | None = None,
    ) -> int | None:
        """
        统一标识符解析.

        Args:
            instrument_id: 标的 ID
            standard_ticker: 标准代码
            ticker: 裸代码
            asset_class: 资产类别
            source: 数据源
            asof: PIT 日期

        Returns:
            instrument_id 或 None

        """
        result = self._service.instrument.resolve_instrument_identifier(
            instrument_id=instrument_id,
            standard_ticker=standard_ticker,
            ticker=ticker,
            asset_class=asset_class,
            source=source,
            asof=asof,
        )
        return int(result) if result is not None else None

    def resolve_source_ticker(
        self,
        *,
        ticker: str | None = None,
        standard_ticker: str | None = None,
        instrument_id: int | None = None,
        asset_class: str = "stock",
        source: str = "tushare",
        asof: str | None = None,
    ) -> str:
        """
        将任意标识符解析为 source_ticker.

        Args:
            ticker: 裸代码
            standard_ticker: 标准代码
            instrument_id: 标的 ID
            asset_class: 资产类别
            source: 数据源
            asof: PIT 日期

        Returns:
            source ticker 字符串

        """
        return self._service.instrument.resolve_source_ticker(
            ticker=ticker,
            standard_ticker=standard_ticker,
            instrument_id=instrument_id,
            asset_class=asset_class,
            source=source,
            asof=asof,
        )

    def is_trading_day(self, date: str) -> bool:
        """
        判断是否为交易日.

        Args:
            date: 日期 (YYYY-MM-DD)

        Returns:
            是否为交易日

        """
        return self._service.is_trading_day(date)

    def calendar_status(self, day: str) -> Literal["open", "closed", "missing"]:
        """Distinguish a recorded closure from missing calendar evidence."""
        rows = self.list_calendar_range(start=day, end=day, only_open=False)
        if rows.height != 1 or rows["is_open"].null_count():
            return "missing"
        return "open" if rows["is_open"].item() else "closed"

    def previous_session_or_gap(self, before: date) -> tuple[date, bool]:
        """Find the most recent open session without crossing calendar gaps."""
        first = before - timedelta(days=1)
        rows = self.list_calendar_range(
            start=(first - timedelta(days=30)).isoformat(),
            end=first.isoformat(),
            only_open=False,
        )
        open_by_day = {
            str(item["trade_date"]): item["is_open"] for item in rows.to_dicts()
        }
        return session_from_flags(first, open_by_day, step_days=-1)

    def list_trading_days(self, start: str, end: str) -> list[str]:
        """Return the canonical ordered open-session dates for one interval."""
        return self._service.list_trading_days(start, end)

    def get_last_trading_day(self) -> str | None:
        """
        获取最后一个交易日.

        Returns:
            最后交易日的日期字符串，不存在返回 None

        """
        return self._service.get_last_trading_day()

    def list_calendar_range(
        self,
        *,
        start: str,
        end: str,
        only_open: bool = True,
    ) -> pl.DataFrame:
        """
        查询日历范围.

        Args:
            start: 开始日期 (YYYY-MM-DD)
            end: 结束日期 (YYYY-MM-DD)
            only_open: 是否只返回交易日

        Returns:
            日历 DataFrame

        """
        return self._service.calendar.list_calendar_range(
            start=start,
            end=end,
            only_open=only_open,
        )

    def summarize_instruments(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = None,
        search: str | None = None,
    ) -> tuple[int, dict[str, int]]:
        """Return exact total and per-exchange instrument counts without page bias."""
        df = self.find_securities(
            asset_class=asset_class,
            exchange=exchange,
            is_active=is_active,
            search=search,
        )
        exchange_counts: dict[str, int] = {}
        if not df.is_empty() and "exchange" in df.columns:
            grouped = (
                df.filter(pl.col("exchange").is_not_null())
                .group_by("exchange")
                .len()
                .sort("exchange")
            )
            exchange_counts = {
                str(row["exchange"]): int(row["len"])
                for row in grouped.iter_rows(named=True)
            }
        return df.height, exchange_counts
