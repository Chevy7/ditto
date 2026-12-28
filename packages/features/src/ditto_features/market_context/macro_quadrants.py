"""
Pure zero-I/O macro 4-quadrant series alignment & statistical evaluation.

Powers ``GET /api/v1/markets/macro-quadrants`` (CSI300 ERP 10Y percentile bands,
CN-US 10Y yield spread vs USDCNY, Fed net liquidity & 10Y TIPS real yield, and
A-share index futures basis, small-cap turnover share, limit mood, and ALFRED
macro vintage revision pairing) over pre-queried PIT-visible frames.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.scalars import finite_float as _safe_float

__all__ = [
    "CSI300_CODE",
    "CSI500_CODE",
    "CSI1000_CODE",
    "FUTURES_PRODUCTS",
    "GOLD_SYMBOLS",
    "NASDAQ_CODES",
    "USDCNY_SYMBOLS",
    "AlfredVintageRevisionPoint",
    "CnUsSpreadCalcPoint",
    "CnUsSpreadCalcResult",
    "ErpBandCalcPoint",
    "ErpBandCalcResult",
    "FedLiquidityCalcPoint",
    "FedLiquidityCalcResult",
    "FuturesBasisDailyPoint",
    "FuturesBasisSnapshot",
    "LatestValuation",
    "LimitSentimentCalcPoint",
    "align_series_backward",
    "cn_yield_points",
    "compute_alfred_vintage_revisions",
    "compute_cn_us_spread_series",
    "compute_erp_band_series",
    "compute_fed_liquidity_series",
    "compute_futures_basis_series",
    "compute_limit_sentiment_series",
    "compute_small_cap_turnover_share",
    "count_limit_list_on_date",
    "date_value_frame",
    "extract_fred_series",
    "fred_normalized_billions_points",
    "fred_normalized_yield_points",
    "latest_valuation",
    "normalize_usd_billions",
    "normalize_yield_decimal",
    "pick_first_matching_symbol",
]

CSI300_CODE: Final[str] = "000300.SH"
CSI500_CODE: Final[str] = "000905.SH"
CSI1000_CODE: Final[str] = "000852.SH"
FUTURES_PRODUCTS: Final[tuple[str, ...]] = ("IM", "IC", "IF", "IH")
USDCNY_SYMBOLS: Final[tuple[str, ...]] = ("USDCNY", "USDCNH", "USD/CNY", "USD/CNH")
GOLD_SYMBOLS: Final[tuple[str, ...]] = ("XAUUSD", "XAU", "AU", "GOLD", "GC", "AU9999")
NASDAQ_CODES: Final[tuple[str, ...]] = (
    "IXIC",
    "NDX",
    "^IXIC",
    "^NDX",
    "IXIC.GI",
    "NDX.GI",
    "NASDAQ",
)

_LIMIT_UP_TOKENS: Final[frozenset[str]] = frozenset({"U", "UP", "LIMIT_UP"})
_LIMIT_DOWN_TOKENS: Final[frozenset[str]] = frozenset({"D", "DOWN", "LIMIT_DOWN"})
_LIMIT_BROKEN_TOKENS: Final[frozenset[str]] = frozenset({"Z", "BROKEN", "ZHA"})
_MILLION_SERIES_IDS: Final[frozenset[str]] = frozenset({"WALCL", "WTREGEN"})
_PERCENT_FALLBACK_THRESHOLD: Final[float] = 0.25
_PERCENT_DIVISOR: Final[float] = 100.0
_MILLIONS_PER_BILLION: Final[float] = 1000.0
_BILLIONS_PER_TRILLION: Final[float] = 1000.0
_MAX_ALFRED_VINTAGE_DATES: Final[int] = 30


def normalize_yield_decimal(value: float, unit: str | None = None) -> float:
    """Normalize a bond/real yield observation into decimal fraction (0.04 = 4%)."""
    if unit is not None:
        lower = unit.strip().lower()
        if "%" in lower or "percent" in lower or "pct" in lower:
            return value / _PERCENT_DIVISOR
        if "decimal" in lower or "ratio" in lower:
            return value
    if abs(value) >= _PERCENT_FALLBACK_THRESHOLD:
        return value / _PERCENT_DIVISOR
    return value


def normalize_usd_billions(
    value: float,
    *,
    series_id: str | None = None,
    unit: str | None = None,
) -> float:
    """Normalize Fed liquidity series (WALCL/WTREGEN/RRPONTSYD) into billions USD."""
    if unit is not None:
        lower = unit.strip().lower()
        if "百万" in lower or "million" in lower:
            return value / _MILLIONS_PER_BILLION
        if "十亿" in lower or "billion" in lower:
            return value
        if "万亿" in lower or "trillion" in lower:
            return value * _BILLIONS_PER_TRILLION
    if series_id is not None and series_id.upper() in _MILLION_SERIES_IDS:
        return value / _MILLIONS_PER_BILLION
    return value


def extract_fred_series(
    fred_frame: pl.DataFrame,
    *,
    series_id: str,
    indicator_codes: Sequence[str] = (),
) -> pl.DataFrame:
    """Extract one deduplicated ascending ``obs_date`` series from FRED."""
    if fred_frame.is_empty():
        return fred_frame.head(0)
    code_candidates = [series_id, *indicator_codes]
    filtered = fred_frame.filter(
        (pl.col("series_id") == series_id)
        | pl.col("indicator_code").is_in(code_candidates)
    ).filter(pl.col("obs_date").is_not_null() & pl.col("value").is_not_null())
    if filtered.is_empty():
        return filtered
    return (
        filtered.sort(["obs_date", "realtime_start"])
        .unique(subset=["obs_date"], keep="last")
        .sort("obs_date")
    )


def count_limit_list_on_date(
    limit_frame: pl.DataFrame,
    target_date: date | None,
) -> tuple[int, int, int]:
    """Return ``(limit_up, limit_down, broken_limit)`` counts for one date."""
    if limit_frame.is_empty() or target_date is None:
        return 0, 0, 0
    day_df = limit_frame.filter(pl.col("trade_date") == target_date)
    if day_df.is_empty():
        return 0, 0, 0
    up_cnt = 0
    down_cnt = 0
    broken_cnt = 0
    for raw_type in day_df.get_column("limit_type").drop_nulls().to_list():
        token = str(raw_type).strip().upper()
        if token in _LIMIT_UP_TOKENS:
            up_cnt += 1
        elif token in _LIMIT_DOWN_TOKENS:
            down_cnt += 1
        elif token in _LIMIT_BROKEN_TOKENS:
            broken_cnt += 1
    return up_cnt, down_cnt, broken_cnt


def date_value_frame(
    rows: Sequence[tuple[date, float]],
    value_col: str,
) -> pl.DataFrame:
    """Build a sorted unique ``(obs_date, value_col)`` Polars DataFrame."""
    if not rows:
        return pl.DataFrame(schema={"obs_date": pl.Date, value_col: pl.Float64})
    return (
        pl.DataFrame(
            {
                "obs_date": [r[0] for r in rows],
                value_col: [r[1] for r in rows],
            },
            schema={"obs_date": pl.Date, value_col: pl.Float64},
        )
        .unique(subset=["obs_date"], keep="last")
        .sort("obs_date")
    )


def align_series_backward(
    series_map: Mapping[str, pl.DataFrame],
    *,
    start_date: date,
    exact: frozenset[str] = frozenset(),
) -> pl.DataFrame:
    """Align on the union grid, preserving missing quotes for exact series."""
    date_frames = [
        df.select("obs_date") for df in series_map.values() if not df.is_empty()
    ]
    if not date_frames:
        return pl.DataFrame(schema={"obs_date": pl.Date})
    grid = (
        pl.concat(date_frames)
        .filter(pl.col("obs_date") >= start_date)
        .unique(subset=["obs_date"])
        .sort("obs_date")
    )
    if grid.is_empty():
        return grid
    aligned = grid
    for col_name, series_df in series_map.items():
        if series_df.is_empty():
            aligned = aligned.with_columns(
                pl.lit(None, dtype=pl.Float64).alias(col_name)
            )
            continue
        if col_name in exact:
            aligned = aligned.join(
                series_df, on="obs_date", how="left", maintain_order="left"
            )
            continue
        aligned = aligned.join_asof(
            series_df.sort("obs_date"),
            on="obs_date",
            strategy="backward",
        )
    return aligned


def pick_first_matching_symbol(
    frame: pl.DataFrame,
    *,
    code_col: str,
    date_col: str,
    value_col: str,
    candidates: Sequence[str],
) -> tuple[str | None, list[tuple[date, float]]]:
    """Select the first candidate symbol with finite dated observations."""
    if frame.is_empty():
        return None, []
    with_upper = frame.with_columns(
        pl.col(code_col)
        .cast(pl.String)
        .str.strip_chars()
        .str.to_uppercase()
        .alias("_u")
    )
    for target in candidates:
        matched = with_upper.filter(
            (pl.col("_u") == target.upper()) & pl.col(value_col).is_not_null()
        ).sort(date_col)
        if not matched.is_empty():
            raw_symbol = str(matched.get_column(code_col).to_list()[-1])
            pts = [
                (td, val)
                for td, raw_v in matched.select([date_col, value_col]).iter_rows()
                if isinstance(td, date) and (val := _safe_float(raw_v)) is not None
            ]
            if pts:
                return raw_symbol, pts
    return None, []


def fred_normalized_yield_points(
    fred_df: pl.DataFrame,
    *,
    series_id: str,
    indicator_codes: Sequence[str],
) -> list[tuple[date, float]]:
    """Extract & unit-normalize a decimal yield series from FRED vintages."""
    series = extract_fred_series(
        fred_df, series_id=series_id, indicator_codes=indicator_codes
    )
    if series.is_empty():
        return []
    points: list[tuple[date, float]] = []
    for td, raw_v, raw_u in series.select(["obs_date", "value", "unit"]).iter_rows():
        val = _safe_float(raw_v)
        if not isinstance(td, date) or val is None:
            continue
        unit = str(raw_u) if raw_u is not None else None
        points.append((td, normalize_yield_decimal(val, unit)))
    return points


def fred_normalized_billions_points(
    fred_df: pl.DataFrame,
    *,
    series_id: str,
    indicator_codes: Sequence[str],
) -> list[tuple[date, float]]:
    """Extract & unit-normalize a USD billions series from FRED vintages."""
    series = extract_fred_series(
        fred_df, series_id=series_id, indicator_codes=indicator_codes
    )
    if series.is_empty():
        return []
    points: list[tuple[date, float]] = []
    for td, raw_v, raw_u in series.select(["obs_date", "value", "unit"]).iter_rows():
        val = _safe_float(raw_v)
        if not isinstance(td, date) or val is None:
            continue
        unit = str(raw_u) if raw_u is not None else None
        points.append((td, normalize_usd_billions(val, series_id=series_id, unit=unit)))
    return points


def cn_yield_points(cn_df: pl.DataFrame) -> list[tuple[date, float]]:
    """Extract decimal CN 10Y sovereign yield points from CN macro vintages."""
    if cn_df.is_empty():
        return []
    rows = cn_df.filter(
        (pl.col("indicator_code") == "CN_BOND_YIELD_10Y")
        & pl.col("obs_date").is_not_null()
        & pl.col("value").is_not_null()
    ).sort("obs_date")
    points: list[tuple[date, float]] = []
    for td, raw_v in rows.select(["obs_date", "value"]).iter_rows():
        val = _safe_float(raw_v)
        if isinstance(td, date) and val is not None:
            points.append((td, normalize_yield_decimal(val)))
    return points


@dataclass(frozen=True, slots=True)
class ErpBandCalcPoint:
    """Single computed CSI300 ERP observation."""

    trade_date: date
    yield_date: date
    pe_ttm: float
    earnings_yield: float
    cn_10y_yield: float
    erp: float


@dataclass(frozen=True, slots=True)
class ErpBandCalcResult:
    """Computed Q1 CSI300 ERP percentile band summary and series."""

    index_code: str
    latest_date: date | None
    latest_pe_ttm: float | None
    latest_earnings_yield: float | None
    latest_cn_10y_yield: float | None
    latest_erp: float | None
    p20: float | None
    p50: float | None
    p80: float | None
    current_percentile_rank: float | None
    points: tuple[ErpBandCalcPoint, ...]


def _valid_valuations(val_df: pl.DataFrame) -> pl.DataFrame:
    if val_df.is_empty():
        return val_df
    return (
        val_df.filter(
            pl.col("trade_date").is_not_null()
            & pl.col("pe_ttm").is_finite()
            & (pl.col("pe_ttm") > 0.0)
        )
        .select(["trade_date", "pe_ttm"])
        .sort("trade_date")
    )


def _erp_points(
    csi_val: pl.DataFrame, cn_points: Sequence[tuple[date, float]]
) -> list[ErpBandCalcPoint]:
    if csi_val.is_empty() or not cn_points:
        return []
    cn_frame = date_value_frame(cn_points, "cn_10y_yield")
    joined = csi_val.join_asof(
        cn_frame,
        left_on="trade_date",
        right_on="obs_date",
        strategy="backward",
    ).filter(pl.col("cn_10y_yield").is_not_null())
    if joined.is_empty():
        return []

    points: list[ErpBandCalcPoint] = []
    for td, yd, pe_raw, cn_raw in joined.select(
        ["trade_date", "obs_date", "pe_ttm", "cn_10y_yield"]
    ).iter_rows():
        pe_v = _safe_float(pe_raw)
        cn_v = _safe_float(cn_raw)
        if (
            not isinstance(td, date)
            or not isinstance(yd, date)
            or pe_v is None
            or pe_v <= 0.0
            or cn_v is None
        ):
            continue
        ey = 1.0 / pe_v
        erp = ey - cn_v
        points.append(
            ErpBandCalcPoint(
                trade_date=td,
                yield_date=yd,
                pe_ttm=pe_v,
                earnings_yield=ey,
                cn_10y_yield=cn_v,
                erp=erp,
            )
        )
    return points


@dataclass(frozen=True, slots=True)
class LatestValuation:
    trade_date: date | None = None
    pe_ttm: float | None = None
    yield_date: date | None = None
    erp: float | None = None


def latest_valuation(
    val_df: pl.DataFrame, cn_points: Sequence[tuple[date, float]]
) -> LatestValuation:
    """Keep PE visible even when no yield was observed on or before that date."""
    last = _valid_valuations(val_df).tail(1)
    if last.is_empty():
        return LatestValuation()
    day, pe = last.row(0)
    paired = _erp_points(last, cn_points)
    if not paired:
        return LatestValuation(trade_date=day, pe_ttm=pe)
    point = paired[0]
    return LatestValuation(day, pe, point.yield_date, point.erp)


def compute_erp_band_series(
    val_df: pl.DataFrame,
    cn_points: Sequence[tuple[date, float]],
    *,
    index_code: str = CSI300_CODE,
) -> ErpBandCalcResult:
    """Compute CSI300 ERP (``1 / pe_ttm - cn_10y``) and empirical p20/p50/p80 bands."""
    empty = ErpBandCalcResult(
        index_code=index_code,
        latest_date=None,
        latest_pe_ttm=None,
        latest_earnings_yield=None,
        latest_cn_10y_yield=None,
        latest_erp=None,
        p20=None,
        p50=None,
        p80=None,
        current_percentile_rank=None,
        points=(),
    )
    if val_df.is_empty() or not cn_points:
        return empty
    points = _erp_points(_valid_valuations(val_df), cn_points)
    erp_vals = [point.erp for point in points]
    if not points:
        return empty

    erp_series = pl.Series("erp", erp_vals, dtype=pl.Float64)
    p20 = _safe_float(erp_series.quantile(0.20, interpolation="linear"))
    p50 = _safe_float(erp_series.quantile(0.50, interpolation="linear"))
    p80 = _safe_float(erp_series.quantile(0.80, interpolation="linear"))
    latest = points[-1]
    pct_rank = sum(1 for v in erp_vals if v <= latest.erp) / len(erp_vals)
    return ErpBandCalcResult(
        index_code=index_code,
        latest_date=latest.trade_date,
        latest_pe_ttm=latest.pe_ttm,
        latest_earnings_yield=latest.earnings_yield,
        latest_cn_10y_yield=latest.cn_10y_yield,
        latest_erp=latest.erp,
        p20=p20,
        p50=p50,
        p80=p80,
        current_percentile_rank=pct_rank,
        points=tuple(points),
    )


@dataclass(frozen=True, slots=True)
class CnUsSpreadCalcPoint:
    """Single backward-aligned CN-US 10Y spread & USDCNY observation."""

    obs_date: date
    cn_10y_yield: float | None
    us_10y_yield: float | None
    cn_us_10y_spread: float | None
    usdcny: float | None


@dataclass(frozen=True, slots=True)
class CnUsSpreadCalcResult:
    """Computed Q2 CN-US 10Y sovereign spread summary and series."""

    latest_date: date | None
    latest_cn_10y: float | None
    latest_us_10y: float | None
    latest_spread: float | None
    latest_usdcny: float | None
    fx_symbol: str | None
    points: tuple[CnUsSpreadCalcPoint, ...]


def compute_cn_us_spread_series(
    *,
    lookback_start: date,
    cn_points: Sequence[tuple[date, float]],
    us_rate_points: Sequence[tuple[date, float]],
    fred_df: pl.DataFrame,
    fx_df: pl.DataFrame,
) -> CnUsSpreadCalcResult:
    """Align CN 10Y, US 10Y, and USDCNY via backward asof join."""
    fx_symbol, fx_points = pick_first_matching_symbol(
        fx_df,
        code_col="symbol",
        date_col="trade_date",
        value_col="close",
        candidates=USDCNY_SYMBOLS,
    )
    if not fx_points:
        dex = extract_fred_series(
            fred_df,
            series_id="DEXCHUS",
            indicator_codes=("FX_USDCNY_H10",),
        )
        if not dex.is_empty():
            fx_symbol = "DEXCHUS"
            fx_points = [
                (td, val)
                for td, raw_v in dex.select(["obs_date", "value"]).iter_rows()
                if isinstance(td, date) and (val := _safe_float(raw_v)) is not None
            ]

    aligned = align_series_backward(
        {
            "cn_10y": date_value_frame(cn_points, "cn_10y"),
            "us_10y": date_value_frame(us_rate_points, "us_10y"),
            "usdcny": date_value_frame(fx_points, "usdcny"),
        },
        start_date=lookback_start,
    )
    points: list[CnUsSpreadCalcPoint] = []
    for td, cn_raw, us_raw, fx_raw in aligned.iter_rows():
        if not isinstance(td, date):
            continue
        cn_v = _safe_float(cn_raw)
        us_v = _safe_float(us_raw)
        fx_v = _safe_float(fx_raw)
        spread = (cn_v - us_v) if (cn_v is not None and us_v is not None) else None
        points.append(
            CnUsSpreadCalcPoint(
                obs_date=td,
                cn_10y_yield=cn_v,
                us_10y_yield=us_v,
                cn_us_10y_spread=spread,
                usdcny=fx_v,
            )
        )
    latest = points[-1] if points else None
    return CnUsSpreadCalcResult(
        latest_date=latest.obs_date if latest else None,
        latest_cn_10y=latest.cn_10y_yield if latest else None,
        latest_us_10y=latest.us_10y_yield if latest else None,
        latest_spread=latest.cn_us_10y_spread if latest else None,
        latest_usdcny=latest.usdcny if latest else None,
        fx_symbol=fx_symbol,
        points=tuple(points),
    )


@dataclass(frozen=True, slots=True)
class FedLiquidityCalcPoint:
    """Single backward-aligned Fed net liquidity & real-yield observation."""

    obs_date: date
    walcl_bn_usd: float | None
    wtregen_bn_usd: float | None
    rrp_bn_usd: float | None
    fed_net_liquidity_bn_usd: float | None
    real_yield_10y: float | None
    gold_close: float | None
    nasdaq_close: float | None


@dataclass(frozen=True, slots=True)
class FedLiquidityCalcResult:
    """Computed Q3 Fed net liquidity (``WALCL - WTREGEN - RRPONTSYD``) series."""

    latest_date: date | None
    latest_fed_net_liquidity_bn_usd: float | None
    latest_walcl_bn_usd: float | None
    latest_wtregen_bn_usd: float | None
    latest_rrp_bn_usd: float | None
    latest_real_yield_10y: float | None
    latest_gold_close: float | None
    latest_nasdaq_close: float | None
    gold_symbol: str | None
    nasdaq_symbol: str | None
    points: tuple[FedLiquidityCalcPoint, ...]


def _prices_in_window(frame: pl.DataFrame, start: date) -> pl.DataFrame:
    """Apply the comparison window before picking a single, consistent instrument."""
    if frame.is_empty():
        return frame
    price = pl.col("close")
    return frame.filter(pl.col("trade_date") >= start, price.is_finite(), price > 0)


def compute_fed_liquidity_series(
    *,
    lookback_start: date,
    fred_df: pl.DataFrame,
    fx_df: pl.DataFrame,
    idx_df: pl.DataFrame,
) -> FedLiquidityCalcResult:
    """Compute Fed net liquidity + 10Y TIPS real yield aligned with Gold & Nasdaq."""
    walcl_pts = fred_normalized_billions_points(
        fred_df, series_id="WALCL", indicator_codes=("US_FED_BALANCE_SHEET",)
    )
    tga_pts = fred_normalized_billions_points(
        fred_df, series_id="WTREGEN", indicator_codes=("US_TREASURY_TGA",)
    )
    rrp_pts = fred_normalized_billions_points(
        fred_df, series_id="RRPONTSYD", indicator_codes=("US_FED_ON_RRP",)
    )
    real_yield_pts = fred_normalized_yield_points(
        fred_df, series_id="DFII10", indicator_codes=("US_TIPS_REAL_YIELD_10Y",)
    )
    fx_df = _prices_in_window(fx_df, lookback_start)
    idx_df = _prices_in_window(idx_df, lookback_start)
    gold_symbol, gold_pts = pick_first_matching_symbol(
        fx_df,
        code_col="symbol",
        date_col="trade_date",
        value_col="close",
        candidates=GOLD_SYMBOLS,
    )
    nasdaq_symbol, nasdaq_pts = pick_first_matching_symbol(
        idx_df,
        code_col="index_code",
        date_col="trade_date",
        value_col="close",
        candidates=NASDAQ_CODES,
    )
    if not nasdaq_pts:
        nasdaq_symbol, nasdaq_pts = pick_first_matching_symbol(
            fx_df,
            code_col="symbol",
            date_col="trade_date",
            value_col="close",
            candidates=NASDAQ_CODES,
        )

    aligned = align_series_backward(
        {
            "walcl": date_value_frame(walcl_pts, "walcl"),
            "wtregen": date_value_frame(tga_pts, "wtregen"),
            "rrp": date_value_frame(rrp_pts, "rrp"),
            "real_yield": date_value_frame(real_yield_pts, "real_yield"),
            "gold": date_value_frame(gold_pts, "gold"),
            "nasdaq": date_value_frame(nasdaq_pts, "nasdaq"),
        },
        start_date=lookback_start,
        exact=frozenset({"gold", "nasdaq"}),
    )
    points: list[FedLiquidityCalcPoint] = []
    for td, w_raw, t_raw, r_raw, ry_raw, g_raw, n_raw in aligned.iter_rows():
        if not isinstance(td, date):
            continue
        w_v = _safe_float(w_raw)
        t_v = _safe_float(t_raw)
        r_v = _safe_float(r_raw)
        net_liq = (
            (w_v - t_v - r_v)
            if (w_v is not None and t_v is not None and r_v is not None)
            else None
        )
        points.append(
            FedLiquidityCalcPoint(
                obs_date=td,
                walcl_bn_usd=w_v,
                wtregen_bn_usd=t_v,
                rrp_bn_usd=r_v,
                fed_net_liquidity_bn_usd=net_liq,
                real_yield_10y=_safe_float(ry_raw),
                gold_close=_safe_float(g_raw),
                nasdaq_close=_safe_float(n_raw),
            )
        )
    latest = points[-1] if points else None
    return FedLiquidityCalcResult(
        latest_date=latest.obs_date if latest else None,
        latest_fed_net_liquidity_bn_usd=(
            latest.fed_net_liquidity_bn_usd if latest else None
        ),
        latest_walcl_bn_usd=latest.walcl_bn_usd if latest else None,
        latest_wtregen_bn_usd=latest.wtregen_bn_usd if latest else None,
        latest_rrp_bn_usd=latest.rrp_bn_usd if latest else None,
        latest_real_yield_10y=latest.real_yield_10y if latest else None,
        latest_gold_close=gold_pts[-1][1] if latest and gold_pts else None,
        latest_nasdaq_close=nasdaq_pts[-1][1] if latest and nasdaq_pts else None,
        gold_symbol=gold_symbol,
        nasdaq_symbol=nasdaq_symbol,
        points=tuple(points),
    )


@dataclass(frozen=True, slots=True)
class FuturesBasisSnapshot:
    """Latest PIT-visible basis snapshot for one China index futures product."""

    product: str
    trade_date: date
    ticker: str
    spot_index_code: str
    futures_close: float | None
    spot_close: float | None
    basis: float | None
    basis_rate: float | None
    annualized_basis_rate: float | None


@dataclass(frozen=True, slots=True)
class FuturesBasisDailyPoint:
    """Single daily cross-product annualized futures basis observation."""

    trade_date: date
    im_annualized_basis: float | None
    ic_annualized_basis: float | None
    if_annualized_basis: float | None
    ih_annualized_basis: float | None


def compute_futures_basis_series(
    basis_df: pl.DataFrame,
    *,
    prod_by_iid: Mapping[int, str],
    spot_by_iid: Mapping[int, str],
    ticker_map: Mapping[int, str],
) -> tuple[tuple[FuturesBasisSnapshot, ...], tuple[FuturesBasisDailyPoint, ...]]:
    """Extract IM/IC/IF/IH latest snapshots and daily annualized basis series."""
    if basis_df.is_empty() or not prod_by_iid:
        return (), ()

    enriched = basis_df.with_columns(
        pl.col("instrument_id")
        .replace_strict(dict(prod_by_iid), default=None, return_dtype=pl.String)
        .alias("product"),
        pl.col("instrument_id")
        .replace_strict(dict(ticker_map), default="", return_dtype=pl.String)
        .alias("ticker"),
        pl.col("instrument_id")
        .replace_strict(dict(spot_by_iid), default="", return_dtype=pl.String)
        .alias("spot_index_code"),
    )
    filtered = enriched.filter(
        pl.col("product").is_in(list(FUTURES_PRODUCTS))
        & pl.col("trade_date").is_not_null()
    ).sort(["trade_date", "product"])
    if filtered.is_empty():
        return (), ()

    latest_rows = filtered.sort(["product", "trade_date"]).unique(
        subset=["product"], keep="last"
    )
    latest_by_prod = {str(r["product"]): r for r in latest_rows.to_dicts()}
    latest_items: list[FuturesBasisSnapshot] = []
    for prod in FUTURES_PRODUCTS:
        row = latest_by_prod.get(prod)
        if row is None or not isinstance(row.get("trade_date"), date):
            continue
        latest_items.append(
            FuturesBasisSnapshot(
                product=prod,
                trade_date=row["trade_date"],
                ticker=str(row.get("ticker") or prod),
                spot_index_code=str(row.get("spot_index_code") or ""),
                futures_close=_safe_float(row.get("futures_close")),
                spot_close=_safe_float(row.get("spot_close")),
                basis=_safe_float(row.get("basis")),
                basis_rate=_safe_float(row.get("basis_rate")),
                annualized_basis_rate=_safe_float(row.get("annualized_basis_rate")),
            )
        )

    by_date: dict[date, dict[str, float | None]] = defaultdict(dict)
    for td, prod, ann in filtered.select(
        ["trade_date", "product", "annualized_basis_rate"]
    ).iter_rows():
        if isinstance(td, date) and prod is not None:
            by_date[td][str(prod)] = _safe_float(ann)

    series = tuple(
        FuturesBasisDailyPoint(
            trade_date=td,
            im_annualized_basis=by_date[td].get("IM"),
            ic_annualized_basis=by_date[td].get("IC"),
            if_annualized_basis=by_date[td].get("IF"),
            ih_annualized_basis=by_date[td].get("IH"),
        )
        for td in sorted(by_date)
    )
    return tuple(latest_items), series


def _sum_equity_turnover_by_date(eq_df: pl.DataFrame) -> dict[date, float]:
    eq_turnover: dict[date, float] = {}
    if eq_df.is_empty():
        return eq_turnover
    agg = (
        eq_df.filter(
            pl.col("trade_date").is_not_null() & pl.col("amount").is_not_null()
        )
        .group_by("trade_date")
        .agg(pl.col("amount").sum().alias("total_amount"))
    )
    for td, amt in agg.iter_rows():
        val = _safe_float(amt)
        if isinstance(td, date) and val is not None and val > 0.0:
            eq_turnover[td] = val
    return eq_turnover


def _collect_index_amounts_by_date(
    idx_df: pl.DataFrame,
) -> dict[date, dict[str, float]]:
    idx_amounts: dict[date, dict[str, float]] = defaultdict(dict)
    if idx_df.is_empty():
        return idx_amounts
    core = idx_df.filter(
        pl.col("index_code").is_in([CSI300_CODE, CSI500_CODE, CSI1000_CODE])
        & pl.col("trade_date").is_not_null()
        & pl.col("amount").is_not_null()
    )
    for td, code, amt in core.select(
        ["trade_date", "index_code", "amount"]
    ).iter_rows():
        val = _safe_float(amt)
        if isinstance(td, date) and val is not None and val > 0.0:
            idx_amounts[td][str(code)] = val
    return idx_amounts


def compute_small_cap_turnover_share(
    idx_df: pl.DataFrame,
    eq_df: pl.DataFrame,
) -> dict[date, float]:
    """Compute CSI1000 (000852.SH) daily turnover share against market turnover."""
    eq_turnover = _sum_equity_turnover_by_date(eq_df)
    idx_amounts = _collect_index_amounts_by_date(idx_df)

    shares: dict[date, float] = {}
    for td, code_map in idx_amounts.items():
        csi1000_amt = code_map.get(CSI1000_CODE)
        if csi1000_amt is None:
            continue
        denom = eq_turnover.get(td)
        if denom is None or denom <= 0.0:
            idx_sum = sum(code_map.values())
            denom = idx_sum if idx_sum > 0.0 else None
        if denom is not None and denom > 0.0:
            shares[td] = csi1000_amt / denom
    return shares


@dataclass(frozen=True, slots=True)
class LimitSentimentCalcPoint:
    """Daily limit-up/limit-down temperature and small-cap turnover share."""

    trade_date: date
    limit_up_count: int
    limit_down_count: int
    broken_limit_count: int
    limit_up_ratio: float | None
    small_cap_turnover_share: float | None


def compute_limit_sentiment_series(
    limit_df: pl.DataFrame,
    eq_with_limit_flags_df: pl.DataFrame,
    small_cap_by_date: Mapping[date, float],
) -> tuple[LimitSentimentCalcPoint, ...]:
    """Assemble daily limit-up/down/broken counts & small-cap share series."""
    limit_dates: set[date] = set()
    if not limit_df.is_empty():
        limit_dates.update(
            d
            for d in limit_df.get_column("trade_date").drop_nulls().unique().to_list()
            if isinstance(d, date)
        )
    eq_dates: set[date] = set()
    if not eq_with_limit_flags_df.is_empty():
        eq_dates.update(
            d
            for d in eq_with_limit_flags_df.get_column("trade_date")
            .drop_nulls()
            .unique()
            .to_list()
            if isinstance(d, date)
        )
    all_dates = sorted(limit_dates | eq_dates | set(small_cap_by_date))
    if not all_dates:
        return ()

    eq_limit_counts: dict[date, tuple[int, int]] = {}
    if not eq_with_limit_flags_df.is_empty() and {
        "is_limit_up",
        "is_limit_down",
    }.issubset(eq_with_limit_flags_df.columns):
        agg = eq_with_limit_flags_df.group_by("trade_date").agg(
            pl.col("is_limit_up").fill_null(False).sum().alias("up_c"),
            pl.col("is_limit_down").fill_null(False).sum().alias("down_c"),
        )
        for td, up_c, down_c in agg.iter_rows():
            if isinstance(td, date):
                eq_limit_counts[td] = (int(up_c), int(down_c))

    points: list[LimitSentimentCalcPoint] = []
    for td in all_dates:
        up_cnt, down_cnt, broken_cnt = count_limit_list_on_date(limit_df, td)
        if up_cnt == 0 and down_cnt == 0 and td in eq_limit_counts:
            up_cnt, down_cnt = eq_limit_counts[td]
        denom = up_cnt + down_cnt
        ratio = (up_cnt / denom) if denom > 0 else None
        points.append(
            LimitSentimentCalcPoint(
                trade_date=td,
                limit_up_count=up_cnt,
                limit_down_count=down_cnt,
                broken_limit_count=broken_cnt,
                limit_up_ratio=ratio,
                small_cap_turnover_share=small_cap_by_date.get(td),
            )
        )
    return tuple(points)


@dataclass(frozen=True, slots=True)
class AlfredVintageRevisionPoint:
    """PIT-visible ALFRED revision pair for a revised US FRED macro observation."""

    indicator_code: str
    series_id: str
    obs_date: date
    realtime_start: date
    previous_realtime_start: date
    previous_value: float
    revised_value: float
    revision_delta: float
    unit: str | None


def _pair_latest_alfred_revision(
    rows: Sequence[dict[str, object]],
) -> tuple[date, dict[str, object], tuple[date, float]] | None:
    latest = rows[-1]
    curr_v = _safe_float(latest.get("value"))
    curr_rt = latest.get("realtime_start")
    if curr_v is None or not isinstance(curr_rt, date):
        return None
    for earlier in reversed(rows[:-1]):
        prev_rt = earlier.get("realtime_start")
        prev_v = _safe_float(earlier.get("value"))
        if isinstance(prev_rt, date) and prev_rt < curr_rt and prev_v is not None:
            return curr_rt, latest, (prev_rt, prev_v)
    return None


def compute_alfred_vintage_revisions(
    pit_vintages_df: pl.DataFrame,
    *,
    max_vintage_dates: int = _MAX_ALFRED_VINTAGE_DATES,
) -> tuple[AlfredVintageRevisionPoint, ...]:
    """Pair consecutive PIT-visible ALFRED revisions capped to recent release dates."""
    if pit_vintages_df.is_empty():
        return ()

    ordered = pit_vintages_df.sort(["indicator_code", "obs_date", "realtime_start"])
    grouped: dict[tuple[str, date], list[dict[str, object]]] = defaultdict(list)
    for row in ordered.to_dicts():
        obs = row.get("obs_date")
        rt = row.get("realtime_start")
        if isinstance(obs, date) and isinstance(rt, date):
            grouped[(str(row["indicator_code"]), obs)].append(row)

    latest_candidates = [
        paired
        for rows in grouped.values()
        if (paired := _pair_latest_alfred_revision(rows)) is not None
    ]
    if not latest_candidates:
        return ()

    allowed_rt = set(
        sorted({rt for rt, _, _ in latest_candidates}, reverse=True)[:max_vintage_dates]
    )
    annotations: list[AlfredVintageRevisionPoint] = []
    for curr_rt, latest, (prev_rt, prev_v) in latest_candidates:
        if curr_rt not in allowed_rt:
            continue
        code = str(latest["indicator_code"])
        obs = latest["obs_date"]
        curr_v = _safe_float(latest.get("value"))
        if not isinstance(obs, date) or curr_v is None:
            continue
        unit_raw = latest.get("unit")
        annotations.append(
            AlfredVintageRevisionPoint(
                indicator_code=code,
                series_id=str(latest.get("series_id") or code),
                obs_date=obs,
                realtime_start=curr_rt,
                previous_realtime_start=prev_rt,
                previous_value=prev_v,
                revised_value=curr_v,
                revision_delta=curr_v - prev_v,
                unit=(str(unit_raw) if unit_raw is not None else None),
            )
        )

    annotations.sort(
        key=lambda a: (
            -a.realtime_start.toordinal(),
            a.indicator_code,
            -a.obs_date.toordinal(),
        )
    )
    return tuple(annotations)
