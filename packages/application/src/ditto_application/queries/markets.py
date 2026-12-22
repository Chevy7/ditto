"""Markets v2 read models: Macro Quadrants, Industry Heatmap, and ETF Rotation."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.etf_rules import classify_etf_record
from ditto_data.lake.price_limits import derive_stock_limit_flags
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort

from ditto_application.exceptions import AppQueryError
from ditto_application.queries._lake_helpers import (
    count_limit_list_on_date,
    extract_fred_series,
    latest_visible_date,
    load_instrument_master,
    normalize_usd_billions,
    normalize_yield_decimal,
    query_recent_with_fallback,
    resolve_default_clock,
    resolve_lagged_etf_premium,
    resolve_latest_watermark_clock,
    safe_float,
    safe_int,
    shift_date_clamped,
    subtract_years,
)

__all__ = [
    "CANONICAL_ETF_ASSET_CLASSES",
    "AlfredVintageAnnotationView",
    "CnUsSpreadPointView",
    "CnUsSpreadQuadrantView",
    "ETFAssetClassGroup",
    "ETFRotationGroupView",
    "ETFRotationItemView",
    "ETFRotationView",
    "ErpBandPointView",
    "ErpBandQuadrantView",
    "FedLiquidityPointView",
    "FedLiquidityQuadrantView",
    "FuturesBasisLatestView",
    "FuturesBasisPointView",
    "FuturesSentimentQuadrantView",
    "HeatmapConstituentStatus",
    "IndustryHeatmapConstituentView",
    "IndustryHeatmapGroupView",
    "IndustryHeatmapView",
    "LimitSentimentPointView",
    "MacroQuadrantsView",
    "MarketsQueryFacade",
]

type HeatmapConstituentStatus = Literal[
    "active", "suspended", "unclassified", "missing_quote", "flat_zero"
]
type ETFAssetClassGroup = Literal[
    "broad_index",
    "sector_theme",
    "dividend",
    "bond",
    "gold_commodity",
    "cross_border_qdii",
]

CANONICAL_ETF_ASSET_CLASSES: Final[tuple[ETFAssetClassGroup, ...]] = (
    "broad_index",
    "sector_theme",
    "dividend",
    "bond",
    "gold_commodity",
    "cross_border_qdii",
)

_ETF_CATEGORY_CANONICAL_MAP: Final[dict[str, ETFAssetClassGroup]] = {
    "broad_index": "broad_index",
    "broad_equity": "broad_index",
    "sector_theme": "sector_theme",
    "dividend": "dividend",
    "bond": "bond",
    "money_market": "bond",
    "gold_commodity": "gold_commodity",
    "cross_border_qdii": "cross_border_qdii",
    "hk_connect": "cross_border_qdii",
}
_MACRO_CLOCK_DATASETS: Final[tuple[str, ...]] = (
    "idx_valuation_daily",
    "rate_cn_yield_daily",
    "rate_us_yield_daily",
    "macro_cn_indicator_vintages",
    "macro_us_indicator_vintages",
    "fut_index_basis_daily",
    "idx_bar_daily",
    "idx_global_bar_daily",
    "eq_bar_daily",
)
_CSI300_CODE: Final[str] = "000300.SH"
_CSI500_CODE: Final[str] = "000905.SH"
_CSI1000_CODE: Final[str] = "000852.SH"
_FUTURES_PRODUCTS: Final[tuple[str, ...]] = ("IM", "IC", "IF", "IH")
_USDCNY_SYMBOLS: Final[tuple[str, ...]] = ("USDCNY", "USDCNH", "USD/CNY", "USD/CNH")
_GOLD_SYMBOLS: Final[tuple[str, ...]] = ("XAUUSD", "XAU", "AU", "GOLD", "GC", "AU9999")
_NASDAQ_CODES: Final[tuple[str, ...]] = (
    "IXIC",
    "NDX",
    "^IXIC",
    "^NDX",
    "IXIC.GI",
    "NDX.GI",
    "NASDAQ",
)
_UNCLASSIFIED_CODE: Final[str] = "UNCLASSIFIED"
_UNCLASSIFIED_NAME: Final[str] = "未分类"
_FLAT_ZERO_EPS: Final[float] = 1e-12
_LEADER_TOP_N: Final[int] = 3
_MAX_ALFRED_VINTAGE_DATES: Final[int] = 30
_ADJ_QUARANTINED_STATUS: Final[str] = "SUSPECT_JUMP"
_RET_5D_LOOKBACK: Final[int] = 5
_RET_20D_LOOKBACK: Final[int] = 20
_RET_60D_LOOKBACK: Final[int] = 60
_SLOPE_WINDOW: Final[int] = 20
_VOL_WINDOW: Final[int] = 20
_TRADING_DAYS_PER_YEAR: Final[float] = 252.0
_ETF_FLOW_WINDOW: Final[int] = 5
_ETF_HISTORY_LOOKBACK_DAYS: Final[int] = 160
_MIN_YTD_POINTS: Final[int] = 2
_VARIANCE_EPS: Final[float] = 1e-18


# ----------------------------------------------------------------------
# Macro Quadrants Read Models (View 1)
# ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ErpBandPointView:
    """Single historical point of CSI300 earnings yield vs CN 10Y bond yield."""

    trade_date: date
    pe_ttm: float
    earnings_yield: float
    cn_10y_yield: float
    erp: float


@dataclass(frozen=True, slots=True)
class ErpBandQuadrantView:
    """Q1: CSI300 ERP 10Y percentile bands and current percentile rank."""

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
    points: tuple[ErpBandPointView, ...]


@dataclass(frozen=True, slots=True)
class CnUsSpreadPointView:
    """Single aligned observation of CN-US 10Y yield spread vs USDCNY."""

    obs_date: date
    cn_10y_yield: float | None
    us_10y_yield: float | None
    cn_us_10y_spread: float | None
    usdcny: float | None


@dataclass(frozen=True, slots=True)
class CnUsSpreadQuadrantView:
    """Q2: CN-US 10Y sovereign spread aligned against USDCNY."""

    latest_date: date | None
    latest_cn_10y: float | None
    latest_us_10y: float | None
    latest_spread: float | None
    latest_usdcny: float | None
    fx_symbol: str | None
    points: tuple[CnUsSpreadPointView, ...]


@dataclass(frozen=True, slots=True)
class FedLiquidityPointView:
    """Single aligned observation of Fed net liquidity, real yield, gold, Nasdaq."""

    obs_date: date
    walcl_bn_usd: float | None
    wtregen_bn_usd: float | None
    rrp_bn_usd: float | None
    fed_net_liquidity_bn_usd: float | None
    real_yield_10y: float | None
    gold_close: float | None
    nasdaq_close: float | None


@dataclass(frozen=True, slots=True)
class FedLiquidityQuadrantView:
    """Q3: Fed net liquidity + 10Y TIPS real yield vs Gold & Nasdaq."""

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
    points: tuple[FedLiquidityPointView, ...]


@dataclass(frozen=True, slots=True)
class FuturesBasisLatestView:
    """Latest PIT-visible basis snapshot for one China index futures product."""

    product: str
    trade_date: date
    ts_code: str
    spot_index_code: str
    futures_close: float | None
    spot_close: float | None
    basis: float | None
    basis_rate: float | None
    annualized_basis_rate: float | None


@dataclass(frozen=True, slots=True)
class FuturesBasisPointView:
    """Single daily cross-product annualized futures basis observation."""

    trade_date: date
    im_annualized_basis: float | None
    ic_annualized_basis: float | None
    if_annualized_basis: float | None
    ih_annualized_basis: float | None


@dataclass(frozen=True, slots=True)
class LimitSentimentPointView:
    """Daily small-cap turnover share and limit-up/limit-down temperature."""

    trade_date: date
    limit_up_count: int
    limit_down_count: int
    broken_limit_count: int
    limit_up_ratio: float | None
    small_cap_turnover_share: float | None


@dataclass(frozen=True, slots=True)
class AlfredVintageAnnotationView:
    """PIT-visible ALFRED revision annotation for a revised US FRED series."""

    indicator_code: str
    series_id: str
    obs_date: date
    realtime_start: date
    previous_realtime_start: date
    previous_value: float
    revised_value: float
    revision_delta: float
    unit: str | None


@dataclass(frozen=True, slots=True)
class FuturesSentimentQuadrantView:
    """Q4: A-share futures basis, small-cap share, limit mood, ALFRED vintages."""

    latest_date: date | None
    latest_basis: tuple[FuturesBasisLatestView, ...]
    basis_series: tuple[FuturesBasisPointView, ...]
    latest_small_cap_turnover_share: float | None
    latest_limit_up_count: int
    latest_limit_down_count: int
    latest_broken_limit_count: int
    sentiment_series: tuple[LimitSentimentPointView, ...]
    alfred_vintages: tuple[AlfredVintageAnnotationView, ...]


@dataclass(frozen=True, slots=True)
class MacroQuadrantsView:
    """Complete read model powering ``GET /api/v1/markets/macro-quadrants``."""

    clock: QueryClock | None
    data_available: bool
    lookback_years: int
    q1_erp_bands: ErpBandQuadrantView
    q2_cn_us_spread: CnUsSpreadQuadrantView
    q3_fed_liquidity: FedLiquidityQuadrantView
    q4_futures_sentiment: FuturesSentimentQuadrantView


# ----------------------------------------------------------------------
# Industry Heatmap Read Models (View 2)
# ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IndustryHeatmapConstituentView:
    """Single constituent cell inside an SW L1 industry heatmap block."""

    instrument_id: int
    ts_code: str
    name: str
    industry_code: str
    industry_name: str
    status: HeatmapConstituentStatus
    close: float | None
    pre_close: float | None
    pct_change: float | None
    amount: float | None
    circ_mv: float | None
    industry_net_flow: float | None
    adj_status: str | None


@dataclass(frozen=True, slots=True)
class IndustryHeatmapGroupView:
    """SW L1 industry aggregate with constituent breakdown and concentration."""

    industry_code: str
    industry_name: str
    total_amount: float
    total_circ_mv: float
    weighted_pct_change: float | None
    industry_net_flow: float | None
    up_count: int
    down_count: int
    flat_count: int
    suspended_count: int
    missing_quote_count: int
    leader_concentration: float | None
    constituents: tuple[IndustryHeatmapConstituentView, ...]


@dataclass(frozen=True, slots=True)
class IndustryHeatmapView:
    """Complete read model powering ``GET /api/v1/markets/industry-heatmap``."""

    clock: QueryClock | None
    data_available: bool
    trade_date: date | None
    total_amount: float
    total_circ_mv: float
    industries: tuple[IndustryHeatmapGroupView, ...]


# ----------------------------------------------------------------------
# ETF Rotation Read Models (View 3)
# ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ETFRotationItemView:
    """Single ETF momentum, volatility, flow, premium, and trading-rule row."""

    instrument_id: int
    ts_code: str
    name: str
    asset_class_group: ETFAssetClassGroup
    raw_etf_category: str | None
    trade_date: date | None
    close: float | None
    pct_change: float | None
    amount: float | None
    return_5d: float | None
    return_20d: float | None
    return_60d: float | None
    return_ytd: float | None
    slope_r2_20d: float | None
    vol_20d: float | None
    net_flow_5d_cny: float | None
    share_change_5d: float | None
    nav_premium_rate: float | None
    lagged_premium_rate: float | None
    nav_lag_days: int
    nav_as_of_date: date | None
    settlement_cycle: int | None
    limit_pct: float | None
    adj_status: str | None


@dataclass(frozen=True, slots=True)
class ETFRotationGroupView:
    """Canonical asset-class bucket inside the ETF rotation board."""

    asset_class_group: ETFAssetClassGroup
    count: int
    items: tuple[ETFRotationItemView, ...]


@dataclass(frozen=True, slots=True)
class ETFRotationView:
    """Complete read model powering ``GET /api/v1/markets/etf-rotation``."""

    clock: QueryClock | None
    data_available: bool
    trade_date: date | None
    groups: tuple[ETFRotationGroupView, ...]


# ----------------------------------------------------------------------
# Pure Statistical & Series Alignment Helpers
# ----------------------------------------------------------------------


def _empty_macro_quadrants(lookback_years: int) -> MacroQuadrantsView:
    return MacroQuadrantsView(
        clock=None,
        data_available=False,
        lookback_years=lookback_years,
        q1_erp_bands=ErpBandQuadrantView(
            index_code=_CSI300_CODE,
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
        ),
        q2_cn_us_spread=CnUsSpreadQuadrantView(
            latest_date=None,
            latest_cn_10y=None,
            latest_us_10y=None,
            latest_spread=None,
            latest_usdcny=None,
            fx_symbol=None,
            points=(),
        ),
        q3_fed_liquidity=FedLiquidityQuadrantView(
            latest_date=None,
            latest_fed_net_liquidity_bn_usd=None,
            latest_walcl_bn_usd=None,
            latest_wtregen_bn_usd=None,
            latest_rrp_bn_usd=None,
            latest_real_yield_10y=None,
            latest_gold_close=None,
            latest_nasdaq_close=None,
            gold_symbol=None,
            nasdaq_symbol=None,
            points=(),
        ),
        q4_futures_sentiment=FuturesSentimentQuadrantView(
            latest_date=None,
            latest_basis=(),
            basis_series=(),
            latest_small_cap_turnover_share=None,
            latest_limit_up_count=0,
            latest_limit_down_count=0,
            latest_broken_limit_count=0,
            sentiment_series=(),
            alfred_vintages=(),
        ),
    )


def _date_value_frame(
    rows: Sequence[tuple[date, float]],
    value_col: str,
) -> pl.DataFrame:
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


def _align_series_backward(
    series_map: Mapping[str, pl.DataFrame],
    *,
    start_date: date,
) -> pl.DataFrame:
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
        aligned = aligned.join_asof(
            series_df.sort("obs_date"),
            on="obs_date",
            strategy="backward",
        )
    return aligned


def _pick_first_matching_symbol(
    frame: pl.DataFrame,
    *,
    code_col: str,
    date_col: str,
    value_col: str,
    candidates: Sequence[str],
) -> tuple[str | None, list[tuple[date, float]]]:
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
                if isinstance(td, date) and (val := safe_float(raw_v)) is not None
            ]
            if pts:
                return raw_symbol, pts
    return None, []


def _fred_normalized_yield_points(
    fred_df: pl.DataFrame,
    *,
    series_id: str,
    indicator_codes: Sequence[str],
) -> list[tuple[date, float]]:
    series = extract_fred_series(
        fred_df, series_id=series_id, indicator_codes=indicator_codes
    )
    if series.is_empty():
        return []
    points: list[tuple[date, float]] = []
    for td, raw_v, raw_u in series.select(["obs_date", "value", "unit"]).iter_rows():
        val = safe_float(raw_v)
        if not isinstance(td, date) or val is None:
            continue
        unit = str(raw_u) if raw_u is not None else None
        points.append((td, normalize_yield_decimal(val, unit)))
    return points


def _fred_normalized_billions_points(
    fred_df: pl.DataFrame,
    *,
    series_id: str,
    indicator_codes: Sequence[str],
) -> list[tuple[date, float]]:
    series = extract_fred_series(
        fred_df, series_id=series_id, indicator_codes=indicator_codes
    )
    if series.is_empty():
        return []
    points: list[tuple[date, float]] = []
    for td, raw_v, raw_u in series.select(["obs_date", "value", "unit"]).iter_rows():
        val = safe_float(raw_v)
        if not isinstance(td, date) or val is None:
            continue
        unit = str(raw_u) if raw_u is not None else None
        points.append((td, normalize_usd_billions(val, series_id=series_id, unit=unit)))
    return points


def _cn_yield_points(cn_df: pl.DataFrame) -> list[tuple[date, float]]:
    if cn_df.is_empty():
        return []
    rows = cn_df.filter(
        (pl.col("indicator_code") == "CN_BOND_YIELD_10Y")
        & pl.col("obs_date").is_not_null()
        & pl.col("value").is_not_null()
    ).sort("obs_date")
    points: list[tuple[date, float]] = []
    for td, raw_v in rows.select(["obs_date", "value"]).iter_rows():
        val = safe_float(raw_v)
        if isinstance(td, date) and val is not None:
            points.append((td, normalize_yield_decimal(val)))
    return points


def _compute_log_ols_slope_r2(prices: Sequence[float]) -> float | None:
    if len(prices) < _SLOPE_WINDOW:
        return None
    window = prices[-_SLOPE_WINDOW:]
    if any(p <= 0.0 for p in window):
        return None
    y_vals = [math.log(p) for p in window]
    n = float(len(y_vals))
    x_mean = (n - 1.0) / 2.0
    y_mean = sum(y_vals) / n
    sxx = sum((i - x_mean) ** 2 for i in range(len(y_vals)))
    sxy = sum((i - x_mean) * (y - y_mean) for i, y in enumerate(y_vals))
    syy = sum((y - y_mean) ** 2 for y in y_vals)
    if sxx <= _VARIANCE_EPS:
        return None
    slope = sxy / sxx
    if syy <= _VARIANCE_EPS:
        return 0.0
    r2 = (sxy * sxy) / (sxx * syy)
    return slope * r2


def _compute_annualized_vol_20d(prices: Sequence[float]) -> float | None:
    if len(prices) < _VOL_WINDOW + 1:
        return None
    window = prices[-(_VOL_WINDOW + 1) :]
    if any(p <= 0.0 for p in window):
        return None
    rets = [(window[i] / window[i - 1]) - 1.0 for i in range(1, len(window))]
    mean_r = sum(rets) / len(rets)
    variance = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(variance) * math.sqrt(_TRADING_DAYS_PER_YEAR)


def _compute_trailing_return(prices: Sequence[float], lookback: int) -> float | None:
    if len(prices) <= lookback:
        return None
    base = prices[-(lookback + 1)]
    curr = prices[-1]
    if base <= 0.0 or curr <= 0.0:
        return None
    return (curr / base) - 1.0


def _compute_ytd_return(dated_prices: Sequence[tuple[date, float]]) -> float | None:
    if not dated_prices:
        return None
    latest_date, curr_price = dated_prices[-1]
    if curr_price <= 0.0:
        return None
    prev_year_prices = [
        p for d, p in dated_prices if d.year < latest_date.year and p > 0.0
    ]
    if prev_year_prices:
        return (curr_price / prev_year_prices[-1]) - 1.0
    curr_year_prices = [
        p for d, p in dated_prices if d.year == latest_date.year and p > 0.0
    ]
    if len(curr_year_prices) >= _MIN_YTD_POINTS:
        return (curr_price / curr_year_prices[0]) - 1.0
    return None


def _normalize_etf_asset_group(
    raw_category: str | None,
    *,
    ts_code: str,
    name: str,
) -> ETFAssetClassGroup:
    if raw_category:
        normalized = _ETF_CATEGORY_CANONICAL_MAP.get(raw_category.strip().lower())
        if normalized is not None:
            return normalized
    classified = classify_etf_record(ts_code=ts_code, name=name)
    return _ETF_CATEGORY_CANONICAL_MAP.get(classified.etf_category, "sector_theme")


def _compute_weighted_pct(
    constituents: Sequence[IndustryHeatmapConstituentView],
) -> float | None:
    traded = [c for c in constituents if c.pct_change is not None]
    if not traded:
        return None
    mv_pairs = [
        (c.pct_change, c.circ_mv)
        for c in traded
        if c.pct_change is not None and c.circ_mv is not None and c.circ_mv > 0.0
    ]
    if mv_pairs:
        denom = sum(w for _, w in mv_pairs)
        return sum(p * w for p, w in mv_pairs) / denom
    amt_pairs = [
        (c.pct_change, c.amount)
        for c in traded
        if c.pct_change is not None and c.amount is not None and c.amount > 0.0
    ]
    if amt_pairs:
        denom = sum(w for _, w in amt_pairs)
        return sum(p * w for p, w in amt_pairs) / denom
    vals = [c.pct_change for c in traded if c.pct_change is not None]
    return sum(vals) / len(vals) if vals else None


class MarketsQueryFacade:
    """PIT-enforced Markets v2 query service (Macro, Heatmap, ETF Rotation)."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        lake_reader: LakePartitionReader | None = None,
        exchange: str = "SSE",
    ) -> None:
        self._lake = lake_query
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._lake_reader = lake_reader
        self._exchange = exchange

    # ------------------------------------------------------------------
    # View 1: Global Macro Quadrants
    # ------------------------------------------------------------------

    def _attach_vendor_code_col(
        self, frame: pl.DataFrame, *, alias: str
    ) -> pl.DataFrame:
        if frame.is_empty() or alias in frame.columns:
            return frame
        if "instrument_id" not in frame.columns:
            return frame
        iids = frame.get_column("instrument_id").drop_nulls().unique().to_list()
        code_map = self._reference_store.get_ts_codes_by_ids(iids)
        return frame.with_columns(
            pl.col("instrument_id")
            .replace_strict(code_map, default=None, return_dtype=pl.String)
            .alias(alias)
        )

    def _rate_yield_points(
        self,
        dataset_key: str,
        codes: Sequence[str],
        *,
        clock: QueryClock,
    ) -> list[tuple[date, float]]:
        for code in codes:
            iid = self._reference_store.resolve_instrument_id(code)
            if iid is None:
                continue
            df = self._lake.query(dataset_key, clock=clock, instrument_ids=[iid])
            if df.is_empty() or "yield_rate" not in df.columns:
                continue
            valid = df.filter(
                pl.col("trade_date").is_not_null() & pl.col("yield_rate").is_not_null()
            ).sort("trade_date")
            pts: list[tuple[date, float]] = []
            for td, raw_v in valid.select(["trade_date", "yield_rate"]).iter_rows():
                val = safe_float(raw_v)
                if isinstance(td, date) and val is not None:
                    pts.append((td, normalize_yield_decimal(val)))
            if pts:
                return pts
        return []

    def get_macro_quadrants(
        self,
        *,
        clock: QueryClock | None = None,
        lookback_years: int = 10,
    ) -> MacroQuadrantsView:
        """Assemble Q1 ERP, Q2 CN-US spread, Q3 Fed liquidity, Q4 basis/vintages."""
        if lookback_years < 1:
            raise AppQueryError(
                "lookback_years must be >= 1",
                code="MARKETS_INVALID_LOOKBACK",
                lookback_years=lookback_years,
            )
        resolved_clock = resolve_latest_watermark_clock(
            self._catalog_store,
            _MACRO_CLOCK_DATASETS,
            clock=clock,
        )
        if resolved_clock is None:
            return _empty_macro_quadrants(lookback_years)

        lookback_start = subtract_years(resolved_clock.as_of_date, lookback_years)
        cn_points = self._rate_yield_points(
            "rate_cn_yield_daily",
            ("CN10Y", "CN_BOND_YIELD_10Y"),
            clock=resolved_clock,
        )
        if not cn_points:
            cn_df = self._lake.query(
                "macro_cn_indicator_vintages", clock=resolved_clock
            )
            cn_points = _cn_yield_points(cn_df)
        us_rate_points = self._rate_yield_points(
            "rate_us_yield_daily",
            ("US10Y", "DGS10", "US_BOND_YIELD_10Y"),
            clock=resolved_clock,
        )
        fred_df = self._lake.query("macro_us_indicator_vintages", clock=resolved_clock)
        fx_part = self._attach_vendor_code_col(
            self._lake.query("fx_bar_daily", clock=resolved_clock), alias="symbol"
        )
        comm_part = self._attach_vendor_code_col(
            self._lake.query("commodity_spot_bar_daily", clock=resolved_clock),
            alias="symbol",
        )
        fx_parts = [p for p in (fx_part, comm_part) if not p.is_empty()]
        fx_df = (
            pl.concat(fx_parts, how="diagonal_relaxed")
            if len(fx_parts) > 1
            else (fx_parts[0] if fx_parts else pl.DataFrame())
        )
        cn_idx_part = self._attach_vendor_code_col(
            self._lake.query(
                "idx_bar_daily", clock=resolved_clock, start_date=lookback_start
            ),
            alias="index_code",
        )
        global_idx_part = self._attach_vendor_code_col(
            self._lake.query(
                "idx_global_bar_daily", clock=resolved_clock, start_date=lookback_start
            ),
            alias="index_code",
        )
        idx_parts = [p for p in (cn_idx_part, global_idx_part) if not p.is_empty()]
        idx_df = (
            pl.concat(idx_parts, how="diagonal_relaxed")
            if len(idx_parts) > 1
            else (idx_parts[0] if idx_parts else pl.DataFrame())
        )

        q1 = self._build_q1_erp_bands(
            resolved_clock,
            lookback_start=lookback_start,
            cn_points=cn_points,
        )
        q2 = self._build_q2_cn_us_spread(
            lookback_start=lookback_start,
            cn_points=cn_points,
            us_rate_points=us_rate_points,
            fred_df=fred_df,
            fx_df=fx_df,
        )
        q3 = self._build_q3_fed_liquidity(
            lookback_start=lookback_start,
            fred_df=fred_df,
            fx_df=fx_df,
            idx_df=idx_df,
        )
        q4 = self._build_q4_futures_sentiment(
            resolved_clock,
            lookback_start=lookback_start,
            idx_df=idx_df,
            fred_df=fred_df,
        )

        data_available = bool(
            q1.points
            or q2.points
            or q3.points
            or q4.latest_basis
            or q4.sentiment_series
            or q4.alfred_vintages
        )
        return MacroQuadrantsView(
            clock=resolved_clock,
            data_available=data_available,
            lookback_years=lookback_years,
            q1_erp_bands=q1,
            q2_cn_us_spread=q2,
            q3_fed_liquidity=q3,
            q4_futures_sentiment=q4,
        )

    def _build_q1_erp_bands(
        self,
        clock: QueryClock,
        *,
        lookback_start: date,
        cn_points: Sequence[tuple[date, float]],
    ) -> ErpBandQuadrantView:
        csi_iid = self._reference_store.resolve_instrument_id(_CSI300_CODE)
        val_df = (
            self._lake.query(
                "idx_valuation_daily",
                clock=clock,
                start_date=lookback_start,
                instrument_ids=[csi_iid],
            )
            if csi_iid is not None
            else pl.DataFrame()
        )
        if val_df.is_empty() or not cn_points:
            return ErpBandQuadrantView(
                index_code=_CSI300_CODE,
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
        csi_val = (
            val_df.filter(
                pl.col("trade_date").is_not_null()
                & pl.col("pe_ttm").is_not_null()
                & (pl.col("pe_ttm") > 0.0)
            )
            .select(["trade_date", "pe_ttm"])
            .sort("trade_date")
        )
        if csi_val.is_empty():
            return ErpBandQuadrantView(
                index_code=_CSI300_CODE,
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

        cn_frame = _date_value_frame(cn_points, "cn_10y_yield")
        joined = csi_val.join_asof(
            cn_frame,
            left_on="trade_date",
            right_on="obs_date",
            strategy="backward",
        ).filter(pl.col("cn_10y_yield").is_not_null())
        if joined.is_empty():
            return ErpBandQuadrantView(
                index_code=_CSI300_CODE,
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

        points: list[ErpBandPointView] = []
        erp_vals: list[float] = []
        for td, pe_raw, cn_raw in joined.select(
            ["trade_date", "pe_ttm", "cn_10y_yield"]
        ).iter_rows():
            pe_v = safe_float(pe_raw)
            cn_v = safe_float(cn_raw)
            if not isinstance(td, date) or pe_v is None or pe_v <= 0.0 or cn_v is None:
                continue
            ey = 1.0 / pe_v
            erp = ey - cn_v
            erp_vals.append(erp)
            points.append(
                ErpBandPointView(
                    trade_date=td,
                    pe_ttm=pe_v,
                    earnings_yield=ey,
                    cn_10y_yield=cn_v,
                    erp=erp,
                )
            )
        if not points:
            return ErpBandQuadrantView(
                index_code=_CSI300_CODE,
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

        erp_series = pl.Series("erp", erp_vals, dtype=pl.Float64)
        p20 = safe_float(erp_series.quantile(0.20, interpolation="linear"))
        p50 = safe_float(erp_series.quantile(0.50, interpolation="linear"))
        p80 = safe_float(erp_series.quantile(0.80, interpolation="linear"))
        latest = points[-1]
        pct_rank = sum(1 for v in erp_vals if v <= latest.erp) / len(erp_vals)
        return ErpBandQuadrantView(
            index_code=_CSI300_CODE,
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

    @staticmethod
    def _build_q2_cn_us_spread(
        *,
        lookback_start: date,
        cn_points: Sequence[tuple[date, float]],
        us_rate_points: Sequence[tuple[date, float]] = (),
        fred_df: pl.DataFrame,
        fx_df: pl.DataFrame,
    ) -> CnUsSpreadQuadrantView:
        us_points = (
            list(us_rate_points)
            if us_rate_points
            else _fred_normalized_yield_points(
                fred_df,
                series_id="DGS10",
                indicator_codes=("US_BOND_YIELD_10Y",),
            )
        )
        fx_symbol, fx_points = _pick_first_matching_symbol(
            fx_df,
            code_col="symbol",
            date_col="trade_date",
            value_col="close",
            candidates=_USDCNY_SYMBOLS,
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
                    if isinstance(td, date) and (val := safe_float(raw_v)) is not None
                ]

        aligned = _align_series_backward(
            {
                "cn_10y": _date_value_frame(cn_points, "cn_10y"),
                "us_10y": _date_value_frame(us_points, "us_10y"),
                "usdcny": _date_value_frame(fx_points, "usdcny"),
            },
            start_date=lookback_start,
        )
        points: list[CnUsSpreadPointView] = []
        for td, cn_raw, us_raw, fx_raw in aligned.iter_rows():
            if not isinstance(td, date):
                continue
            cn_v = safe_float(cn_raw)
            us_v = safe_float(us_raw)
            fx_v = safe_float(fx_raw)
            spread = (cn_v - us_v) if (cn_v is not None and us_v is not None) else None
            points.append(
                CnUsSpreadPointView(
                    obs_date=td,
                    cn_10y_yield=cn_v,
                    us_10y_yield=us_v,
                    cn_us_10y_spread=spread,
                    usdcny=fx_v,
                )
            )
        latest = points[-1] if points else None
        return CnUsSpreadQuadrantView(
            latest_date=latest.obs_date if latest else None,
            latest_cn_10y=latest.cn_10y_yield if latest else None,
            latest_us_10y=latest.us_10y_yield if latest else None,
            latest_spread=latest.cn_us_10y_spread if latest else None,
            latest_usdcny=latest.usdcny if latest else None,
            fx_symbol=fx_symbol,
            points=tuple(points),
        )

    @staticmethod
    def _build_q3_fed_liquidity(
        *,
        lookback_start: date,
        fred_df: pl.DataFrame,
        fx_df: pl.DataFrame,
        idx_df: pl.DataFrame,
    ) -> FedLiquidityQuadrantView:
        walcl_pts = _fred_normalized_billions_points(
            fred_df, series_id="WALCL", indicator_codes=("US_FED_BALANCE_SHEET",)
        )
        tga_pts = _fred_normalized_billions_points(
            fred_df, series_id="WTREGEN", indicator_codes=("US_TREASURY_TGA",)
        )
        rrp_pts = _fred_normalized_billions_points(
            fred_df, series_id="RRPONTSYD", indicator_codes=("US_FED_ON_RRP",)
        )
        real_yield_pts = _fred_normalized_yield_points(
            fred_df, series_id="DFII10", indicator_codes=("US_TIPS_REAL_YIELD_10Y",)
        )
        gold_symbol, gold_pts = _pick_first_matching_symbol(
            fx_df,
            code_col="symbol",
            date_col="trade_date",
            value_col="close",
            candidates=_GOLD_SYMBOLS,
        )
        nasdaq_symbol, nasdaq_pts = _pick_first_matching_symbol(
            idx_df,
            code_col="index_code",
            date_col="trade_date",
            value_col="close",
            candidates=_NASDAQ_CODES,
        )
        if not nasdaq_pts:
            nasdaq_symbol, nasdaq_pts = _pick_first_matching_symbol(
                fx_df,
                code_col="symbol",
                date_col="trade_date",
                value_col="close",
                candidates=_NASDAQ_CODES,
            )

        aligned = _align_series_backward(
            {
                "walcl": _date_value_frame(walcl_pts, "walcl"),
                "wtregen": _date_value_frame(tga_pts, "wtregen"),
                "rrp": _date_value_frame(rrp_pts, "rrp"),
                "real_yield": _date_value_frame(real_yield_pts, "real_yield"),
                "gold": _date_value_frame(gold_pts, "gold"),
                "nasdaq": _date_value_frame(nasdaq_pts, "nasdaq"),
            },
            start_date=lookback_start,
        )
        points: list[FedLiquidityPointView] = []
        for td, w_raw, t_raw, r_raw, ry_raw, g_raw, n_raw in aligned.iter_rows():
            if not isinstance(td, date):
                continue
            w_v = safe_float(w_raw)
            t_v = safe_float(t_raw)
            r_v = safe_float(r_raw)
            net_liq = (
                (w_v - t_v - r_v)
                if (w_v is not None and t_v is not None and r_v is not None)
                else None
            )
            points.append(
                FedLiquidityPointView(
                    obs_date=td,
                    walcl_bn_usd=w_v,
                    wtregen_bn_usd=t_v,
                    rrp_bn_usd=r_v,
                    fed_net_liquidity_bn_usd=net_liq,
                    real_yield_10y=safe_float(ry_raw),
                    gold_close=safe_float(g_raw),
                    nasdaq_close=safe_float(n_raw),
                )
            )
        latest = points[-1] if points else None
        return FedLiquidityQuadrantView(
            latest_date=latest.obs_date if latest else None,
            latest_fed_net_liquidity_bn_usd=(
                latest.fed_net_liquidity_bn_usd if latest else None
            ),
            latest_walcl_bn_usd=latest.walcl_bn_usd if latest else None,
            latest_wtregen_bn_usd=latest.wtregen_bn_usd if latest else None,
            latest_rrp_bn_usd=latest.rrp_bn_usd if latest else None,
            latest_real_yield_10y=latest.real_yield_10y if latest else None,
            latest_gold_close=latest.gold_close if latest else None,
            latest_nasdaq_close=latest.nasdaq_close if latest else None,
            gold_symbol=gold_symbol,
            nasdaq_symbol=nasdaq_symbol,
            points=tuple(points),
        )

    def _build_q4_futures_sentiment(
        self,
        clock: QueryClock,
        *,
        lookback_start: date,
        idx_df: pl.DataFrame,
        fred_df: pl.DataFrame,
    ) -> FuturesSentimentQuadrantView:
        basis_df = self._lake.query(
            "fut_index_basis_daily", clock=clock, start_date=lookback_start
        )
        latest_basis, basis_series = self._extract_futures_basis(basis_df)

        limit_df = self._lake.query(
            "eq_limit_hit_daily", clock=clock, start_date=lookback_start
        )
        eq_df = self._lake.query("eq_bar_daily", clock=clock, start_date=lookback_start)
        small_cap_by_date = self._compute_small_cap_turnover_share(idx_df, eq_df)
        sentiment_series = self._build_limit_sentiment_series(
            limit_df, eq_df, small_cap_by_date
        )

        alfred_vintages = self._extract_alfred_vintages(fred_df, clock=clock)

        latest_sent = sentiment_series[-1] if sentiment_series else None
        candidate_dates = [
            d
            for d in (
                basis_series[-1].trade_date if basis_series else None,
                latest_sent.trade_date if latest_sent else None,
            )
            if d is not None
        ]
        latest_date = max(candidate_dates) if candidate_dates else None
        return FuturesSentimentQuadrantView(
            latest_date=latest_date,
            latest_basis=latest_basis,
            basis_series=basis_series,
            latest_small_cap_turnover_share=(
                latest_sent.small_cap_turnover_share if latest_sent else None
            ),
            latest_limit_up_count=(latest_sent.limit_up_count if latest_sent else 0),
            latest_limit_down_count=(
                latest_sent.limit_down_count if latest_sent else 0
            ),
            latest_broken_limit_count=(
                latest_sent.broken_limit_count if latest_sent else 0
            ),
            sentiment_series=sentiment_series,
            alfred_vintages=alfred_vintages,
        )

    def _resolve_futures_product_maps(
        self, iids: list[int]
    ) -> tuple[dict[int, str], dict[int, str], dict[int, str]]:
        products = self._reference_store.list_futures_products()
        iid_to_prod = {p.instrument_id: p for p in products.values()}
        spot_ids = [
            p.spot_instrument_id
            for p in products.values()
            if p.spot_instrument_id is not None
        ]
        spot_code_map = (
            self._reference_store.get_ts_codes_by_ids(spot_ids) if spot_ids else {}
        )
        ticker_map = self._reference_store.get_ts_codes_by_ids(iids)
        prod_by_iid: dict[int, str] = {}
        spot_by_iid: dict[int, str] = {}
        for iid in iids:
            fp = iid_to_prod.get(iid)
            if fp is not None:
                prod_by_iid[iid] = fp.product_code
                if fp.spot_instrument_id is not None:
                    spot_by_iid[iid] = spot_code_map.get(fp.spot_instrument_id, "")
            else:
                prefix = ticker_map.get(iid, "").upper().split(".", 1)[0]
                if prefix in _FUTURES_PRODUCTS:
                    prod_by_iid[iid] = prefix
        return prod_by_iid, spot_by_iid, ticker_map

    def _extract_futures_basis(
        self,
        basis_df: pl.DataFrame,
    ) -> tuple[tuple[FuturesBasisLatestView, ...], tuple[FuturesBasisPointView, ...]]:
        if basis_df.is_empty():
            return (), ()
        iids = [
            int(iid)
            for iid in basis_df.get_column("instrument_id")
            .drop_nulls()
            .unique()
            .to_list()
        ]
        prod_by_iid, spot_by_iid, ticker_map = self._resolve_futures_product_maps(iids)
        if not prod_by_iid:
            return (), ()

        enriched = basis_df.with_columns(
            pl.col("instrument_id")
            .replace_strict(prod_by_iid, default=None, return_dtype=pl.String)
            .alias("product"),
            pl.col("instrument_id")
            .replace_strict(ticker_map, default="", return_dtype=pl.String)
            .alias("ticker"),
            pl.col("instrument_id")
            .replace_strict(spot_by_iid, default="", return_dtype=pl.String)
            .alias("spot_index_code"),
        )
        filtered = enriched.filter(
            pl.col("product").is_in(list(_FUTURES_PRODUCTS))
            & pl.col("trade_date").is_not_null()
        ).sort(["trade_date", "product"])
        if filtered.is_empty():
            return (), ()

        latest_rows = filtered.sort(["product", "trade_date"]).unique(
            subset=["product"], keep="last"
        )
        latest_by_prod = {str(r["product"]): r for r in latest_rows.to_dicts()}
        latest_items: list[FuturesBasisLatestView] = []
        for prod in _FUTURES_PRODUCTS:
            row = latest_by_prod.get(prod)
            if row is None or not isinstance(row.get("trade_date"), date):
                continue
            latest_items.append(
                FuturesBasisLatestView(
                    product=prod,
                    trade_date=row["trade_date"],
                    ts_code=str(row.get("ticker") or prod),
                    spot_index_code=str(row.get("spot_index_code") or ""),
                    futures_close=safe_float(row.get("futures_close")),
                    spot_close=safe_float(row.get("spot_close")),
                    basis=safe_float(row.get("basis")),
                    basis_rate=safe_float(row.get("basis_rate")),
                    annualized_basis_rate=safe_float(row.get("annualized_basis_rate")),
                )
            )

        by_date: dict[date, dict[str, float | None]] = defaultdict(dict)
        for td, prod, ann in filtered.select(
            ["trade_date", "product", "annualized_basis_rate"]
        ).iter_rows():
            if isinstance(td, date) and prod is not None:
                by_date[td][str(prod)] = safe_float(ann)

        series = tuple(
            FuturesBasisPointView(
                trade_date=td,
                im_annualized_basis=by_date[td].get("IM"),
                ic_annualized_basis=by_date[td].get("IC"),
                if_annualized_basis=by_date[td].get("IF"),
                ih_annualized_basis=by_date[td].get("IH"),
            )
            for td in sorted(by_date)
        )
        return tuple(latest_items), series

    @staticmethod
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
            val = safe_float(amt)
            if isinstance(td, date) and val is not None and val > 0.0:
                eq_turnover[td] = val
        return eq_turnover

    @staticmethod
    def _collect_index_amounts_by_date(
        idx_df: pl.DataFrame,
    ) -> dict[date, dict[str, float]]:
        idx_amounts: dict[date, dict[str, float]] = defaultdict(dict)
        if idx_df.is_empty():
            return idx_amounts
        core = idx_df.filter(
            pl.col("index_code").is_in([_CSI300_CODE, _CSI500_CODE, _CSI1000_CODE])
            & pl.col("trade_date").is_not_null()
            & pl.col("amount").is_not_null()
        )
        for td, code, amt in core.select(
            ["trade_date", "index_code", "amount"]
        ).iter_rows():
            val = safe_float(amt)
            if isinstance(td, date) and val is not None and val > 0.0:
                idx_amounts[td][str(code)] = val
        return idx_amounts

    @staticmethod
    def _compute_small_cap_turnover_share(
        idx_df: pl.DataFrame,
        eq_df: pl.DataFrame,
    ) -> dict[date, float]:
        eq_turnover = MarketsQueryFacade._sum_equity_turnover_by_date(eq_df)
        idx_amounts = MarketsQueryFacade._collect_index_amounts_by_date(idx_df)

        shares: dict[date, float] = {}
        for td, code_map in idx_amounts.items():
            csi1000_amt = code_map.get(_CSI1000_CODE)
            if csi1000_amt is None:
                continue
            denom = eq_turnover.get(td)
            if denom is None or denom <= 0.0:
                idx_sum = sum(code_map.values())
                denom = idx_sum if idx_sum > 0.0 else None
            if denom is not None and denom > 0.0:
                shares[td] = csi1000_amt / denom
        return shares

    @staticmethod
    def _build_limit_sentiment_series(
        limit_df: pl.DataFrame,
        eq_df: pl.DataFrame,
        small_cap_by_date: Mapping[date, float],
    ) -> tuple[LimitSentimentPointView, ...]:
        limit_dates: set[date] = set()
        if not limit_df.is_empty():
            limit_dates.update(
                d
                for d in limit_df.get_column("trade_date")
                .drop_nulls()
                .unique()
                .to_list()
                if isinstance(d, date)
            )
        eq_dates: set[date] = set()
        if not eq_df.is_empty():
            eq_dates.update(
                d
                for d in eq_df.get_column("trade_date").drop_nulls().unique().to_list()
                if isinstance(d, date)
            )
        all_dates = sorted(limit_dates | eq_dates | set(small_cap_by_date))
        if not all_dates:
            return ()

        eq_limit_counts: dict[date, tuple[int, int]] = {}
        if not eq_df.is_empty():
            eq_with_flags = (
                eq_df
                if {"is_limit_up", "is_limit_down"}.issubset(eq_df.columns)
                else derive_stock_limit_flags(eq_df)
            )
            agg = eq_with_flags.group_by("trade_date").agg(
                pl.col("is_limit_up").fill_null(False).sum().alias("up_c"),
                pl.col("is_limit_down").fill_null(False).sum().alias("down_c"),
            )
            for td, up_c, down_c in agg.iter_rows():
                if isinstance(td, date):
                    eq_limit_counts[td] = (int(up_c), int(down_c))

        points: list[LimitSentimentPointView] = []
        for td in all_dates:
            up_cnt, down_cnt, broken_cnt = count_limit_list_on_date(limit_df, td)
            if up_cnt == 0 and down_cnt == 0 and td in eq_limit_counts:
                up_cnt, down_cnt = eq_limit_counts[td]
            denom = up_cnt + down_cnt
            ratio = (up_cnt / denom) if denom > 0 else None
            points.append(
                LimitSentimentPointView(
                    trade_date=td,
                    limit_up_count=up_cnt,
                    limit_down_count=down_cnt,
                    broken_limit_count=broken_cnt,
                    limit_up_ratio=ratio,
                    small_cap_turnover_share=small_cap_by_date.get(td),
                )
            )
        return tuple(points)

    def _load_visible_pit_vintages(
        self,
        fred_df: pl.DataFrame,
        *,
        clock: QueryClock,
    ) -> pl.DataFrame:
        raw_df: pl.DataFrame | None = None
        if self._lake_reader is not None:
            raw_df = self._lake_reader.read_dataset("macro_us_indicator_vintages")
        else:
            cache = getattr(self._lake, "_cache", None)
            if cache is not None and hasattr(cache, "get_dataset"):
                raw_df = cache.get_dataset("macro_us_indicator_vintages")
        source_df = (
            raw_df
            if isinstance(raw_df, pl.DataFrame) and not raw_df.is_empty()
            else fred_df
        )
        if source_df.is_empty():
            return source_df.head(0)
        pit_df = source_df.filter(
            pl.col("is_pit_revised").fill_null(False)
            & pl.col("obs_date").is_not_null()
            & pl.col("realtime_start").is_not_null()
        )
        if pit_df.is_empty():
            return pit_df
        unique_rt = pit_df.get_column("realtime_start").unique().to_list()
        visible_rt: list[date] = []
        for rt in unique_rt:
            if not isinstance(rt, date):
                continue
            try:
                next_open = self._reference_store.next_trading_day(
                    rt, exchange=self._exchange
                )
            except LookupError:
                continue
            if QueryClock.pre_open(next_open) <= clock:
                visible_rt.append(rt)
        if not visible_rt:
            return pit_df.head(0)
        return pit_df.filter(pl.col("realtime_start").is_in(visible_rt))

    @staticmethod
    def _pair_latest_alfred_revision(
        rows: Sequence[dict[str, object]],
    ) -> tuple[date, dict[str, object], tuple[date, float]] | None:
        latest = rows[-1]
        curr_v = safe_float(latest.get("value"))
        curr_rt = latest.get("realtime_start")
        if curr_v is None or not isinstance(curr_rt, date):
            return None
        for earlier in reversed(rows[:-1]):
            prev_rt = earlier.get("realtime_start")
            prev_v = safe_float(earlier.get("value"))
            if isinstance(prev_rt, date) and prev_rt < curr_rt and prev_v is not None:
                return curr_rt, latest, (prev_rt, prev_v)
        return None

    def _extract_alfred_vintages(
        self,
        fred_df: pl.DataFrame,
        *,
        clock: QueryClock,
    ) -> tuple[AlfredVintageAnnotationView, ...]:
        pit_df = self._load_visible_pit_vintages(fred_df, clock=clock)
        if pit_df.is_empty():
            return ()

        ordered = pit_df.sort(["indicator_code", "obs_date", "realtime_start"])
        grouped: dict[tuple[str, date], list[dict[str, object]]] = defaultdict(list)
        for row in ordered.to_dicts():
            obs = row.get("obs_date")
            rt = row.get("realtime_start")
            if isinstance(obs, date) and isinstance(rt, date):
                grouped[(str(row["indicator_code"]), obs)].append(row)

        latest_candidates = [
            paired
            for rows in grouped.values()
            if (paired := self._pair_latest_alfred_revision(rows)) is not None
        ]
        if not latest_candidates:
            return ()

        allowed_rt = set(
            sorted({rt for rt, _, _ in latest_candidates}, reverse=True)[
                :_MAX_ALFRED_VINTAGE_DATES
            ]
        )
        annotations: list[AlfredVintageAnnotationView] = []
        for curr_rt, latest, (prev_rt, prev_v) in latest_candidates:
            if curr_rt not in allowed_rt:
                continue
            code = str(latest["indicator_code"])
            obs = latest["obs_date"]
            curr_v = safe_float(latest.get("value"))
            if not isinstance(obs, date) or curr_v is None:
                continue
            unit_raw = latest.get("unit")
            annotations.append(
                AlfredVintageAnnotationView(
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

    # ------------------------------------------------------------------
    # View 2: SW L1 Industry Heatmap
    # ------------------------------------------------------------------

    def get_industry_heatmap(
        self,
        *,
        clock: QueryClock | None = None,
    ) -> IndustryHeatmapView:
        """Assemble SW L1 industry treemap with explicit missing/suspended statuses."""
        resolved_clock = resolve_default_clock(
            self._catalog_store,
            ("eq_bar_daily",),
            clock=clock,
        )
        if resolved_clock is None:
            return IndustryHeatmapView(
                clock=None,
                data_available=False,
                trade_date=None,
                total_amount=0.0,
                total_circ_mv=0.0,
                industries=(),
            )

        eq_df = query_recent_with_fallback(
            self._lake,
            "eq_bar_daily",
            clock=resolved_clock,
            include_quarantined=True,
        )
        trade_date = latest_visible_date(eq_df, "trade_date")
        if trade_date is None:
            return IndustryHeatmapView(
                clock=resolved_clock,
                data_available=False,
                trade_date=None,
                total_amount=0.0,
                total_circ_mv=0.0,
                industries=(),
            )

        day_eq = eq_df.filter(pl.col("trade_date") == trade_date)
        basic_df = self._lake.query(
            "eq_valuation_daily",
            clock=resolved_clock,
            start_date=trade_date,
            end_date=trade_date,
        )
        ind_df = self._lake.query("ref_industry_intervals", clock=resolved_clock)
        flow_df = self._lake.query(
            "idx_sector_moneyflow_daily",
            clock=resolved_clock,
            start_date=trade_date,
            end_date=trade_date,
        )

        quote_by_id = {int(r["instrument_id"]): r for r in day_eq.to_dicts()}
        circ_mv_by_id: dict[int, float] = {}
        for iid, cmv in basic_df.select(
            ["instrument_id", "float_market_cap"]
        ).iter_rows():
            val = safe_float(cmv)
            if val is not None:
                circ_mv_by_id[int(iid)] = val

        member_by_id = self._latest_industry_membership(ind_df)
        flow_by_key = self._index_industry_flow(flow_df)

        all_ids = sorted(set(quote_by_id) | set(member_by_id))
        meta_by_id: dict[int, InstrumentMasterRow] = {
            row.instrument_id: row
            for row in load_instrument_master(
                self._reference_store, instrument_ids=all_ids
            )
        }

        grouped: dict[tuple[str, str], list[IndustryHeatmapConstituentView]] = (
            defaultdict(list)
        )
        for iid in all_ids:
            constituent = self._build_heatmap_constituent(
                instrument_id=iid,
                meta=meta_by_id.get(iid),
                quote=quote_by_id.get(iid),
                membership=member_by_id.get(iid),
                circ_mv=circ_mv_by_id.get(iid),
                flow_by_key=flow_by_key,
            )
            grouped[(constituent.industry_code, constituent.industry_name)].append(
                constituent
            )

        groups = self._assemble_heatmap_groups(grouped, flow_by_key)
        total_amount = sum(g.total_amount for g in groups)
        total_circ_mv = sum(g.total_circ_mv for g in groups)
        return IndustryHeatmapView(
            clock=resolved_clock,
            data_available=bool(groups),
            trade_date=trade_date,
            total_amount=total_amount,
            total_circ_mv=total_circ_mv,
            industries=groups,
        )

    def _latest_industry_membership(
        self,
        ind_df: pl.DataFrame,
    ) -> dict[int, tuple[str, str, str]]:
        if ind_df.is_empty():
            return {}
        scoped = (
            ind_df.filter(pl.col("taxonomy") == "sw_pit")
            if "taxonomy" in ind_df.columns
            else ind_df
        )
        if scoped.is_empty():
            scoped = ind_df
        dedup = scoped.sort(["instrument_id", "effective_from"]).unique(
            subset=["instrument_id"], keep="last"
        )
        sectors = self._reference_store.list_taxonomy_sectors(
            taxonomy="sw_pit"
        ) or self._reference_store.list_taxonomy_sectors(taxonomy="sw_2021")
        name_map = {s.sector_code: s.sector_name for s in sectors}
        result: dict[int, tuple[str, str, str]] = {}
        for row in dedup.to_dicts():
            iid = int(row["instrument_id"])
            code = str(row.get("l1_code") or row.get("industry_code") or "")
            if not code:
                continue
            name = name_map.get(code) or str(row.get("industry_name") or code)
            ts_code = str(row.get("ticker") or iid)
            result[iid] = (code, name, ts_code)
        return result

    def _index_industry_flow(self, flow_df: pl.DataFrame) -> dict[str, float]:
        flow_map: dict[str, float] = {}
        if flow_df.is_empty():
            return flow_map
        all_sectors = self._reference_store.list_taxonomy_sectors()
        name_by_tax_code = {
            (s.taxonomy, s.sector_code): s.sector_name for s in all_sectors
        }
        name_by_code = {s.sector_code: s.sector_name for s in all_sectors}
        for row in flow_df.to_dicts():
            net_v = safe_float(row.get("net_amount"))
            if net_v is None:
                continue
            sector_code = row.get("sector_code")
            sector_name = row.get("sector_name")
            tax = str(row.get("taxonomy") or "")
            if sector_code:
                code_str = str(sector_code).strip()
                flow_map[code_str] = net_v
                resolved_name = (
                    str(sector_name).strip()
                    if sector_name
                    else name_by_tax_code.get((tax, code_str))
                    or name_by_code.get(code_str)
                )
                if resolved_name:
                    flow_map[resolved_name] = net_v
            elif sector_name:
                flow_map[str(sector_name).strip()] = net_v
        return flow_map

    @staticmethod
    def _build_heatmap_constituent(
        *,
        instrument_id: int,
        meta: InstrumentMasterRow | None,
        quote: dict[str, object] | None,
        membership: tuple[str, str, str] | None,
        circ_mv: float | None,
        flow_by_key: Mapping[str, float],
    ) -> IndustryHeatmapConstituentView:
        if membership is None:
            ind_code = _UNCLASSIFIED_CODE
            ind_name = _UNCLASSIFIED_NAME
            member_ts = None
        else:
            ind_code, ind_name, member_ts = membership

        ts_code = (
            meta.ts_code
            if meta is not None
            else (
                str(quote["ticker"])
                if quote and quote.get("ticker")
                else (member_ts or str(instrument_id))
            )
        )
        name = meta.name if meta is not None else ts_code
        ind_flow = flow_by_key.get(ind_code)
        if ind_flow is None:
            ind_flow = flow_by_key.get(ind_name)

        close_v = safe_float(quote.get("close")) if quote else None
        pre_v = safe_float(quote.get("pre_close")) if quote else None
        amt_v = safe_float(quote.get("amount")) if quote else None
        vol_v = safe_float(quote.get("volume")) if quote else None
        is_susp = bool(quote.get("is_suspended")) if quote else False
        adj_status = (
            str(quote["adj_status"])
            if quote and quote.get("adj_status") is not None
            else None
        )

        status, pct_change = MarketsQueryFacade._classify_constituent_status(
            has_membership=membership is not None,
            has_quote=quote is not None,
            is_suspended=is_susp,
            close_val=close_v,
            pre_close_val=pre_v,
            volume_val=vol_v,
            amount_val=amt_v,
        )
        return IndustryHeatmapConstituentView(
            instrument_id=instrument_id,
            ts_code=ts_code,
            name=name,
            industry_code=ind_code,
            industry_name=ind_name,
            status=status,
            close=close_v,
            pre_close=pre_v,
            pct_change=pct_change,
            amount=amt_v,
            circ_mv=circ_mv,
            industry_net_flow=ind_flow,
            adj_status=adj_status,
        )

    @staticmethod
    def _classify_constituent_status(
        *,
        has_membership: bool,
        has_quote: bool,
        is_suspended: bool,
        close_val: float | None,
        pre_close_val: float | None,
        volume_val: float | None,
        amount_val: float | None,
    ) -> tuple[HeatmapConstituentStatus, float | None]:
        has_valid_price = (
            close_val is not None and pre_close_val is not None and pre_close_val > 0.0
        )
        zero_trade_susp = is_suspended or (
            volume_val is not None
            and volume_val == 0.0
            and amount_val is not None
            and amount_val == 0.0
        )
        if not has_membership:
            pct = (
                ((close_val - pre_close_val) / pre_close_val)
                if (
                    has_quote
                    and not zero_trade_susp
                    and has_valid_price
                    and close_val is not None
                    and pre_close_val is not None
                )
                else None
            )
            return "unclassified", pct
        if not has_quote:
            return "missing_quote", None
        if zero_trade_susp:
            return "suspended", None
        if not has_valid_price or close_val is None or pre_close_val is None:
            return "missing_quote", None
        pct = (close_val - pre_close_val) / pre_close_val
        if abs(pct) <= _FLAT_ZERO_EPS:
            return "flat_zero", 0.0
        return "active", pct

    @staticmethod
    def _assemble_heatmap_groups(
        grouped: Mapping[tuple[str, str], list[IndustryHeatmapConstituentView]],
        flow_by_key: Mapping[str, float],
    ) -> tuple[IndustryHeatmapGroupView, ...]:
        groups: list[IndustryHeatmapGroupView] = []
        for (ind_code, ind_name), raw_items in grouped.items():
            ordered = tuple(
                sorted(
                    raw_items,
                    key=lambda c: (
                        -(c.amount if c.amount is not None else -1.0),
                        -(c.circ_mv if c.circ_mv is not None else -1.0),
                        c.instrument_id,
                    ),
                )
            )
            total_amt = sum(c.amount for c in ordered if c.amount is not None)
            total_mv = sum(c.circ_mv for c in ordered if c.circ_mv is not None)
            up_cnt = sum(
                1 for c in ordered if c.pct_change is not None and c.pct_change > 0.0
            )
            down_cnt = sum(
                1 for c in ordered if c.pct_change is not None and c.pct_change < 0.0
            )
            flat_cnt = sum(1 for c in ordered if c.status == "flat_zero")
            susp_cnt = sum(1 for c in ordered if c.status == "suspended")
            miss_cnt = sum(1 for c in ordered if c.status == "missing_quote")

            top_amounts = sorted(
                (c.amount for c in ordered if c.amount is not None and c.amount > 0.0),
                reverse=True,
            )[:_LEADER_TOP_N]
            leader_conc = (sum(top_amounts) / total_amt) if total_amt > 0.0 else None
            ind_flow = flow_by_key.get(ind_code)
            if ind_flow is None:
                ind_flow = flow_by_key.get(ind_name)

            groups.append(
                IndustryHeatmapGroupView(
                    industry_code=ind_code,
                    industry_name=ind_name,
                    total_amount=total_amt,
                    total_circ_mv=total_mv,
                    weighted_pct_change=_compute_weighted_pct(ordered),
                    industry_net_flow=ind_flow,
                    up_count=up_cnt,
                    down_count=down_cnt,
                    flat_count=flat_cnt,
                    suspended_count=susp_cnt,
                    missing_quote_count=miss_cnt,
                    leader_concentration=leader_conc,
                    constituents=ordered,
                )
            )

        groups.sort(
            key=lambda g: (
                1 if g.industry_code == _UNCLASSIFIED_CODE else 0,
                -g.total_amount,
                g.industry_code,
            )
        )
        return tuple(groups)

    # ------------------------------------------------------------------
    # View 3: ETF Asset-Class Rotation Board
    # ------------------------------------------------------------------

    def get_etf_rotation(
        self,
        *,
        clock: QueryClock | None = None,
    ) -> ETFRotationView:
        """Assemble 6-bucket ETF asset-class momentum, flow, and NAV rotation board."""
        resolved_clock = resolve_default_clock(
            self._catalog_store,
            ("etf_bar_daily", "eq_bar_daily"),
            clock=clock,
        )
        if resolved_clock is None:
            return ETFRotationView(
                clock=None,
                data_available=False,
                trade_date=None,
                groups=tuple(
                    ETFRotationGroupView(asset_class_group=grp, count=0, items=())
                    for grp in CANONICAL_ETF_ASSET_CLASSES
                ),
            )

        master_etfs = [
            row
            for row in load_instrument_master(self._reference_store, asset_class="etf")
            if (row.list_date is None or row.list_date <= resolved_clock.as_of_date)
            and (row.delist_date is None or row.delist_date > resolved_clock.as_of_date)
        ]
        meta_by_id: dict[int, InstrumentMasterRow] = {
            row.instrument_id: row for row in master_etfs
        }

        prior_year_dec15 = (
            date(resolved_clock.as_of_date.year - 1, 12, 15)
            if resolved_clock.as_of_date.year > date.min.year
            else date.min
        )
        history_start = min(
            prior_year_dec15,
            shift_date_clamped(resolved_clock.as_of_date, -_ETF_HISTORY_LOOKBACK_DAYS),
        )
        etf_df = self._lake.query(
            "etf_bar_daily",
            clock=resolved_clock,
            start_date=history_start,
            include_quarantined=True,
        )
        nav_df = self._lake.query(
            "etf_nav_daily",
            clock=resolved_clock,
            start_date=history_start,
        )
        latest_trade_date = latest_visible_date(etf_df, "trade_date")

        rows_by_id: dict[int, list[dict[str, object]]] = defaultdict(list)
        if not etf_df.is_empty():
            for row in etf_df.sort(["instrument_id", "trade_date"]).to_dicts():
                rows_by_id[int(row["instrument_id"])].append(row)
        nav_rows_by_id: dict[int, list[dict[str, object]]] = defaultdict(list)
        if not nav_df.is_empty():
            for row in nav_df.sort(["instrument_id", "trade_date"]).to_dicts():
                nav_rows_by_id[int(row["instrument_id"])].append(row)

        all_etf_ids = sorted(set(meta_by_id) | set(rows_by_id))
        bucketed: dict[ETFAssetClassGroup, list[ETFRotationItemView]] = {
            grp: [] for grp in CANONICAL_ETF_ASSET_CLASSES
        }
        for iid in all_etf_ids:
            item = self._build_etf_rotation_item(
                instrument_id=iid,
                meta=meta_by_id.get(iid),
                history=rows_by_id.get(iid, []),
                nav_history=nav_rows_by_id.get(iid, []),
                clock=resolved_clock,
            )
            bucketed[item.asset_class_group].append(item)

        groups: list[ETFRotationGroupView] = []
        for grp in CANONICAL_ETF_ASSET_CLASSES:
            ordered = tuple(
                sorted(
                    bucketed[grp],
                    key=lambda it: (
                        -(
                            it.slope_r2_20d
                            if it.slope_r2_20d is not None
                            else float("-inf")
                        ),
                        -(it.amount if it.amount is not None else -1.0),
                        it.instrument_id,
                    ),
                )
            )
            groups.append(
                ETFRotationGroupView(
                    asset_class_group=grp,
                    count=len(ordered),
                    items=ordered,
                )
            )

        return ETFRotationView(
            clock=resolved_clock,
            data_available=bool(all_etf_ids and not etf_df.is_empty()),
            trade_date=latest_trade_date,
            groups=tuple(groups),
        )

    @staticmethod
    def _build_consistent_etf_price_series(
        history: Sequence[dict[str, object]],
    ) -> list[tuple[date, float]]:
        valid_rows: list[tuple[date, float, float | None]] = []
        for row in history:
            td = row.get("trade_date")
            c_v = safe_float(row.get("close"))
            adj_v = safe_float(row.get("adj_factor"))
            if not isinstance(td, date) or c_v is None or c_v <= 0.0:
                continue
            pos_adj = adj_v if (adj_v is not None and adj_v > 0.0) else None
            valid_rows.append((td, c_v, pos_adj))
        if not valid_rows:
            return []
        if all(adj is None for _, _, adj in valid_rows):
            return [(td, c_v) for td, c_v, _ in valid_rows]
        # Never mix raw close and adjusted close; keep only the trailing contiguous
        # adjusted suffix ending at the latest observation.
        suffix: list[tuple[date, float]] = []
        for td, c_v, adj_v in reversed(valid_rows):
            if adj_v is None:
                break
            suffix.append((td, c_v * adj_v))
        suffix.reverse()
        return suffix

    @staticmethod
    def _build_etf_rotation_item(
        *,
        instrument_id: int,
        meta: InstrumentMasterRow | None,
        history: Sequence[dict[str, object]],
        nav_history: Sequence[dict[str, object]] = (),
        clock: QueryClock | None = None,
    ) -> ETFRotationItemView:
        latest = history[-1] if history else None
        ts_code = (
            meta.ts_code
            if meta is not None
            else (
                str(latest["ticker"])
                if latest and latest.get("ticker")
                else str(instrument_id)
            )
        )
        name = meta.name if meta is not None else ts_code
        raw_cat = (
            meta.etf_category
            if meta is not None and meta.etf_category
            else (
                str(latest["etf_category"])
                if latest and latest.get("etf_category")
                else None
            )
        )
        asset_group = _normalize_etf_asset_group(raw_cat, ts_code=ts_code, name=name)
        inferred = classify_etf_record(ts_code=ts_code, name=name)

        latest_cycle = (
            safe_int(latest.get("settlement_cycle")) if latest is not None else None
        )
        settlement_cycle = (
            latest_cycle
            if latest_cycle is not None
            else (
                meta.settlement_cycle
                if meta is not None and meta.settlement_cycle is not None
                else inferred.settlement_cycle
            )
        )
        limit_pct = (
            safe_float(latest.get("price_limit_rate"))
            if latest and latest.get("price_limit_rate") is not None
            else (
                meta.price_limit_rate
                if meta is not None and meta.price_limit_rate is not None
                else inferred.price_limit_rate
            )
        )
        nav_lag_days = (
            meta.nav_lag_days
            if meta is not None and meta.nav_lag_days is not None
            else inferred.nav_lag_days
        )

        if latest is None:
            return ETFRotationItemView(
                instrument_id=instrument_id,
                ts_code=ts_code,
                name=name,
                asset_class_group=asset_group,
                raw_etf_category=raw_cat,
                trade_date=None,
                close=None,
                pct_change=None,
                amount=None,
                return_5d=None,
                return_20d=None,
                return_60d=None,
                return_ytd=None,
                slope_r2_20d=None,
                vol_20d=None,
                net_flow_5d_cny=None,
                share_change_5d=None,
                nav_premium_rate=None,
                lagged_premium_rate=None,
                nav_lag_days=nav_lag_days,
                nav_as_of_date=None,
                settlement_cycle=settlement_cycle,
                limit_pct=limit_pct,
                adj_status=None,
            )

        td_raw = latest.get("trade_date")
        trade_date = td_raw if isinstance(td_raw, date) else None
        close_v = safe_float(latest.get("close"))
        pre_v = safe_float(latest.get("pre_close"))
        pct_v = (
            ((close_v - pre_v) / pre_v)
            if (close_v is not None and pre_v is not None and pre_v > 0.0)
            else None
        )
        amt_v = safe_float(latest.get("amount"))
        adj_status = (
            str(latest["adj_status"]) if latest.get("adj_status") is not None else None
        )
        is_quarantined = any(
            str(r.get("adj_status") or "") == _ADJ_QUARANTINED_STATUS for r in history
        )

        dated_adj_prices = (
            MarketsQueryFacade._build_consistent_etf_price_series(history)
            if not is_quarantined
            else []
        )

        prices_only = [p for _, p in dated_adj_prices]
        share_vals: list[float] = []
        flow_vals: list[float] = []
        prev_share: float | None = None
        for r in nav_history:
            sh = safe_float(r.get("fund_shares"))
            if sh is None:
                continue
            if prev_share is not None:
                delta = sh - prev_share
                share_vals.append(delta)
                nav_v = safe_float(r.get("unit_nav"))
                if nav_v is not None and nav_v > 0.0:
                    flow_vals.append(delta * nav_v)
            prev_share = sh
        flow_vals = flow_vals[-_ETF_FLOW_WINDOW:]
        share_vals = share_vals[-_ETF_FLOW_WINDOW:]

        nav_as_of_date, lagged_prem = resolve_lagged_etf_premium(
            nav_history,
            latest_close=close_v,
            latest_trade_date=trade_date,
            existing_lagged_premium=None,
            clock=clock,
        )
        nav_prem: float | None = None
        if nav_lag_days == 0:
            if lagged_prem is not None:
                nav_prem = lagged_prem
                lagged_prem = None
            elif (
                nav_history
                and nav_as_of_date is not None
                and trade_date is not None
                and nav_as_of_date == trade_date
                and close_v is not None
            ):
                latest_nav = safe_float(nav_history[-1].get("unit_nav"))
                if latest_nav is not None and latest_nav > 0.0:
                    nav_prem = (close_v - latest_nav) / latest_nav

        return ETFRotationItemView(
            instrument_id=instrument_id,
            ts_code=ts_code,
            name=name,
            asset_class_group=asset_group,
            raw_etf_category=raw_cat,
            trade_date=trade_date,
            close=close_v,
            pct_change=pct_v,
            amount=amt_v,
            return_5d=_compute_trailing_return(prices_only, _RET_5D_LOOKBACK),
            return_20d=_compute_trailing_return(prices_only, _RET_20D_LOOKBACK),
            return_60d=_compute_trailing_return(prices_only, _RET_60D_LOOKBACK),
            return_ytd=_compute_ytd_return(dated_adj_prices),
            slope_r2_20d=_compute_log_ols_slope_r2(prices_only),
            vol_20d=_compute_annualized_vol_20d(prices_only),
            net_flow_5d_cny=sum(flow_vals) if flow_vals else None,
            share_change_5d=sum(share_vals) if share_vals else None,
            nav_premium_rate=nav_prem,
            lagged_premium_rate=lagged_prem,
            nav_lag_days=nav_lag_days,
            nav_as_of_date=nav_as_of_date,
            settlement_cycle=settlement_cycle,
            limit_pct=limit_pct,
            adj_status=_ADJ_QUARANTINED_STATUS if is_quarantined else adj_status,
        )
