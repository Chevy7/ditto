r"""
Dual-source bypass auditing via ``eltdx`` (``local-215`` T3.4).

Two zero-Tushare-quota verification paths:
1. **Adjustment jump residual audit** (``audit_adj_factor_residuals_with_eltdx``):
   Computes $r_{\text{adj}}(t) = \text{adj}(t)/\text{adj}(t-1)$ vs theoretical
   ex-dividend ratio $r_{\text{div}}(t) = P_{t-1}(1+s)/(P_{t-1}-d)$ on
   ``equity_daily`` and ``etf_daily``. Whenever $|r_{\text{adj}}(t)-1| > 0.002$
   and $|r_{\text{adj}}(t)-r_{\text{div}}(t)| > 0.002$, queries ``eltdx``
   ``xdxr`` categories ``1..14`` to classify rights issues, share splits or
   consolidations, and ETF split/merge events — or flags ``UNEXPLAINED_ADJ_JUMP``
   and invokes single-instrument refetch when ``eltdx`` also has no event.
2. **Weekly market quote & active-count sample audit**
   (``audit_market_sample_with_eltdx``):
   Compares recent 5-day ``close``/``pre_close``/``volume`` of priority
   (held/watchlist) + sampled active A-shares and whole-market active count
   against ``eltdx``, logging mismatches to ``dq_anomalies``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Protocol

import polars as pl

from ditto_data.lake.corporate_events import filter_implemented_etf_dividends
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.state.control_store import DQAnomalyInput, StateControlStore

__all__ = [
    "AdjResidualAuditOptions",
    "AdjResidualAuditReport",
    "AdjResidualFinding",
    "EldtxDailyBarProtocol",
    "EldtxMarketAuditProtocol",
    "EldtxXdxrFetcherProtocol",
    "EldtxXdxrRecordProtocol",
    "MarketQuoteMismatch",
    "MarketSampleAuditOptions",
    "MarketSampleAuditReport",
    "audit_adj_factor_residuals_with_eltdx",
    "audit_market_sample_with_eltdx",
]

_ADJ_JUMP_TOL: Final[float] = 0.002
_RESIDUAL_TOL: Final[float] = 0.002
_XDXR_DATE_WINDOW_DAYS: Final[int] = 1
_DEFAULT_LOOKBACK_DAYS: Final[int] = 30
_DEFAULT_SAMPLE_SIZE: Final[int] = 50
_DEFAULT_LOOKBACK_BARS: Final[int] = 5
_DEFAULT_PRICE_TOL: Final[float] = 0.005
_DEFAULT_VOLUME_TOL: Final[float] = 0.05
_DEFAULT_ACTIVE_COUNT_TOL: Final[float] = 0.05
_RECENT_PARTITION_TAIL: Final[int] = 2

_CAT_DIVIDEND_RIGHTS: Final[int] = 1
_CAT_SPLIT_CONSOLIDATION: Final[frozenset[int]] = frozenset({11, 12})
_CAT_CAPITAL_STRUCTURE: Final[frozenset[int]] = frozenset({2, 3, 5, 6, 7, 8, 9, 10})


class EldtxXdxrRecordProtocol(Protocol):
    """Structural protocol for one ``eltdx`` xdxr corporate-action record."""

    @property
    def ts_code(self) -> str:
        """Canonical symbol code."""
        ...

    @property
    def ex_date(self) -> date:
        """Corporate action effective/ex date."""
        ...

    @property
    def category(self) -> int:
        """TDX xdxr category code (1..14)."""
        ...

    @property
    def category_label(self) -> str:
        """Human-readable label for ``category``."""
        ...

    @property
    def c1_value(self) -> float:
        """Category field 1 (cash per 10 shares for category 1)."""
        ...

    @property
    def c2_value(self) -> float:
        """Category field 2 (rights price for category 1)."""
        ...

    @property
    def c3_value(self) -> float:
        """Category field 3 (bonus/transfer shares per 10 for category 1)."""
        ...

    @property
    def c4_value(self) -> float:
        """Category field 4 (rights shares per 10 for category 1)."""
        ...


class EldtxXdxrFetcherProtocol(Protocol):
    """Structural protocol for fetching all ``eltdx`` xdxr categories (1..14)."""

    def fetch_all_xdxr_records(
        self,
        symbols: Sequence[str],
    ) -> Sequence[EldtxXdxrRecordProtocol]:
        """Fetch xdxr records across categories 1..14 for ``symbols``."""
        ...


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


class EldtxMarketAuditProtocol(Protocol):
    """Structural protocol for ``eltdx`` market-quote & active-count auditing."""

    def fetch_daily_bars(
        self,
        symbol: str,
        *,
        count: int = 10,
    ) -> Sequence[EldtxDailyBarProtocol]:
        """Fetch recent unadjusted daily bars for ``symbol``."""
        ...


@dataclass(frozen=True, slots=True)
class AdjResidualAuditOptions:
    """Configuration knobs for adjustment-factor residual auditing."""

    lookback_days: int = _DEFAULT_LOOKBACK_DAYS
    datasets: tuple[str, ...] = ("equity_daily", "etf_daily")
    adj_jump_tol: float = _ADJ_JUMP_TOL
    residual_tol: float = _RESIDUAL_TOL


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
class AdjResidualFinding:
    """One unexplained or xdxr-classified adjustment-factor jump residual."""

    dataset_key: str
    instrument_id: int
    ts_code: str
    trade_date: date
    r_adj: float
    r_div: float
    residual: float
    classification: str
    xdxr_category: int | None = None
    refetch_triggered: bool = False


@dataclass(frozen=True, slots=True)
class AdjResidualAuditReport:
    """Summary of one ``eltdx`` xdxr adjustment-jump residual audit run."""

    checked_datasets: tuple[str, ...]
    suspect_count: int
    classified_events: tuple[AdjResidualFinding, ...]
    unexplained_events: tuple[AdjResidualFinding, ...]
    refetched_symbols: tuple[str, ...]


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


def _load_recent_bars(
    lake_reader: LakePartitionReader,
    dataset_key: str,
    *,
    adj_col: str,
    target_date: date | None,
    lookback_days: int,
) -> pl.DataFrame:
    parts = lake_reader.list_partitions(dataset_key)
    if not parts:
        return pl.DataFrame()
    selected = parts[-_RECENT_PARTITION_TAIL:]
    if target_date is not None:
        cutoff_year = (target_date - timedelta(days=lookback_days + 10)).year
        selected = (
            tuple(
                p
                for p in parts
                if not p.isdigit() or cutoff_year <= int(p) <= target_date.year
            )
            or selected
        )
    cols = ["instrument_id", "ts_code", "trade_date", "close", adj_col]
    frame = lake_reader.read_dataset(dataset_key, partition_keys=selected, columns=cols)
    if frame.is_empty():
        return frame
    anchor = target_date
    if anchor is None:
        raw_max = frame.get_column("trade_date").max()
        anchor = raw_max if isinstance(raw_max, date) else None
    if anchor is None:
        return pl.DataFrame()
    min_date = anchor - timedelta(days=lookback_days + 10)
    return frame.filter(
        pl.col("trade_date").is_not_null()
        & (pl.col("trade_date") >= min_date)
        & (pl.col("trade_date") <= anchor)
    )


def _load_dividend_ratios_map(
    lake_reader: LakePartitionReader,
    dataset_key: str,
) -> dict[tuple[int, date], tuple[float, float]]:
    """Return ``{(instrument_id, ex_date): (cash_per_share, stock_ratio)}``."""
    div_key = "ref_dividend" if dataset_key == "equity_daily" else "etf_dividend"
    if "all" not in lake_reader.list_partitions(div_key):
        return {}
    div_df = lake_reader.read_partition(div_key, "all")
    if div_df.is_empty() or not {"instrument_id", "ex_date"}.issubset(div_df.columns):
        return {}
    if div_key == "etf_dividend":
        div_df = filter_implemented_etf_dividends(div_df)
    elif "div_proc" in div_df.columns:
        div_df = div_df.filter(pl.col("div_proc").cast(pl.String) == "实施")

    out: dict[tuple[int, date], tuple[float, float]] = {}
    for row in div_df.iter_rows(named=True):
        iid = row.get("instrument_id")
        ex_d = row.get("ex_date")
        if not isinstance(iid, int) or not isinstance(ex_d, date):
            continue
        if div_key == "ref_dividend":
            cash = float(row.get("cash_div_tax") or 0.0)
            stk = float(row.get("stk_div") or 0.0)
        else:
            cash = float(row.get("div_cash") or 0.0)
            stk = 0.0
        prev_cash, prev_stk = out.get((iid, ex_d), (0.0, 0.0))
        out[(iid, ex_d)] = (prev_cash + cash, prev_stk + stk)
    return out


def _detect_dataset_residuals(
    lake_reader: LakePartitionReader,
    dataset_key: str,
    *,
    target_date: date | None,
    opts: AdjResidualAuditOptions,
) -> list[tuple[str, int, str, date, float, float, float]]:
    adj_col = "adj_factor" if dataset_key == "equity_daily" else "fund_adj"
    bars = _load_recent_bars(
        lake_reader,
        dataset_key,
        adj_col=adj_col,
        target_date=target_date,
        lookback_days=opts.lookback_days,
    )
    if bars.is_empty():
        return []
    raw_max = bars.get_column("trade_date").max()
    anchor = target_date or (raw_max if isinstance(raw_max, date) else None)
    if anchor is None:
        return []
    eval_start = anchor - timedelta(days=opts.lookback_days)
    div_map = _load_dividend_ratios_map(lake_reader, dataset_key)

    ordered = (
        bars.filter(
            pl.col("close").is_not_null()
            & (pl.col("close") > 0.0)
            & pl.col(adj_col).is_not_null()
            & (pl.col(adj_col) > 0.0)
        )
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            pl.col("close").shift(1).over("instrument_id").alias("_prev_close"),
            pl.col(adj_col).shift(1).over("instrument_id").alias("_prev_adj"),
        )
        .filter(
            (pl.col("trade_date") >= eval_start)
            & pl.col("_prev_close").is_not_null()
            & (pl.col("_prev_close") > 0.0)
            & pl.col("_prev_adj").is_not_null()
            & (pl.col("_prev_adj") > 0.0)
        )
        .with_columns((pl.col(adj_col) / pl.col("_prev_adj")).alias("_r_adj"))
        .filter((pl.col("_r_adj") - 1.0).abs() > opts.adj_jump_tol)
    )
    if ordered.is_empty():
        return []

    suspects: list[tuple[str, int, str, date, float, float, float]] = []
    for row in ordered.iter_rows(named=True):
        iid = int(row["instrument_id"])
        ts_code = str(row["ts_code"])
        td = row["trade_date"]
        if not isinstance(td, date):
            continue
        prev_close = float(row["_prev_close"])
        r_adj = float(row["_r_adj"])
        cash_div, stk_div = div_map.get((iid, td), (0.0, 0.0))
        denom = prev_close - cash_div
        if denom <= 0.0:
            continue
        r_div = prev_close * (1.0 + stk_div) / denom
        residual = abs(r_adj - r_div)
        if residual > opts.residual_tol:
            suspects.append((dataset_key, iid, ts_code, td, r_adj, r_div, residual))
    return suspects


def _classify_xdxr_match(
    dataset_key: str,
    records: Sequence[EldtxXdxrRecordProtocol],
    trade_date: date,
) -> tuple[str, int] | None:
    nearby = [
        rec
        for rec in records
        if abs((rec.ex_date - trade_date).days) <= _XDXR_DATE_WINDOW_DAYS
    ]
    if not nearby:
        return None
    for rec in nearby:
        if rec.category == _CAT_DIVIDEND_RIGHTS and rec.c4_value > 0.0:
            return "RIGHTS_ISSUE", rec.category
    for rec in nearby:
        if rec.category in _CAT_SPLIT_CONSOLIDATION:
            label = (
                "ETF_SHARE_CONVERSION"
                if dataset_key == "etf_daily"
                else "SHARE_SPLIT_OR_CONSOLIDATION"
            )
            return label, rec.category
    for rec in nearby:
        if rec.category in _CAT_CAPITAL_STRUCTURE:
            return "CAPITAL_STRUCTURE_EVENT", rec.category
    for rec in nearby:
        if rec.category == _CAT_DIVIDEND_RIGHTS and (
            rec.c1_value > 0.0 or rec.c3_value > 0.0
        ):
            return "ELTDX_DIVIDEND_DETECTED", rec.category
    first = nearby[0]
    return f"XDXR_CAT_{first.category}", first.category


def audit_adj_factor_residuals_with_eltdx(
    *,
    lake_reader: LakePartitionReader,
    control_store: StateControlStore,
    xdxr_fetcher: EldtxXdxrFetcherProtocol,
    target_date: date | None = None,
    equity_refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
    etf_refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
    options: AdjResidualAuditOptions | None = None,
) -> AdjResidualAuditReport:
    """
    Audit ``adj_factor`` / ``fund_adj`` jumps not explained by dividends via ``eltdx``.

    Classifies rights issues, share consolidations/splits, and ETF split/merge
    events using ``eltdx`` ``xdxr`` categories 1..14, and flags truly unexplained
    jumps as ``UNEXPLAINED_ADJ_JUMP`` with optional single-symbol refetch.
    """
    opts = options or AdjResidualAuditOptions()
    valid_datasets = tuple(
        ds for ds in opts.datasets if ds in {"equity_daily", "etf_daily"}
    )
    all_suspects: list[tuple[str, int, str, date, float, float, float]] = []
    for ds in valid_datasets:
        all_suspects.extend(
            _detect_dataset_residuals(
                lake_reader, ds, target_date=target_date, opts=opts
            )
        )
    if not all_suspects:
        return AdjResidualAuditReport(
            checked_datasets=valid_datasets,
            suspect_count=0,
            classified_events=(),
            unexplained_events=(),
            refetched_symbols=(),
        )

    suspect_codes = sorted({item[2] for item in all_suspects})
    xdxr_records = xdxr_fetcher.fetch_all_xdxr_records(suspect_codes)
    by_code: dict[str, list[EldtxXdxrRecordProtocol]] = {}
    for rec in xdxr_records:
        by_code.setdefault(rec.ts_code, []).append(rec)

    classified: list[AdjResidualFinding] = []
    unexplained: list[AdjResidualFinding] = []
    refetched: set[str] = set()

    for ds, iid, ts_code, td, r_adj, r_div, residual in all_suspects:
        matched = _classify_xdxr_match(ds, by_code.get(ts_code, ()), td)
        if matched is not None:
            cls_label, cat_code = matched
            finding = AdjResidualFinding(
                dataset_key=ds,
                instrument_id=iid,
                ts_code=ts_code,
                trade_date=td,
                r_adj=r_adj,
                r_div=r_div,
                residual=residual,
                classification=cls_label,
                xdxr_category=cat_code,
                refetch_triggered=False,
            )
            classified.append(finding)
            control_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key=ds,
                    trade_date=td,
                    instrument_id=iid,
                    ts_code=ts_code,
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code=f"ADJ_RESIDUAL_{cls_label}",
                    reason=(
                        f"{ds} {ts_code} on {td}: r_adj={r_adj:.4f} vs "
                        f"r_div={r_div:.4f} (residual={residual:.4f}) "
                        f"classified via eltdx xdxr cat={cat_code} as {cls_label}"
                    ),
                    disposition="open",
                )
            )
            continue

        refetch_fn = (
            equity_refetch_instrument
            if ds == "equity_daily"
            else etf_refetch_instrument
        )
        did_refetch = False
        if refetch_fn is not None and ts_code not in refetched:
            try:
                refetch_fn(ts_code)
                refetched.add(ts_code)
                did_refetch = True
            except Exception:
                did_refetch = False

        finding = AdjResidualFinding(
            dataset_key=ds,
            instrument_id=iid,
            ts_code=ts_code,
            trade_date=td,
            r_adj=r_adj,
            r_div=r_div,
            residual=residual,
            classification="UNEXPLAINED_ADJ_JUMP",
            xdxr_category=None,
            refetch_triggered=did_refetch,
        )
        unexplained.append(finding)
        control_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key=ds,
                trade_date=td,
                instrument_id=iid,
                ts_code=ts_code,
                severity="L2_QUARANTINE_ROW",
                rule_code="UNEXPLAINED_ADJ_JUMP",
                reason=(
                    f"{ds} {ts_code} on {td}: r_adj={r_adj:.4f} vs "
                    f"r_div={r_div:.4f} (residual={residual:.4f}) has no matching "
                    f"Tushare dividend or eltdx xdxr event (refetched={did_refetch})"
                ),
                disposition="open",
            )
        )

    return AdjResidualAuditReport(
        checked_datasets=valid_datasets,
        suspect_count=len(all_suspects),
        classified_events=tuple(classified),
        unexplained_events=tuple(unexplained),
        refetched_symbols=tuple(sorted(refetched)),
    )


def _select_sample_symbols(
    latest_day_df: pl.DataFrame,
    *,
    priority_ts_codes: Sequence[str],
    sample_size: int,
) -> tuple[str, ...]:
    available = sorted(
        {
            str(code)
            for code in latest_day_df.get_column("ts_code").drop_nulls().to_list()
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
    control_store: StateControlStore,
    *,
    iid: int | None,
    mm: MarketQuoteMismatch,
) -> None:
    control_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="equity_daily",
            trade_date=mm.trade_date,
            instrument_id=iid,
            ts_code=mm.ts_code,
            severity="L3_DEGRADE_WITH_BADGE",
            rule_code="ELTDX_QUOTE_MISMATCH",
            reason=(
                f"equity_daily {mm.ts_code} {mm.trade_date} "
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
    control_store: StateControlStore,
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
            _record_quote_mismatch(control_store, iid=iid, mm=mm)
    return mismatches


def _audit_symbol_bars(
    *,
    ts_code: str,
    lake_rows: Sequence[dict[str, object]],
    eltdx_adapter: EldtxMarketAuditProtocol,
    opts: MarketSampleAuditOptions,
    control_store: StateControlStore,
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
                control_store=control_store,
            )
        )
    return checked, found


def _check_active_stock_count(
    *,
    eltdx_adapter: EldtxMarketAuditProtocol,
    actual_latest: date,
    lake_count: int,
    active_count_tol: float,
    control_store: StateControlStore,
) -> tuple[bool, int | None, int | None, bool]:
    stat_fn = getattr(eltdx_adapter, "fetch_market_stat", None)
    if not callable(stat_fn) or lake_count <= 0:
        return False, None, None, False
    try:
        stat = stat_fn()
        raw_total = getattr(stat, "total_count", None)
    except Exception:
        return False, None, None, False
    if not isinstance(raw_total, int) or raw_total <= 0:
        return False, None, None, False
    rel_cnt = abs(lake_count - raw_total) / raw_total
    mismatch = rel_cnt > active_count_tol
    if mismatch:
        control_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="equity_daily",
                trade_date=actual_latest,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="ELTDX_ACTIVE_COUNT_MISMATCH",
                reason=(
                    f"equity_daily active count on {actual_latest} is {lake_count} "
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
    control_store: StateControlStore,
    eltdx_adapter: EldtxMarketAuditProtocol,
    target_date: date | None = None,
    priority_ts_codes: Sequence[str] = (),
    options: MarketSampleAuditOptions | None = None,
) -> MarketSampleAuditReport:
    """
    Compare recent ``equity_daily`` bars & active stock count against ``eltdx``.

    Checks ``priority_ts_codes`` (held/watchlist) plus up to ``sample_size``
    deterministically strided active stocks over the last ``lookback_bars``
    sessions for ``close``/``pre_close``/``volume`` parity, and optionally
    compares whole-market active count against ``eltdx.fetch_market_stat()``.
    """
    opts = options or MarketSampleAuditOptions()
    effective_priority = tuple(priority_ts_codes) or opts.priority_ts_codes
    parts = lake_reader.list_partitions("equity_daily")
    if not parts:
        return _empty_sample_report()
    eq = lake_reader.read_dataset(
        "equity_daily",
        partition_keys=parts[-_RECENT_PARTITION_TAIL:],
        columns=[
            "instrument_id",
            "ts_code",
            "trade_date",
            "close",
            "pre_close",
            "volume",
        ],
    )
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
    sub_df = eq.filter(pl.col("ts_code").is_in(list(sampled))).sort(
        ["ts_code", "trade_date"]
    )
    for row in sub_df.iter_rows(named=True):
        by_sym.setdefault(str(row["ts_code"]), []).append(row)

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
            control_store=control_store,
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
        control_store=control_store,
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
