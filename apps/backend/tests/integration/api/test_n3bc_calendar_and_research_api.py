"""ASGI HTTP integration tests for all Stage N3B + N3C backend APIs."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_analysis.storage.sqlite.research import SqliteResearchWorkspaceStore
from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
)
from ditto_application.processes.markets.calendar_workspace import (
    MarketsCalendarService,
)
from ditto_application.processes.markets.market_workspace import MarketWorkspaceService
from ditto_application.processes.research.workspace import ResearchWorkspaceService
from ditto_application.queries.backtest import (
    BacktestQueryEvidence,
    BacktestQueryFacade,
)
from ditto_application.queries.backtest_divergence import (
    BacktestDivergenceQueryService,
)
from ditto_application.queries.backtest_trade import BacktestTradeQueryFacade
from ditto_application.queries.instrument_risk_profile import (
    InstrumentRiskProfileQueryService,
)
from ditto_application.queries.run import RunReadModel
from ditto_apps.openapi_contract import create_openapi_app, iter_api_routes
from ditto_apps.registry.container import make_async_app_container
from ditto_apps.registry.infra.workstation_storage import (
    initialize_workstation_storage,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.contracts import build_parquet_lineage_metadata
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.audit.execution_audit_service import ExecutionAuditService
from ditto_execution.contracts import (
    SignalExecutionPlanRecord,
    SignalPlanFillLegRecord,
)
from ditto_execution.storage.sqlite.account_journal import (
    AccountJournalIntegrityError,
    SqliteAccountEventJournal,
)
from ditto_execution.storage.sqlite.market_workspace import SqliteMarketWorkspaceStore
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_features.panel.pipeline import FactorLabService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.account_ledger import AccountEventType
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.artifact_evidence import ArtifactFileLayout
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.backtest_artifact_reader import (
    BacktestArtifactReader,
)
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import (
    ScreenerCandidate,
    ScreenerRunSnapshot,
    ScreenerSpec,
    ScreenerTemporalContext,
)
from ditto_strategy.specs.store import (
    SQLiteEodSignalStore,
    SQLiteScreenerStore,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from ditto_strategy.storage.sqlite.strategy_run_store import (
    SQLiteStrategyRunReader,
    SQLiteStrategyRunWriter,
)
from fastapi.testclient import TestClient

_NOW = datetime(2026, 12, 16, 7, 0, tzinfo=UTC)


class _TestN3BCProvider(Provider):
    scope = Scope.APP

    def __init__(
        self,
        *,
        risk: InstrumentRiskProfileQueryService,
        calendar_service: MarketsCalendarService,
        market_ws: MarketWorkspaceService,
        research_ws: ResearchWorkspaceService,
        divergence_query: BacktestDivergenceQueryService,
    ) -> None:
        super().__init__()
        self._risk = risk
        self._calendar = calendar_service
        self._market_ws = market_ws
        self._research_ws = research_ws
        self._divergence = divergence_query

    @provide
    def risk(self) -> InstrumentRiskProfileQueryService:
        return self._risk

    @provide
    def calendar_service(self) -> MarketsCalendarService:
        return self._calendar

    @provide
    def market_ws(self) -> MarketWorkspaceService:
        return self._market_ws

    @provide
    def research_ws(self) -> ResearchWorkspaceService:
        return self._research_ws

    @provide
    def divergence_query(self) -> BacktestDivergenceQueryService:
        return self._divergence


def _seed_backtest_run(
    *,
    run_writer: SQLiteStrategyRunWriter,
    artifact_writer: SQLiteStrategyArtifactWriter,
    artifacts_root: Path,
    run_id: str,
    strategy_id: str,
    nav_rows: list[dict[str, object]],
    fills: list[dict[str, object]],
    config_json: str = "{}",
) -> None:
    run_dir = artifacts_root / "backtest-reports" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    nav_path = run_dir / "nav.parquet"
    pl.DataFrame(nav_rows).write_parquet(nav_path)
    report_path = run_dir / "backtest_report.json"
    report_path.write_bytes(
        json.dumps(
            {
                "run_id": run_id,
                "initial_cash": 100000.0,
                "planned_sessions": [row["trade_date"] for row in nav_rows],
                "fee_statement": {"currency": "CNY", "fills": fills},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    run_writer.save(
        StrategyRunRecord(
            run_id=run_id,
            strategy_id=strategy_id,
            strategy_version="1",
            mode="backtest",
            status="completed",
            started_at="2026-10-08T00:00:00+00:00",
            completed_at="2026-10-20T00:00:00+00:00",
            config_json=config_json,
        )
    )
    artifact_writer.save(
        StrategyArtifactRecord(
            artifact_id=f"{run_id}:backtest_report",
            run_id=run_id,
            strategy_id=strategy_id,
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=str(run_dir),
            metadata={},
            created_at="2026-10-20T00:00:00+00:00",
        )
    )


def _make_client(tmp_path: Path) -> tuple[TestClient, dict[str, Any]]:
    trading_pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    initialize_workstation_storage(trading_pool)
    t_client = SQLiteClient(trading_pool)
    journal = SqliteAccountEventJournal(t_client, ensure_schema=False)
    plan_store = SqliteSignalExecutionPlanStore(t_client, ensure_schema=False)
    market_store = SqliteMarketWorkspaceStore(t_client, ensure_schema=False)
    research_store = SqliteResearchWorkspaceStore(t_client, ensure_schema=False)

    meta_pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    screener_store = SQLiteScreenerStore(meta_pool)
    screener_store.init_schema()
    signal_store = SQLiteEodSignalStore(meta_pool)
    signal_store.init_schema()

    run_writer = SQLiteStrategyRunWriter(meta_pool)
    run_writer.init_schema()
    run_store = StrategyRunLifecycleStore(
        reader=SQLiteStrategyRunReader(meta_pool),
        writer=run_writer,
    )
    artifact_writer = SQLiteStrategyArtifactWriter(meta_pool)
    artifact_writer.init_schema()
    artifact_store = StrategyArtifactService(
        reader=SQLiteStrategyArtifactReader(meta_pool),
        writer=artifact_writer,
    )

    artifacts_root = tmp_path / "artifacts"
    artifacts_root.mkdir(parents=True, exist_ok=True)
    _seed_backtest_run(
        run_writer=run_writer,
        artifact_writer=artifact_writer,
        artifacts_root=artifacts_root,
        run_id="run-base",
        strategy_id="strat-1",
        nav_rows=[
            {"trade_date": "2026-10-08", "nav": 1.00},
            {"trade_date": "2026-10-09", "nav": 1.01},
            {"trade_date": "2026-10-12", "nav": 1.00},
            {"trade_date": "2026-10-13", "nav": 0.99},
            {"trade_date": "2026-10-14", "nav": 0.99},
        ],
        fills=[
            {
                "trade_date": "2026-10-12",
                "instrument_id": 603501,
                "symbol": "603501.SH",
                "direction": "sell",
                "quantity": 1000,
                "price": 100.0,
                "pnl": -500.0,
                "commission": 30.0,
                "stamp_duty": 50.0,
                "transfer_fee": 1.0,
                "slippage": 20.0,
            },
            {
                "trade_date": "2026-10-13",
                "instrument_id": 688981,
                "symbol": "688981.SH",
                "direction": "sell",
                "quantity": 500,
                "price": 90.0,
                "pnl": -1000.0,
                "commission": 15.0,
                "stamp_duty": 22.5,
                "transfer_fee": 0.5,
                "slippage": 10.0,
            },
        ],
    )
    _seed_backtest_run(
        run_writer=run_writer,
        artifact_writer=artifact_writer,
        artifacts_root=artifacts_root,
        run_id="run-var",
        strategy_id="strat-1",
        nav_rows=[
            {"trade_date": "2026-10-08", "nav": 1.00},
            {"trade_date": "2026-10-09", "nav": 1.01},
            {"trade_date": "2026-10-12", "nav": 1.02},
            {"trade_date": "2026-10-13", "nav": 1.04},
            {"trade_date": "2026-10-14", "nav": 1.04},
        ],
        fills=[
            {
                "trade_date": "2026-10-12",
                "instrument_id": 603501,
                "symbol": "603501.SH",
                "direction": "sell",
                "quantity": 500,
                "price": 100.0,
                "pnl": 100.0,
                "commission": 15.0,
                "stamp_duty": 25.0,
                "transfer_fee": 0.5,
                "slippage": 10.0,
            },
            {
                "trade_date": "2026-10-13",
                "instrument_id": 688981,
                "symbol": "688981.SH",
                "direction": "sell",
                "quantity": 500,
                "price": 95.0,
                "pnl": 1500.0,
                "commission": 15.0,
                "stamp_duty": 23.75,
                "transfer_fee": 0.5,
                "slippage": 10.0,
            },
        ],
    )

    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 12, 11), True),
            (date(2026, 12, 14), True),
            (date(2026, 12, 15), True),
            (date(2026, 12, 16), True),
            (date(2026, 12, 17), True),
            (date(2026, 12, 18), True),
        ],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=603501,
                vendor_code="603501.SH",
                ticker="603501",
                name="韦尔股份",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2017, 5, 4),
            ),
            InstrumentMasterRow(
                instrument_id=688981,
                vendor_code="688981.SH",
                ticker="688981",
                name="中芯国际",
                asset_class="stock",
                exchange="SSE",
                board="STAR",
                list_date=date(2020, 7, 16),
            ),
        ]
    )

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    lake_query = LakeQueryService(
        reference_store=ref_store,
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
    )
    writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [603501],
                "ann_date": [date(2026, 12, 14)],
                "available_date": [date(2026, 12, 15)],
                "event_key": ["div-603501-20261214"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "imp_ann_date": [date(2026, 12, 14)],
                "ex_date": [date(2026, 12, 18)],
                "record_date": [date(2026, 12, 17)],
                "pay_date": [date(2026, 12, 18)],
                "cash_div_per_share_pretax": [0.80],
                "stock_div_per_share": [0.0],
                "stage": ["实施"],
            }
        ),
        partition_key="all",
        source="tushare",
    )

    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-1",
            name="Real Account",
            opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        )
    )
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: _NOW)
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-12-10",
                settlement_date="2026-12-10",
                idempotency_key="open-http",
                actor="tester",
                gross_amount=Decimal("200000.00"),
            ),
        )
    )
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.BUY,
                trade_date="2026-12-11",
                settlement_date="2026-12-11",
                idempotency_key="buy-http",
                actor="tester",
                instrument_id=InstrumentId(603501),
                quantity=Decimal("700"),
                price=Decimal("100.00"),
                executed_at="10:00:00",
            ),
        )
    )

    # Seed screener snapshot + today plan for dual-context test.
    spec = ScreenerSpec(
        screener_id="scr-http",
        name="HTTP Momentum",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="mom", expression="close"),),
            composite_expression="close",
            top_k=10,
        ),
    )
    screener_store.save_run(
        ScreenerRunSnapshot(
            run_id="scr-run-http",
            screener_id="scr-http",
            screener_name="HTTP Momentum",
            spec_hash=spec.spec_hash,
            trade_date=date(2026, 12, 15),
            as_of_phase="POST_CLOSE",
            entry_rank_threshold=10,
            exit_rank_threshold=30,
            temporal_context=ScreenerTemporalContext(
                observation_date=date(2026, 12, 15),
                basis_close_date=date(2026, 12, 15),
                earliest_executable_date=date(2026, 12, 16),
            ),
            candidates=(
                ScreenerCandidate(
                    instrument_id=603501,
                    ticker="603501.SH",
                    name="韦尔股份",
                    rank=7,
                    prev_rank=12,
                    stay_days=2,
                    entry_rank_threshold=10,
                    exit_rank_threshold=30,
                    score=1.25,
                ),
            ),
            created_at=_NOW,
        )
    )
    sale = manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.SELL,
                trade_date="2026-12-15",
                settlement_date="2026-12-15",
                idempotency_key="sell-first",
                actor="tester",
                instrument_id=InstrumentId(603501),
                quantity=Decimal("200"),
                price=Decimal("106.00"),
                executed_at="10:15:00",
            ),
        )
    )
    assert sale.event is not None
    plan_store.save_plan(
        SignalExecutionPlanRecord(
            plan_id="plan-http-603501",
            account_id="manual-1",
            signal_date="2026-12-14",
            basis_close_date="2026-12-14",
            earliest_executable_date="2026-12-15",
            instrument_id=603501,
            side="sell",
            planned_shares=500,
            plan_price=Decimal("106.00"),
            stop_price=None,
            target_price=None,
            risk_1r=None,
            plan_version=1,
            status="partially_booked",
            confirmed_pending=None,
            legs=(
                SignalPlanFillLegRecord(
                    leg_id="leg-http-1",
                    plan_id="plan-http-603501",
                    leg_seq=1,
                    manual_entry_id=sale.event.event_id,
                    shares=200,
                    price=Decimal("106.00"),
                    executed_at="10:15:00",
                    status="active",
                    reversal_entry_id=None,
                    created_at=_NOW,
                ),
            ),
            created_at=_NOW,
            updated_at=_NOW,
        )
    )

    cal_svc = MarketsCalendarService(
        lake_query=lake_query,
        reference_store=ref_store,
        account_journal=journal,
        plan_store=plan_store,
        market_store=market_store,
        clock_fn=lambda: _NOW,
    )
    market_ws = MarketWorkspaceService(
        account_journal=journal,
        market_store=market_store,
        plan_store=plan_store,
        screener_store=screener_store,
        signal_store=signal_store,
        catalog_store=cat_store,
        lake_query=lake_query,
        clock_fn=lambda: _NOW,
    )
    factor_lab = FactorLabService(
        panel_builder=FactorPanelBuilder(
            lake_query=lake_query,
            reference_store=ref_store,
            catalog_store=cat_store,
        )
    )
    research_ws = ResearchWorkspaceService(
        research_store=research_store,
        factor_lab=factor_lab,
        lake_query=lake_query,
        catalog_store=cat_store,
        clock_fn=lambda: _NOW,
    )
    layout = ArtifactFileLayout(artifacts_root)
    bt_query = BacktestQueryFacade(
        trade_facade=BacktestTradeQueryFacade(artifact_store, layout),
        run_model=RunReadModel(run_store),
        audit_service=ExecutionAuditService(trading_pool),
        artifact_service=artifact_store,
        artifact_reader=BacktestArtifactReader(),
        market=None,
        evidence=BacktestQueryEvidence(artifacts=layout),
    )
    div_query = BacktestDivergenceQueryService(
        backtest_query=bt_query,
    )

    app = create_openapi_app(include_debug=False)
    container = make_async_container(
        _TestN3BCProvider(
            risk=InstrumentRiskProfileQueryService(
                lake_query=lake_query,
                reference_store=ref_store,
                catalog_store=cat_store,
            ),
            calendar_service=cal_svc,
            market_ws=market_ws,
            research_ws=research_ws,
            divergence_query=div_query,
        )
    )
    setup_dishka(container, app)
    return TestClient(app), {
        "trading_pool": trading_pool,
        "meta_pool": meta_pool,
        "manual_handler": manual_handler,
        "writer": writer,
        "reference": ref_store,
    }


@pytest.mark.integration
def test_openapi_mounts_all_n3bc_operation_ids_and_valid_schema() -> None:
    """All Stage N3B + N3C operations are mounted with exact explicit operation_ids."""
    app = create_openapi_app(include_debug=False)
    ops = {route.operation_id: path for path, route in iter_api_routes(app)}
    br_base = "/api/v1/portfolio/reviews/blind-replay/sessions"
    expected = {
        "markets_get_calendar": "/api/v1/markets/calendar",
        "markets_create_calendar_event": "/api/v1/markets/calendar/events",
        "markets_update_calendar_event": "/api/v1/markets/calendar/events/{event_id}",
        "markets_delete_calendar_event": "/api/v1/markets/calendar/events/{event_id}",
        "markets_list_watchlist_items": "/api/v1/markets/watchlist/items",
        "markets_batch_upsert_watchlist_items": "/api/v1/markets/watchlist/items",
        "markets_upsert_watchlist_item": (
            "/api/v1/markets/watchlist/items/{instrument_id}"
        ),
        "markets_delete_watchlist_item": (
            "/api/v1/markets/watchlist/items/{instrument_id}"
        ),
        "markets_list_observations": "/api/v1/markets/observations",
        "markets_create_observation": "/api/v1/markets/observations",
        "markets_delete_observation": "/api/v1/markets/observations/{observation_id}",
        "instruments_get_dual_context": (
            "/api/v1/instruments/{instrument_id}/dual-context"
        ),
        "research_list_study_drafts": "/api/v1/research/study-drafts",
        "research_get_study_draft": "/api/v1/research/study-drafts/{study_id}",
        "research_create_study_draft": "/api/v1/research/study-drafts",
        "research_update_study_draft": "/api/v1/research/study-drafts/{study_id}",
        "research_delete_study_draft": "/api/v1/research/study-drafts/{study_id}",
        "research_list_falsified_hypotheses": "/api/v1/research/falsified-hypotheses",
        "research_create_falsified_hypothesis": "/api/v1/research/falsified-hypotheses",
        "research_delete_falsified_hypothesis": (
            "/api/v1/research/falsified-hypotheses/{hypothesis_id}"
        ),
        "research_list_comparison_evidences": "/api/v1/research/comparison-evidences",
        "research_create_comparison_evidence": "/api/v1/research/comparison-evidences",
        "research_delete_comparison_evidence": (
            "/api/v1/research/comparison-evidences/{evidence_id}"
        ),
        "research_compute_factor_concentration_ablation": (
            "/api/v1/research/factors/concentration-ablation"
        ),
        "research_list_private_notes": "/api/v1/research/private-notes",
        "research_create_private_note": "/api/v1/research/private-notes",
        "research_update_private_note": "/api/v1/research/private-notes/{note_id}",
        "research_delete_private_note": "/api/v1/research/private-notes/{note_id}",
        "backtests_compare_divergence": "/api/v1/backtests/compare-divergence",
        "portfolio_review_list_blind_replay_sessions": br_base,
        "portfolio_review_create_blind_replay_session": br_base,
        "portfolio_review_step_blind_replay_session": f"{br_base}/{{session_id}}/step",
        "portfolio_review_lock_blind_replay_session": f"{br_base}/{{session_id}}/lock",
        "portfolio_review_retry_blind_replay_session": (
            f"{br_base}/{{session_id}}/retry"
        ),
    }
    for op_id, path in expected.items():
        assert ops.get(op_id) == path, f"mismatch for {op_id}: got {ops.get(op_id)}"
    schema = app.openapi()
    assert "/api/v1/markets/calendar" in schema["paths"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_production_dishka_container_resolves_all_n3bc_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real make_async_app_container() resolves all 4 new N3B/N3C services cleanly."""
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    container = make_async_app_container()
    try:
        assert await container.get(MarketsCalendarService) is not None
        assert await container.get(MarketWorkspaceService) is not None
        assert await container.get(ResearchWorkspaceService) is not None
        assert await container.get(BacktestDivergenceQueryService) is not None
    finally:
        await container.close()


@pytest.mark.integration
def test_n3b_calendar_watchlist_observations_and_dual_context_http(
    tmp_path: Path,
) -> None:
    """HTTP roundtrip for calendar, watchlist, import-legacy & dual-context."""
    client, ctx = _make_client(tmp_path)
    try:
        # 1. Create, update, list & delete personal calendar event.
        cr = client.post(
            "/api/v1/markets/calendar/events",
            json={
                "event_date": "2026-12-20",
                "title": "年终复盘日",
                "category": "review",
                "instrument_id": 603501,
                "notes": "核对仓位",
            },
        )
        assert cr.status_code == 201, cr.text
        ev_id = cr.json()["data"]["event_id"]

        up = client.put(
            f"/api/v1/markets/calendar/events/{ev_id}",
            json={"title": "年终深度复盘日", "notes": "核对止损"},
        )
        assert up.status_code == 200, up.text
        assert up.json()["data"]["title"] == "年终深度复盘日"

        cal = client.get(
            "/api/v1/markets/calendar",
            params={
                "start_date": "2026-12-01",
                "end_date": "2026-12-31",
                "as_of_date": "2026-12-15",
                "phase": "POST_CLOSE",
            },
        )
        assert cal.status_code == 200, cal.text
        events = cal.json()["data"]["events"]
        assert {e["source"] for e in events} == {
            "lake_corporate",
            "macro_calendar",
            "custom",
        }
        div = next(e for e in events if e["category"] == "dividend")
        assert div["holding_alert_status"] == "exiting"
        assert div["estimated_dividend_payout"] == pytest.approx(400.0)  # 500 * 0.80

        # Sell entire 500 shares -> event stays, status flips to "exited"!
        ctx["manual_handler"].record(
            RecordManualEventCommand(
                account_id="manual-1",
                event=ManualEventInput(
                    event_type=AccountEventType.SELL,
                    trade_date="2026-12-16",
                    settlement_date="2026-12-16",
                    idempotency_key="sell-http-all",
                    actor="tester",
                    instrument_id=InstrumentId(603501),
                    quantity=Decimal("500"),
                    price=Decimal("106.50"),
                    executed_at="10:30:00",
                ),
            )
        )
        cal2 = client.get(
            "/api/v1/markets/calendar",
            params={
                "start_date": "2026-12-01",
                "end_date": "2026-12-31",
                "as_of_date": "2026-12-16",
                "phase": "POST_CLOSE",
            },
        )
        assert cal2.status_code == 200
        div2 = next(
            e for e in cal2.json()["data"]["events"] if e["category"] == "dividend"
        )
        assert div2["holding_alert_status"] == "exited"
        assert div2["holding_alert_active"] is False

        assert (
            client.delete(f"/api/v1/markets/calendar/events/{ev_id}").status_code == 200
        )

        # 2. Watchlist batch PUT + retired import-legacy 404.
        retired_imp = client.post(
            "/api/v1/markets/watchlist/import-legacy",
            json={"items": [{"instrument_id": 603501}]},
        )
        assert retired_imp.status_code == 404
        wl_put = client.put(
            "/api/v1/markets/watchlist/items",
            json={
                "items": [
                    {
                        "instrument_id": 603501,
                        "sort_order": 0,
                        "planned_entry": 100.5,
                        "planned_stop": 94.0,
                        "planned_target": 120.0,
                        "thesis": "SQLite watchlist thesis",
                        "invalidation_condition": "Break 94",
                    }
                ]
            },
        )
        assert wl_put.status_code == 200, wl_put.text
        assert len(wl_put.json()["data"]["items"]) == 1

        # 3. Observations + Dual-Context endpoint.
        obs_r = client.post(
            "/api/v1/markets/observations",
            json={
                "instrument_id": 603501,
                "basis_close_date": "2026-12-15",
                "earliest_executable_date": "2026-12-16",
                "source_view": "screener",
                "thesis": "Crossed K1",
                "invalidation_condition": "Drop #30",
            },
        )
        assert obs_r.status_code == 201, obs_r.text
        obs_id = obs_r.json()["data"]["observation_id"]

        dual_r = client.get(
            "/api/v1/instruments/603501/dual-context",
            params={"as_of_date": "2026-12-15", "phase": "POST_CLOSE"},
        )
        assert dual_r.status_code == 200, dual_r.text
        dual_data = dual_r.json()["data"]
        assert dual_data["has_both_objects"] is True
        assert dual_data["candidate_object"]["rank"] == 7
        assert dual_data["candidate_object"]["screening_phase"] == "POST_CLOSE"
        assert dual_data["is_trading_day"] is True
        assert dual_data["next_trading_date"] == "2026-12-16"
        assert dual_data["today_plan_object"]["plan_id"] == "plan-http-603501"
        assert dual_data["today_plan_object"]["progress"]["booked_shares"] == 200

        assert (
            client.delete(f"/api/v1/markets/observations/{obs_id}").status_code == 200
        )
        assert (
            client.delete("/api/v1/markets/watchlist/items/603501").status_code == 200
        )
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_calendar_without_a_clock_counts_down_from_now(tmp_path: Path) -> None:
    """No clock in the request: the countdown is anchored at now (Shanghai)."""
    client, ctx = _make_client(tmp_path)
    try:
        data = client.get(
            "/api/v1/markets/calendar",
            params={"start_date": "2026-12-01", "end_date": "2026-12-31"},
        ).json()["data"]
        # ``_NOW`` is 15:00 CST on the 16th, i.e. POST_CLOSE of that day.
        assert data["clock"] == {"as_of_date": "2026-12-16", "phase": "POST_CLOSE"}
        countdown = {e["event_id"]: e["days_remaining"] for e in data["events"]}
        assert (
            countdown.items()
            >= {
                "macro:fomc:2026-12-09": -7,
                "macro:lpr:2026-12-21": 5,
            }.items()
        )
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_n3c_research_workspace_and_divergence_http(
    tmp_path: Path,
) -> None:
    """HTTP tests for study drafts 3/3->2/3, ablation, divergence & private notes."""
    client, ctx = _make_client(tmp_path)
    try:
        endpoint = "/api/v1/research/study-drafts"
        for validation_scope in ("full", "inversion_pair", "failed_only"):
            original = {
                "study_id": f"archived-{validation_scope}",
                "formula": "old",
                "preset_key": "custom",
                "start_date": "2025-01-01",
                "end_date": "2025-04-30",
                "validation_scope": validation_scope,
                "ablated_months": ["2025-01"],
                "origin_snapshot": {
                    "rule_version": "regime_rule_v1",
                    "monthly_observations": [
                        {"month": "2025-01", "raw_ic": 0.1, "regime": "crash"}
                    ],
                },
            }
            old = client.post(endpoint, json=original)
            assert old.status_code == 201
            prior = old.json()["data"]
            assert prior["requires_reevaluation"] is True
            url = f"{endpoint}/{prior['study_id']}"
            assert client.put(url, json={"formula": "patch"}).status_code == 409
            assert (
                client.post(endpoint, json={**original, "formula": "new"}).status_code
                == 409
            )
            assert client.get(url).json()["data"] == prior
        for length in (60, 61, 120):
            months = [f"{2014 + i // 12:04d}-{i % 12 + 1:02d}" for i in range(length)]
            saved = client.post(
                endpoint,
                json={
                    "preset_key": "long-study",
                    "formula": "eq.close",
                    "start_date": "2014-01-01",
                    "end_date": "2025-01-31",
                    "validation_scope": "full",
                    "observation_months": [months[-1]],
                    "origin_snapshot": {
                        "rule_version": "regime_rule_v1",
                        "validation_excluded_months": [],
                        "monthly_observations": [
                            {
                                "month": month,
                                "raw_ic": 0.1,
                                "q5_return": 0.013,
                                "regime": "undetermined",
                            }
                            for month in months
                        ],
                    },
                },
            )
            assert saved.status_code == 201, saved.text
            saved_study = saved.json()["data"]
            assert saved_study["observation_months"] == months
            assert len(saved_study["scope_evaluation"]["rows"]) == length
            hits = client.get(endpoint, params={"month_query": months[0][2:]}).json()[
                "data"
            ]["drafts"]
            assert saved_study["study_id"] in {d["study_id"] for d in hits}
        # 1. Study draft CRUD + 3/3 -> 2/3 scope + Cmd+K month filter.
        st_r = client.post(
            "/api/v1/research/study-drafts",
            json={
                "preset_key": "mom_20d",
                "formula": "cs_rank(ts_pct_change(close, 20))",
                "universe_scope": "csi800",
                "start_date": "2025-01-01",
                "end_date": "2026-12-15",
                "cost_bps": 15.0,
                "question_type": "crash_breadth",
                "regime_highlight": "crash",
                "validation_scope": "all_target_regime",
                "observation_months": ["2026-03", "2026-06", "2026-09"],
                "active_month": "2026-09",
                "origin_snapshot": {
                    "rule_version": "regime_rule_v1",
                    "target_regime": "急跌",
                    "monthly_observations": [
                        {
                            "month": "2026-03",
                            "raw_ic": -0.09,
                            "post_filter_ic": 0.01,
                            "regime": "crash",
                        },
                        {
                            "month": "2026-06",
                            "raw_ic": -0.04,
                            "post_filter_ic": None,
                            "regime": "crash",
                        },
                        {
                            "month": "2026-09",
                            "raw_ic": 0.10,
                            "post_filter_ic": 0.12,
                            "regime": "crash",
                        },
                    ],
                },
            },
        )
        assert st_r.status_code == 201, st_r.text
        study_id = st_r.json()["data"]["study_id"]

        up_r = client.put(
            f"/api/v1/research/study-drafts/{study_id}",
            json={"validation_scope": "failed_only"},
        )
        assert up_r.status_code == 200, up_r.text
        scope_eval = up_r.json()["data"]["scope_evaluation"]
        assert scope_eval["scope_ratio_label"] == "2 / 3"
        assert scope_eval["rows"][2]["month"] == "2026-09"
        assert scope_eval["rows"][2]["included"] is False
        assert scope_eval["rows"][2]["post_filter_ic"] is None

        search_r = client.get(
            "/api/v1/research/study-drafts", params={"month_query": "26-09"}
        )
        assert search_r.status_code == 200
        assert len(search_r.json()["data"]["drafts"]) == 1

        # 2. Concentration ablation & Q4/Q5 inversion.
        ab_r = client.post(
            "/api/v1/research/factors/concentration-ablation",
            json={
                "monthly_points": [
                    {"month": "2026-01", "q5_return": 0.18, "q4_return": 0.04},
                    {"month": "2026-02", "q5_return": -0.03, "q4_return": 0.02},
                    {"month": "2026-03", "q5_return": 0.14, "q4_return": 0.05},
                ],
                "top_k": 2,
            },
        )
        assert ab_r.status_code == 200, ab_r.text
        assert ab_r.json()["data"]["ablation"]["ablated_months"] == [
            "2026-01",
            "2026-03",
        ]
        assert len(ab_r.json()["data"]["q4_q5_inversions"]) == 1

        # 3. Backtest compare-divergence (strictly separating D0 from post-5d).
        div_r = client.get(
            "/api/v1/backtests/compare-divergence",
            params={"baseline_run_id": "run-base", "variant_run_id": "run-var"},
        )
        assert div_r.status_code == 200, div_r.text
        div_data = div_r.json()["data"]["analysis"]
        assert div_data["comparison_status"] == "divergent_short_window"
        assert div_data["post_window_observed_days"] == 2
        assert div_data["post_5d_cumulative_diff_pp"] is None
        assert div_data["first_divergence_date"] == "2026-10-12"
        assert "2026-10-12" not in div_data["post_5d_window_dates"]
        assert div_data["post_5d_window_dates"] == ["2026-10-13", "2026-10-14"]
        # Unit NAV with no archived account amount or matched price generation.
        # A fill's CNY P&L cannot stand in for a holding's contribution in pp.
        assert div_data["post_5d_impact_contributors"] == []
        assert div_data["cost_breakdown"]["baseline"]["commission"] == pytest.approx(
            45.0
        )
        assert div_data["cost_breakdown"]["baseline"]["stamp_duty"] == pytest.approx(
            72.5
        )
        assert div_data["cost_breakdown"]["baseline"]["transfer_fee"] == pytest.approx(
            1.5
        )
        assert div_data["cost_breakdown"]["baseline"]["slippage"] == pytest.approx(30.0)

        # 4. Falsified hypotheses, comparison evidences & private notes.
        fh_r = client.post(
            "/api/v1/research/falsified-hypotheses",
            json={
                "formula": "cs_rank(vol_5d)",
                "universe_scope": "csi1000",
                "evidence_summary": "Pure noise after costs",
            },
        )
        assert fh_r.status_code == 201
        ev_r = client.post(
            "/api/v1/research/comparison-evidences",
            json={
                "baseline_run_id": "run-base",
                "variant_run_id": "run-var",
                "active_tab": "divergence",
                "cursor_date": "2026-10-12",
                "user_judgment": "Clear benefit",
            },
        )
        assert ev_r.status_code == 201
        pn_r = client.post(
            "/api/v1/research/private-notes",
            json={
                "snapshot_as_of_date": "2026-09-30",
                "subject_type": "backtest",
                "subject_id": "run-base",
                "content": "Historical snapshot private note",
            },
        )
        assert pn_r.status_code == 201
        note_id = pn_r.json()["data"]["note_id"]
        assert (
            client.put(
                f"/api/v1/research/private-notes/{note_id}",
                json={"content": "Updated historical note"},
            ).status_code
            == 200
        )
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_blind_replay_http_zero_future_bytes_proof(
    tmp_path: Path,
) -> None:
    """Blind replay HTTP wire proof: zero future bytes before lock & caliber tags."""
    client, ctx = _make_client(tmp_path)
    try:
        future_sentinel_ts = "2026-12-15 14:55:00"
        future_sentinel_price = 9876.54
        deck = [
            {
                "bar_index": i,
                "timestamp": (
                    future_sentinel_ts
                    if i == 5
                    else f"2026-12-15 09:{35 + i * 5:02d}:00"
                ),
                "open": 100.0 + i,
                "high": 101.0 + i,
                "low": 99.0 + i,
                "close": future_sentinel_price if i == 5 else 100.5 + i,
                "volume": 1000.0,
            }
            for i in range(6)
        ]
        br_create = client.post(
            "/api/v1/portfolio/reviews/blind-replay/sessions",
            json={
                "account_id": "manual-1",
                "trade_ref": "evt-http-1",
                "instrument_id": 603501,
                "entry_bar_index": 1,
                "bars": deck,
            },
        )
        assert br_create.status_code == 201, br_create.text
        # ZERO future bar bytes before lock!
        assert future_sentinel_ts not in br_create.text
        assert "9876.54" not in br_create.text
        assert br_create.json()["data"]["step_view"]["revealed_outcome"] is None
        sess_id = br_create.json()["data"]["session_id"]

        # Advance to step 4 -> still ZERO future bar 5 bytes!
        br_step4 = client.post(
            f"/api/v1/portfolio/reviews/blind-replay/sessions/{sess_id}/step",
            json={
                "requested_step": 4,
                "draft_action": "hold",
                "draft_note": "Watching",
            },
        )
        assert br_step4.status_code == 200, br_step4.text
        assert future_sentinel_ts not in br_step4.text
        assert "9876.54" not in br_step4.text
        assert br_step4.json()["data"]["step_view"]["replay_seen_watermark"] == 4
        assert br_step4.json()["data"]["step_view"]["revealed_outcome"] is None

        # Rewind to step 2 -> watermark stays 4, still ZERO future bar bytes!
        br_rewind = client.post(
            f"/api/v1/portfolio/reviews/blind-replay/sessions/{sess_id}/step",
            json={"requested_step": 2},
        )
        assert br_rewind.status_code == 200
        assert future_sentinel_ts not in br_rewind.text
        assert "9876.54" not in br_rewind.text
        assert br_rewind.json()["data"]["step_view"]["replay_seen_watermark"] == 4
        assert (
            br_rewind.json()["data"]["step_view"]["preview_caliber"] == "rewind_review"
        )

        # Lock at step 2 -> caliber MUST be "rewind_review" & outcome NOW revealed!
        br_lock = client.post(
            f"/api/v1/portfolio/reviews/blind-replay/sessions/{sess_id}/lock",
            json={
                "decision_step": 2,
                "action": "trim_half",
                "rationale": "Lock after rewind",
            },
        )
        assert br_lock.status_code == 200, br_lock.text
        assert br_lock.json()["data"]["judgment_caliber"] == "rewind_review"
        assert br_lock.json()["data"]["step_view"]["revealed_outcome"] is not None
        assert "9876.54" in br_lock.text

        # Retry -> future bytes vanish again, next lock tagged "retry_practice"!
        br_retry = client.post(
            f"/api/v1/portfolio/reviews/blind-replay/sessions/{sess_id}/retry"
        )
        assert br_retry.status_code == 200, br_retry.text
        assert future_sentinel_ts not in br_retry.text
        assert "9876.54" not in br_retry.text
        assert br_retry.json()["data"]["step_view"]["revealed_outcome"] is None
        assert br_retry.json()["data"]["step_view"]["replay_seen_watermark"] == 5

        br_lock2 = client.post(
            f"/api/v1/portfolio/reviews/blind-replay/sessions/{sess_id}/lock",
            json={"decision_step": 5, "action": "exit_all", "rationale": "Retry lock"},
        )
        assert br_lock2.status_code == 200
        assert br_lock2.json()["data"]["judgment_caliber"] == "retry_practice"
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_n3bc_market_research_and_blind_replay_crud_and_error_branches(
    tmp_path: Path,
) -> None:
    """Exercise remaining CRUD, 404/409/422 error branches across N3B & N3C routes."""
    client, ctx = _make_client(tmp_path)
    try:
        # 1. Market workspace routes: batch/single upsert, 404/422 error handlers
        r_batch = client.put(
            "/api/v1/markets/watchlist/items",
            json={
                "items": [{"instrument_id": 603501, "sort_order": 0, "thesis": "ok"}]
            },
        )
        assert r_batch.status_code == 200
        r_single = client.put(
            "/api/v1/markets/watchlist/items/688981",
            json={"sort_order": 1, "thesis": "single"},
        )
        assert r_single.status_code == 200
        assert (
            client.delete("/api/v1/markets/watchlist/items/999999").status_code == 404
        )
        assert (
            client.post(
                "/api/v1/markets/observations",
                json={
                    "instrument_id": 603501,
                    "basis_close_date": "bad-date",
                    "earliest_executable_date": "2026-12-16",
                },
            ).status_code
            == 422
        )
        assert (
            client.delete("/api/v1/markets/observations/missing-obs").status_code == 404
        )

        # 2. Research workspace routes: study drafts, hypotheses, evidences, notes
        assert client.get("/api/v1/research/study-drafts/missing").status_code == 404
        assert (
            client.put(
                "/api/v1/research/study-drafts/missing",
                json={"formula": "ts_pct_change(close, 5)"},
            ).status_code
            == 404
        )
        assert client.delete("/api/v1/research/study-drafts/missing").status_code == 404
        assert (
            client.post(
                "/api/v1/research/study-drafts",
                json={
                    "preset_key": "k",
                    "formula": "   ",
                    "universe_scope": "all",
                    "start_date": "2026-01-01",
                    "end_date": "2026-12-01",
                },
            ).status_code
            == 422
        )
        st = client.post(
            "/api/v1/research/study-drafts",
            json={
                "preset_key": "k1",
                "formula": "ts_pct_change(close, 5)",
                "universe_scope": "all",
                "start_date": "2026-01-01",
                "end_date": "2026-12-01",
            },
        )
        assert st.status_code == 201
        st_id = st.json()["data"]["study_id"]
        assert client.get(f"/api/v1/research/study-drafts/{st_id}").status_code == 200
        assert (
            client.delete(f"/api/v1/research/study-drafts/{st_id}").status_code == 200
        )

        assert (
            client.post(
                "/api/v1/research/falsified-hypotheses",
                json={
                    "formula": "   ",
                    "universe_scope": "all",
                    "evidence_summary": "   ",
                },
            ).status_code
            == 422
        )
        assert (
            client.delete("/api/v1/research/falsified-hypotheses/missing").status_code
            == 404
        )
        hyp = client.post(
            "/api/v1/research/falsified-hypotheses",
            json={
                "formula": "f1",
                "universe_scope": "all",
                "evidence_summary": "failed",
            },
        )
        assert hyp.status_code == 201
        hyp_id = hyp.json()["data"]["hypothesis_id"]
        assert (
            client.delete(f"/api/v1/research/falsified-hypotheses/{hyp_id}").status_code
            == 200
        )

        assert (
            client.post(
                "/api/v1/research/comparison-evidences",
                json={"baseline_run_id": "   ", "variant_run_id": "v1"},
            ).status_code
            == 422
        )
        assert (
            client.delete("/api/v1/research/comparison-evidences/missing").status_code
            == 404
        )
        evi = client.post(
            "/api/v1/research/comparison-evidences",
            json={"baseline_run_id": "b1", "variant_run_id": "v1"},
        )
        assert evi.status_code == 201
        evi_id = evi.json()["data"]["evidence_id"]
        assert (
            client.delete(f"/api/v1/research/comparison-evidences/{evi_id}").status_code
            == 200
        )

        # Ablation invalid (neither monthly_points nor expression+dates)
        assert (
            client.post(
                "/api/v1/research/factors/concentration-ablation", json={}
            ).status_code
            == 422
        )

        # Private notes error & delete paths
        assert (
            client.post(
                "/api/v1/research/private-notes",
                json={
                    "snapshot_as_of_date": "bad-date-10",
                    "subject_type": "backtest",
                    "subject_id": "r1",
                    "content": "hi",
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/research/private-notes",
                json={
                    "snapshot_as_of_date": "2026-12-15",
                    "subject_type": "backtest",
                    "subject_id": "r1",
                    "content": "   ",
                },
            ).status_code
            == 422
        )
        note = client.post(
            "/api/v1/research/private-notes",
            json={
                "snapshot_as_of_date": "2026-12-15",
                "subject_type": "backtest",
                "subject_id": "r1",
                "content": "initial",
            },
        )
        assert note.status_code == 201
        note_id = note.json()["data"]["note_id"]
        assert (
            client.put(
                "/api/v1/research/private-notes/missing",
                json={"content": "x"},
            ).status_code
            == 404
        )
        assert (
            client.put(
                f"/api/v1/research/private-notes/{note_id}",
                json={"content": "   "},
            ).status_code
            == 422
        )
        assert (
            client.put(
                f"/api/v1/research/private-notes/{note_id}",
                json={"content": "ok", "snapshot_as_of_date": "9999-99-99"},
            ).status_code
            == 422
        )
        assert (
            client.delete("/api/v1/research/private-notes/missing").status_code == 404
        )
        assert (
            client.delete(f"/api/v1/research/private-notes/{note_id}").status_code
            == 200
        )

    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_n3c_blind_replay_error_and_conflict_branches(tmp_path: Path) -> None:
    """Exercise blind-replay 404/409/422 error & conflict branches over HTTP."""
    client, ctx = _make_client(tmp_path)
    try:
        # 3. Blind replay error & conflict branches
        deck = [
            {
                "bar_index": i,
                "timestamp": f"2026-12-15 09:{35 + i * 5:02d}:00",
                "open": 100.0 + i,
                "high": 101.0 + i,
                "low": 99.0 + i,
                "close": 100.5 + i,
                "volume": 1000.0,
            }
            for i in range(4)
        ]
        assert (
            client.post(
                "/api/v1/portfolio/reviews/blind-replay/sessions",
                json={
                    "account_id": "manual-1",
                    "trade_ref": "t0",
                    "instrument_id": 603501,
                    "entry_bar_index": 0,
                    "bars": [],
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/portfolio/reviews/blind-replay/sessions",
                json={
                    "account_id": "manual-1",
                    "trade_ref": "t0",
                    "instrument_id": 603501,
                    "entry_bar_index": 99,
                    "bars": deck,
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/portfolio/reviews/blind-replay/sessions/missing/step",
                json={"requested_step": 0},
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/v1/portfolio/reviews/blind-replay/sessions/missing/lock",
                json={"decision_step": 0, "action": "hold", "rationale": "x"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/v1/portfolio/reviews/blind-replay/sessions/missing/retry"
            ).status_code
            == 404
        )
        br = client.post(
            "/api/v1/portfolio/reviews/blind-replay/sessions",
            json={
                "account_id": "manual-1",
                "trade_ref": "t1",
                "instrument_id": 603501,
                "entry_bar_index": 1,
                "bars": deck,
            },
        )
        assert br.status_code == 201
        sid = br.json()["data"]["session_id"]
        assert (
            client.post(
                f"/api/v1/portfolio/reviews/blind-replay/sessions/{sid}/step",
                json={"requested_step": 99},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/v1/portfolio/reviews/blind-replay/sessions/{sid}/lock",
                json={"decision_step": 99, "action": "hold", "rationale": "bad"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/v1/portfolio/reviews/blind-replay/sessions/{sid}/lock",
                json={"decision_step": 1, "action": "hold", "rationale": "ok"},
            ).status_code
            == 200
        )
        # Double lock -> 409 conflict
        assert (
            client.post(
                f"/api/v1/portfolio/reviews/blind-replay/sessions/{sid}/lock",
                json={"decision_step": 1, "action": "hold", "rationale": "dup"},
            ).status_code
            == 409
        )
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_first_divergence_status_over_http(tmp_path: Path) -> None:
    client, ctx = _make_client(tmp_path)
    days = [
        "2026-10-08",
        "2026-10-09",
        "2026-10-12",
        "2026-10-13",
        "2026-10-14",
        "2026-10-15",
        "2026-10-16",
        "2026-10-19",
    ]
    route = "/api/v1/backtests/compare-divergence"
    try:
        for count, status in [
            (1, "incomparable_no_overlap"),
            (2, "divergent_short_window"),
            (4, "divergent_short_window"),
            (6, "divergent_short_window"),
            (7, "divergent"),
            (8, "divergent"),
        ]:
            for reverse in (True, False):
                for run, num in (("run-base", 300.0), ("run-var", 300.45)):
                    path = (
                        tmp_path
                        / "artifacts"
                        / "backtest-reports"
                        / run
                        / "nav.parquet"
                    )
                    values = [300.0] + [num] * (count - 1)
                    if num > 300.0 and count >= 7:
                        values[6] = num * 1.01
                    if count == 8:
                        values[7] = 600.0
                    pl.DataFrame(
                        {"trade_date": days[:count], "nav": values}
                    ).write_parquet(path)
                    evidence = path.with_name("backtest_report.json")
                    frozen = json.loads(evidence.read_bytes())
                    frozen["planned_sessions"] = days[:count]
                    evidence.write_text(json.dumps(frozen), encoding="utf-8")
                b, v = ("run-var", "run-base") if reverse else ("run-base", "run-var")
                params = {"baseline_run_id": b, "variant_run_id": v}
                response = client.get(route, params=params)
                assert response.status_code == 200, response.text
                info = response.json()["data"]["analysis"]
                assert info["comparison_status"] == status
                if count == 1:
                    assert info["same_day_return_diff_pp"] is None
                    continue
                assert info["common_date_count"] == count
                assert info["first_divergence_date"] == days[1]
                assert info["same_day_return_diff_pp"] == pytest.approx(
                    -0.15 if reverse else 0.15
                )
                assert info["post_window_observed_days"] == min(count - 2, 5)
                assert info["post_5d_window_dates"] == days[2 : min(count, 7)]
                if count < 7:
                    assert info["post_5d_cumulative_diff_pp"] is None
                else:
                    assert info["post_5d_cumulative_diff_pp"] == pytest.approx(
                        -1.0 if reverse else 1.0
                    )
        identity = {"baseline_run_id": "run-base", "variant_run_id": "run-var"}
        for invalid in (
            {"significance_threshold_pp": "-0.01"},
            {"post_window_days": "4"},
        ):
            assert client.get(route, params={**identity, **invalid}).status_code == 422
        coincident = client.get(
            route, params={**identity, "significance_threshold_pp": "3"}
        )
        assert (
            coincident.json()["data"]["analysis"]["comparison_status"] == "coincident"
        )
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


def test_first_divergence_status_missing_inputs(tmp_path: Path) -> None:
    client, ctx = _make_client(tmp_path)
    days = [
        "2026-10-08",
        "2026-10-09",
        "2026-10-12",
        "2026-10-13",
        "2026-10-14",
        "2026-10-15",
        "2026-10-16",
        "2026-10-19",
    ]
    route = "/api/v1/backtests/compare-divergence"
    try:
        identity = {"baseline_run_id": "run-base", "variant_run_id": "run-var"}
        for run_id, trim in [
            ("lost-start", slice(1, None)),
            ("lost-end", slice(None, -1)),
            ("lost-middle", slice(None, None, 2)),
            ("full-span", slice(None)),
        ]:
            _seed_backtest_run(
                run_writer=SQLiteStrategyRunWriter(ctx["meta_pool"]),
                artifact_writer=SQLiteStrategyArtifactWriter(ctx["meta_pool"]),
                artifacts_root=tmp_path / "artifacts",
                run_id=run_id,
                strategy_id="strat-1",
                nav_rows=[{"trade_date": day, "nav": 300.0} for day in days[trim]],
                fills=[],
                config_json=json.dumps({"planned_sessions": days}),
            )
        _seed_backtest_run(
            run_writer=SQLiteStrategyRunWriter(ctx["meta_pool"]),
            artifact_writer=SQLiteStrategyArtifactWriter(ctx["meta_pool"]),
            artifacts_root=tmp_path / "artifacts",
            run_id="bad-config",
            strategy_id="strat-1",
            nav_rows=[{"trade_date": day, "nav": 300.0} for day in days],
            fills=[],
            config_json="[]",
        )
        for run_id in ["lost-start", "lost-end", "lost-middle", "bad-config"]:
            lost = client.get(
                route, params={"baseline_run_id": "full-span", "variant_run_id": run_id}
            )
            assert lost.status_code == 200, lost.text
            result_data = lost.json()["data"]["analysis"]
            assert result_data["comparison_status"] == "incomparable_no_overlap"
            assert result_data["cost_breakdown"] is None
        for name, config in (
            ("usd", '{"currency":"USD"}'),
            ("invalid-ccy", '{"currency": 42}'),
        ):
            _seed_backtest_run(
                run_writer=SQLiteStrategyRunWriter(ctx["meta_pool"]),
                artifact_writer=SQLiteStrategyArtifactWriter(ctx["meta_pool"]),
                artifacts_root=tmp_path / "artifacts",
                run_id=name,
                strategy_id="strat-1",
                nav_rows=[{"trade_date": day, "nav": 300.0} for day in days],
                fills=[],
                config_json=config,
            )
            evidence = (
                tmp_path
                / "artifacts"
                / "backtest-reports"
                / name
                / "backtest_report.json"
            )
            report = json.loads(evidence.read_bytes())
            report["fee_statement"]["currency"] = "CNY"
            evidence.write_text(json.dumps(report), encoding="utf-8")
            mismatch = client.get(
                route, params={"baseline_run_id": "full-span", "variant_run_id": name}
            )
            assert mismatch.status_code == 200, mismatch.text
            assert (
                mismatch.json()["data"]["analysis"]["comparison_status"]
                == "incomparable_no_overlap"
            )
        for run_id, currency in [("run-base", "CNY"), ("run-var", "USD")]:
            file = (
                tmp_path
                / "artifacts"
                / "backtest-reports"
                / run_id
                / "backtest_report.json"
            )
            payload = json.loads(file.read_bytes())
            payload["fee_statement"]["currency"] = currency
            file.write_text(json.dumps(payload), encoding="utf-8")
        conflict = client.get(route, params=identity)
        assert conflict.status_code == 200, conflict.text
        entry = conflict.json()["data"]["analysis"]
        assert entry["comparison_status"] == "incomparable_no_overlap"
        assert "币种" in entry["summary_sentence"]
        assert entry["cost_breakdown"] is None
        payload["fee_statement"]["currency"] = "CNY"
        file.write_text(json.dumps(payload), encoding="utf-8")
        for timestamps, levels in [
            (days[:3], [100.0, 0.0, 100.0]),
            (days[:3], [100.0, None, 100.0]),
            ([days[0], days[0], days[1]], [100.0, 100.0, 100.0]),
            (["broken", days[0], days[1]], [100.0, 100.0, 100.0]),
        ]:
            pl.DataFrame({"trade_date": timestamps, "nav": levels}).write_parquet(
                tmp_path / "artifacts" / "backtest-reports" / "run-base" / "nav.parquet"
            )
            result = client.get(route, params=identity)
            assert result.status_code == 200, result.text
            missing = result.json()["data"]["analysis"]
            assert missing["comparison_status"] == "incomparable_no_overlap"
            assert missing["same_day_return_diff_pp"] is None
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


def test_first_divergence_status_frozen_window_fees_and_units(tmp_path: Path) -> None:
    client, ctx = _make_client(tmp_path)
    root = tmp_path / "artifacts" / "backtest-reports"
    route = "/api/v1/backtests/compare-divergence"
    ids = {"baseline_run_id": "run-base", "variant_run_id": "run-var"}

    def compare() -> dict[str, Any]:
        response = client.get(route, params=ids)
        assert response.status_code == 200, response.text
        return response.json()["data"]["analysis"]

    try:
        data = compare()
        assert data["post_5d_impact_contributors"] == []
        report_file = root / "run-var" / "backtest_report.json"
        report = json.loads(report_file.read_bytes())
        report["fee_statement"]["fills"][0].pop("slippage")
        report_file.write_text(json.dumps(report), encoding="utf-8")
        assert compare()["cost_breakdown"] is None
        report["fee_statement"]["fills"][0]["slippage"] = 0.0
        report_file.write_text(json.dumps(report), encoding="utf-8")
        assert compare()["cost_breakdown"]["variant"]["slippage"] == 10
        path = root / "run-var" / "nav.parquet"
        complete = pl.read_parquet(path)
        report["planned_sessions"] = complete["trade_date"].to_list()
        report_file.write_text(json.dumps(report), encoding="utf-8")
        for shorter in (complete.slice(1), complete.head(4)):
            shorter.write_parquet(path)
            assert compare()["comparison_status"] == "incomparable_no_overlap"
        complete.write_parquet(path)
        assert compare()["first_divergence_date"] == "2026-10-12"
        report_file.unlink()
        assert compare()["comparison_status"] == "incomparable_no_overlap"
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_calendar_distinguishes_missing_account_from_empty_ledger(
    tmp_path: Path,
) -> None:
    client, ctx = _make_client(tmp_path)
    path = "/api/v1/markets/calendar"
    query = {
        "start_date": "2026-12-01",
        "end_date": "2026-12-31",
        "as_of_date": "2026-12-15",
        "phase": "POST_CLOSE",
        "category": "dividend",
        "account_id": "manual-empty",
    }
    filtered = {**query, "holdings_only": "true"}
    try:
        missing = client.get(path, params=filtered).json()["data"]
        assert missing["unavailable_sources"] == ["holdings"]
        assert missing["events"] == []
        assert missing["active_holding_alert_count"] is None
        assert missing["exited_holding_event_count"] is None
        (dividend,) = client.get(path, params=query).json()["data"]["events"]
        assert dividend["holding_alert_status"] == "unknown"
        assert dividend["current_shares"] is None
        assert dividend["estimated_dividend_payout"] is None

        journal = SqliteAccountEventJournal(
            SQLiteClient(ctx["trading_pool"]), ensure_schema=False
        )
        CreateAccountHandler(journal=journal).handle(
            CreateAccountCommand.manual(
                account_id="manual-empty",
                name="Empty Account",
                opened_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        empty = client.get(path, params=filtered).json()["data"]
        assert empty["unavailable_sources"] == []
        assert empty["events"] == []
        assert empty["active_holding_alert_count"] == 0
        assert empty["exited_holding_event_count"] == 0
        combined = client.get(
            path, params={**filtered, "account_id": "ALL_MANUAL"}
        ).json()["data"]
        assert combined["unavailable_sources"] == []
        assert combined["active_holding_alert_count"] == 1
        assert combined["events"][0]["current_shares"] == 500
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
@pytest.mark.parametrize("storage_error", [AccountJournalIntegrityError, OSError])
def test_calendar_source_failures_limit_only_dependent_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, storage_error: type[Exception]
) -> None:
    client, ctx = _make_client(tmp_path)
    path = "/api/v1/markets/calendar"
    query = {
        "start_date": "2026-12-01",
        "end_date": "2026-12-31",
        "as_of_date": "2026-12-15",
        "phase": "POST_CLOSE",
    }
    read = LakeQueryService.query
    reads: list[str] = []

    def fail_unlock(
        lake: LakeQueryService, dataset_key: str, **kwargs: Any
    ) -> pl.DataFrame:
        reads.append(dataset_key)
        if dataset_key == "corp_share_unlock_events":
            raise OSError("disk read failed")
        return read(lake, dataset_key, **kwargs)

    def fail_positions(_journal: object) -> None:
        raise storage_error("positions unavailable")

    try:
        created = client.post(
            path + "/events",
            json={
                "event_date": "2026-12-20",
                "title": "私人日程",
                "category": "personal",
            },
        )
        assert created.status_code == 201, created.text
        private = created.json()["data"]["event_id"]
        # The same as-of date with no source file and with an observed empty
        # partition must not give the same holding assurance.
        missing = client.get(path, params={**query, "category": "earnings"}).json()[
            "data"
        ]
        assert missing["unavailable_sources"] == ["earnings"]
        assert missing["active_holding_alert_count"] is None
        writer = LakePartitionWriter(
            lake_root=tmp_path / "lake",
            catalog_store=LakeCatalogStore(tmp_path / "state"),
        )
        for dataset in (
            "fin_earnings_events",
            "corp_insider_trade_events",
            "corp_share_unlock_events",
            "corp_repurchase_events",
        ):
            writer.write_partition(dataset, empty_lake_frame(dataset))
        with monkeypatch.context() as patch:
            patch.setattr(LakeQueryService, "query", fail_unlock)
            result = client.get(path, params=query)
            assert result.status_code == 200, result.text
            data = result.json()["data"]
            assert data["unavailable_sources"] == ["share_unlock"]
            assert data["active_holding_alert_count"] is None
            assert any(e["event_id"] == private for e in data["events"])
            assert any(
                e["category"] == "dividend" and e["holding_alert_active"]
                for e in data["events"]
            )
            reads.clear()
            only = client.get(
                path, params={**query, "category": "share_unlock"}
            ).json()["data"]
            assert only["unavailable_sources"] == ["share_unlock"]
            assert reads == ["corp_share_unlock_events"]
        with monkeypatch.context() as patch:
            patch.setattr(SqliteAccountEventJournal, "list_accounts", fail_positions)
            limited = client.get(path, params=query).json()["data"]
            assert limited["unavailable_sources"] == ["holdings"]
            assert limited["active_holding_alert_count"] is None
            dividend = next(e for e in limited["events"] if e["category"] == "dividend")
            assert dividend["holding_alert_status"] == "unknown"
            for key in (
                "current_shares",
                "holding_alert_active",
                "estimated_dividend_payout",
            ):
                assert dividend[key] is None
            filtered = client.get(
                path, params={**query, "holdings_only": "true"}
            ).json()["data"]
            assert filtered["unavailable_sources"] == ["holdings"]
            assert not filtered["events"]
        restored = client.get(path, params=query).json()["data"]
        assert restored["unavailable_sources"] == []
        assert restored["active_holding_alert_count"] > 0
        assert any(e["event_id"] == private for e in restored["events"])
        empty = client.get(path, params={**query, "category": "earnings"}).json()[
            "data"
        ]
        assert empty["events"] == []
        assert empty["unavailable_sources"] == []
        assert empty["active_holding_alert_count"] == 0
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_calendar_long_disclosure_requires_same_day_version_and_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, ctx = _make_client(tmp_path)
    path = "/api/v1/markets/calendar"
    query = {
        "start_date": "2027-01-01",
        "end_date": "2027-01-31",
        "as_of_date": "2026-12-15",
        "phase": "POST_CLOSE",
        "category": "share_unlock",
    }
    holder = "甲" * 330000

    extra: list[dict[str, object]] = []

    def read(_lake: object, key: str, **_kwargs: object) -> pl.DataFrame:
        if key != "corp_share_unlock_events":
            return pl.DataFrame()
        common = {
            "instrument_id": 603501,
            "unlock_date": date(2027, 1, 5),
            "event_key": "a",
            "share_type": "首发",
            "holder_name": holder,
            "is_cancelled": False,
        }
        return pl.DataFrame(
            [
                {
                    **common,
                    "ann_date": date(2026, 12, 10),
                    "unlock_shares": 200.0,
                    "superseded_date": date(2026, 12, 15),
                },
                {
                    **common,
                    "ann_date": date(2026, 12, 14),
                    "unlock_shares": 100.0,
                    "superseded_date": date.max,
                },
                *extra,
            ]
        )

    try:
        monkeypatch.setattr(LakeQueryService, "query", read)
        result = client.get(path, params=query)
        assert result.status_code == 200
        assert len(result.content) < 5000
        view = result.json()["data"]
        [event] = view["events"]
        assert event["has_full_summary"]
        assert event["float_share"] == 100.0
        detail = {k: event[k] for k in ("event_id", "event_date", "category")}
        detail.update(view["clock"], lake_generation_id=view["lake_generation_id"])
        full = client.get(path + "/detail", params=detail)
        assert full.status_code == 200, full.text[:160]
        assert full.json()["data"]["summary"] == "首发 · " + holder
        assert full.json()["data"]["unlock_batches"] == []
        holder = "同一持有人"
        extra.append(
            {
                "instrument_id": 603501,
                "unlock_date": date(2027, 1, 5),
                "ann_date": date(2026, 12, 14),
                "holder_name": holder,
                "share_type": "激励",
                "unlock_shares": 55.0,
                "unlock_share_ratio": 0.03,
                "event_key": "a",
                "is_cancelled": False,
                "superseded_date": date.max,
            }
        )
        [combined] = client.get(path, params=query).json()["data"]["events"]
        assert combined["event_id"] == event["event_id"]
        assert combined["float_share"] is None
        assert combined["float_ratio"] is None
        assert combined["estimated_unlock_value_cny"] is None
        assert "待核" in combined["summary"]
        assert "unlock_batches" not in combined
        assert combined["has_full_summary"]
        parts = client.get(path + "/detail", params=detail).json()["data"][
            "unlock_batches"
        ]
        assert {
            item["share_type"]: (item["record_count"], item["float_ratio"])
            for item in parts
        } == {
            "首发": (1, None),
            "激励": (1, 0.03),
        }
        assert len({p["batch_id"] for p in parts}) == 2
        assert all(holder not in str(p) for p in parts)
        # Change just the holder. The separate, independently attributed
        # lots can now be summed, without inventing the missing ratio.
        holder = "另一持有人"
        [independent] = client.get(path, params=query).json()["data"]["events"]
        assert independent["event_id"] == event["event_id"]
        assert independent["float_share"] == 155.0
        assert independent["float_ratio"] is None
        assert (
            client.get(path + "/detail", params=detail).json()["data"]["unlock_batches"]
            == parts
        )
        assert (
            client.get(
                path + "/detail", params={**detail, "event_date": "2027-01-04"}
            ).status_code
            == 404
        )
        assert (
            client.get(
                path + "/detail",
                params={**detail, "lake_generation_id": view["lake_generation_id"] + 1},
            ).status_code
            == 409
        )
        assert (
            client.get(
                path + "/detail",
                params={k: v for k, v in detail.items() if k != "phase"},
            ).status_code
            == 422
        )
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_unlock_revisions_match_calendar_detail_and_instrument_risk(
    tmp_path: Path,
) -> None:
    """A later disclosure replaces its predecessor only from the next open."""
    client, ctx = _make_client(tmp_path)
    dataset = "corp_share_unlock_events"
    day = date(2026, 12, 18)
    # Friday and Saturday announcements become visible on the same Monday.
    rows = pl.DataFrame(
        {
            "instrument_id": [603501] * 4,
            "unlock_date": [day] * 4,
            "ann_date": [date(2026, 12, d) for d in (11, 12, 14, 15)],
            "holder_name": ["甲"] * 4,
            "share_type": ["首发"] * 4,
            "unlock_shares": [99.0, 75.0, 50.0, 0.0],
            "unlock_share_ratio": [0.08, 0.035714, 0.035714, 0.0],
            "is_cancelled": [False, False, False, True],
        }
    )
    try:
        ctx["writer"].write_partition(
            dataset,
            enrich_event_lifecycle_columns(
                dataset, rows, reference_store=ctx["reference"]
            ),
        )
        calendar = "/api/v1/markets/calendar"
        risk = "/api/v1/instruments/603501/risk-profile"
        generations = set()
        previous: dict[str, str] = {}
        for d, shares in ((14, 75), (15, 50), (16, None)):
            clock = {"as_of_date": f"2026-12-{d}", "phase": "PRE_OPEN"}
            profile = client.get(risk, params=clock).json()["data"]
            month = client.get(
                calendar,
                params={
                    **clock,
                    "category": "share_unlock",
                    "start_date": "2026-12-01",
                    "end_date": "2026-12-31",
                },
            ).json()["data"]
            generations.add(month["lake_generation_id"])
            flags = profile["risk_flags"]
            assert "LARGE_SHARE_UNLOCK" not in flags
            if shares is None:
                assert month["events"] == profile["share_float_events"] == []
                assert "SHARE_UNLOCK" not in flags
                withdrawn = client.get(
                    calendar + "/detail",
                    params={
                        **clock,
                        "lake_generation_id": month["lake_generation_id"],
                        **previous,
                    },
                )
                assert withdrawn.status_code == 404, withdrawn.text
                continue
            [event] = month["events"]
            [mine] = profile["share_float_events"]
            assert event["float_share"] == mine["float_share"] == shares
            assert event["float_ratio"] == mine["float_ratio"] == 0.035714
            assert event["estimated_unlock_value_cny"] is None
            assert "SHARE_UNLOCK" in flags
            assert event["holding_alert_active"]
            assert event["importance"] == "high"
            previous = {k: event[k] for k in ("event_id", "event_date", "category")}
            detail = client.get(
                calendar + "/detail",
                params={
                    **clock,
                    "lake_generation_id": month["lake_generation_id"],
                    **previous,
                },
            ).json()["data"]
            assert detail["summary"] == event["summary"]
            assert detail["unlock_batches"] == []
        assert len(generations) == 1
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    ("ratio", "large"), [(0.049999, False), (0.05, True), (0.050001, True)]
)
def test_unlock_threshold_is_per_day_and_includes_separate_share_types(
    tmp_path: Path, ratio: float, large: bool
) -> None:
    client, ctx = _make_client(tmp_path)
    dataset = "corp_share_unlock_events"
    d = date(2026, 12, 18)
    rows = pl.DataFrame(
        {
            "instrument_id": [688981] * 4,
            "unlock_date": [d] * 3 + [date(2026, 12, 21)],
            "ann_date": [
                date(2026, 12, 11),
                date(2026, 12, 14),
                date(2026, 12, 14),
                date(2026, 12, 15),
            ],
            # Keep three independently attributed lots for the threshold
            # boundary. Same-holder overlap is exercised on both sides of withdrawal.
            "holder_name": ["甲", "丁", "乙", "丙"],
            "share_type": ["首发", "激励", "激励", "首发"],
            "unlock_shares": [10.0, 15.0, 25.0, 100.0],
            "unlock_share_ratio": [0.01, 0.02, ratio - 0.03, 0.06],
        }
    )
    try:
        writer = ctx["writer"]
        writer.write_partition(
            "eq_bar_daily",
            pl.DataFrame(
                {
                    "instrument_id": [688981] * 2,
                    "trade_date": [date(2026, 12, 14), date(2026, 12, 15)],
                    "open": [10.0, 11.0],
                    "close": [10.0, 11.0],
                    "pre_close": [10.0, 10.0],
                    "low": [10.0, 11.0],
                    "high": [10.0, 11.0],
                    "volume": [1000.0] * 2,
                    "amount": [10000.0, 11000.0],
                    "up_limit": [11.0] * 2,
                    "down_limit": [9.0] * 2,
                    "limit_rule": ["10pct"] * 2,
                    "is_suspended": [False] * 2,
                    "adj_status": ["OK"] * 2,
                    "adj_factor": [1.0] * 2,
                }
            ),
            partition_key="2026",
        )
        writer.write_partition(
            dataset,
            enrich_event_lifecycle_columns(
                dataset, rows, reference_store=ctx["reference"]
            ),
        )
        risk = "/api/v1/instruments/688981/risk-profile"
        calendar = "/api/v1/markets/calendar"
        clock = {"as_of_date": "2026-12-15", "phase": "PRE_OPEN"}
        profile = client.get(risk, params=clock).json()["data"]
        month = client.get(
            calendar,
            params={
                **clock,
                "category": "share_unlock",
                "start_date": "2026-12-01",
                "end_date": "2026-12-31",
            },
        ).json()["data"]
        [event] = month["events"]
        [mine] = profile["share_float_events"]
        assert event["float_share"] == mine["float_share"] == 50
        assert event["float_ratio"] == mine["float_ratio"] == ratio
        assert profile["latest_trade_date"] == "2026-12-14"
        assert event["estimated_unlock_value_cny"] == 500
        display = {0.049999: "4.9999%", 0.05: "5.00%", 0.050001: "5.0001%"}
        assert display[ratio] in event["summary"]
        assert ("LARGE_SHARE_UNLOCK" in profile["risk_flags"]) is large
        assert (event["importance"] == "high") is large
        detail = client.get(
            calendar + "/detail",
            params={
                **clock,
                "lake_generation_id": month["lake_generation_id"],
                **{k: event[k] for k in ("event_id", "event_date", "category")},
            },
        ).json()["data"]
        assert detail["summary"] == event["summary"]
        assert [b["record_count"] for b in detail["unlock_batches"]] == [1, 2]
        later = client.get(risk, params={**clock, "as_of_date": "2026-12-16"}).json()[
            "data"
        ]
        assert [e["float_ratio"] for e in later["share_float_events"]] == [ratio, 0.06]
        assert "LARGE_SHARE_UNLOCK" in later["risk_flags"]
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_unlock_same_generation_swap_cannot_change_alerts_or_detail(
    tmp_path: Path,
) -> None:
    client, ctx = _make_client(tmp_path)
    dataset = "corp_share_unlock_events"
    calendar = "/api/v1/markets/calendar"
    risk = "/api/v1/instruments/603501/risk-profile"
    clock = {"as_of_date": "2026-12-15", "phase": "PRE_OPEN"}
    params = {
        **clock,
        "category": "share_unlock",
        "start_date": "2026-12-01",
        "end_date": "2026-12-31",
    }
    rows = pl.DataFrame(
        {
            "instrument_id": [603501],
            "unlock_date": [date(2026, 12, 18)],
            "ann_date": [date(2026, 12, 14)],
            "holder_name": ["甲"],
            "share_type": ["首发"],
            "unlock_shares": [50.0],
            "unlock_share_ratio": [0.025],
            "is_cancelled": [False],
        }
    )
    try:
        receipt = ctx["writer"].write_partition(
            dataset,
            enrich_event_lifecycle_columns(
                dataset, rows, reference_store=ctx["reference"]
            ),
        )
        month = client.get(calendar, params=params).json()["data"]
        [event] = month["events"]
        assert event["float_share"] == 50
        assert event["holding_alert_active"]
        detail = {
            **clock,
            "lake_generation_id": month["lake_generation_id"],
            **{k: event[k] for k in ("event_id", "event_date", "category")},
        }
        original = receipt.path.read_bytes()
        replacement = tmp_path / "substitution.parquet"
        pl.read_parquet(receipt.path).with_columns(
            pl.lit(5000.0).alias("unlock_shares")
        ).write_parquet(replacement, metadata=build_parquet_lineage_metadata(dataset))
        replacement.replace(receipt.path)
        for url, request in (
            (calendar, params),
            (calendar + "/detail", detail),
            (risk, clock),
        ):
            response = client.get(url, params=request)
            assert response.status_code == 422, response.text
            assert response.json()["error_code"] == "LAKE_ALIGNMENT_CONTRACT_ERROR"
        receipt.path.write_bytes(original)
        restored = client.get(calendar, params=params).json()["data"]
        assert restored["events"] == month["events"]
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    ("second_type", "second_holder", "second_qty", "first_ratio", "second_ratio"),
    [
        ("战略配售", "甲", 4_290_000, 0.025, 0.025),
        ("战略配售", "甲", 4_289_999, 0.025, 0.025),
        ("激励", "甲", 6_435_000, 0.02, 0.03),
        ("首发", "更名后", 4_290_000, 0.025, 0.025),
        ("战略配售", "乙", 78_581_985, 0.025, 0.99),
        ("战略配售", "乙", 78_581_985, None, 1.01),
    ],
)
def test_unlock_overlap_withholds_totals_until_withdrawal(
    tmp_path: Path,
    second_type: str,
    second_holder: str,
    second_qty: int,
    first_ratio: float | None,
    second_ratio: float,
) -> None:
    """Do not publish disputed totals, including partial ratios above 100%."""
    client, ctx = _make_client(tmp_path)
    dataset = "corp_share_unlock_events"
    rows = pl.DataFrame(
        {
            "instrument_id": [603501] * 3,
            "unlock_date": [date(2026, 12, 18)] * 3,
            "ann_date": [date(2026, 12, d) for d in (11, 14, 15)],
            "holder_name": ["甲", second_holder, second_holder],
            "share_type": ["首发", second_type, second_type],
            "unlock_shares": [4_290_000, second_qty, 0],
            "unlock_share_ratio": [first_ratio, second_ratio, 0.0],
            "is_cancelled": [False, False, True],
        }
    )
    try:
        ctx["writer"].write_partition(
            dataset,
            enrich_event_lifecycle_columns(
                dataset, rows, reference_store=ctx["reference"]
            ),
        )
        calendar = "/api/v1/markets/calendar"
        for d in (14, 15, 16):
            clock = {"as_of_date": f"2026-12-{d}", "phase": "PRE_OPEN"}
            month = client.get(
                calendar,
                params={
                    **clock,
                    "category": "share_unlock",
                    "start_date": "2026-12-01",
                    "end_date": "2026-12-31",
                    "holdings_only": True,
                },
            ).json()["data"]
            [event] = month["events"]
            detail = client.get(
                calendar + "/detail",
                params={
                    **clock,
                    "lake_generation_id": month["lake_generation_id"],
                    **{k: event[k] for k in ("event_id", "event_date", "category")},
                },
            ).json()["data"]
            risk = client.get(
                "/api/v1/instruments/603501/risk-profile", params=clock
            ).json()["data"]
            [mine] = risk["share_float_events"]
            assert event["holding_alert_active"]
            assert "SHARE_UNLOCK" in risk["risk_flags"]
            assert "LARGE_SHARE_UNLOCK" not in risk["risk_flags"]
            assert (
                event["float_share"]
                == mine["float_share"]
                == (None if d == 15 else 4_290_000)
            )
            assert (
                event["float_ratio"]
                == mine["float_ratio"]
                == (None if d == 15 else first_ratio)
            )
            if d == 15:
                assert event["estimated_unlock_value_cny"] is None
                assert "待核" in event["summary"] == detail["summary"]
                assert [b["record_count"] for b in detail["unlock_batches"]] == [1, 1]
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()
