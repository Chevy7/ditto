"""Adapter implementing intraday bar, tick, and ephemeral live ports via eltdx."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Final, cast

from ditto_data.intraday_cache.protocols import (
    IntradayBarFetchResult,
    IntradayTickFetchResult,
    LiveAuctionData,
    LiveAuctionPoint,
    LiveBatchQuote,
    LiveFullQuote,
    LiveMarketStat,
    LiveVolumeComparison,
    LiveVolumeComparisonPoint,
    OrderBookLevel,
)
from ditto_data.sources.eltdx.client_pool import EldtxClientPool
from ditto_data.sources.eltdx.guards import (
    SHANGHAI_TZ,
    calibrate_etf_price_scale,
    clean_trade_batch_to_df,
    from_eltdx_symbol,
    normalize_and_split_5m_bars,
    to_eltdx_symbol,
)

__all__ = [
    "ELTDX_XDXR_CATEGORY_LABELS",
    "EldtxCapitalChangeRecord",
    "EldtxDailyBar",
    "EldtxIntradayAdapter",
    "EldtxXdxrRecord",
]

_ELTDX_SOURCE: Final = "eltdx"
_MAX_KLINE_PAGE: Final = 800
_LOTS_TO_SHARES: Final = 100.0
_AUCTION_FREEZE_TIME: Final = time(9, 30, 0)
_CAPITAL_CHANGE_BATCH_SIZE: Final = 75
_CAPITAL_CHANGE_DIVIDEND_CATEGORY: Final = 1

ELTDX_XDXR_CATEGORY_LABELS: Final[dict[int, str]] = {
    1: "dividend_split",
    2: "bonus_shares_listing",
    3: "non_tradable_listing",
    4: "unknown_capital_change",
    5: "capital_change",
    6: "additional_issuance",
    7: "share_repurchase",
    8: "additional_issuance_listing",
    9: "transfer_rights_listing",
    10: "convertible_bond_listing",
    11: "share_split_or_consolidation",
    12: "non_tradable_consolidation",
    13: "call_warrant",
    14: "put_warrant",
}


@dataclass(frozen=True, slots=True)
class EldtxXdxrRecord:
    """One TDX xdxr corporate-action record covering all categories 1..14."""

    ticker: str
    ex_date: date
    category: int
    category_label: str
    c1_value: float = 0.0
    c2_value: float = 0.0
    c3_value: float = 0.0
    c4_value: float = 0.0


@dataclass(frozen=True, slots=True)
class EldtxDailyBar:
    """One unadjusted daily OHLCV bar from TDX quote servers for dual-source audit."""

    ticker: str
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume_shares: float
    amount_cny: float


@dataclass(frozen=True, slots=True)
class EldtxCapitalChangeRecord:
    """One category-1 (除权除息) capital change record from TDX quote servers."""

    ticker: str
    ex_date: date
    cash_per_10_shares: float
    rights_price: float = 0.0
    stock_per_10_shares: float = 0.0
    rights_per_10_shares: float = 0.0


def _default_cst_now() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return int(value)
    return default


def _opt_float(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _iter_objects(value: object) -> tuple[object, ...]:
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        return tuple(cast("Iterable[object]", value))
    return ()


def _call_sub_api(
    client: object,
    sub_api_name: str,
    method_name: str,
    *args: object,
    **kwargs: object,
) -> object:
    sub_api = getattr(client, sub_api_name)
    method = getattr(sub_api, method_name)
    if not callable(method):
        raise TypeError(
            f"{sub_api_name}.{method_name} on {type(client).__name__} is not callable"
        )
    return method(*args, **kwargs)


def _convert_order_book_levels(levels: Sequence[object]) -> tuple[OrderBookLevel, ...]:
    out: list[OrderBookLevel] = []
    for level in levels:
        price = _as_float(getattr(level, "price", 0.0))
        vol_shares = _as_float(getattr(level, "volume", 0)) * _LOTS_TO_SHARES
        out.append(
            OrderBookLevel(
                price=price,
                volume_shares=vol_shares,
                amount_cny=price * vol_shares,
            )
        )
    return tuple(out)


def _to_live_batch_quote(item: object, *, fetched_at: datetime) -> LiveBatchQuote:
    symbol = from_eltdx_symbol(str(getattr(item, "full_code", "")))
    raw_pct = _opt_float(getattr(item, "change_pct", None))
    return LiveBatchQuote(
        symbol=symbol,
        last_price=_as_float(getattr(item, "last_price", 0.0)),
        pre_close=_as_float(getattr(item, "pre_close_price", 0.0)),
        open_price=_as_float(getattr(item, "open_price", 0.0)),
        high_price=_as_float(getattr(item, "high_price", 0.0)),
        low_price=_as_float(getattr(item, "low_price", 0.0)),
        change_rate=round(raw_pct / 100.0, 8) if raw_pct is not None else None,
        volume_shares=_as_float(getattr(item, "total_hand", 0)) * _LOTS_TO_SHARES,
        amount_cny=_as_float(getattr(item, "amount", 0.0)),
        inside_dish_shares=_as_float(getattr(item, "inside_dish", 0)) * _LOTS_TO_SHARES,
        outer_disc_shares=_as_float(getattr(item, "outer_disc", 0)) * _LOTS_TO_SHARES,
        fetched_at=fetched_at,
    )


def _to_live_full_quote(item: object, *, fetched_at: datetime) -> LiveFullQuote:
    symbol = from_eltdx_symbol(str(getattr(item, "full_code", "")))
    raw_pct = _opt_float(getattr(item, "change_pct", None))
    return LiveFullQuote(
        symbol=symbol,
        last_price=_as_float(getattr(item, "last_price", 0.0)),
        pre_close=_as_float(getattr(item, "pre_close_price", 0.0)),
        open_price=_as_float(getattr(item, "open_price", 0.0)),
        high_price=_as_float(getattr(item, "high_price", 0.0)),
        low_price=_as_float(getattr(item, "low_price", 0.0)),
        change_rate=round(raw_pct / 100.0, 8) if raw_pct is not None else None,
        volume_shares=_as_float(getattr(item, "total_hand", 0)) * _LOTS_TO_SHARES,
        amount_cny=_as_float(getattr(item, "amount", 0.0)),
        inside_dish_shares=_as_float(getattr(item, "inside_dish", 0)) * _LOTS_TO_SHARES,
        outer_disc_shares=_as_float(getattr(item, "outer_disc", 0)) * _LOTS_TO_SHARES,
        buy_levels=_convert_order_book_levels(
            _iter_objects(getattr(item, "buy_levels", ()))
        ),
        sell_levels=_convert_order_book_levels(
            _iter_objects(getattr(item, "sell_levels", ()))
        ),
        fetched_at=fetched_at,
    )


def _scale_auction_points(
    raw_series: object,
    *,
    scale: float,
) -> tuple[LiveAuctionPoint, ...]:
    raw_points = (
        _iter_objects(getattr(raw_series, "points", ()))
        if raw_series is not None
        else ()
    )
    out: list[LiveAuctionPoint] = []
    for pt in raw_points:
        price = _as_float(getattr(pt, "price", 0.0)) * scale
        matched = _as_float(getattr(pt, "matched_volume", 0)) * _LOTS_TO_SHARES
        unmatched = _as_float(getattr(pt, "unmatched_volume", 0)) * _LOTS_TO_SHARES
        out.append(
            LiveAuctionPoint(
                time_label=str(getattr(pt, "time_label", "")),
                time_seconds=_as_int(getattr(pt, "time_seconds", 0)),
                price=price,
                matched_volume_shares=matched,
                unmatched_volume_shares=unmatched,
                unmatched_direction=_as_int(getattr(pt, "unmatched_direction_raw", 0)),
            )
        )
    return tuple(out)


class EldtxIntradayAdapter:
    """Unified adapter over ``EldtxClientPool`` implementing all intraday ports."""

    def __init__(
        self,
        *,
        pool: EldtxClientPool,
        cst_clock: Callable[[], datetime] = _default_cst_now,
    ) -> None:
        self._pool = pool
        self._cst_clock = cst_clock

    def close(self) -> None:
        """Close the underlying eltdx socket pool."""
        self._pool.close()

    def fetch_5m_bars(
        self,
        symbol: str,
        *,
        count: int = 800,
        now_cst: datetime | None = None,
    ) -> IntradayBarFetchResult:
        """Fetch raw unadjusted 5m bars split strictly into closed & in-progress."""
        tdx_code = to_eltdx_symbol(symbol)
        resolved_now = now_cst or self._cst_clock()
        raw_bars = self._pool.execute(
            lambda client: self._fetch_paged_5m_bars(client, tdx_code, count)
        )
        closed_df, in_progress_df = normalize_and_split_5m_bars(
            raw_bars, now_cst=resolved_now, bar_time="end"
        )
        return IntradayBarFetchResult(
            closed_bars=closed_df,
            in_progress_bar=in_progress_df,
            source=_ELTDX_SOURCE,
            fetched_at=resolved_now,
        )

    @staticmethod
    def _fetch_paged_5m_bars(client: object, tdx_code: str, count: int) -> list[object]:
        remaining = max(1, count)
        offset = 0
        pages: list[tuple[object, ...]] = []
        while remaining > 0:
            page_count = min(_MAX_KLINE_PAGE, remaining)
            series = _call_sub_api(
                client,
                "bars",
                "get",
                tdx_code,
                period="5m",
                start=offset,
                count=page_count,
                adjust="none",
                bar_time="end",
            )
            page_bars = _iter_objects(getattr(series, "bars", ()))
            if not page_bars:
                break
            pages.append(page_bars)
            if len(page_bars) < page_count:
                break
            offset += len(page_bars)
            remaining -= len(page_bars)
        return [bar for page in reversed(pages) for bar in page]

    def fetch_history_ticks(
        self,
        symbol: str,
        trade_date: date,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> IntradayTickFetchResult:
        """Fetch historical single-day ticks, clean status_5, and calibrate ETFs."""
        tdx_code = to_eltdx_symbol(symbol)
        fetched_at = self._cst_clock()
        batch = self._pool.execute(
            lambda client: _call_sub_api(
                client,
                "trades",
                "all_history_batch",
                tdx_code,
                trade_date,
            )
        )
        ticks_df, scale = clean_trade_batch_to_df(
            batch,
            trade_date=trade_date,
            asset_class=asset_class,
            ref_price=ref_price,
            symbol=symbol,
        )
        return IntradayTickFetchResult(
            ticks=ticks_df,
            scale_normalized=scale,
            source=_ELTDX_SOURCE,
            fetched_at=fetched_at,
        )

    def fetch_today_ticks(
        self,
        symbol: str,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> IntradayTickFetchResult:
        """Fetch current-session ticks, clean status_5, and calibrate ETFs."""
        tdx_code = to_eltdx_symbol(symbol)
        fetched_at = self._cst_clock()
        batch = self._pool.execute(
            lambda client: _call_sub_api(
                client,
                "trades",
                "all_today_batch",
                tdx_code,
            )
        )
        ticks_df, scale = clean_trade_batch_to_df(
            batch,
            trade_date=fetched_at.date(),
            asset_class=asset_class,
            ref_price=ref_price,
            symbol=symbol,
        )
        return IntradayTickFetchResult(
            ticks=ticks_df,
            scale_normalized=scale,
            source=_ELTDX_SOURCE,
            fetched_at=fetched_at,
        )

    def fetch_batch_quotes(self, symbols: Sequence[str]) -> dict[str, LiveBatchQuote]:
        """Fetch lightweight batch snapshots using ``on_missing='skip'``."""
        if not symbols:
            return {}
        tdx_codes = [to_eltdx_symbol(sym) for sym in symbols]
        fetched_at = self._cst_clock()
        raw_items = self._pool.execute(
            lambda client: _call_sub_api(
                client,
                "quotes",
                "get_snapshots",
                tdx_codes,
                on_missing="skip",
            )
        )
        out: dict[str, LiveBatchQuote] = {}
        for item in _iter_objects(raw_items):
            quote = _to_live_batch_quote(item, fetched_at=fetched_at)
            out[quote.symbol] = quote
        return out

    def fetch_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
        """Fetch 5-level depth quotes via ``helpers.full_quotes``."""
        if not symbols:
            return {}
        tdx_codes = [to_eltdx_symbol(sym) for sym in symbols]
        fetched_at = self._cst_clock()
        raw_items = self._pool.execute(
            lambda client: _call_sub_api(
                client,
                "helpers",
                "full_quotes",
                tdx_codes,
            )
        )
        out: dict[str, LiveFullQuote] = {}
        for item in _iter_objects(raw_items):
            quote = _to_live_full_quote(item, fetched_at=fetched_at)
            out[quote.symbol] = quote
        return out

    def fetch_auction_data(
        self,
        symbol: str,
        *,
        trade_date: date | None = None,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> LiveAuctionData:
        """Fetch call-auction summary with L1 ETF price-scale self-calibration."""
        tdx_code = to_eltdx_symbol(symbol)
        fetched_at = self._cst_clock()
        raw = self._pool.execute(
            lambda client: _call_sub_api(
                client,
                "helpers",
                "auction_data",
                tdx_code,
                date=trade_date,
                pre_close_price=ref_price,
            )
        )
        raw_open = _opt_float(getattr(raw, "open_price", None))
        raw_series = getattr(raw, "series", None)
        sample_prices = _collect_auction_sample_prices(raw_open, raw_series)
        resolved_ref = ref_price or _opt_float(getattr(raw, "pre_close_price", None))
        scale, _was_scaled = calibrate_etf_price_scale(
            sample_prices,
            asset_class=asset_class,
            ref_price=resolved_ref,
            symbol=symbol,
        )
        scaled_open = raw_open * scale if raw_open is not None else None
        raw_open_vol_lots = _opt_float(getattr(raw, "open_volume", None))
        open_vol_shares = (
            raw_open_vol_lots * _LOTS_TO_SHARES
            if raw_open_vol_lots is not None
            else None
        )
        open_amount = (
            scaled_open * open_vol_shares
            if scaled_open is not None and open_vol_shares is not None
            else None
        )
        open_change_rate = (
            round((scaled_open - resolved_ref) / resolved_ref, 8)
            if scaled_open is not None and resolved_ref is not None and resolved_ref > 0
            else None
        )
        resolved_date = getattr(raw, "trading_date", None)
        auction_date = (
            resolved_date if isinstance(resolved_date, date) else fetched_at.date()
        )
        frozen = auction_date < fetched_at.date() or (
            auction_date == fetched_at.date()
            and fetched_at.time() >= _AUCTION_FREEZE_TIME
        )
        return LiveAuctionData(
            symbol=from_eltdx_symbol(tdx_code),
            trade_date=auction_date,
            pre_close=resolved_ref,
            open_price=scaled_open,
            open_volume_shares=open_vol_shares,
            open_amount_cny=open_amount,
            open_change_rate=open_change_rate,
            series=_scale_auction_points(raw_series, scale=scale),
            scale_normalized=scale,
            frozen=frozen,
            fetched_at=fetched_at,
        )

    def fetch_market_stat(self) -> LiveMarketStat:
        """Fetch whole-market breadth and limit-up/down counts."""
        fetched_at = self._cst_clock()
        raw = self._pool.execute(
            lambda client: _call_sub_api(client, "helpers", "market_stat")
        )
        return LiveMarketStat(
            up_count=_as_int(getattr(raw, "up_count", 0)),
            down_count=_as_int(getattr(raw, "down_count", 0)),
            neutral_count=_as_int(getattr(raw, "neutral_count", 0)),
            suspended_count=_as_int(getattr(raw, "suspended_count", 0)),
            total_count=_as_int(getattr(raw, "total_count", 0)),
            total_amount_cny=_as_float(getattr(raw, "total_amount", 0.0)),
            total_volume_shares=_as_float(getattr(raw, "total_volume", 0.0))
            * _LOTS_TO_SHARES,
            total_market_cap_cny=_as_float(getattr(raw, "total_market_cap", 0.0)),
            limit_up_count=_as_int(getattr(raw, "limit_up_count", 0)),
            limit_down_count=_as_int(getattr(raw, "limit_down_count", 0)),
            fetched_at=fetched_at,
        )

    def fetch_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
        """Fetch current-vs-previous-day cumulative volume pacing."""
        tdx_code = to_eltdx_symbol(symbol)
        fetched_at = self._cst_clock()
        raw = self._pool.execute(
            lambda client: _call_sub_api(
                client,
                "minutes",
                "volume_comparison",
                tdx_code,
            )
        )
        points = tuple(
            LiveVolumeComparisonPoint(
                index=_as_int(getattr(pt, "index", idx), idx),
                time_label=str(getattr(pt, "time_label", "")),
                prev_cum_volume_shares=_as_float(
                    getattr(pt, "previous_day_cumulative_volume", 0.0)
                )
                * _LOTS_TO_SHARES,
                curr_cum_volume_shares=_as_float(
                    getattr(pt, "current_day_cumulative_volume", 0.0)
                )
                * _LOTS_TO_SHARES,
            )
            for idx, pt in enumerate(_iter_objects(getattr(raw, "points", ())))
        )
        return LiveVolumeComparison(
            symbol=from_eltdx_symbol(tdx_code),
            points=points,
            fetched_at=fetched_at,
        )

    def fetch_suspended_codes(self) -> frozenset[str]:
        """Fetch currently suspended canonical A-share symbols."""
        rows = self._pool.execute(
            lambda client: _call_sub_api(client, "helpers", "latest_suspended")
        )
        return _extract_canonical_codes(rows)

    def fetch_st_codes(self) -> frozenset[str]:
        """Fetch current ST/*ST canonical A-share symbols."""
        rows = self._pool.execute(
            lambda client: _call_sub_api(client, "helpers", "latest_st")
        )
        return _extract_canonical_codes(rows)

    def fetch_all_xdxr_records(
        self,
        symbols: Sequence[str],
        *,
        batch_size: int = _CAPITAL_CHANGE_BATCH_SIZE,
    ) -> tuple[EldtxXdxrRecord, ...]:
        """
        Fetch all TDX ``xdxr`` corporate-action categories (1..14).

        Powers ``local-215`` T3.4 adjustment-factor residual auditing (rights issues,
        share splits/consolidations, ETF split/merge, capital structure changes)
        without consuming Tushare rate limits.
        """
        if not symbols:
            return ()
        step = max(1, batch_size)
        tdx_codes = sorted({to_eltdx_symbol(sym) for sym in symbols if sym.strip()})
        records: list[EldtxXdxrRecord] = []
        for idx in range(0, len(tdx_codes), step):
            batch = tdx_codes[idx : idx + step]
            result = self._pool.execute(
                lambda client, b=batch: _call_sub_api(
                    client, "corporate", "capital_changes", b
                )
            )
            for block in _iter_objects(getattr(result, "blocks", ())):
                raw_code = str(getattr(block, "full_code", "") or "")
                if not raw_code.strip():
                    continue
                canonical = from_eltdx_symbol(raw_code)
                for rec in _iter_objects(getattr(block, "records", ())):
                    raw_cat = getattr(
                        rec, "category_raw", getattr(rec, "category", None)
                    )
                    cat = _as_int(raw_cat, default=0)
                    if cat not in ELTDX_XDXR_CATEGORY_LABELS:
                        continue
                    raw_date = getattr(rec, "date", None)
                    ex_d = _parse_capital_change_date(raw_date)
                    if ex_d is None:
                        continue
                    records.append(
                        EldtxXdxrRecord(
                            ticker=canonical,
                            ex_date=ex_d,
                            category=cat,
                            category_label=ELTDX_XDXR_CATEGORY_LABELS[cat],
                            c1_value=_as_float(getattr(rec, "c1_value", 0.0)),
                            c2_value=_as_float(getattr(rec, "c2_value", 0.0)),
                            c3_value=_as_float(getattr(rec, "c3_value", 0.0)),
                            c4_value=_as_float(getattr(rec, "c4_value", 0.0)),
                        )
                    )
        return tuple(records)

    def fetch_daily_bars(
        self,
        symbol: str,
        *,
        count: int = 10,
    ) -> tuple[EldtxDailyBar, ...]:
        """Fetch recent unadjusted 1d bars from TDX quote servers for audit checks."""
        if not symbol.strip() or count <= 0:
            return ()
        tdx_code = to_eltdx_symbol(symbol)
        canonical = from_eltdx_symbol(tdx_code)
        series = self._pool.execute(
            lambda client: _call_sub_api(
                client,
                "bars",
                "get",
                tdx_code,
                period="1d",
                start=0,
                count=min(_MAX_KLINE_PAGE, count),
                adjust="none",
            )
        )
        out: list[EldtxDailyBar] = []
        for bar in _iter_objects(getattr(series, "bars", ())):
            raw_dt = getattr(
                bar,
                "time",
                getattr(
                    bar,
                    "trading_date",
                    getattr(bar, "datetime", getattr(bar, "date", None)),
                ),
            )
            bar_d = _parse_capital_change_date(raw_dt)
            if bar_d is None:
                continue
            raw_lots = getattr(bar, "volume_lots", None)
            raw_wire = getattr(bar, "volume_wire_value", None)
            if raw_lots is not None:
                vol_shares = _as_float(raw_lots) * _LOTS_TO_SHARES
            elif raw_wire is not None:
                vol_shares = _as_float(raw_wire)
            else:
                vol_shares = (
                    _as_float(getattr(bar, "volume", getattr(bar, "vol", 0.0)))
                    * _LOTS_TO_SHARES
                )
            out.append(
                EldtxDailyBar(
                    ticker=canonical,
                    trade_date=bar_d,
                    open=_as_float(
                        getattr(bar, "open", getattr(bar, "open_price", 0.0))
                    ),
                    high=_as_float(
                        getattr(bar, "high", getattr(bar, "high_price", 0.0))
                    ),
                    low=_as_float(getattr(bar, "low", getattr(bar, "low_price", 0.0))),
                    close=_as_float(
                        getattr(bar, "close", getattr(bar, "close_price", 0.0))
                    ),
                    volume_shares=vol_shares,
                    amount_cny=_as_float(getattr(bar, "amount", 0.0)),
                )
            )
        out.sort(key=lambda item: item.trade_date)
        return tuple(out)

    def fetch_capital_changes(
        self,
        symbols: Sequence[str],
        *,
        batch_size: int = _CAPITAL_CHANGE_BATCH_SIZE,
    ) -> tuple[EldtxCapitalChangeRecord, ...]:
        """
        Fetch category-1 (除权除息) capital changes via ``corporate.capital_changes``.

        Approved by ``local-208`` D6 for weekly cross-source dividend reconciliation
        against Tushare ``ref_dividend`` without consuming Tushare rate limits.
        """
        all_records = self.fetch_all_xdxr_records(symbols, batch_size=batch_size)
        return tuple(
            EldtxCapitalChangeRecord(
                ticker=rec.ticker,
                ex_date=rec.ex_date,
                cash_per_10_shares=rec.c1_value,
                rights_price=rec.c2_value,
                stock_per_10_shares=rec.c3_value,
                rights_per_10_shares=rec.c4_value,
            )
            for rec in all_records
            if rec.category == _CAPITAL_CHANGE_DIVIDEND_CATEGORY
        )


_ISO_DATE_STR_LEN: Final[int] = 10
_COMPACT_DATE_STR_LEN: Final[int] = 8


def _parse_capital_change_date(raw: object) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if raw is None:
        return None
    text = str(raw).strip()
    parsed: date | None = None
    if len(text) >= _ISO_DATE_STR_LEN:
        try:
            parsed = date.fromisoformat(text[:_ISO_DATE_STR_LEN])
        except ValueError:
            parsed = None
    elif len(text) == _COMPACT_DATE_STR_LEN and text.isdigit():
        parsed = date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    return parsed


def _collect_auction_sample_prices(
    raw_open: float | None,
    raw_series: object,
) -> list[float]:
    prices: list[float] = []
    if raw_open is not None and raw_open > 0:
        prices.append(raw_open)
    for pt in _iter_objects(getattr(raw_series, "points", ())):
        px = _opt_float(getattr(pt, "price", None))
        if px is not None and px > 0:
            prices.append(px)
    return prices


def _extract_canonical_codes(rows: object) -> frozenset[str]:
    codes: set[str] = set()
    for row in _iter_objects(rows):
        raw_code = (
            row if isinstance(row, str) else getattr(row, "full_code", None) or ""
        )
        if isinstance(raw_code, str) and raw_code.strip():
            codes.add(from_eltdx_symbol(raw_code))
    return frozenset(codes)
