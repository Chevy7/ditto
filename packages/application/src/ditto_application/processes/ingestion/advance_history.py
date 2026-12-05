"""Advance the workstation's full-market A-share release after a closed session."""

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from math import isfinite
from time import perf_counter
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.instrument import InstrumentIngestParams
from ditto_platform.foundation import logger

from ditto_application.exceptions import AppBuilderError, AppProcessError
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
    freeze_membership_intervals,
    freeze_roster,
)
from ditto_application.processes.ingestion.prepare_history import (
    HistoryPreparationRequest,
    PrepareCanonicalHistory,
)
from ditto_application.published_history import PublishedHistoryScope
from ditto_application.queries.published_paper_inputs import (
    has_native_etf_price_limits,
    read_published_etf_price_limits,
)

CLOSE_ETF_HISTORY = "csi_etf_broad"
_ETF_INITIAL_WARMUP = timedelta(days=400)


def _has_rule_derived_etf_limits(row: dict[str, object]) -> bool:
    """Recognize bands already checked by ordinary ETF execution preparation."""
    up, down = row.get("limit_up"), row.get("limit_down")
    return (
        row.get("price_limit_source") == "rule_derived"
        and row.get("execution_gap") is None
        and row.get("limit_source_snapshot_id") is None
        and isinstance(up, (float, int))
        and isinstance(down, (float, int))
        and isfinite(up)
        and 0 < down < up
    )


class AdvanceAShareHistory:
    """Extend the existing reviewed history using retained source evidence."""

    def __init__(
        self,
        metadata: MetadataService,
        canonical: CanonicalDataService,
        prepare: PrepareCanonicalHistory,
    ) -> None:
        self._metadata = metadata
        self._canonical = canonical
        self._prepare = prepare

    def run(
        self,
        trade_date: str,
        *,
        include_fundamentals: bool | None = None,
        include_valuation: bool = False,
        on_publish: Callable[[datetime], None] | None = None,
    ) -> str | None:
        """Return an exact version only after the requested session is published."""
        day = date.fromisoformat(trade_date)
        close = datetime.combine(day, time(15), ZoneInfo("Asia/Shanghai"))
        if datetime.now(UTC) < close:
            raise AppProcessError(f"A-share session has not closed: {trade_date}")

        if not self.is_trading_session(trade_date):
            return None
        previous = self._canonical.bind(scope_key=FULL_A_SHARE_HISTORY)
        scope = PublishedHistoryScope.model_validate(previous.manifest.inputs.context)
        if scope.asset_class != "stock" or scope.source != "tushare":
            raise AppProcessError(
                "the current A-share release is not a Tushare stock history"
            )
        statements = {"income_statement", "balance_sheet"}
        published = previous.manifest.datasets.keys()
        fundamentals = (
            statements <= published
            if include_fundamentals is None
            else include_fundamentals
        )
        required: set[str] = set(statements) if fundamentals else set()
        if include_valuation:
            required.add("valuation_metrics")
        if day < scope.execution_start:
            raise AppProcessError(
                f"session outside published execution history: {trade_date}"
            )
        if day <= scope.end and required <= published:
            return previous.version_id
        if day < scope.end:
            raise AppProcessError("cannot replace a newer A-share publication")
        extending = day > scope.end
        sessions = (
            tuple(
                self._metadata.list_trading_days(
                    (scope.end + timedelta(days=1)).isoformat(), trade_date
                )
            )
            if extending
            else ()
        )
        return self._prepare.run(
            HistoryPreparationRequest(
                universe=FULL_A_SHARE_HISTORY,
                asset_class="stock",
                start=scope.start.isoformat(),
                end=trade_date,
                trading_from=scope.execution_start.isoformat(),
                include_fundamentals=fundamentals,
                include_valuation=include_valuation,
                include_classification="industry_mapping" in previous.manifest.datasets,
                benchmark={
                    code: InstrumentId(iid) for code, iid in scope.benchmark_ids.items()
                },
            ),
            advance_from=previous.version_id if extending else None,
            required_sessions=sessions,
            on_publish=on_publish,
        )

    def is_trading_session(self, trade_date: str) -> bool:
        """Read exact session evidence from the retained calendar."""
        calendar = self._metadata.calendar
        observed = calendar.list_calendar_range(
            start=trade_date, end=trade_date, only_open=False
        )
        if observed.is_empty():
            raise AppProcessError(f"missing trading calendar evidence: {trade_date}")
        return calendar.is_trading_day(trade_date)


class PublishCloseHistory:
    """Publish qualified daily scopes or an explicitly joint release."""

    def __init__(
        self,
        canonical: CanonicalDataService,
        advance: AdvanceAShareHistory,
        prepare: PrepareCanonicalHistory,
        metadata: MetadataService,
        snapshots: SnapshotReadService,
    ) -> None:
        self._canonical = canonical
        self._advance = advance
        self._prepare = prepare
        self._metadata = metadata
        self._snapshots = snapshots

    def missing_etf_dividend_tails(
        self, trade_date: str
    ) -> tuple[InstrumentIngestParams, ...]:
        """Refresh only the unobserved tail of the actual publishing roster."""
        day = date.fromisoformat(trade_date)
        try:
            previous = self._canonical.bind(scope_key=CLOSE_ETF_HISTORY)
        except ValueError:
            start = (day - _ETF_INITIAL_WARMUP).isoformat()
        else:
            start = PublishedHistoryScope.model_validate(
                previous.manifest.inputs.context
            ).start.isoformat()
        intervals = freeze_membership_intervals(
            self._metadata, CLOSE_ETF_HISTORY, start=start, end=trade_date
        )
        cutoff = datetime.now(UTC)
        candidates = tuple(
            snapshot
            for snapshot in self._snapshots.list_snapshots(
                dataset_id="etf_dividend", source="tushare"
            )
            if snapshot.created_at <= cutoff and snapshot.payload_retained
        )
        complete = self._snapshots.completed_ids(candidates, cutoff)
        last: dict[str, str] = {}
        for snapshot in candidates:
            if snapshot.snapshot_id not in complete:
                continue
            for ticker in snapshot.source_ticker_scope:
                last[ticker] = max(last.get(ticker, ""), snapshot.request_end)
        gaps: list[InstrumentIngestParams] = []
        for row in freeze_roster(
            self._metadata, intervals, start=start, source="tushare"
        ):
            ticker = str(row["source_ticker"])
            first = (
                date.fromisoformat(last[ticker]) + timedelta(days=1)
                if ticker in last
                else date.fromisoformat(str(row["list_date"]))
            )
            if first <= day:
                gaps.append(
                    InstrumentIngestParams(
                        instrument_id=InstrumentId(int(str(row["instrument_id"]))),
                        start_date=first.isoformat(),
                        end_date=trade_date,
                    )
                )
        return tuple(gaps)

    def run_scope(
        self,
        trade_date: str,
        scope_key: str,
        verify: Callable[[dict[str, str]], None],
    ) -> dict[str, str]:
        """Commit one exact daily scope without moving the other pointer."""
        day = date.fromisoformat(trade_date)
        if scope_key not in {FULL_A_SHARE_HISTORY, CLOSE_ETF_HISTORY}:
            raise AppProcessError(f"unsupported close scope: {scope_key}")
        if datetime.now(UTC) < datetime.combine(
            day, time(15), ZoneInfo("Asia/Shanghai")
        ):
            raise AppProcessError(f"session has not closed: {trade_date}")
        if not self._advance.is_trading_session(trade_date):
            return {}

        with self._canonical.publication_batch():
            current = self._canonical.current_version_ids()
            previous = {scope_key: current[scope_key]} if scope_key in current else {}
            version = (
                self._advance.run(
                    trade_date, include_fundamentals=True, include_valuation=True
                )
                if scope_key == FULL_A_SHARE_HISTORY
                else self._prepare_etf(trade_date)
            )
            if version is None:
                return {}
            versions = {scope_key: version}
            self._qualify(day, versions)
            verify(versions)
            self._canonical.register_release(day, versions, previous)
        return versions

    def run(
        self,
        trade_date: str,
        verify: Callable[[dict[str, str]], None],
        *,
        historical_stock: str | None = None,
        on_publish: Callable[[dict[str, datetime]], None] | None = None,
    ) -> dict[str, str]:
        """Keep both predecessors visible until all scoped checks complete."""
        day = date.fromisoformat(trade_date)
        archive = historical_stock is not None
        scopes = (FULL_A_SHARE_HISTORY, CLOSE_ETF_HISTORY)
        with self._canonical.publication_batch(retain_current=archive):
            previous = {
                scope: prior
                for scope in scopes
                if (prior := self._canonical.current_for_preparation(scope)) is not None
            }
            if archive and (
                len(previous) != len(scopes)
                or any(
                    PublishedHistoryScope.model_validate(
                        prior.manifest.inputs.context
                    ).end
                    <= day
                    for prior in previous.values()
                )
            ):
                raise AppProcessError(
                    "archive repair requires newer active releases in both scopes"
                )
            predecessors = {
                scope: prior.version_id
                for scope, prior in (
                    self._canonical.release_registrations(day) if archive else previous
                ).items()
            }
            preparing = perf_counter()
            if historical_stock is not None:
                stock = historical_stock
                predecessors[FULL_A_SHARE_HISTORY] = stock
            else:
                stock = self._advance.run(
                    trade_date, include_fundamentals=True, include_valuation=True
                )
            if stock is None:
                return {}
            etf = self._prepare_etf(trade_date, stock, archive=archive)
            versions = {FULL_A_SHARE_HISTORY: stock, CLOSE_ETF_HISTORY: etf}
            qualifying = perf_counter()
            self._qualify(day, versions, archive=archive)
            verify({CLOSE_ETF_HISTORY: etf} if archive else versions)
            registering = perf_counter()
            registration = self._canonical.register_release(
                day, versions, predecessors, retain_unchanged=archive
            )
        logger.info(
            "Close publication stages completed",
            event="close_publication_stages_completed",
            trade_date=trade_date,
            preparation_seconds=qualifying - preparing,
            qualification_seconds=registering - qualifying,
            registration_and_commit_seconds=perf_counter() - registering,
        )
        if on_publish is not None:
            on_publish(
                {
                    scope: fact.registered_at
                    for scope, fact in registration.items()
                    if fact.registered_at is not None
                }
            )
        return versions

    def _qualify(
        self, day: date, versions: dict[str, str], *, archive: bool = False
    ) -> None:
        for scope_key, version_id in versions.items():
            bound = self._canonical.bind(version_id, scope_key=scope_key)
            scope = PublishedHistoryScope.model_validate(bound.manifest.inputs.context)
            if scope.end != day:
                raise AppProcessError(f"{scope_key} has no exact release for {day}")
            self._canonical.verify_objects(bound)
            if scope_key == CLOSE_ETF_HISTORY and not archive:
                self._require_etf_price_limits(day, bound, allow_derived=True)

    def _require_etf_price_limits(
        self, day: date, bound: BoundPublication, *, allow_derived: bool = False
    ) -> None:
        registered = self._canonical.release_registrations(day).get(CLOSE_ETF_HISTORY)
        if (
            allow_derived
            and registered is not None
            and registered.version_id == bound.version_id
        ):
            return
        # Native observations are pinned at the publication cutoff. The existing
        # execution bars and price limits carry the next calendar day's knowledge date.
        native = read_published_etf_price_limits(
            self._canonical, bound, day, day + timedelta(days=1)
        )
        session = self._canonical.read(
            bound, "etf_execution", CanonicalRead(start=day, end=day)
        )
        missing: list[dict[str, object]] = []
        for row in session.filter(pl.col("volume") > 0).iter_rows(named=True):
            limits = native.get(int(row["instrument_id"]))
            if has_native_etf_price_limits(bound, row, limits):
                continue
            if allow_derived and limits is None and _has_rule_derived_etf_limits(row):
                continue
            missing.append(row)
        if missing:
            affected = ", ".join(
                str(row.get("source_ticker", row["instrument_id"]))
                for row in missing[:5]
            )
            pending = all(
                row.get("execution_gap") != "unverified_price_limit" for row in missing
            )
            raise AppBuilderError(
                f"ETF 当日涨跌停价未通过核验 · {len(missing)} 只"
                + f" · {day} · {affected}",
                details={
                    "close_inputs_pending": pending,
                    "missing_etf_limit_day": day.isoformat() if pending else None,
                },
            )

    def _registered_derived_etf_session(
        self, day: date
    ) -> tuple[BoundPublication, pl.DataFrame] | None:
        current = self._canonical.current_for_preparation(CLOSE_ETF_HISTORY)
        registered = self._canonical.release_registrations(day).get(CLOSE_ETF_HISTORY)
        if (
            current is None
            or registered is None
            or registered.version_id != current.version_id
        ):
            return None
        traded = self._canonical.read(
            current, "etf_execution", CanonicalRead(start=day, end=day)
        ).filter(pl.col("volume") > 0)
        if (
            "price_limit_source" not in traded.columns
            or not traded.select(
                pl.col("price_limit_source").eq("rule_derived").any()
            ).item()
        ):
            return None
        return current, traded

    def etf_native_limits_pending(self, day: date) -> bool:
        """Report whether the active ordinary release still uses derived bands."""
        return self._registered_derived_etf_session(day) is not None

    def can_refresh_etf_native_limits(self, day: date) -> bool:
        """Check fresh native prices for every traded ETF in the active release."""
        pending = self._registered_derived_etf_session(day)
        if pending is None:
            return False
        current, traded = pending
        if "source_ticker" not in traded.columns:
            return False
        expected = set(traded.select("source_ticker", "limit_up", "limit_down").rows())
        target = day.isoformat()
        candidates = tuple(
            snapshot
            for snapshot in self._snapshots.list_snapshots(
                dataset_id="etf_limit", source="tushare"
            )
            if snapshot.market_wide
            and snapshot.request_start <= target <= snapshot.request_end
            and snapshot.payload_retained
            and snapshot.snapshot_id not in current.manifest.inputs.source_observations
        )
        if not candidates:
            return False
        cutoff = datetime.now(UTC)
        completed = self._snapshots.completed_ids(candidates, cutoff)
        earlier = self._snapshots.completed_ids(
            candidates, current.manifest.inputs.source_cutoff
        )
        for identity in completed - earlier:
            frame = self._snapshots.read(identity, completed_before=cutoff).frame
            if not {"trade_date", "source_ticker", "up_limit", "down_limit"}.issubset(
                frame.columns
            ):
                continue
            prices = frame.filter(pl.col("trade_date") == day).select(
                "source_ticker", "up_limit", "down_limit"
            )
            if prices[
                "source_ticker"
            ].n_unique() == prices.height and expected.issubset(prices.iter_rows()):
                return True
        return False

    def _qualified_same_day_etf(self, day: date, previous: BoundPublication) -> bool:
        registered = self._canonical.release_registrations(day).get(CLOSE_ETF_HISTORY)
        if registered is not None and registered.version_id == previous.version_id:
            return True
        try:
            self._require_etf_price_limits(day, previous)
        except AppBuilderError:
            # Same-day research may have been staged before the close inputs arrived.
            return False
        return True

    def _prepare_etf(
        self, trade_date: str, stock: str | None = None, *, archive: bool = False
    ) -> str:
        day = date.fromisoformat(trade_date)
        native_refresh = False
        previous = self._canonical.current_for_preparation(CLOSE_ETF_HISTORY)
        if previous is not None:
            scope = PublishedHistoryScope.model_validate(
                previous.manifest.inputs.context
            )
            if scope.asset_class != "etf" or scope.source != "tushare":
                raise AppProcessError(
                    "the current ETF release is not a Tushare history"
                )
            if day <= scope.end and not archive:
                if day < scope.end:
                    return previous.version_id
                native_refresh = self.can_refresh_etf_native_limits(day)
                if not native_refresh and self._qualified_same_day_etf(day, previous):
                    return previous.version_id
            start, trading_from = scope.start, scope.execution_start
            benchmark = scope.benchmark_ids.get("000300.SH")
        else:
            start, trading_from = day - _ETF_INITIAL_WARMUP, day
            benchmark = (
                PublishedHistoryScope.model_validate(
                    self._canonical.bind(stock).manifest.inputs.context
                ).benchmark_ids.get("000300.SH")
                if stock is not None
                else self._metadata.resolve_instrument_id(
                    "000300.SH", "tushare", trade_date
                )
            )
        if benchmark is None:
            raise AppProcessError("close ETF publication lacks the CSI 300 benchmark")
        version = self._prepare.run(
            HistoryPreparationRequest(
                universe=CLOSE_ETF_HISTORY,
                asset_class="etf",
                start=start.isoformat(),
                end=trade_date,
                trading_from=trading_from.isoformat(),
                benchmark={"000300.SH": InstrumentId(benchmark)},
            )
        )
        if native_refresh:
            self._require_etf_price_limits(
                day, self._canonical.bind(version, scope_key=CLOSE_ETF_HISTORY)
            )
        return version
