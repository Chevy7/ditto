"""Composition root providers for eltdx, Tencent, caches, queries & live alerts."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

from dishka import Provider, Scope, provide
from ditto_application.next_day_plan_contracts import NextDayPlanReader
from ditto_application.processes.alerts import (
    IntradayStopBreachCandidate,
    PreopenAuctionAnomaly,
    SchedulerAlertEvaluators,
    WatchlistBreakoutCandidate,
    evaluate_upcoming_corporate_events_3d,
    summarize_wave2_signals,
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
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.config.intraday_cache import IntradayCacheSettings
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
from ditto_data.sources.eltdx import EldtxClientPool, EldtxIntradayAdapter
from ditto_data.sources.tencent import TencentIfzqFallbackSource
from ditto_data.state.control_store import StateControlStore
from ditto_platform.foundation.observability import logger
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_strategy.spec_v3.store import SQLiteEodSignalV3Store

__all__ = ["IntradayCompositionProvider", "IntradayProvider"]


def _active_listed_symbols(control_store: StateControlStore) -> frozenset[str]:
    rows = control_store.list_instruments(is_active=True)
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
    except Exception:
        return frozenset()
    for account in accounts:
        try:
            events = account_journal.list_events(account.account_id)
        except Exception as exc:
            logger.debug(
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


def _load_watchlist_targets(
    plan_reader: NextDayPlanReader,
    control_store: StateControlStore,
) -> tuple[WatchlistEntryTarget, ...]:
    try:
        plans = plan_reader.list_recent(limit=25)
    except Exception:
        return ()
    targets: list[WatchlistEntryTarget] = []
    seen_ids: set[int] = set()
    for plan in plans:
        if plan.planned_entry is None or plan.planned_entry <= 0:
            continue
        entry_px = float(plan.planned_entry)
        for note in plan.candidate_notes:
            iid = int(note.instrument_id)
            if iid in seen_ids:
                continue
            meta = control_store.get_instrument(iid)
            if meta is None:
                continue
            seen_ids.add(iid)
            targets.append(
                WatchlistEntryTarget(
                    instrument_id=iid,
                    ts_code=meta.ts_code.upper(),
                    name=meta.name,
                    entry_price=entry_px,
                    direction="above",
                )
            )
    return tuple(targets)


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

    @provide
    def intraday_bar_cache_store(
        self,
        settings: IntradayCacheSettings,
        primary_source: IntradayBarSourcePort,
        fallback_source: IntradayFallbackBarSourcePort,
    ) -> IntradayBarCacheStore:
        """Provide standalone Tier-2.5 atomic closed 5m Parquet cache store."""
        return IntradayBarCacheStore(
            settings=settings,
            primary_source=primary_source,
            fallback_source=fallback_source,
        )

    @provide
    def intraday_tick_cache_store(
        self,
        settings: IntradayCacheSettings,
        source: IntradayTickSourcePort,
    ) -> IntradayTickCacheStore:
        """Provide standalone Tier-2.5 immutable closed tick Parquet cache store."""
        return IntradayTickCacheStore(settings=settings, source=source)

    @provide
    def ephemeral_live_store(
        self,
        settings: IntradayCacheSettings,
        source: EphemeralLiveSourcePort,
    ) -> EphemeralLiveStore:
        """Provide standalone Tier-3 pure-memory live quote and market pulse store."""
        return EphemeralLiveStore(settings=settings, source=source)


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
        control_store: StateControlStore,
    ) -> AdjFactorReaderPort:
        """Bind read-only Tier-1 lake adj_factor reader for optional intraday QFQ."""
        return LakeAdjFactorReader(lake_query, control_store)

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
        control_store: StateControlStore,
    ) -> EphemeralLiveStore:
        """Provide Tier-3 live store pre-filtering active listed symbols."""
        return EphemeralLiveStore(
            settings=settings,
            source=source,
            active_symbols_provider=lambda: _active_listed_symbols(control_store),
        )

    @provide
    def intraday_market_query_service(
        self,
        bar_store: IntradayBarCacheStore,
        tick_store: IntradayTickCacheStore,
        live_store: EphemeralLiveStore,
        control_store: StateControlStore,
        lake_query: LakeQueryService,
    ) -> IntradayMarketQueryService:
        """Provide isolated intraday quotes, bars, VPOC & microstructure service."""
        return IntradayMarketQueryService(
            bar_store=bar_store,
            tick_store=tick_store,
            live_store=live_store,
            control_store=control_store,
            lake_query=lake_query,
        )

    @provide
    def intraday_tca_query_service(
        self,
        account_journal: AccountEventJournalPort,
        bar_store: IntradayBarCacheStore,
        tick_store: IntradayTickCacheStore,
        control_store: StateControlStore,
        lake_query: LakeQueryService,
    ) -> IntradayTcaQueryService:
        """Provide isolated A-share T+1 dual-caliber intraday TCA service."""
        return IntradayTcaQueryService(
            account_journal=account_journal,
            bar_store=bar_store,
            tick_store=tick_store,
            control_store=control_store,
            lake_query=lake_query,
        )

    @provide
    def pre_open_check_query_service(
        self,
        live_store: EphemeralLiveStore,
        control_store: StateControlStore,
        lake_query: LakeQueryService,
    ) -> PreOpenCheckQueryService:
        """Provide isolated 4-level pre-open auction & 5-level depth precheck."""
        return PreOpenCheckQueryService(
            live_store=live_store,
            control_store=control_store,
            lake_query=lake_query,
        )

    @provide
    def live_pulse_query_service(
        self,
        live_store: EphemeralLiveStore,
        control_store: StateControlStore,
    ) -> LivePulseQueryService:
        """Provide isolated live market breadth pulse query service."""
        return LivePulseQueryService(
            live_store=live_store,
            control_store=control_store,
        )

    @provide
    def intraday_ops_query_service(
        self,
        bar_store: IntradayBarCacheStore,
        pool: EldtxClientPool,
        fallback: TencentIfzqFallbackSource,
    ) -> IntradayOpsQueryService:
        """Provide intraday cache pruning and source/cache health diagnostics."""
        return IntradayOpsQueryService(
            bar_store=bar_store,
            source_health_provider=lambda: _build_source_health_snapshots(
                pool, fallback
            ),
        )

    @provide
    def scheduler_alert_evaluators(
        self,
        signal_store: SQLiteEodSignalV3Store,
        control_store: StateControlStore,
        lake_query: LakeQueryService,
        account_journal: AccountEventJournalPort,
        live_store: EphemeralLiveStore,
        plan_reader: NextDayPlanReader,
    ) -> SchedulerAlertEvaluators:
        """Wire live pre-open auction, 1R stop-loss, and watchlist alert evaluators."""

        def _preopen(trade_date: date) -> tuple[PreopenAuctionAnomaly, ...]:
            findings = evaluate_live_preopen_anomalies(
                signal_store=signal_store,
                control_store=control_store,
                lake_query=lake_query,
                live_store=live_store,
                trade_date=trade_date,
            )
            return tuple(
                PreopenAuctionAnomaly(
                    ts_code=f.ts_code,
                    name=f.name,
                    is_one_word_limit=f.is_one_word_limit,
                    is_suspended=f.is_suspended,
                    gap_atr=f.gap_atr,
                    reason=f.reason,
                )
                for f in findings
            )

        def _stop_breaches(trade_date: date) -> tuple[IntradayStopBreachCandidate, ...]:
            findings = evaluate_live_intraday_stop_breaches(
                account_journal=account_journal,
                control_store=control_store,
                live_store=live_store,
                trade_date=trade_date,
            )
            return tuple(
                IntradayStopBreachCandidate(
                    ts_code=f.ts_code,
                    name=f.name,
                    last_price=f.last_price,
                    stop_price=f.stop_price,
                    account_id=f.account_id,
                )
                for f in findings
            )

        def _watchlist(trade_date: date) -> tuple[WatchlistBreakoutCandidate, ...]:
            del trade_date
            targets = _load_watchlist_targets(plan_reader, control_store)
            findings = evaluate_live_watchlist_breakouts(
                live_store=live_store,
                targets=targets,
            )
            return tuple(
                WatchlistBreakoutCandidate(
                    ts_code=f.ts_code,
                    name=f.name,
                    last_price=f.last_price,
                    entry_price=f.entry_price,
                    direction=f.direction,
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
                control_store=control_store,
                lake_query=lake_query,
                account_journal=account_journal,
                trade_date=d,
            ),
            intraday_stop_breaches=_stop_breaches,
            watchlist_breakouts=_watchlist,
        )
