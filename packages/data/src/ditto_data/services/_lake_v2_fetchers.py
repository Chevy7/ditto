"""
Tushare & multi-source dataset fetchers for Data Layer v2 bootstrap and daily waves.

All physical outputs conform strictly to ``ditto_data.lake.schemas.LAKE_SCHEMAS``:
- Monetary amounts / market values in RMB yuan (Float64)
- Share / fund quantities in shares/units (Float64)
- Ratios, yields, returns, turnover rates as decimal fractions (Float64)
- Stable ``instrument_id: Int64`` via ``ReferenceReaderPort`` / ``LakeCatalogStore``
"""

from __future__ import annotations

import logging
import threading
import weakref
from bisect import bisect_right
from calendar import FRIDAY
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
from ditto_data.config import DataSourceSettings
from ditto_data.errors.integrity import CompanionCoverageError
from ditto_data.errors.network import (
    DataSourceError,
    PaginationCorruptionError,
    SourceAuthenticationError,
    SourceRateLimitError,
)
from ditto_data.ingestion.guards import (
    DEFAULT_PROVIDER_PAGE_CAPS,
    EmptySuspectError,
    fetch_with_bisection_guard,
)
from ditto_data.lake.corporate_events import filter_implemented_etf_dividends
from ditto_data.lake.financial_ttm import (
    build_financial_ttm,
    deduplicate_financial_disclosures,
)
from ditto_data.lake.price_limits import (
    ETF_LIMIT_AVAILABLE_FROM,
    MAIN_ST_10PCT_START,
    STK_LIMIT_AVAILABLE_FROM,
    PriceLimitDivergence,
    apply_etf_price_limits,
    apply_stock_price_limits,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import attach_dividend_terms_hash, empty_lake_frame
from ditto_data.quality.adj_quarantine import (
    ADJ_STATUS_OK,
)
from ditto_data.sources.tushare.adapters._guards import assert_single_trade_date
from ditto_data.sources.tushare.adapters.futures_basis import (
    FuturesBasisTushareAdapter,
)
from ditto_data.sources.tushare.adapters.smart_money_v2 import (
    SmartMoneyV2TushareAdapter,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error
from ditto_data.sources.tushare.utils.pagination import supports_offset_pagination

_LOGGER: Final = logging.getLogger(__name__)

__all__ = [
    "CORE_CN_INDICES",
    "CORE_GLOBAL_INDICES",
    "CORE_INDEX_VALUATION_CODES",
    "ETF_DAILY_COALESCE_COLUMNS",
    "SW_DAILY_AVAILABLE_FROM",
    "ShareFloatFetchOptions",
    "assert_exchange_coverage",
    "build_equity_adj_refetcher",
    "build_etf_adj_refetcher",
    "fetch_corp_equity_pledge_weekly_dates",
    "fetch_eq_margin_daily_dates",
    "fetch_equity_daily_basic_dates",
    "fetch_equity_daily_dates",
    "fetch_equity_earnings_events_range",
    "fetch_equity_fina_indicator_year",
    "fetch_equity_financial_raw_year",
    "fetch_equity_financial_ttm_from_raw",
    "fetch_equity_moneyflow_dates",
    "fetch_etf_daily_dates",
    "fetch_index_daily_range",
    "fetch_index_futures_basis_range",
    "fetch_index_global_range",
    "fetch_index_valuation_range",
    "fetch_ref_dividend_history",
    "fetch_ref_dividend_range",
    "fetch_ref_industry_member",
    "fetch_smart_holder_window",
    "fetch_smart_industry_flow_dates",
    "fetch_smart_industry_flow_day",
    "fetch_smart_limit_list_dates",
    "fetch_smart_repurchase_range",
    "fetch_smart_share_float_range",
    "fetch_sw_daily_and_valuation_range",
    "ref_dividend_window_start",
    "resolve_equity_instrument_ids",
]

CORE_CN_INDICES: Final[tuple[str, ...]] = (
    "000300.SH",  # 沪深300
    "000905.SH",  # 中证500
    "000852.SH",  # 中证1000
    "399006.SZ",  # 创业板指
    "000001.SH",  # 上证指数
    "399001.SZ",  # 深证成指
    "000016.SH",  # 上证50
    "000688.SH",  # 科创50
    "000922.CSI",  # 中证红利
)

# 20 official Tushare ``index_global`` benchmark codes (HSCEI is unsupported).
CORE_GLOBAL_INDICES: Final[tuple[str, ...]] = (
    "SPX",
    "DJI",
    "IXIC",
    "RUT",
    "HSI",
    "HKTECH",
    "XIN9",
    "N225",
    "KS11",
    "TWII",
    "FTSE",
    "GDAXI",
    "FCHI",
    "CSX5P",
    "AS51",
    "SENSEX",
    "SPTSX",
    "IBOVESPA",
    "RTS",
    "CKLSE",
)

CORE_INDEX_VALUATION_CODES: Final[tuple[str, ...]] = (
    "000300.SH",
    "000905.SH",
    "000852.SH",
    "000688.SH",
    "000016.SH",
    "000001.SH",
    "399001.SZ",
    "399006.SZ",
)

SW_DAILY_AVAILABLE_FROM: Final[date] = date(2012, 8, 1)

_COMPACT_DATE_LEN: Final[int] = 8
_LIMIT_EPSILON: Final[float] = 1e-6


def _date_expr(col_name: str) -> pl.Expr:
    return (
        pl.col(col_name)
        .cast(pl.String)
        .str.replace_all("-", "")
        .str.slice(0, _COMPACT_DATE_LEN)
        .str.to_date("%Y%m%d", strict=False)
    )


def _opt_float(df: pl.DataFrame, col_name: str, scale: float = 1.0) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(None, dtype=pl.Float64)
    expr = pl.col(col_name).cast(pl.Float64, strict=False)
    return expr * scale if scale != 1.0 else expr


def _opt_str(df: pl.DataFrame, col_name: str, default: str | None = None) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(default, dtype=pl.String)
    expr = pl.col(col_name).cast(pl.String)
    return expr.fill_null(default) if default is not None else expr


def _instrument_lookup_df(
    reference_store: ReferenceReaderPort,
    *,
    asset_class: str | None = None,
) -> pl.DataFrame:
    rows: list[InstrumentMasterRow] = reference_store.list_instruments(
        asset_class=asset_class
    )
    schema = {
        "ts_code": pl.String,
        "instrument_id": pl.Int64,
        "name": pl.String,
        "board": pl.String,
        "list_date": pl.Date,
        "delist_date": pl.Date,
        "etf_category": pl.String,
        "settlement_cycle": pl.Int64,
        "price_limit_rate": pl.Float64,
        "nav_lag_days": pl.Int64,
    }
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(
        {
            "ts_code": [r.ts_code for r in rows],
            "instrument_id": [r.instrument_id for r in rows],
            "name": [r.name for r in rows],
            "board": [r.board for r in rows],
            "list_date": [r.list_date for r in rows],
            "delist_date": [r.delist_date for r in rows],
            "etf_category": [r.etf_category for r in rows],
            "settlement_cycle": [r.settlement_cycle for r in rows],
            "price_limit_rate": [r.price_limit_rate for r in rows],
            "nav_lag_days": [r.nav_lag_days for r in rows],
        },
        schema=schema,
    )


def _is_b_share_ts_code(ts_code: str) -> bool:
    """Return True for Shanghai/Shenzhen B-shares outside the A-share master."""
    return (ts_code.startswith("900") and ts_code.endswith(".SH")) or (
        ts_code.startswith("200") and ts_code.endswith(".SZ")
    )


def _normalize_ts_codes_with_aliases(
    frame: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    inst_df: pl.DataFrame,
    dataset_key: str,
) -> tuple[pl.DataFrame, int]:
    """
    Resolve old ticker aliases (e.g. BSE 43/83/87 -> 920) before master join.

    Per ``local-209`` D1:
    - Codes already in ``instrument_master`` keep their direct identity
      (transfer and delist-then-relist instruments stay distinct).
    - Codes missing from ``instrument_master`` are rewritten using
      ``instrument_alias`` (populated from ``bse_mapping``).
    - Any remaining non-B-share unmapped codes are counted, logged, and
      recorded as an L3 DQ anomaly rather than silently dropped.
    """
    if frame.is_empty() or "ts_code" not in frame.columns:
        return frame, 0
    master_codes = set(inst_df.get_column("ts_code").to_list())
    alias_map = reference_store.list_alias_map(source="tushare")
    # Only apply alias mapping to codes not directly registered in master.
    effective_alias_map = {
        old: new
        for old, new in alias_map.items()
        if old not in master_codes and new in master_codes
    }
    normalized = frame.with_columns(
        pl.col("ts_code").cast(pl.String).str.strip_chars().str.to_uppercase()
    )
    if effective_alias_map:
        normalized = normalized.with_columns(
            pl.col("ts_code").replace(effective_alias_map).alias("ts_code")
        )
    unmapped_df = normalized.filter(~pl.col("ts_code").is_in(list(master_codes)))
    unmapped_rows = unmapped_df.height
    if unmapped_rows > 0:
        unmapped_codes = sorted(
            set(unmapped_df.get_column("ts_code").drop_nulls().to_list())
        )
        non_b_codes = [c for c in unmapped_codes if not _is_b_share_ts_code(c)]
        if non_b_codes:
            non_b_rows = unmapped_df.filter(pl.col("ts_code").is_in(non_b_codes)).height
            sample = ", ".join(non_b_codes[:10])
            _LOGGER.warning(
                "Unmapped %s ts_code rows dropped after alias normalization: "
                "%d rows across %d non-B-share codes (sample: %s)",
                dataset_key,
                non_b_rows,
                len(non_b_codes),
                sample,
            )
            if catalog_store is not None:
                catalog_store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="UNMAPPED_TS_CODE_DROPPED",
                        reason=(
                            f"{non_b_rows} row(s) across {len(non_b_codes)} unmapped "
                            f"code(s) not in instrument_master/instrument_alias "
                            f"(sample: {sample})"
                        ),
                        disposition="open",
                    )
                )
            return normalized, non_b_rows
    return normalized, 0


def resolve_equity_instrument_ids(
    frame: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    inst_df: pl.DataFrame,
    dataset_key: str,
) -> pl.DataFrame:
    """
    Canonical equity pre-ingestion pipeline: normalize aliases + bind ``instrument_id``.

    Per ``local-214`` D2.4:
    - Applies ``instrument_alias`` (including BSE ``43/83/87 -> 920``) without
      overriding codes already registered directly in ``instrument_master``.
    - Records ``UNMAPPED_TS_CODE_DROPPED`` L3 DQ anomaly for remaining unmapped
      non-B-share codes.
    - Inner-joins ``inst_df`` on ``ts_code`` to bind canonical ``instrument_id``.
    """
    if frame.is_empty() or inst_df.is_empty() or "ts_code" not in frame.columns:
        return frame.head(0)
    normalized, _ = _normalize_ts_codes_with_aliases(
        frame,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key=dataset_key,
    )
    return normalized.join(inst_df, on="ts_code", how="inner")


_EXCHANGE_COVERAGE_MIN_ACTIVE: Final[int] = 30
_EXCHANGE_COVERAGE_MIN_RATIO: Final[float] = 0.85
# ETF/LOF/legacy graded-fund (150xxx) historical sessions have no suspend_d feed
# and frequent zero-volume / reset-halt days (e.g. 2015 graded-fund resets), so
# use 0.50 to reject half-market outages without false-tripping on 2014-2015 history.
_ETF_EXCHANGE_COVERAGE_MIN_RATIO: Final[float] = 0.50
_CANONICAL_EXCHANGES: Final[tuple[str, ...]] = ("SSE", "SZSE", "BSE")


def _normalize_exchange_code(raw: str | None) -> str:
    code = (raw or "").strip().upper()
    if code in {"SH", "SSE"}:
        return "SSE"
    if code in {"SZ", "SZSE"}:
        return "SZSE"
    if code in {"BJ", "BSE"}:
        return "BSE"
    return code


def assert_exchange_coverage(
    frame: pl.DataFrame,
    *,
    dataset_key: str,
    reference_store: ReferenceReaderPort,
    asset_class: str,
    min_active: int = _EXCHANGE_COVERAGE_MIN_ACTIVE,
    min_coverage: float = _EXCHANGE_COVERAGE_MIN_RATIO,
    excluded_codes_by_date: Mapping[date, set[str]] | None = None,
) -> None:
    """
    Defense 2 (``local-214`` D2.2): per-exchange (SSE/SZSE/BSE) coverage gate.

    Rejects half-market syncs when an exchange has ``>= min_active`` active
    master securities on ``trade_date`` and returned coverage is ``< min_coverage``.
    Pending-IPO / undated rows (``list_date is None``) are excluded whenever
    dated master rows exist for an exchange so newly issued securities never
    inflate historical coverage denominators; optional ``excluded_codes_by_date``
    subtracts known suspended securities (e.g. ``daily_basic`` during 2015).
    """
    code_col = (
        "ticker"
        if "ticker" in frame.columns
        else ("ts_code" if "ts_code" in frame.columns else None)
    )
    if frame.is_empty() or "trade_date" not in frame.columns or code_col is None:
        return
    master_rows = reference_store.list_instruments(asset_class=asset_class)
    if not master_rows:
        return
    # Group master rows once by canonical exchange.
    by_exchange: dict[str, list[InstrumentMasterRow]] = {
        ex: [] for ex in _CANONICAL_EXCHANGES
    }
    for row in master_rows:
        ex = _normalize_exchange_code(row.exchange)
        if ex in by_exchange:
            by_exchange[ex].append(row)
    has_dated_rows: dict[str, bool] = {
        ex: any(r.list_date is not None for r in rows)
        for ex, rows in by_exchange.items()
    }

    trade_days = sorted(
        d
        for d in frame.get_column("trade_date").drop_nulls().unique().to_list()
        if isinstance(d, date)
    )
    for day in trade_days:
        day_frame = frame.filter(pl.col("trade_date") == day)
        returned_codes = {
            str(code).strip().upper()
            for code in day_frame.get_column(code_col).drop_nulls().to_list()
        }
        excluded = (
            excluded_codes_by_date.get(day, set())
            if excluded_codes_by_date is not None
            else set()
        )
        total_active = 0
        active_by_ex: dict[str, set[str]] = {}
        for ex, rows in by_exchange.items():
            require_list_date = has_dated_rows[ex]
            active = {
                r.ts_code.strip().upper()
                for r in rows
                if (
                    (r.list_date is not None and r.list_date <= day)
                    if require_list_date
                    else r.is_active
                )
                and (r.delist_date is None or r.delist_date > day)
            } - excluded
            active_by_ex[ex] = active
            total_active += len(active)

        for ex in _CANONICAL_EXCHANGES:
            active = active_by_ex[ex]
            if len(active) < min_active:
                continue
            hit = len(returned_codes & active)
            cov = hit / len(active)
            if cov < min_coverage:
                raise EmptySuspectError(
                    dataset_key=dataset_key,
                    target_date=day,
                    row_count=day_frame.height,
                    baseline_row_count=total_active,
                    reason=(
                        f"Half-market sync detected on {ex}: "
                        f"{cov:.1%} ({hit}/{len(active)})"
                    ),
                )


def _safe_query(
    client: TushareClient,
    api_name: str,
    fields: str,
    *,
    propagate_permission: bool = False,
    **params: str,
) -> pl.DataFrame:
    try:
        return client.query(api_name=api_name, fields=fields, **params)
    except (SourceAuthenticationError, SourceRateLimitError):
        raise
    except Exception as exc:
        if propagate_permission and is_permission_denied_error(exc):
            raise
        return pl.DataFrame()


_OFFSET_ECHO_LOCK: Final[threading.Lock] = threading.Lock()
_OFFSET_ECHO_CACHE: weakref.WeakKeyDictionary[TushareClient, dict[str, bool]] = (
    weakref.WeakKeyDictionary()
)


def _endpoint_echoes_offset(
    client: TushareClient,
    api_name: str,
    fields: str,
    *,
    start_date: date,
    end_date: date,
    extra: dict[str, str],
) -> bool:
    """Check cached ``offset=1, limit=1`` echo status once per (client, api)."""
    with _OFFSET_ECHO_LOCK:
        cached = _OFFSET_ECHO_CACHE.get(client, {}).get(api_name)
    if cached is not None:
        return cached
    try:
        echoed = client.probe_offset_echo(
            api_name,
            fields,
            first_row_hash=None,
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
            **extra,
        )
    except (OSError, RuntimeError, ValueError, TypeError, DataSourceError) as exc:
        _LOGGER.warning(
            "Tushare offset echo probe failed for %s (%s..%s): %s",
            api_name,
            start_date,
            end_date,
            exc,
        )
        return False
    with _OFFSET_ECHO_LOCK:
        _OFFSET_ECHO_CACHE.setdefault(client, {})[api_name] = echoed
    return echoed


def _query_range_with_bisection(
    client: TushareClient,
    api_name: str,
    fields: str,
    *,
    start_date: date,
    end_date: date,
    extra_params: dict[str, str] | None = None,
    propagate_permission: bool = True,
) -> pl.DataFrame:
    """
    Fetch a date-range Tushare endpoint without nesting bisection over auto-pagination.

    Per ``local-215`` D3.2: real ``TushareClient`` instances already perform full
    offset pagination with truncation probing (``pagination.py``). Wrapping them
    in outer ``fetch_with_bisection_guard`` caused 5-8x duplicate requests on
    ``index_weight`` / ``forecast_vip`` / ``repurchase``. Direct ``client.query``
    is therefore used for offset-paginated endpoints on ``TushareClient``, while
    no-offset endpoints (e.g. ``share_float``), endpoints flagged by the
    ``offset=1, limit=1`` echo probe, and non-paginating stubs still keep the
    outer bisection safety net.
    """
    _ = propagate_permission
    extra = extra_params or {}
    if isinstance(client, TushareClient) and supports_offset_pagination(api_name):
        with _OFFSET_ECHO_LOCK:
            known_echo = _OFFSET_ECHO_CACHE.get(client, {}).get(api_name, False)
        if not known_echo:
            try:
                return client.query(
                    api_name=api_name,
                    fields=fields,
                    start_date=start_date.strftime("%Y%m%d"),
                    end_date=end_date.strftime("%Y%m%d"),
                    **extra,
                )
            except PaginationCorruptionError:
                if start_date >= end_date or not _endpoint_echoes_offset(
                    client,
                    api_name,
                    fields,
                    start_date=start_date,
                    end_date=end_date,
                    extra=extra,
                ):
                    raise
                _LOGGER.warning(
                    "Tushare %s echoed row 0 on offset=1 probe; falling back to "
                    "date-range bisection for %s..%s",
                    api_name,
                    start_date,
                    end_date,
                )

    cap = DEFAULT_PROVIDER_PAGE_CAPS.get(
        api_name, DEFAULT_PROVIDER_PAGE_CAPS["default"]
    )

    def _fetch_window(win_start: date, win_end: date) -> pl.DataFrame:
        return client.query(
            api_name=api_name,
            fields=fields,
            start_date=win_start.strftime("%Y%m%d"),
            end_date=win_end.strftime("%Y%m%d"),
            **extra,
        )

    def _fetch_bisecting_on_echo(win_start: date, win_end: date) -> pl.DataFrame:
        try:
            return fetch_with_bisection_guard(
                _fetch_window,
                start_date=win_start,
                end_date=win_end,
                page_cap=cap,
            )
        except PaginationCorruptionError:
            if win_start >= win_end:
                raise
            mid = win_start + timedelta(days=(win_end - win_start).days // 2)
            left = _fetch_bisecting_on_echo(win_start, mid)
            right = _fetch_bisecting_on_echo(mid + timedelta(days=1), win_end)
            parts = [p for p in (left, right) if not p.is_empty()]
            return pl.concat(parts, how="diagonal_relaxed") if parts else left

    return _fetch_bisecting_on_echo(start_date, end_date)


def _query_each[T](
    client: TushareClient,
    items: Sequence[T],
    query_one: Callable[[TushareClient, T], pl.DataFrame],
) -> list[pl.DataFrame]:
    """``query_one`` once per item; the client spreads several items over lanes."""
    if len(items) <= 1 or not hasattr(client, "query_each"):
        return [query_one(client, item) for item in items]
    return client.query_each(items, query_one)


@dataclass(frozen=True, slots=True)
class _DailyCollectOptions:
    """Policy options for ``_collect_daily_parts``."""

    date_param: str = "trade_date"
    propagate_permission: bool = True
    fail_closed: bool = True
    auxiliary_permission_degradable: bool = False
    catalog_store: LakeCatalogStore | None = None
    dataset_key: str | None = None
    check_single_date: bool = True


def _collect_daily_parts(
    client: TushareClient,
    api_name: str,
    fields: str,
    trade_dates: Sequence[date],
    *,
    options: _DailyCollectOptions | None = None,
) -> pl.DataFrame:
    """
    Fetch one Tushare daily endpoint across ``trade_dates`` (fail-closed by default).

    Per ``local-214`` D2.1:
    - Defaults to ``fail_closed=True`` so network timeouts, HTTP 5xx, JSON errors,
      and pagination corruption propagate instead of silently dropping dates.
    - When ``auxiliary_permission_degradable=True``, explicit permission denials
      degrade to an empty frame with an L3 DQ anomaly while all other failures
      still propagate.
    - When ``check_single_date=True``, enforces ``assert_single_trade_date`` to
      block upstream proxies that ignore the date filter and echo foreign dates.
    """
    opts = options or _DailyCollectOptions()
    ds_label = opts.dataset_key or api_name

    def query_one(worker: TushareClient, day: date) -> pl.DataFrame:
        expected_compact = day.strftime("%Y%m%d")
        params = {opts.date_param: expected_compact}
        if opts.fail_closed:
            try:
                part = worker.query(api_name=api_name, fields=fields, **params)
            except Exception as exc:
                if opts.auxiliary_permission_degradable and is_permission_denied_error(
                    exc
                ):
                    _LOGGER.warning(
                        "Auxiliary endpoint %s permission denied on %s; "
                        "recording L3 degradation: %s",
                        api_name,
                        day.isoformat(),
                        exc,
                    )
                    if opts.catalog_store is not None:
                        opts.catalog_store.record_dq_anomaly(
                            DQAnomalyInput(
                                dataset_key=ds_label,
                                trade_date=day,
                                severity="L3_DEGRADE_WITH_BADGE",
                                rule_code="AUXILIARY_PERMISSION_DEGRADED",
                                reason=f"{api_name} permission denied: {exc}",
                                disposition="open",
                            )
                        )
                    return pl.DataFrame()
                raise
        else:
            part = _safe_query(
                worker,
                api_name,
                fields,
                propagate_permission=opts.propagate_permission,
                **params,
            )

        if opts.check_single_date and not part.is_empty():
            normalized = (
                part.with_columns(
                    pl.col(opts.date_param)
                    .cast(pl.String)
                    .str.replace_all("-", "")
                    .alias(opts.date_param)
                )
                if opts.date_param in part.columns
                else part
            )
            assert_single_trade_date(
                normalized,
                expected=expected_compact,
                dataset=ds_label,
                column=opts.date_param,
            )
        return part

    parts = [
        part
        for part in _query_each(client, list(trade_dates), query_one)
        if not part.is_empty()
    ]
    if not parts:
        return pl.DataFrame()
    return pl.concat(parts, how="diagonal_relaxed")


_CHINEXT_20PCT_START: Final[date] = date(2020, 8, 24)
_TUSHARE_INDEX_MEMBER_PAGE_CAP: Final[int] = 2000
_TUSHARE_INDEX_MEMBER_MAX_OFFSET: Final[int] = 50_000


_STOCK_ST_AVAILABLE_FROM: Final[date] = date(2016, 1, 1)
_COMPANION_MIN_COVERAGE: Final[float] = 0.99


def _price_limit_rule_expr(is_st_expr: pl.Expr) -> pl.Expr:
    is_bse = pl.col("ts_code").str.ends_with(".BJ")
    is_star = pl.col("ts_code").str.starts_with("688") | pl.col(
        "ts_code"
    ).str.starts_with("689")
    is_chinext = (
        pl.col("ts_code").str.starts_with("300")
        | pl.col("ts_code").str.starts_with("301")
        | pl.col("ts_code").str.starts_with("302")
    )
    is_chinext_20pct = is_chinext & (pl.col("trade_date") >= _CHINEXT_20PCT_START)
    is_main_st_10pct = is_st_expr & (pl.col("trade_date") >= MAIN_ST_10PCT_START)
    return (
        pl.when(is_bse)
        .then(pl.lit("bse_30pct"))
        .when(is_star)
        .then(pl.lit("star_20pct"))
        .when(is_chinext_20pct)
        .then(pl.lit("chinext_20pct"))
        .when(is_chinext & is_st_expr)
        .then(pl.lit("st_5pct"))
        .when(is_chinext)
        .then(pl.lit("chinext_10pct"))
        .when(is_main_st_10pct)
        .then(pl.lit("main_st_10pct"))
        .when(is_st_expr)
        .then(pl.lit("st_5pct"))
        .otherwise(pl.lit("main_10pct"))
    )


def _left_join_ts_date(
    base: pl.DataFrame,
    addon: pl.DataFrame,
    *,
    select_exprs: Sequence[pl.Expr],
    fallback_exprs: Sequence[pl.Expr],
) -> pl.DataFrame:
    if addon.is_empty():
        return base.with_columns(list(fallback_exprs))
    clean = (
        addon.select(list(select_exprs))
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    return base.join(clean, on=["ts_code", "trade_date"], how="left")


def _attach_pit_names(
    joined: pl.DataFrame,
    namechange_raw: pl.DataFrame,
) -> pl.DataFrame:
    """Resolve PIT stock names per ``(ts_code, trade_date)`` from ``namechange``."""
    fallback = joined.with_columns(
        pl.col("name").cast(pl.String).fill_null("").alias("_pit_name")
    )
    required = {"ts_code", "name", "start_date"}
    if namechange_raw.is_empty() or not required.issubset(namechange_raw.columns):
        return fallback

    end_expr = (
        _date_expr("end_date").alias("_nc_end")
        if "end_date" in namechange_raw.columns
        else pl.lit(None, dtype=pl.Date).alias("_nc_end")
    )
    nc = (
        namechange_raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            pl.col("name").cast(pl.String).alias("_nc_name"),
            _date_expr("start_date").alias("_nc_start"),
            end_expr,
        )
        .drop_nulls(subset=["ts_code", "_nc_start"])
        .sort(
            [
                pl.col("ts_code"),
                pl.col("_nc_start"),
                pl.col("_nc_end").is_null(),
            ]
        )
        .unique(subset=["ts_code", "_nc_start"], keep="first")
        .sort(["_nc_start", "ts_code"])
    )
    if nc.is_empty():
        return fallback

    codes_with_nc = (
        nc.select("ts_code").unique().with_columns(pl.lit(True).alias("_has_nc"))
    )
    asof = (
        joined.sort(["trade_date", "ts_code"])
        .join_asof(
            nc,
            left_on="trade_date",
            right_on="_nc_start",
            by="ts_code",
            strategy="backward",
        )
        .join(codes_with_nc, on="ts_code", how="left")
    )
    interval_active = pl.col("_nc_name").is_not_null() & (
        pl.col("_nc_end").is_null() | (pl.col("trade_date") <= pl.col("_nc_end"))
    )
    # When namechange is present for other stocks but absent for a stock, never
    # retroactively copy today's live ST/*ST status into historical bars.
    non_st_fallback = (
        pl.when(
            pl.col("name")
            .cast(pl.String)
            .fill_null("")
            .str.to_uppercase()
            .str.contains("ST")
        )
        .then(pl.lit(""))
        .otherwise(pl.col("name").cast(pl.String).fill_null(""))
    )
    pit_name = (
        pl.when(pl.col("_has_nc").fill_null(False))
        .then(pl.when(interval_active).then(pl.col("_nc_name")).otherwise(pl.lit("")))
        .otherwise(non_st_fallback)
        .alias("_pit_name")
    )
    return asof.with_columns(pit_name).drop(
        ["_nc_name", "_nc_start", "_nc_end", "_has_nc"]
    )


def _fetch_stock_st_keys(
    client: TushareClient,
    trade_dates: Sequence[date],
    *,
    catalog_store: LakeCatalogStore | None = None,
) -> tuple[pl.DataFrame, set[date]]:
    """Query Tushare ``stock_st`` per trade date instead of full ``namechange``."""
    empty = pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "_is_st_listed": pl.Boolean,
        }
    )
    raw = _collect_daily_parts(
        client,
        "stock_st",
        "ts_code,trade_date,name",
        trade_dates,
        options=_DailyCollectOptions(
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="eq_bars_daily",
        ),
    )
    if raw.is_empty() or not {"ts_code", "trade_date"}.issubset(raw.columns):
        return empty, set()
    cleaned = (
        raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"])
        .with_columns(pl.lit(True, dtype=pl.Boolean).alias("_is_st_listed"))
    )
    if cleaned.is_empty():
        return empty, set()
    covered_dates = {
        d
        for d in cleaned.get_column("trade_date").drop_nulls().unique().to_list()
        if isinstance(d, date)
    }
    return cleaned, covered_dates


def _fetch_bak_basic_st_keys(
    client: TushareClient,
    trade_dates: Sequence[date],
    *,
    catalog_store: LakeCatalogStore | None = None,
) -> tuple[pl.DataFrame, set[date]]:
    """Tier-2 ST fallback: query ``bak_basic(trade_date)`` and check snapshot name."""
    empty = pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "_is_st_listed": pl.Boolean,
        }
    )
    if not trade_dates:
        return empty, set()
    raw = _collect_daily_parts(
        client,
        "bak_basic",
        "ts_code,trade_date,name",
        trade_dates,
        options=_DailyCollectOptions(
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="eq_bars_daily",
        ),
    )
    if raw.is_empty() or not {"ts_code", "trade_date", "name"}.issubset(raw.columns):
        return empty, set()
    parsed = (
        raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("name")
            .cast(pl.String)
            .fill_null("")
            .str.to_uppercase()
            .str.contains("ST")
            .alias("_is_st_listed"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    if parsed.is_empty():
        return empty, set()
    covered = {
        d
        for d in parsed.get_column("trade_date").drop_nulls().unique().to_list()
        if isinstance(d, date)
    }
    return parsed.filter(pl.col("_is_st_listed")), covered


def _attach_namechange_st_half_open(
    uncovered: pl.DataFrame,
    namechange_raw: pl.DataFrame,
) -> pl.DataFrame:
    """Tier-3 ST fallback: half-open ``[start_date, end_date)`` PIT namechange."""
    required = {"ts_code", "name", "start_date"}
    if namechange_raw.is_empty() or not required.issubset(namechange_raw.columns):
        return uncovered.with_columns(
            pl.lit(False, dtype=pl.Boolean).alias("_is_st_flag")
        )
    end_expr = (
        _date_expr("end_date").alias("_nc_end")
        if "end_date" in namechange_raw.columns
        else pl.lit(None, dtype=pl.Date).alias("_nc_end")
    )
    nc = (
        namechange_raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            pl.col("name").cast(pl.String).alias("_nc_name"),
            _date_expr("start_date").alias("_nc_start"),
            end_expr,
        )
        .drop_nulls(subset=["ts_code", "_nc_start"])
        .sort([pl.col("ts_code"), pl.col("_nc_start"), pl.col("_nc_end").is_null()])
        .unique(subset=["ts_code", "_nc_start"], keep="first")
        .sort(["_nc_start", "ts_code"])
    )
    if nc.is_empty():
        return uncovered.with_columns(
            pl.lit(False, dtype=pl.Boolean).alias("_is_st_flag")
        )
    asof = uncovered.sort(["trade_date", "ts_code"]).join_asof(
        nc,
        left_on="trade_date",
        right_on="_nc_start",
        by="ts_code",
        strategy="backward",
    )
    # Half-open interval [start_date, end_date): end_date itself is excluded.
    in_interval = pl.col("_nc_name").is_not_null() & (
        pl.col("_nc_end").is_null() | (pl.col("trade_date") < pl.col("_nc_end"))
    )
    is_st = (
        pl.when(in_interval)
        .then(pl.col("_nc_name").cast(pl.String).str.to_uppercase().str.contains("ST"))
        .otherwise(pl.lit(False, dtype=pl.Boolean))
        .fill_null(False)
        .alias("_is_st_flag")
    )
    return asof.with_columns(is_st).drop(["_nc_name", "_nc_start", "_nc_end"])


def _apply_bak_basic_st_tier(
    *,
    uncovered_dates: list[date],
    st_keys: pl.DataFrame,
    covered_dates: set[date],
    client: TushareClient | None,
    catalog_store: LakeCatalogStore | None,
) -> tuple[pl.DataFrame, set[date]]:
    """Tier 2 ST fallback: fill 2016+ missing dates from ``bak_basic`` + L3 alert."""
    eff_st_keys = st_keys
    eff_covered = set(covered_dates)
    missing_2016_plus = [d for d in uncovered_dates if d >= _STOCK_ST_AVAILABLE_FROM]
    if not missing_2016_plus or client is None:
        return eff_st_keys, eff_covered
    bak_keys, bak_covered = _fetch_bak_basic_st_keys(
        client, missing_2016_plus, catalog_store=catalog_store
    )
    if not bak_covered:
        return eff_st_keys, eff_covered
    eff_covered |= bak_covered
    if not bak_keys.is_empty():
        eff_st_keys = (
            pl.concat([eff_st_keys, bak_keys], how="vertical").unique(
                subset=["ts_code", "trade_date"]
            )
            if not eff_st_keys.is_empty()
            else bak_keys
        )
    if catalog_store is not None:
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="eq_bars_daily",
                trade_date=max(bak_covered),
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="STOCK_ST_FALLBACK_ACTIVATED",
                reason=(
                    f"stock_st uncovered on {len(bak_covered)} date(s); "
                    f"fell back to bak_basic snapshot names"
                ),
            )
        )
    return eff_st_keys, eff_covered


def _attach_stock_st_flags(
    joined: pl.DataFrame,
    st_keys: pl.DataFrame,
    covered_dates: set[date],
    *,
    client: TushareClient | None = None,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """Attach PIT ``_is_st_flag`` via 3-tier fallback (stock_st/bak_basic/name)."""
    all_dates = {
        d
        for d in joined.get_column("trade_date").drop_nulls().unique().to_list()
        if isinstance(d, date)
    }
    uncovered_dates = sorted(all_dates - covered_dates)
    eff_st_keys, eff_covered = _apply_bak_basic_st_tier(
        uncovered_dates=uncovered_dates,
        st_keys=st_keys,
        covered_dates=covered_dates,
        client=client,
        catalog_store=catalog_store,
    )

    still_uncovered = sorted(all_dates - eff_covered)
    covered_part = joined.filter(pl.col("trade_date").is_in(list(eff_covered)))
    uncovered_part = joined.filter(pl.col("trade_date").is_in(still_uncovered))

    parts: list[pl.DataFrame] = []
    if not covered_part.is_empty():
        if eff_st_keys.is_empty():
            parts.append(
                covered_part.with_columns(
                    pl.lit(False, dtype=pl.Boolean).alias("_is_st_flag")
                )
            )
        else:
            parts.append(
                covered_part.join(eff_st_keys, on=["ts_code", "trade_date"], how="left")
                .with_columns(
                    pl.col("_is_st_listed").fill_null(False).alias("_is_st_flag")
                )
                .drop("_is_st_listed")
            )

    if not uncovered_part.is_empty():
        # Tier 3: pre-2016 or bak_basic-uncovered dates -> namechange half-open PIT
        nc_raw = (
            _safe_query(client, "namechange", "ts_code,name,start_date,end_date")
            if client is not None
            else pl.DataFrame()
        )
        if nc_raw.is_empty() and catalog_store is not None and still_uncovered:
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="eq_bars_daily",
                    trade_date=max(still_uncovered),
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="ST_SOURCE_UNCOVERED",
                    reason=(
                        f"All 3 ST tiers (stock_st/bak_basic/namechange) returned "
                        f"empty on {len(still_uncovered)} date(s); is_st defaulted "
                        f"to False"
                    ),
                )
            )
        parts.append(_attach_namechange_st_half_open(uncovered_part, nc_raw))

    if not parts:
        return joined.with_columns(pl.lit(False, dtype=pl.Boolean).alias("_is_st_flag"))
    if len(parts) == 1:
        return parts[0]
    return pl.concat(parts, how="vertical")


def _assert_equity_companion_coverage(normalized: pl.DataFrame) -> None:
    """Fail-closed per-day companion coverage gate (>= 99% on active trading rows)."""
    if normalized.is_empty():
        return
    susp = (
        pl.col("is_suspended").fill_null(False)
        if "is_suspended" in normalized.columns
        else pl.lit(False)
    )
    active = normalized.filter(
        (_opt_float(normalized, "volume").fill_null(0.0) > 0.0) & (~susp)
    )
    if active.is_empty():
        return
    for (t_date,), day_df in active.group_by(["trade_date"]):
        if not isinstance(t_date, date):
            continue
        total = day_df.height
        if total == 0:
            continue
        adj_non_null = (
            day_df.get_column("adj_factor").drop_nulls().len()
            if "adj_factor" in day_df.columns
            else 0
        )
        adj_cov = adj_non_null / total
        if adj_cov < _COMPANION_MIN_COVERAGE:
            msg = (
                f"eq_bars_daily companion coverage fail-closed on "
                f"{t_date.isoformat()}: "
                f"adj_factor coverage {adj_cov:.2%} ({adj_non_null}/{total}) < 99%"
            )
            raise CompanionCoverageError(msg)

        if t_date >= STK_LIMIT_AVAILABLE_FROM:
            restricted = (
                day_df.filter(pl.col("limit_rule").fill_null("") != "unrestricted")
                if "limit_rule" in day_df.columns
                else day_df
            )
            r_total = restricted.height
            if r_total == 0:
                continue
            covered = restricted.filter(
                pl.col("up_limit").is_not_null()
                & (pl.col("limit_source").fill_null("") == "exchange")
            ).height
            lim_cov = covered / r_total
            if lim_cov < _COMPANION_MIN_COVERAGE:
                msg = (
                    "eq_bars_daily companion coverage fail-closed on "
                    f"{t_date.isoformat()}: "
                    f"up_limit coverage {lim_cov:.2%} ({covered}/{r_total}) < 99%"
                )
                raise CompanionCoverageError(msg)


def _fetch_suspended_keys(
    client: TushareClient,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Query Tushare ``suspend_d`` for ``suspend_type='S'`` halts (with timing)."""
    empty = pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "_is_suspend_announced": pl.Boolean,
            "suspend_timing": pl.String,
        }
    )
    parts = [
        part
        for part in _query_each(
            client,
            list(trade_dates),
            lambda worker, day: _safe_query(
                worker,
                "suspend_d",
                "ts_code,trade_date,suspend_type,suspend_timing",
                trade_date=day.strftime("%Y%m%d"),
                suspend_type="S",
            ),
        )
        if not part.is_empty()
    ]
    combined = pl.concat(parts, how="diagonal_relaxed") if parts else empty
    if combined.is_empty():
        return empty
    if "ts_code" not in combined.columns or "trade_date" not in combined.columns:
        return empty
    if "suspend_type" in combined.columns:
        combined = combined.filter(
            pl.col("suspend_type").cast(pl.String).str.strip_chars().str.to_uppercase()
            == "S"
        )
    if combined.is_empty():
        return empty
    timing_expr = (
        pl.col("suspend_timing")
        .cast(pl.String)
        .str.strip_chars()
        .replace("", None)
        .alias("suspend_timing")
        if "suspend_timing" in combined.columns
        else pl.lit(None, dtype=pl.String).alias("suspend_timing")
    )
    return (
        combined.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("trade_date"),
            timing_expr,
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .group_by(["ts_code", "trade_date"], maintain_order=True)
        .agg(pl.col("suspend_timing").drop_nulls().first().alias("suspend_timing"))
        .with_columns(pl.lit(True, dtype=pl.Boolean).alias("_is_suspend_announced"))
    )


def _merge_suspended_equity_rows(
    bars_all: pl.DataFrame,
    suspended_keys: pl.DataFrame,
    inst_df: pl.DataFrame,
) -> pl.DataFrame:
    """Combine ``daily`` bars with intraday & full-day ``suspend_d`` halt records."""
    if suspended_keys.is_empty():
        return bars_all.with_columns(
            pl.lit(False, dtype=pl.Boolean).alias("_is_suspend_announced"),
            pl.lit(None, dtype=pl.String).alias("suspend_timing"),
        )
    missing_full_day = (
        suspended_keys.select("ts_code", "trade_date")
        .join(inst_df.select("ts_code"), on="ts_code", how="inner")
        .join(
            bars_all.select("ts_code", "trade_date"),
            on=["ts_code", "trade_date"],
            how="anti",
        )
    )
    merged_bars = bars_all
    if not missing_full_day.is_empty():
        full_day_rows = missing_full_day.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("open"),
            pl.lit(None, dtype=pl.Float64).alias("high"),
            pl.lit(None, dtype=pl.Float64).alias("low"),
            pl.lit(None, dtype=pl.Float64).alias("close"),
            pl.lit(None, dtype=pl.Float64).alias("pre_close"),
            pl.lit(0.0, dtype=pl.Float64).alias("vol"),
            pl.lit(0.0, dtype=pl.Float64).alias("amount"),
        )
        merged_bars = pl.concat([bars_all, full_day_rows], how="diagonal_relaxed")
    return merged_bars.join(
        suspended_keys,
        on=["ts_code", "trade_date"],
        how="left",
    ).with_columns(pl.col("_is_suspend_announced").fill_null(False))


def _record_price_limit_divergences(
    catalog_store: LakeCatalogStore | None,
    dataset_key: str,
    divergences: Sequence[PriceLimitDivergence],
) -> None:
    if not divergences or catalog_store is None:
        return
    by_day: dict[date, list[PriceLimitDivergence]] = {}
    for item in divergences:
        by_day.setdefault(item.trade_date, []).append(item)
    for t_date, items in sorted(by_day.items()):
        sample = ", ".join(
            f"{d.ts_code}({d.limit_rule}: ex={d.exchange_up_limit} "
            f"vs rule={d.rule_up_limit})"
            for d in items[:5]
        )
        _LOGGER.warning(
            "Price limit rule divergence on %s %s: %d rows (sample: %s)",
            dataset_key,
            t_date.isoformat(),
            len(items),
            sample,
        )
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key=dataset_key,
                instrument_id=items[0].instrument_id if len(items) == 1 else None,
                trade_date=t_date,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="PRICE_LIMIT_RULE_DIVERGENCE",
                reason=(
                    f"{len(items)} rows diverged >1 tick between exchange limit and "
                    f"deterministic rule (sample: {sample})"
                ),
            )
        )


def _load_dividend_ex_dates(
    lake_reader: LakePartitionReader | None,
    dataset_key: str,
) -> pl.DataFrame | None:
    if lake_reader is None:
        return None
    if "all" not in set(lake_reader.list_partitions(dataset_key)):
        return None
    part = lake_reader.read_partition(dataset_key, "all")
    if part.is_empty() or not {"instrument_id", "ex_date"}.issubset(part.columns):
        return None
    if "stage" in part.columns or "div_proc" in part.columns:
        part = filter_implemented_etf_dividends(part)
    if part.is_empty():
        return None
    return part.select("instrument_id", "ex_date").drop_nulls()


def build_equity_adj_refetcher(
    client: TushareClient,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> Callable[[str], pl.DataFrame]:
    """Return a single-instrument ``adj_factor`` refetcher for ``LakeDQGateService``."""

    def _refetch(ts_code: str) -> pl.DataFrame:
        if start_date is not None and end_date is not None:
            refetched = _safe_query(
                client,
                "adj_factor",
                "ts_code,trade_date,adj_factor",
                ts_code=ts_code,
                start_date=start_date.strftime("%Y%m%d"),
                end_date=end_date.strftime("%Y%m%d"),
            )
        else:
            refetched = _safe_query(
                client,
                "adj_factor",
                "ts_code,trade_date,adj_factor",
                ts_code=ts_code,
            )
        if refetched.is_empty():
            return refetched
        return refetched.select(
            _date_expr("trade_date").alias("trade_date"),
            pl.col("adj_factor").cast(pl.Float64, strict=False).alias("adj_factor"),
        )

    return _refetch


def build_etf_adj_refetcher(
    client: TushareClient,
) -> Callable[[str], pl.DataFrame]:
    """Build single-ETF ``fund_adj`` refetcher for L2 adj-jump quarantine recovery."""

    def _refetch(ts_code: str) -> pl.DataFrame:
        raw = client.query(
            api_name="fund_adj",
            fields="ts_code,trade_date,adj_factor",
            ts_code=ts_code,
        )
        if raw.is_empty() or not {"trade_date", "adj_factor"}.issubset(raw.columns):
            return pl.DataFrame(
                schema={"trade_date": pl.Date, "adj_factor": pl.Float64}
            )
        return (
            raw.select(
                _date_expr("trade_date").alias("trade_date"),
                _opt_float(raw, "adj_factor").alias("adj_factor"),
            )
            .drop_nulls(subset=["trade_date", "adj_factor"])
            .unique(subset=["trade_date"], keep="last")
            .sort("trade_date")
        )

    return _refetch


def fetch_equity_daily_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    dividend_ex_dates: pl.DataFrame | None = None,
    namechange: pl.DataFrame | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> pl.DataFrame:
    """Fetch A-share daily OHLCV + suspend_d + adj_factor + stk_limit with L2 gate."""
    if not trade_dates:
        return empty_lake_frame("eq_bars_daily")
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id", "name", "board", "list_date", "delist_date"
    )
    if inst_df.is_empty():
        return empty_lake_frame("eq_bars_daily")

    bars_raw = _collect_daily_parts(
        client,
        "daily",
        "ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
        trade_dates,
    )
    if bars_raw.is_empty():
        return empty_lake_frame("eq_bars_daily")

    bars_all = (
        bars_raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    suspended_keys = _fetch_suspended_keys(client, trade_dates)
    bars_all = _merge_suspended_equity_rows(bars_all, suspended_keys, inst_df)
    adj_raw = _collect_daily_parts(
        client, "adj_factor", "ts_code,trade_date,adj_factor", trade_dates
    )
    bars_all = _left_join_ts_date(
        bars_all,
        adj_raw,
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("adj_factor").cast(pl.Float64, strict=False),
        ),
        fallback_exprs=(pl.lit(None, dtype=pl.Float64).alias("adj_factor"),),
    )
    lim_raw = _collect_daily_parts(
        client, "stk_limit", "ts_code,trade_date,up_limit,down_limit", trade_dates
    )
    bars_all = _left_join_ts_date(
        bars_all,
        lim_raw,
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("up_limit").cast(pl.Float64, strict=False),
            pl.col("down_limit").cast(pl.Float64, strict=False),
        ),
        fallback_exprs=(
            pl.lit(None, dtype=pl.Float64).alias("up_limit"),
            pl.lit(None, dtype=pl.Float64).alias("down_limit"),
        ),
    )
    joined = resolve_equity_instrument_ids(
        bars_all,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key="eq_bars_daily",
    )
    # Exclude pre-listing NEEQ OTC quotes for BSE stocks (trade_date < list_date),
    # which lack exchange adj_factor and daily price limits prior to listing.
    if not joined.is_empty() and {"board", "list_date"}.issubset(joined.columns):
        pre_listing_bse = (
            (pl.col("board").cast(pl.String).str.to_lowercase() == "bse")
            & pl.col("list_date").is_not_null()
            & (pl.col("trade_date") < pl.col("list_date"))
        )
        joined = joined.filter(~pre_listing_bse)
    if joined.is_empty():
        return empty_lake_frame("eq_bars_daily")

    if namechange is not None:
        joined = _attach_pit_names(joined, namechange)
    else:
        st_dates = [d for d in trade_dates if d >= _STOCK_ST_AVAILABLE_FROM]
        st_keys, st_covered_dates = (
            _fetch_stock_st_keys(client, st_dates, catalog_store=catalog_store)
            if st_dates
            else (
                pl.DataFrame(
                    schema={
                        "ts_code": pl.String,
                        "trade_date": pl.Date,
                        "_is_st_listed": pl.Boolean,
                    }
                ),
                set(),
            )
        )
        joined = _attach_stock_st_flags(
            joined,
            st_keys,
            st_covered_dates,
            client=client,
            catalog_store=catalog_store,
        )
    eff_div_ex = (
        dividend_ex_dates
        if dividend_ex_dates is not None
        else _load_dividend_ex_dates(lake_reader, "corp_dividend_events")
    )
    open_dates = reference_store.list_trading_days(
        min(trade_dates) - timedelta(days=30),
        max(trade_dates) + timedelta(days=40),
    )
    normalized, limit_divergences = _normalize_equity_daily(
        joined,
        dividend_ex_dates=eff_div_ex,
        open_dates=open_dates or None,
    )
    _assert_equity_companion_coverage(normalized)
    assert_exchange_coverage(
        normalized,
        dataset_key="eq_bars_daily",
        reference_store=reference_store,
        asset_class="stock",
    )
    _record_price_limit_divergences(catalog_store, "eq_bars_daily", limit_divergences)
    return normalized


def _normalize_equity_daily(
    joined: pl.DataFrame,
    *,
    dividend_ex_dates: pl.DataFrame | None = None,
    open_dates: Sequence[date] | None = None,
) -> tuple[pl.DataFrame, list[PriceLimitDivergence]]:
    close_col = _opt_float(joined, "close")
    high_col = _opt_float(joined, "high")
    low_col = _opt_float(joined, "low")
    up_col = _opt_float(joined, "up_limit")
    down_col = _opt_float(joined, "down_limit")
    vol_shares = _opt_float(joined, "vol", 100.0)
    amt_yuan = _opt_float(joined, "amount", 1000.0)
    if "_is_st_flag" in joined.columns:
        is_st_expr = pl.col("_is_st_flag").cast(pl.Boolean).fill_null(False)
    else:
        name_col = "_pit_name" if "_pit_name" in joined.columns else "name"
        is_st_expr = (
            pl.col(name_col)
            .cast(pl.String)
            .fill_null("")
            .str.to_uppercase()
            .str.contains("ST")
        )
    susp_announced = (
        pl.col("_is_suspend_announced").fill_null(False)
        if "_is_suspend_announced" in joined.columns
        else pl.lit(False)
    )
    list_date_expr = (
        pl.col("list_date").cast(pl.Date)
        if "list_date" in joined.columns
        else pl.lit(None, dtype=pl.Date).alias("list_date")
    )
    delist_date_expr = (
        pl.col("delist_date").cast(pl.Date)
        if "delist_date" in joined.columns
        else pl.lit(None, dtype=pl.Date).alias("delist_date")
    )
    # Never fall back to current instrument_master.name for historical bars:
    # final delisted names (e.g. "退市海润") would leak backward and corrupt
    # earlier years' limit_rule; delist_date drives the 15d delisting window.
    stock_name_expr = (
        pl.col("_pit_name").cast(pl.String).alias("stock_name")
        if "_pit_name" in joined.columns
        else pl.lit(None, dtype=pl.String).alias("stock_name")
    )
    suspend_timing_expr = (
        pl.col("suspend_timing").cast(pl.String).alias("suspend_timing")
        if "suspend_timing" in joined.columns
        else pl.lit(None, dtype=pl.String).alias("suspend_timing")
    )
    staged = joined.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("board").cast(pl.String).alias("board"),
        list_date_expr,
        delist_date_expr,
        stock_name_expr,
        _opt_float(joined, "open").alias("open"),
        high_col.alias("high"),
        low_col.alias("low"),
        close_col.alias("close"),
        _opt_float(joined, "pre_close").alias("pre_close"),
        vol_shares.alias("volume"),
        amt_yuan.alias("amount"),
        _opt_float(joined, "adj_factor").alias("adj_factor"),
        up_col.alias("up_limit"),
        down_col.alias("down_limit"),
        ((vol_shares.fill_null(0.0) <= 0.0) | susp_announced).alias("is_suspended"),
        suspend_timing_expr,
        is_st_expr.alias("is_st"),
        pl.lit(ADJ_STATUS_OK, dtype=pl.String).alias("adj_status"),
        pl.lit("tushare", dtype=pl.String).alias("source"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")
    applied, divergences = apply_stock_price_limits(
        staged,
        dividend_ex_dates=dividend_ex_dates,
        open_dates=open_dates,
    )
    return (
        applied.select(
            "instrument_id",
            "trade_date",
            "ticker",
            "board",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "volume",
            "amount",
            "adj_factor",
            "up_limit",
            "down_limit",
            "limit_rule",
            "limit_source",
            "is_suspended",
            "suspend_timing",
            "is_st",
            "is_limit_up",
            "is_limit_down",
            "is_one_word_limit",
            "adj_status",
            "source",
        ),
        divergences,
    )


def _load_suspended_equity_codes(
    lake_reader: LakePartitionReader | None,
    trade_dates: Sequence[date],
) -> dict[date, set[str]]:
    """Load persisted suspended ``ticker`` sets by ``trade_date``."""
    if lake_reader is None or not trade_dates:
        return {}
    target_days = sorted(set(trade_dates))
    years = sorted({str(d.year) for d in target_days})
    available = set(lake_reader.list_partitions("eq_bars_daily"))
    out: dict[date, set[str]] = {}
    for yr in years:
        if yr not in available:
            continue
        part = lake_reader.read_partition("eq_bars_daily", yr)
        code_col = "ticker" if "ticker" in part.columns else "ts_code"
        if part.is_empty() or not {
            "trade_date",
            code_col,
            "is_suspended",
        }.issubset(part.columns):
            continue
        susp = part.filter(
            pl.col("is_suspended").fill_null(False)
            & pl.col("trade_date").is_in(target_days)
        ).select("trade_date", code_col)
        for day_val, code_val in susp.iter_rows():
            if isinstance(day_val, date) and code_val:
                out.setdefault(day_val, set()).add(str(code_val).strip().upper())
    return out


def fetch_equity_daily_basic_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    lake_reader: LakePartitionReader | None = None,
) -> pl.DataFrame:
    """Fetch A-share daily_basic valuation & turnover metrics (RMB yuan / decimal)."""
    if not trade_dates:
        return empty_lake_frame("eq_valuation_daily")
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("eq_valuation_daily")

    fields = (
        "ts_code,trade_date,pe,pe_ttm,pb,ps,ps_ttm,dv_ratio,dv_ttm,"
        "total_mv,circ_mv,total_share,float_share,free_share,turnover_rate_f,volume_ratio"
    )
    raw = _collect_daily_parts(client, "daily_basic", fields, trade_dates)
    if raw.is_empty():
        return empty_lake_frame("eq_valuation_daily")

    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_valuation_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_valuation_daily")
    out = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        _opt_float(merged, "pe").alias("pe"),
        _opt_float(merged, "pe_ttm").alias("pe_ttm"),
        _opt_float(merged, "pb").alias("pb"),
        _opt_float(merged, "ps").alias("ps"),
        _opt_float(merged, "ps_ttm").alias("ps_ttm"),
        _opt_float(merged, "dv_ratio", 0.01).alias("dividend_yield"),
        _opt_float(merged, "dv_ttm", 0.01).alias("dividend_yield_ttm"),
        _opt_float(merged, "total_mv", 10_000.0).alias("total_market_cap"),
        _opt_float(merged, "circ_mv", 10_000.0).alias("float_market_cap"),
        _opt_float(merged, "total_share", 10_000.0).alias("total_shares"),
        _opt_float(merged, "float_share", 10_000.0).alias("float_shares"),
        _opt_float(merged, "free_share", 10_000.0).alias("free_float_shares"),
        _opt_float(merged, "turnover_rate_f", 0.01).alias("free_float_turnover_rate"),
        _opt_float(merged, "volume_ratio").alias("volume_ratio"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")
    suspended_by_date = _load_suspended_equity_codes(lake_reader, trade_dates)
    assert_exchange_coverage(
        out,
        dataset_key="eq_valuation_daily",
        reference_store=reference_store,
        asset_class="stock",
        excluded_codes_by_date=suspended_by_date or None,
    )
    return out


def fetch_equity_moneyflow_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch A-share daily moneyflow (converted from 万元 to RMB yuan)."""
    if not trade_dates:
        return empty_lake_frame("eq_moneyflow_daily")
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("eq_moneyflow_daily")
    fields = (
        "ts_code,trade_date,buy_sm_amount,sell_sm_amount,buy_md_amount,"
        "sell_md_amount,buy_lg_amount,sell_lg_amount,buy_elg_amount,"
        "sell_elg_amount,net_mf_amount"
    )
    raw = _collect_daily_parts(
        client,
        "moneyflow",
        fields,
        trade_dates,
    )
    if raw.is_empty():
        return empty_lake_frame("eq_moneyflow_daily")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_moneyflow_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_moneyflow_daily")
    net_amt = _opt_float(merged, "net_mf_amount", 10_000.0)
    buy_elg = _opt_float(merged, "buy_elg_amount", 10_000.0)
    sell_elg = _opt_float(merged, "sell_elg_amount", 10_000.0)
    buy_lg = _opt_float(merged, "buy_lg_amount", 10_000.0)
    sell_lg = _opt_float(merged, "sell_lg_amount", 10_000.0)
    buy_md = _opt_float(merged, "buy_md_amount", 10_000.0)
    sell_md = _opt_float(merged, "sell_md_amount", 10_000.0)
    buy_sm = _opt_float(merged, "buy_sm_amount", 10_000.0)
    sell_sm = _opt_float(merged, "sell_sm_amount", 10_000.0)
    total_turnover = 0.5 * (
        buy_elg.fill_null(0.0)
        + sell_elg.fill_null(0.0)
        + buy_lg.fill_null(0.0)
        + sell_lg.fill_null(0.0)
        + buy_md.fill_null(0.0)
        + sell_md.fill_null(0.0)
        + buy_sm.fill_null(0.0)
        + sell_sm.fill_null(0.0)
    )
    net_rate = (
        pl.when(net_amt.is_not_null() & (total_turnover > 0.0))
        .then(net_amt / total_turnover)
        .otherwise(None)
        .cast(pl.Float64)
    )
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.lit("tushare_standard", dtype=pl.String).alias("source_caliber"),
        net_amt.alias("net_amount"),
        buy_elg.alias("buy_elg_amount"),
        sell_elg.alias("sell_elg_amount"),
        buy_lg.alias("buy_lg_amount"),
        sell_lg.alias("sell_lg_amount"),
        buy_md.alias("buy_md_amount"),
        sell_md.alias("sell_md_amount"),
        buy_sm.alias("buy_sm_amount"),
        sell_sm.alias("sell_sm_amount"),
        net_rate.alias("net_amount_rate"),
    ).unique(subset=["instrument_id", "trade_date", "source_caliber"], keep="last")


def _load_prior_etf_shares(
    lake_reader: LakePartitionReader | None,
    *,
    before_date: date,
) -> pl.DataFrame:
    """Load latest persisted ``(trade_date, fund_shares)`` prior to ``before_date``."""
    empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "_prior_share_date": pl.Date,
            "_prior_share": pl.Float64,
        }
    )
    if lake_reader is None:
        return empty
    parts: list[pl.DataFrame] = []
    available = set(lake_reader.list_partitions("etf_bars_nav_daily"))
    for yr in (before_date.year - 1, before_date.year):
        key = str(yr)
        if key not in available:
            continue
        part = lake_reader.read_partition("etf_bars_nav_daily", key)
        if not part.is_empty() and {
            "instrument_id",
            "trade_date",
            "fund_shares",
        }.issubset(part.columns):
            filtered = part.filter(
                (pl.col("trade_date") < before_date)
                & pl.col("fund_shares").is_not_null()
            ).select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("trade_date").cast(pl.Date).alias("_prior_share_date"),
                pl.col("fund_shares")
                .cast(pl.Float64, strict=False)
                .alias("_prior_share"),
            )
            if not filtered.is_empty():
                parts.append(filtered)
    if not parts:
        return empty
    return (
        pl.concat(parts, how="diagonal_relaxed")
        .sort(["instrument_id", "_prior_share_date"])
        .group_by("instrument_id")
        .agg(
            pl.col("_prior_share_date").last().alias("_prior_share_date"),
            pl.col("_prior_share").last().alias("_prior_share"),
        )
    )


_ETF_FALLBACK_CODES_PER_CALL: Final[int] = 100
_FUND_NAV_FIELDS: Final[str] = (
    "ts_code,nav_date,ann_date,unit_nav,accum_nav,update_flag"
)
_FUND_SHARE_FIELDS: Final[str] = "ts_code,trade_date,fd_share"
_ETF_KEYS: Final[list[str]] = ["ts_code", "trade_date"]
ETF_DAILY_COALESCE_COLUMNS: Final[tuple[str, ...]] = (
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
    "up_limit",
    "down_limit",
    "limit_rule",
    "limit_source",
    "adj_factor",
    "unit_nav",
    "accum_nav",
    "nav_as_of_date",
    "nav_available_date",
    "fund_shares",
    "share_as_of_date",
)


def _empty_nav_rows() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "nav_as_of_date": pl.Date,
            "nav_ann_date": pl.Date,
            "unit_nav": pl.Float64,
            "accum_nav": pl.Float64,
        }
    )


def _empty_share_rows() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "fund_shares": pl.Float64,
            "share_as_of_date": pl.Date,
        }
    )


def _shape_fund_nav_rows(raw: pl.DataFrame) -> pl.DataFrame:
    """Shape ``fund_nav``-like rows; retain ``ann_date`` and ``accum_nav``."""
    if raw.is_empty():
        return _empty_nav_rows()
    ann_expr = (
        _date_expr("ann_date").alias("nav_ann_date")
        if "ann_date" in raw.columns
        else pl.lit(None, dtype=pl.Date).alias("nav_ann_date")
    )
    accum_expr = (
        pl.col("accum_nav").cast(pl.Float64, strict=False).alias("accum_nav")
        if "accum_nav" in raw.columns
        else pl.lit(None, dtype=pl.Float64).alias("accum_nav")
    )
    update_expr = (
        pl.col("update_flag").cast(pl.String).fill_null("").alias("_update_flag")
        if "update_flag" in raw.columns
        else pl.lit("", dtype=pl.String).alias("_update_flag")
    )
    return (
        raw.select(
            pl.col("ts_code").cast(pl.String),
            _date_expr("nav_date").alias("trade_date"),
            ann_expr,
            pl.col("unit_nav").cast(pl.Float64, strict=False),
            accum_expr,
            update_expr,
        )
        .drop_nulls(subset=[*_ETF_KEYS, "unit_nav"])
        .sort(
            ["ts_code", "trade_date", "nav_ann_date", "_update_flag"],
            nulls_last=False,
        )
        .unique(subset=_ETF_KEYS, keep="last", maintain_order=True)
        .select(
            "ts_code",
            "trade_date",
            pl.col("trade_date").alias("nav_as_of_date"),
            "nav_ann_date",
            "unit_nav",
            "accum_nav",
        )
    )


def _shape_fund_share_rows(raw: pl.DataFrame) -> pl.DataFrame:
    """Shape ``fund_share``-like rows; shares arrive in 万份, the lake holds 份."""
    if raw.is_empty():
        return _empty_share_rows()
    return (
        raw.select(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("_day"),
            (pl.col("fd_share").cast(pl.Float64, strict=False) * 10_000.0).alias(
                "fund_shares"
            ),
        )
        .drop_nulls(subset=["ts_code", "_day", "fund_shares"])
        .unique(subset=["ts_code", "_day"], keep="last", maintain_order=True)
        .select(
            "ts_code",
            pl.col("_day").alias("trade_date"),
            "fund_shares",
            pl.col("_day").alias("share_as_of_date"),
        )
    )


def _shape_etf_zone_rows(zone: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Split ``etf_share_size`` rows into the fund NAV and share shapes.

    The zone table is keyed by trading day and its ``nav`` is that day's fund NAV
    (2026-06-12: equal to ``fund_nav.unit_nav`` for all 1,518 shared instruments),
    so the trading day is the NAV's as-of date. Rows without a value are dropped:
    the fund fallback only fills the pairs the zone left without one.
    """
    if zone.is_empty():
        return _empty_nav_rows(), _empty_share_rows()
    dated = (
        zone.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("_day"),
        )
        .drop_nulls(subset=["ts_code", "_day"])
        .unique(subset=["ts_code", "_day"], keep="last", maintain_order=True)
    )
    nav_rows = _shape_fund_nav_rows(
        dated.filter(pl.col("nav").is_not_null()).select(
            "ts_code",
            pl.col("_day").alias("nav_date"),
            pl.col("nav").alias("unit_nav"),
        )
    )
    share_rows = _shape_fund_share_rows(
        dated.filter(pl.col("total_share").is_not_null()).select(
            "ts_code",
            pl.col("_day").alias("trade_date"),
            pl.col("total_share").alias("fd_share"),
        )
    )
    return nav_rows, share_rows


def _published_days(zone: pl.DataFrame) -> list[date]:
    if zone.is_empty():
        return []
    return sorted(
        set(zone.select(_date_expr("trade_date"))["trade_date"].drop_nulls().to_list())
    )


def _etf_zone_gap_codes(
    bars: pl.DataFrame,
    zone_nav: pl.DataFrame,
    zone_share: pl.DataFrame,
    published: Sequence[date],
) -> list[str]:
    """Codes with a bar on a zone-published day but no zone NAV or no zone share."""
    pairs = bars.select(_ETF_KEYS).filter(pl.col("trade_date").is_in(list(published)))
    lacking = pl.concat(
        [
            pairs.join(zone_nav, on=_ETF_KEYS, how="anti"),
            pairs.join(zone_share, on=_ETF_KEYS, how="anti"),
        ]
    )
    return lacking["ts_code"].unique().sort().to_list()


def _fetch_fund_rows_by_code(
    client: TushareClient,
    api_name: str,
    fields: str,
    codes: Sequence[str],
    *,
    start: date,
    end: date,
) -> pl.DataFrame:
    parts = [
        _query_range_with_bisection(
            client,
            api_name,
            fields,
            start_date=start,
            end_date=end,
            extra_params={
                "ts_code": ",".join(codes[index : index + _ETF_FALLBACK_CODES_PER_CALL])
            },
        )
        for index in range(0, len(codes), _ETF_FALLBACK_CODES_PER_CALL)
    ]
    return pl.concat(parts, how="diagonal_relaxed")


def _collect_etf_nav_and_shares(
    client: TushareClient,
    *,
    bars: pl.DataFrame,
    trade_dates: Sequence[date],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    NAV and shares from the ETF zone; the generic fund interfaces fill the gaps.

    Exchanges publish a session's ``etf_share_size`` rows the next morning, so a
    session with no rows yet (the evening wave fetching today) keeps the by-date
    ``fund_nav``/``fund_share`` path. On published sessions, instruments the zone
    left without a NAV (cross-border ETFs) or without shares (REITs, LOF feeders)
    are filled per code over the batch's date range. The fallback only fills the
    pairs the zone left without a value, so the zone wins wherever it has one and
    the frames carry no duplicates.
    """
    zone = _collect_daily_parts(
        client,
        "etf_share_size",
        "trade_date,ts_code,total_share,nav",
        trade_dates,
        options=_DailyCollectOptions(fail_closed=False),
    )
    zone_nav, zone_share = _shape_etf_zone_rows(zone)
    published = _published_days(zone)
    pending = [day for day in trade_dates if day not in published]

    nav_parts = [zone_nav]
    share_parts = [zone_share]
    gap_codes = _etf_zone_gap_codes(bars, zone_nav, zone_share, published)
    if gap_codes:
        start = min(trade_dates)
        end = max(trade_dates)
        on_published = pl.col("trade_date").is_in(published)
        nav_parts.append(
            _shape_fund_nav_rows(
                _fetch_fund_rows_by_code(
                    client,
                    "fund_nav",
                    _FUND_NAV_FIELDS,
                    gap_codes,
                    start=start,
                    end=end,
                )
            )
            .filter(on_published)
            .join(zone_nav, on=_ETF_KEYS, how="anti")
        )
        share_parts.append(
            _shape_fund_share_rows(
                _fetch_fund_rows_by_code(
                    client,
                    "fund_share",
                    _FUND_SHARE_FIELDS,
                    gap_codes,
                    start=start,
                    end=end,
                )
            )
            .filter(on_published)
            .join(zone_share, on=_ETF_KEYS, how="anti")
        )
    if pending:
        on_pending = pl.col("trade_date").is_in(pending)
        nav_parts.append(
            _shape_fund_nav_rows(
                _collect_daily_parts(
                    client,
                    "fund_nav",
                    _FUND_NAV_FIELDS,
                    pending,
                    options=_DailyCollectOptions(
                        date_param="nav_date",
                        fail_closed=False,
                        check_single_date=False,
                    ),
                )
            )
            .filter(on_pending)
            .join(zone_nav, on=_ETF_KEYS, how="anti")
        )
        share_parts.append(
            _shape_fund_share_rows(
                _collect_daily_parts(
                    client,
                    "fund_share",
                    _FUND_SHARE_FIELDS,
                    pending,
                    options=_DailyCollectOptions(
                        fail_closed=False,
                        check_single_date=False,
                    ),
                )
            )
            .filter(on_pending)
            .join(zone_share, on=_ETF_KEYS, how="anti")
        )
    nav_all = pl.concat(nav_parts).unique(
        subset=_ETF_KEYS, keep="first", maintain_order=True
    )
    share_all = pl.concat(share_parts).unique(
        subset=_ETF_KEYS, keep="first", maintain_order=True
    )
    return nav_all, share_all


_WEEKDAY_SATURDAY: Final[int] = 5


def _offset_trading_days_or_weekdays(
    reference_store: ReferenceReaderPort | None,
    base_day: date,
    lag_days: int,
) -> date:
    """Shift ``base_day`` by ``lag_days`` trading days (weekday fallback)."""
    if lag_days <= 0:
        return base_day
    if reference_store is not None:
        try:
            return reference_store.offset_trading_days(base_day, lag_days)
        except LookupError:
            pass
    cur = base_day
    remaining = lag_days
    while remaining > 0:
        cur += timedelta(days=1)
        if cur.weekday() < _WEEKDAY_SATURDAY:
            remaining -= 1
    return cur


def _next_trading_day_or_weekday(
    reference_store: ReferenceReaderPort | None,
    base_day: date,
) -> date:
    """First trading day strictly after ``base_day`` (weekday fallback if unseeded)."""
    if reference_store is not None:
        try:
            return reference_store.next_trading_day(base_day)
        except LookupError:
            pass
    cur = base_day + timedelta(days=1)
    while cur.weekday() >= _WEEKDAY_SATURDAY:
        cur += timedelta(days=1)
    return cur


def _load_existing_etf_overlap(
    lake_reader: LakePartitionReader | None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Load persisted ``etf_bars_nav_daily`` rows overlapping ``trade_dates``."""
    if lake_reader is None or not trade_dates:
        return pl.DataFrame()
    target_days = sorted(set(trade_dates))
    years = sorted({str(d.year) for d in target_days})
    available = set(lake_reader.list_partitions("etf_bars_nav_daily"))
    parts: list[pl.DataFrame] = []
    for yr in years:
        if yr not in available:
            continue
        part = lake_reader.read_partition("etf_bars_nav_daily", yr)
        if part.is_empty() or "trade_date" not in part.columns:
            continue
        matched = part.filter(pl.col("trade_date").is_in(target_days))
        if not matched.is_empty():
            parts.append(matched)
    if not parts:
        return pl.DataFrame()
    return parts[0] if len(parts) == 1 else pl.concat(parts, how="diagonal_relaxed")


def _coalesce_etf_with_existing(
    new_frame: pl.DataFrame,
    old_frame: pl.DataFrame,
    *,
    inst_df: pl.DataFrame,
) -> pl.DataFrame:
    """Outer-join ``new_frame`` and ``old_frame`` on PK and coalesce non-null cols."""
    if old_frame.is_empty():
        return new_frame
    pk = ["instrument_id", "trade_date"]
    old_clean = old_frame.unique(subset=pk, keep="last")
    joined = new_frame.join(old_clean, on=pk, how="full", coalesce=True, suffix="__old")
    meta_cols = (
        "ticker",
        "etf_category",
        "settlement_cycle",
        "price_limit_rate",
        "adj_status",
        "source",
    )
    coalesce_all = (
        set(ETF_DAILY_COALESCE_COLUMNS)
        | set(meta_cols)
        | {
            "is_limit_up",
            "is_limit_down",
        }
    )
    exprs: list[pl.Expr] = []
    for col in new_frame.columns:
        old_col = f"{col}__old"
        if col in coalesce_all and old_col in joined.columns:
            exprs.append(pl.coalesce([pl.col(col), pl.col(old_col)]).alias(col))
        else:
            exprs.append(pl.col(col))
    merged = joined.select(exprs)
    # Restore _nav_lag_days for any old-only rows from inst_df (default 0).
    if "_nav_lag_days" in merged.columns and "nav_lag_days" in inst_df.columns:
        lag_lookup = inst_df.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("nav_lag_days").cast(pl.Int64).fill_null(0).alias("_inst_lag"),
        ).unique(subset=["instrument_id"], keep="last")
        merged = (
            merged.join(lag_lookup, on="instrument_id", how="left")
            .with_columns(
                pl.coalesce([pl.col("_nav_lag_days"), pl.col("_inst_lag")])
                .fill_null(0)
                .alias("_nav_lag_days")
            )
            .drop("_inst_lag")
        )
    # Recompute limit-hit flags when close and coalesced limits are present.
    eps = 1e-4
    return merged.with_columns(
        pl.when(
            pl.col("close").is_not_null()
            & pl.col("up_limit").is_not_null()
            & (pl.col("up_limit") > 0.0)
        )
        .then(pl.col("close") >= pl.col("up_limit") - eps)
        .otherwise(pl.col("is_limit_up").fill_null(False))
        .alias("is_limit_up"),
        pl.when(
            pl.col("close").is_not_null()
            & pl.col("down_limit").is_not_null()
            & (pl.col("down_limit") > 0.0)
        )
        .then(pl.col("close") <= pl.col("down_limit") + eps)
        .otherwise(pl.col("is_limit_down").fill_null(False))
        .alias("is_limit_down"),
    )


def fetch_etf_daily_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    lake_reader: LakePartitionReader | None = None,
    coalesce_existing: bool = True,
) -> pl.DataFrame:
    """Fetch ETF daily bars, adj (fail-closed), NAV, and shares with coalesce merge."""
    if not trade_dates:
        return empty_lake_frame("etf_bars_nav_daily")
    inst_df = _instrument_lookup_df(reference_store, asset_class="etf").select(
        "ts_code",
        "instrument_id",
        "etf_category",
        "settlement_cycle",
        "price_limit_rate",
        "nav_lag_days",
    )
    if inst_df.is_empty():
        return empty_lake_frame("etf_bars_nav_daily")

    bars_raw = _collect_daily_parts(
        client,
        "fund_daily",
        "ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
        trade_dates,
    )
    if bars_raw.is_empty():
        return empty_lake_frame("etf_bars_nav_daily")

    bars_all = (
        bars_raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    bars_all = _left_join_ts_date(
        bars_all,
        _collect_daily_parts(
            client,
            "fund_adj",
            "ts_code,trade_date,adj_factor",
            trade_dates,
        ),
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("adj_factor").cast(pl.Float64, strict=False).alias("adj_factor"),
        ),
        fallback_exprs=(pl.lit(None, dtype=pl.Float64).alias("adj_factor"),),
    )
    etf_limit_dates = [d for d in trade_dates if d >= ETF_LIMIT_AVAILABLE_FROM]
    etf_lim_raw = (
        _collect_daily_parts(
            client,
            "etf_limit",
            "ts_code,trade_date,up_limit,down_limit",
            etf_limit_dates,
        )
        if etf_limit_dates
        else pl.DataFrame()
    )
    bars_all = _left_join_ts_date(
        bars_all,
        etf_lim_raw,
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("up_limit").cast(pl.Float64, strict=False),
            pl.col("down_limit").cast(pl.Float64, strict=False),
        ),
        fallback_exprs=(
            pl.lit(None, dtype=pl.Float64).alias("up_limit"),
            pl.lit(None, dtype=pl.Float64).alias("down_limit"),
        ),
    )
    nav_rows, share_rows = _collect_etf_nav_and_shares(
        client,
        bars=bars_all.join(inst_df.select("ts_code"), on="ts_code", how="semi"),
        trade_dates=trade_dates,
    )
    bars_all = bars_all.join(nav_rows, on=_ETF_KEYS, how="left").join(
        share_rows, on=_ETF_KEYS, how="left"
    )

    joined = bars_all.join(inst_df, on="ts_code", how="inner")
    if joined.is_empty():
        return empty_lake_frame("etf_bars_nav_daily")

    old_overlap = (
        _load_existing_etf_overlap(lake_reader, trade_dates)
        if coalesce_existing
        else pl.DataFrame()
    )
    normalized, etf_divergences = _normalize_etf_daily(
        joined,
        lake_reader=lake_reader,
        min_trade_date=min(trade_dates),
        reference_store=reference_store,
        existing_overlap=old_overlap if not old_overlap.is_empty() else None,
        inst_df=inst_df,
    )
    assert_exchange_coverage(
        normalized,
        dataset_key="etf_bars_nav_daily",
        reference_store=reference_store,
        asset_class="etf",
        min_coverage=_ETF_EXCHANGE_COVERAGE_MIN_RATIO,
    )
    _record_price_limit_divergences(
        catalog_store, "etf_bars_nav_daily", etf_divergences
    )
    return normalized


def _load_prior_qdii_navs(
    lake_reader: LakePartitionReader | None,
    *,
    before_date: date,
) -> pl.DataFrame:
    """Load persisted QDII NAVs whose nav_available_date <= recent window."""
    empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "_known_nav_date": pl.Date,
            "_known_unit_nav": pl.Float64,
        }
    )
    if lake_reader is None:
        return empty
    parts: list[pl.DataFrame] = []
    available = set(lake_reader.list_partitions("etf_bars_nav_daily"))
    for yr in (before_date.year - 1, before_date.year):
        key = str(yr)
        if key not in available:
            continue
        part = lake_reader.read_partition("etf_bars_nav_daily", key)
        if not part.is_empty() and {
            "instrument_id",
            "trade_date",
            "nav_available_date",
            "unit_nav",
        }.issubset(part.columns):
            filtered = part.filter(
                (pl.col("trade_date") < before_date)
                & pl.col("nav_available_date").is_not_null()
                & pl.col("unit_nav").is_not_null()
                & (pl.col("unit_nav") > 0.0)
            ).select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("nav_available_date").cast(pl.Date).alias("_known_nav_date"),
                pl.col("unit_nav").cast(pl.Float64).alias("_known_unit_nav"),
            )
            if not filtered.is_empty():
                parts.append(filtered)
    if not parts:
        return empty
    return pl.concat(parts, how="vertical")


def _attach_etf_nav_available_date(
    frame: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None,
) -> pl.DataFrame:
    """Compute ``nav_available_date = max(ann_date, offset_trading_days(as_of))``."""
    lag_col = pl.col("nav_lag_days").cast(pl.Int64).fill_null(0)
    working = frame.with_columns(
        lag_col.alias("_nav_lag_days"),
        pl.col("nav_as_of_date").cast(pl.Date),
        (
            pl.col("nav_ann_date").cast(pl.Date)
            if "nav_ann_date" in frame.columns
            else pl.lit(None, dtype=pl.Date).alias("nav_ann_date")
        ),
    )
    pairs = (
        working.filter(pl.col("nav_as_of_date").is_not_null())
        .select("nav_as_of_date", "_nav_lag_days")
        .unique()
    )
    if pairs.is_empty():
        return working.with_columns(
            pl.lit(None, dtype=pl.Date).alias("nav_available_date")
        )
    lagged_rows = [
        {
            "nav_as_of_date": row["nav_as_of_date"],
            "_nav_lag_days": int(row["_nav_lag_days"]),
            "_lagged_nav_avail": _offset_trading_days_or_weekdays(
                reference_store,
                row["nav_as_of_date"],
                int(row["_nav_lag_days"]),
            ),
        }
        for row in pairs.to_dicts()
        if isinstance(row["nav_as_of_date"], date)
    ]
    if not lagged_rows:
        return working.with_columns(
            pl.lit(None, dtype=pl.Date).alias("nav_available_date")
        )
    lookup = pl.DataFrame(
        lagged_rows,
        schema={
            "nav_as_of_date": pl.Date,
            "_nav_lag_days": pl.Int64,
            "_lagged_nav_avail": pl.Date,
        },
    )
    return (
        working.join(lookup, on=["nav_as_of_date", "_nav_lag_days"], how="left")
        .with_columns(
            pl.when(pl.col("nav_as_of_date").is_not_null())
            .then(
                pl.max_horizontal([pl.col("nav_ann_date"), pl.col("_lagged_nav_avail")])
            )
            .otherwise(None)
            .cast(pl.Date)
            .alias("nav_available_date")
        )
        .drop("_lagged_nav_avail")
    )


def _compute_etf_nav_premium_expr() -> pl.Expr:
    close_col = pl.col("close")
    nav_col = pl.col("unit_nav")
    cat_col = pl.col("etf_category").cast(pl.String).fill_null("broad_index")
    is_mm_quote = (cat_col == "money_market") | (
        close_col.is_between(50.0, 150.0) & nav_col.is_between(0.5, 2.0)
    )
    mm_tol = 0.05
    scaled_nav = nav_col * 100.0
    mm_prem = (
        pl.when(((scaled_nav - close_col).abs() / scaled_nav) < mm_tol)
        .then(close_col / scaled_nav - 1.0)
        .when(((nav_col - close_col).abs() / nav_col) < mm_tol)
        .then(close_col / nav_col - 1.0)
        .otherwise(None)
    )
    prem_expr = (
        pl.when(nav_col.is_not_null() & (nav_col > 0.0) & close_col.is_not_null())
        .then(
            pl.when(is_mm_quote)
            .then(mm_prem)
            .otherwise((close_col - nav_col) / nav_col)
        )
        .otherwise(None)
    )
    return (
        pl.when(pl.col("_nav_lag_days") == 0)
        .then(prem_expr)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("nav_premium_rate")
    )


def _attach_expected_prev_open_date(
    base: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None,
) -> tuple[pl.DataFrame, bool]:
    """Attach ``_expected_prev_open`` from ``trading_calendar`` when seeded."""
    if reference_store is None or base.is_empty():
        return base.with_columns(
            pl.lit(None, dtype=pl.Date).alias("_expected_prev_open")
        ), False
    unique_days = base.get_column("trade_date").drop_nulls().unique().to_list()
    mapping: list[dict[str, object]] = []
    any_seeded = False
    for day in unique_days:
        if not isinstance(day, date):
            continue
        try:
            prev_open = reference_store.prev_trading_day(day)
            any_seeded = True
        except LookupError:
            prev_open = None
        mapping.append({"trade_date": day, "_expected_prev_open": prev_open})
    if not any_seeded or not mapping:
        return base.with_columns(
            pl.lit(None, dtype=pl.Date).alias("_expected_prev_open")
        ), False
    lookup = pl.DataFrame(
        mapping,
        schema={"trade_date": pl.Date, "_expected_prev_open": pl.Date},
    )
    return base.join(lookup, on="trade_date", how="left"), True


def _normalize_etf_daily(
    joined: pl.DataFrame,
    *,
    lake_reader: LakePartitionReader | None = None,
    min_trade_date: date | None = None,
    reference_store: ReferenceReaderPort | None = None,
    existing_overlap: pl.DataFrame | None = None,
    inst_df: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, list[PriceLimitDivergence]]:
    with_avail = _attach_etf_nav_available_date(joined, reference_store=reference_store)
    staged = (
        with_avail.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("ts_code").cast(pl.String).alias("ticker"),
            pl.col("etf_category").cast(pl.String).fill_null("broad_index"),
            _opt_float(with_avail, "open").alias("open"),
            _opt_float(with_avail, "high").alias("high"),
            _opt_float(with_avail, "low").alias("low"),
            _opt_float(with_avail, "close").alias("close"),
            _opt_float(with_avail, "pre_close").alias("pre_close"),
            _opt_float(with_avail, "vol", 100.0).alias("volume"),
            _opt_float(with_avail, "amount", 1000.0).alias("amount"),
            _opt_float(with_avail, "adj_factor").alias("adj_factor"),
            pl.lit(ADJ_STATUS_OK, dtype=pl.String).alias("adj_status"),
            _opt_float(with_avail, "unit_nav").alias("unit_nav"),
            _opt_float(with_avail, "accum_nav").alias("accum_nav"),
            pl.col("nav_as_of_date").cast(pl.Date),
            pl.col("nav_available_date").cast(pl.Date),
            pl.col("_nav_lag_days").cast(pl.Int64).fill_null(0),
            _opt_float(with_avail, "fund_shares").alias("fund_shares"),
            pl.col("share_as_of_date").cast(pl.Date),
            pl.col("settlement_cycle").cast(pl.Int64).fill_null(1),
            pl.col("price_limit_rate")
            .cast(pl.Float64)
            .fill_null(0.10)
            .alias("price_limit_rate"),
            _opt_float(with_avail, "up_limit").alias("up_limit"),
            _opt_float(with_avail, "down_limit").alias("down_limit"),
            pl.lit("tushare", dtype=pl.String).alias("source"),
        )
        .unique(
            subset=["instrument_id", "trade_date"],
            keep="last",
            maintain_order=True,
        )
        .sort(["instrument_id", "trade_date"])
    )
    etf_div_ex = _load_dividend_ex_dates(lake_reader, "etf_dividend_events")
    base, divergences = apply_etf_price_limits(staged, dividend_ex_dates=etf_div_ex)
    if existing_overlap is not None and not existing_overlap.is_empty():
        base = _coalesce_etf_with_existing(
            base,
            existing_overlap,
            inst_df=inst_df if inst_df is not None else pl.DataFrame(),
        )
    base = base.sort(["instrument_id", "trade_date"]).with_columns(
        _compute_etf_nav_premium_expr()
    )

    # Causal QDII lagged_premium_rate aligned with Batch A PRE_OPEN(next_trading_day):
    # each NAV with nav_available_date=B becomes visible at PRE_OPEN(next_open(B)),
    # so bar D sees NAVs with next_trading_day(B) <= D.
    batch_avail_navs = base.filter(
        (pl.col("_nav_lag_days") > 0)
        & pl.col("nav_available_date").is_not_null()
        & pl.col("unit_nav").is_not_null()
        & (pl.col("unit_nav") > 0.0)
    ).select(
        pl.col("instrument_id"),
        pl.col("nav_available_date").alias("_known_nav_date"),
        pl.col("unit_nav").alias("_known_unit_nav"),
    )
    prior_avail_navs = (
        _load_prior_qdii_navs(lake_reader, before_date=min_trade_date)
        if min_trade_date is not None
        else pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "_known_nav_date": pl.Date,
                "_known_unit_nav": pl.Float64,
            }
        )
    )
    avail_navs = (
        pl.concat([prior_avail_navs, batch_avail_navs], how="vertical")
        .unique(subset=["instrument_id", "_known_nav_date"], keep="last")
        .sort(["_known_nav_date", "instrument_id"])
    )
    if not avail_navs.is_empty():
        unique_avail_days = (
            avail_navs.get_column("_known_nav_date").drop_nulls().unique().to_list()
        )
        vis_lookup = pl.DataFrame(
            [
                {
                    "_known_nav_date": d,
                    "_nav_visible_day": _next_trading_day_or_weekday(
                        reference_store, d
                    ),
                }
                for d in unique_avail_days
                if isinstance(d, date)
            ],
            schema={"_known_nav_date": pl.Date, "_nav_visible_day": pl.Date},
        )
        avail_navs = (
            avail_navs.join(vis_lookup, on="_known_nav_date", how="left")
            .drop_nulls(subset=["_nav_visible_day"])
            .sort(["_nav_visible_day", "_known_nav_date", "instrument_id"])
            .unique(subset=["instrument_id", "_nav_visible_day"], keep="last")
            .sort(["_nav_visible_day", "instrument_id"])
        )
    if not avail_navs.is_empty():
        base = (
            base.sort(["trade_date", "instrument_id"])
            .join_asof(
                avail_navs,
                left_on="trade_date",
                right_on="_nav_visible_day",
                by="instrument_id",
                strategy="backward",
                allow_exact_matches=True,
            )
            .with_columns(
                pl.when(
                    (pl.col("_nav_lag_days") > 0)
                    & pl.col("_known_unit_nav").is_not_null()
                    & (pl.col("_known_unit_nav") > 0.0)
                    & pl.col("close").is_not_null()
                )
                .then(
                    (pl.col("close") - pl.col("_known_unit_nav"))
                    / pl.col("_known_unit_nav")
                )
                .otherwise(None)
                .cast(pl.Float64)
                .alias("lagged_premium_rate")
            )
            .drop(["_known_nav_date", "_nav_visible_day"])
            .sort(["instrument_id", "trade_date"])
        )
    else:
        base = base.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("lagged_premium_rate"),
            pl.lit(None, dtype=pl.Float64).alias("_known_unit_nav"),
        )

    prior_shares = (
        _load_prior_etf_shares(lake_reader, before_date=min_trade_date)
        if min_trade_date is not None
        else pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "_prior_share_date": pl.Date,
                "_prior_share": pl.Float64,
            }
        )
    )
    if not prior_shares.is_empty():
        base = base.join(prior_shares, on="instrument_id", how="left")
    else:
        base = base.with_columns(
            pl.lit(None, dtype=pl.Date).alias("_prior_share_date"),
            pl.lit(None, dtype=pl.Float64).alias("_prior_share"),
        )
    base, cal_seeded = _attach_expected_prev_open_date(
        base, reference_store=reference_store
    )
    is_first_in_batch = pl.int_range(pl.len()).over("instrument_id") == 0
    prev_share = (
        pl.when(is_first_in_batch)
        .then(pl.col("_prior_share"))
        .otherwise(pl.col("fund_shares").shift(1).over("instrument_id"))
    )
    prev_date = (
        pl.when(is_first_in_batch)
        .then(pl.col("_prior_share_date"))
        .otherwise(pl.col("trade_date").shift(1).over("instrument_id"))
    )
    # Strictly verify previous share date == prev_open_date when calendar is seeded.
    adjacent_ok = (
        prev_date.is_not_null()
        & pl.col("_expected_prev_open").is_not_null()
        & (prev_date == pl.col("_expected_prev_open"))
        if cal_seeded
        else prev_date.is_not_null()
    )
    causal_flow_nav = (
        pl.when(pl.col("_nav_lag_days") > 0)
        .then(pl.col("_known_unit_nav"))
        .otherwise(pl.col("unit_nav"))
    )
    with_delta = (
        base.with_columns(
            pl.when(
                pl.col("fund_shares").is_not_null()
                & prev_share.is_not_null()
                & adjacent_ok
            )
            .then(pl.col("fund_shares") - prev_share)
            .otherwise(None)
            .cast(pl.Float64)
            .alias("share_change_1d")
        )
        .with_columns(
            pl.when(
                pl.col("share_change_1d").is_not_null()
                & causal_flow_nav.is_not_null()
                & (causal_flow_nav > 0.0)
            )
            .then(pl.col("share_change_1d") * causal_flow_nav)
            .otherwise(None)
            .cast(pl.Float64)
            .alias("est_net_flow_cny")
        )
        .drop(
            [
                "_prior_share",
                "_prior_share_date",
                "_expected_prev_open",
                "_nav_lag_days",
                "_known_unit_nav",
            ]
        )
    )
    return (
        with_delta.select(
            "instrument_id",
            "trade_date",
            "ticker",
            "etf_category",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "volume",
            "amount",
            "adj_factor",
            "adj_status",
            "unit_nav",
            "accum_nav",
            "nav_as_of_date",
            "nav_available_date",
            "nav_premium_rate",
            "lagged_premium_rate",
            "fund_shares",
            "share_as_of_date",
            "share_change_1d",
            "est_net_flow_cny",
            "settlement_cycle",
            "price_limit_rate",
            "up_limit",
            "down_limit",
            "limit_rule",
            "limit_source",
            "is_limit_up",
            "is_limit_down",
            "source",
        ),
        divergences,
    )


_SW_DAILY_FIELDS: Final[str] = (
    "ts_code,trade_date,name,open,low,high,close,change,pct_change,"
    "vol,amount,pe,pb,float_mv,total_mv"
)
_SW_MARKET_BY_LEVEL: Final[dict[str, str]] = {
    "L1": "SW_L1",
    "L2": "SW_L2",
    "L3": "SW_L3",
}


_SW_CACHE_LOCK: Final[threading.Lock] = threading.Lock()
_SW_LEVEL_MAP_CACHE: weakref.WeakKeyDictionary[TushareClient, dict[str, str]] = (
    weakref.WeakKeyDictionary()
)
_SW_DAILY_RESULT_CACHE: weakref.WeakKeyDictionary[
    TushareClient, dict[tuple[date, date], tuple[pl.DataFrame, pl.DataFrame]]
] = weakref.WeakKeyDictionary()


def _load_sw_level_market_map(client: TushareClient) -> dict[str, str]:
    """Map Shenwan 2021 index codes to ``SW_L1`` / ``SW_L2`` / ``SW_L3``."""
    if isinstance(client, TushareClient):
        with _SW_CACHE_LOCK:
            cached = _SW_LEVEL_MAP_CACHE.get(client)
        if cached is not None:
            return cached
    level_map: dict[str, str] = {}
    for level, market_tag in _SW_MARKET_BY_LEVEL.items():
        raw = _safe_query(
            client,
            "index_classify",
            "index_code,industry_name,level,src",
            level=level,
            src="SW2021",
        )
        if raw.is_empty():
            continue
        code_col = "index_code" if "index_code" in raw.columns else "ts_code"
        if code_col not in raw.columns:
            continue
        for code in raw.get_column(code_col).drop_nulls().to_list():
            norm = str(code).strip().upper()
            if norm:
                level_map[norm] = market_tag
    if isinstance(client, TushareClient):
        with _SW_CACHE_LOCK:
            _SW_LEVEL_MAP_CACHE[client] = level_map
    return level_map


_WEEKDAY_SATURDAY: Final[int] = 5


def _iter_sw_trade_dates(
    *,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None,
) -> list[date]:
    eff_start = max(start_date, SW_DAILY_AVAILABLE_FROM)
    if eff_start > end_date:
        return []
    if reference_store is not None:
        open_days = reference_store.list_trading_days(eff_start, end_date)
        if open_days:
            return open_days
    days: list[date] = []
    cur = eff_start
    while cur <= end_date:
        if cur.weekday() < _WEEKDAY_SATURDAY:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _normalize_index_ohlc_envelope(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Drop null/non-positive ``close`` ghost rows and clamp upstream OHLC quirks.

    Preserves ``close``, ``pre_close``, and ``pct_change`` verbatim while:
    - Dropping discontinued-index ghost rows with ``close IS NULL`` or ``<= 0``
      (e.g. ``sw_daily`` ``801144.SI`` in 2015).
    - Replacing missing/non-positive ``open``/``high``/``low`` with ``close``
      (e.g. ``index_global`` holiday carry rows such as ``IBOVESPA``).
    - Enforcing ``high = max(high, open, close)`` and ``low = min(low, open, close)``
      so minor vendor quote-rounding inversions never degrade ``index_daily``.
    """
    if frame.is_empty():
        return frame
    valid = frame.filter(pl.col("close").is_not_null() & (pl.col("close") > 0))
    if valid.is_empty():
        return valid
    open_clean = (
        pl.when(pl.col("open").is_not_null() & (pl.col("open") > 0))
        .then(pl.col("open"))
        .otherwise(pl.col("close"))
    )
    high_clean = (
        pl.when(pl.col("high").is_not_null() & (pl.col("high") > 0))
        .then(pl.col("high"))
        .otherwise(pl.col("close"))
    )
    low_clean = (
        pl.when(pl.col("low").is_not_null() & (pl.col("low") > 0))
        .then(pl.col("low"))
        .otherwise(pl.col("close"))
    )
    return valid.with_columns(
        open_clean.alias("open"),
        pl.max_horizontal(high_clean, open_clean, pl.col("close")).alias("high"),
        pl.min_horizontal(low_clean, open_clean, pl.col("close")).alias("low"),
    )


def fetch_sw_daily_and_valuation_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Fetch all 439 Shenwan 2021 L1/L2/L3 industry indices in ONE ``sw_daily`` pass.

    Returns ``(index_daily_frame, index_valuation_frame)`` and caches the result
    on the shared ``TushareClient`` for the wave/year window so ``index_daily``
    and ``index_valuation`` never issue duplicate ``sw_daily`` HTTP requests.
    """
    cache_key = (start_date, end_date)
    if isinstance(client, TushareClient):
        with _SW_CACHE_LOCK:
            client_cache = _SW_DAILY_RESULT_CACHE.get(client)
            cached_pair = client_cache.get(cache_key) if client_cache else None
        if cached_pair is not None:
            return cached_pair

    trade_dates = _iter_sw_trade_dates(
        start_date=start_date, end_date=end_date, reference_store=reference_store
    )
    if not trade_dates:
        empty_pair = (
            empty_lake_frame("idx_bars_daily"),
            empty_lake_frame("idx_valuation_daily"),
        )
        return empty_pair

    raw_parts = [
        part
        for part in _query_each(
            client,
            trade_dates,
            lambda worker, day: _safe_query(
                worker,
                "sw_daily",
                _SW_DAILY_FIELDS,
                trade_date=day.strftime("%Y%m%d"),
            ),
        )
        if not part.is_empty()
    ]
    if not raw_parts:
        empty_pair = (
            empty_lake_frame("idx_bars_daily"),
            empty_lake_frame("idx_valuation_daily"),
        )
        if isinstance(client, TushareClient):
            with _SW_CACHE_LOCK:
                _SW_DAILY_RESULT_CACHE.setdefault(client, {})[cache_key] = empty_pair
        return empty_pair

    merged = pl.concat(raw_parts, how="diagonal_relaxed")
    if not {"ts_code", "trade_date"}.issubset(merged.columns):
        return (
            empty_lake_frame("idx_bars_daily"),
            empty_lake_frame("idx_valuation_daily"),
        )

    level_map = _load_sw_level_market_map(client)
    close_expr = _opt_float(merged, "close")
    change_expr = _opt_float(merged, "change")
    pre_close_expr = (
        _opt_float(merged, "pre_close")
        if "pre_close" in merged.columns
        else (close_expr - change_expr)
    )
    pct_col = "pct_change" if "pct_change" in merged.columns else "pct_chg"
    market_expr = (
        pl.col("ts_code")
        .cast(pl.String)
        .str.strip_chars()
        .str.to_uppercase()
        .replace_strict(level_map, default="SW_L1")
        if level_map
        else pl.lit("SW_L1", dtype=pl.String)
    )

    daily_df = _normalize_index_ohlc_envelope(
        merged.select(
            pl.col("ts_code").cast(pl.String).alias("index_code"),
            _date_expr("trade_date").alias("trade_date"),
            market_expr.alias("market"),
            _opt_float(merged, "open").alias("open"),
            _opt_float(merged, "high").alias("high"),
            _opt_float(merged, "low").alias("low"),
            close_expr.alias("close"),
            pre_close_expr.alias("pre_close"),
            _opt_float(merged, "vol", 100.0).alias("volume"),
            _opt_float(merged, "amount", 10_000.0).alias("amount"),
            _opt_float(merged, pct_col, 0.01).alias("change_rate"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )
    val_df = (
        merged.select(
            pl.col("ts_code").cast(pl.String).alias("index_code"),
            _date_expr("trade_date").alias("trade_date"),
            _opt_float(merged, "total_mv", 10_000.0).alias("total_market_cap"),
            _opt_float(merged, "float_mv", 10_000.0).alias("float_market_cap"),
            _opt_float(merged, "pe").alias("pe"),
            pl.lit(None, dtype=pl.Float64).alias("pe_ttm"),
            _opt_float(merged, "pb").alias("pb"),
            pl.lit(None, dtype=pl.Float64).alias("turnover_rate"),
            pl.lit(None, dtype=pl.Float64).alias("free_float_turnover_rate"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )
    result = (daily_df, val_df)
    if isinstance(client, TushareClient):
        with _SW_CACHE_LOCK:
            _SW_DAILY_RESULT_CACHE.setdefault(client, {})[cache_key] = result
    return result


def fetch_index_global_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_GLOBAL_INDICES,
) -> pl.DataFrame:
    """Fetch 20 official global benchmark indices via ``index_global`` (no HSCEI)."""
    if end_date < start_date:
        return empty_lake_frame("idx_bars_daily")
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _safe_query(
            client,
            "index_global",
            "ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg",
            ts_code=code,
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
        )
        if not raw.is_empty():
            if "ts_code" not in raw.columns:
                raw = raw.with_columns(pl.lit(code, dtype=pl.String).alias("ts_code"))
            parts.append(raw)
    if not parts:
        return empty_lake_frame("idx_bars_daily")
    merged = pl.concat(parts, how="diagonal_relaxed")
    return _normalize_index_ohlc_envelope(
        merged.select(
            pl.col("ts_code").cast(pl.String).alias("index_code"),
            _date_expr("trade_date").alias("trade_date"),
            pl.lit("GLOBAL", dtype=pl.String).alias("market"),
            _opt_float(merged, "open").alias("open"),
            _opt_float(merged, "high").alias("high"),
            _opt_float(merged, "low").alias("low"),
            _opt_float(merged, "close").alias("close"),
            _opt_float(merged, "pre_close").alias("pre_close"),
            _opt_float(merged, "vol").alias("volume"),
            _opt_float(merged, "amount").alias("amount"),
            _opt_float(merged, "pct_chg", 0.01).alias("change_rate"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )


def fetch_index_daily_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
    include_sw_daily: bool = False,
    include_global: bool = False,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Fetch CN core indices + optional Shenwan L1/L2/L3 & global benchmarks."""
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_daily",
            "ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg",
            start_date=start_date,
            end_date=end_date,
            extra_params={"ts_code": code},
        )
        if not raw.is_empty():
            parts.append(raw)
    output_frames: list[pl.DataFrame] = []
    if parts:
        merged = pl.concat(parts, how="diagonal_relaxed")
        output_frames.append(
            merged.select(
                pl.col("ts_code").cast(pl.String).alias("index_code"),
                _date_expr("trade_date").alias("trade_date"),
                pl.lit("CN", dtype=pl.String).alias("market"),
                _opt_float(merged, "open").alias("open"),
                _opt_float(merged, "high").alias("high"),
                _opt_float(merged, "low").alias("low"),
                _opt_float(merged, "close").alias("close"),
                _opt_float(merged, "pre_close").alias("pre_close"),
                _opt_float(merged, "vol", 100.0).alias("volume"),
                _opt_float(merged, "amount", 1000.0).alias("amount"),
                _opt_float(merged, "pct_chg", 0.01).alias("change_rate"),
            )
            .drop_nulls(subset=["index_code", "trade_date"])
            .unique(subset=["index_code", "trade_date"], keep="last")
        )
    if include_sw_daily:
        sw_daily_df, _ = fetch_sw_daily_and_valuation_range(
            client=client,
            start_date=start_date,
            end_date=end_date,
            reference_store=reference_store,
        )
        if not sw_daily_df.is_empty():
            output_frames.append(sw_daily_df)
    if include_global:
        global_df = fetch_index_global_range(
            client=client,
            start_date=start_date,
            end_date=end_date,
        )
        if not global_df.is_empty():
            output_frames.append(global_df)
    if not output_frames:
        return empty_lake_frame("idx_bars_daily")
    if len(output_frames) == 1:
        return output_frames[0]
    return pl.concat(output_frames, how="diagonal_relaxed").unique(
        subset=["index_code", "trade_date"], keep="last"
    )


def fetch_index_valuation_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_INDEX_VALUATION_CODES,
    include_sw_daily: bool = False,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Fetch ``index_dailybasic`` + optional Shenwan L1/L2/L3 PE/PB/MV valuation."""
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_dailybasic",
            "ts_code,trade_date,total_mv,float_mv,pe,pe_ttm,pb,"
            + "turnover_rate,turnover_rate_f",
            start_date=start_date,
            end_date=end_date,
            extra_params={"ts_code": code},
        )
        if not raw.is_empty():
            parts.append(raw)
    output_frames: list[pl.DataFrame] = []
    if parts:
        merged = pl.concat(parts, how="diagonal_relaxed")
        output_frames.append(
            merged.select(
                pl.col("ts_code").cast(pl.String).alias("index_code"),
                _date_expr("trade_date").alias("trade_date"),
                _opt_float(merged, "total_mv").alias("total_market_cap"),
                _opt_float(merged, "float_mv").alias("float_market_cap"),
                _opt_float(merged, "pe").alias("pe"),
                _opt_float(merged, "pe_ttm").alias("pe_ttm"),
                _opt_float(merged, "pb").alias("pb"),
                _opt_float(merged, "turnover_rate", 0.01).alias("turnover_rate"),
                _opt_float(merged, "turnover_rate_f", 0.01).alias(
                    "free_float_turnover_rate"
                ),
            )
            .drop_nulls(subset=["index_code", "trade_date"])
            .unique(subset=["index_code", "trade_date"], keep="last")
        )
    if include_sw_daily:
        _, sw_val_df = fetch_sw_daily_and_valuation_range(
            client=client,
            start_date=start_date,
            end_date=end_date,
            reference_store=reference_store,
        )
        if not sw_val_df.is_empty():
            output_frames.append(sw_val_df)
    if not output_frames:
        return empty_lake_frame("idx_valuation_daily")
    if len(output_frames) == 1:
        return output_frames[0]
    return pl.concat(output_frames, how="diagonal_relaxed").unique(
        subset=["index_code", "trade_date"], keep="last"
    )


def fetch_index_futures_basis_range(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    start_date: date,
    end_date: date,
    spot_index_daily: pl.DataFrame,
    reference_store: ReferenceReaderPort | None = None,
    prior_dominant_contracts: Mapping[str, str] | None = None,
) -> pl.DataFrame:
    """Fetch CFFEX IF/IC/IM/IH continuous futures basis against spot index closes."""
    resolved_open_dates = (
        reference_store.list_trading_days(start_date, end_date + timedelta(days=90))
        or None
        if reference_store is not None
        else None
    )
    adapter = FuturesBasisTushareAdapter(settings=settings, _client=client)
    raw = adapter.fetch_basis(
        start_date=start_date,
        end_date=end_date,
        spot_index_daily=spot_index_daily,
        open_dates=resolved_open_dates,
        prior_dominant_contracts=prior_dominant_contracts,
    )
    if raw.is_empty():
        return empty_lake_frame("fut_index_basis_daily")
    return raw.select(
        pl.col("trade_date").cast(pl.Date),
        pl.col("product").cast(pl.String),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("dominant_contract").cast(pl.String),
        pl.col("spot_index_code").cast(pl.String),
        pl.col("futures_close").cast(pl.Float64),
        pl.col("futures_settle").cast(pl.Float64),
        pl.col("pre_settle").cast(pl.Float64),
        pl.col("spot_close").cast(pl.Float64),
        pl.col("basis").cast(pl.Float64),
        pl.col("basis_rate").cast(pl.Float64),
        pl.col("annualized_basis_rate").cast(pl.Float64),
        pl.col("days_to_expiry").cast(pl.Int32),
        pl.col("is_roll_day").cast(pl.Boolean),
        pl.col("volume").cast(pl.Float64),
        pl.col("open_interest").cast(pl.Float64),
    ).unique(subset=["product", "trade_date"], keep="last")


_FINANCIAL_REPORT_TYPES: Final[tuple[str, ...]] = ("1", "5", "4")
_INCOME_VIP_FIELDS: Final[str] = (
    "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
    "comp_type,end_type,total_revenue,oper_cost,operate_profit,"
    "n_income_attr_p,basic_eps,rd_exp"
)
_BALANCESHEET_VIP_FIELDS: Final[str] = (
    "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
    "comp_type,end_type,total_share,total_assets,total_liab,"
    "total_hldr_eqy_exc_min_int,money_cap,total_cur_assets,total_cur_liab"
)
_CASHFLOW_VIP_FIELDS: Final[str] = (
    "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
    "comp_type,end_type,n_cashflow_act,c_pay_acq_const_fiolta,free_cashflow"
)
_FINANCIAL_RAW_NUMERIC_COLS: Final[tuple[str, ...]] = (
    "total_revenue",
    "operating_cost",
    "operating_profit",
    "net_profit_parent",
    "basic_eps",
    "rd_expense",
    "total_shares",
    "total_assets",
    "total_liabilities",
    "parent_equity",
    "cash_and_equivalents",
    "total_current_assets",
    "total_current_liabilities",
    "operating_cash_flow",
    "capex",
    "free_cashflow",
)


def _statement_frame(
    raw: pl.DataFrame,
    statement_type: str,
    *,
    value_map: dict[str, str],
) -> pl.DataFrame:
    exprs: list[pl.Expr] = [
        pl.col("ts_code").cast(pl.String),
        _date_expr("end_date").alias("period_end_date"),
        _date_expr("f_ann_date").alias("first_ann_date"),
        _date_expr("ann_date").alias("ann_date"),
        pl.lit(statement_type, dtype=pl.String).alias("statement_type"),
        _opt_int(raw, "report_type", 1).alias("report_type"),
        _opt_int(raw, "update_flag", 0).alias("update_flag"),
        _opt_str(raw, "comp_type").alias("company_type"),
        _opt_str(raw, "end_type").alias("period_type"),
    ]
    for col in _FINANCIAL_RAW_NUMERIC_COLS:
        src = value_map.get(col)
        exprs.append(
            _opt_float(raw, src).alias(col)
            if src is not None
            else pl.lit(None, dtype=pl.Float64).alias(col)
        )
    return raw.select(exprs)


_FINA_INDICATOR_VIP_FIELDS: Final[str] = (
    "ts_code,ann_date,end_date,update_flag,profit_dedt,q_dtprofit,fcff,q_roe,"
    "dt_netprofit_yoy,q_netprofit_yoy,q_sales_yoy,q_profit_yoy,roe,roe_waa,"
    "roa,roic,grossprofit_margin,netprofit_margin,debt_to_assets,"
    "current_ratio,eps,bps,ocfps"
)


def _normalize_fina_indicator_parts(
    fina_parts: Sequence[pl.DataFrame],
    inst_df: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    if not fina_parts:
        return pl.DataFrame()
    combined = pl.concat(fina_parts, how="diagonal_relaxed")
    update_expr = (
        pl.col("update_flag")
        .cast(pl.Int64, strict=False)
        .fill_null(0)
        .alias("update_flag")
        if "update_flag" in combined.columns
        else pl.lit(0, dtype=pl.Int64).alias("update_flag")
    )
    prepared = combined.with_columns(
        pl.col("ts_code").cast(pl.String),
        _date_expr("end_date").alias("end_date"),
        _date_expr("ann_date").alias("ann_date"),
        update_expr,
    )
    if reference_store is not None:
        return resolve_equity_instrument_ids(
            prepared,
            reference_store=reference_store,
            catalog_store=catalog_store,
            inst_df=inst_df,
            dataset_key="fin_statements_pit",
        )
    return prepared.join(inst_df, on="ts_code", how="inner")


def fetch_equity_fina_indicator_year(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    year: int,
) -> pl.DataFrame:
    """Fetch VIP ``fina_indicator`` for all 4 reporting quarters of ``year``."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return pl.DataFrame()
    quarters = (f"{year}0331", f"{year}0630", f"{year}0930", f"{year}1231")
    fina_parts: list[pl.DataFrame] = []
    for period in quarters:
        fi = _safe_query(
            client,
            "fina_indicator_vip",
            _FINA_INDICATOR_VIP_FIELDS,
            period=period,
        )
        if not fi.is_empty():
            fina_parts.append(fi)
    return _normalize_fina_indicator_parts(
        fina_parts,
        inst_df,
        reference_store=reference_store,
        catalog_store=catalog_store,
    )


_INCOME_VALUE_MAP: Final[dict[str, str]] = {
    "total_revenue": "total_revenue",
    "operating_cost": "oper_cost",
    "operating_profit": "operate_profit",
    "net_profit_parent": "n_income_attr_p",
    "basic_eps": "basic_eps",
    "rd_expense": "rd_exp",
}
_BALANCESHEET_VALUE_MAP: Final[dict[str, str]] = {
    "total_shares": "total_share",
    "total_assets": "total_assets",
    "total_liabilities": "total_liab",
    "parent_equity": "total_hldr_eqy_exc_min_int",
    "cash_and_equivalents": "money_cap",
    "total_current_assets": "total_cur_assets",
    "total_current_liabilities": "total_cur_liab",
}
_CASHFLOW_VALUE_MAP: Final[dict[str, str]] = {
    "operating_cash_flow": "n_cashflow_act",
    "capex": "c_pay_acq_const_fiolta",
    "free_cashflow": "free_cashflow",
}


def _fetch_vip_statement_for_period(
    client: TushareClient,
    *,
    api_name: str,
    fields: str,
    stmt_type: str,
    value_map: dict[str, str],
    period: str,
    report_type: str,
) -> pl.DataFrame | None:
    raw = _safe_query(
        client,
        api_name,
        fields,
        period=period,
        report_type=report_type,
    )
    if raw.is_empty():
        return None
    if "report_type" not in raw.columns:
        raw = raw.with_columns(
            pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
        )
    return _statement_frame(raw, stmt_type, value_map=value_map)


def fetch_equity_financial_raw_year(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    year: int,
    report_types: Sequence[str] = _FINANCIAL_REPORT_TYPES,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Fetch VIP income/balance/cashflow (report_type 1/5/4) + fina_indicator."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_statements_pit"), pl.DataFrame()

    quarters = (f"{year}0331", f"{year}0630", f"{year}0930", f"{year}1231")
    stmt_specs = (
        ("income_vip", _INCOME_VIP_FIELDS, "income", _INCOME_VALUE_MAP),
        (
            "balancesheet_vip",
            _BALANCESHEET_VIP_FIELDS,
            "balance",
            _BALANCESHEET_VALUE_MAP,
        ),
        ("cashflow_vip", _CASHFLOW_VIP_FIELDS, "cashflow", _CASHFLOW_VALUE_MAP),
    )
    raw_parts: list[pl.DataFrame] = []
    fina_parts: list[pl.DataFrame] = []

    for period in quarters:
        for report_type in report_types:
            for api_name, fields, stmt_type, value_map in stmt_specs:
                part = _fetch_vip_statement_for_period(
                    client,
                    api_name=api_name,
                    fields=fields,
                    stmt_type=stmt_type,
                    value_map=value_map,
                    period=period,
                    report_type=report_type,
                )
                if part is not None:
                    raw_parts.append(part)
        fi = _safe_query(
            client,
            "fina_indicator_vip",
            _FINA_INDICATOR_VIP_FIELDS,
            period=period,
        )
        if not fi.is_empty():
            fina_parts.append(fi)

    fina_df = _normalize_fina_indicator_parts(
        fina_parts,
        inst_df,
        reference_store=reference_store,
        catalog_store=catalog_store,
    )
    if not raw_parts:
        return empty_lake_frame("fin_statements_pit"), fina_df

    raw_joined = resolve_equity_instrument_ids(
        pl.concat(raw_parts, how="diagonal_relaxed")
        .with_columns(
            pl.coalesce("first_ann_date", "ann_date").alias("first_ann_date"),
            pl.coalesce("ann_date", "first_ann_date").alias("ann_date"),
        )
        .drop_nulls(subset=["ts_code", "period_end_date", "first_ann_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="fin_statements_pit",
    )
    if raw_joined.is_empty():
        return empty_lake_frame("fin_statements_pit"), fina_df
    raw_joined = raw_joined.rename({"ts_code": "ticker"})

    # Preserve distinct report_type (1/4/5) rows on the 5-column natural PK while
    # coalescing duplicate update_flag receipts (never filtering update_flag == 0).
    raw_df = deduplicate_financial_disclosures(
        raw_joined,
        catalog_store=catalog_store,
        dataset_key="fin_statements_pit",
        include_statement_type=True,
        include_report_type=True,
    ).frame
    return raw_df, fina_df


def fetch_equity_financial_ttm_from_raw(
    *,
    raw_frames: Iterable[pl.DataFrame],
    fina_frames: Iterable[pl.DataFrame],
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """Build causal PIT ``fin_metrics_ttm`` from accumulated raw disclosures."""
    non_empty_raw = [f for f in raw_frames if not f.is_empty()]
    if not non_empty_raw:
        return empty_lake_frame("fin_metrics_ttm")
    raw_all = pl.concat(non_empty_raw, how="diagonal_relaxed")
    non_empty_fina = [f for f in fina_frames if not f.is_empty()]
    fina_all = (
        pl.concat(non_empty_fina, how="diagonal_relaxed") if non_empty_fina else None
    )
    return build_financial_ttm(
        raw_all,
        fina_indicator=fina_all,
        reference_store=reference_store,
        catalog_store=catalog_store,
    ).frame


_INT_STRING_PATTERN: Final[str] = r"^[+-]?\d+$"


def _opt_int(df: pl.DataFrame, col_name: str, default: int | None = None) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(default, dtype=pl.Int64)
    dtype = df.schema[col_name]
    if dtype.is_integer():
        expr = pl.col(col_name).cast(pl.Int64)
    elif dtype.is_float():
        expr = (
            pl.when(pl.col(col_name).is_finite())
            .then(pl.col(col_name).cast(pl.Int64))
            .otherwise(None)
        )
    else:
        trimmed = pl.col(col_name).cast(pl.String).str.strip_chars()
        expr = (
            pl.when(trimmed.str.contains(_INT_STRING_PATTERN))
            .then(trimmed.cast(pl.Int64))
            .otherwise(None)
        )
    return expr.fill_null(default) if default is not None else expr


def _opt_bool(df: pl.DataFrame, col_name: str) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(None, dtype=pl.Boolean)
    if df.schema[col_name] == pl.Boolean:
        return pl.col(col_name)
    trimmed = pl.col(col_name).cast(pl.String).str.strip_chars().str.to_lowercase()
    return (
        pl.when(trimmed.is_in(["1", "1.0", "true", "yes", "y"]))
        .then(pl.lit(True))
        .when(trimmed.is_in(["0", "0.0", "false", "no", "n"]))
        .then(pl.lit(False))
        .otherwise(None)
    )


def _opt_date(df: pl.DataFrame, col_name: str) -> pl.Expr:
    if col_name in df.columns:
        return _date_expr(col_name)
    return pl.lit(None, dtype=pl.Date)


def _disclosure_quarter_ends_for_window(start_date: date, end_date: date) -> list[str]:
    """Return quarter-end dates (YYYYMMDD) whose disclosure schedules overlap window."""
    # Financial report disclosures for quarter Q happen up to ~120d after period end.
    first_year = start_date.year - 1
    last_year = end_date.year
    periods: list[str] = []
    for yr in range(first_year, last_year + 1):
        for month, day in ((3, 31), (6, 30), (9, 30), (12, 31)):
            q_end = date(yr, month, day)
            if q_end > end_date:
                continue
            if q_end + timedelta(days=150) >= start_date:
                periods.append(q_end.strftime("%Y%m%d"))
    return periods


def _fetch_disclosure_date_events(
    client: TushareClient,
    *,
    start_date: date,
    end_date: date,
) -> pl.DataFrame | None:
    disc_parts: list[pl.DataFrame] = []
    for q_end_str in _disclosure_quarter_ends_for_window(start_date, end_date):
        disc_q = _safe_query(
            client,
            "disclosure_date",
            "ts_code,ann_date,end_date,pre_date,actual_date,modify_date",
            end_date=q_end_str,
        )
        if not disc_q.is_empty():
            disc_parts.append(disc_q)
    if not disc_parts:
        return None
    disc_raw = pl.concat(disc_parts, how="diagonal_relaxed")
    if not {"ts_code", "end_date"}.issubset(disc_raw.columns):
        return None
    ann_d_expr = pl.coalesce(
        [
            _opt_date(disc_raw, "ann_date"),
            _opt_date(disc_raw, "pre_date"),
            _date_expr("end_date"),
        ]
    )
    disc_shaped = disc_raw.select(
        pl.col("ts_code").cast(pl.String),
        pl.lit("disclosure", dtype=pl.String).alias("event_type"),
        _date_expr("end_date").alias("period_end_date"),
        ann_d_expr.alias("ann_date"),
        pl.lit(0, dtype=pl.Int64).alias("update_flag"),
        pl.lit(None, dtype=pl.String).alias("forecast_type"),
        pl.lit(None, dtype=pl.Date).alias("first_ann_date"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_min"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_max"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_min"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_max"),
        pl.lit(None, dtype=pl.Float64).alias("prior_year_net_profit_parent"),
        pl.lit(None, dtype=pl.Float64).alias("total_revenue"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_parent"),
        pl.lit(None, dtype=pl.Boolean).alias("is_audit"),
        pl.lit(None, dtype=pl.String).alias("audit_result"),
        pl.lit(None, dtype=pl.String).alias("audit_agency"),
        pl.lit(None, dtype=pl.Float64).alias("audit_fees"),
        _opt_date(disc_raw, "pre_date").alias("pre_date"),
        _opt_date(disc_raw, "actual_date").alias("actual_date"),
        _opt_str(disc_raw, "modify_date").alias("modify_date"),
        pl.lit(None, dtype=pl.String).alias("summary"),
    ).filter(pl.col("ann_date").is_not_null() & (pl.col("ann_date") <= end_date))
    return None if disc_shaped.is_empty() else disc_shaped


def _fetch_audit_opinion_events(
    client: TushareClient,
    *,
    start_date: date,
    end_date: date,
) -> pl.DataFrame | None:
    audit = _safe_query(
        client,
        "fina_audit_vip",
        "ts_code,ann_date,end_date,audit_result,audit_fees,audit_agency",
        start_date=start_date.strftime("%Y%m%d"),
        end_date=end_date.strftime("%Y%m%d"),
    )
    if audit.is_empty() or not {"ts_code", "end_date", "ann_date"}.issubset(
        audit.columns
    ):
        return None
    return audit.select(
        pl.col("ts_code").cast(pl.String),
        pl.lit("audit", dtype=pl.String).alias("event_type"),
        _date_expr("end_date").alias("period_end_date"),
        _date_expr("ann_date").alias("ann_date"),
        pl.lit(0, dtype=pl.Int64).alias("update_flag"),
        pl.lit(None, dtype=pl.String).alias("forecast_type"),
        pl.lit(None, dtype=pl.Date).alias("first_ann_date"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_min"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_max"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_min"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_max"),
        pl.lit(None, dtype=pl.Float64).alias("prior_year_net_profit_parent"),
        pl.lit(None, dtype=pl.Float64).alias("total_revenue"),
        pl.lit(None, dtype=pl.Float64).alias("net_profit_parent"),
        pl.lit(True, dtype=pl.Boolean).alias("is_audit"),
        _opt_str(audit, "audit_result").alias("audit_result"),
        _opt_str(audit, "audit_agency").alias("audit_agency"),
        _opt_float(audit, "audit_fees").alias("audit_fees"),
        pl.lit(None, dtype=pl.Date).alias("pre_date"),
        pl.lit(None, dtype=pl.Date).alias("actual_date"),
        pl.lit(None, dtype=pl.String).alias("modify_date"),
        _opt_str(audit, "audit_result").alias("summary"),
    )


def fetch_equity_earnings_events_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """Fetch forecast, express, audit opinion (fina_audit_vip), and disclosure_date."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_earnings_events")
    parts: list[pl.DataFrame] = []
    fc = _query_range_with_bisection(
        client,
        "forecast_vip",
        "ts_code,ann_date,end_date,type,first_ann_date,p_change_min,p_change_max,"
        + "net_profit_min,net_profit_max,last_parent_net,summary,update_flag",
        start_date=start_date,
        end_date=end_date,
        propagate_permission=True,
    )
    if not fc.is_empty():
        parts.append(
            fc.select(
                pl.col("ts_code").cast(pl.String),
                pl.lit("forecast", dtype=pl.String).alias("event_type"),
                _date_expr("end_date").alias("period_end_date"),
                _date_expr("ann_date").alias("ann_date"),
                _opt_int(fc, "update_flag", 0).alias("update_flag"),
                _opt_str(fc, "type").alias("forecast_type"),
                _opt_date(fc, "first_ann_date").alias("first_ann_date"),
                _opt_float(fc, "p_change_min", 0.01).alias("net_profit_yoy_min"),
                _opt_float(fc, "p_change_max", 0.01).alias("net_profit_yoy_max"),
                _opt_float(fc, "net_profit_min", 10_000.0).alias("net_profit_min"),
                _opt_float(fc, "net_profit_max", 10_000.0).alias("net_profit_max"),
                _opt_float(fc, "last_parent_net", 10_000.0).alias(
                    "prior_year_net_profit_parent"
                ),
                pl.lit(None, dtype=pl.Float64).alias("total_revenue"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_parent"),
                pl.lit(None, dtype=pl.Boolean).alias("is_audit"),
                pl.lit(None, dtype=pl.String).alias("audit_result"),
                pl.lit(None, dtype=pl.String).alias("audit_agency"),
                pl.lit(None, dtype=pl.Float64).alias("audit_fees"),
                pl.lit(None, dtype=pl.Date).alias("pre_date"),
                pl.lit(None, dtype=pl.Date).alias("actual_date"),
                pl.lit(None, dtype=pl.String).alias("modify_date"),
                _opt_str(fc, "summary").alias("summary"),
            )
        )
    ex = _query_range_with_bisection(
        client,
        "express_vip",
        "ts_code,ann_date,end_date,revenue,n_income,n_income_attr_p,is_audit,perf_summary",
        start_date=start_date,
        end_date=end_date,
        propagate_permission=True,
    )
    if not ex.is_empty():
        n_inc_expr = pl.coalesce(
            [_opt_float(ex, "n_income_attr_p"), _opt_float(ex, "n_income")]
        )
        parts.append(
            ex.select(
                pl.col("ts_code").cast(pl.String),
                pl.lit("express", dtype=pl.String).alias("event_type"),
                _date_expr("end_date").alias("period_end_date"),
                _date_expr("ann_date").alias("ann_date"),
                _opt_int(ex, "update_flag", 0).alias("update_flag"),
                pl.lit(None, dtype=pl.String).alias("forecast_type"),
                pl.lit(None, dtype=pl.Date).alias("first_ann_date"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_min"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_yoy_max"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_min"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_max"),
                pl.lit(None, dtype=pl.Float64).alias("prior_year_net_profit_parent"),
                _opt_float(ex, "revenue").alias("total_revenue"),
                n_inc_expr.alias("net_profit_parent"),
                _opt_bool(ex, "is_audit").alias("is_audit"),
                pl.lit(None, dtype=pl.String).alias("audit_result"),
                pl.lit(None, dtype=pl.String).alias("audit_agency"),
                pl.lit(None, dtype=pl.Float64).alias("audit_fees"),
                pl.lit(None, dtype=pl.Date).alias("pre_date"),
                pl.lit(None, dtype=pl.Date).alias("actual_date"),
                pl.lit(None, dtype=pl.String).alias("modify_date"),
                _opt_str(ex, "perf_summary").alias("summary"),
            )
        )
    # 15000-credit audit opinion minefield & scheduled disclosure dates.
    audit_part = _fetch_audit_opinion_events(
        client, start_date=start_date, end_date=end_date
    )
    if audit_part is not None:
        parts.append(audit_part)
    disc_part = _fetch_disclosure_date_events(
        client, start_date=start_date, end_date=end_date
    )
    if disc_part is not None:
        parts.append(disc_part)
    if not parts:
        return empty_lake_frame("fin_earnings_events")
    resolved = resolve_equity_instrument_ids(
        pl.concat(parts, how="diagonal_relaxed").drop_nulls(
            subset=["ts_code", "period_end_date", "ann_date"]
        ),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="fin_earnings_events",
    )
    if resolved.is_empty():
        return empty_lake_frame("fin_earnings_events")
    return resolved.rename({"ts_code": "ticker"}).unique(
        subset=[
            "instrument_id",
            "event_type",
            "period_end_date",
            "ann_date",
            "update_flag",
        ],
        keep="last",
    )


_VALID_LIMIT_TYPES: Final[frozenset[str]] = frozenset({"U", "D", "Z"})


def fetch_smart_limit_list_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """
    Fetch ``limit_list_d`` (limit-up / limit-down / broken-limit events).

    IMPORTANT (``local-214`` D3):
    - Tushare ``limit_list_d`` excludes ST stocks; authoritative limit-hit
      status for all stocks (including ST) lives in ``eq_bars_daily.is_limit_*``.
    - Rows with null or unknown ``limit`` (outside ``{"U", "D", "Z"}``) are
      NEVER fabricated as ``"U"`` — they are dropped and recorded as an L3
      ``LIMIT_LIST_INVALID_TYPE_DROPPED`` DQ anomaly.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("eq_limit_hit_daily")
    raw = _collect_daily_parts(
        client,
        "limit_list_d",
        "ts_code,trade_date,limit,close,pct_chg,amount,limit_amount,"
        + "fd_amount,first_time,last_time,open_times,up_stat,limit_times,"
        + "turnover_ratio",
        trade_dates,
        options=_DailyCollectOptions(
            catalog_store=catalog_store,
            dataset_key="eq_limit_hit_daily",
        ),
    )
    if raw.is_empty():
        return empty_lake_frame("eq_limit_hit_daily")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_limit_hit_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_limit_hit_daily")

    limit_col = (
        pl.col("limit").cast(pl.String).str.strip_chars().str.to_uppercase()
        if "limit" in merged.columns
        else pl.lit(None, dtype=pl.String)
    )
    with_limit = merged.with_columns(limit_col.alias("_limit_type"))
    valid_mask = pl.col("_limit_type").is_in(list(_VALID_LIMIT_TYPES))
    invalid_count = with_limit.filter(~valid_mask).height
    if invalid_count > 0:
        _LOGGER.warning(
            "Dropping %d eq_limit_hit_daily row(s) with null/unknown limit_type",
            invalid_count,
        )
        if catalog_store is not None:
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="eq_limit_hit_daily",
                    trade_date=max(trade_dates),
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="LIMIT_LIST_INVALID_TYPE_DROPPED",
                    reason=(
                        f"Dropped {invalid_count} limit_list_d row(s) with null or "
                        "non-U/D/Z limit flag instead of fabricating 'U'"
                    ),
                    disposition="open",
                )
            )
    cleaned = with_limit.filter(valid_mask)
    if cleaned.is_empty():
        return empty_lake_frame("eq_limit_hit_daily")
    projected = cleaned.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("_limit_type").cast(pl.String).alias("limit_type"),
        _opt_float(cleaned, "close").alias("close"),
        _opt_float(cleaned, "pct_chg", 0.01).alias("change_rate"),
        _opt_float(cleaned, "amount").alias("amount"),
        _opt_float(cleaned, "limit_amount").alias("limit_turnover_amount"),
        _opt_float(cleaned, "fd_amount").alias("seal_order_amount"),
        _opt_str(cleaned, "first_time").alias("first_seal_time"),
        _opt_str(cleaned, "last_time").alias("last_seal_time"),
        pl.col("open_times").cast(pl.Int64, strict=False)
        if "open_times" in cleaned.columns
        else pl.lit(None, dtype=pl.Int64).alias("open_times"),
        _opt_str(cleaned, "up_stat").alias("limit_streak_stat"),
        pl.col("limit_times").cast(pl.Int64, strict=False)
        if "limit_times" in cleaned.columns
        else pl.lit(None, dtype=pl.Int64).alias("limit_times"),
        _opt_float(cleaned, "turnover_ratio", 0.01).alias("turnover_ratio"),
    )
    # Tushare ``limit_list_d`` occasionally emits suspended-day placeholder rows
    # with ``close == 0.0`` and ``amount == 0.0``; drop non-positive closes.
    positive_close = pl.col("close").is_not_null() & (pl.col("close") > 0.0)
    ghost_count = projected.filter(~positive_close).height
    if ghost_count > 0:
        _LOGGER.info(
            "Dropping %d eq_limit_hit_daily placeholder row(s) with close <= 0",
            ghost_count,
        )
    filtered = projected.filter(positive_close)
    if filtered.is_empty():
        return empty_lake_frame("eq_limit_hit_daily")
    return filtered.unique(
        subset=["instrument_id", "trade_date", "limit_type"], keep="last"
    )


def _weekly_snapshot_dates(
    reference_store: ReferenceReaderPort, trade_dates: Sequence[date]
) -> list[date]:
    """
    Days ``pledge_stat`` may hold a snapshot for.

    Fridays, plus the last open day of a week whose Friday is a holiday: the
    snapshot before Spring Festival 2025 is dated Monday 2025-01-27, the last
    open day, so ``pledge_report_date`` and its Friday rule would miss it.
    """
    days = sorted(set(trade_dates))
    open_days = reference_store.list_trading_days(days[0], days[-1] + timedelta(days=7))
    if not open_days:
        return days
    keep: list[date] = []
    for day in days:
        if day.weekday() == FRIDAY:
            keep.append(day)
            continue
        index = bisect_right(open_days, day)
        closes_the_week = day in open_days and (
            index == len(open_days)
            or open_days[index].isocalendar()[:2] != day.isocalendar()[:2]
        )
        if closes_the_week:
            keep.append(day)
    return keep


def fetch_corp_equity_pledge_weekly_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch weekly ``pledge_stat`` disclosures into ``corp_equity_pledge_weekly``."""
    inst_df = _instrument_lookup_df(reference_store).select("ts_code", "instrument_id")
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("corp_equity_pledge_weekly")
    snapshot_dates = _weekly_snapshot_dates(reference_store, trade_dates)
    if not snapshot_dates:
        return empty_lake_frame("corp_equity_pledge_weekly")
    raw_all = _collect_daily_parts(
        client,
        "pledge_stat",
        "ts_code,end_date,pledge_count,unrest_pledge,rest_pledge,"
        + "pledge_ratio,total_share",
        sorted(set(snapshot_dates)),
        options=_DailyCollectOptions(
            date_param="end_date",
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="corp_equity_pledge_weekly",
        ),
    )
    if raw_all.is_empty() or not {"ts_code", "end_date"}.issubset(raw_all.columns):
        return empty_lake_frame("corp_equity_pledge_weekly")
    merged = resolve_equity_instrument_ids(
        raw_all.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("end_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="corp_equity_pledge_weekly",
    )
    if merged.is_empty():
        return empty_lake_frame("corp_equity_pledge_weekly")
    raw_ratio = _opt_float(merged, "pledge_ratio", 0.01)
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        _opt_int(merged, "pledge_count").alias("pledge_count"),
        _opt_float(merged, "unrest_pledge", 10_000.0).alias(
            "unrestricted_pledged_shares"
        ),
        _opt_float(merged, "rest_pledge", 10_000.0).alias("restricted_pledged_shares"),
        _opt_float(merged, "total_share", 10_000.0).alias("total_shares"),
        raw_ratio.alias("pledge_ratio"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def _fetch_margin_secs_eligible_keys(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    inst_df: pl.DataFrame,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch ``margin_secs`` PIT pool keyed by ``(instrument_id, trade_date)``."""
    empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "trade_date": pl.Date,
            "ticker": pl.String,
            "is_margin_eligible": pl.Boolean,
        }
    )
    if not trade_dates:
        return empty
    raw = _collect_daily_parts(
        client,
        "margin_secs",
        "ts_code,trade_date,name,exchange",
        sorted(set(trade_dates)),
        options=_DailyCollectOptions(
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="eq_margin_daily",
        ),
    )
    if raw.is_empty() or not {"ts_code", "trade_date"}.issubset(raw.columns):
        return empty
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_margin_daily",
    )
    if merged.is_empty():
        return empty
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.lit(True, dtype=pl.Boolean).alias("is_margin_eligible"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def fetch_eq_margin_daily_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    margin_secs_dates: Sequence[date] = (),
) -> pl.DataFrame:
    """Fetch ``margin_detail`` + optional ``margin_secs`` into ``eq_margin_daily``."""
    inst_df = _instrument_lookup_df(reference_store).select("ts_code", "instrument_id")
    if inst_df.is_empty() or (not trade_dates and not margin_secs_dates):
        return empty_lake_frame("eq_margin_daily")

    margin_df = empty_lake_frame("eq_margin_daily")
    if trade_dates:
        raw = _collect_daily_parts(
            client,
            "margin_detail",
            "ts_code,trade_date,rzye,rqye,rzmre,rzche,rqyl,rqmcl,rzrqye",
            trade_dates,
            options=_DailyCollectOptions(
                catalog_store=catalog_store,
                dataset_key="eq_margin_daily",
            ),
        )
        if not raw.is_empty():
            merged = resolve_equity_instrument_ids(
                raw.with_columns(
                    pl.col("ts_code").cast(pl.String),
                    _date_expr("trade_date").alias("trade_date"),
                ).drop_nulls(subset=["ts_code", "trade_date"]),
                reference_store=reference_store,
                inst_df=inst_df,
                dataset_key="eq_margin_daily",
            )
            if not merged.is_empty():
                margin_df = merged.select(
                    pl.col("instrument_id").cast(pl.Int64),
                    pl.col("trade_date").cast(pl.Date),
                    pl.col("ts_code").cast(pl.String).alias("ticker"),
                    _opt_float(merged, "rzye").alias("margin_buy_balance"),
                    _opt_float(merged, "rzmre").alias("margin_buy_amount"),
                    _opt_float(merged, "rzche").alias("margin_repay_amount"),
                    _opt_float(merged, "rqye").alias("short_sell_balance"),
                    _opt_float(merged, "rqmcl").alias("short_sell_volume"),
                    _opt_float(merged, "rqyl").alias("short_sell_balance_shares"),
                    _opt_float(merged, "rzrqye").alias("total_margin_short_balance"),
                    pl.lit(None, dtype=pl.Boolean).alias("is_margin_eligible"),
                ).unique(subset=["instrument_id", "trade_date"], keep="last")

    secs_df = (
        _fetch_margin_secs_eligible_keys(
            client=client,
            reference_store=reference_store,
            catalog_store=catalog_store,
            inst_df=inst_df,
            trade_dates=margin_secs_dates,
        )
        if margin_secs_dates
        else pl.DataFrame()
    )
    if margin_df.is_empty() and secs_df.is_empty():
        return empty_lake_frame("eq_margin_daily")
    if secs_df.is_empty():
        return margin_df
    if margin_df.is_empty():
        return secs_df.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("ticker").cast(pl.String),
            pl.lit(None, dtype=pl.Float64).alias("margin_buy_balance"),
            pl.lit(None, dtype=pl.Float64).alias("margin_buy_amount"),
            pl.lit(None, dtype=pl.Float64).alias("margin_repay_amount"),
            pl.lit(None, dtype=pl.Float64).alias("short_sell_balance"),
            pl.lit(None, dtype=pl.Float64).alias("short_sell_volume"),
            pl.lit(None, dtype=pl.Float64).alias("short_sell_balance_shares"),
            pl.lit(None, dtype=pl.Float64).alias("total_margin_short_balance"),
            pl.col("is_margin_eligible").cast(pl.Boolean),
        )
    joined = margin_df.join(
        secs_df,
        on=["instrument_id", "trade_date"],
        how="full",
        coalesce=True,
        suffix="__secs",
    )
    return joined.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.coalesce([pl.col("ticker"), pl.col("ticker__secs")]).alias("ticker"),
        pl.col("margin_buy_balance").cast(pl.Float64),
        pl.col("margin_buy_amount").cast(pl.Float64),
        pl.col("margin_repay_amount").cast(pl.Float64),
        pl.col("short_sell_balance").cast(pl.Float64),
        pl.col("short_sell_volume").cast(pl.Float64),
        pl.col("short_sell_balance_shares").cast(pl.Float64),
        pl.col("total_margin_short_balance").cast(pl.Float64),
        pl.coalesce(
            [pl.col("is_margin_eligible__secs"), pl.col("is_margin_eligible")]
        ).alias("is_margin_eligible"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


_SHARE_FLOAT_BISECT_THRESHOLD: Final[int] = 5500
_SHARE_FLOAT_SINGLE_DAY_ALERT_ROWS: Final[int] = 8800
_SHARE_FLOAT_FIELDS: Final[str] = (
    "ts_code,ann_date,float_date,float_share,float_ratio,holder_name,share_type"
)


def _fetch_share_float_window_bisect(
    worker: TushareClient,
    *,
    win_start: date,
    win_end: date,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """Fetch ``share_float`` range with recursive bisection on >= 5500-row cap."""
    part = worker.query(
        api_name="share_float",
        fields=_SHARE_FLOAT_FIELDS,
        start_date=win_start.strftime("%Y%m%d"),
        end_date=win_end.strftime("%Y%m%d"),
    )
    if win_start < win_end and part.height >= _SHARE_FLOAT_BISECT_THRESHOLD:
        mid = win_start + timedelta(days=(win_end - win_start).days // 2)
        left = _fetch_share_float_window_bisect(
            worker,
            win_start=win_start,
            win_end=mid,
            catalog_store=catalog_store,
        )
        right = _fetch_share_float_window_bisect(
            worker,
            win_start=mid + timedelta(days=1),
            win_end=win_end,
            catalog_store=catalog_store,
        )
        non_empty = [df for df in (left, right) if not df.is_empty()]
        return (
            pl.concat(non_empty, how="diagonal_relaxed")
            if non_empty
            else pl.DataFrame()
        )
    if win_start == win_end and part.height >= _SHARE_FLOAT_SINGLE_DAY_ALERT_ROWS:
        _LOGGER.warning(
            "share_float single-day query on %s returned %d rows (>= %d cap threshold)",
            win_start.isoformat(),
            part.height,
            _SHARE_FLOAT_SINGLE_DAY_ALERT_ROWS,
        )
        if catalog_store is not None:
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="corp_share_unlock_events",
                    trade_date=win_start,
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="SHARE_FLOAT_SINGLE_DAY_CAP_WARNING",
                    reason=(
                        f"share_float single-day response on {win_start.isoformat()} "
                        f"returned {part.height} rows "
                        f"(>= {_SHARE_FLOAT_SINGLE_DAY_ALERT_ROWS})"
                    ),
                    disposition="open",
                )
            )
    return part


def _collect_share_float_raw(
    *,
    client: TushareClient,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
    by_ann_date: bool,
    chunk_days: int,
) -> pl.DataFrame:
    """Query raw ``share_float`` parts either by announcement day or float window."""
    if by_ann_date:
        days = [
            start_date + timedelta(days=offset)
            for offset in range(max((end_date - start_date).days + 1, 0))
        ]

        def _query_one_ann_day(worker: TushareClient, day: date) -> pl.DataFrame:
            part = worker.query(
                api_name="share_float",
                fields=_SHARE_FLOAT_FIELDS,
                ann_date=day.strftime("%Y%m%d"),
            )
            if part.is_empty() or "ann_date" not in part.columns:
                return part
            return part.filter(_date_expr("ann_date") == day)

        parts = _query_each(client, days, _query_one_ann_day)
    else:
        step = max(1, int(chunk_days))
        windows: list[tuple[date, date]] = []
        cur = start_date
        while cur <= end_date:
            w_end = min(end_date, cur + timedelta(days=step - 1))
            windows.append((cur, w_end))
            cur = w_end + timedelta(days=1)

        def _query_one_float_window(
            worker: TushareClient, win: tuple[date, date]
        ) -> pl.DataFrame:
            part = _fetch_share_float_window_bisect(
                worker,
                win_start=win[0],
                win_end=win[1],
                catalog_store=catalog_store,
            )
            if part.is_empty() or "float_date" not in part.columns:
                return part
            return part.filter(_date_expr("float_date").is_between(win[0], win[1]))

        parts = _query_each(client, windows, _query_one_float_window)
    non_empty_parts = [part for part in parts if not part.is_empty()]
    return (
        pl.concat(non_empty_parts, how="diagonal_relaxed")
        if non_empty_parts
        else pl.DataFrame()
    )


@dataclass(frozen=True, slots=True)
class ShareFloatFetchOptions:
    """Chunking and announcement-date filter options for share-unlock fetches."""

    by_ann_date: bool = False
    chunk_days: int = 1
    max_ann_date: date | None = None


def fetch_smart_share_float_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
    options: ShareFloatFetchOptions | None = None,
) -> pl.DataFrame:
    """
    Fetch unlock events over ``[start_date, end_date]`` with cap bisection & scaling.

    Per ``local-214`` D3:
    - ``float_share`` is scaled from 万股 to 股 (``* 10_000.0``); ``float_ratio``
      from percentage points to decimal (``* 0.01``).
    - Multi-day range chunks (``chunk_days > 1``) automatically bisect recursively
      when a response hits ``>= 5500`` rows down to single day (recording an L3
      warning if a single day still reaches ``>= 8800`` rows).
    - Same-PK split rows on ``(instrument_id, ann_date, float_date, holder_name,
      share_type)`` are aggregated by summing ``float_share`` and ``float_ratio``.
    """
    opts = options or ShareFloatFetchOptions()
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or end_date < start_date:
        return empty_lake_frame("corp_share_unlock_events")
    raw = _collect_share_float_raw(
        client=client,
        catalog_store=catalog_store,
        start_date=start_date,
        end_date=end_date,
        by_ann_date=opts.by_ann_date,
        chunk_days=opts.chunk_days,
    )
    if raw.is_empty():
        return empty_lake_frame("corp_share_unlock_events")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("ann_date").alias("ann_date"),
            _date_expr("float_date").alias("unlock_date"),
        ).drop_nulls(subset=["ts_code", "ann_date", "unlock_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="corp_share_unlock_events",
    )
    if opts.max_ann_date is not None and not merged.is_empty():
        merged = merged.filter(pl.col("ann_date") <= opts.max_ann_date)
    if merged.is_empty():
        return empty_lake_frame("corp_share_unlock_events")
    shaped = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("ann_date").cast(pl.Date),
        pl.col("unlock_date").cast(pl.Date),
        _opt_float(merged, "float_share", 10_000.0).alias("unlock_shares"),
        _opt_float(merged, "float_ratio", 0.01).alias("unlock_share_ratio"),
        _opt_str(merged, "holder_name", "").alias("holder_name"),
        _opt_str(merged, "share_type", "").alias("share_type"),
    )
    pk_cols = [
        "instrument_id",
        "ticker",
        "ann_date",
        "unlock_date",
        "holder_name",
        "share_type",
    ]
    return (
        shaped.group_by(pk_cols, maintain_order=True)
        .agg(
            pl.when(pl.col("unlock_shares").is_not_null().any())
            .then(pl.col("unlock_shares").sum())
            .otherwise(None)
            .cast(pl.Float64)
            .alias("unlock_shares"),
            pl.when(pl.col("unlock_share_ratio").is_not_null().any())
            .then(pl.col("unlock_share_ratio").sum())
            .otherwise(None)
            .cast(pl.Float64)
            .alias("unlock_share_ratio"),
        )
        .select(
            "instrument_id",
            "ticker",
            "ann_date",
            "unlock_date",
            "unlock_shares",
            "unlock_share_ratio",
            "holder_name",
            "share_type",
        )
    )


def fetch_smart_repurchase_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """
    Fetch structured share repurchase events (``repurchase``).

    Per ``local-214`` D3:
    - Requests ``high_limit`` and ``low_limit`` alongside ``end_date``/``exp_date``.
    - Quarantines rows with upstream-corrupted future ``ann_date > end_date``,
      recording an L2/L3 ``REPURCHASE_FUTURE_ANN_DATE`` DQ anomaly.
    - Deduplicates on
      ``(instrument_id, ann_date, stage, cutoff_date, expiration_date)``.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("corp_repurchase_events")
    raw = _query_range_with_bisection(
        client,
        "repurchase",
        "ts_code,ann_date,end_date,exp_date,proc,vol,amount,high_limit,low_limit",
        start_date=start_date,
        end_date=end_date,
        propagate_permission=True,
    )
    if raw.is_empty():
        return empty_lake_frame("corp_repurchase_events")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("ann_date").alias("ann_date"),
            _date_expr("end_date").alias("cutoff_date"),
            _date_expr("exp_date").alias("expiration_date"),
        ).drop_nulls(subset=["ts_code", "ann_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="corp_repurchase_events",
    )
    if merged.is_empty():
        return empty_lake_frame("corp_repurchase_events")
    future_rows = merged.filter(pl.col("ann_date") > end_date)
    if not future_rows.is_empty():
        _LOGGER.warning(
            "Quarantining %d corp_repurchase_events row(s) with future ann_date > %s",
            future_rows.height,
            end_date.isoformat(),
        )
        if catalog_store is not None:
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="corp_repurchase_events",
                    trade_date=end_date,
                    severity="L2_QUARANTINE_ROW",
                    rule_code="REPURCHASE_FUTURE_ANN_DATE",
                    reason=(
                        f"Quarantined {future_rows.height} repurchase row(s) with "
                        f"ann_date > fetch_date ({end_date.isoformat()})"
                    ),
                    disposition="open",
                )
            )
        merged = merged.filter(pl.col("ann_date") <= end_date)
    if merged.is_empty():
        return empty_lake_frame("corp_repurchase_events")
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("ann_date").cast(pl.Date),
        pl.col("cutoff_date").cast(pl.Date),
        pl.col("expiration_date").cast(pl.Date),
        _opt_str(merged, "proc", "").alias("stage"),
        _opt_float(merged, "vol").alias("repurchased_shares"),
        _opt_float(merged, "amount").alias("amount"),
        _opt_float(merged, "high_limit").alias("max_price_limit"),
        _opt_float(merged, "low_limit").alias("min_price_limit"),
    ).unique(
        subset=[
            "instrument_id",
            "ann_date",
            "stage",
            "cutoff_date",
            "expiration_date",
        ],
        keep="last",
    )


_REF_DIVIDEND_FIELDS: Final[str] = (
    "ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,"
    "cash_div_tax,record_date,ex_date,pay_date,div_listdate,"
    "imp_ann_date,base_date,base_share,update_flag"
)
# local-208 D4(a): daily incremental fetch reads a rolling natural-day window
# of implementation announcement dates (imp_ann_date) so upcoming ex-dividend
# events enter the lake before ex_date and rescheduled events are replaced.
_DIVIDEND_IMP_LOOKBACK_DAYS: Final[int] = 30
# Kept for compatibility with callers inspecting historical window defaults.
_DIVIDEND_LOOKBACK_DAYS: Final[int] = _DIVIDEND_IMP_LOOKBACK_DAYS
_DIVIDEND_REREAD_DAYS: Final[int] = 3


def _shape_ref_dividend(
    raw: pl.DataFrame,
    inst_df: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """
    Align raw ``dividend`` rows to the 17-column / 10-PK lake schema (local-208 D1).

    - Normalizes legacy BSE codes (43/83/87 -> 920) via ``instrument_alias``
      before joining ``instrument_master`` (``local-209`` D1).
    - Retains all distinct upstream rows including stage rows (``div_proc`` as-is)
      and only drops rows missing core dates ``(ts_code, ann_date, ex_date)`` or
      exact 10-column PK duplicates.
    """
    if raw.is_empty():
        return empty_lake_frame("corp_dividend_events")
    working = raw
    if reference_store is not None:
        working, _ = _normalize_ts_codes_with_aliases(
            working,
            reference_store=reference_store,
            catalog_store=catalog_store,
            inst_df=inst_df,
            dataset_key="corp_dividend_events",
        )
    opt_date_cols = (
        ("imp_ann_date", "imp_ann_date"),
        ("period_end_date", "end_date"),
        ("base_date", "base_date"),
        ("record_date", "record_date"),
        ("pay_date", "pay_date"),
        ("share_listing_date", "div_listdate"),
    )
    date_exprs: list[pl.Expr] = [
        pl.col("ts_code").cast(pl.String),
        _date_expr("ann_date").alias("ann_date"),
        _date_expr("ex_date").alias("ex_date"),
    ]
    for dst_col, src_col in opt_date_cols:
        if src_col in working.columns:
            date_exprs.append(_date_expr(src_col).alias(dst_col))
        elif dst_col in working.columns:
            date_exprs.append(_date_expr(dst_col).alias(dst_col))
        else:
            date_exprs.append(pl.lit(None, dtype=pl.Date).alias(dst_col))
    merged = (
        working.with_columns(date_exprs)
        .drop_nulls(subset=["ts_code", "ann_date", "ex_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("corp_dividend_events")
    shaped = attach_dividend_terms_hash(
        merged.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("ts_code").cast(pl.String).alias("ticker"),
            pl.col("ann_date").cast(pl.Date),
            pl.col("imp_ann_date").cast(pl.Date),
            pl.col("ex_date").cast(pl.Date),
            pl.col("period_end_date").cast(pl.Date),
            pl.col("base_date").cast(pl.Date),
            pl.col("record_date").cast(pl.Date),
            pl.col("pay_date").cast(pl.Date),
            _opt_float(merged, "cash_div_tax").alias("cash_div_per_share_pretax"),
            _opt_float(merged, "stk_div").alias("stock_div_per_share"),
            _opt_float(merged, "stk_bo_rate").alias("bonus_share_ratio"),
            _opt_float(merged, "stk_co_rate").alias("transfer_share_ratio"),
            _opt_float(merged, "base_share", 10_000.0).alias("base_shares"),
            pl.col("share_listing_date").cast(pl.Date),
            _opt_str(merged, "div_proc", "").alias("stage"),
            _opt_str(merged, "update_flag").alias("update_flag"),
        )
    )
    return shaped.unique(
        subset=[
            "instrument_id",
            "ann_date",
            "imp_ann_date",
            "ex_date",
            "period_end_date",
            "base_date",
            "stage",
            "terms_hash",
        ],
        keep="last",
        maintain_order=True,
    )


def ref_dividend_window_start(
    catalog_store: LakeCatalogStore, target_date: date
) -> date:
    """
    First natural ``imp_ann_date`` the daily dividend fetch reads for ``target_date``.

    Decoupled from ``dataset_watermarks.latest_business_date`` (which lags during
    off-season months with zero dividends and caused runaway full-history rescans):
    anchors on a 30-day rolling natural window for reschedule coverage and extends
    further back only when the latest successful ``ingestion_runs.target_date``
    predates that rolling window.
    """
    rolling_start = target_date - timedelta(days=_DIVIDEND_IMP_LOOKBACK_DAYS - 1)
    last_success_target: date | None = None
    for run in catalog_store.list_ingestion_runs(
        dataset_key="corp_dividend_events", limit=50
    ):
        if (
            run.status in {"success", "degraded"}
            and run.target_date is not None
            and run.target_date < target_date
            and (last_success_target is None or run.target_date > last_success_target)
        ):
            last_success_target = run.target_date
    if last_success_target is not None:
        catchup_start = last_success_target + timedelta(days=1)
        return min(rolling_start, catchup_start)
    return rolling_start


def fetch_ref_dividend_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
    since: date | None = None,
) -> pl.DataFrame:
    """
    Fetch stock dividends announced for implementation in ``[since, target_date]``.

    Per ``local-208`` D4(a), daily incremental fetches query Tushare ``dividend``
    by ``imp_ann_date`` over natural days so upcoming ex-dividend events enter
    the lake before ``ex_date`` (powering 3-day ex-dividend alerts and Markets
    Calendar) while the partition writer replaces the fetched ``imp_ann_date``
    window to prevent rescheduled ghost rows.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("corp_dividend_events")
    window_start = (
        target_date - timedelta(days=_DIVIDEND_IMP_LOOKBACK_DAYS - 1)
        if since is None
        else min(since, target_date)
    )
    days = [
        window_start + timedelta(days=offset)
        for offset in range((target_date - window_start).days + 1)
    ]
    raw = _collect_daily_parts(
        client,
        "dividend",
        _REF_DIVIDEND_FIELDS,
        days,
        options=_DailyCollectOptions(
            date_param="imp_ann_date",
            check_single_date=False,
        ),
    )
    return _shape_ref_dividend(
        raw, inst_df, reference_store=reference_store, catalog_store=catalog_store
    )


def fetch_ref_dividend_history(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """
    Fetch every dividend that went ex in ``[start_date, end_date]``.

    Tushare ``dividend`` answers one ``ex_date`` per call, so the window is
    walked open day by open day: one call per session against one per stock,
    and every returned row is a dated event. Without a calendar the window
    would read as having no dividends, so it raises, and so does a failed day:
    the dataset never checkpoints with partial coverage.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("corp_dividend_events")
    days = reference_store.list_trading_days(start_date, end_date)
    if not days:
        raise LookupError(
            f"Trading calendar has no open day in [{start_date}, {end_date}]"
        )
    raw = _collect_daily_parts(
        client,
        "dividend",
        _REF_DIVIDEND_FIELDS,
        days,
        options=_DailyCollectOptions(
            date_param="ex_date",
            check_single_date=False,
        ),
    )
    return _shape_ref_dividend(
        raw, inst_df, reference_store=reference_store, catalog_store=catalog_store
    )


_INDEX_MEMBER_FIELDS: Final[str] = (
    "l1_code,l1_name,l2_code,l2_name,l3_code,l3_name,ts_code,in_date,out_date,is_new"
)


def _normalize_industry_half_open_boundaries(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Ensure seamless half-open ``[effective_from, effective_to)`` intervals.

    When Tushare ``out_date`` is the inclusive last day before an adjacent
    ``in_date`` (``effective_to + 1d == next_effective_from``), advance
    ``effective_to`` to ``next_effective_from`` so PIT queries never suffer a
    1-day gap on transition days.
    """
    if frame.is_empty():
        return frame
    ordered = frame.sort(["instrument_id", "effective_from", "l3_code"])
    next_from = pl.col("effective_from").shift(-1).over("instrument_id")
    return ordered.with_columns(
        pl.when(
            pl.col("effective_to").is_not_null()
            & next_from.is_not_null()
            & ((pl.col("effective_to") + pl.duration(days=1)) == next_from)
        )
        .then(next_from)
        .otherwise(pl.col("effective_to"))
        .cast(pl.Date)
        .alias("effective_to")
    )


def fetch_ref_industry_member(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """
    Fetch full historical + current SW L1/L2/L3 industry membership (PIT half-open).

    Per ``local-214`` D3:
    - Uses ``client.query`` directly (relying on built-in offset pagination
      instead of a redundant manual ``while`` loop).
    - Preserves full ``l1_*``, ``l2_*``, ``l3_*``, and ``is_new`` columns.
    - Sorts ``effective_to.is_null()`` descending before PK deduplication on
      ``(instrument_id, l3_code, effective_from)`` so active records win.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("ref_industry_membership_intervals")
    parts: list[pl.DataFrame] = []
    for flag in ("Y", "N"):
        page = client.query(
            api_name="index_member_all",
            fields=_INDEX_MEMBER_FIELDS,
            is_new=flag,
        )
        if not page.is_empty():
            if "is_new" not in page.columns:
                page = page.with_columns(pl.lit(flag, dtype=pl.String).alias("is_new"))
            parts.append(page)
    if not parts:
        return empty_lake_frame("ref_industry_membership_intervals")
    raw = pl.concat(parts, how="diagonal_relaxed")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("in_date").alias("effective_from"),
            _date_expr("out_date").alias("effective_to"),
        ).drop_nulls(subset=["ts_code", "effective_from"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="ref_industry_membership_intervals",
    )
    if merged.is_empty():
        return empty_lake_frame("ref_industry_membership_intervals")
    l1_code = _opt_str(merged, "l1_code", "UNKNOWN")
    l1_name = _opt_str(merged, "l1_name", "未分类")
    l2_code = _opt_str(merged, "l2_code")
    l2_name = _opt_str(merged, "l2_name")
    l3_code = (
        pl.coalesce(_opt_str(merged, "l3_code"), l1_code)
        if "l3_code" in merged.columns
        else l1_code
    )
    l3_name = (
        pl.coalesce(_opt_str(merged, "l3_name"), l1_name)
        if "l3_name" in merged.columns
        else l1_name
    )
    is_new_raw = _opt_str(merged, "is_new").str.strip_chars().str.to_uppercase()
    is_new_bool = (
        pl.when(is_new_raw == "Y")
        .then(pl.lit(True, dtype=pl.Boolean))
        .when(is_new_raw == "N")
        .then(pl.lit(False, dtype=pl.Boolean))
        .otherwise(pl.lit(None, dtype=pl.Boolean))
    )
    shaped = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        l1_code.alias("industry_code"),
        l1_name.alias("industry_name"),
        l1_code.alias("l1_code"),
        l1_name.alias("l1_name"),
        l2_code.alias("l2_code"),
        l2_name.alias("l2_name"),
        l3_code.alias("l3_code"),
        l3_name.alias("l3_name"),
        is_new_bool.alias("is_new"),
        pl.col("effective_from").cast(pl.Date),
        pl.col("effective_to").cast(pl.Date),
    )
    deduped = (
        shaped.with_columns(pl.col("effective_to").is_null().alias("_is_active_member"))
        .sort(
            ["instrument_id", "l3_code", "effective_from", "_is_active_member"],
            descending=[False, False, False, True],
        )
        .unique(
            subset=["instrument_id", "l3_code", "effective_from"],
            keep="first",
            maintain_order=True,
        )
        .drop("_is_active_member")
    )
    return _normalize_industry_half_open_boundaries(deduped)


def _shape_ths_sector_moneyflow_frame(raw: pl.DataFrame) -> pl.DataFrame:
    if raw.is_empty():
        return empty_lake_frame("idx_ths_sector_moneyflow_daily")
    return raw.select(
        pl.col("trade_date").cast(pl.Date),
        _opt_str(raw, "ts_code").alias("sector_code"),
        _opt_str(raw, "industry").alias("sector_name"),
        _opt_str(raw, "lead_stock").alias("lead_stock"),
        _opt_float(raw, "pct_change").alias("change_rate"),
        _opt_int(raw, "company_num").alias("constituent_count"),
        _opt_float(raw, "net_buy_amount").alias("net_buy_amount"),
        _opt_float(raw, "net_sell_amount").alias("net_sell_amount"),
        _opt_float(raw, "net_amount").alias("net_amount"),
    ).drop_nulls(subset=["trade_date", "sector_code"])


def fetch_smart_industry_flow_day(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    target_date: date,
) -> pl.DataFrame:
    """Fetch daily THS industry capital flow."""
    adapter = SmartMoneyV2TushareAdapter(settings=settings, _client=client)
    raw = adapter.fetch_industry_flow_ths(trade_date=target_date.strftime("%Y%m%d"))
    return _shape_ths_sector_moneyflow_frame(raw)


def fetch_smart_industry_flow_dates(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch THS industry capital flow across ``trade_dates`` via 2-way fan-out."""
    if not trade_dates:
        return empty_lake_frame("idx_ths_sector_moneyflow_daily")
    parts = [
        part
        for part in _query_each(
            client,
            list(trade_dates),
            lambda worker, day: fetch_smart_industry_flow_day(
                settings=settings, client=worker, target_date=day
            ),
        )
        if not part.is_empty()
    ]
    if not parts:
        return empty_lake_frame("idx_ths_sector_moneyflow_daily")
    return pl.concat(parts, how="diagonal_relaxed").unique(
        subset=["sector_code", "trade_date"], keep="last"
    )


_HOLDER_NUMBER_MAX_SILENT_NULL_RATIO: Final[float] = 0.02


def _filter_required_columns(
    frame: pl.DataFrame,
    required_cols: tuple[str, ...],
    *,
    finite_cols: tuple[str, ...] = (),
) -> tuple[pl.DataFrame, int]:
    checks: list[pl.Expr] = []
    for col in required_cols:
        if col not in frame.columns:
            checks.append(pl.lit(False))
        elif col in finite_cols:
            checks.append(pl.col(col).is_not_null() & pl.col(col).is_finite())
        else:
            checks.append(pl.col(col).is_not_null())
    valid_mask = pl.all_horizontal(checks)
    cleaned = frame.filter(valid_mask)
    return cleaned, frame.height - cleaned.height


def _normalize_trade_direction_expr(df: pl.DataFrame) -> pl.Expr:
    src_col = (
        "trade_direction"
        if "trade_direction" in df.columns
        else ("in_de" if "in_de" in df.columns else None)
    )
    if src_col is None:
        return pl.lit(None, dtype=pl.String).alias("trade_direction")
    norm = pl.col(src_col).cast(pl.String).str.strip_chars().str.to_uppercase()
    return (
        pl.when(norm.is_in(["IN", "INCREASE"]))
        .then(pl.lit("increase", dtype=pl.String))
        .when(norm.is_in(["DE", "DECREASE"]))
        .then(pl.lit("decrease", dtype=pl.String))
        .otherwise(None)
        .alias("trade_direction")
    )


def _clean_smart_holder_frame(
    joined: pl.DataFrame,
    *,
    dataset_key: str,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
) -> pl.DataFrame:
    if dataset_key == "corp_insider_trade_events":
        shaped = joined.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("ts_code").cast(pl.String).alias("ticker"),
            pl.col("ann_date").cast(pl.Date),
            _opt_str(joined, "holder_name").alias("holder_name"),
            _opt_str(joined, "holder_type").alias("holder_type"),
            _normalize_trade_direction_expr(joined),
            _opt_float(joined, "change_vol").alias("change_shares"),
            _opt_float(joined, "change_ratio").alias("change_ratio"),
            _opt_float(joined, "after_share").alias("post_trade_shares"),
            _opt_float(joined, "after_ratio").alias("post_trade_holding_ratio"),
            _opt_float(joined, "avg_price").alias("avg_price"),
            _opt_float(joined, "total_share").alias("total_shares"),
            _opt_date(joined, "begin_date").alias("begin_date"),
            _opt_date(joined, "close_date").alias("close_date"),
            _opt_str(joined, "cur_stage").alias("disclosure_stage"),
        )
        required_pk = (
            "instrument_id",
            "ann_date",
            "holder_name",
            "trade_direction",
            "close_date",
        )
        cleaned, dropped_count = _filter_required_columns(shaped, required_pk)
        if dropped_count > 0:
            _LOGGER.warning(
                "Dropped %d corp_insider_trade_events rows missing PK columns %s",
                dropped_count,
                required_pk,
            )
            if catalog_store is not None:
                catalog_store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="HOLDER_TRADE_MISSING_PK_DROPPED",
                        reason=(
                            f"Dropped {dropped_count} corp_insider_trade_events rows "
                            f"missing required primary key fields {required_pk}"
                        ),
                    )
                )
        if cleaned.is_empty():
            return empty_lake_frame(dataset_key)
        # Only drop verbatim full-row duplicates (same-page upstream echoes);
        # never collapse distinct events on a narrower key.
        return cleaned.unique(maintain_order=True)
    if dataset_key == "corp_holder_count_events":
        required_cols = ("instrument_id", "ann_date", "end_date", "holder_num")
        cleaned, dropped_count = _filter_required_columns(
            joined, required_cols, finite_cols=("holder_num",)
        )
        if dropped_count > 0:
            drop_ratio = dropped_count / joined.height
            _LOGGER.warning(
                "Dropped %d/%d (%.2f%%) corp_holder_count_events rows missing %s",
                dropped_count,
                joined.height,
                drop_ratio * 100.0,
                required_cols,
            )
            if (
                cleaned.is_empty() or drop_ratio > _HOLDER_NUMBER_MAX_SILENT_NULL_RATIO
            ) and catalog_store is not None:
                catalog_store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="HOLDER_NUMBER_EXCESSIVE_NULL_DROPPED",
                        reason=(
                            f"Dropped {dropped_count}/{joined.height} "
                            f"({drop_ratio:.1%}) corp_holder_count_events rows "
                            f"missing required columns {required_cols}"
                        ),
                    )
                )
        if cleaned.is_empty():
            return empty_lake_frame(dataset_key)
        return cleaned.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("ts_code").cast(pl.String).alias("ticker"),
            pl.col("ann_date").cast(pl.Date),
            pl.col("end_date").cast(pl.Date).alias("record_date"),
            pl.col("holder_num")
            .cast(pl.Float64)
            .round(0)
            .cast(pl.Int64)
            .alias("holder_count"),
        ).unique(
            subset=["instrument_id", "ann_date", "record_date"],
            keep="last",
            maintain_order=True,
        )
    return joined


def fetch_smart_holder_window(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
    kind: str,
    lookback_days: int = 7,
) -> pl.DataFrame:
    """Fetch holder number or holder trade disclosures over a short lookback window."""
    dataset_key = (
        "corp_holder_count_events" if kind == "number" else "corp_insider_trade_events"
    )
    adapter = SmartMoneyV2TushareAdapter(settings=settings, _client=client)
    win_start = target_date - timedelta(days=lookback_days)
    api_name = "stk_holdernumber" if kind == "number" else "stk_holdertrade"
    cap = DEFAULT_PROVIDER_PAGE_CAPS.get(
        api_name, DEFAULT_PROVIDER_PAGE_CAPS["default"]
    )

    def _fetch_slice(s: date, e: date) -> pl.DataFrame:
        c_start = s.strftime("%Y%m%d")
        c_end = e.strftime("%Y%m%d")
        return (
            adapter.fetch_holder_number(start_date=c_start, end_date=c_end)
            if kind == "number"
            else adapter.fetch_holder_trade(start_date=c_start, end_date=c_end)
        )

    raw = fetch_with_bisection_guard(
        _fetch_slice,
        start_date=win_start,
        end_date=target_date,
        page_cap=cap,
    )
    if raw.is_empty() or "ts_code" not in raw.columns:
        return empty_lake_frame(dataset_key)
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame(dataset_key)
    normalized, _ = _normalize_ts_codes_with_aliases(
        raw,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key=dataset_key,
    )
    joined = normalized.join(inst_df, on="ts_code", how="inner")
    if joined.is_empty():
        return empty_lake_frame(dataset_key)
    return _clean_smart_holder_frame(
        joined,
        dataset_key=dataset_key,
        catalog_store=catalog_store,
        target_date=target_date,
    )
