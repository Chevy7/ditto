"""
Markets read models & PIT orchestration facade (Macro, Heatmap, ETF Rotation).

Pure statistical, series-alignment, and momentum/flow computations live in
``ditto_features.market_context.{macro_quadrants,etf_rotation}``; ETF category
taxonomy lives in ``ditto_kernel.etf_taxonomy``. This query facade strictly
reads PIT-visible frames through ``LakeQueryService(QueryClock)`` and
``ReferenceReaderPort`` to assemble application view DTOs.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Final, Literal, NamedTuple, TypeGuard

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.price_limits import derive_stock_limit_flags
from ditto_data.lake.query_service import LakeQueryService
from ditto_features.market_context.etf_rotation import (
    compute_etf_rotation_item_metrics,
    etf_ranking_bars,
    etf_ranking_candidates,
)
from ditto_features.market_context.macro_quadrants import (
    CSI300_CODE,
    FUTURES_PRODUCTS,
    compute_alfred_vintage_revisions,
    compute_cn_us_spread_series,
    compute_erp_band_series,
    compute_fed_liquidity_series,
    compute_futures_basis_series,
    compute_limit_sentiment_series,
    compute_small_cap_turnover_share,
)
from ditto_kernel.etf_taxonomy import (
    CANONICAL_ETF_ASSET_CLASSES,
    ETFAssetClassGroup,
    ETFMasterEligibility,
    evaluate_etf_master_eligibility,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import (
    InstrumentMasterRow,
    InstrumentSummary,
    ReferenceReaderPort,
)
from ditto_kernel.scalars import finite_float as safe_float

from ditto_application.contracts.lake_generation import require_lake_generation
from ditto_application.exceptions import AppQueryError
from ditto_application.queries._lake_frames import (
    latest_visible_date,
    load_instrument_master,
    query_recent_with_fallback,
    resolve_default_clock,
    resolve_latest_watermark_clock,
    shift_date_clamped,
    subtract_years,
)
from ditto_application.queries.market_yields import (
    MarketYieldReader,
    YieldEvidence,
    YieldSeries,
)

__all__ = [
    "AlfredVintageAnnotationView",
    "CnUsSpreadPointView",
    "CnUsSpreadQuadrantView",
    "ETFExcludedItemView",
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
    "MacroOverviewView",
    "MacroPricePointView",
    "MacroQuadrantsView",
    "MarketsQueryFacade",
]

type HeatmapConstituentStatus = Literal[
    "active", "suspended", "unclassified", "missing_quote", "flat_zero"
]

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
_UNCLASSIFIED_CODE: Final[str] = "UNCLASSIFIED"
_UNCLASSIFIED_NAME: Final[str] = "未分类"
_FLAT_ZERO_EPS: Final[float] = 1e-12
_LEADER_TOP_N: Final[int] = 3
_ETF_HISTORY_LOOKBACK_DAYS: Final[int] = 160
_OVERVIEW_ETF_LIMIT: Final[int] = 6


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
    effective_obs_count: int = 0
    calendar_obs_count: int = 0
    coverage_ratio: float | None = None
    cn_yield_date: date | None = None
    cn_yield: YieldEvidence | None = None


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
    cn_yield: YieldEvidence | None = None
    us_yield: YieldEvidence | None = None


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
    ticker: str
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
class MacroPricePointView:
    obs_date: date
    gold_close: float | None
    nasdaq_close: float | None


@dataclass(frozen=True, slots=True)
class MacroOverviewView:
    """ERP computed over the full window and exact prices for the three-year chart."""

    clock: QueryClock | None
    lake_generation_id: int | None
    data_available: bool
    lookback_years: int
    q1_erp_bands: ErpBandQuadrantView
    gold_symbol: str | None
    nasdaq_symbol: str | None
    price_points: tuple[MacroPricePointView, ...]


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
    lake_generation_id: int | None = None


# ----------------------------------------------------------------------
# Industry Heatmap Read Models (View 2)
# ----------------------------------------------------------------------


class _HeatmapQuote(NamedTuple):
    close: float | None
    pre_close: float | None
    amount: float | None
    volume: float | None
    is_suspended: bool | None
    adj_status: str | None


@dataclass(frozen=True, slots=True, eq=False)
class _HeatmapInputs:
    clock: QueryClock
    generation: int
    trade_date: date
    quotes: pl.DataFrame
    market_caps: pl.DataFrame
    members: Mapping[int, tuple[str, str]]
    flow: Mapping[str, float]
    instruments: Mapping[int, InstrumentSummary]

    def matches(self, other: _HeatmapInputs) -> bool:
        # Compare the two one-day frames before materializing thousands of rows.
        return (
            self.generation == other.generation
            and self.clock == other.clock
            and self.trade_date == other.trade_date
            and self.quotes.equals(other.quotes)
            and self.market_caps.equals(other.market_caps)
            and self.members == other.members
            and self.flow == other.flow
            and self.instruments == other.instruments
        )


@dataclass(frozen=True, slots=True)
class IndustryHeatmapConstituentView:
    """Single constituent cell inside an SW L1 industry heatmap block."""

    instrument_id: int
    ticker: str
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
class IndustryUnclassifiedSummaryView:
    """Securities lacking a PIT Shenwan L1 industry mapping (kept separate)."""

    stock_count: int
    sample_tickers: tuple[str, ...]
    weighted_pct_change: float | None
    reason: str


@dataclass(frozen=True, slots=True)
class IndustryHeatmapView:
    """Complete read model powering ``GET /api/v1/markets/industry-heatmap``."""

    clock: QueryClock | None
    data_available: bool
    trade_date: date | None
    total_amount: float
    total_circ_mv: float
    industries: tuple[IndustryHeatmapGroupView, ...]
    formal_industry_count: int = 0
    advancing_formal_count: int = 0
    effective_formal_count: int = 0
    expected_formal_count: int = 31
    top_formal_industry_code: str | None = None
    top_formal_industry_name: str | None = None
    top_formal_pct_change: float | None = None
    unclassified_summary: IndustryUnclassifiedSummaryView | None = None
    lake_generation_id: int | None = None


# ----------------------------------------------------------------------
# ETF Rotation Read Models (View 3)
# ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ETFRotationItemView:
    """Single ETF momentum, volatility, flow, premium, and trading-rule row."""

    instrument_id: int
    ticker: str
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
class ETFExcludedItemView:
    """Inspectable excluded/stale/unverified ETF row."""

    instrument_id: int
    ticker: str
    name: str
    trade_date: date | None
    close: float | None
    change_rate: float | None
    return_20d: float | None
    first_exclusion_reason: str
    exclusion_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ETFRotationView:
    """Complete read model powering ``GET /api/v1/markets/etf-rotation``."""

    clock: QueryClock | None
    data_available: bool
    trade_date: date | None
    groups: tuple[ETFRotationGroupView, ...]
    current_quote_count: int = 0
    lake_generation_id: int | None = None
    target_date: date | None = None
    raw_candidate_count: int = 0
    category_eligible_count: int = 0
    target_date_eligible_count: int = 0
    ranked_count: int = 0
    metric_eligible_counts: Mapping[str, int] = field(default_factory=dict)
    exclusion_counts: Mapping[str, int] = field(default_factory=dict)
    excluded_items: tuple[ETFExcludedItemView, ...] = ()


@dataclass(frozen=True, slots=True, eq=False)
class _ETFRotationInputs:
    clock: QueryClock
    generation: int
    target_date: date | None
    bars: pl.DataFrame
    master: tuple[InstrumentMasterRow, ...]
    nav_digest: int | None

    def matches(self, other: _ETFRotationInputs) -> bool:
        return (
            self.generation == other.generation
            and self.clock == other.clock
            and self.target_date == other.target_date
            and self.nav_digest == other.nav_digest
            and self.master == other.master
            and self.bars.equals(other.bars)
        )


def _leading_industries(
    groups: tuple[IndustryHeatmapGroupView, ...],
) -> tuple[IndustryHeatmapGroupView, ...]:
    # Stable order keeps the full heatmap's amount/code order for tied returns.
    ordered = sorted(
        groups,
        key=lambda g: (
            g.weighted_pct_change
            if g.weighted_pct_change is not None
            else float("-inf")
        ),
        reverse=True,
    )
    return tuple(replace(g, constituents=()) for g in ordered[:24])


def _quoted_on(item: ETFRotationItemView, day: date | None) -> bool:
    return (
        day is not None
        and item.trade_date == day
        and item.close is not None
        and item.close > 0
    )


def _finite(val: float | None) -> TypeGuard[float]:
    return val is not None and math.isfinite(val)


def _etf_rank_key(item: ETFRotationItemView) -> tuple[float, float, float, str]:
    return (
        -(item.return_20d if _finite(item.return_20d) else float("-inf")),
        -(item.slope_r2_20d if _finite(item.slope_r2_20d) else float("-inf")),
        -(item.amount if _finite(item.amount) else -1.0),
        item.ticker,
    )


def _return_20d_eligible(item: ETFRotationItemView, day: date | None) -> bool:
    return (
        _quoted_on(item, day) and item.adj_status == "OK" and _finite(item.return_20d)
    )


def _compute_etf_metric_eligible_counts(
    items: Sequence[ETFRotationItemView],
) -> dict[str, int]:
    ok_items = [it for it in items if it.adj_status == "OK"]
    return {
        "change_rate": sum(1 for it in items if _finite(it.pct_change)),
        "return_5d": sum(1 for it in ok_items if _finite(it.return_5d)),
        "return_20d": sum(1 for it in ok_items if _finite(it.return_20d)),
        "return_60d": sum(1 for it in ok_items if _finite(it.return_60d)),
        "return_ytd": sum(1 for it in ok_items if _finite(it.return_ytd)),
        "slope_r2_20d": sum(1 for it in ok_items if _finite(it.slope_r2_20d)),
        "vol_20d": sum(1 for it in ok_items if _finite(it.vol_20d)),
        "net_flow_5d_cny": sum(1 for it in items if _finite(it.net_flow_5d_cny)),
        "nav_premium_rate": sum(1 for it in items if _finite(it.nav_premium_rate)),
    }


def _classify_etf_rotation_pool(
    *,
    meta_by_id: Mapping[int, InstrumentMasterRow],
    eligibility_by_id: Mapping[int, ETFMasterEligibility],
    all_bars: Mapping[int, pl.DataFrame],
    target_date: date,
) -> tuple[list[int], dict[str, int], list[ETFExcludedItemView]]:
    orphan_bar_ids = sorted(set(all_bars) - set(meta_by_id))
    excluded_items: list[ETFExcludedItemView] = []
    exclusion_counts: Counter[str] = Counter()

    def _record_excluded(
        iid: int, ticker: str, name: str, reasons: tuple[str, ...]
    ) -> None:
        td, close_v, chg = _latest_quote_summary(all_bars.get(iid))
        first = reasons[0]
        exclusion_counts[first] += 1
        excluded_items.append(
            ETFExcludedItemView(
                instrument_id=iid,
                ticker=ticker,
                name=name,
                trade_date=td,
                close=close_v,
                change_rate=chg,
                return_20d=None,
                first_exclusion_reason=first,
                exclusion_reasons=reasons,
            )
        )

    target_eligible_ids: list[int] = []
    for iid in sorted(meta_by_id):
        meta = meta_by_id[iid]
        verdict = eligibility_by_id[iid]
        if not verdict.eligible:
            _record_excluded(
                iid, meta.vendor_code, meta.name, verdict.exclusion_reasons
            )
            continue
        bar_frame = all_bars.get(iid)
        if bar_frame is None or bar_frame.is_empty():
            _record_excluded(iid, meta.vendor_code, meta.name, ("missing_quote",))
            continue
        td, close_v, _chg = _latest_quote_summary(bar_frame)
        if td != target_date:
            _record_excluded(iid, meta.vendor_code, meta.name, ("stale_quote",))
            continue
        if close_v is None or not math.isfinite(close_v) or close_v <= 0.0:
            _record_excluded(iid, meta.vendor_code, meta.name, ("invalid_quote",))
            continue
        target_eligible_ids.append(iid)

    for iid in orphan_bar_ids:
        _record_excluded(iid, str(iid), str(iid), ("orphan_bar_no_master",))

    excluded_items.sort(key=lambda e: (e.first_exclusion_reason, e.ticker))
    return target_eligible_ids, dict(exclusion_counts), excluded_items


def _build_etf_rotation_item(
    *,
    instrument_id: int,
    meta: InstrumentMasterRow | None,
    bar_frame: pl.DataFrame | None,
    nav_frame: pl.DataFrame | None,
    clock: QueryClock,
) -> ETFRotationItemView:
    m = compute_etf_rotation_item_metrics(
        instrument_id=instrument_id,
        meta=meta,
        history=bar_frame.to_dicts() if bar_frame is not None else [],
        nav_history=nav_frame.to_dicts() if nav_frame is not None else [],
        clock=clock,
    )
    return ETFRotationItemView(
        instrument_id=m.instrument_id,
        ticker=m.ticker,
        name=m.name,
        asset_class_group=m.asset_class_group,
        raw_etf_category=m.raw_etf_category,
        trade_date=m.trade_date,
        close=m.close,
        pct_change=m.daily_return_rate,
        amount=m.amount,
        return_5d=m.return_5d,
        return_20d=m.return_20d,
        return_60d=m.return_60d,
        return_ytd=m.return_ytd,
        slope_r2_20d=m.slope_r2_20d,
        vol_20d=m.vol_20d,
        net_flow_5d_cny=m.net_flow_5d_cny,
        share_change_5d=m.share_change_5d,
        nav_premium_rate=m.nav_premium_rate,
        lagged_premium_rate=m.lagged_premium_rate,
        nav_lag_days=m.nav_lag_days,
        nav_as_of_date=m.nav_as_of_date,
        settlement_cycle=m.settlement_cycle,
        limit_pct=m.price_limit_rate,
        adj_status=m.adj_status,
    )


def _assemble_etf_rotation_groups(
    *,
    target_eligible_ids: Sequence[int],
    meta_by_id: Mapping[int, InstrumentMasterRow],
    eligibility_by_id: Mapping[int, ETFMasterEligibility],
    bars: Mapping[int, pl.DataFrame],
    navs: Mapping[int, pl.DataFrame],
    clock: QueryClock,
    overview: bool,
) -> tuple[list[ETFRotationGroupView], dict[str, int]]:
    bucketed: dict[ETFAssetClassGroup, list[ETFRotationItemView]] = {
        grp: [] for grp in CANONICAL_ETF_ASSET_CLASSES
    }
    count_only: Counter[ETFAssetClassGroup] = Counter()
    for iid in target_eligible_ids:
        grp = eligibility_by_id[iid].asset_class_group
        if grp is None:
            continue
        if overview and iid not in bars:
            count_only[grp] += 1
            continue
        bucketed[grp].append(
            _build_etf_rotation_item(
                instrument_id=iid,
                meta=meta_by_id.get(iid),
                bar_frame=bars.get(iid),
                nav_frame=navs.get(iid),
                clock=clock,
            )
        )
    groups = [
        ETFRotationGroupView(
            asset_class_group=grp,
            count=len(bucketed[grp]) + count_only[grp],
            items=tuple(sorted(bucketed[grp], key=_etf_rank_key)),
        )
        for grp in CANONICAL_ETF_ASSET_CLASSES
    ]
    metric_counts = _compute_etf_metric_eligible_counts(
        [it for g in groups for it in g.items]
    )
    return groups, metric_counts


def _leading_etf_ids(
    groups: Sequence[ETFRotationGroupView], day: date | None
) -> set[int]:
    ordered = sorted(
        (
            item
            for group in groups
            for item in group.items
            if _return_20d_eligible(item, day)
        ),
        key=_etf_rank_key,
    )
    return {item.instrument_id for item in ordered[:_OVERVIEW_ETF_LIMIT]}


def _slice_etf_overview(view: ETFRotationView) -> ETFRotationView:
    leaders = _leading_etf_ids(view.groups, view.target_date)
    sliced_groups = tuple(
        replace(
            group,
            items=tuple(it for it in group.items if it.instrument_id in leaders),
        )
        for group in view.groups
    )
    return replace(
        view,
        groups=sliced_groups,
        ranked_count=sum(len(g.items) for g in sliced_groups),
    )


def _empty_etf_rotation_view(
    *,
    clock: QueryClock | None,
    lake_generation_id: int | None = None,
    target_date: date | None = None,
    raw_candidate_count: int = 0,
    category_eligible_count: int = 0,
    exclusion_counts: Mapping[str, int] | None = None,
    excluded_items: tuple[ETFExcludedItemView, ...] = (),
) -> ETFRotationView:
    return ETFRotationView(
        clock=clock,
        lake_generation_id=lake_generation_id,
        data_available=False,
        current_quote_count=0,
        trade_date=None,
        target_date=target_date,
        raw_candidate_count=raw_candidate_count,
        category_eligible_count=category_eligible_count,
        target_date_eligible_count=0,
        ranked_count=0,
        metric_eligible_counts={
            "change_rate": 0,
            "return_5d": 0,
            "return_20d": 0,
            "return_60d": 0,
            "return_ytd": 0,
            "slope_r2_20d": 0,
            "vol_20d": 0,
            "net_flow_5d_cny": 0,
            "nav_premium_rate": 0,
        },
        exclusion_counts=dict(exclusion_counts or {}),
        excluded_items=excluded_items,
        groups=tuple(
            ETFRotationGroupView(asset_class_group=grp, count=0, items=())
            for grp in CANONICAL_ETF_ASSET_CLASSES
        ),
    )


def _latest_quote_summary(
    frame: pl.DataFrame | None,
) -> tuple[date | None, float | None, float | None]:
    if frame is None or frame.is_empty():
        return None, None, None
    last = frame.row(-1, named=True)
    td = last.get("trade_date")
    trade_d = td if isinstance(td, date) else None
    close_v = safe_float(last.get("close"))
    pre_v = safe_float(last.get("pre_close"))
    chg = (
        ((close_v - pre_v) / pre_v)
        if (close_v is not None and pre_v is not None and pre_v > 0.0)
        else None
    )
    return trade_d, close_v, chg


def _by_instrument(frame: pl.DataFrame) -> dict[int, pl.DataFrame]:
    """Keep histories columnar until computing a displayed instrument."""
    if frame.is_empty():
        return {}
    ordered = frame.sort(["instrument_id", "trade_date"], maintain_order=True)
    return {
        int(part.item(0, "instrument_id")): part
        for part in ordered.partition_by("instrument_id")
    }


def _empty_macro_quadrants(lookback_years: int) -> MacroQuadrantsView:
    return MacroQuadrantsView(
        clock=None,
        data_available=False,
        lookback_years=lookback_years,
        q1_erp_bands=ErpBandQuadrantView(
            index_code=CSI300_CODE,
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
    """PIT-enforced Markets query service (Macro, Heatmap, ETF Rotation)."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        exchange: str = "SSE",
    ) -> None:
        self._lake = lake_query
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._yields = MarketYieldReader(lake_query, reference_store, catalog_store)
        self._exchange = exchange
        self._last_heatmap: tuple[_HeatmapInputs, IndustryHeatmapView] | None = None
        self._last_etf_rotation: tuple[_ETFRotationInputs, ETFRotationView] | None = (
            None
        )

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
        code_map = self._reference_store.get_tickers_by_ids(iids)
        return frame.with_columns(
            pl.col("instrument_id")
            .replace_strict(code_map, default=None, return_dtype=pl.String)
            .alias(alias)
        )

    def _macro_clock(
        self, clock: QueryClock | None, lookback_years: int
    ) -> QueryClock | None:
        if lookback_years < 1:
            raise AppQueryError(
                "lookback_years must be >= 1",
                code="MARKETS_INVALID_LOOKBACK",
                lookback_years=lookback_years,
            )
        return resolve_latest_watermark_clock(
            self._catalog_store, _MACRO_CLOCK_DATASETS, clock=clock
        )

    def _macro_prices(
        self,
        resolved_clock: QueryClock,
        lookback_start: date,
        *,
        fx_start: date | None = None,
    ) -> tuple[pl.DataFrame, pl.DataFrame]:
        price_columns = ("instrument_id", "trade_date", "close")
        index_columns = (*price_columns, "amount")
        fx_part = self._attach_vendor_code_col(
            self._lake.query(
                "fx_bar_daily",
                clock=resolved_clock,
                start_date=fx_start,
                columns=price_columns,
            ),
            alias="symbol",
        )
        comm_part = self._attach_vendor_code_col(
            self._lake.query(
                "commodity_spot_bar_daily",
                clock=resolved_clock,
                start_date=fx_start,
                columns=price_columns,
            ),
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
                "idx_bar_daily",
                clock=resolved_clock,
                start_date=lookback_start,
                columns=index_columns,
            ),
            alias="index_code",
        )
        global_idx_part = self._attach_vendor_code_col(
            self._lake.query(
                "idx_global_bar_daily",
                clock=resolved_clock,
                start_date=lookback_start,
                columns=index_columns,
            ),
            alias="index_code",
        )
        idx_parts = [p for p in (cn_idx_part, global_idx_part) if not p.is_empty()]
        idx_df = (
            pl.concat(idx_parts, how="diagonal_relaxed")
            if len(idx_parts) > 1
            else (idx_parts[0] if idx_parts else pl.DataFrame())
        )

        return fx_df, idx_df

    def get_macro_overview(
        self,
        *,
        clock: QueryClock | None = None,
        lookback_years: int = 10,
    ) -> MacroOverviewView:
        """Read only the overview inputs without truncating the ERP distribution."""
        generation = self._lake.latest_generation_id()
        resolved_clock = self._macro_clock(clock, lookback_years)
        if resolved_clock is None:
            return MacroOverviewView(
                clock=None,
                lake_generation_id=None,
                data_available=False,
                lookback_years=lookback_years,
                q1_erp_bands=_empty_macro_quadrants(lookback_years).q1_erp_bands,
                gold_symbol=None,
                nasdaq_symbol=None,
                price_points=(),
            )
        lookback_start = subtract_years(resolved_clock.as_of_date, lookback_years)
        cn = self._yields.china(resolved_clock)
        q1 = self._build_q1_erp_bands(
            resolved_clock,
            lookback_start=lookback_start,
            cn=cn,
            include_points=False,
        )
        price_start = max(lookback_start, subtract_years(resolved_clock.as_of_date, 3))
        fx_df, idx_df = self._macro_prices(
            resolved_clock, price_start, fx_start=price_start
        )
        prices = compute_fed_liquidity_series(
            lookback_start=price_start,
            fred_df=pl.DataFrame(),
            fx_df=fx_df,
            idx_df=idx_df,
        )
        points = tuple(
            MacroPricePointView(p.obs_date, p.gold_close, p.nasdaq_close)
            for p in prices.points
            if p.gold_close is not None or p.nasdaq_close is not None
        )
        return MacroOverviewView(
            lake_generation_id=require_lake_generation(
                self._lake.latest_generation_id(), generation
            ),
            clock=resolved_clock,
            data_available=bool(q1.effective_obs_count or points),
            lookback_years=lookback_years,
            q1_erp_bands=q1,
            gold_symbol=prices.gold_symbol,
            nasdaq_symbol=prices.nasdaq_symbol,
            price_points=points,
        )

    def get_macro_quadrants(
        self,
        *,
        clock: QueryClock | None = None,
        lookback_years: int = 10,
    ) -> MacroQuadrantsView:
        """Assemble Q1 ERP, Q2 CN-US spread, Q3 Fed liquidity, Q4 basis/vintages."""
        generation = self._lake.latest_generation_id()
        resolved_clock = self._macro_clock(clock, lookback_years)
        if resolved_clock is None:
            return _empty_macro_quadrants(lookback_years)

        lookback_start = subtract_years(resolved_clock.as_of_date, lookback_years)
        cn = self._yields.china(resolved_clock)
        fred_df = self._lake.query("macro_us_indicator_vintages", clock=resolved_clock)
        us = self._yields.us(resolved_clock, fred_df)
        fx_df, idx_df = self._macro_prices(resolved_clock, lookback_start)
        q1 = self._build_q1_erp_bands(
            resolved_clock,
            lookback_start=lookback_start,
            cn=cn,
        )
        q2_res = compute_cn_us_spread_series(
            lookback_start=lookback_start,
            cn_points=cn.points,
            us_rate_points=us.points,
            fred_df=fred_df,
            fx_df=fx_df,
        )
        q2 = CnUsSpreadQuadrantView(
            latest_date=q2_res.latest_date,
            cn_yield=cn.evidence,
            us_yield=us.evidence,
            latest_cn_10y=q2_res.latest_cn_10y,
            latest_us_10y=q2_res.latest_us_10y,
            latest_spread=q2_res.latest_spread,
            latest_usdcny=q2_res.latest_usdcny,
            fx_symbol=q2_res.fx_symbol,
            points=tuple(
                CnUsSpreadPointView(
                    obs_date=p.obs_date,
                    cn_10y_yield=p.cn_10y_yield,
                    us_10y_yield=p.us_10y_yield,
                    cn_us_10y_spread=p.cn_us_10y_spread,
                    usdcny=p.usdcny,
                )
                for p in q2_res.points
            ),
        )
        q3_res = compute_fed_liquidity_series(
            lookback_start=lookback_start,
            fred_df=fred_df,
            fx_df=fx_df,
            idx_df=idx_df,
        )
        q3 = FedLiquidityQuadrantView(
            latest_date=q3_res.latest_date,
            latest_fed_net_liquidity_bn_usd=q3_res.latest_fed_net_liquidity_bn_usd,
            latest_walcl_bn_usd=q3_res.latest_walcl_bn_usd,
            latest_wtregen_bn_usd=q3_res.latest_wtregen_bn_usd,
            latest_rrp_bn_usd=q3_res.latest_rrp_bn_usd,
            latest_real_yield_10y=q3_res.latest_real_yield_10y,
            latest_gold_close=q3_res.latest_gold_close,
            latest_nasdaq_close=q3_res.latest_nasdaq_close,
            gold_symbol=q3_res.gold_symbol,
            nasdaq_symbol=q3_res.nasdaq_symbol,
            points=tuple(
                FedLiquidityPointView(
                    obs_date=p.obs_date,
                    walcl_bn_usd=p.walcl_bn_usd,
                    wtregen_bn_usd=p.wtregen_bn_usd,
                    rrp_bn_usd=p.rrp_bn_usd,
                    fed_net_liquidity_bn_usd=p.fed_net_liquidity_bn_usd,
                    real_yield_10y=p.real_yield_10y,
                    gold_close=p.gold_close,
                    nasdaq_close=p.nasdaq_close,
                )
                for p in q3_res.points
            ),
        )
        q4 = self._build_q4_futures_sentiment(
            resolved_clock,
            lookback_start=lookback_start,
            idx_df=idx_df,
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
            lake_generation_id=require_lake_generation(
                self._lake.latest_generation_id(), generation
            ),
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
        cn: YieldSeries,
        include_points: bool = True,
    ) -> ErpBandQuadrantView:
        csi_iid = self._reference_store.resolve_instrument_id(CSI300_CODE)
        val_df = (
            self._lake.query(
                "idx_valuation_daily",
                clock=clock,
                start_date=lookback_start,
                instrument_ids=[csi_iid],
                columns=("trade_date", "pe_ttm"),
            )
            if csi_iid is not None
            else pl.DataFrame()
        )
        res = compute_erp_band_series(val_df, cn.points, index_code=CSI300_CODE)
        effective_obs = len(res.points)
        cal_obs = 0
        if res.latest_date is not None and lookback_start <= res.latest_date:
            try:
                cal_obs = len(
                    self._reference_store.list_trading_days(
                        lookback_start, res.latest_date
                    )
                )
            except LookupError:
                cal_obs = effective_obs
        cov_ratio = round(effective_obs / cal_obs, 6) if cal_obs > 0 else None
        return ErpBandQuadrantView(
            cn_yield_date=res.points[-1].yield_date if res.points else None,
            cn_yield=cn.evidence,
            index_code=res.index_code,
            latest_date=res.latest_date,
            latest_pe_ttm=res.latest_pe_ttm,
            latest_earnings_yield=res.latest_earnings_yield,
            latest_cn_10y_yield=res.latest_cn_10y_yield,
            latest_erp=res.latest_erp,
            p20=res.p20,
            p50=res.p50,
            p80=res.p80,
            current_percentile_rank=res.current_percentile_rank,
            points=tuple(
                ErpBandPointView(
                    trade_date=p.trade_date,
                    pe_ttm=p.pe_ttm,
                    earnings_yield=p.earnings_yield,
                    cn_10y_yield=p.cn_10y_yield,
                    erp=p.erp,
                )
                for p in res.points
            )
            if include_points
            else (),
            effective_obs_count=effective_obs,
            calendar_obs_count=cal_obs,
            coverage_ratio=cov_ratio,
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
            self._reference_store.get_tickers_by_ids(spot_ids) if spot_ids else {}
        )
        ticker_map = self._reference_store.get_tickers_by_ids(iids)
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
                if prefix in FUTURES_PRODUCTS:
                    prod_by_iid[iid] = prefix
        return prod_by_iid, spot_by_iid, ticker_map

    def _build_q4_futures_sentiment(
        self,
        clock: QueryClock,
        *,
        lookback_start: date,
        idx_df: pl.DataFrame,
    ) -> FuturesSentimentQuadrantView:
        basis_df = self._lake.query(
            "fut_index_basis_daily", clock=clock, start_date=lookback_start
        )
        if basis_df.is_empty():
            raw_latest_basis, raw_basis_series = (), ()
        else:
            iids = [
                int(iid)
                for iid in basis_df.get_column("instrument_id")
                .drop_nulls()
                .unique()
                .to_list()
            ]
            prod_by_iid, spot_by_iid, ticker_map = self._resolve_futures_product_maps(
                iids
            )
            raw_latest_basis, raw_basis_series = compute_futures_basis_series(
                basis_df,
                prod_by_iid=prod_by_iid,
                spot_by_iid=spot_by_iid,
                ticker_map=ticker_map,
            )
        latest_basis = tuple(
            FuturesBasisLatestView(
                product=b.product,
                trade_date=b.trade_date,
                ticker=b.ticker,
                spot_index_code=b.spot_index_code,
                futures_close=b.futures_close,
                spot_close=b.spot_close,
                basis=b.basis,
                basis_rate=b.basis_rate,
                annualized_basis_rate=b.annualized_basis_rate,
            )
            for b in raw_latest_basis
        )
        basis_series = tuple(
            FuturesBasisPointView(
                trade_date=b.trade_date,
                im_annualized_basis=b.im_annualized_basis,
                ic_annualized_basis=b.ic_annualized_basis,
                if_annualized_basis=b.if_annualized_basis,
                ih_annualized_basis=b.ih_annualized_basis,
            )
            for b in raw_basis_series
        )

        limit_df = self._lake.query(
            "eq_limit_hit_daily", clock=clock, start_date=lookback_start
        )
        eq_df = self._lake.query("eq_bar_daily", clock=clock, start_date=lookback_start)
        small_cap_by_date = compute_small_cap_turnover_share(idx_df, eq_df)
        eq_with_flags = (
            eq_df
            if eq_df.is_empty()
            or {"is_limit_up", "is_limit_down"}.issubset(eq_df.columns)
            else derive_stock_limit_flags(eq_df)
        )
        sentiment_series = tuple(
            LimitSentimentPointView(
                trade_date=p.trade_date,
                limit_up_count=p.limit_up_count,
                limit_down_count=p.limit_down_count,
                broken_limit_count=p.broken_limit_count,
                limit_up_ratio=p.limit_up_ratio,
                small_cap_turnover_share=p.small_cap_turnover_share,
            )
            for p in compute_limit_sentiment_series(
                limit_df, eq_with_flags, small_cap_by_date
            )
        )

        pit_vintages_df = self._lake.query_us_macro_vintage_revisions(clock=clock)
        alfred_vintages = tuple(
            AlfredVintageAnnotationView(
                indicator_code=v.indicator_code,
                series_id=v.series_id,
                obs_date=v.obs_date,
                realtime_start=v.realtime_start,
                previous_realtime_start=v.previous_realtime_start,
                previous_value=v.previous_value,
                revised_value=v.revised_value,
                revision_delta=v.revision_delta,
                unit=v.unit,
            )
            for v in compute_alfred_vintage_revisions(pit_vintages_df)
        )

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

    # ------------------------------------------------------------------
    # View 2: SW L1 Industry Heatmap
    # ------------------------------------------------------------------

    def get_industry_heatmap(
        self,
        *,
        clock: QueryClock | None = None,
        overview: bool = False,
    ) -> IndustryHeatmapView:
        """Assemble SW L1 industry treemap with explicit missing/suspended statuses."""
        generation = self._lake.latest_generation_id()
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
                lake_generation_id=require_lake_generation(
                    self._lake.latest_generation_id(), generation
                ),
                clock=resolved_clock,
                data_available=False,
                trade_date=None,
                total_amount=0.0,
                total_circ_mv=0.0,
                industries=(),
            )

        day_eq = eq_df.filter(pl.col("trade_date") == trade_date).select(
            "instrument_id",
            *(
                pl.when(pl.col(field).is_finite() & (pl.col(field) > 0)).then(
                    pl.col(field)
                )
                for field in ("close", "pre_close")
            ),
            *(
                pl.when(pl.col(field).is_finite() & (pl.col(field) >= 0)).then(
                    pl.col(field)
                )
                for field in ("amount", "volume")
            ),
            "is_suspended",
            "adj_status",
        )
        basic_df = self._lake.query(
            "eq_valuation_daily",
            clock=resolved_clock,
            start_date=trade_date,
            end_date=trade_date,
            columns=("instrument_id", "float_market_cap"),
        )
        ind_df = self._lake.query(
            "ref_industry_intervals",
            clock=resolved_clock,
            columns=("taxonomy", "instrument_id", "l1_code", "effective_from"),
        )
        flow_df = self._lake.query(
            "idx_sector_moneyflow_daily",
            clock=resolved_clock,
            start_date=trade_date,
            end_date=trade_date,
        )

        member_by_id = self._latest_industry_membership(ind_df)
        flow_by_key = self._index_industry_flow(flow_df)

        all_ids = sorted(
            set(day_eq.get_column("instrument_id").to_list()) | set(member_by_id)
        )
        meta_by_id = self._reference_store.get_instrument_summaries(all_ids)

        # Both projections use the same complete ranking. Re-read the PIT inputs
        # and reference names: a rename need not advance the lake generation.
        inputs = _HeatmapInputs(
            clock=resolved_clock,
            generation=generation,
            trade_date=trade_date,
            quotes=day_eq,
            market_caps=basic_df,
            members=member_by_id,
            flow=flow_by_key,
            instruments=meta_by_id,
        )
        last = self._last_heatmap
        if last is not None and last[0].matches(inputs):
            view = last[1]
        else:
            view = self._assemble_heatmap(inputs, all_ids)
        require_lake_generation(self._lake.latest_generation_id(), generation)
        self._last_heatmap = inputs, view
        if overview:
            return replace(view, industries=_leading_industries(view.industries))
        return view

    def _assemble_heatmap(
        self, inputs: _HeatmapInputs, all_ids: Sequence[int]
    ) -> IndustryHeatmapView:
        quote_rows = inputs.quotes.iter_rows()
        quote_by_id = {
            iid: _HeatmapQuote(close, prev, amount, volume, suspended, adj)
            for iid, close, prev, amount, volume, suspended, adj in quote_rows
        }
        circ_mv_by_id: dict[int, float] = {}
        for iid, cmv in inputs.market_caps.iter_rows():
            val = safe_float(cmv)
            if val is not None:
                circ_mv_by_id[int(iid)] = val

        grouped: dict[tuple[str, str], list[IndustryHeatmapConstituentView]] = (
            defaultdict(list)
        )
        for iid in all_ids:
            constituent = self._build_heatmap_constituent(
                instrument_id=iid,
                meta=inputs.instruments.get(iid),
                quote=quote_by_id.get(iid),
                membership=inputs.members.get(iid),
                circ_mv=circ_mv_by_id.get(iid),
                flow_by_key=inputs.flow,
            )
            grouped[(constituent.industry_code, constituent.industry_name)].append(
                constituent
            )

        all_groups = self._assemble_heatmap_groups(grouped, inputs.flow)
        formal_groups = tuple(
            g for g in all_groups if g.industry_code != _UNCLASSIFIED_CODE
        )
        unclassified_group = next(
            (g for g in all_groups if g.industry_code == _UNCLASSIFIED_CODE),
            None,
        )
        advancing_formal = sum(
            1
            for g in formal_groups
            if g.weighted_pct_change is not None and g.weighted_pct_change > 0.0
        )
        effective_formal = sum(
            1 for g in formal_groups if g.weighted_pct_change is not None
        )
        ranked_formal = [g for g in formal_groups if g.weighted_pct_change is not None]
        ranked_formal.sort(
            key=lambda g: (
                -(g.weighted_pct_change if g.weighted_pct_change is not None else 0.0),
                g.industry_code,
            )
        )
        top_formal = ranked_formal[0] if ranked_formal else None
        unclassified_summary = (
            IndustryUnclassifiedSummaryView(
                stock_count=len(unclassified_group.constituents),
                sample_tickers=tuple(
                    c.ticker for c in unclassified_group.constituents[:10]
                ),
                weighted_pct_change=unclassified_group.weighted_pct_change,
                reason="缺少申万一级行业区间映射",
            )
            if unclassified_group is not None and unclassified_group.constituents
            else None
        )
        total_amount = sum(g.total_amount for g in all_groups)
        total_circ_mv = sum(g.total_circ_mv for g in all_groups)
        return IndustryHeatmapView(
            lake_generation_id=inputs.generation,
            clock=inputs.clock,
            data_available=bool(all_groups),
            trade_date=inputs.trade_date,
            total_amount=total_amount,
            total_circ_mv=total_circ_mv,
            formal_industry_count=len(formal_groups),
            industries=formal_groups,
            advancing_formal_count=advancing_formal,
            effective_formal_count=effective_formal,
            expected_formal_count=31,
            top_formal_industry_code=(
                top_formal.industry_code if top_formal is not None else None
            ),
            top_formal_industry_name=(
                top_formal.industry_name if top_formal is not None else None
            ),
            top_formal_pct_change=(
                top_formal.weighted_pct_change if top_formal is not None else None
            ),
            unclassified_summary=unclassified_summary,
        )

    def _latest_industry_membership(
        self,
        ind_df: pl.DataFrame,
    ) -> dict[int, tuple[str, str]]:
        if ind_df.is_empty():
            return {}
        scoped = ind_df.filter(pl.col("taxonomy") == "sw_pit")
        if scoped.is_empty():
            scoped = ind_df
        dedup = scoped.sort(["instrument_id", "effective_from"]).unique(
            subset=["instrument_id"], keep="last"
        )
        sectors = self._reference_store.list_taxonomy_sectors(
            taxonomy="sw_pit"
        ) or self._reference_store.list_taxonomy_sectors(taxonomy="sw_2021")
        name_map = {s.sector_code: s.sector_name for s in sectors}
        return {
            iid: (code, name_map.get(code) or code)
            for iid, code in dedup.select("instrument_id", "l1_code").iter_rows()
            if code
        }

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
        meta: InstrumentSummary | None,
        quote: _HeatmapQuote | None,
        membership: tuple[str, str] | None,
        circ_mv: float | None,
        flow_by_key: Mapping[str, float],
    ) -> IndustryHeatmapConstituentView:
        ind_code, ind_name = membership or (_UNCLASSIFIED_CODE, _UNCLASSIFIED_NAME)
        code = meta.vendor_code if meta is not None else str(instrument_id)
        name = meta.name if meta is not None else code
        ind_flow = flow_by_key.get(ind_code)
        if ind_flow is None:
            ind_flow = flow_by_key.get(ind_name)

        close_v = quote.close if quote else None
        pre_v = quote.pre_close if quote else None
        amt_v = quote.amount if quote else None

        status, pct_change = MarketsQueryFacade._classify_constituent_status(
            has_membership=membership is not None,
            has_quote=quote is not None,
            is_suspended=bool(quote and quote.is_suspended),
            close_val=close_v,
            pre_close_val=pre_v,
            volume_val=quote.volume if quote else None,
            amount_val=amt_v,
        )
        return IndustryHeatmapConstituentView(
            instrument_id=instrument_id,
            ticker=code,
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
            adj_status=quote.adj_status if quote else None,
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

            top_amounts = (
                c.amount
                for c in ordered[:_LEADER_TOP_N]
                if c.amount is not None and c.amount > 0.0
            )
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

    def _etf_nav_history(
        self,
        clock: QueryClock,
        history_start: date,
        instrument_ids: Sequence[int] | None = None,
    ) -> dict[int, pl.DataFrame]:
        return _by_instrument(
            self._lake.query(
                "etf_nav_daily",
                clock=clock,
                start_date=history_start,
                instrument_ids=instrument_ids,
                columns=(
                    "instrument_id",
                    "trade_date",
                    "available_date",
                    "unit_nav",
                    "fund_shares",
                    "share_available_date",
                ),
            )
        )

    def _resolve_etf_target_date(self, clock: QueryClock) -> date | None:
        try:
            if clock.phase == "PRE_OPEN":
                return self._reference_store.prev_trading_day(
                    clock.as_of_date, exchange=self._exchange
                )
            if self._reference_store.is_trading_day(
                clock.as_of_date, exchange=self._exchange
            ):
                return clock.as_of_date
            return self._reference_store.prev_trading_day(
                clock.as_of_date, exchange=self._exchange
            )
        except LookupError:
            return None

    def get_etf_rotation(
        self,
        *,
        clock: QueryClock | None = None,
        overview: bool = False,
    ) -> ETFRotationView:
        """Assemble 6-bucket ETF rotation board with strict eligibility & date."""
        generation = self._lake.latest_generation_id()
        resolved_clock = resolve_default_clock(
            self._catalog_store, ("etf_bar_daily", "eq_bar_daily"), clock=clock
        )
        if resolved_clock is None:
            return _empty_etf_rotation_view(clock=None)

        target_date = self._resolve_etf_target_date(resolved_clock)
        if target_date is None:
            return _empty_etf_rotation_view(
                clock=resolved_clock,
                lake_generation_id=require_lake_generation(
                    self._lake.latest_generation_id(), generation
                ),
            )

        all_master_etfs = tuple(
            sorted(
                load_instrument_master(self._reference_store, asset_class="etf"),
                key=lambda row: row.instrument_id,
            )
        )
        meta_by_id = {row.instrument_id: row for row in all_master_etfs}
        eligibility_by_id = {
            row.instrument_id: evaluate_etf_master_eligibility(
                ticker=row.vendor_code,
                name=row.name,
                asset_class=row.asset_class,
                exchange=row.exchange,
                etf_category=row.etf_category,
                list_date=row.list_date,
                delist_date=row.delist_date,
                target_date=target_date,
            )
            for row in all_master_etfs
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
            columns=(
                "instrument_id",
                "trade_date",
                "close",
                "pre_close",
                "amount",
                "adj_factor",
                "adj_status",
            ),
        )
        cache_inputs = _ETFRotationInputs(
            clock=resolved_clock,
            generation=generation,
            target_date=target_date,
            bars=etf_df,
            master=all_master_etfs,
            nav_digest=None,
        )
        cached = self._last_etf_rotation
        if cached is not None and cached[0].matches(cache_inputs):
            require_lake_generation(self._lake.latest_generation_id(), generation)
            return _slice_etf_overview(cached[1]) if overview else cached[1]

        all_bars = _by_instrument(etf_df)
        target_eligible_ids, exclusion_counts, excluded_items = (
            _classify_etf_rotation_pool(
                meta_by_id=meta_by_id,
                eligibility_by_id=eligibility_by_id,
                all_bars=all_bars,
                target_date=target_date,
            )
        )
        raw_candidate_count = len(all_master_etfs) + len(
            set(all_bars) - set(meta_by_id)
        )
        category_eligible_count = sum(
            1 for v in eligibility_by_id.values() if v.eligible
        )
        if not target_eligible_ids:
            return _empty_etf_rotation_view(
                clock=resolved_clock,
                lake_generation_id=require_lake_generation(
                    self._lake.latest_generation_id(), generation
                ),
                target_date=target_date,
                raw_candidate_count=raw_candidate_count,
                category_eligible_count=category_eligible_count,
                exclusion_counts=exclusion_counts,
                excluded_items=tuple(excluded_items),
            )

        if overview:
            eligible_bars_df = etf_df.filter(
                pl.col("instrument_id").is_in(target_eligible_ids)
            )
            ranked = etf_ranking_bars(eligible_bars_df)
            _quoted_cnt, candidate_ids = etf_ranking_candidates(
                ranked, target_date, limit=_OVERVIEW_ETF_LIMIT
            )
            bars = {iid: all_bars[iid] for iid in candidate_ids if iid in all_bars}
            navs: dict[int, pl.DataFrame] = {}
        else:
            bars = {iid: all_bars[iid] for iid in target_eligible_ids}
            navs = self._etf_nav_history(
                resolved_clock, history_start, target_eligible_ids
            )

        groups, metric_eligible_counts = _assemble_etf_rotation_groups(
            target_eligible_ids=target_eligible_ids,
            meta_by_id=meta_by_id,
            eligibility_by_id=eligibility_by_id,
            bars=bars,
            navs=navs,
            clock=resolved_clock,
            overview=overview,
        )
        if overview:
            leaders = _leading_etf_ids(groups, target_date)
            leader_bars = {
                iid: all_bars[iid] for iid in sorted(leaders) if iid in all_bars
            }
            leader_navs = (
                self._etf_nav_history(resolved_clock, history_start, sorted(leaders))
                if leaders
                else {}
            )
            groups = [
                replace(
                    group,
                    items=tuple(
                        _build_etf_rotation_item(
                            instrument_id=item.instrument_id,
                            meta=meta_by_id.get(item.instrument_id),
                            bar_frame=leader_bars.get(item.instrument_id),
                            nav_frame=leader_navs.get(item.instrument_id),
                            clock=resolved_clock,
                        )
                        for item in group.items
                        if item.instrument_id in leaders
                    ),
                )
                for group in groups
            ]

        final_view = ETFRotationView(
            lake_generation_id=require_lake_generation(
                self._lake.latest_generation_id(), generation
            ),
            clock=resolved_clock,
            data_available=True,
            current_quote_count=len(target_eligible_ids),
            trade_date=target_date,
            target_date=target_date,
            raw_candidate_count=raw_candidate_count,
            category_eligible_count=category_eligible_count,
            target_date_eligible_count=len(target_eligible_ids),
            ranked_count=sum(len(g.items) for g in groups),
            metric_eligible_counts=metric_eligible_counts,
            exclusion_counts=exclusion_counts,
            excluded_items=tuple(excluded_items),
            groups=tuple(groups),
        )
        if not overview:
            self._last_etf_rotation = (cache_inputs, final_view)
        return final_view
