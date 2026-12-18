"""Read-only queries for today's active strategy signals, 1R sizing, and vetoes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import (
    SignalVetoRow,
    StateControlStore,
    WorkstationResearchStatePort,
    workstation_research_state_for_root,
)
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_portfolio.position_sizing import (
    HoldingIndustryExposure,
    PositionSizingError,
    PreTrade1RRequest,
    PreTrade1RResult,
    calculate_pre_trade_1r,
)
from ditto_strategy.spec_v3.store import (
    EodSignalV3StorePort,
    StrategySpecV3StorePort,
)

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market_lookup import (
    load_close_prices_on,
    load_industry_map,
)

__all__ = [
    "SignalsV2QueryService",
    "Size1RQueryRequest",
    "TodaySignalRow",
    "TodaySignalsView",
]


@dataclass(frozen=True, slots=True)
class TodaySignalRow:
    """One active target signal enriched with holding diff, minefields, & veto."""

    signal_id: str
    strategy_id: str
    strategy_name: str
    signal_date: date
    intended_trade_date: date
    instrument_id: int
    ts_code: str
    name: str
    direction: Literal["buy", "sell", "hold"]
    target_weight: float
    manual_current_weight: float
    paper_current_weight: float
    weight_delta_vs_manual: float
    score: float
    rank: int
    reference_price: float
    industry: str
    is_one_word_limit: bool
    is_suspended: bool
    has_recent_unlock_30d: bool
    is_vetoed: bool
    veto_reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class TodaySignalsView:
    """Active strategy targets vs Paper/Manual holdings on ``signal_date``."""

    signal_date: date
    active_strategy_count: int
    signals: tuple[TodaySignalRow, ...]
    veto_count: int


@dataclass(frozen=True, slots=True)
class Size1RQueryRequest:
    """Request to compute pre-trade 1R position size enriched with live holdings."""

    total_capital: Decimal
    risk_pct: Decimal
    entry_price: Decimal
    stop_price: Decimal
    instrument_id: int | None = None
    instrument_code: str = ""
    board: str | None = None
    target_price: Decimal | None = None
    available_cash: Decimal | None = None
    max_position_weight: Decimal = Decimal("1.0")
    account_id: str | None = None
    as_of_date: date | None = None


class SignalsV2QueryService:
    """Read-only service for `/api/v1/portfolio/signals/*` queries."""

    def __init__(
        self,
        *,
        strategy_store: StrategySpecV3StorePort,
        signal_store: EodSignalV3StorePort,
        control_store: StateControlStore,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        workstation_state: WorkstationResearchStatePort | None = None,
    ) -> None:
        self._strategy_store = strategy_store
        self._signal_store = signal_store
        self._control_store = control_store
        self._workstation_state: WorkstationResearchStatePort = (
            workstation_state
            if workstation_state is not None
            else workstation_research_state_for_root(control_store.state_root)
        )
        self._journal = account_journal
        self._lake_query = lake_query
        self._rebuilder = AccountLedgerRebuilder()

    def get_today_signals(
        self,
        *,
        signal_date: date,
        manual_account_id: str | None = None,
        paper_account_id: str | None = None,
        strategy_id: str | None = None,
    ) -> TodaySignalsView:
        """Return active targets vs Paper/Manual holdings with minefield flags."""
        active_specs = self._strategy_store.list_active()
        packages = self._signal_store.list_by_date(
            signal_date,
            strategy_id=strategy_id,
        )
        vetoes = self._workstation_state.list_signal_vetoes(
            start_date=signal_date,
            end_date=signal_date,
            strategy_id=strategy_id,
        )
        veto_by_key = {(v.signal_id, v.instrument_id): v for v in vetoes}

        manual_weights = self._account_weights(manual_account_id, signal_date)
        paper_weights = self._account_weights(paper_account_id, signal_date)

        rows: list[TodaySignalRow] = []
        for pkg in packages:
            for item in pkg.items:
                veto = veto_by_key.get((item.signal_id, item.instrument_id))
                m_w = manual_weights.get(item.instrument_id, 0.0)
                p_w = paper_weights.get(item.instrument_id, 0.0)
                rows.append(
                    TodaySignalRow(
                        signal_id=item.signal_id,
                        strategy_id=pkg.strategy_id,
                        strategy_name=pkg.strategy_name,
                        signal_date=pkg.signal_date,
                        intended_trade_date=pkg.intended_trade_date,
                        instrument_id=item.instrument_id,
                        ts_code=item.ts_code,
                        name=item.name,
                        direction=item.direction,
                        target_weight=item.target_weight,
                        manual_current_weight=m_w,
                        paper_current_weight=p_w,
                        weight_delta_vs_manual=round(item.target_weight - m_w, 6),
                        score=item.score,
                        rank=item.rank,
                        reference_price=item.reference_price,
                        industry=item.industry,
                        is_one_word_limit=item.is_one_word_limit,
                        is_suspended=item.is_suspended,
                        has_recent_unlock_30d=item.has_recent_unlock_30d,
                        is_vetoed=veto is not None,
                        veto_reason_code=(
                            veto.veto_reason_code if veto is not None else None
                        ),
                    )
                )

        return TodaySignalsView(
            signal_date=signal_date,
            active_strategy_count=len(active_specs),
            signals=tuple(rows),
            veto_count=len(vetoes),
        )

    def size_pre_trade_1r(self, request: Size1RQueryRequest) -> PreTrade1RResult:
        """Compute pre-trade 1R sizing enriched with holdings & SW L1 industry."""
        code = request.instrument_code
        board = request.board
        industry = "Unclassified"
        ind_map = (
            load_industry_map(self._lake_query, request.as_of_date)
            if request.as_of_date is not None
            else {}
        )

        if request.instrument_id is not None:
            inst_rows = {
                r.instrument_id: r for r in self._control_store.list_instruments()
            }
            meta = inst_rows.get(request.instrument_id)
            if meta is not None:
                if not code:
                    code = meta.ts_code
                if board is None:
                    board = meta.board
            industry = ind_map.get(request.instrument_id, "Unclassified")

        holdings: list[HoldingIndustryExposure] = []
        avail_cash = request.available_cash
        if request.account_id is not None and request.as_of_date is not None:
            account = self._journal.get_account(request.account_id)
            if account is not None:
                events = self._journal.list_events(account.account_id)
                val_prices = load_close_prices_on(self._lake_query, request.as_of_date)
                snap = self._rebuilder.rebuild(
                    account=account,
                    events=events,
                    as_of=request.as_of_date.isoformat(),
                    valuation_prices=val_prices,
                )
                if avail_cash is None:
                    avail_cash = snap.cash.available
                for pos in snap.positions:
                    holdings.append(
                        HoldingIndustryExposure(
                            instrument_id=int(pos.instrument_id),
                            market_value=pos.market_value,
                            industry=ind_map.get(
                                int(pos.instrument_id), "Unclassified"
                            ),
                        )
                    )

        try:
            return calculate_pre_trade_1r(
                PreTrade1RRequest(
                    total_capital=request.total_capital,
                    risk_pct=request.risk_pct,
                    entry_price=request.entry_price,
                    stop_price=request.stop_price,
                    instrument_code=code,
                    board=board,
                    target_price=request.target_price,
                    available_cash=avail_cash,
                    max_position_weight=request.max_position_weight,
                    instrument_industry=industry,
                    current_holdings=tuple(holdings),
                )
            )
        except PositionSizingError as exc:
            raise AppQueryError(str(exc), code="SIZE_1R_INVALID") from exc

    def list_vetoes(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        strategy_id: str | None = None,
        account_id: str | None = None,
        limit: int = 200,
    ) -> tuple[SignalVetoRow, ...]:
        """List persisted PA/ICT/Wyckoff signal vetoes."""
        return tuple(
            self._workstation_state.list_signal_vetoes(
                start_date=start_date,
                end_date=end_date,
                strategy_id=strategy_id,
                account_id=account_id,
                limit=limit,
            )
        )

    def _account_weights(
        self,
        account_id: str | None,
        as_of: date,
    ) -> dict[int, float]:
        if not account_id:
            return {}
        account = self._journal.get_account(account_id)
        if account is None:
            return {}
        events = self._journal.list_events(account_id)
        if not events:
            return {}
        val_prices = load_close_prices_on(self._lake_query, as_of)
        snap = self._rebuilder.rebuild(
            account=account,
            events=events,
            as_of=as_of.isoformat(),
            valuation_prices=val_prices,
        )
        total = float(snap.total_value)
        if total <= 0.0:
            return {}
        return {
            int(p.instrument_id): round(float(p.market_value) / total, 6)
            for p in snap.positions
        }
