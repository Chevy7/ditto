"""Read-only Live/Paper vs Backtest daily drift reconciliation service (Stage N4C)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final, Literal, Protocol

from ditto_analysis.review_cockpit.alpha_waterfall import (
    DataRevisionLogInput,
    DriftBlockedOrder,
    DriftDailyNavInput,
    DriftTradeFill,
    LiveBacktestDriftInput,
    LiveBacktestDriftReport,
    compute_live_backtest_drift,
)
from ditto_data.catalog.lake_catalog_store import HistoricalDriftRow, LakeCatalogStore
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market_lookup import (
    latest_series_value_on_or_before,
    load_raw_close_series,
)
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
    AccountKind,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    resolve_effective_events,
)
from ditto_strategy.specs.store import (
    EodSignalStorePort,
    StrategySpecStorePort,
)

from ditto_application.contracts.drift_backtest import IsolatedTrack2Snapshot
from ditto_application.exceptions import AppQueryError, AppValidationError
from ditto_application.queries._lake_helpers import shift_date_clamped
from ditto_application.queries.backtest import BacktestQueryFacade

__all__ = [
    "DriftBacktestBackends",
    "IsolatedTrack2RunnerFn",
    "LiveBacktestDriftQueryService",
    "LiveBacktestDriftView",
]

_EPS: Final[float] = 1e-6
_HALT_LIMIT_KEYWORDS: Final[tuple[str, ...]] = (
    "suspend",
    "halt",
    "limit",
    "one_word",
    "停牌",
    "涨停",
    "跌停",
    "一字板",
)
_DRIFT_DATASETS: Final[frozenset[str]] = frozenset(
    {
        "eq_bar_daily",
        "etf_bar_daily",
        "eq_valuation_daily",
        "idx_bar_daily",
    }
)


class _SpecLike(Protocol):
    @property
    def strategy_id(self) -> str: ...
    @property
    def version(self) -> int: ...
    @property
    def spec_hash(self) -> str: ...


class IsolatedTrack2RunnerFn(Protocol):
    """Callable protocol for isolated same-window Track 2 drift verification."""

    def __call__(
        self,
        strategy_id: str,
        start_date: date,
        end_date: date,
        initial_cash: float,
        *,
        version: int | None = None,
        spec_hash: str | None = None,
    ) -> IsolatedTrack2Snapshot:
        """Execute isolated Track 2 verification for a strategy/version window."""
        ...


@dataclass(frozen=True, slots=True)
class LiveBacktestDriftView:
    """Complete Live/Paper vs Backtest daily drift reconciliation response payload."""

    paper_account_id: str
    strategy_id: str
    strategy_version: int
    spec_hash: str
    start_date: date
    end_date: date
    backtest_source: Literal["isolated_track2", "persisted_run"]
    backtest_run_id: str
    initial_nav: float
    report: LiveBacktestDriftReport


def _is_halt_limit_reason(reason: str) -> bool:
    lowered = reason.lower()
    return any(kw in lowered for kw in _HALT_LIMIT_KEYWORDS)


def _overlaps_window(
    row: HistoricalDriftRow,
    start_date: date,
    end_date: date,
) -> bool:
    if row.dataset_key not in _DRIFT_DATASETS:
        return False
    if (row.rows_added + row.rows_removed + row.rows_modified) <= 0:
        return False
    if row.business_date_min is not None and row.business_date_min > end_date:
        return False
    return not (
        row.business_date_max is not None and row.business_date_max < start_date
    )


@dataclass(frozen=True, slots=True)
class DriftBacktestBackends:
    """Optional backtest reference runners for Live/Paper drift reconciliation."""

    isolated_track2_runner: IsolatedTrack2RunnerFn | None = None
    backtest_query: BacktestQueryFacade | None = None
    signal_store: EodSignalStorePort | None = None


class LiveBacktestDriftQueryService:
    """Reconcile a Paper account against an isolated same-window Track 2 backtest."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        paper_store: PaperSessionStorePort,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
        strategy_store: StrategySpecStorePort,
        backends: DriftBacktestBackends | None = None,
    ) -> None:
        self._journal = journal
        self._paper_store = paper_store
        self._lake_query = lake_query
        self._reference_store = lake_query.reference_store
        self._catalog_store = catalog_store
        self._strategy_store = strategy_store
        resolved_backends = backends or DriftBacktestBackends()
        self._isolated_track2_runner = resolved_backends.isolated_track2_runner
        self._backtest_query = resolved_backends.backtest_query
        self._signal_store = resolved_backends.signal_store
        self._rebuilder = AccountLedgerRebuilder()

    def _resolve_historical_spec(
        self,
        *,
        strategy_id: str,
        win_start: date,
        win_end: date,
    ) -> _SpecLike | None:
        # 1. Exact historical version / spec_hash from Wave 2 signal packages in window.
        if self._signal_store is not None:
            pkgs = self._signal_store.list_for_strategy_range(
                strategy_id,
                start_date=win_start,
                end_date=win_end,
            )
            chosen_pkg = (
                pkgs[-1]
                if pkgs
                else self._signal_store.latest_for_strategy(
                    strategy_id, on_or_before=win_end
                )
            )
            if chosen_pkg is not None:
                by_hash = self._strategy_store.get_by_spec_hash(
                    strategy_id, chosen_pkg.spec_hash
                )
                if by_hash is not None:
                    return by_hash
                by_ver = self._strategy_store.get_version(
                    strategy_id, chosen_pkg.strategy_version
                )
                if by_ver is not None:
                    return by_ver

        # 2. Active version (NEVER an unactivated Draft v2!).
        active = self._strategy_store.get_active(strategy_id)
        if active is not None:
            return active

        # 3. Latest non-draft version active on or before win_end, else any non-draft.
        non_drafts = [
            s
            for s in self._strategy_store.list_versions(strategy_id)
            if s.state != "draft"
        ]
        if non_drafts:
            in_window = [s for s in non_drafts if s.updated_at.date() <= win_end]
            return in_window[0] if in_window else non_drafts[0]

        # 4. Last-resort fallback only when zero active/archived versions exist.
        return self._strategy_store.get(strategy_id)

    def get_drift(
        self,
        *,
        paper_account_id: str,
        strategy_id: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        backtest_run_id: str | None = None,
    ) -> LiveBacktestDriftView:
        """Align Paper daily NAV vs same-window Track 2 backtest and decompose drift."""
        try:
            return self._get_drift_impl(
                paper_account_id=paper_account_id,
                strategy_id=strategy_id,
                start_date=start_date,
                end_date=end_date,
                backtest_run_id=backtest_run_id,
            )
        except ValueError as exc:
            raise AppValidationError(
                str(exc),
                error_code="LIVE_BACKTEST_DRIFT_INVALID",
            ) from exc

    def _get_drift_impl(
        self,
        *,
        paper_account_id: str,
        strategy_id: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        backtest_run_id: str | None = None,
    ) -> LiveBacktestDriftView:
        account = self._require_paper_account(paper_account_id)
        all_events = tuple(self._journal.list_events(paper_account_id))
        sessions = self._paper_store.list_sessions(paper_account_id)

        resolved_strategy_id = self._resolve_strategy_id(
            paper_account_id=paper_account_id,
            explicit_strategy_id=strategy_id,
            sessions=sessions,
        )
        win_start, win_end = self._resolve_window(
            start_date=start_date,
            end_date=end_date,
            events=all_events,
            sessions=sessions,
        )
        spec = self._resolve_historical_spec(
            strategy_id=resolved_strategy_id,
            win_start=win_start,
            win_end=win_end,
        )
        if spec is None:
            raise AppQueryError(
                f"strategy v3 not found: {resolved_strategy_id}",
                code="STRATEGY_NOT_FOUND",
            )
        visible_events = tuple(
            ev for ev in all_events if ev.trade_date <= win_end.isoformat()
        )
        effective_events = resolve_effective_events(visible_events)
        inst_meta = {
            r.instrument_id: r for r in self._reference_store.list_instruments()
        }

        # Build Paper daily NAV curve and initial capital basis
        trading_days = self._resolve_trading_days(win_start, win_end, effective_events)
        if not trading_days:
            raise AppQueryError(
                "no trading days available in the reconciliation window",
                code="DRIFT_WINDOW_EMPTY",
            )

        paper_initial_nav, paper_nav_by_day, paper_ret_by_day, paper_fills = (
            self._build_paper_series(
                account=account,
                visible_events=visible_events,
                effective_events=effective_events,
                trading_days=trading_days,
                win_start=win_start,
                win_end=win_end,
                inst_meta=inst_meta,
            )
        )
        paper_blocked = self._collect_paper_blocked_orders(
            sessions=sessions,
            win_start=win_start,
            win_end=win_end,
            inst_meta=inst_meta,
        )

        # Build Backtest reference: persisted run_id OR isolated Track 2 rerun
        if backtest_run_id is not None and backtest_run_id.strip():
            bt_source: Literal["isolated_track2", "persisted_run"] = "persisted_run"
            bt_run_id = backtest_run_id.strip()
            bt_nav_by_day, bt_fills, bt_blocked = self._load_persisted_backtest(
                run_id=bt_run_id,
                win_start=win_start,
                win_end=win_end,
                inst_meta=inst_meta,
            )
        else:
            if self._isolated_track2_runner is None:
                raise AppQueryError(
                    "isolated Track 2 backtest runner is not configured",
                    code="DRIFT_TRACK2_UNAVAILABLE",
                )
            bt_source = "isolated_track2"
            bt_snap = self._isolated_track2_runner(
                resolved_strategy_id,
                win_start,
                win_end,
                paper_initial_nav,
                version=spec.version,
                spec_hash=spec.spec_hash,
            )
            bt_run_id = bt_snap.run_id
            bt_nav_by_day, bt_fills, bt_blocked = self._extract_track2_snapshot(
                snapshot=bt_snap,
                win_start=win_start,
                win_end=win_end,
            )

        # Align daily NAVs on the intersection of trading dates
        aligned_days = sorted(set(paper_nav_by_day) & set(bt_nav_by_day))
        if not aligned_days:
            # Fallback: align on Paper days carrying forward initial_nav
            aligned_days = sorted(paper_nav_by_day)
            bt_nav_by_day = dict.fromkeys(aligned_days, paper_initial_nav)

        aligned_navs: list[DriftDailyNavInput] = []
        prev_bt_nav = paper_initial_nav
        for td in aligned_days:
            p_nav = paper_nav_by_day[td]
            b_nav = bt_nav_by_day[td]
            p_ret = paper_ret_by_day.get(td, 0.0)
            b_ret = (b_nav - prev_bt_nav) / prev_bt_nav if prev_bt_nav > _EPS else 0.0
            aligned_navs.append(
                DriftDailyNavInput(
                    trade_date=td,
                    paper_nav=round(p_nav, 2),
                    backtest_nav=round(b_nav, 2),
                    paper_daily_return=p_ret,
                    backtest_daily_return=b_ret,
                )
            )
            prev_bt_nav = max(b_nav, _EPS)

        # Collect instrument close prices & halt/limit flags across all touched symbols
        touched_iids = sorted(
            {f.instrument_id for f in paper_fills}
            | {f.instrument_id for f in bt_fills}
            | {b.instrument_id for b in paper_blocked}
            | {b.instrument_id for b in bt_blocked}
        )
        close_prices, halt_limit_days = self._load_market_prices_and_halts(
            instrument_ids=touched_iids,
            start_date=win_start,
            end_date=win_end,
            inst_meta=inst_meta,
        )

        revision_events = self._load_relevant_revision_events(
            touched_iids=touched_iids,
            inst_meta=inst_meta,
            win_start=win_start,
            win_end=win_end,
        )

        report = compute_live_backtest_drift(
            LiveBacktestDriftInput(
                daily_navs=aligned_navs,
                paper_fills=paper_fills,
                backtest_fills=bt_fills,
                blocked_orders=(*paper_blocked, *bt_blocked),
                halt_or_limit_days=halt_limit_days,
                close_prices=close_prices,
                revision_events=revision_events,
                initial_nav=paper_initial_nav,
            )
        )
        spec_like: _SpecLike = spec
        return LiveBacktestDriftView(
            paper_account_id=paper_account_id,
            strategy_id=spec_like.strategy_id,
            strategy_version=spec_like.version,
            spec_hash=spec_like.spec_hash,
            start_date=win_start,
            end_date=win_end,
            backtest_source=bt_source,
            backtest_run_id=bt_run_id,
            initial_nav=round(paper_initial_nav, 2),
            report=report,
        )

    def _load_relevant_revision_events(
        self,
        *,
        touched_iids: list[int],
        inst_meta: Mapping[int, InstrumentMasterRow],
        win_start: date,
        win_end: date,
    ) -> tuple[DataRevisionLogInput, ...]:
        relevant_datasets = frozenset(
            {
                "eq_bar_daily",
                "eq_valuation_daily",
                "fin_statement_vintages",
                "fin_metric_vintages",
                "etf_bar_daily",
                "etf_dividend_events",
                "idx_bar_daily",
            }
        )
        touched_tokens: set[str] = set()
        for iid in touched_iids:
            touched_tokens.add(str(iid))
            meta = inst_meta.get(iid)
            if meta is not None and meta.vendor_code:
                touched_tokens.add(meta.vendor_code.upper())
        raw_drifts = self._catalog_store.list_drift_logs(limit=5000)

        def _matches_touched(sample_keys: tuple[str, ...]) -> bool:
            if not sample_keys or not touched_tokens:
                return True
            return any(
                tok in sk.upper() for sk in sample_keys for tok in touched_tokens
            )

        return tuple(
            DataRevisionLogInput(
                drift_id=row.drift_id,
                dataset_key=row.dataset_key,
                partition_key=row.partition_key,
                business_date_min=row.business_date_min,
                business_date_max=row.business_date_max,
                rows_added=row.rows_added,
                rows_removed=row.rows_removed,
                rows_modified=row.rows_modified,
                sample_keys=row.sample_keys,
                recorded_at=row.recorded_at,
            )
            for row in raw_drifts
            if row.dataset_key in relevant_datasets
            and _overlaps_window(row, win_start, win_end)
            and _matches_touched(row.sample_keys)
        )

    def _require_paper_account(self, paper_account_id: str) -> AccountDefinition:
        acct = self._journal.get_account(paper_account_id)
        if acct is None:
            raise AppQueryError(
                f"paper account not found: {paper_account_id}",
                code="ACCOUNT_NOT_FOUND",
            )
        if acct.kind is not AccountKind.PAPER:
            raise AppQueryError(
                f"account '{paper_account_id}' is not a PAPER account",
                code="ACCOUNT_KIND_MISMATCH",
            )
        return acct

    def _resolve_strategy_id(
        self,
        *,
        paper_account_id: str,
        explicit_strategy_id: str | None,
        sessions: Sequence[object],
    ) -> str:
        if explicit_strategy_id is not None and explicit_strategy_id.strip():
            return explicit_strategy_id.strip()
        binding = self._paper_store.get_auto_follow_binding(paper_account_id)
        if binding is not None and binding.strategy_id.strip():
            return binding.strategy_id
        if sessions:
            latest = sessions[-1]
            sid = getattr(latest, "strategy_id", None)
            if isinstance(sid, str) and sid.strip():
                return sid
        raise AppQueryError(
            f"cannot resolve strategy_id for paper account '{paper_account_id}'; "
            "bind a strategy or pass strategy_id explicitly",
            code="DRIFT_STRATEGY_UNRESOLVED",
        )

    def _resolve_window(
        self,
        *,
        start_date: date | None,
        end_date: date | None,
        events: tuple[AccountEvent, ...],
        sessions: Sequence[object],
    ) -> tuple[date, date]:
        ev_dates = [date.fromisoformat(e.trade_date) for e in events]
        sess_dates = [
            date.fromisoformat(str(getattr(s, "trade_date", "")))
            for s in sessions
            if getattr(s, "trade_date", None)
        ]
        all_dates = ev_dates + sess_dates
        resolved_start = start_date
        if resolved_start is None:
            if not all_dates:
                raise AppQueryError(
                    "paper account has no events or sessions to infer start_date",
                    code="DRIFT_WINDOW_EMPTY",
                )
            resolved_start = min(all_dates)

        resolved_end = end_date
        if resolved_end is None:
            wm = self._catalog_store.get_watermark("eq_bar_daily")
            wm_date = wm.latest_business_date if wm is not None else None
            candidates = list(all_dates)
            if wm_date is not None:
                candidates.append(wm_date)
            if not candidates:
                raise AppQueryError(
                    "cannot infer end_date without lake watermark or paper events",
                    code="DRIFT_WINDOW_EMPTY",
                )
            resolved_end = max(candidates)

        if resolved_end < resolved_start:
            raise AppQueryError(
                "end_date cannot precede start_date",
                code="REVIEW_DATE_RANGE_INVALID",
            )
        return resolved_start, resolved_end

    def _resolve_trading_days(
        self,
        win_start: date,
        win_end: date,
        effective_events: tuple[AccountEvent, ...],
    ) -> list[date]:
        cal_days = self._reference_store.list_trading_days(win_start, win_end)
        if cal_days:
            return list(cal_days)
        ev_days = sorted(
            {
                date.fromisoformat(ev.trade_date)
                for ev in effective_events
                if win_start <= date.fromisoformat(ev.trade_date) <= win_end
            }
        )
        return ev_days

    @staticmethod
    def _extract_paper_flows_and_fills(
        *,
        effective_events: tuple[AccountEvent, ...],
        win_start: date,
        win_end: date,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> tuple[dict[date, float], list[DriftTradeFill]]:
        ext_flow_by_day: dict[date, float] = {}
        paper_fills: list[DriftTradeFill] = []
        for ev in effective_events:
            d = date.fromisoformat(ev.trade_date)
            if not (win_start <= d <= win_end):
                continue
            eff_type = ev.replacement_event_type or ev.event_type
            if eff_type in {
                AccountEventType.OPENING_CASH,
                AccountEventType.DEPOSIT,
                AccountEventType.WITHDRAWAL,
            }:
                ext_flow_by_day[d] = ext_flow_by_day.get(d, 0.0) + float(ev.net_cash)
            elif (
                eff_type in {AccountEventType.BUY, AccountEventType.SELL}
                and ev.instrument_id is not None
            ):
                iid = int(ev.instrument_id)
                meta = inst_meta.get(iid)
                ticker_code = (
                    meta.vendor_code
                    if meta is not None and meta.vendor_code
                    else (ev.ticker or f"{iid:06d}")
                )
                paper_fills.append(
                    DriftTradeFill(
                        trade_date=d,
                        instrument_id=iid,
                        ticker=ticker_code,
                        side="buy" if eff_type is AccountEventType.BUY else "sell",
                        quantity=float(ev.quantity),
                        price=float(ev.price),
                        fees=float(ev.fees),
                        tax=float(ev.tax),
                    )
                )
        return ext_flow_by_day, paper_fills

    def _build_paper_series(
        self,
        *,
        account: AccountDefinition,
        visible_events: tuple[AccountEvent, ...],
        effective_events: tuple[AccountEvent, ...],
        trading_days: list[date],
        win_start: date,
        win_end: date,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> tuple[
        float,
        dict[date, float],
        dict[date, float],
        list[DriftTradeFill],
    ]:
        held_iids = sorted(
            {
                int(e.instrument_id)
                for e in effective_events
                if e.instrument_id is not None
            }
        )
        raw_closes = (
            load_raw_close_series(
                self._lake_query,
                instrument_ids=held_iids,
                start_date=shift_date_clamped(win_start, -15),
                clock=QueryClock.post_close(win_end),
            )
            if held_iids
            else {}
        )

        def _prices_on(d: date) -> dict[InstrumentId, Decimal]:
            out: dict[InstrumentId, Decimal] = {}
            for iid in held_iids:
                px = latest_series_value_on_or_before(raw_closes.get(iid, ()), d)
                if px is not None:
                    out[InstrumentId(iid)] = px
            return out

        prior_day = win_start - timedelta(days=1)
        prior_snap = self._rebuilder.rebuild(
            account=account,
            events=visible_events,
            as_of=prior_day.isoformat(),
            valuation_prices=_prices_on(prior_day),
        )
        opening_nav = float(prior_snap.total_value)
        ext_flow_by_day, paper_fills = self._extract_paper_flows_and_fills(
            effective_events=effective_events,
            win_start=win_start,
            win_end=win_end,
            inst_meta=inst_meta,
        )

        if opening_nav <= _EPS:
            first_funding = next(
                (
                    ext_flow_by_day[d]
                    for d in trading_days
                    if ext_flow_by_day.get(d, 0.0) > _EPS
                ),
                1_000_000.0,
            )
            initial_nav = first_funding
        else:
            initial_nav = opening_nav

        nav_by_day: dict[date, float] = {}
        ret_by_day: dict[date, float] = {}
        prev_nav = opening_nav
        for d in trading_days:
            snap = self._rebuilder.rebuild(
                account=account,
                events=visible_events,
                as_of=d.isoformat(),
                valuation_prices=_prices_on(d),
            )
            nav = float(snap.total_value)
            flow = ext_flow_by_day.get(d, 0.0)
            denom = prev_nav + flow if prev_nav <= _EPS or flow > 0.0 else prev_nav
            ret = (nav - prev_nav - flow) / denom if denom > _EPS else 0.0
            nav_by_day[d] = nav
            ret_by_day[d] = ret
            prev_nav = nav

        return initial_nav, nav_by_day, ret_by_day, paper_fills

    def _collect_paper_blocked_orders(
        self,
        *,
        sessions: Sequence[object],
        win_start: date,
        win_end: date,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> list[DriftBlockedOrder]:
        blocked: list[DriftBlockedOrder] = []
        for sess in sessions:
            sess_id = getattr(sess, "session_id", None)
            if not isinstance(sess_id, str):
                continue
            for rec in self._paper_store.list_executions(sess_id):
                res = rec.result
                if res.fill is not None:
                    continue
                order = getattr(res, "order", None)
                td_raw = getattr(res, "trade_date", None) or getattr(
                    sess, "trade_date", None
                )
                if not isinstance(td_raw, str):
                    continue
                td = date.fromisoformat(td_raw[:10])
                if not (win_start <= td <= win_end):
                    continue
                iid_raw = (
                    getattr(order, "instrument_id", None) if order is not None else None
                )
                if iid_raw is None:
                    continue
                iid = int(iid_raw)
                side_raw = str(
                    getattr(getattr(order, "direction", None), "value", "buy")
                ).lower()
                side: Literal["buy", "sell"] = "sell" if side_raw == "sell" else "buy"
                qty = float(getattr(order, "quantity", 0.0) or 0.0)
                reason = str(
                    getattr(res, "rejection_reason", None)
                    or getattr(res, "status", "blocked")
                )
                meta = inst_meta.get(iid)
                ticker_code = (
                    meta.vendor_code
                    if meta is not None and meta.vendor_code
                    else f"{iid:06d}"
                )
                blocked.append(
                    DriftBlockedOrder(
                        trade_date=td,
                        instrument_id=iid,
                        ticker=ticker_code,
                        side=side,
                        target_quantity=qty,
                        reason=reason,
                        is_halt_or_limit=_is_halt_limit_reason(reason),
                    )
                )
        return blocked

    @staticmethod
    def _extract_track2_snapshot(
        *,
        snapshot: IsolatedTrack2Snapshot,
        win_start: date,
        win_end: date,
    ) -> tuple[
        dict[date, float],
        list[DriftTradeFill],
        list[DriftBlockedOrder],
    ]:
        nav_by_day: dict[date, float] = {}
        for td_s, nav_v in snapshot.nav_series:
            td = date.fromisoformat(td_s[:10])
            if win_start <= td <= win_end and math.isfinite(float(nav_v)):
                nav_by_day[td] = float(nav_v)
        bt_fills = [f for f in snapshot.fills if win_start <= f.trade_date <= win_end]
        bt_blocked = [
            b for b in snapshot.blocked_orders if win_start <= b.trade_date <= win_end
        ]
        return nav_by_day, bt_fills, bt_blocked

    @staticmethod
    def _parse_persisted_nav_rows(
        nav_rows: Sequence[Mapping[str, object]],
        win_start: date,
        win_end: date,
    ) -> dict[date, float]:
        nav_by_day: dict[date, float] = {}
        for row in nav_rows:
            td_raw = row.get("trade_date")
            nav_raw = row.get("nav")
            if not isinstance(td_raw, str) or isinstance(nav_raw, bool):
                continue
            if not isinstance(nav_raw, int | float) or not math.isfinite(
                float(nav_raw)
            ):
                continue
            td = date.fromisoformat(td_raw[:10])
            if win_start <= td <= win_end:
                nav_by_day[td] = float(nav_raw)
        return nav_by_day

    def _load_persisted_backtest(
        self,
        *,
        run_id: str,
        win_start: date,
        win_end: date,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> tuple[
        dict[date, float],
        list[DriftTradeFill],
        list[DriftBlockedOrder],
    ]:
        if self._backtest_query is None:
            raise AppQueryError(
                "backtest query facade is not configured",
                code="DRIFT_BACKTEST_UNAVAILABLE",
            )
        nav_rows = self._backtest_query.get_nav_series(run_id)
        if not nav_rows:
            raise AppQueryError(
                f"backtest NAV series not found for run_id: {run_id}",
                code="BACKTEST_RUN_NOT_FOUND",
            )
        nav_by_day = self._parse_persisted_nav_rows(nav_rows, win_start, win_end)
        bt_fills: list[DriftTradeFill] = []
        trades = self._backtest_query.get_trades(
            run_id=run_id,
            start_date=win_start.isoformat(),
            end_date=win_end.isoformat(),
            limit=5000,
        )
        for tr in trades:
            iid = int(tr.instrument_id)
            meta = inst_meta.get(iid)
            ts_code = (
                meta.vendor_code if meta is not None else (tr.symbol or f"{iid:06d}")
            )
            fee_val = float(tr.total_fee or 0.0)
            for dt_s, px, side, fee in (
                (tr.entry_date, float(tr.entry_price), "buy", fee_val),
                (tr.exit_date, float(tr.exit_price), "sell", 0.0),
            ):
                if not dt_s or px <= 0.0:
                    continue
                fill_d = date.fromisoformat(dt_s[:10])
                if win_start <= fill_d <= win_end:
                    bt_fills.append(
                        DriftTradeFill(
                            trade_date=fill_d,
                            instrument_id=iid,
                            ticker=ts_code,
                            side="buy" if side == "buy" else "sell",
                            quantity=float(tr.quantity),
                            price=px,
                            fees=fee,
                        )
                    )
        return nav_by_day, bt_fills, []

    @staticmethod
    def _is_bar_halt_or_limit(
        row: Mapping[str, object],
        cols: set[str],
        close_v: float,
        limit_pct: float,
    ) -> bool:
        vol_raw = row.get("volume") if "volume" in cols else None
        vol_v = float(vol_raw) if isinstance(vol_raw, int | float) else 1.0
        is_susp = (
            bool(row.get("is_suspended", False)) if "is_suspended" in cols else False
        )
        if is_susp or vol_v <= _EPS:
            return True
        pre_raw = row.get("pre_close") if "pre_close" in cols else None
        pre_c = float(pre_raw) if isinstance(pre_raw, int | float) else 0.0
        if pre_c > _EPS and close_v > _EPS:
            return abs((close_v - pre_c) / pre_c) >= limit_pct - 0.0025
        return False

    def _load_market_prices_and_halts(
        self,
        *,
        instrument_ids: Sequence[int],
        start_date: date,
        end_date: date,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> tuple[dict[tuple[date, int], float], frozenset[tuple[date, int]]]:
        if not instrument_ids:
            return {}, frozenset()
        clock = QueryClock.post_close(end_date)
        prices: dict[tuple[date, int], float] = {}
        halts: set[tuple[date, int]] = set()
        for dataset in ("eq_bar_daily", "etf_bar_daily"):
            df = self._lake_query.query(
                dataset,
                clock=clock,
                start_date=shift_date_clamped(start_date, -5),
                end_date=end_date,
                instrument_ids=list(instrument_ids),
            )
            if df.is_empty():
                continue
            cols = set(df.columns)
            for r in df.sort(["instrument_id", "trade_date"]).iter_rows(named=True):
                td_raw = r.get("trade_date")
                iid_raw = r.get("instrument_id")
                if not isinstance(td_raw, date) or iid_raw is None:
                    continue
                iid = int(iid_raw)
                close_v = float(r["close"]) if r.get("close") is not None else 0.0
                if close_v > _EPS:
                    prices[(td_raw, iid)] = close_v
                if not (start_date <= td_raw <= end_date):
                    continue
                meta = inst_meta.get(iid)
                limit_pct = float(getattr(meta, "price_limit_rate", None) or 0.10)
                if self._is_bar_halt_or_limit(r, cols, close_v, limit_pct):
                    halts.add((td_raw, iid))
        return prices, frozenset(halts)
