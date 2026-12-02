"""发布后有限刷新：复用摄取完成证据，不把空响应或迟到补齐算作准时。"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
from time import sleep
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.snapshot_completion import (
    MARGIN_REQUIRED_EXCHANGES,
    attests_empty_provider_response,
    is_completed_checkpoint,
    margin_market_row_count,
)
from ditto_data.catalog.snapshot_reader import SnapshotContents
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotReader
from ditto_data.ingestion.partition_state import (
    PartitionLifecycleReader,
)
from ditto_data.ingestion.published_refresh_evidence import (
    PublishedRefreshEvidenceStore,
)
from ditto_data.models.source_codes import (
    COMMODITY_CODE_TO_INSTRUMENT_ID,
    VIX_CODE_TO_INSTRUMENT_ID,
)

from ditto_application.catalog_freshness import (
    completed_covering_snapshot,
    covering_snapshots,
)
from ditto_application.exceptions import AppProcessError, AppQueryError
from ditto_application.processes.ingestion.commodity_fetcher import FRED_COMMODITY_CODES
from ditto_application.processes.ingestion.eod_readiness import target_session_rows
from ditto_application.processes.ingestion.source_selection import (
    IngestionCoordinatorLike,
)
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.provider_snapshot import ProviderSnapshotQuery

SHANGHAI = ZoneInfo("Asia/Shanghai")
MARGIN_MORNING_WINDOW = (time(8, 30), time(9, 15))
MARGIN_FIRST_FETCH = time(9, 50)
_MARGIN_FIRST_FETCH_WINDOW = timedelta(minutes=30)

# 票 local-020：B1 晨窗（08:30–09:15）自 2026-11-06 起与供应商实际发布
# 时刻失配（漂移到 D+1 晚间甚至更晚，11-14 03:05 对 11-13 仍 SUCCESS 0 行
# 实测）。加晚间刷新拍（21:30–22:30，部署在 21:55 与 EOD 同刻）：发布后
# 立即取，把愈合延迟从「下一次凌晨 repair」压到当晚；09:15 finalize 保留
# fail-closed——发布晚于官方口径 T+1 上午就照实报警，迟到证据链不断。
MARGIN_EVENING_WINDOW = (time(21, 30), time(22, 30))


class PublishedRefreshProcess:
    """既有摄取入口的发布后检查与截止留证。"""

    def __init__(
        self,
        *,
        coordinator: IngestionCoordinatorLike,
        calendar: MetadataQueryFacade,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        audit: ProviderSnapshotQuery,
        evidence: PublishedRefreshEvidenceStore,
        fred_series: tuple[str, ...],
    ) -> None:
        self._coordinator = coordinator
        self._calendar = calendar
        self._snapshots = snapshots
        self._lifecycle = lifecycle
        self._audit = audit
        self._evidence = evidence
        self._fred_series = fred_series

    def margin(
        self, *, scheduled_day: str, finalize: bool, first_fetch_on: date | None = None
    ) -> dict[str, object]:
        """只刷新上个交易日两融；晨窗后晚间拍再补一次，完整留存每次观察。"""
        now = datetime.now(SHANGHAI)
        if now.tzinfo is None:
            raise AppProcessError("published refresh needs an aware execution time")
        now = now.astimezone(SHANGHAI)
        day = datetime.fromisoformat(scheduled_day).date()
        calendar = self._calendar.calendar_status(day.isoformat())
        if calendar != "open":
            return {
                "status": "not_trading_day"
                if calendar == "closed"
                else "calendar_missing",
                "scheduled_day": scheduled_day,
            }
        target_day, known = self._calendar.previous_session_or_gap(day)
        if not known:
            return {
                "status": "calendar_missing",
                "scheduled_day": scheduled_day,
                "trade_date": target_day.isoformat(),
            }
        target = target_day.isoformat()
        if first_fetch_on is not None and day >= first_fetch_on:
            return self._margin_after_cutover(day, target, now, finalize=finalize)
        release = datetime.combine(day, MARGIN_MORNING_WINDOW[0], SHANGHAI)
        deadline = datetime.combine(day, MARGIN_MORNING_WINDOW[1], SHANGHAI)
        evening_open = datetime.combine(day, MARGIN_EVENING_WINDOW[0], SHANGHAI)
        evening_close = datetime.combine(day, MARGIN_EVENING_WINDOW[1], SHANGHAI)
        if now < release:
            raise AppProcessError("margin refresh cannot run before publication window")
        if finalize and now < deadline:
            now = self._wait_for_margin_cutoff(scheduled_day, target, now, deadline)
        in_morning = release <= now < deadline
        in_evening = evening_open <= now < evening_close
        # phase 报告「本次观察所处档口」：窗口外（午后/深夜）的留证运行
        # 标为 outside，不冒充晨窗。deadline 当拍（09:15:00 整）归 morning
        # ——finalize 的截止观察是晨窗档口本身的收口（对抗轴 F4）。
        phase = (
            "evening"
            if in_evening
            else ("morning" if release <= now <= deadline else "outside")
        )
        status = self._margin_evidence(target, release, deadline, now=now)
        attempted = False
        error: str | None = None
        needs_fetch = not status["latest_ready"] if in_evening else not status["ready"]
        if needs_fetch and not finalize and (in_morning or in_evening):
            attempted = True
            error = self._fetch_margin(target)
            status = self._margin_evidence(
                target, release, deadline, now=datetime.now(SHANGHAI)
            )
        now = datetime.now(SHANGHAI).astimezone(SHANGHAI)
        report: dict[str, object] = {
            "dataset": "margin_trading",
            "source": "tushare",
            "trade_date": target,
            "scheduled_day": scheduled_day,
            "recorded_at": now.isoformat(),
            "deadline": deadline.isoformat(),
            "phase": phase,
            "final": finalize,
            "attempted": attempted,
            "error": error,
            **status,
        }
        # 每次观察不可覆盖，尤其不能用迟到成功覆盖截止失败。
        self._evidence.record("margin", report)
        if finalize and not status["ready"]:
            raise AppProcessError(
                f"margin {target}: not ready by {deadline.isoformat()}"
            )
        return report

    def _margin_after_cutover(
        self, day: date, target: str, now: datetime, *, finalize: bool
    ) -> dict[str, object]:
        first_fetch_at = datetime.combine(day, MARGIN_FIRST_FETCH, SHANGHAI)
        context = {"scheduled_day": day.isoformat(), "trade_date": target}
        if finalize or now < first_fetch_at:
            return {**context, "status": "not_due"}
        for phase, start, end in (
            (
                "first_fetch",
                first_fetch_at,
                first_fetch_at + _MARGIN_FIRST_FETCH_WINDOW,
            ),
            (
                "evening",
                datetime.combine(day, MARGIN_EVENING_WINDOW[0], SHANGHAI),
                datetime.combine(day, MARGIN_EVENING_WINDOW[1], SHANGHAI),
            ),
        ):
            if not start <= now < end:
                continue
            with self._evidence.lock_margin(day, phase):
                if first := self._evidence.read_margin(day, phase):
                    if first["trade_date"] != target:
                        raise AppProcessError(
                            "margin refresh receipt has the wrong business date"
                        )
                    return first
                actual = datetime.now(SHANGHAI)
                if actual >= end:
                    break
                receipt = self._margin_refresh_receipt(
                    day, target, first_fetch_at, actual, phase
                )
                return self._evidence.record_margin(day, phase, receipt)
        return {**context, "status": "outside"}

    def _margin_refresh_receipt(
        self,
        day: date,
        target: str,
        first_fetch_at: datetime,
        now: datetime,
        phase: str,
    ) -> dict[str, object]:
        status = self._margin_evidence(target, first_fetch_at, first_fetch_at, now=now)
        attempted = not status["latest_ready"]
        error = self._fetch_margin(target) if attempted else None
        checked_at = datetime.now(SHANGHAI)
        if attempted:
            status = self._margin_evidence(
                target, first_fetch_at, first_fetch_at, now=checked_at
            )
        outcome = (
            "complete"
            if status["latest_ready"]
            else "incomplete_market"
            if error == "MARGIN_COVERAGE_PENDING"
            else status["latest_status"]
        )
        return {
            "dataset": "margin_trading",
            "source": "tushare",
            "trade_date": target,
            "scheduled_day": day.isoformat(),
            "recorded_at": checked_at.isoformat(),
            "first_fetch_at": first_fetch_at.isoformat(),
            "phase": phase,
            "attempted": attempted,
            "error": error,
            "status": outcome,
            "latest": status["latest"],
        }

    def _fetch_margin(self, target: str) -> str | None:
        try:
            result = self._coordinator.ingest_date("margin_trading", target, force=True)
        except Exception as exc:
            return f"{type(exc).__name__}: {exc}"
        return (result.error or result.message) if result.status == "failed" else None

    def _wait_for_margin_cutoff(
        self, scheduled_day: str, target: str, now: datetime, deadline: datetime
    ) -> datetime:
        self._evidence.record(
            "margin",
            {
                "dataset": "margin_trading",
                "source": "tushare",
                "trade_date": target,
                "scheduled_day": scheduled_day,
                "recorded_at": now.isoformat(),
                "deadline": deadline.isoformat(),
                "phase": "morning",
                "status": "waiting_for_cutoff",
                "final": False,
                "attempted": False,
            },
        )
        while now < deadline:
            sleep((deadline - now).total_seconds())
            now = datetime.now(SHANGHAI)
        return now

    def _margin_evidence(
        self, target: str, release: datetime, deadline: datetime, *, now: datetime
    ) -> dict[str, object]:
        return MarginReadinessQuery(
            self._snapshots, self._lifecycle, self._audit.read_for_audit
        ).read(target, release, deadline, cutoff=now)

    def fred(self, *, day: str) -> dict[str, object]:
        """分别验收宏观与商品，保留每腿结果；任一失败令任务失败。"""
        if not self._fred_series:
            raise AppProcessError("FRED refresh requires configured series")
        datasets: dict[str, dict[str, object]] = {}
        errors: dict[str, str] = {}
        for dataset in ("macro_indicators", "commodity_daily"):
            try:
                datasets[dataset] = self._fred_dataset(dataset, day)
            except Exception as exc:
                errors[dataset] = f"{type(exc).__name__}: {exc}"
                datasets[dataset] = {"error": errors[dataset]}
        report: dict[str, object] = {
            "recorded_at": datetime.now(SHANGHAI).isoformat(),
            "day": day,
            "source": "fred",
            "datasets": datasets,
            "errors": errors,
        }
        self._evidence.record("fred", report)
        if errors:
            raise AppProcessError(f"FRED refresh incomplete: {errors}")
        return report

    def _fred_dataset(self, dataset: str, day: str) -> dict[str, object]:
        result = self._coordinator.ingest_date(dataset, day, force=True)
        if result.status != "success":
            raise AppProcessError(result.error or result.message)
        snapshot = completed_covering_snapshot(
            self._snapshots,
            self._lifecycle,
            dataset=dataset,
            source="fred",
            trade_date=day,
        )
        if snapshot is None or snapshot.row_count == 0:
            raise AppProcessError(
                "FRED refresh has no nonempty completed source evidence"
            )
        frame = self._audit.read_for_audit(snapshot.snapshot_id).frame
        if dataset == "macro_indicators":
            keys, date_column = ["indicator_code", "frequency"], "date"
            frame = frame.drop_nulls(["value", "date", "frequency"])
            missing = sorted(set(self._fred_series) - set(frame["indicator_code"]))
        else:
            keys, date_column = ["instrument_id"], "trade_date"
            mapping = COMMODITY_CODE_TO_INSTRUMENT_ID | VIX_CODE_TO_INSTRUMENT_ID
            frame = frame.drop_nulls(["close", "trade_date"])
            present = set(frame["instrument_id"])
            missing = sorted(
                code for code in FRED_COMMODITY_CODES if mapping[code] not in present
            )
        if missing:
            raise AppProcessError(
                f"FRED {dataset} missing configured series: {missing}"
            )
        latest = (
            frame.group_by(keys)
            .agg(pl.col(date_column).max().cast(pl.String).alias("latest_date"))
            .sort(keys)
            .to_dicts()
        )
        return {
            "snapshot_id": snapshot.snapshot_id,
            "rows": frame.height,
            "latest": latest,
            "missing_series": missing,
        }


@dataclass(frozen=True, slots=True)
class MarginReceipt:
    """Retained target-session rows and the cutoff-qualified completion."""

    snapshot_id: str
    rows: int
    exchanges: tuple[str, ...]
    observed_at: str
    completed_at: str

    @property
    def market_complete(self) -> bool:
        """Margin publication must cover the required exchanges."""
        return MARGIN_REQUIRED_EXCHANGES.issubset(self.exchanges)


class MarginReadinessQuery:
    """Evaluate the morning deadline independently of current usable evidence."""

    def __init__(
        self,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        read: Callable[[str], SnapshotContents],
    ) -> None:
        self._snapshots = snapshots
        self._lifecycle = lifecycle
        self._read = read

    def read(
        self, target: str, release: datetime, deadline: datetime, *, cutoff: datetime
    ) -> dict[str, object]:
        """Select a positive two-market receipt separately for each cutoff."""
        morning: list[tuple[datetime, MarginReceipt]] = []
        latest: list[tuple[datetime, MarginReceipt]] = []
        empty: list[tuple[datetime, str]] = []
        incomplete_market: list[datetime] = []
        stored_unverified = False
        deadline_unverified = False
        for snapshot in covering_snapshots(
            self._snapshots,
            dataset="margin_trading",
            source="tushare",
            trade_date=target,
        ):
            if snapshot.margin_requalified_from is not None:
                continue  # Archive qualification cannot establish supplier publication.
            observations = [
                observed
                for observed in snapshot.observations or (snapshot.created_at,)
                if observed <= cutoff
            ]
            if not observations or snapshot.created_at > cutoff:
                continue
            if snapshot.row_count == 0:
                if attests_empty_provider_response(snapshot):
                    empty.extend((time, snapshot.snapshot_id) for time in observations)
                continue
            if snapshot.margin_observed_market_gap(target):
                incomplete_market.extend(observations)
                continue
            completed = min(
                (
                    checkpoint.updated_at
                    for checkpoint in self._lifecycle.list_complete(
                        dataset_id=snapshot.dataset_id,
                        source=snapshot.source,
                        complete_evidence_id=snapshot.snapshot_id,
                    )
                    if is_completed_checkpoint(checkpoint, snapshot, cutoff)
                ),
                default=None,
            )
            if completed is None:
                continue
            on_time = (
                [
                    observed
                    for observed in observations
                    if release <= observed <= deadline
                ]
                if completed <= deadline
                else []
            )
            row_count = margin_market_row_count(snapshot, target)
            if row_count is None:
                stored_unverified = True
                deadline_unverified |= bool(on_time)
                continue
            receipt = self._receipt(snapshot, target, max(observations), completed)
            if receipt is None or receipt.rows != row_count:
                stored_unverified = True
                deadline_unverified |= bool(on_time)
                continue
            # Re-observing identical bytes preserves the original availability.
            latest.append(
                (
                    max((*observations, completed)),
                    replace(receipt, observed_at=min(observations).isoformat()),
                )
            )
            morning.extend(
                (moment, replace(receipt, observed_at=moment.isoformat()))
                for moment in sorted(set(on_time))
            )

        morning_receipt = _margin_best(morning)
        latest_receipt = _margin_best(latest)
        ready = morning_receipt is not None and morning_receipt.market_complete
        latest_ready = _margin_currently_complete(latest, incomplete_market)
        return {
            "ready": ready,
            "on_time": ready,
            "status": "complete"
            if ready
            else "stored_unverified"
            if deadline_unverified
            else "pending_publication"
            if cutoff < deadline
            else "pending_or_late",
            "latest_ready": latest_ready,
            "latest_status": (
                _margin_latest_status(latest_receipt, deadline)
                if latest_ready and latest_receipt is not None
                else "incomplete_market"
                if latest_receipt is not None or incomplete_market
                else "stored_unverified"
                if stored_unverified
                else "pending_publication"
            ),
            "morning": asdict(morning_receipt) if morning_receipt is not None else None,
            "morning_observations": [
                asdict(item) for _, item in sorted(morning, key=lambda pair: pair[0])
            ],
            "empty_observations": [
                {
                    "snapshot_id": snapshot_id,
                    "observed_at": moment.isoformat(),
                    "rows": 0,
                }
                for moment, snapshot_id in sorted(set(empty))
            ],
            "latest": asdict(latest_receipt) if latest_receipt is not None else None,
            **(
                asdict(latest_receipt)
                if latest_receipt is not None
                else {"snapshot_id": None}
            ),
        }

    def _receipt(
        self,
        snapshot: ProviderSnapshot,
        target: str,
        observed: datetime,
        completed: datetime,
    ) -> MarginReceipt | None:
        try:
            frame = target_session_rows(
                self._read(snapshot.snapshot_id).frame,
                date.fromisoformat(target),
            )
        except (AppQueryError, OSError, ValueError):
            return None
        exchanges: tuple[str, ...] = ()
        if "source_ticker" in frame.columns:
            exchanges = tuple(
                sorted(
                    set(frame["source_ticker"].str.split(".").list.last().drop_nulls())
                )
            )
        return MarginReceipt(
            snapshot.snapshot_id,
            frame.height,
            exchanges,
            observed.isoformat(),
            completed.isoformat(),
        )


def _margin_latest_status(receipt: MarginReceipt, deadline: datetime) -> str:
    available = max(
        datetime.fromisoformat(receipt.observed_at),
        datetime.fromisoformat(receipt.completed_at),
    )
    return "complete" if available <= deadline else "late_complete"


def _margin_currently_complete(
    candidates: list[tuple[datetime, MarginReceipt]], gaps: list[datetime]
) -> bool:
    last_complete = max(
        (available for available, receipt in candidates if receipt.market_complete),
        default=None,
    )
    return last_complete is not None and (not gaps or last_complete > max(gaps))


def _margin_best(
    candidates: list[tuple[datetime, MarginReceipt]],
) -> MarginReceipt | None:
    best = max(
        candidates,
        key=lambda item: (item[1].market_complete, item[0], item[1].snapshot_id),
        default=None,
    )
    return best[1] if best is not None else None
