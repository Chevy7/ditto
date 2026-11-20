"""Advance the workstation's full-market A-share release after a closed session."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ditto_data.models.ingestion import IngestionResult
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.instrument import InstrumentIngestParams

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.processes.ingestion.prepare_history import (
    HistoryPreparationRequest,
    PrepareCanonicalHistory,
)
from ditto_application.processes.ingestion.source_selection import (
    IngestionCoordinatorLike,
)
from ditto_application.published_history import PublishedHistoryScope


class AdvanceAShareHistory:
    """Collect missing close facts and extend the existing reviewed history."""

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
        coordinator: IngestionCoordinatorLike | None = None,
        *,
        include_fundamentals: bool | None = None,
    ) -> str | None:
        """Return an exact version only after the requested session is published."""
        day = date.fromisoformat(trade_date)
        close = datetime.combine(day, time(15), ZoneInfo("Asia/Shanghai"))
        if datetime.now(UTC) < close:
            raise AppProcessError(f"A-share session has not closed: {trade_date}")

        if not self._is_trading_session(coordinator, trade_date):
            return None
        previous = self._canonical.bind(scope_key=FULL_A_SHARE_HISTORY)
        scope = PublishedHistoryScope.model_validate(previous.manifest.inputs.context)
        if scope.asset_class != "stock" or scope.source != "tushare":
            raise AppProcessError(
                "the current A-share release is not a Tushare stock history"
            )
        if day <= scope.end:
            if day < scope.execution_start:
                raise AppProcessError(
                    f"session outside published execution history: {trade_date}"
                )
            return previous.version_id

        start = (scope.end + timedelta(days=1)).isoformat()
        sessions = tuple(self._metadata.list_trading_days(start, trade_date))
        fundamentals = include_fundamentals
        if fundamentals is None:
            fundamentals = {
                "income_statement",
                "balance_sheet",
            } <= previous.manifest.datasets.keys()
        if coordinator is not None:
            self._collect_inputs(coordinator, trade_date, scope, sessions, fundamentals)

        return self._prepare.run(
            HistoryPreparationRequest(
                universe=FULL_A_SHARE_HISTORY,
                asset_class="stock",
                start=scope.start.isoformat(),
                end=trade_date,
                trading_from=scope.execution_start.isoformat(),
                include_fundamentals=fundamentals,
                include_classification="industry_mapping" in previous.manifest.datasets,
                benchmark={
                    code: InstrumentId(iid) for code, iid in scope.benchmark_ids.items()
                },
            ),
            advance_from=previous.version_id,
            required_sessions=sessions,
        )

    def _collect_inputs(
        self,
        coordinator: IngestionCoordinatorLike,
        trade_date: str,
        scope: PublishedHistoryScope,
        sessions: tuple[str, ...],
        fundamentals: bool,
    ) -> None:
        day = date.fromisoformat(trade_date)
        start = (scope.end + timedelta(days=1)).isoformat()
        calendar_end = day + timedelta(days=31)
        if calendar_end.year != day.year:
            _require(coordinator.ingest_date("calendar", f"{calendar_end.year}-01-01"))
        _require(coordinator.ingest_date("stock_basic", trade_date), nonempty=True)
        for session in sessions:
            for dataset in ("stock_daily", "stock_status", "adj_factor", "stock_limit"):
                _require(coordinator.ingest_date(dataset, session), nonempty=True)
        self._collect_announcements(
            coordinator, scope.end, day, fundamentals=fundamentals
        )
        for ticker in scope.benchmark_ids:
            _require(
                coordinator.ingest_by_instrument(
                    "index_daily",
                    InstrumentIngestParams(
                        standard_ticker=ticker, start_date=start, end_date=trade_date
                    ),
                ),
                nonempty=True,
            )

    def _is_trading_session(
        self, coordinator: IngestionCoordinatorLike | None, trade_date: str
    ) -> bool:
        calendar = self._metadata.calendar
        observed = calendar.list_calendar_range(
            start=trade_date, end=trade_date, only_open=False
        )
        if observed.is_empty() and coordinator is not None:
            _require(
                coordinator.ingest_date("calendar", trade_date, force=True),
                nonempty=True,
            )
            observed = calendar.list_calendar_range(
                start=trade_date, end=trade_date, only_open=False
            )
        if observed.is_empty():
            raise AppProcessError(f"missing trading calendar evidence: {trade_date}")
        return calendar.is_trading_day(trade_date)

    @staticmethod
    def _collect_announcements(
        coordinator: IngestionCoordinatorLike,
        after: date,
        end: date,
        *,
        fundamentals: bool,
    ) -> None:
        datasets = (
            ("dividend", "income_statement", "balance_sheet")
            if fundamentals
            else ("dividend",)
        )
        for offset in range(1, (end - after).days + 1):
            announced = (after + timedelta(days=offset)).isoformat()
            for dataset in datasets:
                _require(coordinator.ingest_date(dataset, announced))


def _require(result: IngestionResult, *, nonempty: bool = False) -> None:
    """Successful empty sparse receipts differ from missing market observations."""
    if (
        result.status not in {"success", "skipped"}
        or result.row_count is None
        or (nonempty and result.row_count <= 0)
    ):
        raise AppProcessError(
            f"closed history awaits {result.dataset} {result.trade_date}: "
            + str(result.error or result.message or result.status)
        )
