"""
Single-authority CN equity board normalization and stock/ETF physical price limits.

Implements ``local-213`` D2:
- Canonical board enum normalization (``"main" | "chinext" | "star" | "bse"``)
  across security master bootstrap, Wave 1 refresh, and ``equity_daily``.
- Stock & ETF dual-track physical price limits:
  exchange limits preferred (``stk_limit`` 2007-01-04+, ``etf_limit`` 2019-06-26+),
  sentinel cleaning (``up_limit >= 9999.0`` & ``up_limit / pre_close > 5.0``),
  exact ``Decimal`` ``ROUND_HALF_UP`` rule fallback for pre-coverage history,
  2026-07-06 main-board ST 5% -> 10% regime switch, and dual-track divergence
  reporting (``PRICE_LIMIT_RULE_DIVERGENCE``).
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Final, Literal

import polars as pl

__all__ = [
    "BSE_LAUNCH_DATE",
    "CHINEXT_20PCT_START",
    "ETF_LIMIT_AVAILABLE_FROM",
    "MAIN_REG_START",
    "MAIN_ST_10PCT_START",
    "STAR_START",
    "STK_LIMIT_AVAILABLE_FROM",
    "BoardCode",
    "DelistingContext",
    "LimitSource",
    "PriceLimitDivergence",
    "apply_etf_price_limits",
    "apply_stock_price_limits",
    "compute_rule_limits",
    "derive_etf_limit_flags",
    "derive_stock_limit_flags",
    "normalize_cn_equity_board",
    "resolve_etf_limit_rule",
    "resolve_stock_limit_rule",
]


@dataclass(frozen=True, slots=True)
class DelistingContext:
    """Optional delisting consolidation context for A-share price-limit rules."""

    delist_date: date | None = None
    stock_name: str | None = None
    open_dates_sorted: Sequence[date] | None = None


type BoardCode = Literal["main", "chinext", "star", "bse"]
type LimitSource = Literal["exchange", "rule_fallback"]

STK_LIMIT_AVAILABLE_FROM: Final[date] = date(2007, 1, 4)
ETF_LIMIT_AVAILABLE_FROM: Final[date] = date(2019, 6, 26)
STAR_START: Final[date] = date(2019, 7, 22)
CHINEXT_20PCT_START: Final[date] = date(2020, 8, 24)
BSE_LAUNCH_DATE: Final[date] = date(2021, 11, 15)
MAIN_REG_START: Final[date] = date(2023, 4, 10)
MAIN_ST_10PCT_START: Final[date] = date(2026, 7, 6)

_STOCK_TICK: Final[Decimal] = Decimal("0.01")
_ETF_TICK: Final[Decimal] = Decimal("0.001")
_STOCK_LIMIT_EPS: Final[float] = 1e-4
_ETF_LIMIT_EPS: Final[float] = 5e-4
_SENTINEL_MIN_PRICE: Final[float] = 9999.0
_SENTINEL_MIN_RATIO: Final[float] = 5.0

_EXPLICIT_BOARD_MAP: Final[dict[str, BoardCode]] = {
    "主板": "main",
    "中小板": "main",
    "MAIN": "main",
    "main": "main",
    "创业板": "chinext",
    "CHINEXT": "chinext",
    "chinext": "chinext",
    "科创板": "star",
    "CDR": "star",
    "STAR": "star",
    "star": "star",
    "北交所": "bse",
    "BSE": "bse",
    "bse": "bse",
}


@dataclass(frozen=True, slots=True)
class PriceLimitDivergence:
    """Single row where exchange limit diverged from local rule by > 1 tick."""

    instrument_id: int
    ts_code: str
    trade_date: date
    limit_rule: str
    exchange_up_limit: float
    rule_up_limit: float


def normalize_cn_equity_board(raw_market: str | None, ts_code: str) -> BoardCode:
    """Normalize raw Tushare/Chinese market label and code prefix to canonical board."""
    cleaned = (raw_market or "").strip()
    mapped = _EXPLICIT_BOARD_MAP.get(cleaned) or _EXPLICIT_BOARD_MAP.get(
        cleaned.upper()
    )
    if mapped is not None:
        return mapped
    code = ts_code.strip().upper()
    if code.endswith(".BJ"):
        return "bse"
    if code.startswith(("688", "689")):
        return "star"
    if code.startswith(("300", "301", "302")):
        return "chinext"
    return "main"


def compute_rule_limits(
    pre_close: float,
    pct: float,
    tick: Decimal,
) -> tuple[float, float]:
    """Compute exact ``ROUND_HALF_UP`` up/down limits to ``tick``."""
    prev = Decimal(str(pre_close))
    ratio = Decimal(str(pct))
    up = (prev * (Decimal("1") + ratio)).quantize(tick, rounding=ROUND_HALF_UP)
    down = (prev * (Decimal("1") - ratio)).quantize(tick, rounding=ROUND_HALF_UP)
    return float(up), float(down)


def _is_unrestricted_sentinel(up_limit: float | None, pre_close: float | None) -> bool:
    if up_limit is None or not math.isfinite(up_limit):
        return False
    if up_limit < _SENTINEL_MIN_PRICE:
        return False
    if pre_close is None or not math.isfinite(pre_close) or pre_close <= 0.0:
        return True
    return (up_limit / pre_close) > _SENTINEL_MIN_RATIO


_UNRESTRICTED_TRADING_DAYS: Final[int] = 5
_UNRESTRICTED_CALENDAR_DAYS: Final[int] = 6
_NEW_LISTING_DIVERGENCE_DAYS: Final[int] = 7
_DELISTING_CONSOLIDATION_TRADING_DAYS: Final[int] = 15
_DELISTING_CONSOLIDATION_CALENDAR_DAYS: Final[int] = 25
_ETF_30PCT_THRESHOLD: Final[float] = 0.295
_ETF_20PCT_THRESHOLD: Final[float] = 0.195


def _resolve_chinext_limit_rule(
    *,
    is_st: bool,
    trade_date: date,
    is_first_day: bool,
    within_first_5_days: bool,
) -> tuple[str, float | None]:
    if trade_date >= CHINEXT_20PCT_START:
        return (
            ("unrestricted", None) if within_first_5_days else ("chinext_20pct", 0.20)
        )
    if is_first_day:
        return "ipo_44pct", 0.44
    return ("st_5pct", 0.05) if is_st else ("chinext_10pct", 0.10)


def _resolve_main_limit_rule(
    *,
    is_st: bool,
    trade_date: date,
    is_first_day: bool,
    within_first_5_days: bool,
) -> tuple[str, float | None]:
    if is_st:
        return (
            ("main_st_10pct", 0.10)
            if trade_date >= MAIN_ST_10PCT_START
            else ("st_5pct", 0.05)
        )
    if trade_date >= MAIN_REG_START:
        return ("unrestricted", None) if within_first_5_days else ("main_10pct", 0.10)
    return ("ipo_44pct", 0.44) if is_first_day else ("main_10pct", 0.10)


def _is_in_delisting_consolidation(
    *,
    trade_date: date,
    delist_date: date | None,
    stock_name: str | None,
    open_dates_sorted: Sequence[date] | None,
) -> tuple[bool, bool]:
    """
    Detect 15-trading-day A-share delisting consolidation period (退市整理期).

    Returns ``(in_delisting_period, is_first_day_unrestricted)``.
    """
    name_clean = (stock_name or "").strip()
    name_has_delist_tag = "退" in name_clean
    if delist_date is not None and trade_date <= delist_date:
        if (
            open_dates_sorted
            and open_dates_sorted[0] <= trade_date
            and delist_date <= open_dates_sorted[-1]
        ):
            t_idx = bisect.bisect_left(open_dates_sorted, trade_date)
            d_idx = bisect.bisect_left(open_dates_sorted, delist_date)
            remaining = d_idx - t_idx
            if 0 <= remaining <= _DELISTING_CONSOLIDATION_TRADING_DAYS:
                is_first = remaining == _DELISTING_CONSOLIDATION_TRADING_DAYS
                return True, is_first
        else:
            cal_rem = (delist_date - trade_date).days
            if 0 <= cal_rem <= _DELISTING_CONSOLIDATION_CALENDAR_DAYS:
                return True, False
    if name_has_delist_tag:
        return True, False
    return False, False


def resolve_stock_limit_rule(
    *,
    board: BoardCode,
    is_st: bool,
    trade_date: date,
    list_date: date | None = None,
    trading_days_since_list: int | None = None,
    delisting: DelistingContext | None = None,
) -> tuple[str, float | None]:
    """Return ``(limit_rule, pct_or_none_for_unrestricted)`` under A-share regime."""
    if delisting is not None:
        in_delist, is_delist_first = _is_in_delisting_consolidation(
            trade_date=trade_date,
            delist_date=delisting.delist_date,
            stock_name=delisting.stock_name,
            open_dates_sorted=delisting.open_dates_sorted,
        )
        if in_delist:
            if is_delist_first:
                return "unrestricted", None
            delist_rate = 0.20 if board in ("star", "chinext") else 0.10
            return "delisting_period", delist_rate

    is_first_day = list_date is not None and trade_date == list_date
    within_first_5_days = (
        trading_days_since_list is not None
        and 0 <= trading_days_since_list < _UNRESTRICTED_TRADING_DAYS
    ) or (
        trading_days_since_list is None
        and list_date is not None
        and 0 <= (trade_date - list_date).days <= _UNRESTRICTED_CALENDAR_DAYS
    )

    if board == "bse":
        return ("unrestricted", None) if is_first_day else ("bse_30pct", 0.30)
    if board == "star":
        return ("unrestricted", None) if within_first_5_days else ("star_20pct", 0.20)
    if board == "chinext":
        return _resolve_chinext_limit_rule(
            is_st=is_st,
            trade_date=trade_date,
            is_first_day=is_first_day,
            within_first_5_days=within_first_5_days,
        )
    return _resolve_main_limit_rule(
        is_st=is_st,
        trade_date=trade_date,
        is_first_day=is_first_day,
        within_first_5_days=within_first_5_days,
    )


def resolve_etf_limit_rule(
    *,
    ts_code: str,
    trade_date: date,
    master_limit_pct: float | None,
) -> tuple[str, float]:
    """Resolve effective ETF price limit rule and percentage for ``trade_date``."""
    raw_pct = (
        float(master_limit_pct)
        if master_limit_pct is not None
        and math.isfinite(float(master_limit_pct))
        and 0.0 < float(master_limit_pct) < 1.0
        else 0.10
    )
    if raw_pct >= _ETF_30PCT_THRESHOLD:
        return "etf_30pct", 0.30
    if raw_pct >= _ETF_20PCT_THRESHOLD:
        code = ts_code.strip().upper()
        effective_start = STAR_START if code.startswith("588") else CHINEXT_20PCT_START
        if trade_date >= effective_start:
            return "etf_20pct", 0.20
    return "etf_10pct", 0.10


def _opt_finite_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    val = float(value) if isinstance(value, (int, float, Decimal, str)) else None
    if val is None or not math.isfinite(val):
        return None
    return val


def _extract_ex_date_keys(
    dividend_ex_dates: pl.DataFrame | None,
) -> set[tuple[int, date]]:
    if dividend_ex_dates is None or dividend_ex_dates.is_empty():
        return set()
    cols = set(dividend_ex_dates.columns)
    date_col = (
        "ex_date"
        if "ex_date" in cols
        else "trade_date"
        if "trade_date" in cols
        else None
    )
    if date_col is None or "instrument_id" not in cols:
        return set()
    keys: set[tuple[int, date]] = set()
    for iid, dt in dividend_ex_dates.select(["instrument_id", date_col]).iter_rows():
        if iid is not None and isinstance(dt, date):
            keys.add((int(iid), dt))
    return keys


@dataclass(frozen=True, slots=True)
class _StockLimitRowResult:
    board: str
    up_limit: float | None
    down_limit: float | None
    limit_rule: str
    limit_source: LimitSource
    is_limit_up: bool
    is_limit_down: bool
    is_one_word_limit: bool
    divergence: PriceLimitDivergence | None = None


def _trading_days_since_list(
    list_date_val: date | None,
    t_date: date,
    open_dates_sorted: Sequence[date] | None,
) -> int | None:
    if list_date_val is None or open_dates_sorted is None or not open_dates_sorted:
        return None
    if t_date < list_date_val:
        return None
    if list_date_val < open_dates_sorted[0] or t_date > open_dates_sorted[-1]:
        return None
    start_idx = bisect.bisect_left(open_dates_sorted, list_date_val)
    end_idx = bisect.bisect_left(open_dates_sorted, t_date)
    return max(0, end_idx - start_idx)


def _evaluate_stock_limit_row(
    row: dict[str, object],
    *,
    has_list_date: bool,
    ex_keys: set[tuple[int, date]],
    tick_float: float,
    open_dates_sorted: Sequence[date] | None = None,
) -> _StockLimitRowResult:
    iid = int(str(row["instrument_id"]))
    ticker = str(row.get("ticker") or row.get("ts_code") or "")
    t_date_raw = row["trade_date"]
    if not isinstance(t_date_raw, date):
        raise TypeError(f"Expected date for trade_date, got {type(t_date_raw)!r}")
    t_date = t_date_raw
    raw_board = row.get("board")
    board = normalize_cn_equity_board(
        raw_board if isinstance(raw_board, str) else None, ticker
    )
    list_d = row.get("list_date") if has_list_date else None
    list_date_val = list_d if isinstance(list_d, date) else None
    delist_d = row.get("delist_date")
    delist_date_val = delist_d if isinstance(delist_d, date) else None
    raw_name = row.get("stock_name")
    stock_name_val = raw_name if isinstance(raw_name, str) else None

    ex_up = _opt_finite_float(row.get("up_limit"))
    ex_down = _opt_finite_float(row.get("down_limit"))
    pre_close = _opt_finite_float(row.get("pre_close"))
    close_f = _opt_finite_float(row.get("close"))
    high_f = _opt_finite_float(row.get("high"))
    low_f = _opt_finite_float(row.get("low"))

    td_since_list = _trading_days_since_list(list_date_val, t_date, open_dates_sorted)
    rule_name, rule_rate = resolve_stock_limit_rule(
        board=board,
        is_st=bool(row.get("is_st") or False),
        trade_date=t_date,
        list_date=list_date_val,
        trading_days_since_list=td_since_list,
        delisting=DelistingContext(
            delist_date=delist_date_val,
            stock_name=stock_name_val,
            open_dates_sorted=open_dates_sorted,
        ),
    )

    # Tushare returns 99999.99 / 99999.999 sentinel on unrestricted IPO days.
    if _is_unrestricted_sentinel(ex_up, pre_close):
        return _StockLimitRowResult(
            board=board,
            up_limit=None,
            down_limit=None,
            limit_rule="unrestricted",
            limit_source="exchange",
            is_limit_up=False,
            is_limit_down=False,
            is_one_word_limit=False,
        )

    divergence: PriceLimitDivergence | None = None
    if ex_up is not None and ex_down is not None and ex_up > 0.0 and ex_down > 0.0:
        final_up, final_down, source_tag = ex_up, ex_down, "exchange"
        is_new_listing = (
            td_since_list is not None and td_since_list < _UNRESTRICTED_TRADING_DAYS
        ) or (
            td_since_list is None
            and list_date_val is not None
            and 0 <= (t_date - list_date_val).days <= _NEW_LISTING_DIVERGENCE_DAYS
        )
        if (
            rule_rate is not None
            and pre_close is not None
            and pre_close > 0.0
            and (iid, t_date) not in ex_keys
            and not is_new_listing
        ):
            rule_up, _ = compute_rule_limits(pre_close, rule_rate, _STOCK_TICK)
            if abs(final_up - rule_up) > tick_float + 1e-9:
                divergence = PriceLimitDivergence(
                    instrument_id=iid,
                    ts_code=ticker,
                    trade_date=t_date,
                    limit_rule=rule_name,
                    exchange_up_limit=final_up,
                    rule_up_limit=rule_up,
                )
    elif rule_rate is not None and pre_close is not None and pre_close > 0.0:
        final_up, final_down = compute_rule_limits(pre_close, rule_rate, _STOCK_TICK)
        source_tag = "rule_fallback"
    else:
        final_up, final_down = None, None
        source_tag = (
            "exchange" if t_date >= STK_LIMIT_AVAILABLE_FROM else "rule_fallback"
        )

    lim_up = (
        final_up is not None
        and close_f is not None
        and close_f >= final_up - _STOCK_LIMIT_EPS
    )
    lim_down = (
        final_down is not None
        and close_f is not None
        and close_f <= final_down + _STOCK_LIMIT_EPS
    )
    one_word = (
        (lim_up or lim_down)
        and high_f is not None
        and low_f is not None
        and abs(high_f - low_f) < _STOCK_LIMIT_EPS
    )
    return _StockLimitRowResult(
        board=board,
        up_limit=final_up,
        down_limit=final_down,
        limit_rule=rule_name,
        limit_source=source_tag,
        is_limit_up=lim_up,
        is_limit_down=lim_down,
        is_one_word_limit=one_word,
        divergence=divergence,
    )


def apply_stock_price_limits(
    frame: pl.DataFrame,
    *,
    dividend_ex_dates: pl.DataFrame | None = None,
    open_dates: Sequence[date] | None = None,
) -> tuple[pl.DataFrame, list[PriceLimitDivergence]]:
    """Apply canonical board, sentinel cleaning, rule fallback, and dual-track check."""
    if frame.is_empty():
        return (
            frame.with_columns(pl.lit(None, dtype=pl.String).alias("limit_source"))
            if "limit_source" not in frame.columns
            else frame,
            [],
        )

    ex_keys = _extract_ex_date_keys(dividend_ex_dates)
    has_list_date = "list_date" in frame.columns
    tick_float = float(_STOCK_TICK)
    open_dates_sorted = sorted(open_dates) if open_dates else None

    boards: list[str] = []
    up_limits: list[float | None] = []
    down_limits: list[float | None] = []
    limit_rules: list[str] = []
    limit_sources: list[str] = []
    is_lim_ups: list[bool] = []
    is_lim_downs: list[bool] = []
    is_one_words: list[bool] = []
    divergences: list[PriceLimitDivergence] = []

    for row in frame.to_dicts():
        res = _evaluate_stock_limit_row(
            row,
            has_list_date=has_list_date,
            ex_keys=ex_keys,
            tick_float=tick_float,
            open_dates_sorted=open_dates_sorted,
        )
        boards.append(res.board)
        up_limits.append(res.up_limit)
        down_limits.append(res.down_limit)
        limit_rules.append(res.limit_rule)
        limit_sources.append(res.limit_source)
        is_lim_ups.append(res.is_limit_up)
        is_lim_downs.append(res.is_limit_down)
        is_one_words.append(res.is_one_word_limit)
        if res.divergence is not None:
            divergences.append(res.divergence)

    updated = frame.with_columns(
        pl.Series("board", boards, dtype=pl.String),
        pl.Series("up_limit", up_limits, dtype=pl.Float64),
        pl.Series("down_limit", down_limits, dtype=pl.Float64),
        pl.Series("limit_rule", limit_rules, dtype=pl.String),
        pl.Series("limit_source", limit_sources, dtype=pl.String),
        pl.Series("is_limit_up", is_lim_ups, dtype=pl.Boolean),
        pl.Series("is_limit_down", is_lim_downs, dtype=pl.Boolean),
        pl.Series("is_one_word_limit", is_one_words, dtype=pl.Boolean),
    )
    return updated, divergences


@dataclass(frozen=True, slots=True)
class _EtfLimitRowResult:
    """Evaluated physical ETF price limit row output."""

    up_limit: float | None
    down_limit: float | None
    limit_rule: str
    limit_source: LimitSource
    is_limit_up: bool
    is_limit_down: bool
    divergence: PriceLimitDivergence | None


def _evaluate_etf_limit_row(
    row: dict[str, object],
    *,
    ex_keys: set[tuple[int, date]],
    tick_float: float,
) -> _EtfLimitRowResult:
    iid = int(str(row["instrument_id"]))
    ticker = str(row.get("ticker") or row.get("ts_code") or "")
    t_date = row["trade_date"]
    if not isinstance(t_date, date):
        msg = f"Expected date trade_date, got {t_date!r}"
        raise TypeError(msg)
    master_pct = _opt_finite_float(
        row.get("price_limit_rate")
        if "price_limit_rate" in row
        else row.get("limit_pct")
    )
    rule_name, rule_pct = resolve_etf_limit_rule(
        ts_code=ticker,
        trade_date=t_date,
        master_limit_pct=master_pct,
    )
    ex_up = _opt_finite_float(row.get("up_limit"))
    ex_down = _opt_finite_float(row.get("down_limit"))
    pre_close = _opt_finite_float(row.get("pre_close"))
    close_f = _opt_finite_float(row.get("close"))

    if _is_unrestricted_sentinel(ex_up, pre_close):
        return _EtfLimitRowResult(
            up_limit=None,
            down_limit=None,
            limit_rule="unrestricted",
            limit_source="exchange",
            is_limit_up=False,
            is_limit_down=False,
            divergence=None,
        )

    divergence: PriceLimitDivergence | None = None
    if (
        t_date >= ETF_LIMIT_AVAILABLE_FROM
        and ex_up is not None
        and ex_down is not None
        and ex_up > 0.0
        and ex_down > 0.0
    ):
        final_up, final_down = ex_up, ex_down
        source_tag: LimitSource = "exchange"
        if pre_close is not None and pre_close > 0.0 and (iid, t_date) not in ex_keys:
            rule_up, _ = compute_rule_limits(pre_close, rule_pct, _ETF_TICK)
            if abs(final_up - rule_up) > tick_float + 1e-9:
                divergence = PriceLimitDivergence(
                    instrument_id=iid,
                    ts_code=ticker,
                    trade_date=t_date,
                    limit_rule=rule_name,
                    exchange_up_limit=final_up,
                    rule_up_limit=rule_up,
                )
    elif pre_close is not None and pre_close > 0.0:
        final_up, final_down = compute_rule_limits(pre_close, rule_pct, _ETF_TICK)
        source_tag = "rule_fallback"
    else:
        final_up, final_down = None, None
        source_tag = (
            "exchange" if t_date >= ETF_LIMIT_AVAILABLE_FROM else "rule_fallback"
        )

    lim_up = (
        final_up is not None
        and close_f is not None
        and close_f >= final_up - _ETF_LIMIT_EPS
    )
    lim_down = (
        final_down is not None
        and close_f is not None
        and close_f <= final_down + _ETF_LIMIT_EPS
    )
    return _EtfLimitRowResult(
        up_limit=final_up,
        down_limit=final_down,
        limit_rule=rule_name,
        limit_source=source_tag,
        is_limit_up=lim_up,
        is_limit_down=lim_down,
        divergence=divergence,
    )


def apply_etf_price_limits(
    frame: pl.DataFrame,
    *,
    dividend_ex_dates: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, list[PriceLimitDivergence]]:
    """Attach physical ETF price limit columns (``etf_limit`` + ``0.001`` fallback)."""
    if frame.is_empty():
        return (
            frame.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("up_limit"),
                pl.lit(None, dtype=pl.Float64).alias("down_limit"),
                pl.lit(None, dtype=pl.String).alias("limit_rule"),
                pl.lit(None, dtype=pl.String).alias("limit_source"),
                pl.lit(False, dtype=pl.Boolean).alias("is_limit_up"),
                pl.lit(False, dtype=pl.Boolean).alias("is_limit_down"),
            ),
            [],
        )

    ex_keys = _extract_ex_date_keys(dividend_ex_dates)
    tick_float = float(_ETF_TICK)
    results = [
        _evaluate_etf_limit_row(row, ex_keys=ex_keys, tick_float=tick_float)
        for row in frame.to_dicts()
    ]
    divergences = [r.divergence for r in results if r.divergence is not None]
    updated = frame.with_columns(
        pl.Series("up_limit", [r.up_limit for r in results], dtype=pl.Float64),
        pl.Series("down_limit", [r.down_limit for r in results], dtype=pl.Float64),
        pl.Series("limit_rule", [r.limit_rule for r in results], dtype=pl.String),
        pl.Series("limit_source", [r.limit_source for r in results], dtype=pl.String),
        pl.Series("is_limit_up", [r.is_limit_up for r in results], dtype=pl.Boolean),
        pl.Series(
            "is_limit_down", [r.is_limit_down for r in results], dtype=pl.Boolean
        ),
    )
    return updated, divergences


def derive_stock_limit_flags(frame: pl.DataFrame) -> pl.DataFrame:
    """Vectorized on-read derivation of stock limit & one-word-limit flags."""
    if frame.is_empty():
        return frame.with_columns(
            pl.lit(False, dtype=pl.Boolean).alias("is_limit_up"),
            pl.lit(False, dtype=pl.Boolean).alias("is_limit_down"),
            pl.lit(False, dtype=pl.Boolean).alias("is_one_word_limit"),
        )
    has_up = "up_limit" in frame.columns and "close" in frame.columns
    has_down = "down_limit" in frame.columns and "close" in frame.columns
    lim_up = (
        (
            pl.col("up_limit").is_not_null()
            & pl.col("close").is_not_null()
            & (pl.col("close") >= pl.col("up_limit") - _STOCK_LIMIT_EPS)
        )
        if has_up
        else pl.lit(False)
    )
    lim_down = (
        (
            pl.col("down_limit").is_not_null()
            & pl.col("close").is_not_null()
            & (pl.col("close") <= pl.col("down_limit") + _STOCK_LIMIT_EPS)
        )
        if has_down
        else pl.lit(False)
    )
    if "high" in frame.columns and "low" in frame.columns:
        one_word = (
            (lim_up | lim_down)
            & pl.col("high").is_not_null()
            & pl.col("low").is_not_null()
            & ((pl.col("high") - pl.col("low")).abs() < _STOCK_LIMIT_EPS)
        )
    else:
        one_word = pl.lit(False)
    return frame.with_columns(
        lim_up.fill_null(False).alias("is_limit_up"),
        lim_down.fill_null(False).alias("is_limit_down"),
        one_word.fill_null(False).alias("is_one_word_limit"),
    )


def derive_etf_limit_flags(frame: pl.DataFrame) -> pl.DataFrame:
    """Vectorized on-read derivation of ETF ``is_limit_up`` / ``is_limit_down``."""
    if frame.is_empty():
        return frame.with_columns(
            pl.lit(False, dtype=pl.Boolean).alias("is_limit_up"),
            pl.lit(False, dtype=pl.Boolean).alias("is_limit_down"),
        )
    lim_up = (
        (
            pl.col("up_limit").is_not_null()
            & pl.col("close").is_not_null()
            & (pl.col("close") >= pl.col("up_limit") - _ETF_LIMIT_EPS)
        )
        if "up_limit" in frame.columns and "close" in frame.columns
        else pl.lit(False)
    )
    lim_down = (
        (
            pl.col("down_limit").is_not_null()
            & pl.col("close").is_not_null()
            & (pl.col("close") <= pl.col("down_limit") + _ETF_LIMIT_EPS)
        )
        if "down_limit" in frame.columns and "close" in frame.columns
        else pl.lit(False)
    )
    return frame.with_columns(
        lim_up.fill_null(False).alias("is_limit_up"),
        lim_down.fill_null(False).alias("is_limit_down"),
    )
