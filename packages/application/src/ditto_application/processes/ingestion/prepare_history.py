"""Explicitly prepare a canonical history publication from retained local facts."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from itertools import batched, groupby
from pathlib import Path
from typing import Literal, cast
from uuid import uuid4

import orjson
import polars as pl
from ditto_backtest.participation import daily_participation
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.config.data_source import DataSourceSettings, IssuerNotice
from ditto_data.provider import BarQuery
from ditto_data.services.canonical_data import (
    RESTRICTED_VALUATION_PREFIX,
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.cash_dividends import cash_adjusted_suspension_marks
from ditto_data.services.metadata_service import MetadataService
from ditto_data.services.paid_rights import RetainedPaidRightsSnapshot
from ditto_data.services.suspension_valuation import VALUATION_LIMITATION
from ditto_execution.reality.ordinary_equity import (
    ExecutionDistribution,
    cash_stock_board,
)
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting.dividends import Distribution
from pydantic import JsonValue

from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.ingestion.frozen_history import (
    FreezeScratchLayout,
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
    freeze_membership_intervals,
    freeze_roster,
    registry_membership_intervals,
)
from ditto_application.processes.ingestion.ordinary_market import (
    HistoricalRuleInputs,
    build_ordinary_rules,
    ordinary_market_transform,
)
from ditto_application.published_history import open_trading_schedule
from ditto_application.settings import ResearchExecutionSettings

_EXECUTION_BATCH_CELLS = 400_000
_DELISTING_002731 = IssuerNotice.model_validate(
    {
        "notice_date": "2026-10-16",
        "observed_at": "2026-12-05T10:29:18+08:00",
        "notice_url": (
            "https://disc.static.szse.cn/download/disc/disk03/finalpage/"
            "2026-10-16/e695f581-792d-47ed-a33d-2a35d2ea0905.PDF"
        ),
        "notice_sha256": (
            "c3dc233140e5637d9769991b3ecee4c32d457d35a12b9ac4a5ef01d2f16efdfa"
        ),
    }
)
type PaidRightsSnapshotReader = Callable[[datetime], RetainedPaidRightsSnapshot | None]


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
    restricted_suspension_valuation: bool = False
    include_valuation: bool = False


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
        *,
        paid_rights_reader: PaidRightsSnapshotReader | None = None,
    ) -> None:
        self._metadata = metadata
        self._snapshots = snapshots
        self._canonical = canonical
        self._settings = settings
        self._scratch = scratch
        self._implementation = implementation
        self._paid_rights_reader = paid_rights_reader

    def run(
        self,
        request: HistoryPreparationRequest,
        *,
        advance_from: str | None = None,
        required_sessions: tuple[str, ...] = (),
        on_publish: Callable[[datetime], None] | None = None,
    ) -> str:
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
        scope_key = _publication_scope(request)
        provider: FrozenHistoryProvider | None = None

        def build() -> (
            tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication
        ):
            nonlocal provider
            previous_end = (
                self._prepare_advance(request, scope_key, advance_from)
                if advance_from is not None
                else None
            )
            settings = self._settings.model_copy(deep=True)
            scratch = self._scratch.run_dir(f"publication-{uuid4().hex}")
            cutoff = datetime.now(UTC)
            paid_rights = (
                self._paid_rights_reader(cutoff)
                if self._paid_rights_reader is not None
                and request.asset_class == "stock"
                else None
            )
            provider = FrozenHistoryProvider(
                self._snapshots,
                frozen_at=cutoff,
                scratch_root=scratch,
                dividend_rulings=settings.dividend_distribution_rulings,
                dividend_amount_rulings=settings.dividend_amount_rulings,
            )
            provider.paid_rights_snapshot = paid_rights
            provider.restricted_suspension_valuation = (
                request.restricted_suspension_valuation
            )
            aliases = self._select_identity(provider, request)
            self._bind_disclosure_codes(provider, request)
            identity = hashlib.sha256(
                orjson.dumps(
                    {
                        "universe": request.universe,
                        "asset_class": request.asset_class,
                        "benchmark": request.benchmark,
                        "sample_pool": provider.sample_pool,
                        "roster": provider.roster,
                        "membership_intervals": provider.membership_intervals,
                        "aliases": sorted(aliases),
                        "settings": settings.model_dump(mode="json"),
                        "implementation": self._implementation.model_dump(mode="json"),
                    },
                    option=orjson.OPT_SORT_KEYS,
                )
            ).hexdigest()
            inventory_hash = provider.pin_preparation_sources(
                identity,
                self._canonical,
                self._canonical.current_for_preparation(scope_key),
            )
            preparation_hash = hashlib.sha256(
                orjson.dumps(
                    [
                        asdict(request),
                        inventory_hash,
                        (paid_rights.source_snapshot_id, paid_rights.observed_at)
                        if paid_rights is not None
                        else None,
                    ],
                    option=orjson.OPT_SORT_KEYS,
                )
            ).hexdigest()
            if current := self._canonical.find_prepared(scope_key, preparation_hash):
                return current
            execution = self._prepare(provider, request, settings, aliases, scratch)
            source_ids = tuple(
                sorted({str(row["snapshot_id"]) for row in provider.sources})
            )
            inputs = PublicationInputs(
                scope_key=scope_key,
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
                limitations=("历史信息重建;未认证原始修订完整性及本地历史持有。",)
                + (
                    (VALUATION_LIMITATION,)
                    if request.restricted_suspension_valuation
                    else ()
                ),
                preparation_hash=preparation_hash,
            )
            datasets, inputs = provider.publication(
                inputs, start=request.start, end=request.end, execution=execution
            )
            if previous_end is not None:
                _check_closed_sessions(
                    datasets, request, previous_end, required_sessions
                )
            return datasets, inputs

        try:
            return self._canonical.publish_from(build, on_publish=on_publish)
        finally:
            if provider is not None:
                provider.release()

    def _prepare_advance(
        self, request: HistoryPreparationRequest, scope_key: str, advance_from: str
    ) -> date:
        previous = self._canonical.current_for_preparation(scope_key)
        if previous is None or previous.version_id != advance_from:
            raise AppBuilderError(
                "canonical predecessor changed; retry close publication"
            )
        after = str(previous.manifest.inputs.context["end"])
        if scope_key != FULL_A_SHARE_HISTORY or not after < request.end:
            raise AppBuilderError("A-share publication must extend the current window")
        return date.fromisoformat(after)

    def _select_identity(
        self,
        provider: FrozenHistoryProvider,
        request: HistoryPreparationRequest,
    ) -> list[tuple[str, int, bool]]:
        detail = self._metadata.universe.get_universe_detail(request.universe)
        if detail is None:
            raise AppBuilderError(f"missing universe metadata: {request.universe}")
        provider.sample_pool = cast(dict[str, JsonValue], detail.copy())
        original: dict[str, object] | None = (
            {
                "membership_intervals": registry_membership_intervals(
                    self._metadata, through=request.end
                )
            }
            if request.universe == FULL_A_SHARE_HISTORY
            and detail.get("source_ref") == "instrument_registry"
            else None
        )
        provider.membership_intervals = freeze_membership_intervals(
            self._metadata,
            request.universe,
            start=request.start,
            end=request.end,
            original=original,
        )
        provider.roster = list(
            freeze_roster(
                self._metadata,
                provider.membership_intervals,
                start=request.start,
                source="tushare",
            )
        )
        if request.asset_class == "etf":
            exits = provider.etf_delisting_dates()
            for row in provider.roster:
                if row["asset_class"] == "etf" and row["delist_date"] is None:
                    identity = str(row["source_ticker"]), str(row["list_date"])
                    row["delist_date"] = exits.get(identity)
        return self._metadata.instrument.get_ticker_aliases(
            [int(str(row["instrument_id"])) for row in provider.roster],
            source="tushare",
        )

    def _bind_disclosure_codes(
        self,
        provider: FrozenHistoryProvider,
        request: HistoryPreparationRequest,
    ) -> None:
        """Bind disclosures to the code effective when the issuer published them."""
        if request.asset_class != "stock":
            return
        source, cutoff = provider.source, provider.frozen_at.isoformat()
        retired = self._metadata.instrument.retired_ticker_instruments(
            source=source, cutoff=cutoff
        )
        listed = {
            int(str(r["instrument_id"])): str(r["list_date"]) for r in provider.roster
        }
        for iid in sorted(listed.keys() & set(retired)):
            days = (
                pl.date_range(
                    date.fromisoformat(listed[iid]),
                    date.fromisoformat(request.end),
                    eager=True,
                )
                .cast(pl.String)
                .to_list()
            )
            resolved = self._metadata.instrument.get_source_tickers(
                iid, source=source, asofs=days, cutoff=cutoff
            )
            for code, segment in groupby(days, key=resolved.get):
                period = list(segment)
                if code is None:
                    provider.disclosure_code_gaps.append((iid, period[0], period[-1]))
                else:
                    provider.disclosure_code_periods.append(
                        (
                            iid,
                            code,
                            period[0],
                            None if period[-1] == request.end else period[-1],
                        )
                    )
            if not any(row[0] == iid for row in provider.disclosure_code_periods):
                raise AppBuilderError(f"no verified disclosure code periods for {iid}")
        if provider.disclosure_code_gaps:
            provider.sample_pool["disclosure_code_gaps"] = [
                {"instrument_id": iid, "start": start, "end": end}
                for iid, start, end in provider.disclosure_code_gaps
            ]
        if provider.disclosure_code_periods:
            provider.sample_pool["disclosure_code_periods"] = [
                {
                    "instrument_id": iid,
                    "source_ticker": code,
                    "start": start,
                    "end": end,
                }
                for iid, code, start, end in provider.disclosure_code_periods
            ]

    @staticmethod
    def _execution_scope(
        provider: FrozenHistoryProvider,
        universe: str,
        tickers: dict[str, InstrumentId],
    ) -> dict[str, InstrumentId]:
        """Keep the CDR in source tables and disclose its original membership."""
        if universe != FULL_A_SHARE_HISTORY:
            return tickers
        exclusions = [
            row
            for row in provider.roster
            if (row["exchange"], row["ticker"], row["list_date"])
            == ("SSE", "689009", "2020-10-29")
        ]
        if not exclusions:
            return tickers
        excluded = {int(str(row["instrument_id"])) for row in exclusions}
        participants = {
            ticker: iid for ticker, iid in tickers.items() if iid not in excluded
        }
        if not participants:
            raise AppBuilderError(
                "pure A-share replay has no eligible members (689009.SH is a CDR)"
            )
        provider.sample_pool = provider.sample_pool.copy()
        provider.sample_pool["scope_exclusions"] = cast(
            list[JsonValue],
            [
                {
                    **row,
                    "reason": "存托凭证",
                    "knowledge_date": "2020-10-28",
                    "source_url": "https://www.sse.com.cn/disclosure/announcement/listing/c/c_20201027_5242851.shtml",
                }
                for row in exclusions
            ],
        )
        provider.roster = [
            row for row in provider.roster if row["instrument_id"] not in excluded
        ]
        provider.membership_intervals = [
            row
            for row in provider.membership_intervals
            if row["instrument_id"] not in excluded
        ]
        provider.members = tuple(participants)
        provider.instrument_ids = tuple(int(iid) for iid in participants.values())
        return participants

    def _prepare(
        self,
        provider: FrozenHistoryProvider,
        request: HistoryPreparationRequest,
        settings: DataSourceSettings,
        aliases: list[tuple[str, int, bool]],
        scratch: Path,
    ) -> pl.DataFrame | pl.LazyFrame:
        ticker_ids = {
            str(row["source_ticker"]): InstrumentId(int(str(row["instrument_id"])))
            for row in provider.roster
        }
        provider.execution_required_from = request.trading_from
        provider.isolate_active_gaps = request.asset_class == "stock"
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
        ticker_ids = self._execution_scope(provider, request.universe, ticker_ids)
        if request.include_valuation:
            if request.asset_class != "stock":
                raise AppBuilderError("free-float valuation requires an A-share scope")
            provider.freeze_free_float_shares(ticker_ids, request.start, request.end)
        trading_days = provider.get_schedule(request.start, request.end)[
            "trade_date"
        ].to_list()
        _bind_delisting_opening(provider, trading_days)
        # One verified session seeds the first execution day's factor/price QC.
        # Earlier warmup is actual quote history, without synthetic executions.
        execution_start = max(
            (day for day in trading_days if day < request.trading_from),
            default=request.trading_from,
        )
        etf_reference = (
            provider.freeze_etf_reference() if request.asset_class == "etf" else None
        )
        batch_size = max(1, _EXECUTION_BATCH_CELLS // max(1, len(trading_days)))
        spill = len(ticker_ids) > batch_size
        if spill:
            scratch.mkdir(parents=True, exist_ok=True)
        parts: list[tuple[tuple[str, ...], pl.LazyFrame]] = []
        intervals: list[pl.DataFrame] = []
        for idx, members in enumerate(batched(ticker_ids, batch_size, strict=False)):
            frame = _raw_execution_frame(
                provider, request, members, trading_days, execution_start, etf_reference
            )
            if "is_valuation_only" in frame.columns:
                intervals.append(
                    frame.filter(pl.col("is_valuation_only"))
                    .group_by("instrument_id", "valuation_date", "is_valuation_only")
                    .agg(pl.col("trade_date").max())
                )
            if spill:
                path = scratch / f"execution-raw-{idx}.parquet"
                frame.write_parquet(path)
                parts.append((members, pl.scan_parquet(path)))
            else:
                parts.append((members, frame.lazy()))
            del frame
        valuation_bars = pl.concat(intervals) if intervals else None
        if etf_reference is not None:
            provider.freeze_share_conversions(
                start=_valuation_history_start(request.trading_from, valuation_bars),
                end=request.end,
            )
        provider.freeze_cash_dividends(
            start=request.trading_from,
            end=request.end,
            valuation_bars=valuation_bars,
        )
        verified: list[pl.LazyFrame] = []
        for idx, (members, raw) in enumerate(parts):
            scope = {t: ticker_ids[t] for t in members}
            frame = self._validate_execution(
                provider,
                request,
                scope,
                raw.collect(),
                trading_days,
                execution_start,
                etf_reference,
            )
            if not spill:
                return frame
            path = scratch / f"execution-verified-{idx}.parquet"
            frame.write_parquet(path)
            verified.append(pl.scan_parquet(path))
            del frame
        return pl.concat(verified, how="diagonal_relaxed", parallel=False)

    def _validate_execution(
        self,
        provider: FrozenHistoryProvider,
        request: HistoryPreparationRequest,
        ticker_ids: dict[str, InstrumentId],
        execution: pl.DataFrame,
        trading_days: list[str],
        execution_start: str,
        etf_reference: pl.DataFrame | None,
    ) -> pl.DataFrame:
        ids = set(ticker_ids.values())
        roster = [
            row for row in provider.roster if int(str(row["instrument_id"])) in ids
        ]
        _check_restricted_distributions(execution, provider.cash_dividends)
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
        if request.asset_class == "stock" and request.start < execution_start:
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
        participation = _execution_participation(roster, trading_days, etf_reference)
        if request.asset_class == "etf":
            provider.verify_etf_valuation_actions(execution)
        provider.require_quote_coverage(
            _required_quote_keys(participation),
            execution,
            execution_start=execution_start,
        )

        rules = build_ordinary_rules(
            self._metadata,
            [int(iid) for iid in ticker_ids.values()],
            asset_class=request.asset_class,
            commission_rate=0,
            period=(request.trading_from, request.end),
            historical_inputs=HistoricalRuleInputs(
                roster,
                trading_days,
                execution if request.asset_class == "stock" else None,
                etf_reference,
                source_cutoff=provider.frozen_at,
            ),
        )
        references = provider.stock_distribution_references(
            ticker_ids, start=request.trading_from, end=request.end
        )
        distributions: dict[tuple[InstrumentId, str], ExecutionDistribution] = {}
        for event in provider.cash_dividends:
            if event.instrument_id in ids:
                key = event.instrument_id, event.ex_date.isoformat()
                distributions[key] = ExecutionDistribution(
                    event.gross_per_share, event.share_ratio, references.get(key)
                )
        distributions.update(
            (key, ExecutionDistribution(0.0, exchange_reference=reference))
            for key, reference in provider.restructuring_opening_references(
                ticker_ids, execution, trading_days
            ).items()
        )
        distributions.update(
            (key, ExecutionDistribution(0.0, exchange_reference=reference))
            for key, reference in provider.paid_rights_opening_references(
                ticker_ids, execution, trading_days
            ).items()
        )
        transform = partial(
            ordinary_market_transform,
            rules,
            start_date=request.trading_from,
            participation=participation,
            share_conversions=provider.share_conversions,
            retain_execution_conflicts=(
                provider.isolate_active_gaps or request.asset_class == "etf"
            ),
            source_cutoff=provider.frozen_at,
        )
        verified = provider.isolate_execution_conflicts(
            transform(distributions=distributions)(execution), rules
        )
        reconstructed = provider.reconstructed_paid_rights_references(
            ticker_ids, execution, trading_days, distributions
        )
        if reconstructed:
            affected = {instrument for instrument, _ in reconstructed}
            supplemented = transform(
                distributions=distributions
                | {
                    key: ExecutionDistribution(0.0, exchange_reference=reference)
                    for key, reference in reconstructed.items()
                },
            )(execution.filter(pl.col("instrument_id").is_in(affected)))
            provider.retain_reconstructed_paid_rights(supplemented, reconstructed)
        if request.asset_class == "etf":
            verified = verified.with_columns(
                pl.when(
                    pl.col("limit_up").is_not_null()
                    & pl.col("limit_down").is_not_null()
                )
                .then(
                    pl.when(pl.col("limit_source_snapshot_id").is_not_null())
                    .then(pl.lit("native"))
                    .otherwise(pl.lit("rule_derived"))
                )
                .alias("price_limit_source")
            )
        return verified


def _bind_delisting_opening(
    provider: FrozenHistoryProvider, trading_days: list[str]
) -> None:
    first = "2026-10-23"
    if first not in trading_days or _DELISTING_002731.observed_at > provider.frozen_at:
        return
    for row in provider.roster:
        if (row.get("source_ticker"), row.get("delist_date"), row.get("exchange")) != (
            "002731.SZ",
            "2026-11-13",
            "SZSE",
        ):
            continue
        notice = _DELISTING_002731
        notice.verify_notice()
        row["delisting_first_session"] = first
        row["delisting_rule_source_snapshot_id"] = notice.source_snapshot_id
        provider.sources.append(
            {
                "dataset": "stock_trading_rule",
                "source": "szse:issuer-disclosure",
                "source_ticker": "002731.SZ",
                "snapshot_id": notice.source_snapshot_id,
                "checksum": notice.notice_sha256,
                "notice_url": str(notice.notice_url),
                "knowledge_date": notice.notice_date.isoformat(),
                "observed_at": notice.observed_at.isoformat(),
                "received_at": notice.observed_at.isoformat(),
                "verified": True,
            }
        )


def _check_restricted_distributions(
    execution: pl.DataFrame, distributions: tuple[Distribution, ...]
) -> None:
    if "valuation_notice_sha256" not in execution.columns:
        return
    estimates = {
        int(iid): (anchor, target)
        for iid, anchor, target in execution.filter(
            pl.col("valuation_notice_sha256").is_not_null()
        )
        .select("instrument_id", "valuation_date", "trade_date")
        .iter_rows()
    }
    for event in distributions:
        window = estimates.get(int(event.instrument_id))
        if window and window[0] < event.ex_date <= window[1]:
            raise AppBuilderError(
                "corporate action conflicts with restricted valuation"
            )


def _raw_execution_frame(
    provider: FrozenHistoryProvider,
    request: HistoryPreparationRequest,
    members: tuple[str, ...],
    trading_days: list[str],
    execution_start: str,
    etf_reference: pl.DataFrame | None,
) -> pl.DataFrame:
    frame = provider.get_bars(
        BarQuery(
            instruments=members,
            start=request.start if etf_reference is not None else execution_start,
            end=request.end,
            with_execution_state=True,
        )
    )
    if etf_reference is None:
        return frame
    roster = [row for row in provider.roster if row["source_ticker"] in members]
    expected = _required_quote_keys(
        _execution_participation(roster, trading_days, etf_reference)
    )
    return provider.attach_etf_non_trading_valuations(
        expected.filter(pl.col("trade_date") >= date.fromisoformat(execution_start)),
        frame,
    )


def _valuation_history_start(start: str, valuation_bars: pl.DataFrame | None) -> str:
    if (
        valuation_bars is None
        or (anchor := valuation_bars["valuation_date"].min()) is None
    ):
        return start
    return min(start, str(anchor))


def _execution_participation(
    roster: list[dict[str, object]],
    trading_days: list[str],
    etf_reference: pl.DataFrame | None,
) -> pl.DataFrame:
    etf_ids: set[int] = (
        {int(iid) for iid in etf_reference["instrument_id"]}
        if etf_reference is not None
        else set()
    )
    return daily_participation(
        roster,
        trading_days,
        warmup_days=0,
        knowledge_lag_days=0,
        ipo_covered_ids=frozenset(
            int(str(row["instrument_id"]))
            for row in roster
            if int(str(row["instrument_id"])) in etf_ids
            or cash_stock_board(
                str(row["asset_class"]), str(row["exchange"]), str(row["ticker"])
            )
        ),
    )


def _required_quote_keys(participation: pl.DataFrame) -> pl.DataFrame:
    return participation.filter(pl.col("requires_quote")).select(
        "instrument_id", pl.col("trade_date").str.to_date()
    )


def _publication_scope(request: HistoryPreparationRequest) -> str:
    if request.universe.startswith(RESTRICTED_VALUATION_PREFIX):
        raise AppBuilderError("reserved restricted valuation scope")
    scope_key = request.universe
    if request.restricted_suspension_valuation:
        if request.asset_class != "stock":
            raise AppBuilderError(
                "restricted suspension valuation requires stock history"
            )
        scope_key = RESTRICTED_VALUATION_PREFIX + scope_key
    return scope_key


def _check_closed_sessions(
    datasets: dict[str, CanonicalDataset],
    request: HistoryPreparationRequest,
    previous_end: date,
    sessions: tuple[str, ...],
) -> None:
    """A fully empty or missing session cannot advance the completed pointer."""
    if not sessions or sessions[-1] != request.end:
        raise AppBuilderError("requested close missing from the trading calendar")
    end = date.fromisoformat(request.end)
    expected = {date.fromisoformat(day) for day in sessions}
    calendar = datasets["calendar"].frame.lazy()
    next_open = (
        calendar.filter((pl.col("is_open") == 1) & (pl.col("trade_date") > end))
        .select(pl.col("trade_date").min())
        .collect()
        .item()
    )
    if not isinstance(next_open, date):
        raise AppBuilderError("closed history is missing the next open trading session")
    first = previous_end + timedelta(days=1)
    opens = open_trading_schedule(calendar, first.isoformat(), next_open.isoformat())
    if {date.fromisoformat(day) for day in opens["trade_date"][:-1]} != expected:
        raise AppBuilderError(
            "retained and live calendars disagree on new trading sessions"
        )
    for dataset in ("stock_daily", "stock_status", "adj_factor", "stock_limit"):
        observed = datasets[dataset].frame.lazy()
        days = set(
            observed.filter(pl.col("trade_date").is_in(expected))
            .select("trade_date")
            .unique()
            .collect()["trade_date"]
            .to_list()
        )
        if missing := sorted(expected - days):
            raise AppBuilderError(
                f"closed history missing {dataset} sessions: {missing}"
            )
    if not request.benchmark:
        return
    rows = (
        datasets["index_daily"]
        .frame.lazy()
        .filter(pl.col("trade_date").is_in(expected) & (pl.col("close") > 0))
        .select("instrument_id", "trade_date")
        .unique()
        .collect()
    )
    missing_benchmarks = {
        (iid, day) for iid in request.benchmark.values() for day in expected
    } - set(rows.iter_rows())
    if missing_benchmarks:
        raise AppBuilderError(
            f"closed history missing benchmark sessions: {sorted(missing_benchmarks)}"
        )
