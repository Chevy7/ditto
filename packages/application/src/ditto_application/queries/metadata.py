"""Metadata query facade — Data Layer v2 + QueryClock metadata boundary."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError
from ditto_application.queries.etf_candidates import ETFCandidate, ETFCandidateQuery

__all__ = ["MetadataQueryFacade"]

_INDUSTRY_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "industry_id": pl.String,
    "industry_name": pl.String,
    "industry_level": pl.String,
    "parent_id": pl.String,
    "source": pl.String,
    "is_active": pl.Int64,
}


class MetadataQueryFacade:
    """
    Metadata 域查询 facade (Data Layer v2).

    封装 ``MetadataService`` 与 ``LakeMarketReader``，
    对外只暴露原始参数与 ``pl.DataFrame`` / view 返回值。
    """

    def __init__(
        self,
        metadata_service: MetadataService,
        lake_market: LakeMarketReader | None = None,
    ) -> None:
        self._service = metadata_service
        self._lake_market = lake_market

    def list_etf_reference_snapshots(self, *, cutoff: str) -> list[str]:
        """List ETF reference generation snapshots visible at the cutoff."""
        return ETFCandidateQuery(self._service, self._lake_market).snapshots(
            cutoff=cutoff
        )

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
        """Compare ETF candidates at one explicit reference snapshot."""
        return ETFCandidateQuery(self._service, self._lake_market).list_candidates(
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
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """Read industry directory from Tier 1 ``ref_industry_member``."""
        resolved_source = source or "sw"
        valid_level = industry_level is None or industry_level in {"L1", "L2", "L3"}
        if resolved_source != "sw" or not valid_level or not is_active:
            return pl.DataFrame(schema=_INDUSTRY_SCHEMA)

        if self._lake_market is not None:
            return self._list_industries_from_lake(
                industry_level=industry_level,
                clock=clock,
            )

        base = self._service.instrument.find_industries(
            clock=clock,
            source=resolved_source,
            level=industry_level,
        )
        if base.is_empty():
            return pl.DataFrame(schema=_INDUSTRY_SCHEMA)
        level_label = industry_level or "L1"
        return base.with_columns(
            pl.lit(level_label).alias("industry_level"),
            pl.lit(None, dtype=pl.String).alias("parent_id"),
            pl.lit(resolved_source).alias("source"),
            pl.lit(1, dtype=pl.Int64).alias("is_active"),
        )

    def _list_industries_from_lake(
        self,
        *,
        industry_level: str | None,
        clock: QueryClock | None,
    ) -> pl.DataFrame:
        if self._lake_market is None:
            return pl.DataFrame(schema=_INDUSTRY_SCHEMA)
        effective_clock = self._lake_market.resolve_clock(
            "ref_industry_intervals",
            clock=clock,
        )
        if effective_clock is None:
            return pl.DataFrame(schema=_INDUSTRY_SCHEMA)
        raw = self._lake_market.query_dataset(
            "ref_industry_intervals",
            clock=effective_clock,
        )
        if raw.is_empty():
            return pl.DataFrame(schema=_INDUSTRY_SCHEMA)
        if "taxonomy" in raw.columns:
            sw_raw = raw.filter(pl.col("taxonomy") == "sw_pit")
            if not sw_raw.is_empty():
                raw = sw_raw
        level_label = industry_level or "L1"
        code_col = (
            "l3_code"
            if level_label == "L3" and "l3_code" in raw.columns
            else "l2_code"
            if level_label == "L2" and "l2_code" in raw.columns
            else "l1_code"
        )
        if code_col not in raw.columns:
            return pl.DataFrame(schema=_INDUSTRY_SCHEMA)
        sectors = self._lake_market.reference_store.list_taxonomy_sectors(
            taxonomy="sw_pit"
        ) or self._lake_market.reference_store.list_taxonomy_sectors(taxonomy="sw_2021")
        name_map = {s.sector_code: s.sector_name for s in sectors}
        codes_df = (
            raw.select(pl.col(code_col).cast(pl.String).alias("industry_id"))
            .drop_nulls()
            .unique()
        )
        name_expr = (
            pl.col("industry_id").replace(name_map)
            if name_map
            else pl.col("industry_id")
        )
        return codes_df.with_columns(
            name_expr.alias("industry_name"),
            pl.lit(level_label).alias("industry_level"),
            pl.lit(None, dtype=pl.String).alias("parent_id"),
            pl.lit("sw").alias("source"),
            pl.lit(1, dtype=pl.Int64).alias("is_active"),
        ).sort("industry_id")

    def get_stock_names(
        self,
        instrument_ids: list[int],
        *,
        asof: str | None = None,
        cutoff: str | None = None,
    ) -> dict[int, str]:
        """Return instrument names from ``instrument_master``."""
        _ = (asof, cutoff)
        return self._service.instrument.get_stock_names(instrument_ids)

    def get_st_status(
        self,
        instrument_ids: list[int],
        *,
        asof: str | None = None,
        cutoff: str | None = None,
        clock: QueryClock | None = None,
    ) -> dict[int, dict[str, object]]:
        """Return PIT ST status per instrument from ``equity_daily`` at ``clock``."""
        effective_clock = clock
        if effective_clock is None and cutoff is not None:
            parsed_cutoff = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
            effective_clock = clock_from_cutoff(parsed_cutoff)
        elif effective_clock is None and asof is not None:
            effective_clock = QueryClock.post_close(date.fromisoformat(asof[:10]))
        flags = self._service.instrument.get_st_status_batch(
            instrument_ids, clock=effective_clock
        )
        return {iid: {"is_st": flag} for iid, flag in flags.items()}

    def get_instrument(self, instrument_id: int) -> dict[str, Any] | None:
        """获取单个证券信息."""
        return self._service.instrument.get_instrument(instrument_id)

    def get_source_ticker(
        self,
        instrument_id: int,
        *,
        source: str = "tushare",
        asof: str | None = None,
        cutoff: str | None = None,
    ) -> str | None:
        """Resolve the canonical provider ticker of one instrument."""
        _ = (asof, cutoff)
        return self._service.instrument.get_source_ticker(instrument_id, source=source)

    def get_source_tickers(
        self,
        instrument_id: int,
        *,
        source: str = "tushare",
        asofs: list[str] | None = None,
        cutoff: str | None = None,
    ) -> dict[str, str | None]:
        """Resolve canonical provider ticker across requested dates."""
        _ = cutoff
        ticker = self._service.instrument.get_source_ticker(
            instrument_id, source=source
        )
        if not asofs:
            return {}
        return dict.fromkeys(asofs, ticker)

    def find_securities(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = True,
        source_tickers: list[str] | None = None,
        instrument_ids: list[int] | None = None,
        search: str | None = None,
        asof: str | None = None,
        excluded_asset_classes: frozenset[str] = frozenset(),
    ) -> pl.DataFrame:
        """多维查询证券数据."""
        if search and search.strip() and asof is None and source_tickers is None:
            rows = self._service.instrument.search_catalog(
                term=search,
                clock=clock_from_cutoff(datetime.now(UTC)),
                asset_class=asset_class,
                exchange=exchange,
                is_active=is_active,
                instrument_ids=instrument_ids,
            )
        else:
            rows = self._service.find_securities(
                instrument_ids=instrument_ids,
                source_tickers=source_tickers,
                asset_class=asset_class,
                exchange=exchange,
                is_active=is_active,
                search=search,
                asof=asof,
            )
        if excluded_asset_classes and not rows.is_empty():
            return rows.filter(~pl.col("asset_class").is_in(excluded_asset_classes))
        return rows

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
        """统一标识符解析（优先级：instrument_id > standard_ticker > ticker）。"""
        if instrument_id is not None:
            return self._confirm_asset_class(instrument_id, asset_class)
        if standard_ticker is not None:
            return self._resolve_standard_ticker(
                standard_ticker.strip(),
                asset_class=asset_class,
                source=source,
                asof=asof,
            )
        if ticker is not None:
            return self._resolve_plain_ticker(
                ticker.strip(),
                asset_class=asset_class,
                asof=asof,
            )
        return None

    def _confirm_asset_class(
        self,
        candidate: int | None,
        asset_class: str | None,
    ) -> int | None:
        if candidate is None:
            return None
        row = self._service.instrument.get_instrument(candidate)
        if row is None:
            return None
        if asset_class is not None and row.get("asset_class") != asset_class:
            return None
        return int(candidate)

    def _resolve_standard_ticker(
        self,
        normalized: str,
        *,
        asset_class: str | None,
        source: str,
        asof: str | None,
    ) -> int | None:
        candidate = self._service.instrument.resolve_instrument_id(
            normalized, source=source, asof=asof
        )
        if candidate is None:
            converted = _standard_to_ts_code(normalized)
            if converted != normalized:
                candidate = self._service.instrument.resolve_instrument_id(
                    converted, source=source, asof=asof
                )
        if candidate is None:
            candidate = self._service.instrument.resolve_instrument_identifier(
                normalized
            )
        if asset_class is None:
            return int(candidate) if candidate is not None else None
        return self._confirm_asset_class(candidate, asset_class)

    def _resolve_plain_ticker(
        self,
        raw: str,
        *,
        asset_class: str | None,
        asof: str | None,
    ) -> int | None:
        df = self._service.find_securities(
            asset_class=asset_class,
            search=raw,
            asof=asof,
        )
        if not df.is_empty():
            exact = df.filter(
                (pl.col("ticker") == raw)
                | (pl.col("ts_code").str.to_uppercase() == raw.upper())
            )
            if not exact.is_empty():
                return int(exact["instrument_id"][0])
        resolved = self._service.instrument.resolve_instrument_identifier(raw)
        if asset_class is None:
            return int(resolved) if resolved is not None else None
        return self._confirm_asset_class(resolved, asset_class)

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
        """将任意标识符解析为 canonical source_ticker."""
        resolved_id = self.resolve_instrument_identifier(
            instrument_id=instrument_id,
            standard_ticker=standard_ticker,
            ticker=ticker,
            asset_class=asset_class if instrument_id is None else None,
            source=source,
            asof=asof,
        )
        if resolved_id is None:
            raise AppQueryError(
                "unable to resolve instrument identifier to source_ticker"
            )
        ts_code = self._service.instrument.resolve_source_ticker(
            resolved_id, source=source
        )
        if ts_code is None:
            raise AppQueryError(
                f"no source_ticker registered for instrument_id={resolved_id}"
            )
        return ts_code

    def is_trading_day(self, date_str: str) -> bool:
        """判断是否为交易日."""
        return self._service.is_trading_day(date_str)

    def calendar_status(self, day: str) -> Literal["open", "closed", "missing"]:
        """Distinguish a recorded closure from missing calendar evidence."""
        rows = self.list_calendar_range(start=day, end=day, only_open=False)
        if rows.height != 1 or rows["is_open"].null_count():
            return "missing"
        return "open" if bool(rows["is_open"].item()) else "closed"

    def previous_session_or_gap(self, before: date) -> tuple[date, bool]:
        """Find the most recent open session without crossing calendar gaps."""
        return self._service.calendar.previous_session_or_gap(before)

    def list_trading_days(self, start: str, end: str) -> list[str]:
        """Return the canonical ordered open-session dates for one interval."""
        return self._service.list_trading_days(start, end)

    def get_last_trading_day(self, asof: str | date | None = None) -> str | None:
        """获取最后一个交易日（优先显式 asof，其次 Lake 水位，不采用系统当前日期）。"""
        if asof is not None:
            return self._service.get_last_trading_day(asof)
        if self._lake_market is not None:
            wm_day = self._lake_market.latest_business_date("eq_bar_daily")
            if wm_day is not None:
                return self._service.get_last_trading_day(wm_day)
            _min_d, max_d = self._lake_market.reference_store.calendar_bounds()
            return max_d.isoformat() if max_d is not None else None
        return None

    def list_calendar_range(
        self,
        *,
        start: str,
        end: str,
        only_open: bool = True,
    ) -> pl.DataFrame:
        """查询日历范围."""
        df = self._service.calendar.list_calendar_range(start=start, end=end)
        if only_open and not df.is_empty() and "is_open" in df.columns:
            return df.filter(pl.col("is_open").cast(pl.Boolean))
        return df

    def summarize_instruments(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = None,
        search: str | None = None,
        excluded_asset_classes: frozenset[str] = frozenset(),
    ) -> tuple[int, dict[str, int]]:
        """Return exact total and per-exchange instrument counts without page bias."""
        if exchange is None and not search:
            counts = self._service.instrument.exchange_counts(
                excluded_asset_classes=excluded_asset_classes,
                asset_class=asset_class,
                is_active=is_active,
                search=search,
            )
            return sum(counts.values()), counts
        df = self.find_securities(
            excluded_asset_classes=excluded_asset_classes,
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


def _standard_to_ts_code(code: str) -> str:
    upper = code.upper()
    if upper.endswith(".XSHG"):
        return upper[:-5] + ".SH"
    if upper.endswith(".XSHE"):
        return upper[:-5] + ".SZ"
    if upper.endswith(".XBSE"):
        return upper[:-5] + ".BJ"
    return code
