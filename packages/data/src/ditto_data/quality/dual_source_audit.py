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

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Protocol, runtime_checkable

import polars as pl
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.lake.corporate_events import filter_implemented_etf_dividends
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.quality.protocols import ReferenceCodeLookupProtocol

__all__ = [
    "AdjResidualAuditOptions",
    "AdjResidualAuditReport",
    "AdjResidualFinding",
    "EldtxXdxrFetcherProtocol",
    "EldtxXdxrRecordProtocol",
    "audit_adj_factor_residuals_with_eltdx",
]

_ADJ_JUMP_TOL: Final[float] = 0.002
_RESIDUAL_TOL: Final[float] = 0.002
_XDXR_DATE_WINDOW_DAYS: Final[int] = 1
_DEFAULT_LOOKBACK_DAYS: Final[int] = 30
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


@runtime_checkable
class EldtxXdxrFetcherProtocol(Protocol):
    """Structural protocol for fetching all ``eltdx`` xdxr categories (1..14)."""

    def fetch_all_xdxr_records(
        self,
        symbols: Sequence[str],
    ) -> Sequence[EldtxXdxrRecordProtocol]:
        """Fetch xdxr records across categories 1..14 for ``symbols``."""
        ...


@dataclass(frozen=True, slots=True)
class AdjResidualAuditOptions:
    """Configuration knobs for adjustment-factor residual auditing."""

    lookback_days: int = _DEFAULT_LOOKBACK_DAYS
    datasets: tuple[str, ...] = ("eq_bar_daily", "etf_bar_daily")
    adj_jump_tol: float = _ADJ_JUMP_TOL
    residual_tol: float = _RESIDUAL_TOL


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
    refetch_resolved: bool = False


@dataclass(frozen=True, slots=True)
class AdjResidualAuditReport:
    """Summary of one ``eltdx`` xdxr adjustment-jump residual audit run."""

    checked_datasets: tuple[str, ...]
    suspect_count: int
    classified_events: tuple[AdjResidualFinding, ...]
    unexplained_events: tuple[AdjResidualFinding, ...]
    refetched_symbols: tuple[str, ...]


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
    cols = ["instrument_id", "trade_date", "close", adj_col]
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
    div_key = (
        "corp_dividend_events"
        if dataset_key == "eq_bar_daily"
        else "etf_dividend_events"
    )
    if "all" not in lake_reader.list_partitions(div_key):
        return {}
    div_df = lake_reader.read_partition(div_key, "all")
    if div_df.is_empty() or not {"instrument_id", "ex_date"}.issubset(div_df.columns):
        return {}
    if div_key == "etf_dividend_events":
        div_df = filter_implemented_etf_dividends(div_df)
    elif "stage" in div_df.columns:
        div_df = div_df.filter(pl.col("stage").cast(pl.String) == "实施")

    out: dict[tuple[int, date], tuple[float, float]] = {}
    for row in div_df.iter_rows(named=True):
        iid = row.get("instrument_id")
        ex_d = row.get("ex_date")
        if not isinstance(iid, int) or not isinstance(ex_d, date):
            continue
        if div_key == "corp_dividend_events":
            cash = float(row.get("cash_div_per_share_pretax") or 0.0)
            stk = float(row.get("stock_div_per_share") or 0.0)
        else:
            cash = float(row.get("cash_div_per_unit") or 0.0)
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
    reference_store: ReferenceCodeLookupProtocol | None = None,
) -> list[tuple[str, int, str, date, float, float, float]]:
    adj_col = "adj_factor"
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

    id_to_code: dict[int, str] = {}
    if "ticker" not in ordered.columns and reference_store is not None:
        ids = [
            int(i)
            for i in ordered.get_column("instrument_id").drop_nulls().unique().to_list()
        ]
        id_to_code = reference_store.get_ts_codes_by_ids(ids)

    suspects: list[tuple[str, int, str, date, float, float, float]] = []
    for row in ordered.iter_rows(named=True):
        iid = int(row["instrument_id"])
        ticker = str(row.get("ticker") or id_to_code.get(iid) or iid)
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
            suspects.append((dataset_key, iid, ticker, td, r_adj, r_div, residual))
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
                if dataset_key == "etf_bar_daily"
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


def _verify_refetched_adj_jump(
    refetched_df: pl.DataFrame,
    *,
    dataset_key: str,
    trade_date: date,
    r_div: float,
    residual_tol: float,
) -> tuple[bool, str]:
    """Verify whether freshly refetched adj_factor resolves the unexplained jump."""
    adj_col = "adj_factor"
    if (
        refetched_df.is_empty()
        or "trade_date" not in refetched_df.columns
        or adj_col not in refetched_df.columns
    ):
        return False, "refetch_empty"
    ordered = (
        refetched_df.select("trade_date", adj_col)
        .drop_nulls()
        .unique(subset=["trade_date"], keep="last")
        .sort("trade_date")
    )
    dates = ordered.get_column("trade_date").to_list()
    adjs = ordered.get_column(adj_col).to_list()
    for idx in range(1, len(dates)):
        if dates[idx] != trade_date:
            continue
        prev_adj = float(adjs[idx - 1])
        curr_adj = float(adjs[idx])
        if prev_adj <= 0.0:
            break
        fresh_ratio = curr_adj / prev_adj
        fresh_residual = abs(fresh_ratio - r_div)
        if fresh_residual <= residual_tol:
            return True, f"refetch_resolved(r_adj={fresh_ratio:.4f})"
        return False, f"refetch_persisted(r_adj={fresh_ratio:.4f})"
    return False, "refetch_date_missing"


def audit_adj_factor_residuals_with_eltdx(
    *,
    lake_reader: LakePartitionReader,
    catalog_store: LakeCatalogStore,
    xdxr_fetcher: EldtxXdxrFetcherProtocol,
    reference_store: ReferenceCodeLookupProtocol | None = None,
    target_date: date | None = None,
    refetchers: Mapping[str, Callable[[str], pl.DataFrame] | None] | None = None,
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
        ds for ds in opts.datasets if ds in {"eq_bar_daily", "etf_bar_daily"}
    )
    all_suspects: list[tuple[str, int, str, date, float, float, float]] = []
    for ds in valid_datasets:
        all_suspects.extend(
            _detect_dataset_residuals(
                lake_reader,
                ds,
                target_date=target_date,
                opts=opts,
                reference_store=reference_store,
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
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key=ds,
                    trade_date=td,
                    instrument_id=iid,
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

        refetch_fn = refetchers.get(ds) if refetchers is not None else None
        did_refetch = False
        refetch_resolved = False
        refetch_note = "no_refetcher"
        if refetch_fn is not None and ts_code not in refetched:
            try:
                refetched_df = refetch_fn(ts_code)
                refetched.add(ts_code)
                did_refetch = True
                refetch_resolved, refetch_note = _verify_refetched_adj_jump(
                    refetched_df,
                    dataset_key=ds,
                    trade_date=td,
                    r_div=r_div,
                    residual_tol=opts.residual_tol,
                )
            except (
                OSError,
                RuntimeError,
                ValueError,
                TypeError,
                KeyError,
            ) as exc:
                logger.warning(
                    "Single-symbol adj refetch failed",
                    event="dual_source_adj_refetch_failed",
                    dataset=ds,
                    ts_code=ts_code,
                    trade_date=str(td),
                    error=failure_detail(exc),
                )
                did_refetch = False
                refetch_note = f"refetch_error({type(exc).__name__})"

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
            refetch_resolved=refetch_resolved,
        )
        unexplained.append(finding)
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key=ds,
                trade_date=td,
                instrument_id=iid,
                severity=(
                    "L3_DEGRADE_WITH_BADGE" if refetch_resolved else "L2_QUARANTINE_ROW"
                ),
                rule_code="UNEXPLAINED_ADJ_JUMP",
                reason=(
                    f"{ds} {ts_code} on {td}: r_adj={r_adj:.4f} vs "
                    f"r_div={r_div:.4f} (residual={residual:.4f}) has no matching "
                    f"Tushare dividend or eltdx xdxr event "
                    f"(refetched={did_refetch}, {refetch_note})"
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
