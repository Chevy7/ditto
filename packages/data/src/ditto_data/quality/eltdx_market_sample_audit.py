"""
Weekly ``eltdx`` market quote & active-count sample auditing (``local-215`` T3.4).

Zero-Tushare-quota bypass verification comparing recent 5-day ``close`` /
``pre_close`` / ``volume`` of priority (held + watchlist) and sampled active
A-shares plus whole-market active count against ``eltdx``, logging any
discrepancies into ``dq_anomalies``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Protocol, runtime_checkable

import polars as pl
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.quality.protocols import ReferenceCodeLookupProtocol

__all__ = [
    "EldtxDailyBarProtocol",
    "EldtxMarketAuditProtocol",
    "EldtxMarketStatProtocol",
    "MarketQuoteMismatch",
    "MarketSampleAuditOptions",
    "MarketSampleAuditReport",
    "audit_market_sample_with_eltdx",
]

_DEFAULT_SAMPLE_SIZE: Final[int] = 50
_DEFAULT_LOOKBACK_BARS: Final[int] = 5
_DEFAULT_PRICE_TOL: Final[float] = 0.005
_DEFAULT_VOLUME_TOL: Final[float] = 0.05
_DEFAULT_ACTIVE_COUNT_TOL: Final[float] = 0.05
_RECENT_PARTITION_TAIL: Final[int] = 2


@runtime_checkable
class EldtxDailyBarProtocol(Protocol):
    """Structural protocol for one ``eltdx`` unadjusted daily OHLCV bar."""

    @property
    def ts_code(self) -> str:
        """Canonical symbol code."""
        ...

    @property
    def trade_date(self) -> date:
        """Trading session date."""
        ...

    @property
    def close(self) -> float:
        """Unadjusted close price."""
        ...

    @property
    def volume_shares(self) -> float:
        """Daily volume in shares."""
        ...


@runtime_checkable
class EldtxMarketAuditProtocol(Protocol):
    """Structural protocol for ``eltdx`` market-quote auditing."""

    def fetch_daily_bars(
        self,
        symbol: str,
        *,
        count: int = 10,
    ) -> Sequence[EldtxDailyBarProtocol]:
        """Fetch recent unadjusted daily bars for ``symbol``."""
        ...


@runtime_checkable
class EldtxMarketStatProtocol(Protocol):
    """Optional ``eltdx`` protocol providing whole-market active security count."""

    def fetch_market_stat(self) -> object:
        """Return market stat object exposing ``total_count: int``."""
        ...


@dataclass(frozen=True, slots=True)
class MarketSampleAuditOptions:
    """Configuration knobs for weekly market quote & active-count sampling."""

    priority_ts_codes: tuple[str, ...] = ()
    sample_size: int = _DEFAULT_SAMPLE_SIZE
    lookback_bars: int = _DEFAULT_LOOKBACK_BARS
    price_tol: float = _DEFAULT_PRICE_TOL
    volume_tol: float = _DEFAULT_VOLUME_TOL
    active_count_tol: float = _DEFAULT_ACTIVE_COUNT_TOL


@dataclass(frozen=True, slots=True)
class MarketQuoteMismatch:
    """One ``equity_daily`` vs ``eltdx`` bar quote/volume discrepancy."""

    ts_code: str
    trade_date: date
    field: str
    lake_value: float
    eltdx_value: float
    relative_diff: float


@dataclass(frozen=True, slots=True)
class MarketSampleAuditReport:
    """Summary of one weekly ``eltdx`` market quote & active-count sample audit."""

    sampled_symbols: tuple[str, ...]
    bars_checked: int
    quote_mismatches: tuple[MarketQuoteMismatch, ...]
    active_count_checked: bool
    lake_active_count: int | None
    eltdx_active_count: int | None
    active_count_mismatch: bool


def _select_sample_symbols(
    latest_day_df: pl.DataFrame,
    *,
    priority_ts_codes: Sequence[str],
    sample_size: int,
) -> tuple[str, ...]:
    available = sorted(
        {
            str(code)
            for code in latest_day_df.get_column("ticker").drop_nulls().to_list()
            if str(code).strip()
        }
    )
    available_set = set(available)
    chosen: list[str] = [
        code for code in dict.fromkeys(priority_ts_codes) if code in available_set
    ]
    chosen_set = set(chosen)
    remaining = [code for code in available if code not in chosen_set]
    extra_quota = max(0, sample_size)
    if remaining and extra_quota > 0:
        if len(remaining) <= extra_quota:
            chosen.extend(remaining)
        else:
            step = len(remaining) / extra_quota
            chosen.extend(remaining[int(i * step)] for i in range(extra_quota))
    return tuple(chosen)


def _record_quote_mismatch(
    catalog_store: LakeCatalogStore,
    *,
    iid: int | None,
    mm: MarketQuoteMismatch,
) -> None:
    catalog_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bar_daily",
            trade_date=mm.trade_date,
            instrument_id=iid,
            severity="L3_DEGRADE_WITH_BADGE",
            rule_code="ELTDX_QUOTE_MISMATCH",
            reason=(
                f"eq_bar_daily {mm.ts_code} {mm.trade_date} "
                f"{mm.field}={mm.lake_value:.4f} vs eltdx={mm.eltdx_value:.4f} "
                f"(rel_diff={mm.relative_diff:.2%})"
            ),
            disposition="open",
        )
    )


def _compare_bar_fields(
    *,
    ts_code: str,
    td: date,
    row: dict[str, object],
    bar: EldtxDailyBarProtocol,
    eltdx_pre: float | None,
    opts: MarketSampleAuditOptions,
    catalog_store: LakeCatalogStore,
) -> list[MarketQuoteMismatch]:
    mismatches: list[MarketQuoteMismatch] = []
    iid_raw = row.get("instrument_id")
    iid = int(iid_raw) if isinstance(iid_raw, int) else None
    checks: tuple[tuple[str, object, float | None, float], ...] = (
        ("close", row.get("close"), bar.close, opts.price_tol),
        ("pre_close", row.get("pre_close"), eltdx_pre, opts.price_tol),
        ("volume", row.get("volume"), bar.volume_shares, opts.volume_tol),
    )
    for field, lake_raw, eltdx_val, tol in checks:
        if not isinstance(lake_raw, (int, float)) or eltdx_val is None:
            continue
        lake_f = float(lake_raw)
        if eltdx_val <= 0.0 or (field == "volume" and lake_f <= 0.0):
            continue
        rel = abs(lake_f - eltdx_val) / eltdx_val
        if rel > tol:
            mm = MarketQuoteMismatch(
                ts_code=ts_code,
                trade_date=td,
                field=field,
                lake_value=lake_f,
                eltdx_value=eltdx_val,
                relative_diff=rel,
            )
            mismatches.append(mm)
            _record_quote_mismatch(catalog_store, iid=iid, mm=mm)
    return mismatches


def _audit_symbol_bars(
    *,
    ts_code: str,
    lake_rows: Sequence[dict[str, object]],
    eltdx_adapter: EldtxMarketAuditProtocol,
    opts: MarketSampleAuditOptions,
    catalog_store: LakeCatalogStore,
) -> tuple[int, list[MarketQuoteMismatch]]:
    eltdx_bars = eltdx_adapter.fetch_daily_bars(
        ts_code, count=max(opts.lookback_bars + 5, 10)
    )
    eltdx_by_date: dict[date, EldtxDailyBarProtocol] = {
        bar.trade_date: bar for bar in eltdx_bars
    }
    sorted_dates = sorted(eltdx_by_date)
    prev_close_map = {
        sorted_dates[idx]: eltdx_by_date[sorted_dates[idx - 1]].close
        for idx in range(1, len(sorted_dates))
    }
    checked = 0
    found: list[MarketQuoteMismatch] = []
    for row in lake_rows:
        td = row.get("trade_date")
        if not isinstance(td, date) or td not in eltdx_by_date:
            continue
        checked += 1
        found.extend(
            _compare_bar_fields(
                ts_code=ts_code,
                td=td,
                row=row,
                bar=eltdx_by_date[td],
                eltdx_pre=prev_close_map.get(td),
                opts=opts,
                catalog_store=catalog_store,
            )
        )
    return checked, found


def _check_active_stock_count(
    *,
    eltdx_adapter: EldtxMarketAuditProtocol,
    actual_latest: date,
    lake_count: int,
    active_count_tol: float,
    catalog_store: LakeCatalogStore,
) -> tuple[bool, int | None, int | None, bool]:
    if not isinstance(eltdx_adapter, EldtxMarketStatProtocol) or lake_count <= 0:
        return False, None, None, False
    try:
        stat = eltdx_adapter.fetch_market_stat()
        raw_total = getattr(stat, "total_count", None)
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        AttributeError,
    ) as exc:
        logger.warning(
            "eltdx fetch_market_stat failed during weekly audit",
            event="eltdx_weekly_audit_market_stat_failed",
            target_date=str(actual_latest),
            error=failure_detail(exc),
        )
        return False, None, None, False
    if not isinstance(raw_total, int) or raw_total <= 0:
        return False, None, None, False
    rel_cnt = abs(lake_count - raw_total) / raw_total
    mismatch = rel_cnt > active_count_tol
    if mismatch:
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="eq_bar_daily",
                trade_date=actual_latest,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="ELTDX_ACTIVE_COUNT_MISMATCH",
                reason=(
                    f"eq_bar_daily active count on {actual_latest} is {lake_count} "
                    f"vs eltdx total_count={raw_total} (rel_diff={rel_cnt:.2%})"
                ),
                disposition="open",
            )
        )
    return True, lake_count, raw_total, mismatch


def _empty_sample_report() -> MarketSampleAuditReport:
    return MarketSampleAuditReport(
        sampled_symbols=(),
        bars_checked=0,
        quote_mismatches=(),
        active_count_checked=False,
        lake_active_count=None,
        eltdx_active_count=None,
        active_count_mismatch=False,
    )


def audit_market_sample_with_eltdx(
    *,
    lake_reader: LakePartitionReader,
    catalog_store: LakeCatalogStore,
    eltdx_adapter: EldtxMarketAuditProtocol,
    reference_store: ReferenceCodeLookupProtocol | None = None,
    target_date: date | None = None,
    priority_ts_codes: Sequence[str] = (),
    options: MarketSampleAuditOptions | None = None,
) -> MarketSampleAuditReport:
    """
    Compare recent ``eq_bar_daily`` bars & active stock count against ``eltdx``.

    Checks ``priority_ts_codes`` (held/watchlist) plus up to ``sample_size``
    deterministically strided active stocks over the last ``lookback_bars``
    sessions for ``close``/``pre_close``/``volume`` parity, and optionally
    compares whole-market active count against ``eltdx.fetch_market_stat()``.
    """
    opts = options or MarketSampleAuditOptions()
    effective_priority = tuple(priority_ts_codes) or opts.priority_ts_codes
    parts = lake_reader.list_partitions("eq_bar_daily")
    if not parts:
        return _empty_sample_report()
    eq = lake_reader.read_dataset(
        "eq_bar_daily",
        partition_keys=parts[-_RECENT_PARTITION_TAIL:],
        columns=[
            "instrument_id",
            "trade_date",
            "close",
            "pre_close",
            "volume",
        ],
    )
    if eq.is_empty():
        return _empty_sample_report()
    if "ticker" not in eq.columns:
        ids = [
            int(i)
            for i in eq.get_column("instrument_id").drop_nulls().unique().to_list()
        ]
        id_map = (
            reference_store.get_ts_codes_by_ids(ids)
            if reference_store is not None
            else {}
        )
        if not id_map:
            return _empty_sample_report()
        map_df = pl.DataFrame(
            {
                "instrument_id": list(id_map.keys()),
                "ticker": list(id_map.values()),
            },
            schema={"instrument_id": pl.Int64, "ticker": pl.String},
        )
        eq = eq.join(map_df, on="instrument_id", how="inner")
        if eq.is_empty():
            return _empty_sample_report()

    raw_max = eq.get_column("trade_date").max()
    latest_date = target_date or (raw_max if isinstance(raw_max, date) else None)
    if latest_date is None:
        return _empty_sample_report()
    eq = eq.filter(pl.col("trade_date") <= latest_date)
    raw_actual_latest = eq.get_column("trade_date").max()
    actual_latest = (
        raw_actual_latest if isinstance(raw_actual_latest, date) else latest_date
    )
    latest_day = eq.filter(
        (pl.col("trade_date") == actual_latest)
        & pl.col("close").is_not_null()
        & (pl.col("close") > 0.0)
    )
    sampled = _select_sample_symbols(
        latest_day,
        priority_ts_codes=effective_priority,
        sample_size=opts.sample_size,
    )

    by_sym: dict[str, list[dict[str, object]]] = {}
    sub_df = eq.filter(pl.col("ticker").is_in(list(sampled))).sort(
        ["ticker", "trade_date"]
    )
    for row in sub_df.iter_rows(named=True):
        by_sym.setdefault(str(row["ticker"]), []).append(row)

    mismatches: list[MarketQuoteMismatch] = []
    bars_checked = 0
    for ts_code in sampled:
        lake_rows = by_sym.get(ts_code, [])[-opts.lookback_bars :]
        if not lake_rows:
            continue
        checked_n, sym_mismatches = _audit_symbol_bars(
            ts_code=ts_code,
            lake_rows=lake_rows,
            eltdx_adapter=eltdx_adapter,
            opts=opts,
            catalog_store=catalog_store,
        )
        bars_checked += checked_n
        mismatches.extend(sym_mismatches)

    (
        active_checked,
        lake_active_count,
        eltdx_active_count,
        active_mismatch,
    ) = _check_active_stock_count(
        eltdx_adapter=eltdx_adapter,
        actual_latest=actual_latest,
        lake_count=latest_day.height,
        active_count_tol=opts.active_count_tol,
        catalog_store=catalog_store,
    )
    return MarketSampleAuditReport(
        sampled_symbols=sampled,
        bars_checked=bars_checked,
        quote_mismatches=tuple(mismatches),
        active_count_checked=active_checked,
        lake_active_count=lake_active_count,
        eltdx_active_count=eltdx_active_count,
        active_count_mismatch=active_mismatch,
    )
