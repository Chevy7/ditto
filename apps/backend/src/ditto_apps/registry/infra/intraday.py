"""Composition root providers for eltdx, Tencent, caches, queries & live alerts."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date

from dishka import Provider, Scope, provide
from ditto_application.contracts.next_day_plan import NextDayPlanReader
from ditto_application.contracts.pre_open_watermarks import (
    Wave4WatermarkReaderPort,
)
from ditto_application.contracts.research_workspace import AppBlindReplayBar
from ditto_application.contracts.review_cockpit import (
    IntradayTcaLoaderPort,
    IntradayTcaReportLike,
)
from ditto_application.processes.alerts import (
    IntradayStopBreachCandidate,
    PreopenAuctionAnomaly,
    SchedulerAlertEvaluators,
    WatchlistBreakoutCandidate,
    evaluate_upcoming_corporate_events_3d,
    summarize_wave2_signals,
)
from ditto_application.processes.intraday_cache_maintenance import (
    PruneIntradayCacheHandler,
)
from ditto_application.processes.markets.market_workspace import (
    MarketWorkspaceService,
)
from ditto_application.processes.research.workspace import (
    BlindReplayIntradayBarLoader,
)
from ditto_application.queries.intraday import (
    IntradayMarketQueryService,
    IntradayOpsQueryService,
    IntradaySourceHealthSnapshot,
    IntradaySourceStatus,
    IntradayTcaQueryService,
    LakeAdjFactorReader,
    LivePulseQueryService,
    PreOpenCheckQueryService,
    WatchlistEntryTarget,
    evaluate_live_intraday_stop_breaches,
    evaluate_live_preopen_anomalies,
    evaluate_live_watchlist_breakouts,
)
from ditto_application.queries.live_market_overview import (
    LiveMarketOverviewQueryService,
)
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.ingestion.wave_scheduler import (
    CapitalChangeFetcherPort,
)
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    IntradayBarCacheStore,
    IntradayTickCacheStore,
)
from ditto_data.intraday_cache.protocols import (
    AdjFactorReaderPort,
    EphemeralLiveSourcePort,
    IntradayBarSourcePort,
    IntradayFallbackBarSourcePort,
    IntradayTickSourcePort,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.live import (
    EldtxExQuoteClient,
    LiveMarketOverviewConfig,
    LiveMarketOverviewService,
)
from ditto_data.sources.eltdx import EldtxClientPool, EldtxIntradayAdapter
from ditto_data.sources.tencent import TencentIfzqFallbackSource
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation.observability import logger
from ditto_portfolio.account_ledger import (
    AccountEventJournalPort,
    AccountLedgerError,
)
from ditto_strategy.specs.store import EodSignalStorePort

__all__ = ["IntradayCompositionProvider", "IntradayProvider"]


def _active_listed_symbols(reference_store: ReferenceReaderPort) -> frozenset[str]:
    rows = reference_store.list_instruments(is_active=True)
    return frozenset(
        row.ts_code.strip().upper()
        for row in rows
        if row.delist_date is None and row.ts_code.strip()
    )


def _protected_instrument_ids(
    account_journal: AccountEventJournalPort,
) -> frozenset[int]:
    protected: set[int] = set()
    try:
        accounts = account_journal.list_accounts()
    except (OSError, sqlite3.Error, AccountLedgerError, RuntimeError) as exc:
        logger.warning(
            "Unable to list accounts for intraday LRU protection",
            event="intraday_protected_scan_failed",
            error=str(exc),
        )
        return frozenset()
    for account in accounts:
        try:
            events = account_journal.list_events(account.account_id)
        except (OSError, sqlite3.Error, AccountLedgerError, RuntimeError) as exc:
            logger.warning(
                "Skipping protected-instrument scan for account",
                event="intraday_protected_scan_skip",
                account_id=account.account_id,
                error=str(exc),
            )
            continue
        for ev in events:
            if ev.instrument_id is not None:
                protected.add(int(ev.instrument_id))
    return frozenset(protected)


def _int_val(raw: object, default: int = 0) -> int:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else default


def _float_val(raw: object, default: float = 0.0) -> float:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return default


def _opt_float_val(raw: object) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return None


def _opt_str_val(raw: object) -> str | None:
    return raw if isinstance(raw, str) and raw else None


def _build_source_health_snapshots(
    pool: EldtxClientPool,
    fallback: TencentIfzqFallbackSource,
) -> tuple[IntradaySourceHealthSnapshot, IntradaySourceHealthSnapshot]:
    eltdx_raw = pool.health_snapshot()
    eltdx_enabled = bool(eltdx_raw.get("enabled", True))
    eltdx_circuit = bool(eltdx_raw.get("circuit_open", False))
    eltdx_fails = _int_val(eltdx_raw.get("consecutive_failures"))
    eltdx_clients = _int_val(eltdx_raw.get("connected_clients"))
    if not eltdx_enabled:
        eltdx_status: IntradaySourceStatus = "disabled"
    elif eltdx_circuit:
        eltdx_status = "circuit_open"
    elif eltdx_fails > 0:
        eltdx_status = "degraded"
    elif eltdx_clients > 0 or eltdx_raw.get("last_latency_ms") is not None:
        eltdx_status = "ready"
    else:
        eltdx_status = "standby"

    primary = IntradaySourceHealthSnapshot(
        provider="eltdx",
        enabled=eltdx_enabled,
        status=eltdx_status,
        circuit_open=eltdx_circuit,
        consecutive_failures=eltdx_fails,
        cooldown_remaining_seconds=_float_val(
            eltdx_raw.get("cooldown_remaining_seconds")
        ),
        connected_clients=eltdx_clients,
        last_latency_ms=_opt_float_val(eltdx_raw.get("last_latency_ms")),
        last_error=_opt_str_val(eltdx_raw.get("last_error")),
    )

    tx_raw = fallback.health_snapshot()
    tx_enabled = bool(tx_raw.get("enabled", True))
    tx_fails = _int_val(tx_raw.get("consecutive_failures"))
    if not tx_enabled:
        tx_status: IntradaySourceStatus = "disabled"
    elif tx_fails > 0:
        tx_status = "degraded"
    elif tx_raw.get("last_latency_ms") is not None:
        tx_status = "ready"
    else:
        tx_status = "standby"

    secondary = IntradaySourceHealthSnapshot(
        provider="tencent_ifzq",
        enabled=tx_enabled,
        status=tx_status,
        circuit_open=False,
        consecutive_failures=tx_fails,
        cooldown_remaining_seconds=0.0,
        connected_clients=0,
        last_latency_ms=_opt_float_val(tx_raw.get("last_latency_ms")),
        last_error=_opt_str_val(tx_raw.get("last_error")),
    )
    return primary, secondary


def _append_watchlist_item_targets(
    market_workspace: MarketWorkspaceService | None,
    reference_store: ReferenceReaderPort,
    seen_keys: set[tuple[int, str]],
    targets: list[WatchlistEntryTarget],
) -> None:
    if market_workspace is None:
        return
    try:
        wl_items = market_workspace.list_watchlist_items()
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        logger.warning(
            "Unable to load SQLite watchlist_items for intraday breakout alerts",
            event="intraday_watchlist_items_load_failed",
            error=str(exc),
        )
        return
    for item in wl_items:
        iid = int(item.instrument_id)
        planned_entry = getattr(item, "planned_entry", None)
        planned_stop = getattr(item, "planned_stop", None)
        has_entry = planned_entry is not None and planned_entry > 0
        has_stop = planned_stop is not None and planned_stop > 0
        if not has_entry and not has_stop:
            continue
        meta = reference_store.get_instrument(iid)
        ts_code = (
            meta.ts_code.upper()
            if meta is not None and meta.ts_code
            else (item.ts_code.upper() if item.ts_code else "")
        )
        if not ts_code:
            continue
        name = meta.name if meta is not None else (item.name or ts_code)
        if has_entry and (iid, "above") not in seen_keys:
            seen_keys.add((iid, "above"))
            targets.append(
                WatchlistEntryTarget(
                    instrument_id=iid,
                    ts_code=ts_code,
                    name=name,
                    entry_price=float(planned_entry),
                    direction="above",
                )
            )
        if has_stop and (iid, "below") not in seen_keys:
            seen_keys.add((iid, "below"))
            targets.append(
                WatchlistEntryTarget(
                    instrument_id=iid,
                    ts_code=ts_code,
                    name=name,
                    entry_price=float(planned_stop),
                    direction="below",
                )
            )


def _append_plan_watchlist_targets(
    plan_reader: NextDayPlanReader,
    reference_store: ReferenceReaderPort,
    seen_keys: set[tuple[int, str]],
    targets: list[WatchlistEntryTarget],
) -> None:
    try:
        plans = plan_reader.list_recent(limit=25)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        logger.warning(
            "Unable to load NextDayPlan watchlist targets for intraday breakout alerts",
            event="intraday_watchlist_plans_load_failed",
            error=str(exc),
        )
        return
    for plan in plans:
        if plan.planned_entry is None or plan.planned_entry <= 0:
            continue
        entry_px = float(plan.planned_entry)
        for note in plan.candidate_notes:
            iid = int(note.instrument_id)
            if (iid, "above") in seen_keys:
                continue
            meta = reference_store.get_instrument(iid)
            if meta is None:
                continue
            seen_keys.add((iid, "above"))
            targets.append(
                WatchlistEntryTarget(
                    instrument_id=iid,
                    ts_code=meta.ts_code.upper(),
                    name=meta.name,
                    entry_price=entry_px,
                    direction="above",
                )
            )


def _load_watchlist_targets(
    plan_reader: NextDayPlanReader,
    reference_store: ReferenceReaderPort,
    market_workspace: MarketWorkspaceService | None = None,
) -> tuple[WatchlistEntryTarget, ...]:
    targets: list[WatchlistEntryTarget] = []
    seen_keys: set[tuple[int, str]] = set()
    _append_watchlist_item_targets(
        market_workspace, reference_store, seen_keys, targets
    )
    _append_plan_watchlist_targets(plan_reader, reference_store, seen_keys, targets)
    return tuple(targets)


@dataclass(frozen=True, slots=True)
class LiveQuoteAlertEvaluators:
    """Quote-driven evaluators served by eltdx, else the Tencent fallback."""

    stop_breaches: Callable[[date], tuple[IntradayStopBreachCandidate, ...]]
    watchlist_breakouts: Callable[[date], tuple[WatchlistBreakoutCandidate, ...]]


class IntradayProvider(Provider):
    """Manage lazy eltdx/Tencent lifecycles and standalone Tier-2.5/Tier-3 stores."""

    scope = Scope.APP

    @provide
    def eltdx_client_pool(
        self,
        data_source_settings: DataSourceSettings,
    ) -> Iterator[EldtxClientPool]:
        """Provide lazy eltdx pool with guaranteed graceful shutdown."""
        pool = EldtxClientPool(settings=data_source_settings)
        try:
            yield pool
        finally:
            pool.close()

    @provide
    def eltdx_intraday_adapter(
        self,
        pool: EldtxClientPool,
    ) -> EldtxIntradayAdapter:
        """Provide unified eltdx adapter over the managed pool."""
        return EldtxIntradayAdapter(pool=pool)

    @provide
    def tencent_ifzq_fallback_source(
        self,
        data_source_settings: DataSourceSettings,
    ) -> Iterator[TencentIfzqFallbackSource]:
        """Provide emergency Tencent ifzq 15m/60m fallback HTTP client."""
        source = TencentIfzqFallbackSource(settings=data_source_settings)
        try:
            yield source
        finally:
            source.close()

    @provide
    def intraday_bar_source_port(
        self,
        adapter: EldtxIntradayAdapter,
    ) -> IntradayBarSourcePort:
        """Bind primary 5m bar source protocol to eltdx adapter."""
        return adapter

    @provide
    def intraday_fallback_bar_source_port(
        self,
        fallback: TencentIfzqFallbackSource,
    ) -> IntradayFallbackBarSourcePort:
        """Bind fallback 15m/60m bar source protocol to Tencent ifzq."""
        return fallback

    @provide
    def intraday_tick_source_port(
        self,
        adapter: EldtxIntradayAdapter,
    ) -> IntradayTickSourcePort:
        """Bind single-day tick source protocol to eltdx adapter."""
        return adapter

    @provide
    def ephemeral_live_source_port(
        self,
        adapter: EldtxIntradayAdapter,
    ) -> EphemeralLiveSourcePort:
        """Bind Tier-3 live quote source protocol to eltdx adapter."""
        return adapter


class IntradayCompositionProvider(Provider):
    """
    Composition-root binding for read-only lake adapters, intraday queries, and alerts.

    Keeps ``ditto_application.processes`` strictly isolated from intraday modules.
    """

    scope = Scope.APP

    @provide
    def adj_factor_reader_port(
        self,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
    ) -> AdjFactorReaderPort:
        """Bind read-only Tier-1 lake adj_factor reader for optional intraday QFQ."""
        return LakeAdjFactorReader(lake_query, reference_store)

    @provide
    def intraday_bar_cache_store(
        self,
        settings: IntradayCacheSettings,
        primary_source: IntradayBarSourcePort,
        fallback_source: IntradayFallbackBarSourcePort,
        adj_factor_reader: AdjFactorReaderPort,
        account_journal: AccountEventJournalPort,
    ) -> IntradayBarCacheStore:
        """Provide Tier-2.5 bar store wired with read-only QFQ and held protection."""
        return IntradayBarCacheStore(
            settings=settings,
            primary_source=primary_source,
            fallback_source=fallback_source,
            adj_factor_reader=adj_factor_reader,
            protected_instruments_provider=lambda: _protected_instrument_ids(
                account_journal
            ),
        )

    @provide
    def intraday_tick_cache_store(
        self,
        settings: IntradayCacheSettings,
        source: IntradayTickSourcePort,
        account_journal: AccountEventJournalPort,
    ) -> IntradayTickCacheStore:
        """Provide Tier-2.5 tick store wired with held/traded LRU protection."""
        return IntradayTickCacheStore(
            settings=settings,
            source=source,
            protected_instruments_provider=lambda: _protected_instrument_ids(
                account_journal
            ),
        )

    @provide
    def ephemeral_live_store(
        self,
        settings: IntradayCacheSettings,
        source: EphemeralLiveSourcePort,
        reference_store: ReferenceReaderPort,
    ) -> EphemeralLiveStore:
        """Provide Tier-3 live store pre-filtering active listed symbols."""
        return EphemeralLiveStore(
            settings=settings,
            source=source,
            active_symbols_provider=lambda: _active_listed_symbols(reference_store),
        )

    @provide
    def intraday_market_query_service(
        self,
        bar_store: IntradayBarCacheStore,
        tick_store: IntradayTickCacheStore,
        live_store: EphemeralLiveStore,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        fallback_source: TencentIfzqFallbackSource,
    ) -> IntradayMarketQueryService:
        """Provide isolated intraday quotes, bars, VPOC & microstructure service."""
        return IntradayMarketQueryService(
            bar_store=bar_store,
            tick_store=tick_store,
            live_store=live_store,
            reference_store=reference_store,
            lake_query=lake_query,
            fallback_quote_source=fallback_source,
        )

    @provide
    def intraday_tca_query_service(
        self,
        account_journal: AccountEventJournalPort,
        bar_store: IntradayBarCacheStore,
        tick_store: IntradayTickCacheStore,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
    ) -> IntradayTcaQueryService:
        """Provide isolated A-share T+1 dual-caliber intraday TCA service."""
        return IntradayTcaQueryService(
            account_journal=account_journal,
            bar_store=bar_store,
            tick_store=tick_store,
            reference_store=reference_store,
            lake_query=lake_query,
        )

    @provide
    def pre_open_check_query_service(
        self,
        live_store: EphemeralLiveStore,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        fallback: TencentIfzqFallbackSource,
        watermark_reader: Wave4WatermarkReaderPort,
        signal_store: EodSignalStorePort,
    ) -> PreOpenCheckQueryService:
        """Provide isolated 4-level pre-open auction & Wave 4 overnight precheck."""
        return PreOpenCheckQueryService(
            live_store=live_store,
            reference_store=reference_store,
            lake_query=lake_query,
            fallback_quote_source=fallback,
            catalog_store=watermark_reader,
            signal_store=signal_store,
        )

    @provide
    def live_market_overview_service(
        self,
        reference_store: ReferenceReaderPort,
        data_source_settings: DataSourceSettings,
    ) -> Iterator[LiveMarketOverviewService]:
        """Provide pure in-memory Tier 2 6-group live market overview service."""
        eltdx_ex = EldtxExQuoteClient(
            enabled=data_source_settings.eltdx_enabled,
            timeout_seconds=min(3.0, data_source_settings.eltdx_timeout_seconds),
        )
        service = LiveMarketOverviewService(
            reference_store=reference_store,
            eltdx_client=eltdx_ex,
            config=LiveMarketOverviewConfig(owns_clients=True),
        )
        try:
            yield service
        finally:
            service.close()

    @provide
    def live_market_overview_query_service(
        self,
        live_service: LiveMarketOverviewService,
    ) -> LiveMarketOverviewQueryService:
        """Provide read-only application facade for /api/v1/markets/live-overview."""
        return LiveMarketOverviewQueryService(live_service=live_service)

    @provide
    def live_pulse_query_service(
        self,
        live_store: EphemeralLiveStore,
        reference_store: ReferenceReaderPort,
    ) -> LivePulseQueryService:
        """Provide isolated live market breadth pulse query service."""
        return LivePulseQueryService(
            live_store=live_store,
            reference_store=reference_store,
        )

    @provide
    def intraday_ops_query_service(
        self,
        bar_store: IntradayBarCacheStore,
        pool: EldtxClientPool,
        fallback: TencentIfzqFallbackSource,
    ) -> IntradayOpsQueryService:
        """Provide read-only intraday source/cache health diagnostics."""
        return IntradayOpsQueryService(
            bar_store=bar_store,
            source_health_provider=lambda: _build_source_health_snapshots(
                pool, fallback
            ),
        )

    @provide
    def optional_intraday_ops_query_service(
        self,
        ops: IntradayOpsQueryService,
    ) -> IntradayOpsQueryService | None:
        """Expose IntradayOpsQueryService under its optional DI type for routes."""
        return ops

    @provide(override=True)
    def optional_capital_change_fetcher(
        self,
        adapter: EldtxIntradayAdapter,
    ) -> CapitalChangeFetcherPort | None:
        """Bind weekly dividend reconciliation capital-change port to eltdx adapter."""
        return adapter

    @provide(override=True)
    def intraday_tca_loader(
        self,
        intraday_tca: IntradayTcaQueryService,
    ) -> IntradayTcaLoaderPort | None:
        """Wire read-only period intraday TCA loader into Markdown review export."""

        def _load_tca(
            *,
            account_id: str,
            start_date: date,
            end_date: date,
            as_of_date: date,
        ) -> IntradayTcaReportLike | None:
            view = intraday_tca.get_period_tca(
                account_id=account_id,
                start_date=start_date,
                end_date=end_date,
                as_of_date=as_of_date,
            )
            return view.report

        return _load_tca

    @provide
    def prune_intraday_cache_handler(
        self,
        bar_store: IntradayBarCacheStore,
    ) -> PruneIntradayCacheHandler:
        """Provide write/delete maintenance handler for Tier-2.5 intraday cache."""
        return PruneIntradayCacheHandler(pruner=bar_store)

    @provide(override=True)
    def blind_replay_intraday_bar_loader(
        self,
        bar_store: IntradayBarCacheStore,
    ) -> BlindReplayIntradayBarLoader | None:
        """Provide read-only cached 5m bar loader for Blind Replay."""

        def _load_5m_bars(
            *,
            instrument_id: int,
            ts_code: str,
            start_date: date | None,
            end_date: date | None,
            as_of_date: date,
        ) -> tuple[AppBlindReplayBar, ...]:
            _ = ts_code
            frame = bar_store.read_cached_5m_bars(
                instrument_id=instrument_id,
                as_of_date=as_of_date,
            )
            if frame.is_empty():
                return ()
            rows = frame.to_dicts()
            filtered: list[dict[str, object]] = []
            for row in rows:
                td = row.get("trade_date")
                if isinstance(td, date):
                    if start_date is not None and td < start_date:
                        continue
                    if end_date is not None and td > end_date:
                        continue
                filtered.append(row)
            return tuple(
                AppBlindReplayBar(
                    bar_index=idx,
                    timestamp=str(row["bar_end"]),
                    open=_float_val(row.get("open")),
                    high=_float_val(row.get("high")),
                    low=_float_val(row.get("low")),
                    close=_float_val(row.get("close")),
                    volume=_float_val(row.get("volume")),
                )
                for idx, row in enumerate(filtered)
            )

        return _load_5m_bars

    @provide
    def live_quote_alert_evaluators(
        self,
        account_journal: AccountEventJournalPort,
        reference_store: ReferenceReaderPort,
        live_store: EphemeralLiveStore,
        fallback: TencentIfzqFallbackSource,
        plan_reader: NextDayPlanReader,
        market_workspace: MarketWorkspaceService,
    ) -> LiveQuoteAlertEvaluators:
        """Wire the 1R stop-loss and watchlist evaluators behind the quote fallback."""

        def _stop_breaches(trade_date: date) -> tuple[IntradayStopBreachCandidate, ...]:
            findings = evaluate_live_intraday_stop_breaches(
                account_journal=account_journal,
                reference_store=reference_store,
                live_store=live_store,
                trade_date=trade_date,
                fallback_quote_source=fallback,
            )
            return tuple(
                IntradayStopBreachCandidate(
                    ts_code=f.ts_code,
                    name=f.name,
                    last_price=f.last_price,
                    stop_price=f.stop_price,
                    account_id=f.account_id,
                    degraded_source=f.degraded_source,
                    degraded_reason=f.degraded_reason,
                )
                for f in findings
            )

        def _watchlist(trade_date: date) -> tuple[WatchlistBreakoutCandidate, ...]:
            del trade_date
            targets = _load_watchlist_targets(
                plan_reader,
                reference_store,
                market_workspace=market_workspace,
            )
            findings = evaluate_live_watchlist_breakouts(
                live_store=live_store,
                targets=targets,
                fallback_quote_source=fallback,
            )
            return tuple(
                WatchlistBreakoutCandidate(
                    ts_code=f.ts_code,
                    name=f.name,
                    last_price=f.last_price,
                    entry_price=f.entry_price,
                    direction=f.direction,
                    degraded_source=f.degraded_source,
                    degraded_reason=f.degraded_reason,
                )
                for f in findings
            )

        return LiveQuoteAlertEvaluators(
            stop_breaches=_stop_breaches, watchlist_breakouts=_watchlist
        )

    @provide
    def scheduler_alert_evaluators(
        self,
        signal_store: EodSignalStorePort,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        account_journal: AccountEventJournalPort,
        live_store: EphemeralLiveStore,
        fallback: TencentIfzqFallbackSource,
        quote_evaluators: LiveQuoteAlertEvaluators,
    ) -> SchedulerAlertEvaluators:
        """Wire the evaluators ``EmbeddedWaveScheduler`` runs."""

        def _preopen(trade_date: date) -> tuple[PreopenAuctionAnomaly, ...]:
            findings = evaluate_live_preopen_anomalies(
                signal_store=signal_store,
                reference_store=reference_store,
                lake_query=lake_query,
                live_store=live_store,
                trade_date=trade_date,
                fallback_quote_source=fallback,
            )
            return tuple(
                PreopenAuctionAnomaly(
                    ts_code=f.ts_code,
                    name=f.name,
                    is_one_word_limit=f.is_one_word_limit,
                    is_suspended=f.is_suspended,
                    gap_atr=f.gap_atr,
                    reason=f.reason,
                    degraded_source=f.degraded_source,
                    degraded_reason=f.degraded_reason,
                )
                for f in findings
            )

        return SchedulerAlertEvaluators(
            wave2_summary=lambda d: summarize_wave2_signals(
                signal_store=signal_store,
                signal_date=d,
            ),
            preopen_auction=_preopen,
            corporate_events_3d=lambda d: evaluate_upcoming_corporate_events_3d(
                reference_store=reference_store,
                lake_query=lake_query,
                account_journal=account_journal,
                trade_date=d,
            ),
            intraday_stop_breaches=quote_evaluators.stop_breaches,
            watchlist_breakouts=quote_evaluators.watchlist_breakouts,
        )
