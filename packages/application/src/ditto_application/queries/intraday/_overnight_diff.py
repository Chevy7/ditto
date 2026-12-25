"""
PIT Wave 4 overnight diff helpers for 09:20 pre-open plan check (S5C D3).

Strictly enforces:
- Independent Wave 4 watermark readiness check (fail-closed ``wave4_status="pending"``
  when morning Wave 4 has not finished; never renders a false green "0 minefields").
- Strictly ``QueryClock.pre_open(as_of_date)`` visibility (zero ``POST_CLOSE(D)``
  leakage for disclosures, ``etf_nav_daily.unit_nav``, and cross-market tables).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_strategy.specs.store import EodSignalStorePort

from ditto_application.contracts.pre_open_watermarks import (
    DatasetWatermarkLike,
    Wave4WatermarkReaderPort,
)

__all__ = [
    "WAVE4_CORE_DATASETS",
    "WAVE4_CROSS_MARKET_DATASETS",
    "DatasetWatermarkLike",
    "OvernightCrossMarketAlert",
    "OvernightDiffRequest",
    "OvernightDiffSnapshot",
    "OvernightMinefieldItem",
    "Wave4Status",
    "Wave4WatermarkReaderPort",
    "evaluate_wave4_overnight_diff",
]

type Wave4Status = Literal["ready", "pending", "unavailable"]
_MIN_POINTS_FOR_DELTA: Final = 2

WAVE4_EVENT_DATASETS: Final[tuple[str, ...]] = (
    "fin_earnings_events",
    "corp_insider_trade_events",
    "corp_share_unlock_events",
)
WAVE4_MORNING_REQUIRED_DATASETS: Final[tuple[str, ...]] = ("etf_nav_daily",)
WAVE4_CORE_DATASETS: Final[tuple[str, ...]] = (
    *WAVE4_EVENT_DATASETS,
    *WAVE4_MORNING_REQUIRED_DATASETS,
)
WAVE4_CROSS_MARKET_DATASETS: Final[tuple[str, ...]] = (
    "idx_global_bar_daily",
    "fut_global_bar_daily",
    "fx_bar_daily",
    "commodity_spot_bar_daily",
    "rate_us_yield_daily",
)
_COMPLETED_WAVE4_RUN_STATUSES: Final[frozenset[str]] = frozenset(
    {"success", "skipped", "degraded"}
)
_HEALTHY_EVENT_WATERMARK_STATUSES: Final[frozenset[str]] = frozenset(
    {"ready", "degraded", "optional_skip"}
)

_NEGATIVE_EARNINGS_TYPES: Final[frozenset[str]] = frozenset(
    {"预减", "略减", "续亏", "首亏", "增亏", "预警"}
)
_CROSS_MARKET_MOVE_THRESHOLDS: Final[Mapping[str, float]] = {
    "idx_global_bar_daily": 0.015,
    "fut_global_bar_daily": 0.015,
    "commodity_spot_bar_daily": 0.015,
    "fx_bar_daily": 0.005,
    "rate_us_yield_daily": 0.0008,  # 8 bps yield jump
}


@dataclass(frozen=True, slots=True)
class OvernightMinefieldItem:
    """One newly visible overnight disclosure/risk event at ``PRE_OPEN(D)``."""

    instrument_id: int
    dataset_key: str
    category: Literal["earnings_warning", "insider_reduction", "share_unlock"]
    available_date: date
    summary: str


@dataclass(frozen=True, slots=True)
class OvernightCrossMarketAlert:
    """One significant overnight overseas/FX/commodity/US-yield move."""

    dataset_key: str
    instrument_id: int
    ticker: str
    name: str
    trade_date: date
    available_date: date
    change_rate: float
    summary: str


@dataclass(frozen=True, slots=True)
class OvernightDiffSnapshot:
    """Result of independent Wave 4 readiness check and ``PRE_OPEN(D)`` diff."""

    wave4_status: Wave4Status
    wave4_ready_datasets: tuple[str, ...]
    wave4_pending_datasets: tuple[str, ...]
    signal_package_date: date | None
    signal_package_lake_generation_id: int | None
    current_lake_generation_id: int | None
    minefields_by_instrument: Mapping[int, tuple[OvernightMinefieldItem, ...]]
    etf_unit_nav_by_instrument: Mapping[int, float]
    cross_market_alerts: tuple[OvernightCrossMarketAlert, ...]


def _resolve_prev_trading_day(
    reference_store: ReferenceReaderPort,
    as_of_date: date,
) -> date:
    list_days = getattr(reference_store, "list_trading_days", None)
    if callable(list_days):
        days = list_days(
            as_of_date - timedelta(days=20),
            as_of_date - timedelta(days=1),
        )
        if isinstance(days, Sequence) and days and isinstance(days[-1], date):
            return days[-1]
    return as_of_date - timedelta(days=1)


def _max_gen_id(
    current: int | None,
    wm: DatasetWatermarkLike | None,
) -> int | None:
    if wm is None or wm.lake_generation_id is None:
        return current
    return (
        wm.lake_generation_id
        if current is None
        else max(current, wm.lake_generation_id)
    )


def _check_wave4_readiness(
    catalog_store: Wave4WatermarkReaderPort | None,
    *,
    as_of_date: date,
) -> tuple[Wave4Status, tuple[str, ...], tuple[str, ...], int | None]:
    """
    Evaluate morning Wave 4 completion and per-dataset overnight readiness.

    - Morning ``wave4`` datasets (``etf_nav_daily`` plus any seeded cross-market
      tables) require an explicit completed ``wave="wave4"`` ingestion run for
      ``target_date >= as_of_date``. This prevents false-green ``"ready"`` before
      08:45 Wave 4 runs (even if Wave 2/3 wrote D-1 rows) and avoids false
      ``"pending"`` on US holidays when Wave 4 succeeded/skipped with older bars.
    - Sparse event tables (``fin_earnings_events``, ``corp_insider_trade_events``,
      ``corp_share_unlock_events``) check watermark health (and no in-progress or
      failed morning Wave 4 retry), avoiding false ``"pending"`` on quiet days
      with zero new disclosures.
    """
    if catalog_store is None:
        return "unavailable", (), (), None
    wms = {wm.dataset_key: wm for wm in catalog_store.list_watermarks()}
    latest_wave4_run_status: dict[str, str] = {}
    for run in catalog_store.list_ingestion_runs(wave="wave4", limit=100):
        if run.target_date is None or run.target_date < as_of_date:
            continue
        if run.dataset_key not in latest_wave4_run_status:
            latest_wave4_run_status[run.dataset_key] = run.status

    ready: list[str] = []
    pending: list[str] = []
    max_gen: int | None = None

    morning_datasets: list[str] = list(WAVE4_MORNING_REQUIRED_DATASETS)
    morning_datasets.extend(ds for ds in WAVE4_CROSS_MARKET_DATASETS if ds in wms)
    for ds in morning_datasets:
        wm = wms.get(ds)
        run_status = latest_wave4_run_status.get(ds)
        if run_status in _COMPLETED_WAVE4_RUN_STATUSES and (
            wm is None or wm.status in _HEALTHY_EVENT_WATERMARK_STATUSES
        ):
            ready.append(ds)
            max_gen = _max_gen_id(max_gen, wm)
        else:
            pending.append(ds)

    for ds in WAVE4_EVENT_DATASETS:
        wm = wms.get(ds)
        retry_status = latest_wave4_run_status.get(ds)
        retry_blocked = (
            retry_status is not None
            and retry_status not in _COMPLETED_WAVE4_RUN_STATUSES
        )
        if (
            not retry_blocked
            and wm is not None
            and wm.status in _HEALTHY_EVENT_WATERMARK_STATUSES
        ):
            ready.append(ds)
            max_gen = _max_gen_id(max_gen, wm)
        else:
            pending.append(ds)

    status: Wave4Status = "pending" if pending else "ready"
    return status, tuple(ready), tuple(pending), max_gen


def _query_active_events_safe(
    lake_query: LakeQueryService,
    dataset_key: str,
    *,
    clock: QueryClock,
    instrument_ids: Sequence[int],
) -> pl.DataFrame:
    if not instrument_ids:
        return pl.DataFrame()
    try:
        df = lake_query.query_active_events(
            dataset_key,
            clock=clock,
            instrument_ids=list(instrument_ids),
        )
    except FileNotFoundError:
        return pl.DataFrame()
    if df.is_empty():
        return df
    if "superseded_date" in df.columns:
        df = df.filter(
            pl.col("superseded_date").is_null()
            | (pl.col("superseded_date") > pl.lit(clock.as_of_date))
        )
    if "is_cancelled" in df.columns:
        df = df.filter(~pl.col("is_cancelled").fill_null(False))
    return df


def _collect_earnings_minefields(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    overnight_start: date,
    instrument_ids: Sequence[int],
    out: dict[int, list[OvernightMinefieldItem]],
) -> None:
    earn_df = _query_active_events_safe(
        lake_query,
        "fin_earnings_events",
        clock=clock,
        instrument_ids=instrument_ids,
    )
    if earn_df.is_empty() or "available_date" not in earn_df.columns:
        return
    recent = earn_df.filter(pl.col("available_date") >= pl.lit(overnight_start))
    for row in recent.iter_rows(named=True):
        ftype = str(row.get("forecast_type") or "").strip()
        audit_res = str(row.get("audit_result") or "").strip()
        is_nonstandard_audit = bool(audit_res) and ("标准无保留" not in audit_res)
        yoy_min = row.get("net_profit_yoy_min")
        is_neg_yoy = (
            isinstance(yoy_min, (int, float))
            and math.isfinite(yoy_min)
            and yoy_min < 0.0
        )
        if not (
            ftype in _NEGATIVE_EARNINGS_TYPES or is_neg_yoy or is_nonstandard_audit
        ):
            continue
        iid = int(row["instrument_id"])
        avail = row["available_date"]
        if is_nonstandard_audit:
            label = f"非标审计意见({audit_res})"
        elif ftype:
            label = ftype
        elif isinstance(yoy_min, (int, float)):
            label = f"净利同比下限 {float(yoy_min) * 100:.1f}%"
        else:
            label = "业绩风险"
        out.setdefault(iid, []).append(
            OvernightMinefieldItem(
                instrument_id=iid,
                dataset_key="fin_earnings_events",
                category="earnings_warning",
                available_date=avail,
                summary=(
                    f"隔夜新披露业绩/审计风险: {label} ({avail.isoformat()} 可见)"
                ),
            )
        )


def _collect_overnight_minefields(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    overnight_start: date,
    instrument_ids: Sequence[int],
    ready_datasets: frozenset[str],
) -> dict[int, list[OvernightMinefieldItem]]:
    out: dict[int, list[OvernightMinefieldItem]] = {}

    if "fin_earnings_events" in ready_datasets:
        _collect_earnings_minefields(
            lake_query,
            clock=clock,
            overnight_start=overnight_start,
            instrument_ids=instrument_ids,
            out=out,
        )

    # 2. corp_insider_trade_events (new insider reduction disclosure)
    if "corp_insider_trade_events" in ready_datasets:
        ins_df = _query_active_events_safe(
            lake_query,
            "corp_insider_trade_events",
            clock=clock,
            instrument_ids=instrument_ids,
        )
    else:
        ins_df = pl.DataFrame()
    if not ins_df.is_empty() and "available_date" in ins_df.columns:
        recent = ins_df.filter(pl.col("available_date") >= pl.lit(overnight_start))
        for row in recent.iter_rows(named=True):
            if str(row.get("trade_direction") or "").lower() != "decrease":
                continue
            iid = int(row["instrument_id"])
            avail = row["available_date"]
            holder = str(row.get("holder_name") or "重要股东").strip()
            ratio = row.get("change_ratio")
            ratio_txt = (
                f" (拟/减持 {float(ratio) * 100:.2f}%)"
                if isinstance(ratio, (int, float)) and math.isfinite(ratio)
                else ""
            )
            out.setdefault(iid, []).append(
                OvernightMinefieldItem(
                    instrument_id=iid,
                    dataset_key="corp_insider_trade_events",
                    category="insider_reduction",
                    available_date=avail,
                    summary=f"隔夜新增股东减持披露: {holder}{ratio_txt}",
                )
            )

    # 3. corp_share_unlock_events (newly disclosed unlock within 30 days)
    if "corp_share_unlock_events" in ready_datasets:
        unl_df = _query_active_events_safe(
            lake_query,
            "corp_share_unlock_events",
            clock=clock,
            instrument_ids=instrument_ids,
        )
    else:
        unl_df = pl.DataFrame()
    if not unl_df.is_empty() and "available_date" in unl_df.columns:
        horizon = clock.as_of_date + timedelta(days=30)
        recent = unl_df.filter(
            (pl.col("available_date") >= pl.lit(overnight_start))
            & (pl.col("unlock_date") >= pl.lit(clock.as_of_date))
            & (pl.col("unlock_date") <= pl.lit(horizon))
        )
        for row in recent.iter_rows(named=True):
            iid = int(row["instrument_id"])
            avail = row["available_date"]
            udate = row["unlock_date"]
            ratio = row.get("unlock_share_ratio")
            ratio_txt = (
                f" 占总股本 {float(ratio) * 100:.2f}%"
                if isinstance(ratio, (int, float)) and math.isfinite(ratio)
                else ""
            )
            out.setdefault(iid, []).append(
                OvernightMinefieldItem(
                    instrument_id=iid,
                    dataset_key="corp_share_unlock_events",
                    category="share_unlock",
                    available_date=avail,
                    summary=f"隔夜新披露解禁: {udate.isoformat()}{ratio_txt}",
                )
            )

    return out


def _load_preopen_etf_unit_navs(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    etf_instrument_ids: Sequence[int],
) -> dict[int, float]:
    if not etf_instrument_ids:
        return {}
    try:
        df = lake_query.query(
            "etf_nav_daily",
            clock=clock,
            start_date=clock.as_of_date - timedelta(days=15),
            end_date=clock.as_of_date,
            instrument_ids=list(etf_instrument_ids),
        )
    except FileNotFoundError:
        return {}
    if df.is_empty() or "unit_nav" not in df.columns:
        return {}
    latest = (
        df.filter(pl.col("unit_nav").is_not_null())
        .sort("trade_date")
        .group_by("instrument_id")
        .last()
    )
    out: dict[int, float] = {}
    for row in latest.iter_rows(named=True):
        val = row.get("unit_nav")
        if isinstance(val, (int, float)) and math.isfinite(val) and val > 0.0:
            out[int(row["instrument_id"])] = float(val)
    return out


@dataclass(frozen=True, slots=True)
class OvernightDiffRequest:
    """Bundled request parameters for Wave 4 overnight diff evaluation."""

    as_of_date: date
    instrument_ids: Sequence[int]
    etf_instrument_ids: Sequence[int]
    strategy_id: str | None = None


def _build_cross_market_alert_for_group(
    *,
    ds: str,
    val_col: str,
    threshold: float,
    grp: pl.DataFrame,
    overnight_start: date,
    as_of_date: date,
    meta_by_iid: Mapping[int, InstrumentMasterRow],
) -> OvernightCrossMarketAlert | None:
    if grp.height < _MIN_POINTS_FOR_DELTA:
        return None
    prev_row = grp.row(-2, named=True)
    last_row = grp.row(-1, named=True)
    avail = last_row.get("available_date")
    if isinstance(avail, date) and avail < overnight_start:
        return None
    prev_val = float(prev_row[val_col])
    last_val = float(last_row[val_col])
    if not (math.isfinite(prev_val) and math.isfinite(last_val)):
        return None
    if ds == "rate_us_yield_daily":
        change_rate = last_val - prev_val
        move_txt = f"{change_rate * 10_000:+.1f} bps"
    else:
        if prev_val <= 0.0:
            return None
        change_rate = (last_val - prev_val) / prev_val
        move_txt = f"{change_rate * 100:+.2f}%"
    if abs(change_rate) < threshold:
        return None
    iid = int(last_row["instrument_id"])
    meta = meta_by_iid.get(iid)
    ticker = meta.vendor_code if meta is not None else str(iid)
    name = meta.name if meta is not None else ticker
    return OvernightCrossMarketAlert(
        dataset_key=ds,
        instrument_id=iid,
        ticker=ticker,
        name=name,
        trade_date=last_row["trade_date"],
        available_date=avail if isinstance(avail, date) else as_of_date,
        change_rate=change_rate,
        summary=f"{name} ({ticker}) 隔夜异动 {move_txt}",
    )


def _collect_cross_market_overnight_alerts(
    lake_query: LakeQueryService,
    reference_store: ReferenceReaderPort,
    *,
    clock: QueryClock,
    overnight_start: date,
    ready_datasets: Sequence[str],
) -> tuple[OvernightCrossMarketAlert, ...]:
    alerts: list[OvernightCrossMarketAlert] = []
    ready_set = set(ready_datasets)
    meta_by_iid = {r.instrument_id: r for r in reference_store.list_instruments()}

    for ds in WAVE4_CROSS_MARKET_DATASETS:
        if ds not in ready_set:
            continue
        threshold = _CROSS_MARKET_MOVE_THRESHOLDS[ds]
        try:
            df = lake_query.query(
                ds,
                clock=clock,
                start_date=clock.as_of_date - timedelta(days=10),
                end_date=clock.as_of_date,
            )
        except FileNotFoundError:
            continue
        val_col = "yield_rate" if ds == "rate_us_yield_daily" else "close"
        if df.is_empty() or val_col not in df.columns:
            continue
        ordered = df.filter(pl.col(val_col).is_not_null()).sort(
            ["instrument_id", "trade_date"]
        )
        groups = ordered.group_by(["instrument_id"], maintain_order=True)
        for (_iid_key,), grp in groups:
            alert = _build_cross_market_alert_for_group(
                ds=ds,
                val_col=val_col,
                threshold=threshold,
                grp=grp,
                overnight_start=overnight_start,
                as_of_date=clock.as_of_date,
                meta_by_iid=meta_by_iid,
            )
            if alert is not None:
                alerts.append(alert)
    return tuple(alerts)


def evaluate_wave4_overnight_diff(
    *,
    lake_query: LakeQueryService,
    reference_store: ReferenceReaderPort,
    catalog_store: Wave4WatermarkReaderPort | None,
    signal_store: EodSignalStorePort | None,
    request: OvernightDiffRequest,
) -> OvernightDiffSnapshot:
    """
    Independently verify morning Wave 4 readiness and compute ``PRE_OPEN(D)`` diff.

    Fail-closed guarantee: when Wave 4 is not ready, returns ``wave4_status="pending"``
    with empty minefields/alerts rather than silently claiming zero overnight risks.
    """
    as_of_date = request.as_of_date
    prev_day = _resolve_prev_trading_day(reference_store, as_of_date)
    pkg_date: date | None = None
    pkg_gen_id: int | None = None
    if signal_store is not None and request.strategy_id:
        pkg = signal_store.latest_for_strategy(
            request.strategy_id, on_or_before=prev_day
        )
        if pkg is not None:
            pkg_date = pkg.signal_date
            if pkg.data_lineage_summary is not None:
                pkg_gen_id = pkg.data_lineage_summary.max_lake_generation_id

    wave4_status, ready_ds, pending_ds, cur_gen_id = _check_wave4_readiness(
        catalog_store,
        as_of_date=as_of_date,
    )
    if wave4_status == "unavailable" or not ready_ds:
        return OvernightDiffSnapshot(
            wave4_status=wave4_status,
            wave4_ready_datasets=ready_ds,
            wave4_pending_datasets=pending_ds,
            signal_package_date=pkg_date,
            signal_package_lake_generation_id=pkg_gen_id,
            current_lake_generation_id=cur_gen_id,
            minefields_by_instrument={},
            etf_unit_nav_by_instrument={},
            cross_market_alerts=(),
        )

    ready_set = frozenset(ready_ds)
    clock = QueryClock.pre_open(as_of_date)
    overnight_start = (
        pkg_date + timedelta(days=1) if pkg_date is not None else as_of_date
    )
    minefields_raw = _collect_overnight_minefields(
        lake_query,
        clock=clock,
        overnight_start=overnight_start,
        instrument_ids=request.instrument_ids,
        ready_datasets=ready_set,
    )
    etf_navs = (
        _load_preopen_etf_unit_navs(
            lake_query,
            clock=clock,
            etf_instrument_ids=request.etf_instrument_ids,
        )
        if "etf_nav_daily" in ready_set
        else {}
    )
    cross_alerts = _collect_cross_market_overnight_alerts(
        lake_query,
        reference_store,
        clock=clock,
        overnight_start=overnight_start,
        ready_datasets=ready_ds,
    )
    return OvernightDiffSnapshot(
        wave4_status=wave4_status,
        wave4_ready_datasets=ready_ds,
        wave4_pending_datasets=pending_ds,
        signal_package_date=pkg_date,
        signal_package_lake_generation_id=pkg_gen_id,
        current_lake_generation_id=cur_gen_id,
        minefields_by_instrument={k: tuple(v) for k, v in minefields_raw.items()},
        etf_unit_nav_by_instrument=etf_navs,
        cross_market_alerts=cross_alerts,
    )
