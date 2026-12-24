"""Shared Tushare pagination, alias resolution, coverage & type helpers."""

from __future__ import annotations

import threading
import weakref
from collections.abc import (
    Callable,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from datetime import (
    date,
    timedelta,
)
from typing import Final, Protocol, runtime_checkable

import polars as pl
from ditto_kernel.reference import (
    FuturesProductRow,
    InstrumentMasterRow,
    ReferenceReaderPort,
    TaxonomySectorRow,
)

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
from ditto_data.errors.network import (
    DataSourceError,
    NetworkError,
    OffsetLimitExceededError,
    PaginationCorruptionError,
    SourceAuthenticationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.ingestion.guards import (
    DEFAULT_PROVIDER_PAGE_CAPS,
    EmptySuspectError,
)
from ditto_data.lake.price_limits import BSE_LAUNCH_DATE
from ditto_data.reference.store import InstrumentRegistrationSpec
from ditto_data.sources.tushare.adapters.guards import assert_single_trade_date
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error
from ditto_data.sources.tushare.utils.pagination import supports_offset_pagination

__all__ = [
    "assert_exchange_coverage",
    "resolve_equity_instrument_ids",
]


from ditto_platform.foundation import failure_detail, logger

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
            logger.warning(
                "Unmapped ts_code rows dropped after alias normalization",
                event="ingestion_unmapped_ts_codes_dropped",
                dataset_key=dataset_key,
                dropped_row_count=non_b_rows,
                code_count=len(non_b_codes),
                sample=sample,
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


def _active_codes_for_exchange(
    rows: Sequence[InstrumentMasterRow],
    day: date,
    *,
    require_list_date: bool,
    excluded: set[str],
) -> set[str]:
    return {
        r.ts_code.strip().upper()
        for r in rows
        if (
            (r.list_date is not None and r.list_date <= day)
            if require_list_date
            else r.is_active
        )
        and (r.delist_date is None or r.delist_date > day)
    } - excluded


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
    has_iid = "instrument_id" in frame.columns
    if (
        frame.is_empty()
        or "trade_date" not in frame.columns
        or (code_col is None and not has_iid)
    ):
        return
    master_rows = reference_store.list_instruments(asset_class=asset_class)
    if not master_rows:
        return
    id_to_code = {r.instrument_id: r.ts_code.strip().upper() for r in master_rows}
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
        if code_col is not None:
            returned_codes = {
                str(code).strip().upper()
                for code in day_frame.get_column(code_col).drop_nulls().to_list()
            }
        else:
            returned_codes = {
                mapped
                for raw_id in day_frame.get_column("instrument_id")
                .drop_nulls()
                .to_list()
                if (mapped := id_to_code.get(int(raw_id))) is not None
            }
        excluded = (
            excluded_codes_by_date.get(day, set())
            if excluded_codes_by_date is not None
            else set()
        )
        # Beijing Stock Exchange opened on 2021-11-15; pre-launch NEEQ Select
        # Tier stocks carry BSE master metadata but lacked BSE exchange feeds.
        exchanges_for_day = (
            _CANONICAL_EXCHANGES if day >= BSE_LAUNCH_DATE else ("SSE", "SZSE")
        )
        active_by_ex = {
            ex: _active_codes_for_exchange(
                by_exchange[ex],
                day,
                require_list_date=has_dated_rows[ex],
                excluded=excluded,
            )
            for ex in exchanges_for_day
        }
        total_active = sum(len(codes) for codes in active_by_ex.values())

        for ex, active in active_by_ex.items():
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
        logger.warning(
            "Tushare offset echo probe failed",
            event="tushare_offset_echo_probe_failed",
            api_name=api_name,
            start_date=str(start_date),
            end_date=str(end_date),
            error=failure_detail(exc),
        )
        return False
    with _OFFSET_ECHO_LOCK:
        _OFFSET_ECHO_CACHE.setdefault(client, {})[api_name] = echoed
    return echoed


def _is_offset_validation_error(exc: Exception) -> bool:
    """Return True when Tushare rejects deep ``offset`` via parameter validation."""
    if isinstance(exc, OffsetLimitExceededError):
        return True
    if not isinstance(exc, SourceFetchError) or is_permission_denied_error(exc):
        return False
    msg = str(exc)
    msg_lower = msg.casefold()
    if "offset" not in msg_lower:
        return False
    details = getattr(exc, "details", None)
    if (
        isinstance(details, Mapping)
        and details.get("failure_code") == "SOURCE_PARAMETER_ERROR"
    ):
        return True
    return (
        "参数校验失败" in msg
        or "invalid" in msg_lower
        or "limit" in msg_lower
        or "range" in msg_lower
    )


def _is_timeout_range_error(exc: Exception) -> bool:
    """Return True when a range query failed due to an upstream timeout."""
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, NetworkError):
        return bool(exc.timeout)
    if not isinstance(exc, SourceFetchError) or is_permission_denied_error(exc):
        return False
    details = getattr(exc, "details", None)
    if isinstance(details, Mapping) and details.get("failure_code") == "SOURCE_TIMEOUT":
        return True
    msg = str(exc)
    return "超时" in msg or "timeout" in msg.casefold()


def _iter_exception_chain(exc: BaseException) -> list[BaseException]:
    """Return ``exc`` followed by its ``__cause__`` chain without cycles."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__
    return chain


def _is_bisectable_range_error(exc: Exception) -> bool:
    """Return True for range-query failures recoverable by splitting the window."""
    chain = _iter_exception_chain(exc)
    for item in chain:
        if isinstance(item, (SourceAuthenticationError, SourceRateLimitError)):
            return False
        if isinstance(item, Exception) and is_permission_denied_error(item):
            return False
    return any(
        isinstance(item, Exception)
        and (
            isinstance(item, PaginationCorruptionError)
            or _is_offset_validation_error(item)
            or _is_timeout_range_error(item)
        )
        for item in chain
    )


def _split_date_windows(
    start_date: date,
    end_date: date,
    max_window_days: int,
) -> list[tuple[date, date]]:
    """Split ``[start_date, end_date]`` into contiguous bounded date windows."""
    step = max(1, int(max_window_days))
    windows: list[tuple[date, date]] = []
    cur = start_date
    while cur <= end_date:
        w_end = min(end_date, cur + timedelta(days=step - 1))
        windows.append((cur, w_end))
        cur = w_end + timedelta(days=1)
    return windows


def _concat_non_empty_parts(parts: Sequence[pl.DataFrame]) -> pl.DataFrame:
    non_empty = [part for part in parts if not part.is_empty()]
    if not non_empty:
        return parts[-1] if parts else pl.DataFrame()
    if len(non_empty) == 1:
        return non_empty[0]
    return pl.concat(non_empty, how="diagonal_relaxed").unique(maintain_order=True)


def _bisect_date_range(
    fetch_range: Callable[[date, date], pl.DataFrame],
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    mid = start_date + timedelta(days=(end_date - start_date).days // 2)
    left = fetch_range(start_date, mid)
    right = fetch_range(mid + timedelta(days=1), end_date)
    return _concat_non_empty_parts((left, right))


def _try_direct_tushare_range(
    client: TushareClient,
    api_name: str,
    fields: str,
    *,
    start_date: date,
    end_date: date,
    extra: dict[str, str],
) -> pl.DataFrame | None:
    """
    Attempt direct offset-paginated ``TushareClient.query`` on one window.

    Returns ``None`` only when ``api_name`` is already cached as echoing
    ``offset=1`` (handing off to page-cap bisection). On multi-day
    ``PaginationCorruptionError``, ``offset`` validation errors, or timeouts,
    bisects immediately without re-running the failing full window.
    """
    with _OFFSET_ECHO_LOCK:
        known_echo = _OFFSET_ECHO_CACHE.get(client, {}).get(api_name, False)
    if known_echo:
        return None
    try:
        return client.query(
            api_name=api_name,
            fields=fields,
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
            **extra,
        )
    except PaginationCorruptionError as exc:
        if start_date >= end_date:
            raise
        echoed = _endpoint_echoes_offset(
            client,
            api_name,
            fields,
            start_date=start_date,
            end_date=end_date,
            extra=extra,
        )
        logger.warning(
            "Tushare pagination corruption detected; bisecting window",
            event="tushare_pagination_corruption_bisected",
            api_name=api_name,
            start_date=str(start_date),
            end_date=str(end_date),
            offset_echo=echoed,
            error=failure_detail(exc),
        )
        return _bisect_date_range(
            lambda s, e: _query_range_with_bisection(
                client,
                api_name,
                fields,
                start_date=s,
                end_date=e,
                extra_params=extra,
            ),
            start_date,
            end_date,
        )
    except (SourceFetchError, NetworkError, TimeoutError) as exc:
        if start_date >= end_date or not _is_bisectable_range_error(exc):
            raise
        logger.warning(
            "Tushare range query failed; bisecting window",
            event="tushare_range_bisected",
            api_name=api_name,
            start_date=str(start_date),
            end_date=str(end_date),
            error_type=type(exc).__name__,
            error=failure_detail(exc),
        )
        return _bisect_date_range(
            lambda s, e: _query_range_with_bisection(
                client,
                api_name,
                fields,
                start_date=s,
                end_date=e,
                extra_params=extra,
            ),
            start_date,
            end_date,
        )


def _query_range_with_bisection(
    client: TushareClient,
    api_name: str,
    fields: str,
    *,
    start_date: date,
    end_date: date,
    extra_params: dict[str, str] | None = None,
    max_window_days: int | None = None,
) -> pl.DataFrame:
    """
    Fetch a date-range Tushare endpoint with proactive window slicing and bisection.

    Per ``local-215`` D3.2 and ``local-220``:
    - When ``max_window_days`` is provided and the span exceeds it, proactively
      splits into contiguous sub-windows so most requests fit in a single page
      (avoiding Tushare's undocumented ``offset <= 100,000`` cap, slow scans,
      and unstable-sort cross-page retries).
    - Direct ``client.query`` is used for offset-paginated endpoints on
      ``TushareClient``; if a window still hits ``offset`` parameter validation,
      timeouts, or ``PaginationCorruptionError``, it recursively bisects down
      to a single day before failing closed.
    """
    if (
        max_window_days is not None
        and start_date < end_date
        and (end_date - start_date).days + 1 > max_window_days
    ):
        windows = _split_date_windows(start_date, end_date, max_window_days)
        return _concat_non_empty_parts(
            _query_each(
                client,
                windows,
                lambda worker, win: _query_range_with_bisection(
                    worker,
                    api_name,
                    fields,
                    start_date=win[0],
                    end_date=win[1],
                    extra_params=extra_params,
                ),
            )
        )

    extra = extra_params or {}
    if isinstance(client, TushareClient) and supports_offset_pagination(api_name):
        direct = _try_direct_tushare_range(
            client,
            api_name,
            fields,
            start_date=start_date,
            end_date=end_date,
            extra=extra,
        )
        if direct is not None:
            return direct

    cap = DEFAULT_PROVIDER_PAGE_CAPS.get(
        api_name, DEFAULT_PROVIDER_PAGE_CAPS["default"]
    )

    def _fetch_guarded(win_start: date, win_end: date) -> pl.DataFrame:
        try:
            frame = client.query(
                api_name=api_name,
                fields=fields,
                start_date=win_start.strftime("%Y%m%d"),
                end_date=win_end.strftime("%Y%m%d"),
                **extra,
            )
        except (
            PaginationCorruptionError,
            SourceFetchError,
            NetworkError,
            TimeoutError,
        ) as exc:
            if win_start >= win_end or not _is_bisectable_range_error(exc):
                raise
            return _bisect_date_range(_fetch_guarded, win_start, win_end)
        if frame.height < cap:
            return frame
        if win_start >= win_end:
            logger.warning(
                "Single-day fetch reached page cap",
                event="tushare_single_day_page_cap",
                api_name=api_name,
                trade_date=win_start.isoformat(),
                page_cap=cap,
                row_count=frame.height,
            )
            return frame
        return _bisect_date_range(_fetch_guarded, win_start, win_end)

    return _fetch_guarded(start_date, end_date)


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
                    logger.warning(
                        "Auxiliary endpoint permission denied; L3 degradation recorded",
                        event="ingestion_auxiliary_permission_denied",
                        api_name=api_name,
                        trade_date=day.isoformat(),
                        error=failure_detail(exc),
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


_SPARSE_DAILY_RANGE_MIN_DAYS: Final[int] = 5


def _collect_sparse_daily_range(
    client: TushareClient,
    api_name: str,
    fields: str,
    trade_dates: Sequence[date],
    *,
    max_window_days: int,
    options: _DailyCollectOptions | None = None,
) -> pl.DataFrame:
    """
    Collect a sparse daily endpoint via date-range windows on multi-day backfills.

    For short spans (``<= 5`` trade dates, e.g. daily waves and small catch-up),
    delegates to ``_collect_daily_parts`` to preserve single-date verification
    and per-day semantics. For longer spans, slices ``[min, max]`` into
    ``max_window_days`` chunks fanned out across ``client.query_each`` lanes
    with automatic bisection, then filters strictly to ``trade_dates``.
    """
    if not trade_dates:
        return pl.DataFrame()
    if len(trade_dates) <= _SPARSE_DAILY_RANGE_MIN_DAYS or max_window_days <= 1:
        return _collect_daily_parts(
            client, api_name, fields, trade_dates, options=options
        )
    opts = options or _DailyCollectOptions()
    ds_label = opts.dataset_key or api_name
    min_day = min(trade_dates)
    max_day = max(trade_dates)
    try:
        raw = _query_range_with_bisection(
            client,
            api_name,
            fields,
            start_date=min_day,
            end_date=max_day,
            max_window_days=max_window_days,
        )
    except Exception as exc:
        if opts.auxiliary_permission_degradable and is_permission_denied_error(exc):
            logger.warning(
                "Auxiliary endpoint permission denied on range; L3 degradation",
                event="ingestion_auxiliary_permission_denied",
                api_name=api_name,
                start_date=min_day.isoformat(),
                end_date=max_day.isoformat(),
                error=failure_detail(exc),
            )
            if opts.catalog_store is not None:
                opts.catalog_store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=ds_label,
                        trade_date=max_day,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="AUXILIARY_PERMISSION_DEGRADED",
                        reason=f"{api_name} permission denied: {exc}",
                        disposition="open",
                    )
                )
            return pl.DataFrame()
        raise
    if raw.is_empty() or opts.date_param not in raw.columns:
        return raw
    allowed = list(dict.fromkeys(trade_dates))
    return raw.filter(_date_expr(opts.date_param).is_in(allowed))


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


def _is_open_session_or_weekday(
    reference_store: ReferenceReaderPort | None,
    day: date,
) -> bool:
    """Honor recorded calendar sessions first; fall back to Mon-Fri if unrecorded."""
    if reference_store is not None:
        try:
            return reference_store.is_trading_day(day)
        except LookupError:
            pass
    return day.weekday() < _WEEKDAY_SATURDAY


def _offset_trading_days_or_weekdays(
    reference_store: ReferenceReaderPort | None,
    base_day: date,
    lag_days: int,
) -> date:
    """Shift ``base_day`` by ``lag_days`` trading days (holiday-aware fallback)."""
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
        if _is_open_session_or_weekday(reference_store, cur):
            remaining -= 1
    return cur


def _next_trading_day_or_weekday(
    reference_store: ReferenceReaderPort | None,
    base_day: date,
) -> date:
    """First trading day strictly after ``base_day`` (holiday-aware fallback)."""
    if reference_store is not None:
        try:
            return reference_store.next_trading_day(base_day)
        except LookupError:
            pass
    cur = base_day + timedelta(days=1)
    while not _is_open_session_or_weekday(reference_store, cur):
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


@runtime_checkable
class _InstrumentRegistrarPort(Protocol):
    def register_instruments(
        self, specs: Iterable[InstrumentRegistrationSpec]
    ) -> Mapping[str, int]: ...


@runtime_checkable
class _TaxonomySectorWriterPort(Protocol):
    def upsert_taxonomy_sectors(self, rows: Sequence[TaxonomySectorRow]) -> int: ...


@runtime_checkable
class _FuturesProductWriterPort(Protocol):
    def upsert_futures_products(self, rows: Sequence[FuturesProductRow]) -> int: ...


def _resolve_or_register_instruments(
    reference_store: ReferenceReaderPort | None,
    specs: Sequence[InstrumentRegistrationSpec],
) -> dict[str, int]:
    """Resolve ``vendor_code -> instrument_id``, auto-registering missing ones."""
    if reference_store is None or not specs:
        return {}
    resolved: dict[str, int] = {}
    missing: list[InstrumentRegistrationSpec] = []
    seen: set[str] = set()
    for spec in specs:
        code = spec.vendor_code.strip()
        if not code or code in seen:
            continue
        seen.add(code)
        existing = reference_store.resolve_instrument_id(code)
        if existing is not None:
            resolved[code] = existing
        else:
            missing.append(spec)
    if missing and isinstance(reference_store, _InstrumentRegistrarPort):
        assigned = reference_store.register_instruments(missing)
        for code, iid in assigned.items():
            resolved[str(code)] = int(iid)
    return resolved


def _attach_available_date_next_open(
    frame: pl.DataFrame,
    *,
    date_col: str,
    reference_store: ReferenceReaderPort | None,
    alias: str = "available_date",
) -> pl.DataFrame:
    """Attach non-null ``available_date`` via ``first_trading_day_strictly_after``."""
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(alias))
    unique_days = [
        d
        for d in frame.get_column(date_col).drop_nulls().unique().to_list()
        if isinstance(d, date)
    ]
    if not unique_days:
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(alias))
    lookup = pl.DataFrame(
        {
            date_col: unique_days,
            alias: [
                _next_trading_day_or_weekday(reference_store, d) for d in unique_days
            ],
        },
        schema={date_col: pl.Date, alias: pl.Date},
    )
    base = frame.drop(alias) if alias in frame.columns else frame
    return base.join(lookup, on=date_col, how="left")


def _attach_available_date_offset(
    frame: pl.DataFrame,
    *,
    date_col: str,
    offset_days: int,
    reference_store: ReferenceReaderPort | None,
    alias: str = "available_date",
) -> pl.DataFrame:
    """Attach non-null ``available_date = offset_trading_days(date_col, offset)``."""
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(alias))
    unique_days = [
        d
        for d in frame.get_column(date_col).drop_nulls().unique().to_list()
        if isinstance(d, date)
    ]
    if not unique_days:
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(alias))
    lookup = pl.DataFrame(
        {
            date_col: unique_days,
            alias: [
                _offset_trading_days_or_weekdays(reference_store, d, offset_days)
                for d in unique_days
            ],
        },
        schema={date_col: pl.Date, alias: pl.Date},
    )
    base = frame.drop(alias) if alias in frame.columns else frame
    return base.join(lookup, on=date_col, how="left")


def _enforce_positive_ohlc_envelope(frame: pl.DataFrame) -> pl.DataFrame:
    """Drop non-finite/non-positive ``close`` rows and clamp OHLC bounds."""
    if frame.is_empty():
        return frame
    valid = frame.filter(
        pl.col("close").is_not_null()
        & pl.col("close").is_finite()
        & (pl.col("close") > 0.0)
    )
    if valid.is_empty():
        return valid
    open_c = (
        pl.when(
            pl.col("open").is_not_null()
            & pl.col("open").is_finite()
            & (pl.col("open") > 0.0)
        )
        .then(pl.col("open"))
        .otherwise(pl.col("close"))
    )
    high_c = (
        pl.when(
            pl.col("high").is_not_null()
            & pl.col("high").is_finite()
            & (pl.col("high") > 0.0)
        )
        .then(pl.col("high"))
        .otherwise(pl.col("close"))
    )
    low_c = (
        pl.when(
            pl.col("low").is_not_null()
            & pl.col("low").is_finite()
            & (pl.col("low") > 0.0)
        )
        .then(pl.col("low"))
        .otherwise(pl.col("close"))
    )
    return valid.with_columns(
        open_c.alias("open"),
        pl.max_horizontal(high_c, open_c, pl.col("close")).alias("high"),
        pl.min_horizontal(low_c, open_c, pl.col("close")).alias("low"),
    )
