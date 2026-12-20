"""Watchlist mixed-date / common-day quotes query service (Lake v2 + QueryClock)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.market_types import AdjType
from ditto_kernel.query_clock import POST_CLOSE, QueryClock

from ditto_application.queries.metadata import MetadataQueryFacade

__all__ = [
    "WatchlistMissingReason",
    "WatchlistQuoteItem",
    "WatchlistQuotesMode",
    "WatchlistQuotesQueryService",
    "WatchlistQuotesView",
]

type WatchlistQuotesMode = Literal["latest", "common_date"]
type WatchlistMissingReason = Literal["NO_QUOTE_ON_DATE", "NO_HISTORY"]

_MIN_HISTORY_FOR_CHANGE = 2
_EMPTY_BARS_SCHEMA = {
    "instrument_id": pl.Int64,
    "trade_date": pl.Date,
    "close": pl.Float64,
}


@dataclass(frozen=True, slots=True)
class WatchlistQuoteItem:
    """Single instrument quote row with explicit date and missing-reason semantics."""

    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    quote_date: date | None
    close: float | None
    prev_close: float | None
    change: float | None
    change_pct: float | None
    waiting_update: bool
    missing_reason: WatchlistMissingReason | None = None


@dataclass(frozen=True, slots=True)
class WatchlistQuotesView:
    """Watchlist quotes batch with independent per-asset-class latest dates."""

    mode: WatchlistQuotesMode
    common_trade_date: date | None
    asset_class_latest_dates: dict[str, date | None]
    items: tuple[WatchlistQuoteItem, ...]


def _effective_daily_cutoff(clock: QueryClock | None) -> date | None:
    """Translate ``QueryClock`` into an inclusive upper bound on ``trade_date``."""
    if clock is None:
        return None
    if clock.phase != POST_CLOSE:
        return clock.as_of_date - timedelta(days=1)
    return clock.as_of_date


class WatchlistQuotesQueryService:
    """Resolve Watchlist quotes from Lake v2 without leakage or zero-fill."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        metadata_facade: MetadataQueryFacade | None = None,
    ) -> None:
        self._lake_market = lake_market
        self._metadata = metadata_facade

    def _resolve_metadata(
        self,
        ordered_ids: Sequence[int],
    ) -> tuple[dict[int, Mapping[str, object]], dict[str, list[int]], dict[str, int]]:
        meta_by_id: dict[int, Mapping[str, object]] = {}
        ids_by_asset_class: dict[str, list[int]] = {}
        index_code_to_id: dict[str, int] = {}

        masters = {
            row.instrument_id: row
            for row in self._lake_market.reference_store.list_instruments(
                instrument_ids=ordered_ids
            )
        }
        for iid in ordered_ids:
            master = masters.get(iid)
            if master is not None:
                found: Mapping[str, object] = {
                    "instrument_id": master.instrument_id,
                    "ticker": master.ticker,
                    "ts_code": master.ts_code,
                    "name": master.name,
                    "asset_class": master.asset_class,
                }
            elif self._metadata is not None:
                found_meta = self._metadata.get_instrument(iid)
                found = (
                    found_meta
                    if found_meta is not None
                    else {
                        "instrument_id": iid,
                        "ticker": str(iid),
                        "name": f"#{iid}",
                        "asset_class": "unknown",
                    }
                )
            else:
                found = {
                    "instrument_id": iid,
                    "ticker": str(iid),
                    "name": f"#{iid}",
                    "asset_class": "unknown",
                }
            meta_by_id[iid] = found
            ac = str(found.get("asset_class") or "unknown").lower()
            if ac != "unknown":
                ids_by_asset_class.setdefault(ac, []).append(iid)
                if ac == "index":
                    code = str(found.get("ts_code") or found.get("ticker") or "")
                    if code:
                        index_code_to_id[code] = iid
        return meta_by_id, ids_by_asset_class, index_code_to_id

    @staticmethod
    def _group_bar_history(bars: pl.DataFrame) -> dict[int, list[tuple[date, float]]]:
        if bars.is_empty():
            return {}
        normalized = bars
        if normalized.schema.get("trade_date") != pl.Date:
            normalized = normalized.with_columns(
                pl.col("trade_date").cast(pl.String).str.to_date(strict=False)
            )
        normalized = normalized.filter(pl.col("trade_date").is_not_null()).sort(
            ["instrument_id", "trade_date"]
        )
        history_by_id: dict[int, list[tuple[date, float]]] = {}
        for row in normalized.select(
            ["instrument_id", "trade_date", "close"]
        ).iter_rows():
            td_val, close_val = row[1], row[2]
            if isinstance(td_val, date) and close_val is not None:
                history_by_id.setdefault(int(row[0]), []).append(
                    (td_val, float(close_val))
                )
        return history_by_id

    @staticmethod
    def _resolve_common_date(
        *,
        asset_class_latest: Mapping[str, date | None],
        target_date: date | None,
        end_bound: date | None,
    ) -> date | None:
        if target_date is not None:
            return min(target_date, end_bound) if end_bound is not None else target_date
        non_null = [d for d in asset_class_latest.values() if d is not None]
        return min(non_null) if non_null else None

    def get_quotes(
        self,
        *,
        instrument_ids: Sequence[int],
        mode: WatchlistQuotesMode = "latest",
        target_date: date | None = None,
        clock: QueryClock | None = None,
    ) -> WatchlistQuotesView:
        """Compute mixed-date ``latest`` or exact ``common_date`` watchlist quotes."""
        ordered_ids = list(dict.fromkeys(int(i) for i in instrument_ids))
        if not ordered_ids:
            return WatchlistQuotesView(
                mode=mode,
                common_trade_date=target_date,
                asset_class_latest_dates={},
                items=(),
            )

        end_bound = _effective_daily_cutoff(clock)
        effective_end = (
            min(target_date, end_bound)
            if target_date is not None and end_bound is not None
            else (end_bound or target_date)
        )

        meta_by_id, ids_by_asset_class, index_code_to_id = self._resolve_metadata(
            ordered_ids
        )
        bars = self._load_bars(
            ids_by_asset_class=ids_by_asset_class,
            index_code_to_id=index_code_to_id,
            end_date=effective_end,
            clock=clock,
        )
        history_by_id = self._group_bar_history(bars)

        asset_class_latest: dict[str, date | None] = {
            ac: max(
                (hist[-1][0] for iid in ac_ids if (hist := history_by_id.get(iid))),
                default=None,
            )
            for ac, ac_ids in ids_by_asset_class.items()
        }
        market_latest_date = max(
            (d for d in asset_class_latest.values() if d is not None),
            default=None,
        )
        common_trade_date = self._resolve_common_date(
            asset_class_latest=asset_class_latest,
            target_date=target_date,
            end_bound=end_bound,
        )

        items: list[WatchlistQuoteItem] = []
        for iid in ordered_ids:
            meta = meta_by_id[iid]
            ac = str(meta.get("asset_class") or "unknown").lower()
            ticker = str(meta.get("ticker") or iid)
            name = str(meta.get("name") or ticker)
            hist = history_by_id.get(iid, [])
            ac_latest = asset_class_latest.get(ac)
            reference_latest = (
                max(ac_latest, market_latest_date)
                if ac_latest is not None and market_latest_date is not None
                else (market_latest_date or ac_latest)
            )
            if mode == "common_date":
                items.append(
                    self._build_common_date_item(
                        instrument_id=iid,
                        ticker=ticker,
                        name=name,
                        asset_class=ac,
                        hist=hist,
                        common_date=common_trade_date,
                        ac_latest=ac_latest,
                    )
                )
            else:
                items.append(
                    self._build_latest_item(
                        instrument_id=iid,
                        ticker=ticker,
                        name=name,
                        asset_class=ac,
                        hist=hist,
                        reference_latest=reference_latest,
                    )
                )

        return WatchlistQuotesView(
            mode=mode,
            common_trade_date=common_trade_date,
            asset_class_latest_dates=asset_class_latest,
            items=tuple(items),
        )

    def _load_bars(
        self,
        *,
        ids_by_asset_class: dict[str, list[int]],
        index_code_to_id: dict[str, int],
        end_date: date | None,
        clock: QueryClock | None,
    ) -> pl.DataFrame:
        frames: list[pl.DataFrame] = []
        for ac, ac_ids in ids_by_asset_class.items():
            if ac in {"stock", "etf"}:
                dataset_key = "etf_bars_nav_daily" if ac == "etf" else "eq_bars_daily"
                resolved_clock = self._lake_market.resolve_clock(
                    dataset_key,
                    clock=clock,
                    as_of_date=end_date,
                )
                if resolved_clock is None:
                    continue
                asset_literal: Literal["stock", "etf"] = (
                    "etf" if ac == "etf" else "stock"
                )
                df = self._lake_market.bars(
                    asset_class=asset_literal,
                    clock=resolved_clock,
                    end=end_date,
                    instrument_ids=ac_ids,
                    adj=AdjType.NONE,
                )
                if not df.is_empty():
                    frames.append(df.select(["instrument_id", "trade_date", "close"]))
            elif ac == "index" and index_code_to_id:
                resolved_clock = self._lake_market.resolve_clock(
                    "idx_bars_daily",
                    clock=clock,
                    as_of_date=end_date,
                )
                if resolved_clock is None:
                    continue
                idx_df = self._lake_market.query_dataset(
                    "idx_bars_daily",
                    clock=resolved_clock,
                    end=end_date,
                )
                if idx_df.is_empty():
                    continue
                filtered = idx_df.filter(
                    pl.col("index_code").is_in(list(index_code_to_id))
                )
                if not filtered.is_empty():
                    frames.append(
                        filtered.with_columns(
                            pl.col("index_code")
                            .replace_strict(index_code_to_id, return_dtype=pl.Int64)
                            .alias("instrument_id")
                        ).select(["instrument_id", "trade_date", "close"])
                    )
        if not frames:
            return pl.DataFrame(schema=_EMPTY_BARS_SCHEMA)
        return pl.concat(frames, how="vertical_relaxed")

    @staticmethod
    def _build_latest_item(
        *,
        instrument_id: int,
        ticker: str,
        name: str,
        asset_class: str,
        hist: list[tuple[date, float]],
        reference_latest: date | None,
    ) -> WatchlistQuoteItem:
        if not hist:
            return WatchlistQuoteItem(
                instrument_id=instrument_id,
                ticker=ticker,
                name=name,
                asset_class=asset_class,
                quote_date=None,
                close=None,
                prev_close=None,
                change=None,
                change_pct=None,
                waiting_update=(
                    asset_class != "unknown" and reference_latest is not None
                ),
                missing_reason="NO_HISTORY",
            )
        quote_date, close_val = hist[-1]
        prev_close = hist[-2][1] if len(hist) >= _MIN_HISTORY_FOR_CHANGE else None
        change = (close_val - prev_close) if prev_close is not None else None
        change_pct = (
            (change / prev_close)
            if (change is not None and prev_close is not None and prev_close > 0.0)
            else None
        )
        waiting = reference_latest is not None and quote_date < reference_latest
        return WatchlistQuoteItem(
            instrument_id=instrument_id,
            ticker=ticker,
            name=name,
            asset_class=asset_class,
            quote_date=quote_date,
            close=close_val,
            prev_close=prev_close,
            change=change,
            change_pct=change_pct,
            waiting_update=waiting,
            missing_reason=None,
        )

    @staticmethod
    def _build_common_date_item(
        *,
        instrument_id: int,
        ticker: str,
        name: str,
        asset_class: str,
        hist: list[tuple[date, float]],
        common_date: date | None,
        ac_latest: date | None,
    ) -> WatchlistQuoteItem:
        if common_date is None:
            return WatchlistQuoteItem(
                instrument_id=instrument_id,
                ticker=ticker,
                name=name,
                asset_class=asset_class,
                quote_date=None,
                close=None,
                prev_close=None,
                change=None,
                change_pct=None,
                waiting_update=False,
                missing_reason="NO_HISTORY",
            )
        idx = next((i for i, (d, _) in enumerate(hist) if d == common_date), None)
        if idx is None:
            return WatchlistQuoteItem(
                instrument_id=instrument_id,
                ticker=ticker,
                name=name,
                asset_class=asset_class,
                quote_date=None,
                close=None,
                prev_close=None,
                change=None,
                change_pct=None,
                waiting_update=ac_latest is not None and ac_latest >= common_date,
                missing_reason="NO_QUOTE_ON_DATE",
            )
        quote_date, close_val = hist[idx]
        prev_close = hist[idx - 1][1] if idx > 0 else None
        change = (close_val - prev_close) if prev_close is not None else None
        change_pct = (
            (change / prev_close)
            if (change is not None and prev_close is not None and prev_close > 0.0)
            else None
        )
        return WatchlistQuoteItem(
            instrument_id=instrument_id,
            ticker=ticker,
            name=name,
            asset_class=asset_class,
            quote_date=quote_date,
            close=close_val,
            prev_close=prev_close,
            change=change,
            change_pct=change_pct,
            waiting_update=False,
            missing_reason=None,
        )
