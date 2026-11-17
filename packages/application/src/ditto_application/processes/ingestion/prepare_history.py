"""Explicitly prepare a canonical history publication from retained local facts."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal, cast
from uuid import uuid4

import orjson
import polars as pl
from ditto_backtest.participation import daily_participation
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.provider import BarQuery
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.cash_dividends import cash_adjusted_suspension_marks
from ditto_data.services.metadata_service import MetadataService
from ditto_execution.reality.ordinary_equity import cash_stock_board
from ditto_kernel.identity import InstrumentId
from pydantic import JsonValue

from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.ingestion.frozen_history import (
    FreezeScratchLayout,
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_application.processes.ingestion.historical_members import (
    freeze_membership_intervals,
    freeze_roster,
)
from ditto_application.processes.ingestion.ordinary_market import (
    HistoricalRuleInputs,
    build_ordinary_rules,
    ordinary_market_transform,
)
from ditto_application.settings import ResearchExecutionSettings


@dataclass(frozen=True)
class HistoryPreparationRequest:
    """A visible local build; the trading window can start after the warmup data."""

    universe: str
    asset_class: Literal["stock", "etf"]
    start: str
    end: str
    trading_from: str
    include_fundamentals: bool = False
    include_classification: bool = False
    benchmark: dict[str, InstrumentId] | None = None


class PrepareCanonicalHistory:
    """Keep expensive source selection and interpretation out of run startup."""

    def __init__(
        self,
        metadata: MetadataService,
        snapshots: SnapshotReadService,
        canonical: CanonicalDataService,
        settings: DataSourceSettings,
        scratch: FreezeScratchLayout,
        implementation: ResearchExecutionSettings,
    ) -> None:
        self._metadata = metadata
        self._snapshots = snapshots
        self._canonical = canonical
        self._settings = settings
        self._scratch = scratch
        self._implementation = implementation

    def run(self, request: HistoryPreparationRequest) -> str:
        """Publish only after the actual prepared inputs pass execution checks."""
        start, end, trading = map(
            date.fromisoformat, (request.start, request.end, request.trading_from)
        )
        if not start <= trading <= end:
            raise AppBuilderError("preparation requires start <= trading_from <= end")
        if self._implementation.code_version == "unversioned":
            raise AppBuilderError(
                "canonical publication requires a fixed code/environment identity"
            )
        provider: FrozenHistoryProvider | None = None

        def build() -> (
            tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication
        ):
            nonlocal provider
            settings = self._settings.model_copy(deep=True)
            provider = FrozenHistoryProvider(
                self._snapshots,
                frozen_at=datetime.now(UTC),
                scratch_root=self._scratch.run_dir(f"publication-{uuid4().hex}"),
                dividend_rulings=settings.dividend_distribution_rulings,
                dividend_amount_rulings=settings.dividend_amount_rulings,
            )
            aliases = self._select_identity(provider, request)
            # Metadata-only preflight. Any observed source change conservatively
            # rebuilds; no payload replay is needed when all build inputs agree.
            preparation_hash = hashlib.sha256(
                orjson.dumps(
                    {
                        "request": asdict(request),
                        "sample_pool": provider.sample_pool,
                        "roster": provider.roster,
                        "membership_intervals": provider.membership_intervals,
                        "aliases": aliases,
                        "settings": settings.model_dump(mode="json"),
                        "implementation": self._implementation.model_dump(mode="json"),
                        "snapshots": [
                            asdict(
                                replace(
                                    snapshot,
                                    observations=tuple(
                                        observed
                                        for observed in snapshot.observations
                                        if observed <= provider.frozen_at
                                    ),
                                )
                            )
                            for snapshot in sorted(
                                self._snapshots.list_snapshots(),
                                key=lambda s: s.snapshot_id,
                            )
                            if snapshot.created_at <= provider.frozen_at
                        ],
                    },
                    option=orjson.OPT_SORT_KEYS,
                )
            ).hexdigest()
            if current := self._canonical.find_prepared(
                request.universe, preparation_hash
            ):
                return current
            execution = self._prepare(provider, request, settings, aliases)
            source_ids = tuple(
                sorted({str(row["snapshot_id"]) for row in provider.sources})
            )
            inputs = PublicationInputs(
                scope_key=request.universe,
                source_observations=source_ids,
                source_cutoff=provider.frozen_at,
                mapping_hash=hashlib.sha256(
                    orjson.dumps(
                        {
                            "roster": provider.roster,
                            "membership_intervals": provider.membership_intervals,
                        },
                        option=orjson.OPT_SORT_KEYS,
                    )
                ).hexdigest(),
                rules_hash=hashlib.sha256(
                    settings.model_dump_json().encode()
                ).hexdigest(),
                code_hash=hashlib.sha256(
                    self._implementation.code_version.encode()
                ).hexdigest(),
                environment_hash=self._implementation.environment_lock_hash,
                limitations=("历史信息重建;未认证原始修订完整性及本地历史持有。",),
                preparation_hash=preparation_hash,
            )
            return provider.publication(
                inputs, start=request.start, end=request.end, execution=execution
            )

        try:
            return self._canonical.publish_from(build)
        finally:
            if provider is not None:
                provider.release()

    def _select_identity(
        self,
        provider: FrozenHistoryProvider,
        request: HistoryPreparationRequest,
    ) -> list[tuple[str, int, bool]]:
        provider.sample_pool = cast(
            dict[str, JsonValue],
            self._metadata.universe.get_universe_detail(request.universe),
        )
        provider.membership_intervals = freeze_membership_intervals(
            self._metadata, request.universe, start=request.start, end=request.end
        )
        provider.roster = list(
            freeze_roster(
                self._metadata,
                provider.membership_intervals,
                start=request.start,
                source="tushare",
            )
        )
        return self._metadata.instrument.get_ticker_aliases(
            [int(str(row["instrument_id"])) for row in provider.roster],
            source="tushare",
        )

    def _prepare(
        self,
        provider: FrozenHistoryProvider,
        request: HistoryPreparationRequest,
        settings: DataSourceSettings,
        aliases: list[tuple[str, int, bool]],
    ) -> pl.DataFrame:
        ticker_ids = {
            str(row["source_ticker"]): InstrumentId(int(str(row["instrument_id"])))
            for row in provider.roster
        }
        provider.execution_required_from = request.trading_from
        provider.status_coverage = {
            ruling.source_ticker: ruling.coverage_from.isoformat()
            for ruling in settings.stock_status_coverage_rulings
        }
        provider.freeze(
            HistoryFreezeRequest(
                ticker_ids=ticker_ids,
                asset_class=request.asset_class,
                start=request.start,
                end=request.end,
                calendar_end=(
                    date.fromisoformat(request.end) + timedelta(days=31)
                ).isoformat(),
                benchmark=request.benchmark,
                financial_datasets=("income_statement", "balance_sheet")
                if request.include_fundamentals
                else (),
                include_classification=request.include_classification,
                alias_ticker_ids={
                    ticker: InstrumentId(iid)
                    for ticker, iid, _ in aliases
                    if ticker not in ticker_ids
                },
                primary_tickers=frozenset(
                    ticker for ticker, _, primary in aliases if primary
                ),
            )
        )
        trading_days = provider.get_schedule(request.start, request.end)[
            "trade_date"
        ].to_list()
        # One verified session seeds the first execution day's factor/price QC.
        # Earlier warmup is actual quote history, without synthetic executions.
        execution_start = max(
            (day for day in trading_days if day < request.trading_from),
            default=request.trading_from,
        )
        etf_reference = None
        if request.asset_class == "etf":
            provider.freeze_share_conversions(
                start=request.trading_from, end=request.end
            )
            etf_reference = provider.freeze_etf_reference()
        execution = provider.get_bars(
            BarQuery(
                instruments=tuple(ticker_ids),
                start=execution_start,
                end=request.end,
                with_execution_state=True,
            )
        )
        provider.freeze_cash_dividends(
            start=request.trading_from, end=request.end, valuation_bars=execution
        )
        if request.asset_class == "stock":
            try:
                execution = cash_adjusted_suspension_marks(
                    execution,
                    tuple(
                        (
                            int(event.instrument_id),
                            event.ex_date,
                            event.gross_per_share,
                            event.share_ratio,
                        )
                        for event in provider.cash_dividends
                    ),
                )
            except ValueError as exc:
                raise AppBuilderError(str(exc)) from exc
        if request.start < execution_start:
            warmup = provider.get_bars(
                BarQuery(
                    instruments=tuple(ticker_ids),
                    start=request.start,
                    end=(
                        date.fromisoformat(execution_start) - timedelta(days=1)
                    ).isoformat(),
                )
            )
            execution = pl.concat([warmup, execution], how="diagonal_relaxed")
        participation = daily_participation(
            provider.roster,
            trading_days,
            warmup_days=0,
            knowledge_lag_days=0,
            ipo_covered_ids=frozenset(
                int(str(row["instrument_id"]))
                for row in provider.roster
                if (
                    etf_reference is not None
                    and int(str(row["instrument_id"])) in etf_reference["instrument_id"]
                )
                or cash_stock_board(
                    str(row["asset_class"]), str(row["exchange"]), str(row["ticker"])
                )
            ),
        )
        expected = participation.filter(
            pl.col("requires_quote") & (pl.col("trade_date") >= request.trading_from)
        ).select("instrument_id", pl.col("trade_date").str.to_date())
        missing = expected.join(
            execution.select("instrument_id", "trade_date"),
            on=["instrument_id", "trade_date"],
            how="anti",
        )
        if missing.height:
            raise AppBuilderError(
                "canonical publication lacks required execution sessions: "
                + f"{missing.head(5).to_dicts()}"
            )

        rules = build_ordinary_rules(
            self._metadata,
            [int(iid) for iid in ticker_ids.values()],
            asset_class=request.asset_class,
            commission_rate=0,
            period=(request.trading_from, request.end),
            historical_inputs=HistoricalRuleInputs(
                provider.roster,
                trading_days,
                execution if request.asset_class == "stock" else None,
                etf_reference,
            ),
        )
        return ordinary_market_transform(
            rules,
            start_date=request.trading_from,
            participation=participation,
            cash_dividends=provider.cash_dividends,
            share_conversions=provider.share_conversions,
        )(execution)
