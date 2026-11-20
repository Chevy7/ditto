"""Advance the workstation's full-market A-share release after a closed session."""

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ditto_data.services.canonical_data import CanonicalDataService
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.identity import InstrumentId

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.processes.ingestion.prepare_history import (
    HistoryPreparationRequest,
    PrepareCanonicalHistory,
)
from ditto_application.published_history import PublishedHistoryScope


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
        on_publish: Callable[[datetime], None] | None = None,
    ) -> str | None:
        """Return an exact version only after the requested session is published."""
        day = date.fromisoformat(trade_date)
        close = datetime.combine(day, time(15), ZoneInfo("Asia/Shanghai"))
        if datetime.now(UTC) < close:
            raise AppProcessError(f"A-share session has not closed: {trade_date}")

        if not self._is_trading_session(trade_date):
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
            on_publish=on_publish,
        )

    def _is_trading_session(self, trade_date: str) -> bool:
        calendar = self._metadata.calendar
        observed = calendar.list_calendar_range(
            start=trade_date, end=trade_date, only_open=False
        )
        if observed.is_empty():
            raise AppProcessError(f"missing trading calendar evidence: {trade_date}")
        return calendar.is_trading_day(trade_date)
