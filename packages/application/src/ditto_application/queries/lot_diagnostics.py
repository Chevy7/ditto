"""Application query service for real-account NAV lot-size diagnostics (S5C D4)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market_lookup import (
    latest_series_value_on_or_before,
    load_raw_close_series,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_portfolio.account_projection import (
    CONSOLIDATED_MANUAL_ACCOUNT_ID,
    AccountLedgerRebuilder,
    PortfolioSnapshot,
    consolidate_portfolio_snapshots,
    is_consolidated_manual_account_id,
)
from ditto_portfolio.lot_diagnostics import (
    LotDiscretizationDiagnosticResult,
    LotDiscretizationTarget,
    compute_lot_size_discretization_diagnostics,
)
from ditto_strategy.specs.store import EodSignalStorePort, StrategySpecStorePort

from ditto_application.exceptions import AppNotFoundError, AppQueryError

__all__ = [
    "LotBasketItemInput",
    "LotSizeDiagnosticsQueryService",
    "StrategyPromotionPrecheckView",
]

_DEFAULT_PROMOTION_NAV_CNY = 100_000.0


@dataclass(frozen=True, slots=True)
class LotBasketItemInput:
    """One target basket item submitted for real-NAV lot-size diagnostics."""

    instrument_id: int
    target_weight: float
    price: float | None = None


@dataclass(frozen=True, slots=True)
class StrategyPromotionPrecheckView:
    """Draft -> Active strategy promotion precheck with lot-size diagnostics."""

    strategy_id: str
    strategy_name: str
    strategy_state: str
    account_id: str | None
    as_of_date: date
    basket_source: str
    diagnostics: LotDiscretizationDiagnosticResult


class LotSizeDiagnosticsQueryService:
    """Diagnose real-account lot-size discretization for promotion & signals."""

    def __init__(
        self,
        *,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        account_journal: AccountEventJournalPort | None = None,
        strategy_store: StrategySpecStorePort | None = None,
        signal_store: EodSignalStorePort | None = None,
    ) -> None:
        self._reference_store = reference_store
        self._lake_query = lake_query
        self._account_journal = account_journal
        self._strategy_store = strategy_store
        self._signal_store = signal_store
        self._rebuilder = AccountLedgerRebuilder()

    def _resolve_ledger_nav(self, account_id: str, as_of_date: date) -> Decimal:
        if self._account_journal is None:
            raise AppNotFoundError(f"account journal unavailable: {account_id}")
        clock = QueryClock.post_close(as_of_date)
        if is_consolidated_manual_account_id(account_id):
            accounts = [
                a
                for a in self._account_journal.list_accounts()
                if a.kind.value == "manual"
            ]
            if not accounts:
                raise AppQueryError(
                    "no manual accounts available for consolidated diagnostics",
                    code="ACCOUNT_UNFUNDED",
                )
            snaps = [self._rebuild_snapshot(a.account_id, clock) for a in accounts]
            return consolidate_portfolio_snapshots(
                snaps,
                as_of=as_of_date.isoformat(),
                account_id=CONSOLIDATED_MANUAL_ACCOUNT_ID,
            ).total_value.quantize(Decimal("0.01"))
        if self._account_journal.get_account(account_id) is None:
            raise AppNotFoundError(f"account not found: {account_id}")
        return self._rebuild_snapshot(account_id, clock).total_value.quantize(
            Decimal("0.01")
        )

    def resolve_account_nav(
        self,
        *,
        account_id: str | None,
        account_nav_cny: float | None,
        as_of_date: date,
    ) -> float:
        """Resolve real account NAV (CNY); forbid overrides in account mode."""
        if account_id:
            ledger_nav = self._resolve_ledger_nav(account_id, as_of_date)
            if account_nav_cny is not None:
                client_nav = Decimal(str(account_nav_cny)).quantize(Decimal("0.01"))
                if client_nav != ledger_nav:
                    raise AppQueryError(
                        "client account_nav_cny conflicts with server ledger equity",
                        code="ACCOUNT_BASE_OVERRIDE_FORBIDDEN",
                    )
            if ledger_nav <= Decimal("0.00"):
                raise AppQueryError(
                    "account equity must be positive for lot diagnostics",
                    code="ACCOUNT_UNFUNDED",
                )
            return float(ledger_nav)

        if account_nav_cny is not None:
            if account_nav_cny <= 0.0:
                raise AppQueryError(
                    "account_nav_cny must be positive",
                    code="LOT_DIAGNOSTICS_INVALID",
                )
            return float(account_nav_cny)
        return _DEFAULT_PROMOTION_NAV_CNY

    def _rebuild_snapshot(
        self, account_id: str, clock: QueryClock
    ) -> PortfolioSnapshot:
        if self._account_journal is None:
            raise AppNotFoundError(f"account journal unavailable: {account_id}")
        acct = self._account_journal.get_account(account_id)
        if acct is None:
            raise AppNotFoundError(f"account not found: {account_id}")
        cutoff = clock.as_of_date.isoformat()
        events = tuple(
            ev
            for ev in self._account_journal.list_events(account_id)
            if ev.trade_date <= cutoff
        )
        iids = sorted(
            {int(ev.instrument_id) for ev in events if ev.instrument_id is not None}
        )
        prices = self._load_latest_raw_closes(iids, clock)
        return self._rebuilder.rebuild(
            account=acct,
            events=events,
            as_of=cutoff,
            valuation_prices=prices,
        )

    def _load_latest_raw_closes(
        self,
        instrument_ids: Sequence[int],
        clock: QueryClock,
    ) -> dict[InstrumentId, Decimal]:
        if not instrument_ids:
            return {}
        as_of_date = clock.as_of_date
        unique_ids = list(dict.fromkeys(instrument_ids))
        start_d = as_of_date - timedelta(days=20)
        series = load_raw_close_series(
            self._lake_query,
            instrument_ids=unique_ids,
            start_date=start_d,
            clock=clock,
        )
        out: dict[InstrumentId, Decimal] = {}
        for iid, pts in series.items():
            px = latest_series_value_on_or_before(pts, as_of_date)
            if px is not None and px > Decimal("0"):
                out[InstrumentId(iid)] = px

        # Also resolve convertible bond raw closes from cb_bar_daily
        missing_cb_ids = [
            iid
            for iid in unique_ids
            if InstrumentId(iid) not in out
            and (
                (meta := self._reference_store.get_instrument(iid)) is not None
                and meta.asset_class == "cb"
            )
        ]
        if missing_cb_ids:
            try:
                cb_df = self._lake_query.query(
                    "cb_bar_daily",
                    clock=clock,
                    start_date=start_d,
                    end_date=as_of_date,
                    instrument_ids=missing_cb_ids,
                )
            except FileNotFoundError:
                cb_df = None
            if cb_df is not None and not cb_df.is_empty():
                latest_cb = (
                    cb_df.filter(pl.col("close").is_not_null() & (pl.col("close") > 0))
                    .sort("trade_date")
                    .group_by("instrument_id")
                    .agg(pl.col("close").last().alias("close"))
                )
                for row in latest_cb.iter_rows(named=True):
                    out[InstrumentId(int(row["instrument_id"]))] = Decimal(
                        str(row["close"])
                    )
        return out

    def diagnose_basket(
        self,
        *,
        as_of_date: date,
        items: Sequence[LotBasketItemInput],
        account_id: str | None = None,
        account_nav_cny: float | None = None,
        max_single_weight: float = 0.25,
    ) -> LotDiscretizationDiagnosticResult:
        """Diagnose lot-size discretization for an explicit target basket."""
        nav = self.resolve_account_nav(
            account_id=account_id,
            account_nav_cny=account_nav_cny,
            as_of_date=as_of_date,
        )
        missing_price_ids = [
            it.instrument_id for it in items if it.price is None or it.price <= 0.0
        ]
        lake_prices = self._load_latest_raw_closes(
            missing_price_ids, QueryClock.post_close(as_of_date)
        )

        targets: list[LotDiscretizationTarget] = []
        for it in items:
            meta = self._reference_store.get_instrument(it.instrument_id)
            fallback_px = float(
                lake_prices.get(InstrumentId(it.instrument_id), Decimal("0"))
            )
            px = (
                float(it.price)
                if it.price is not None and it.price > 0.0
                else fallback_px
            )
            targets.append(
                LotDiscretizationTarget(
                    instrument_id=it.instrument_id,
                    ticker=meta.vendor_code
                    if meta is not None
                    else str(it.instrument_id),
                    name=meta.name if meta is not None else f"#{it.instrument_id}",
                    asset_class=meta.asset_class if meta is not None else "stock",
                    exchange=meta.exchange if meta is not None else "SSE",
                    board=meta.board if meta is not None else "main",
                    target_weight=it.target_weight,
                    price=px,
                )
            )
        return compute_lot_size_discretization_diagnostics(
            account_nav_cny=nav,
            targets=targets,
            max_single_weight=max_single_weight,
        )

    def diagnose_strategy_promotion(
        self,
        *,
        strategy_id: str,
        as_of_date: date,
        account_id: str | None = None,
        account_nav_cny: float | None = None,
    ) -> StrategyPromotionPrecheckView:
        """Evaluate Draft -> Active promotion feasibility under real account NAV."""
        if self._strategy_store is None:
            raise AppQueryError(
                "Strategy store unavailable for promotion precheck",
                code="LOT_DIAGNOSTICS_UNAVAILABLE",
            )
        spec = self._strategy_store.get(strategy_id)
        if spec is None:
            raise AppNotFoundError(f"strategy not found: {strategy_id}")

        max_single_weight = float(
            getattr(spec.allocation, "max_single_weight", 0.25) or 0.25
        )
        top_n = max(1, int(getattr(spec.alpha, "top_k", 10) or 10))
        basket_items: list[LotBasketItemInput] = []
        basket_source = "signal_package"

        if self._signal_store is not None:
            pkg = self._signal_store.latest_for_strategy(
                strategy_id, on_or_before=as_of_date
            )
            if pkg is not None and pkg.items:
                basket_items = [
                    LotBasketItemInput(
                        instrument_id=int(item.instrument_id),
                        target_weight=float(item.target_weight),
                        price=float(item.reference_price)
                        if item.reference_price and item.reference_price > 0.0
                        else None,
                    )
                    for item in pkg.items
                    if float(item.target_weight) > 0.0
                ]

        if not basket_items:
            basket_source = "reference_sample"
            universe_asset = (
                "etf"
                if getattr(spec.universe, "asset_class", "stock") == "etf"
                else "cb"
                if getattr(spec.universe, "asset_class", "stock") == "cb"
                else "stock"
            )
            explicit_ids = getattr(spec.universe, "instrument_ids", None)
            explicit_id_set = {int(i) for i in explicit_ids} if explicit_ids else None
            raw_boards = getattr(spec.universe, "allowed_boards", None)
            allowed_board_set = (
                {str(b).strip().lower() for b in raw_boards if str(b).strip()}
                if raw_boards
                else None
            )
            candidates = [
                row
                for row in self._reference_store.list_instruments()
                if row.asset_class == universe_asset
                and (row.list_date is None or row.list_date <= as_of_date)
                and (row.delist_date is None or row.delist_date > as_of_date)
                and (explicit_id_set is None or row.instrument_id in explicit_id_set)
                and (
                    allowed_board_set is None
                    or (row.board or "").strip().lower() in allowed_board_set
                )
            ]
            # Deterministic sample: pick up to top_n instruments with valid raw closes
            sample_ids = [row.instrument_id for row in candidates[: max(top_n * 3, 40)]]
            sample_prices = self._load_latest_raw_closes(
                sample_ids, QueryClock.post_close(as_of_date)
            )
            priced = [
                (iid, float(sample_prices[InstrumentId(iid)]))
                for iid in sample_ids
                if InstrumentId(iid) in sample_prices
            ][:top_n]
            if priced:
                eq_w = 1.0 / len(priced)
                basket_items = [
                    LotBasketItemInput(
                        instrument_id=iid,
                        target_weight=eq_w,
                        price=px,
                    )
                    for iid, px in priced
                ]

        diagnostics = self.diagnose_basket(
            as_of_date=as_of_date,
            items=basket_items,
            account_id=account_id,
            account_nav_cny=account_nav_cny,
            max_single_weight=max_single_weight,
        )
        return StrategyPromotionPrecheckView(
            strategy_id=spec.strategy_id,
            strategy_name=spec.name,
            strategy_state=spec.state,
            account_id=account_id,
            as_of_date=as_of_date,
            basket_source=basket_source,
            diagnostics=diagnostics,
        )
