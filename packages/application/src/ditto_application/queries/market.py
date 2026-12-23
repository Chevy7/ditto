"""Market query facade — Data Layer v2 + QueryClock market read boundary."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

import polars as pl
from ditto_data.models import InstrumentIdRange
from ditto_data.services.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_data.services.market_service import MarketService
from ditto_data.services.market_types import AdjType
from ditto_features.technical_analysis.series import (
    SUPPORTED_OVERLAYS,
    compute_overlay_series,
)
from ditto_kernel.query_clock import QueryClock

from ditto_application.contracts.catalog_maturity import blocked_catalog_datasets
from ditto_application.exceptions import AppQueryError
from ditto_application.queries._maturity_gate import assert_query_datasets_allowed
from ditto_application.queries.etf_nav import EtfNavDisplay, read_etf_nav_display
from ditto_application.queries.index_weights import (
    read_index_weight_observations,
    visible_index_weight_basket,
)

__all__ = ["MarketQueryFacade"]

_VALID_ADJ_TYPES = frozenset({"none", "qfq", "hfq"})
_CN_INDEX_MARKETS = frozenset({"CN", "SSE", "SZSE", "BSE", "CSI", "SW"})
_MARKET_BAR_DATASETS: dict[str, tuple[str, ...]] = {
    "etf": ("etf_daily",),
    "index": ("index_daily",),
    "stock": ("stock_daily",),
    "fx": ("fx_daily",),
    "commodity": ("commodity_daily",),
}


def _parse_optional_date(raw: str | date | None) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw
    return date.fromisoformat(raw[:10])


class MarketQueryFacade:
    """
    行情数据查询 facade (Data Layer v2 + QueryClock).

    基于 ``MarketService`` 与 ``LakeMarketReader``，所有读路径受 ``QueryClock`` 约束，
    绝不隐式采用系统当前日期。
    """

    def __init__(
        self,
        market_service: MarketService,
        lake_market: LakeMarketReader | None = None,
    ) -> None:
        self._service = market_service
        self._lake_market = lake_market

    def find_bars(  # noqa: PLR0913 — 查询合同以显式关键字参数展开，调用方零组装
        self,
        *,
        instrument_ids: list[int] | None = None,
        start: str | None = None,
        end: str | None = None,
        adj: str = "none",
        market_wide: bool = False,
        asset_class: str | None = None,
        allow_experimental_data: bool = False,
        limit: int | None = None,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询 PIT 截断的 K 线数据（受 QueryClock 与成熟度门控约束）。"""
        if adj not in _VALID_ADJ_TYPES:
            msg = f"adj must be one of {_VALID_ADJ_TYPES}, got '{adj}'"
            raise AppQueryError(msg)
        self._assert_market_bars_allowed(
            asset_class,
            instrument_ids=instrument_ids,
            allow_experimental_data=allow_experimental_data,
        )

        ids = None if market_wide and not instrument_ids else instrument_ids
        target_asset = self._resolve_asset_class(asset_class, ids)
        adj_type = AdjType(adj)
        try:
            if target_asset == "etf":
                frame = self._service.get_etf_bars(
                    clock=clock,
                    instrument_ids=ids,
                    start=start,
                    end=end,
                    adj=adj_type,
                )
            elif target_asset == "index":
                index_codes = self._resolve_index_codes(ids)
                frame = self._service.get_index_bars(
                    clock=clock,
                    index_codes=index_codes,
                    start=start,
                    end=end,
                )
            elif target_asset in {"fx", "commodity"}:
                symbols = self._resolve_index_codes(ids)
                frame = self._service.get_fx_commodity_bars(
                    clock=clock,
                    symbols=symbols,
                    start=start,
                    end=end,
                )
            else:
                frame = self._service.get_stock_bars(
                    clock=clock,
                    instrument_ids=ids,
                    start=start,
                    end=end,
                    adj=adj_type,
                )
        except ValueError as exc:
            raise AppQueryError(str(exc)) from exc
        return frame.head(limit) if limit is not None else frame

    def list_bars(
        self,
        *,
        instrument_ids: list[int],
        start: str | None = None,
        end: str | None = None,
        asset_class: str | None = None,
        limit: int | None = None,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询不复权 K 线数据（委托 ``find_bars``）。"""
        return self.find_bars(
            instrument_ids=instrument_ids,
            start=start,
            end=end,
            adj="none",
            asset_class=asset_class,
            allow_experimental_data=allow_experimental_data,
            limit=limit,
            clock=clock,
        )

    def assert_bars_allowed(
        self,
        *,
        asset_class: str,
        instrument_id: int,
        allow_experimental_data: bool,
    ) -> None:
        """Apply the catalog maturity gate to market bar reads."""
        self._assert_market_bars_allowed(
            asset_class,
            instrument_ids=[instrument_id],
            allow_experimental_data=allow_experimental_data,
        )

    def assert_adjustment_allowed(
        self,
        *,
        allow_experimental_data: bool,
        datasets: tuple[str, ...] = ("adj_factor",),
    ) -> None:
        """Apply the catalog maturity gate to chart adjustment factors."""
        blocked = blocked_catalog_datasets(
            datasets,
            allow_experimental_data=allow_experimental_data,
        )
        if blocked:
            raise AppQueryError(
                ", ".join(datasets) + " requires experimental dataset maturity"
            )

    def allows_suspension_evidence(self, *, allow_experimental_data: bool) -> bool:
        """Check whether ``stock_status`` maturity gate permits suspension reads."""
        return not blocked_catalog_datasets(
            ("stock_status",),
            allow_experimental_data=allow_experimental_data,
        )

    def get_stock_status(
        self,
        *,
        start: str,
        end: str,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """从 ``equity_daily`` 读取停牌/ST 状态帧。"""
        if not self.allows_suspension_evidence(
            allow_experimental_data=allow_experimental_data,
        ):
            msg = "stock_status query requires experimental dataset maturity"
            raise AppQueryError(msg)
        bars = self._service.get_stock_bars(
            clock=clock,
            start=start,
            end=end,
            adj=AdjType.NONE,
        )
        cols = [
            c
            for c in (
                "instrument_id",
                "trade_date",
                "ticker",
                "ts_code",
                "is_suspended",
                "is_st",
            )
            if c in bars.columns
        ]
        return bars.select(cols) if cols else bars

    def get_limit_list(
        self,
        start: str,
        end: str,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询涨跌停/炸板事件列表（``smart_limit_list``）。"""
        assert_query_datasets_allowed(
            ("limit_list",),
            allow_experimental_data=allow_experimental_data,
            context="market query limit_list",
        )
        return self._service.get_limit_list(clock=clock, start=start, end=end)

    def get_fund_share(
        self,
        start: str,
        end: str,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询 ETF 份额（已按 D+1 PRE_OPEN 规则遮罩）。"""
        assert_query_datasets_allowed(
            ("fund_share",),
            allow_experimental_data=allow_experimental_data,
            context="market query fund_share",
        )
        return self._service.get_fund_share(clock=clock, start=start, end=end)

    def get_global_index_bars(
        self,
        start: str,
        end: str,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询全球指数展示参考行情（已执行跨日下一开盘截断）。"""
        assert_query_datasets_allowed(
            ("global_index_daily",),
            allow_experimental_data=allow_experimental_data,
            context="market query global_index_daily",
        )
        frame = self._service.get_index_bars(clock=clock, start=start, end=end)
        if frame.is_empty() or "market" not in frame.columns:
            return frame
        return frame.filter(
            ~pl.col("market")
            .cast(pl.String)
            .str.to_uppercase()
            .is_in(list(_CN_INDEX_MARKETS))
        )

    def get_constituents(
        self,
        index_id: int,
        as_of_date: str | None = None,
        *,
        allow_experimental_data: bool = True,
    ) -> pl.DataFrame:
        """查询指数成分股及权重（按 QueryClock PIT 截断）."""
        codes = self._resolve_index_codes([index_id])
        if not codes:
            return pl.DataFrame()
        return self.get_index_weights(
            index_id=codes[0],
            as_of_date=as_of_date,
            allow_experimental_data=allow_experimental_data,
        )

    def preflight(
        self,
        data_root: Path,
        start: str,
        end: str,
        *,
        trading_from: str | None = None,
    ) -> dict[str, object]:
        """Inspect a Lake v2 equity window for adj_factor, limits, and suspensions."""
        _ = data_root
        end_d = date.fromisoformat(end)
        clock = QueryClock.post_close(end_d)
        bars = self._service.get_stock_bars(
            clock=clock,
            start=start,
            end=end,
            adj=AdjType.NONE,
        )
        effective_trading_from = trading_from or start
        trading_from_d = date.fromisoformat(effective_trading_from)

        missing_adj = (
            bars.filter(pl.col("adj_factor").is_null())
            if not bars.is_empty() and "adj_factor" in bars.columns
            else pl.DataFrame()
        )
        trading_window = (
            bars.filter(pl.col("trade_date") >= trading_from_d)
            if not bars.is_empty() and "trade_date" in bars.columns
            else pl.DataFrame()
        )
        invalid_limits = (
            trading_window.filter(
                pl.col("up_limit").is_null()
                | pl.col("down_limit").is_null()
                | (pl.col("up_limit") <= 0.0)
                | (pl.col("down_limit") <= 0.0)
                | (pl.col("up_limit") < pl.col("down_limit"))
            )
            if not trading_window.is_empty()
            and {"up_limit", "down_limit"}.issubset(trading_window.columns)
            else pl.DataFrame()
        )
        suspended = (
            bars.filter(pl.col("is_suspended").fill_null(False))
            if not bars.is_empty() and "is_suspended" in bars.columns
            else pl.DataFrame()
        )

        def _top(frame: pl.DataFrame) -> list[dict[str, object]]:
            if frame.is_empty() or "instrument_id" not in frame.columns:
                return []
            top_df = (
                frame.group_by("instrument_id")
                .len()
                .sort(["len", "instrument_id"], descending=[True, False])
                .head(10)
            )
            return [
                {"instrument_id": int(iid), "count": int(cnt)}
                for iid, cnt in top_df.iter_rows()
            ]

        return {
            "window": {
                "start": start,
                "end": end,
                "trading_from": effective_trading_from,
            },
            "input_rows": int(bars.height),
            "missing_adj_factor": {
                "count": int(missing_adj.height),
                "top": _top(missing_adj),
            },
            "invalid_limits": {
                "count": int(invalid_limits.height),
                "top": _top(invalid_limits),
            },
            "suspended_rows": {
                "count": int(suspended.height),
                "top": _top(suspended),
            },
        }

    def get_index_weights(
        self,
        *,
        index_id: str,
        as_of_date: str | None = None,
        clock: QueryClock | None = None,
        allow_experimental_data: bool = False,
    ) -> pl.DataFrame:
        """Query PIT-visible index weight basket at ``clock`` or ``as_of_date``."""
        blocked = blocked_catalog_datasets(
            ("index_weight",),
            allow_experimental_data=allow_experimental_data,
        )
        if blocked:
            msg = (
                "index-weight query requires experimental dataset maturity: "
                "index_weight"
            )
            raise AppQueryError(msg)
        if self._lake_market is None:
            raise AppQueryError(
                "lake_market reader is not configured for index weights"
            )
        resolved_clock = clock
        if resolved_clock is None:
            if as_of_date is None:
                raise AppQueryError("index-weight query requires clock or as_of_date")
            try:
                resolved_clock = QueryClock.post_close(date.fromisoformat(as_of_date))
            except ValueError as error:
                raise AppQueryError(
                    f"as_of_date must be ISO YYYY-MM-DD, got '{as_of_date}'"
                ) from error
        try:
            observations = read_index_weight_observations(
                self._lake_market,
                index_id,
                resolved_clock,
            )
            return visible_index_weight_basket(
                observations,
                resolved_clock,
                allow_external_sse_members=index_id == "000001.SH",
            )
        except ValueError as error:
            raise AppQueryError(str(error)) from error

    def get_adj_factors(
        self,
        *,
        start: str,
        end: str,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """Query equity adjustment factors from ``equity_daily``."""
        blocked = blocked_catalog_datasets(
            ("adj_factor",),
            allow_experimental_data=allow_experimental_data,
        )
        if blocked:
            joined = ", ".join(blocked)
            msg = (
                "adjustment-factor query requires experimental dataset maturity: "
                f"{joined}"
            )
            raise AppQueryError(msg)
        bars = self._service.get_stock_bars(
            clock=clock,
            start=start,
            end=end,
            adj=AdjType.NONE,
        )
        cols = [
            c
            for c in (
                "instrument_id",
                "trade_date",
                "ticker",
                "ts_code",
                "adj_factor",
                "adj_status",
            )
            if c in bars.columns
        ]
        return bars.select(cols) if cols else bars

    def get_stock_limits(
        self,
        *,
        start: str,
        end: str,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """Query stock up/down limit prices from ``eq_bar_daily``."""
        blocked = blocked_catalog_datasets(
            ("stock_limit",),
            allow_experimental_data=allow_experimental_data,
        )
        if blocked:
            joined = ", ".join(blocked)
            msg = f"stock-limit query requires experimental dataset maturity: {joined}"
            raise AppQueryError(msg)
        bars = self._service.get_stock_bars(
            clock=clock,
            start=start,
            end=end,
            adj=AdjType.NONE,
        )
        cols = [
            c
            for c in (
                "instrument_id",
                "trade_date",
                "ticker",
                "ts_code",
                "up_limit",
                "down_limit",
                "limit_rule",
            )
            if c in bars.columns
        ]
        return bars.select(cols) if cols else bars

    def indicator_series(
        self,
        *,
        instrument_id: int,
        start: str | None = None,
        end: str | None = None,
        adj: str = "none",
        allow_experimental_data: bool = False,
        ma_windows: Sequence[int] = (),
        include: frozenset[str] | set[str] = frozenset(),
    ) -> pl.DataFrame:
        """按需计算标的页叠加指标全序列（基于 QueryClock 截断后的行情）。"""
        unknown = set(include) - SUPPORTED_OVERLAYS
        if unknown:
            msg = f"unsupported overlays: {sorted(unknown)}"
            raise AppQueryError(msg)
        bars = self.find_bars(
            instrument_ids=[instrument_id],
            start=start,
            end=end,
            adj=adj,
            allow_experimental_data=allow_experimental_data,
        )
        if bars.is_empty():
            return pl.DataFrame()
        frame = bars.select("trade_date", "high", "low", "close").sort("trade_date")
        series = compute_overlay_series(
            frame, ma_windows=ma_windows, include=frozenset(include)
        )
        trade_dates = frame.get_column("trade_date").cast(pl.String)
        columns: dict[str, pl.Series] = {"trade_date": trade_dates}
        for name, values in series.items():
            columns[name] = pl.Series(name, values, dtype=pl.Float64)
        return pl.DataFrame(
            columns,
            schema={name: col.dtype for name, col in columns.items()},
        )

    def get_etf_nav(
        self,
        *,
        instrument_id: int | None = None,
        start: str | None = None,
        end: str | None = None,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询按 QueryClock 可见的 ETF 净值。"""
        return self.get_etf_nav_display(
            instrument_id=instrument_id,
            start=start,
            end=end,
            clock=clock,
        ).rows

    def get_etf_nav_display(
        self,
        *,
        instrument_id: int | None = None,
        start: str | None = None,
        end: str | None = None,
        clock: QueryClock | None = None,
        cutoff: datetime | None = None,
    ) -> EtfNavDisplay:
        """Read ETF NAV rows and coverage bounded by ``clock`` or ``cutoff``."""
        effective_clock = clock
        if effective_clock is None and cutoff is not None:
            effective_clock = clock_from_cutoff(cutoff)
        return read_etf_nav_display(
            self._lake_market,
            clock=effective_clock,
            instrument_ids=(instrument_id,) if instrument_id is not None else None,
            start=_parse_optional_date(start),
            end=_parse_optional_date(end),
        )

    def _resolve_asset_class(
        self,
        asset_class: str | None,
        instrument_ids: list[int] | None,
    ) -> str:
        if asset_class is not None:
            return asset_class.lower()
        if instrument_ids and self._lake_market is not None:
            rows = self._lake_market.reference_store.list_instruments(
                instrument_ids=instrument_ids
            )
            classes = {row.asset_class for row in rows}
            if len(classes) == 1:
                return next(iter(classes))
        inferred = _infer_asset_classes_from_instrument_ids(instrument_ids)
        return inferred[0] if len(inferred) == 1 else "stock"

    def _resolve_index_codes(
        self, instrument_ids: list[int] | None
    ) -> list[str] | None:
        if not instrument_ids or self._lake_market is None:
            return None
        mapping = self._lake_market.reference_store.get_ts_codes_by_ids(instrument_ids)
        return list(mapping.values()) if mapping else None

    def _assert_market_bars_allowed(
        self,
        asset_class: str | None,
        *,
        instrument_ids: list[int] | None,
        allow_experimental_data: bool,
    ) -> None:
        dataset_ids = _market_bar_dataset_ids(
            asset_class=asset_class,
            instrument_ids=instrument_ids,
        )
        if not dataset_ids:
            return

        blocked = blocked_catalog_datasets(
            dataset_ids,
            allow_experimental_data=allow_experimental_data,
        )
        if not blocked:
            return

        joined = ", ".join(blocked)
        msg = (
            "market bars query requires experimental dataset or other "
            f"non-initial-focus dataset maturity: {joined}. "
            "Set allow_experimental_data=True only for explicit research use."
        )
        raise AppQueryError(msg)


def _market_bar_dataset_ids(
    *,
    asset_class: str | None,
    instrument_ids: list[int] | None,
) -> tuple[str, ...]:
    if asset_class is not None:
        normalized_asset_class = asset_class.lower()
        explicit_dataset_ids = _MARKET_BAR_DATASETS.get(normalized_asset_class)
        if explicit_dataset_ids is None:
            msg = (
                f"Unsupported market bars asset_class for maturity gate: {asset_class}"
            )
            raise AppQueryError(msg)
        return explicit_dataset_ids

    inferred_asset_classes = _infer_asset_classes_from_instrument_ids(instrument_ids)
    if not inferred_asset_classes:
        return ()

    dataset_ids: list[str] = []
    seen: set[str] = set()
    for inferred_asset_class in inferred_asset_classes:
        for dataset_id in _MARKET_BAR_DATASETS.get(inferred_asset_class, ()):
            if dataset_id not in seen:
                seen.add(dataset_id)
                dataset_ids.append(dataset_id)
    return tuple(dataset_ids)


def _infer_asset_classes_from_instrument_ids(
    instrument_ids: list[int] | None,
) -> tuple[str, ...]:
    if not instrument_ids:
        return ()

    asset_classes: list[str] = []
    seen: set[str] = set()
    for instrument_id in sorted(set(instrument_ids)):
        try:
            asset_class = InstrumentIdRange.detect_asset_class([instrument_id])
        except ValueError:
            continue
        if asset_class in seen:
            continue
        seen.add(asset_class)
        asset_classes.append(asset_class)
    return tuple(asset_classes)
