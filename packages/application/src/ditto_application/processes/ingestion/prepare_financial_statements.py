"""Publish an immutable history of consolidated statement disclosures."""

from datetime import UTC, date, datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.financial_statement_scope import (
    consolidated_statement_rows,
)
from ditto_data.services.fundamental_store import statement_query_columns

from ditto_application.exceptions import AppProcessError
from ditto_application.financial_disclosures import (
    FINANCIAL_DISCLOSURE_COLUMN,
    resolve_financial_disclosures,
)
from ditto_application.published_history import FINANCIAL_STATEMENT_SCOPE
from ditto_application.settings import ResearchExecutionSettings

_DATASETS = ("income_statement", "balance_sheet", "cash_flow")
_KEY = (
    "source_ticker",
    "report_date",
    FINANCIAL_DISCLOSURE_COLUMN,
    "knowledge_date",
    "source",
    "source_snapshot_id",
)
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_EXCHANGE_SUFFIX = {"SSE": ".SH", "SZSE": ".SZ", "BSE": ".BJ"}


def _receipt_scope(snapshot: ProviderSnapshot) -> pl.Expr | None:
    ticker = pl.col("source_ticker")
    restrictions: list[pl.Expr] = []
    if codes := snapshot.source_ticker_scope:
        restrictions.append(ticker.is_in(sorted(codes)))
    if exchange := dict(snapshot.response_metadata).get("exchange"):
        if (suffix := _EXCHANGE_SUFFIX.get(exchange)) is None:
            return None
        restrictions.append(ticker.str.ends_with(suffix))
    if restrictions:
        return pl.all_horizontal(restrictions)
    return pl.lit(True) if snapshot.market_wide else None


class PrepareFinancialStatements:
    """Publish one row per consolidated statement disclosure."""

    def __init__(
        self,
        snapshots: SnapshotReadService,
        canonical: CanonicalDataService,
        implementation: ResearchExecutionSettings,
    ) -> None:
        self._snapshots = snapshots
        self._canonical = canonical
        self._implementation = implementation

    def run(self) -> str:
        """Use one source cutoff and atomically register all three statements."""
        return self._canonical.publish_from(self._build)

    def _build(self) -> tuple[dict[str, CanonicalDataset], PublicationInputs]:
        cutoff = datetime.now(UTC)
        through = cutoff.astimezone(_SHANGHAI).date()
        sources: set[str] = set()
        datasets: dict[str, CanonicalDataset] = {}
        # ponytail: replay retained receipts once per night. Prepare changed receipt
        # windows separately if this exceeds the close schedule's budget.
        for dataset in _DATASETS:
            partition, receipts = self._prepare_dataset(dataset, cutoff, through)
            datasets[dataset] = partition
            sources.update(receipts)
        return datasets, PublicationInputs(
            scope_key=FINANCIAL_STATEMENT_SCOPE,
            source_observations=tuple(sorted(sources)),
            source_cutoff=cutoff,
            mapping_hash=sha256(b"native-statement-ticker/v1").hexdigest(),
            rules_hash=sha256(b"consolidated-statement-disclosure/v3").hexdigest(),
            code_hash=sha256(self._implementation.code_version.encode()).hexdigest(),
            environment_hash=self._implementation.environment_lock_hash,
            limitations=(),
        )

    def _prepare_dataset(
        self, dataset: str, cutoff: datetime, through: date
    ) -> tuple[CanonicalDataset, set[str]]:
        candidates = tuple(
            snapshot
            for snapshot in self._snapshots.list_snapshots(dataset_id=dataset)
            if snapshot.created_at <= cutoff
            and snapshot.payload_retained
            and snapshot.row_count
            and not snapshot.research_withdrawn
            and not snapshot.known_report_period_gaps
        )
        completed = self._snapshots.completion_times(candidates, cutoff)
        observations: dict[str, list[pl.DataFrame]] = {}
        sources: set[str] = set()
        scope = (
            pl.col("knowledge_date")
            .cast(pl.Date)
            .is_between(pl.col("report_date").cast(pl.Date), through)
        )
        for snapshot in candidates:
            snapshot_id = snapshot.snapshot_id
            if (completed_at := completed.get(snapshot_id)) is None:
                continue
            if (receipt_scope := _receipt_scope(snapshot)) is None:
                continue
            clocks = sorted(
                {
                    max(observed, completed_at).astimezone(UTC)
                    for observed in (snapshot.observations or (snapshot.created_at,))
                    if observed <= cutoff
                }
            )
            if not clocks:
                continue
            frame = self._snapshots.read(
                snapshot_id, completed_before=cutoff, row_filter=scope & receipt_scope
            ).frame.with_columns(
                pl.col("report_date", "knowledge_date").cast(pl.Date),
                pl.lit(snapshot.source).alias("source"),
                pl.lit(snapshot_id).alias("source_snapshot_id"),
            )
            if frame.is_empty():
                continue
            # Only a receipt that carries a consolidated row is a source of this scope.
            frame = consolidated_statement_rows(frame)
            if frame.is_empty():
                continue
            observations.setdefault(snapshot.source, []).append(
                frame.with_columns(pl.lit(clocks).alias("_observed_at")).explode(
                    "_observed_at", empty_as_null=True
                )
            )
            sources.add(snapshot_id)
        if not observations:
            raise AppProcessError(f"{dataset} has no completed statement receipts")
        disclosures = pl.concat(
            [
                resolve_financial_disclosures(
                    pl.concat(parts, how="diagonal_relaxed"), through
                )
                for parts in observations.values()
            ],
            how="diagonal_relaxed",
        )
        if disclosures.is_empty():
            raise AppProcessError(f"{dataset} has no qualified statement disclosures")
        value_columns = tuple(
            name
            for name in statement_query_columns(dataset)
            if name not in (*_KEY, "instrument_id", "effective_from", "effective_to")
        )
        return CanonicalDataset(
            disclosures.select(*_KEY, *value_columns), "knowledge_date", _KEY
        ), sources
