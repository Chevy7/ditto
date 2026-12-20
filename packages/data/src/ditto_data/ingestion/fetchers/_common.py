"""Shared Tushare pagination, alias resolution, coverage & type helpers."""

from __future__ import annotations

import logging
import threading
import weakref
from collections.abc import (
    Callable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from datetime import (
    date,
    timedelta,
)
from typing import Final

import polars as pl
from ditto_kernel.reference import (
    InstrumentMasterRow,
    ReferenceReaderPort,
)

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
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
from ditto_data.sources.tushare.adapters.guards import assert_single_trade_date
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error
from ditto_data.sources.tushare.utils.pagination import supports_offset_pagination

__all__ = [
    "assert_exchange_coverage",
    "resolve_equity_instrument_ids",
]


_LOGGER: Final = logging.getLogger(__name__)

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


_PCT_TO_DECIMAL: Final[float] = 0.01

_LOTS_TO_SHARES: Final[float] = 100.0

_THOUSANDS_TO_YUAN: Final[float] = 1000.0


def _null_preserving_sum(col_name: str, alias: str) -> pl.Expr:
    return (
        pl.when(pl.col(col_name).is_not_null().any())
        .then(pl.col(col_name).sum())
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias(alias)
    )
