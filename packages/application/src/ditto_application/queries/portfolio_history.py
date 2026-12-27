"""
Exact-identity historical valuation and flow-adjusted returns (accounts v1).

The query replays an explicit ledger revision day by day against retained
PIT-visible prices, classifies external cash flows, and delegates linking to
the pure portfolio contract (:mod:`ditto_portfolio.account_returns`).  The
engine is account-kind agnostic: MANUAL and PAPER accounts share one replay
machine and differ only in the account-kind gate, the paper-session binding,
and the error/result identities.  It is read-only: no backtest runs, no
ledger writes, no silent "latest" fallback — prices come from exact canonical
publications and the ledger from an exact append-order revision.

Valuation is retrospective under the explicit knowledge/publication cutoffs; it does
not claim that D+1 data was available for a decision at D's close. Open sessions
require their prepared valuation marks; closed dates can carry verified prior marks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

from ditto_data.services.lake_market import LakeMarketReader
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import json_dumps_bytes
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
    AccountKind,
    AccountLedgerError,
    ledger_hash,
    ledger_parse_date,
)
from ditto_portfolio.account_projection import (
    CONSOLIDATED_MANUAL_ACCOUNT_ID,
    AccountLedgerRebuilder,
    PortfolioSnapshot,
    consolidate_ledger_hash,
    consolidate_portfolio_snapshots,
    is_consolidated_manual_account_id,
    resolve_effective_events,
)
from ditto_portfolio.account_returns import (
    ExternalFlow,
    ExternalFlowKind,
    ReturnSeries,
    ValuationObservation,
    compute_return_series,
)
from ditto_portfolio.errors import PortfolioError

from ditto_application.exceptions import AppQueryError
from ditto_application.queries.account_ledger import LedgerRevision
from ditto_application.queries.account_risk import (
    RISK_POLICY_VERSION,
    AccountRiskView,
    build_account_risk_view,
)
from ditto_application.queries.history_valuation import (
    VALUATION_POLICY_VERSION,
    HistoryPointView,
    HistoryQuality,
    HistorySegmentView,
    PricedBar,
    build_history_points,
    build_history_segments,
    price_at,
)
from ditto_application.queries.published_valuation import (
    PublishedValuation,
)

__all__ = [
    "VALUATION_POLICY_VERSION",
    "AccountHistoryRequest",
    "AccountHistoryView",
    "AccountRiskView",
    "GetManualHistoryQuery",
    "GetPaperHistoryQuery",
    "HistoryPointView",
    "HistoryQuality",
    "HistorySegmentView",
    "ManualDisplayHistoryRequest",
    "PaperHistoryRequest",
    "PaperHistoryResolveInput",
]

_LEDGER_HASH_PREFIX = "account-ledger:sha256:"

_ZERO = Decimal("0")

_CASH_FLOW_TYPES = frozenset(
    {
        AccountEventType.OPENING_CASH,
        AccountEventType.DEPOSIT,
        AccountEventType.WITHDRAWAL,
    }
)
_SECURITY_TRANSFER_TYPES = frozenset(
    {
        AccountEventType.OPENING_POSITION,
        AccountEventType.TRANSFER_IN,
        AccountEventType.TRANSFER_OUT,
    }
)


@dataclass(frozen=True)
class _HistoryFlavor:
    """Kind-scoped identities: error codes, result prefix, and account gate."""

    account_kind: AccountKind
    kind_label: str
    code_prefix: str
    failure_context: str
    result_prefix: str


_MANUAL_FLAVOR = _HistoryFlavor(
    account_kind=AccountKind.MANUAL,
    kind_label="MANUAL",
    code_prefix="MANUAL_HISTORY",
    failure_context="manual history",
    result_prefix="manual-history:sha256:",
)
_PAPER_FLAVOR = _HistoryFlavor(
    account_kind=AccountKind.PAPER,
    kind_label="PAPER",
    code_prefix="PAPER_HISTORY",
    failure_context="paper history",
    result_prefix="paper-history:sha256:",
)


@dataclass(frozen=True, kw_only=True)
class AccountHistoryRequest:
    """Exact read identity for one account-kind-scoped historical series."""

    account_id: str
    start_date: str
    end_date: str
    knowledge_cutoff: datetime
    publication_cutoff: datetime
    data_version_ids: tuple[str, ...]
    ledger_event_count: int
    ledger_hash: str

    def result_identity(self) -> dict[str, object]:
        """Request facts bound into the replayable result identity."""
        return {
            "account_id": self.account_id,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "knowledge_cutoff": self.knowledge_cutoff.isoformat(),
            "publication_cutoff": self.publication_cutoff.isoformat(),
            "data_version_ids": list(self.data_version_ids),
        }


@dataclass(frozen=True, kw_only=True)
class ManualDisplayHistoryRequest(AccountHistoryRequest):
    """Read-only clock view. The full revision is verified before projecting it."""

    def result_identity(self) -> dict[str, object]:
        """Separate a projected view from a strict published revision replay."""
        return {**super().result_identity(), "ledger_view": "historical"}


@dataclass(frozen=True, kw_only=True)
class PaperHistoryRequest(AccountHistoryRequest):
    """Exact read identity for one PAPER series, anchored to one session."""

    session_id: str

    def result_identity(self) -> dict[str, object]:
        """Extend the replay identity with the bound session."""
        return {**super().result_identity(), "session_id": self.session_id}


@dataclass(frozen=True, kw_only=True)
class PaperHistoryResolveInput:
    """Optional-context request for interactive PAPER history resolution."""

    account_id: str
    start_date: str
    end_date: str
    session_id: str | None = None
    knowledge_cutoff: datetime | None = None
    publication_cutoff: datetime | None = None
    data_version_ids: tuple[str, ...] | None = None
    ledger_event_count: int | None = None
    ledger_hash_value: str | None = None


@dataclass(frozen=True, kw_only=True)
class AccountHistoryView:
    """Complete replayable result for one account and range."""

    result_id: str
    account_id: str
    currency: str
    start_date: str
    end_date: str
    knowledge_cutoff: datetime
    publication_cutoff: datetime
    source_snapshot_ids: tuple[str, ...]
    data_version_ids: tuple[str, ...]
    data_limitations: tuple[str, ...]
    ledger_revision: LedgerRevision
    method: str
    valuation_policy_version: str
    points: tuple[HistoryPointView, ...]
    segments: tuple[HistorySegmentView, ...]
    risk: AccountRiskView


def _error(
    flavor: _HistoryFlavor,
    code_suffix: str,
    reason: str,
    **details: object,
) -> AppQueryError:
    return AppQueryError(
        f"{flavor.failure_context} query failed closed: {reason}",
        details={
            "code": f"{flavor.code_prefix}_{code_suffix}",
            "reason": reason,
            **details,
        },
    )


def _parse_request_date(value: str, field: str, flavor: _HistoryFlavor) -> date:
    try:
        return ledger_parse_date(value, field)
    except AccountLedgerError as exc:
        raise _error(
            flavor,
            "REQUEST_INVALID",
            f"{field} must be YYYY-MM-DD",
            field=field,
        ) from exc


def _validate_request(request: AccountHistoryRequest, flavor: _HistoryFlavor) -> None:
    if not request.account_id.strip():
        raise _error(flavor, "REQUEST_INVALID", "account_id must be non-empty")
    start = _parse_request_date(request.start_date, "start_date", flavor)
    end = _parse_request_date(request.end_date, "end_date", flavor)
    if start > end:
        raise _error(
            flavor,
            "REQUEST_INVALID",
            "start_date cannot be after end_date",
        )
    if request.knowledge_cutoff.tzinfo is None:
        raise _error(
            flavor,
            "REQUEST_INVALID",
            "knowledge_cutoff must be timezone-aware",
        )
    if request.publication_cutoff.tzinfo is None:
        raise _error(
            flavor,
            "REQUEST_INVALID",
            "publication_cutoff must be timezone-aware",
        )
    if request.publication_cutoff > request.knowledge_cutoff:
        raise _error(
            flavor,
            "REQUEST_INVALID",
            "publication_cutoff cannot exceed knowledge_cutoff",
        )
    if not request.data_version_ids:
        raise _error(
            flavor,
            "REQUEST_INVALID",
            "at least one price source snapshot is required",
        )
    if len(set(request.data_version_ids)) != len(request.data_version_ids):
        raise _error(
            flavor,
            "REQUEST_INVALID",
            "price source snapshots must be unique",
        )
    if request.ledger_event_count < 1:
        raise _error(
            flavor,
            "REQUEST_INVALID",
            "ledger_event_count must be positive",
        )
    if not request.ledger_hash.startswith(_LEDGER_HASH_PREFIX):
        raise _error(
            flavor,
            "REQUEST_INVALID",
            "ledger_hash must be an account-ledger:sha256: identity",
        )


def _effective_flows(
    effective_events: tuple[AccountEvent, ...],
    *,
    start: str,
    end: str,
) -> tuple[ExternalFlow, ...]:
    flows: list[ExternalFlow] = []
    for event in effective_events:
        if not (start <= event.trade_date <= end):
            continue
        effective_type = event.replacement_event_type or event.event_type
        if effective_type in _CASH_FLOW_TYPES:
            flows.append(
                ExternalFlow(
                    on_date=event.trade_date,
                    amount=event.net_cash,
                    position=event.flow_position,
                    kind=ExternalFlowKind.CASH,
                )
            )
        elif effective_type in _SECURITY_TRANSFER_TYPES:
            flows.append(
                ExternalFlow(
                    on_date=event.trade_date,
                    amount=_ZERO,
                    position=None,
                    kind=ExternalFlowKind.SECURITY_TRANSFER,
                )
            )
    return tuple(flows)


def _result_id(
    request: AccountHistoryRequest,
    *,
    revision: LedgerRevision,
    series: ReturnSeries,
    priced_dates: tuple[tuple[str, tuple[PricedBar, ...]], ...],
    flows: tuple[ExternalFlow, ...],
    flavor: _HistoryFlavor,
) -> str:
    payload = {
        **request.result_identity(),
        "ledger_revision": {
            "event_count": revision.event_count,
            "ledger_hash": revision.ledger_hash,
        },
        "method": series.method,
        "policy": VALUATION_POLICY_VERSION,
        # 风险口径版本入身份：口径升级后同请求换 result_id（票 777 对抗轴）。
        "risk_policy": RISK_POLICY_VERSION,
        "priced_dates": [
            (
                on_date,
                [
                    (
                        bar.instrument_id,
                        str(bar.price),
                        bar.occurred_at.isoformat(),
                        bar.source_snapshot_id,
                        bar.carried,
                    )
                    for bar in sorted(prices, key=lambda item: item.instrument_id)
                ],
            )
            for on_date, prices in priced_dates
        ],
        "flows": [
            (
                flow.on_date,
                str(flow.amount),
                flow.position.value if flow.position is not None else None,
                flow.kind.value,
            )
            for flow in flows
        ],
    }
    digest = sha256(json_dumps_bytes(payload, sort_keys=True)).hexdigest()
    return f"{flavor.result_prefix}{digest}"


class _AccountHistoryEngine:
    """Kind-agnostic replay of one ledger revision into a return series."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        lake_market: LakeMarketReader,
        rebuilder: AccountLedgerRebuilder,
        flavor: _HistoryFlavor,
    ) -> None:
        self._journal = journal
        self._lake_market = lake_market
        self._rebuilder = rebuilder
        self._flavor = flavor

    @property
    def journal(self) -> AccountEventJournalPort:
        """Expose read-only access to the bound account journal."""
        return self._journal

    @property
    def lake_market(self) -> LakeMarketReader:
        """Expose read-only access to the bound LakeMarketReader."""
        return self._lake_market

    def history(self, request: AccountHistoryRequest) -> AccountHistoryView:
        """Return the exact replayable series or fail closed."""
        _validate_request(request, self._flavor)
        if (
            self._flavor.account_kind is AccountKind.MANUAL
            and is_consolidated_manual_account_id(request.account_id)
        ):
            return self._consolidated_manual_history(request)
        account = self._account(request.account_id)
        prefix = self._ledger_prefix(request)
        effective = resolve_effective_events(prefix)
        return self._build(
            request=request,
            account=account,
            prefix=prefix,
            effective=effective,
        )

    def _visible_manual_events(
        self,
        events: tuple[AccountEvent, ...],
        request: AccountHistoryRequest,
    ) -> tuple[AccountEvent, ...]:
        if not isinstance(request, ManualDisplayHistoryRequest):
            if any(event.recorded_at > request.knowledge_cutoff for event in events):
                raise _error(
                    self._flavor,
                    "LEDGER_CUTOFF_HIDDEN",
                    "ledger revision contains events recorded after the cutoff",
                )
            return events
        # The revision names the journal, including later bookings. Resolve
        # controls only after removing facts unavailable at the chosen clock.
        return tuple(
            e
            for e in events
            if e.trade_date <= request.end_date
            and e.recorded_at <= request.knowledge_cutoff
        )

    def _load_consolidated_manual_streams(
        self,
        request: AccountHistoryRequest,
    ) -> list[
        tuple[AccountDefinition, tuple[AccountEvent, ...], tuple[AccountEvent, ...]]
    ]:
        manual_accounts = sorted(
            (
                acct
                for acct in self._journal.list_accounts()
                if acct.kind is AccountKind.MANUAL
            ),
            key=lambda a: a.account_id,
        )
        if not manual_accounts:
            raise _error(
                self._flavor,
                "ACCOUNT_NOT_FOUND",
                "no MANUAL accounts available for ALL_MANUAL history",
                account_id=request.account_id,
            )
        streams: list[
            tuple[AccountDefinition, tuple[AccountEvent, ...], tuple[AccountEvent, ...]]
        ] = []
        full_hashes: list[tuple[str, str]] = []
        total_events = 0
        for acct in manual_accounts:
            evs = tuple(self._journal.list_events(acct.account_id))
            total_events += len(evs)
            full_hashes.append((acct.account_id, ledger_hash(evs)))
            visible = self._visible_manual_events(evs, request)
            streams.append((acct, visible, resolve_effective_events(visible)))

        composite_hash = consolidate_ledger_hash(full_hashes)
        if total_events != request.ledger_event_count:
            raise _error(
                self._flavor,
                "LEDGER_REVISION_COUNT_INVALID",
                "consolidated ledger event count differs from request",
                requested=request.ledger_event_count,
                actual=total_events,
            )
        if composite_hash != request.ledger_hash:
            raise _error(
                self._flavor,
                "LEDGER_REVISION_MISMATCH",
                "computed consolidated ledger revision hash differs from request",
            )
        return streams

    def _collect_consolidated_observations(
        self,
        *,
        streams: list[
            tuple[AccountDefinition, tuple[AccountEvent, ...], tuple[AccountEvent, ...]]
        ],
        valuation: PublishedValuation,
        valuation_dates: list[date],
    ) -> tuple[
        list[ValuationObservation],
        list[tuple[str, tuple[PricedBar, ...]]],
        dict[str, Decimal],
        dict[str, tuple[HistoryQuality, ...]],
    ]:
        bar_dates = valuation.trading_days
        bars = valuation.bars
        observations: list[ValuationObservation] = []
        priced_dates: list[tuple[str, tuple[PricedBar, ...]]] = []
        display_cash: dict[str, Decimal] = {}
        gap_quality: dict[str, tuple[HistoryQuality, ...]] = {}
        previous_valued = False

        for day in valuation_dates:
            day_iso = day.isoformat()
            unvalued_snaps = [
                self._rebuild(acct, evs, day_iso, prices=None)
                for acct, evs, _ in streams
            ]
            merged_unvalued = consolidate_portfolio_snapshots(
                unvalued_snaps, as_of=day_iso
            )
            held = sorted(
                int(pos.instrument_id)
                for pos in merged_unvalued.positions
                if pos.quantity > _ZERO
            )
            priced: list[PricedBar] = []
            missing: list[HistoryQuality] = []
            for iid in held:
                priced_bar = price_at(
                    instrument_id=iid,
                    bars=bars.get(iid, ()),
                    on_date=day,
                    market_traded_on_date=(day in bar_dates),
                )
                if isinstance(priced_bar, PricedBar):
                    priced.append(priced_bar)
                else:
                    missing.append(priced_bar)
            if missing:
                display_cash[day_iso] = merged_unvalued.cash.total
                gap_quality[day_iso] = tuple(missing)
                previous_valued = False
                continue
            price_map = {InstrumentId(b.instrument_id): b.price for b in priced}
            valued_snaps = [
                self._rebuild(acct, evs, day_iso, prices=price_map)
                for acct, evs, _ in streams
            ]
            merged_snap = consolidate_portfolio_snapshots(valued_snaps, as_of=day_iso)
            observations.append(
                ValuationObservation(
                    on_date=day_iso,
                    total_value=merged_snap.total_value,
                    gap_before=not previous_valued and bool(observations),
                )
            )
            priced_dates.append((day_iso, tuple(priced)))
            display_cash[day_iso] = merged_snap.cash.total
            previous_valued = True
        return observations, priced_dates, display_cash, gap_quality

    def _consolidated_manual_history(
        self,
        request: AccountHistoryRequest,
    ) -> AccountHistoryView:
        streams = self._load_consolidated_manual_streams(request)
        start = _parse_request_date(request.start_date, "start_date", self._flavor)
        end = _parse_request_date(request.end_date, "end_date", self._flavor)
        all_effective = tuple(ev for _, _, eff in streams for ev in eff)
        flows = _effective_flows(
            all_effective, start=request.start_date, end=request.end_date
        )
        event_dates = {
            ledger_parse_date(ev.trade_date, "trade_date") for ev in all_effective
        }
        instrument_ids = {
            int(pos.instrument_id)
            for day in ({start} | {d for d in event_dates if start <= d <= end})
            for acct, evs, _ in streams
            for pos in self._rebuild(acct, evs, day.isoformat(), prices=None).positions
            if pos.quantity > _ZERO
        }
        valuation = PublishedValuation(
            self._lake_market,
            request.data_version_ids,
            start=start,
            end=end,
            instrument_ids=tuple(sorted(instrument_ids)),
            knowledge_cutoff=request.knowledge_cutoff,
            publication_cutoff=request.publication_cutoff,
        )
        inception = min(event_dates) if event_dates else None
        valuation_dates = sorted(
            day
            for day in valuation.trading_days | event_dates
            if start <= day <= end
            and (
                inception is not None
                or not isinstance(request, ManualDisplayHistoryRequest)
            )
            and (inception is None or day >= inception)
        )
        observations, priced_dates, display_cash, gap_quality = (
            self._collect_consolidated_observations(
                streams=streams,
                valuation=valuation,
                valuation_dates=valuation_dates,
            )
        )

        observation_dates = {obs.on_date for obs in observations}
        calculator_flows = tuple(
            flow for flow in flows if flow.on_date in observation_dates
        )
        try:
            series = compute_return_series(
                observations=tuple(observations),
                flows=calculator_flows,
            )
        except PortfolioError as exc:
            raise _error(self._flavor, "RETURN_SERIES_INVALID", str(exc)) from exc

        revision = LedgerRevision(
            event_count=request.ledger_event_count,
            ledger_hash=request.ledger_hash,
        )
        result_id = _result_id(
            request,
            revision=revision,
            series=series,
            priced_dates=tuple(priced_dates),
            flows=flows,
            flavor=self._flavor,
        )
        flows_by_date: dict[str, Decimal] = {}
        for flow in flows:
            if flow.kind is ExternalFlowKind.CASH:
                flows_by_date[flow.on_date] = (
                    flows_by_date.get(flow.on_date, _ZERO) + flow.amount
                )
        points = build_history_points(
            series=series,
            valuation_dates=valuation_dates,
            priced_dates=dict(priced_dates),
            display_cash=display_cash,
            gap_quality=gap_quality,
            flows_by_date=flows_by_date,
        )
        segments = build_history_segments(series)
        valuation.assert_usable()
        return AccountHistoryView(
            result_id=result_id,
            account_id=CONSOLIDATED_MANUAL_ACCOUNT_ID,
            currency="CNY",
            start_date=request.start_date,
            end_date=request.end_date,
            knowledge_cutoff=request.knowledge_cutoff,
            publication_cutoff=request.publication_cutoff,
            source_snapshot_ids=tuple(
                f"canonical:{v}" for v in request.data_version_ids
            ),
            data_version_ids=request.data_version_ids,
            data_limitations=valuation.limitations,
            ledger_revision=revision,
            method=series.method,
            valuation_policy_version=VALUATION_POLICY_VERSION,
            points=points,
            segments=segments,
            risk=build_account_risk_view(points=points, segments=segments),
        )

    def _account(self, account_id: str) -> AccountDefinition:
        account = self._journal.get_account(account_id)
        if account is None:
            raise _error(
                self._flavor,
                "ACCOUNT_NOT_FOUND",
                "account not found",
                account_id=account_id,
            )
        if account.kind is not self._flavor.account_kind:
            raise _error(
                self._flavor,
                "ACCOUNT_KIND_MISMATCH",
                f"account is not a {self._flavor.kind_label} account",
                account_id=account_id,
            )
        return account

    def _ledger_prefix(
        self,
        request: AccountHistoryRequest,
    ) -> tuple[AccountEvent, ...]:
        events = tuple(self._journal.list_events(request.account_id))
        if len(events) < request.ledger_event_count:
            raise _error(
                self._flavor,
                "LEDGER_REVISION_COUNT_INVALID",
                "ledger stream is shorter than the requested revision",
                requested=request.ledger_event_count,
                actual=len(events),
            )
        prefix = events[: request.ledger_event_count]
        if ledger_hash(prefix) != request.ledger_hash:
            raise _error(
                self._flavor,
                "LEDGER_REVISION_MISMATCH",
                "computed ledger revision hash differs from request",
            )
        if self._flavor.account_kind is AccountKind.MANUAL:
            return self._visible_manual_events(prefix, request)
        if any(event.recorded_at > request.knowledge_cutoff for event in prefix):
            raise _error(
                self._flavor,
                "LEDGER_CUTOFF_HIDDEN",
                "ledger revision contains events recorded after the cutoff",
            )
        return prefix

    def _build(
        self,
        *,
        request: AccountHistoryRequest,
        account: AccountDefinition,
        prefix: tuple[AccountEvent, ...],
        effective: tuple[AccountEvent, ...],
    ) -> AccountHistoryView:
        flavor = self._flavor
        start = _parse_request_date(request.start_date, "start_date", flavor)
        end = _parse_request_date(request.end_date, "end_date", flavor)
        flows = _effective_flows(
            effective, start=request.start_date, end=request.end_date
        )
        event_dates = {
            ledger_parse_date(event.trade_date, "trade_date") for event in effective
        }
        # Holdings only change on ledger event dates. Include the opening state,
        # but do not require prices for already closed or future positions.
        instrument_ids: set[int] = set()
        for day in {start} | {day for day in event_dates if start <= day <= end}:
            snapshot = self._rebuild(account, prefix, day.isoformat(), prices=None)
            instrument_ids.update(
                int(position.instrument_id)
                for position in snapshot.positions
                if position.quantity > _ZERO
            )
        valuation = PublishedValuation(
            self._lake_market,
            request.data_version_ids,
            start=start,
            end=end,
            instrument_ids=tuple(sorted(instrument_ids)),
            knowledge_cutoff=request.knowledge_cutoff,
            publication_cutoff=request.publication_cutoff,
        )
        bar_dates = valuation.trading_days
        inception = min(event_dates) if event_dates else None
        valuation_dates = sorted(
            day
            for day in bar_dates | event_dates
            if start <= day <= end
            and (
                inception is not None
                or not isinstance(request, ManualDisplayHistoryRequest)
            )
            and (inception is None or day >= inception)
        )
        result = self._series(
            request=request,
            account=account,
            prefix=prefix,
            valuation_dates=valuation_dates,
            valuation=valuation,
            flows=flows,
        )
        valuation.assert_usable()
        return result

    def _series(
        self,
        *,
        request: AccountHistoryRequest,
        account: AccountDefinition,
        prefix: tuple[AccountEvent, ...],
        valuation_dates: list[date],
        valuation: PublishedValuation,
        flows: tuple[ExternalFlow, ...],
    ) -> AccountHistoryView:
        bars, bar_dates = valuation.bars, valuation.trading_days
        observations: list[ValuationObservation] = []
        priced_dates: list[tuple[str, tuple[PricedBar, ...]]] = []
        display_cash: dict[str, Decimal] = {}
        gap_quality: dict[str, tuple[HistoryQuality, ...]] = {}
        previous_valued = False
        for day in valuation_dates:
            unvalued = self._rebuild(account, prefix, day.isoformat(), prices=None)
            held = {
                position.instrument_id
                for position in unvalued.positions
                if position.quantity > _ZERO
            }
            market_traded_on_date = day in bar_dates
            priced: list[PricedBar] = []
            missing: list[HistoryQuality] = []
            for instrument_id in sorted(int(item) for item in held):
                priced_bar = price_at(
                    instrument_id=instrument_id,
                    bars=bars.get(instrument_id, ()),
                    on_date=day,
                    market_traded_on_date=market_traded_on_date,
                )
                if isinstance(priced_bar, PricedBar):
                    priced.append(priced_bar)
                else:
                    missing.append(priced_bar)
            if missing:
                day_key = day.isoformat()
                display_cash[day_key] = unvalued.cash.total
                gap_quality[day_key] = tuple(missing)
                previous_valued = False
                continue
            snapshot = self._rebuild(
                account,
                prefix,
                day.isoformat(),
                prices={InstrumentId(bar.instrument_id): bar.price for bar in priced},
            )
            observations.append(
                ValuationObservation(
                    on_date=day.isoformat(),
                    total_value=snapshot.total_value,
                    gap_before=not previous_valued and bool(observations),
                )
            )
            priced_dates.append((day.isoformat(), tuple(priced)))
            display_cash[day.isoformat()] = snapshot.cash.total
            previous_valued = True

        observation_dates = {obs.on_date for obs in observations}
        calculator_flows = tuple(
            flow for flow in flows if flow.on_date in observation_dates
        )
        try:
            series = compute_return_series(
                observations=tuple(observations),
                flows=calculator_flows,
            )
        except PortfolioError as exc:
            raise _error(
                self._flavor,
                "RETURN_SERIES_INVALID",
                str(exc),
            ) from exc
        revision = LedgerRevision(
            event_count=request.ledger_event_count,
            ledger_hash=request.ledger_hash,
        )
        result_id = _result_id(
            request,
            revision=revision,
            series=series,
            priced_dates=tuple(priced_dates),
            flows=flows,
            flavor=self._flavor,
        )
        flows_by_date: dict[str, Decimal] = {}
        for flow in flows:
            if flow.kind is ExternalFlowKind.CASH:
                flows_by_date[flow.on_date] = (
                    flows_by_date.get(flow.on_date, _ZERO) + flow.amount
                )
        points = build_history_points(
            series=series,
            valuation_dates=valuation_dates,
            priced_dates=dict(priced_dates),
            display_cash=display_cash,
            gap_quality=gap_quality,
            flows_by_date=flows_by_date,
        )
        segments = build_history_segments(series)
        return AccountHistoryView(
            result_id=result_id,
            account_id=account.account_id,
            currency="CNY",
            start_date=request.start_date,
            end_date=request.end_date,
            knowledge_cutoff=request.knowledge_cutoff,
            publication_cutoff=request.publication_cutoff,
            source_snapshot_ids=tuple(
                f"canonical:{v}" for v in request.data_version_ids
            ),
            data_version_ids=request.data_version_ids,
            data_limitations=valuation.limitations,
            ledger_revision=revision,
            method=series.method,
            valuation_policy_version=VALUATION_POLICY_VERSION,
            points=points,
            segments=segments,
            risk=build_account_risk_view(points=points, segments=segments),
        )

    def _rebuild(
        self,
        account: AccountDefinition,
        prefix: tuple[AccountEvent, ...],
        as_of: str,
        prices: dict[InstrumentId, Decimal] | None,
    ) -> PortfolioSnapshot:
        try:
            return self._rebuilder.rebuild(
                account=account,
                events=prefix,
                as_of=as_of,
                valuation_prices=prices,
            )
        except AccountLedgerError as exc:
            raise _error(
                self._flavor,
                "LEDGER_REBUILD_FAILED",
                str(exc),
            ) from exc


class GetManualHistoryQuery:
    """Replay one MANUAL ledger revision into a flow-adjusted return series."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        lake_market: LakeMarketReader,
        rebuilder: AccountLedgerRebuilder | None = None,
    ) -> None:
        self._engine = _AccountHistoryEngine(
            journal=journal,
            lake_market=lake_market,
            rebuilder=rebuilder or AccountLedgerRebuilder(),
            flavor=_MANUAL_FLAVOR,
        )

    def history(self, request: AccountHistoryRequest) -> AccountHistoryView:
        """Return the exact replayable series or fail closed."""
        return self._engine.history(request)


class GetPaperHistoryQuery:
    """Replay one PAPER ledger revision, session-bound, into a return series."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        session_store: PaperSessionStorePort,
        lake_market: LakeMarketReader,
        rebuilder: AccountLedgerRebuilder | None = None,
    ) -> None:
        self._session_store = session_store
        self._engine = _AccountHistoryEngine(
            journal=journal,
            lake_market=lake_market,
            rebuilder=rebuilder or AccountLedgerRebuilder(),
            flavor=_PAPER_FLAVOR,
        )

    def history(self, request: PaperHistoryRequest) -> AccountHistoryView:
        """Validate the session-account binding, then replay fail-closed."""
        if not request.session_id.strip():
            raise _error(
                _PAPER_FLAVOR,
                "REQUEST_INVALID",
                "session_id must be non-empty",
            )
        session = self._session_store.get_session(request.session_id)
        if session is None:
            raise _error(
                _PAPER_FLAVOR,
                "SESSION_NOT_FOUND",
                "paper session was not found",
                session_id=request.session_id,
            )
        if session.account_id != request.account_id:
            raise _error(
                _PAPER_FLAVOR,
                "SESSION_ACCOUNT_MISMATCH",
                "paper session belongs to a different account",
                session_id=request.session_id,
                session_account_id=session.account_id,
            )
        return self._engine.history(request)

    def _resolve_session_id(self, account_id: str, session_id: str | None) -> str:
        if session_id is not None:
            return session_id
        sessions = self._session_store.list_sessions(account_id)
        if not sessions:
            raise _error(
                _PAPER_FLAVOR,
                "SESSION_NOT_FOUND",
                "paper account has no sessions",
                account_id=account_id,
            )
        return sessions[-1].session_id

    def _resolve_ledger_revision(
        self,
        *,
        account_id: str,
        ledger_event_count: int | None,
        ledger_hash_value: str | None,
    ) -> tuple[int, str, datetime | None]:
        if (ledger_event_count is None) != (ledger_hash_value is None):
            raise _error(
                _PAPER_FLAVOR,
                "REQUEST_INVALID",
                "ledger_event_count and ledger_hash must be supplied together",
            )
        if ledger_event_count is not None and ledger_hash_value is not None:
            return ledger_event_count, ledger_hash_value, None
        events = self._engine.journal.list_events(account_id)
        if not events:
            raise _error(
                _PAPER_FLAVOR,
                "LEDGER_EMPTY",
                "paper account has no ledger events",
                account_id=account_id,
            )
        return len(events), ledger_hash(events), max(ev.recorded_at for ev in events)

    def _resolve_data_versions(
        self, data_version_ids: tuple[str, ...] | None
    ) -> tuple[str, ...]:
        if data_version_ids:
            return data_version_ids
        versions = [
            self._engine.lake_market.version_id(ds)
            for ds in ("eq_bar_daily", "etf_bar_daily")
            if self._engine.lake_market.catalog_store.get_watermark(ds) is not None
        ]
        if not versions:
            versions.append(self._engine.lake_market.version_id("eq_bar_daily"))
        return tuple(dict.fromkeys(versions))

    def resolve_and_history(
        self,
        request: PaperHistoryResolveInput,
    ) -> AccountHistoryView:
        """Resolve omitted interactive context params, then replay fail-closed."""
        resolved_session = self._resolve_session_id(
            request.account_id, request.session_id
        )
        resolved_count, resolved_hash, latest_recorded = self._resolve_ledger_revision(
            account_id=request.account_id,
            ledger_event_count=request.ledger_event_count,
            ledger_hash_value=request.ledger_hash_value,
        )
        end_d = _parse_request_date(request.end_date, "end_date", _PAPER_FLAVOR)
        default_eod = datetime(
            end_d.year,
            end_d.month,
            end_d.day,
            23,
            59,
            59,
            tzinfo=ZoneInfo("Asia/Shanghai"),
        )
        resolved_pc = request.publication_cutoff or (
            request.knowledge_cutoff
            if request.knowledge_cutoff is not None
            else default_eod
        )
        if request.knowledge_cutoff is not None:
            resolved_kc = request.knowledge_cutoff
        elif latest_recorded is not None and latest_recorded > resolved_pc:
            resolved_kc = latest_recorded
        else:
            resolved_kc = resolved_pc
        resolved_versions = self._resolve_data_versions(request.data_version_ids)

        return self.history(
            PaperHistoryRequest(
                account_id=request.account_id,
                session_id=resolved_session,
                start_date=request.start_date,
                end_date=request.end_date,
                knowledge_cutoff=resolved_kc,
                publication_cutoff=resolved_pc,
                data_version_ids=resolved_versions,
                ledger_event_count=resolved_count,
                ledger_hash=resolved_hash,
            )
        )
