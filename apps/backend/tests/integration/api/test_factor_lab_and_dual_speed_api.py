"""Real HTTP tests for Factor Lab, Dual-Speed Backtest, Trades trade_date & Judgment."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_analysis.storage.sqlite.research import (
    SQLiteResearchJudgmentStore,
    SqliteResearchWorkspaceStore,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
)
from ditto_application.processes.research.factor_lab import (
    FactorLabApplicationService,
)
from ditto_application.processes.research.record_research_judgment import (
    RecordResearchJudgment,
)
from ditto_application.processes.research.workspace import (
    ResearchWorkspaceService,
)
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_application.queries.backtest_trade import (
    BacktestTradeQueryFacade,
    TradeRecord,
)
from ditto_application.queries.research_judgments import ResearchJudgmentQueryService
from ditto_apps.api.routes.backtest_dual_speed_routes import (
    router as dual_speed_router,
)
from ditto_apps.api.routes.backtest_query_routes import (
    router as backtest_query_router,
)
from ditto_apps.api.routes.factor_lab_routes import router as factor_lab_router
from ditto_apps.api.routes.research_judgment_routes import (
    router as judgment_router,
)
from ditto_apps.api.routes.research_workspace import (
    router as research_workspace_router,
)
from ditto_apps.middleware import configure_exception_handlers
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_features.panel.combiner import FactorCombinerService
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_features.panel.pipeline import FactorLabService
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from ditto_strategy.storage.sqlite.trial_counter import SQLiteStrategyTrialCounterStore
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _seed_synthetic_lake(
    root: Path,
) -> tuple[LakeQueryService, ReferenceStore, LakeCatalogStore]:
    """Create a real temporary Lake v2 Parquet + ReferenceStore + LakeCatalogStore."""
    lake_dir = root / "lake"
    ref_store = ReferenceStore(root)
    cat_store = LakeCatalogStore(root)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_dir)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)

    # 80 trading days in 2024
    days: list[date] = []
    cur = date(2024, 1, 2)
    while len(days) < 80:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])

    n_inst = 8
    masters: list[InstrumentMasterRow] = []
    for i in range(1, n_inst + 1):
        masters.append(
            InstrumentMasterRow(
                instrument_id=i,
                vendor_code=f"60000{i}.SH",
                ticker=f"60000{i}",
                name=f"Stock{i}",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2020, 1, 1),
                is_active=True,
            )
        )
    ref_store.upsert_instruments(masters)

    rng = np.random.default_rng(2024)
    eq_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []
    for i in range(1, n_inst + 1):
        price = 10.0 + i * 2.0
        drift = 0.0005 * (i - 4)
        for d in days:
            ret = drift + float(rng.normal(0.0, 0.015))
            pre_close = price
            close = max(1.0, pre_close * (1.0 + ret))
            open_p = pre_close * (1.0 + float(rng.normal(0.0, 0.004)))
            high = max(open_p, close) * 1.01
            low = min(open_p, close) * 0.99
            vol = 2_000_000.0
            amt = close * vol
            eq_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "open": open_p,
                    "high": high,
                    "low": low,
                    "close": close,
                    "pre_close": pre_close,
                    "volume": vol,
                    "amount": amt,
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                    "limit_rule": "10pct",
                    "up_limit": round(pre_close * 1.10, 2),
                    "down_limit": round(pre_close * 0.90, 2),
                    "is_suspended": False,
                }
            )
            price = close
        ind_rows.append(
            {
                "taxonomy": "sw_2021",
                "instrument_id": i,
                "l1_code": "SW_TECH" if i <= 4 else "SW_FIN",
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": date(9999, 12, 31),
                "available_date": date(2020, 1, 1),
            }
        )

    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(eq_rows),
        partition_key="2024",
    )
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(ind_rows),
    )
    return lake_query, ref_store, cat_store


class _NullStrategyReader:
    def get(self, strategy_id: str, *, version: int | None = None) -> None:
        del strategy_id, version


def _build_test_app(
    tmp_path: Path,
) -> tuple[FastAPI, SQLitePool, SQLiteStrategyTrialCounterStore]:
    lake_query, ref_store, cat_store = _seed_synthetic_lake(tmp_path)
    panel_builder = FactorPanelBuilder(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
    )
    factor_lab = FactorLabService(panel_builder=panel_builder)
    factor_combiner = FactorCombinerService(panel_builder=panel_builder)
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    trial_counter_store = SQLiteStrategyTrialCounterStore(pool)
    trial_counter_store.init_schema()
    dual_speed = DualSpeedBacktestService(
        panel_builder=panel_builder,
        trial_counter_store=trial_counter_store,
    )

    client = SQLiteClient(pool)
    judgment_store = SQLiteResearchJudgmentStore(client)
    judgment_store.init_schema()
    workspace_store = SqliteResearchWorkspaceStore(client, ensure_schema=True)
    research_workspace = ResearchWorkspaceService(
        research_store=workspace_store,
        factor_lab=factor_lab,
        lake_query=lake_query,
        catalog_store=cat_store,
    )
    record_judgment = RecordResearchJudgment(
        recorder=judgment_store,
        clock=lambda: datetime(2026, 12, 12, 12, 0, tzinfo=UTC),
        strategy_version_reader=_NullStrategyReader(),
    )
    judgment_query = ResearchJudgmentQueryService(judgment_store)

    # Seed one persisted backtest artifact with fee_statement.fills for trade_date test
    artifact_writer = SQLiteStrategyArtifactWriter(pool)
    artifact_writer.init_schema()
    artifact_reader = SQLiteStrategyArtifactReader(pool)
    artifact_svc = StrategyArtifactService(artifact_reader, artifact_writer)
    report_dir = tmp_path / "artifacts" / "run-pin-1"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_payload = {
        "run_id": "run-pin-1",
        "fee_statement": {
            "currency": "CNY",
            "policy": "a_share_standard",
            "rules_observed_at": "2024-03-01",
            "source_ref": "test",
            "final_cash": 500000.0,
            "fills": [
                {
                    "fill_id": "f-1",
                    "order_id": "o-1",
                    "instrument_id": 1,
                    "symbol": "600001.SH",
                    "trade_date": "2024-03-04",
                    "direction": "buy",
                    "quantity": 1000,
                    "price": 12.5,
                    "commission": 5.0,
                    "stamp_duty": 0.0,
                    "transfer_fee": 0.125,
                    "slippage": 2.5,
                    "total_fee": 5.125,
                },
                {
                    "fill_id": "f-2",
                    "order_id": "o-2",
                    "instrument_id": 2,
                    "symbol": "600002.SH",
                    "trade_date": "2024-03-05",
                    "direction": "sell",
                    "quantity": 500,
                    "price": 15.0,
                    "commission": 5.0,
                    "stamp_duty": 3.75,
                    "transfer_fee": 0.075,
                    "slippage": 1.2,
                    "total_fee": 8.825,
                },
            ],
        },
    }
    report_path = report_dir / "backtest_report.json"
    report_path.write_bytes(
        json.dumps(report_payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    )
    artifact_svc.save_artifact(
        StrategyArtifactRecord(
            artifact_id="run-pin-1:backtest_report",
            strategy_id="strat-1",
            run_id="run-pin-1",
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=str(report_dir),
            metadata={"run_id": "run-pin-1"},
            created_at="2024-03-06T00:00:00Z",
        )
    )
    trade_facade = BacktestTradeQueryFacade(artifact_service=artifact_svc)

    class _MinimalBacktestFacade(BacktestQueryFacade):
        def __init__(self) -> None:
            pass

        def get_trades(
            self,
            run_id: str,
            *,
            start_date: str | None = None,
            end_date: str | None = None,
            trade_date: str | None = None,
            limit: int | None = None,
            offset: int = 0,
        ) -> list[TradeRecord]:
            return trade_facade.query_trades(
                run_id=run_id,
                start_date=start_date,
                end_date=end_date,
                trade_date=trade_date,
                limit=limit,
                offset=offset,
            )

    class _Provider(Provider):
        scope = Scope.APP

        @provide
        def provide_factor_lab_app(self) -> FactorLabApplicationService:
            return FactorLabApplicationService(
                factor_lab=factor_lab,
                factor_combiner=factor_combiner,
            )

        @provide
        def provide_factor_lab(self) -> FactorLabService:
            return factor_lab

        @provide
        def provide_combiner(self) -> FactorCombinerService:
            return factor_combiner

        @provide
        def provide_dual_speed(self) -> DualSpeedBacktestService:
            return dual_speed

        @provide
        def provide_record_judgment(self) -> RecordResearchJudgment:
            return record_judgment

        @provide
        def provide_query_judgment(self) -> ResearchJudgmentQueryService:
            return judgment_query

        @provide
        def provide_backtest_query(self) -> BacktestQueryFacade:
            return _MinimalBacktestFacade()

        @provide
        def provide_research_workspace(self) -> ResearchWorkspaceService:
            return research_workspace

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(factor_lab_router, prefix="/api/v1")
    app.include_router(dual_speed_router, prefix="/api/v1")
    app.include_router(backtest_query_router, prefix="/api/v1/backtests")
    app.include_router(judgment_router, prefix="/api/v1")
    app.include_router(research_workspace_router, prefix="/api/v1")
    container = make_async_container(_Provider())
    setup_dishka(container, app)
    return app, pool, trial_counter_store


def test_factor_lab_endpoints_end_to_end(tmp_path: Path) -> None:
    app, pool, _store = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            # 1. Schema dictionary & presets
            r_schema = client.get("/api/v1/research/factors/schema-dictionary")
            assert r_schema.status_code == 200
            schema_data = r_schema.json()["data"]
            assert any(f["name"] == "eq.close" for f in schema_data["fields"])
            assert any(o["name"] == "ts_slope" for o in schema_data["operators"])

            r_presets = client.get("/api/v1/research/factors/presets")
            assert r_presets.status_code == 200
            assert len(r_presets.json()["data"]) >= 3

            # 2. Factor evaluate (in-memory Polars + practical diagnostics)
            r_eval = client.post(
                "/api/v1/research/factors/evaluate",
                json={
                    "expression": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "asset_class": "stock",
                    "holding_period": 5,
                    "n_quantiles": 4,
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_eval.status_code == 200, r_eval.text
            eval_data = r_eval.json()["data"]
            assert eval_data["n_dates"] > 0
            assert len(eval_data["quantiles"]) == 4

            # 3. Correlation matrix & multi-factor combine (Drop-One)
            factors = [
                {"name": "mom5", "expression": "ts_pct_change(eq.close, 5)"},
                {"name": "mom10", "expression": "ts_pct_change(eq.close, 10)"},
            ]
            r_corr = client.post(
                "/api/v1/research/factors/correlation-matrix",
                json={
                    "factors": factors,
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_corr.status_code == 200, r_corr.text
            assert r_corr.json()["data"]["factor_names"] == ["mom5", "mom10"]

            r_comb = client.post(
                "/api/v1/research/factors/combine",
                json={
                    "factors": factors,
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "method": "equal_weight",
                    "n_quantiles": 4,
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_comb.status_code == 200, r_comb.text
            comb_data = r_comb.json()["data"]
            assert len(comb_data["drop_one"]) == 2
            assert comb_data["block2_draft"]["combine_method"] == "equal_weight"

            # Regression #17: duplicate/reserved names -> 422 FACTOR_VALIDATION_ERROR
            r_dup = client.post(
                "/api/v1/research/factors/combine",
                json={
                    "factors": [
                        {"name": "dup", "expression": "eq.close"},
                        {"name": "dup", "expression": "eq.volume"},
                    ],
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                },
            )
            assert r_dup.status_code == 422
            assert r_dup.json()["error_code"] == "FACTOR_VALIDATION_ERROR"

            # Regression #11: let-binding presets compile cleanly in combine draft
            r_let = client.post(
                "/api/v1/research/factors/combine",
                json={
                    "factors": [
                        {
                            "name": "slope1",
                            "expression": "lp = log(eq.close); ts_slope(lp, 5)",
                        },
                        {
                            "name": "slope2",
                            "expression": "lp = log(eq.close); ts_slope(lp, 10)",
                        },
                    ],
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_let.status_code == 200, r_let.text
            assert (
                "f0_lp ="
                in r_let.json()["data"]["block2_draft"]["composite_expression"]
            )
    finally:
        pool.close_all()


def test_dual_speed_backtest_and_judgment_endpoints_end_to_end(tmp_path: Path) -> None:
    app, pool, _store = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            # 1. Classic recipes
            r_recipes = client.get("/api/v1/backtests/recipes")
            assert r_recipes.status_code == 200
            assert len(r_recipes.json()["data"]) == 3

            # 2. Fast screen + cumulative trial counter + DSR
            r_fast = client.post(
                "/api/v1/backtests/fast-screen",
                json={
                    "expression": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "strategy_family": "test_mom_family",
                    "top_k": 3,
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_fast.status_code == 200, r_fast.text
            fast_data = r_fast.json()["data"]
            assert fast_data["trial_count"] == 1
            assert 0.0 <= fast_data["dsr"]["deflated_sharpe_prob"] <= 1.0
            assert len(fast_data["nav_series"]) > 10

            # 3. 2D parameter sweep (2x2) increments trial_count from 1 -> 5 + PBO
            r_sweep = client.post(
                "/api/v1/backtests/parameter-sweep",
                json={
                    "expression_template": "ts_pct_change(eq.close, {win})",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "param_x_name": "win",
                    "param_x_values": [5, 10],
                    "param_y_name": "top_k",
                    "param_y_values": [2, 4],
                    "strategy_family": "test_mom_family",
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_sweep.status_code == 200, r_sweep.text
            sweep_data = r_sweep.json()["data"]
            assert sweep_data["trial_count"] == 5
            assert len(sweep_data["cells"]) == 4
            assert sweep_data["pbo"] is not None

            # 4. Walk-Forward with Purge/Embargo (short horizon, zero 96m hard gate)
            r_wf = client.post(
                "/api/v1/backtests/walk-forward",
                json={
                    "expression_template": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-01-15",
                    "end_date": "2024-04-25",
                    "param_name": "top_k",
                    "param_values": [2, 4],
                    "train_days": 30,
                    "test_days": 12,
                    "purge_days": 2,
                    "embargo_days": 2,
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_wf.status_code == 200, r_wf.text
            assert len(r_wf.json()["data"]["folds"]) >= 2

            # 5. Capacity curve across 3 capital tiers
            r_cap = client.post(
                "/api/v1/backtests/capacity-curve",
                json={
                    "expression": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "top_k": 3,
                    "capital_levels": [500000.0, 5000000.0, 20000000.0],
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_cap.status_code == 200, r_cap.text
            assert len(r_cap.json()["data"]["points"]) == 3

            # 6. Trades pinned-date itemized fee query
            r_trades = client.get(
                "/api/v1/backtests/runs/run-pin-1/trades",
                params={"trade_date": "2024-03-04"},
            )
            assert r_trades.status_code == 200, r_trades.text
            trades_data = r_trades.json()["data"]
            assert len(trades_data) == 1
            assert trades_data[0]["symbol"] == "600001.SH"
            assert trades_data[0]["commission"] == 5.0
            assert trades_data[0]["transfer_fee"] == 0.125
            assert trades_data[0]["slippage"] == 2.5

            # 7. ResearchJudgment interval + pinned_date roundtrip via HTTP
            r_j1 = client.post(
                "/api/v1/research/judgments",
                json={
                    "run_ids": ["run-base", "run-var"],
                    "judgment": "Variant outperformed during Q1",
                    "baseline_run_id": "run-base",
                    "variant_run_id": "run-var",
                    "selected_start_date": "2024-01-02",
                    "selected_end_date": "2024-03-29",
                    "pinned_date": "2024-02-19",
                },
            )
            assert r_j1.status_code == 201, r_j1.text
            j1 = r_j1.json()["data"]
            assert j1["selected_start_date"] == "2024-01-02"
            assert j1["pinned_date"] == "2024-02-19"

            r_get_j1 = client.get(f"/api/v1/research/judgments/{j1['judgment_id']}")
            assert r_get_j1.status_code == 200
            assert r_get_j1.json()["data"]["pinned_date"] == "2024-02-19"
    finally:
        pool.close_all()


def test_dual_speed_wf_overlap_and_config_sweep_axes(tmp_path: Path) -> None:
    """Regressions #20 & #21: overlapping WF OOS dedup & config sweep axes."""
    app, pool, store = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            r_wf_overlap = client.post(
                "/api/v1/backtests/walk-forward",
                json={
                    "expression_template": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-01-15",
                    "end_date": "2024-04-25",
                    "strategy_family": "wf_overlap_family",
                    "param_name": "top_k",
                    "param_values": [2, 4],
                    "train_days": 20,
                    "test_days": 15,
                    "step_days": 5,
                    "purge_days": 0,
                    "embargo_days": 0,
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_wf_overlap.status_code == 200, r_wf_overlap.text
            wf_data = r_wf_overlap.json()["data"]
            assert len(wf_data["folds"]) >= 3
            # Deduplicated OOS observations cannot exceed unique window sessions
            assert wf_data["dsr"]["n_observations"] <= 60
            counter = store.get_strategy_trial_counter("wf_overlap_family")
            assert counter is not None
            # Meta-strategy independent counting: 1 WF design = 1 trial (not F*P)
            assert counter.trial_count == 1
            assert len(counter.sharpe_samples) == 1

            # Parameter sweep applies rebalance_days and max_adv_participation
            r_sweep_cfg = client.post(
                "/api/v1/backtests/parameter-sweep",
                json={
                    "expression_template": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "strategy_family": "cfg_axis_family",
                    "param_x_name": "rebalance_days",
                    "param_x_values": [1, 15],
                    "param_y_name": "max_adv_participation",
                    "param_y_values": [0.001, 0.5],
                    "rebalance_freq": "daily",
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_sweep_cfg.status_code == 200, r_sweep_cfg.text
            cfg_cells = r_sweep_cfg.json()["data"]["cells"]
            assert len(cfg_cells) == 4
            assert len({round(c["total_turnover"], 6) for c in cfg_cells}) > 1
    finally:
        pool.close_all()


def test_walk_forward_zero_fold_honesty_and_dsr_trial_dedup(tmp_path: Path) -> None:
    """0-fold WF reports insufficient_window; identical reruns do not inflate N."""
    app, pool, store = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            # 1. Walk-Forward with required 304d > ~75d -> 0-fold insufficient_window
            r_wf_short = client.post(
                "/api/v1/backtests/walk-forward",
                json={
                    "expression_template": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "strategy_family": "wf_short_family",
                    "param_name": "top_k",
                    "param_values": [2, 4],
                    "train_days": 244,
                    "test_days": 60,
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_wf_short.status_code == 200, r_wf_short.text
            wf_short = r_wf_short.json()["data"]
            assert wf_short["folds"] == []
            assert wf_short["verification_status"] == "insufficient_window"
            assert wf_short["required_min_days"] == 304
            assert wf_short["observed_days"] is not None
            assert 0 < wf_short["observed_days"] < 304
            assert store.get_strategy_trial_counter("wf_short_family") is None

            # 2. Identical fast-screen re-run does not spuriously inflate N
            payload = {
                "expression": "ts_pct_change(eq.close, 5)",
                "start_date": "2024-02-01",
                "end_date": "2024-04-20",
                "strategy_family": "dedup_family",
                "top_k": 3,
                "mask": {"min_listing_days": 0, "min_adv_20d": 0},
            }
            r1 = client.post("/api/v1/backtests/fast-screen", json=payload)
            assert r1.status_code == 200, r1.text
            d1 = r1.json()["data"]
            assert d1["trial_count"] == 1
            assert d1["trial_incremented"] is True
            assert d1["trial_note"]
            assert d1["dsr"]["trial_incremented"] is True

            r2 = client.post("/api/v1/backtests/fast-screen", json=payload)
            assert r2.status_code == 200, r2.text
            d2 = r2.json()["data"]
            assert d2["trial_count"] == 1
            assert d2["trial_incremented"] is False
            assert d2["trial_note"]
            assert d2["dsr"]["trial_incremented"] is False

            # Changing a parameter (new hypothesis) increments N -> 2
            payload_v2 = {**payload, "top_k": 5}
            r3 = client.post("/api/v1/backtests/fast-screen", json=payload_v2)
            assert r3.status_code == 200, r3.text
            d3 = r3.json()["data"]
            assert d3["trial_count"] == 2
            assert d3["trial_incremented"] is True
    finally:
        pool.close_all()


def test_factor_evaluate_and_ablation_single_source_first_month_and_dynamic_quantiles(
    tmp_path: Path,
) -> None:
    """E4: month-0 top-quantile returns start at base 1.0 and follow n_quantiles."""
    from ditto_application.processes.research.factor_lab import (
        compute_monthly_top_quantile_returns,
    )
    from ditto_application.processes.research.workspace import (
        _derive_monthly_points_from_diagnostics,
    )
    from ditto_features.evaluation.practical_diagnostics import (
        MonthlyICPoint,
        PracticalFactorDiagnostics,
        QuantilePerformance,
    )

    # 1. Pure single-source equivalence across n_quantiles=5 and n_quantiles=10
    dates = ("2025-11-03", "2025-11-28", "2025-12-01", "2025-12-31")
    q_nav_10: dict[int, tuple[float | None, ...]] = {
        q: (1.0, 1.0 + q * 0.01, 1.0 + q * 0.01, 1.0 + q * 0.02) for q in range(1, 11)
    }
    diag_10 = PracticalFactorDiagnostics(
        n_dates=4,
        avg_cross_section=100.0,
        mean_rank_ic=0.05,
        ic_std=0.02,
        ic_ir=1.0,
        ic_t_stat=2.0,
        ic_win_rate=0.75,
        mean_pearson_ic=0.04,
        long_only_top_annual_return=0.2,
        long_only_excess_annual=0.1,
        long_only_net_excess_annual=0.09,
        long_only_excess_sharpe=1.2,
        avg_top_turnover=0.1,
        monotonicity=0.9,
        quantiles=tuple(
            QuantilePerformance(
                quantile=q,
                annual_return=0.01 * q,
                mean_period_return=0.001,
                avg_count=10,
            )
            for q in range(1, 11)
        ),
        dates=dates,
        ic_series=(),
        monthly_ic=(
            MonthlyICPoint(year=2025, month=11, mean_ic=0.04, days=2),
            MonthlyICPoint(year=2025, month=12, mean_ic=0.06, days=2),
        ),
        quantile_nav=q_nav_10,
        long_only_excess_nav=(1.0, 1.0, 1.0, 1.0),
        long_only_net_excess_nav=(1.0, 1.0, 1.0, 1.0),
        horizon_decay=(),
        rank_autocorrelation=(),
        regime_ic=(),
        latest_date="2025-12-31",
        top_holdings=(),
        bottom_holdings=(),
        industry_deviations=(),
        mcap_deviations=(),
        holding_period=5,
        decay_horizons=(1, 5),
        fama_macbeth=None,
        annual_ic_matrix=(),
    )
    eval_top = compute_monthly_top_quantile_returns(
        diag_10.dates, diag_10.quantile_nav, n_quantiles=10
    )
    ws_pts = _derive_monthly_points_from_diagnostics(diag_10)
    assert eval_top.second_top_quantile == 9
    assert eval_top.top_quantile == 10
    assert [p.month for p in ws_pts] == ["2025-11", "2025-12"]
    assert ws_pts[0].q4_return == eval_top.second_top_by_month["2025-11"] == 0.09
    assert ws_pts[0].q5_return == eval_top.top_by_month["2025-11"] == 0.10
    assert ws_pts[1].q4_return == eval_top.second_top_by_month["2025-12"]
    assert ws_pts[1].q5_return == eval_top.top_by_month["2025-12"]

    # Edge cases: length mismatch returns {}, gap month skipped, prev_nav<=0 omitted
    mismatch = compute_monthly_top_quantile_returns(
        ["2025-11-28", "2025-12-31"], {5: [1.05]}, n_quantiles=5
    )
    assert mismatch.top_by_month == {}
    non_pos = compute_monthly_top_quantile_returns(
        ["2025-11-28", "2025-12-31"], {5: [0.0, 1.1]}, n_quantiles=5
    )
    assert "2025-12" not in non_pos.top_by_month

    # 2. HTTP /api/v1/research/factors/evaluate returns non-null month-0 q4/q5 returns
    app, pool, _ = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            r_eval = client.post(
                "/api/v1/research/factors/evaluate",
                json={
                    "expression": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "n_quantiles": 5,
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_eval.status_code == 200, r_eval.text
            monthly = r_eval.json()["data"]["monthly_ic"]
            assert len(monthly) >= 2
            assert all(m["rule_version"] == "regime_rule_v1" for m in monthly)
            assert monthly[0]["q4_return"] is not None
            assert monthly[0]["q5_return"] is not None

            r_eval_4 = client.post(
                "/api/v1/research/factors/evaluate",
                json={
                    "expression": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "n_quantiles": 4,
                    "mask": {"min_listing_days": 0, "min_adv_20d": 0},
                },
            )
            assert r_eval_4.status_code == 200, r_eval_4.text
            m4 = r_eval_4.json()["data"]["monthly_ic"]
            assert len(m4) >= 1
            # For n_quantiles=4, top-2 are Q3/Q4 (never silently None from hardcoded Q5)
            assert m4[0]["q4_return"] is not None
            assert m4[0]["q5_return"] is not None

            # 3. Real HTTP parity: /evaluate vs /concentration-ablation (n_quantiles=5)
            r_eval_def = client.post(
                "/api/v1/research/factors/evaluate",
                json={
                    "expression": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "n_quantiles": 5,
                },
            )
            assert r_eval_def.status_code == 200, r_eval_def.text
            eval_monthly = r_eval_def.json()["data"]["monthly_ic"]
            assert eval_monthly[0]["q5_return"] is not None
            r_ablate = client.post(
                "/api/v1/research/factors/concentration-ablation",
                json={
                    "expression": "ts_pct_change(eq.close, 5)",
                    "start_date": "2024-02-01",
                    "end_date": "2024-04-20",
                    "top_k": 1,
                },
            )
            assert r_ablate.status_code == 200, r_ablate.text
            ablate_data = r_ablate.json()["data"]
            expected_full = 1.0
            for row in eval_monthly:
                expected_full *= 1.0 + float(row["q5_return"])
            assert ablate_data["ablation"]["full_total_return_rate"] == round(
                expected_full - 1.0, 8
            )
            expected_inv_months = [
                f"{row['year']:04d}-{row['month']:02d}"
                for row in eval_monthly
                if row["q4_return"] is not None
                and row["q5_return"] is not None
                and float(row["q4_return"]) > float(row["q5_return"])
            ]
            assert [
                inv["month"] for inv in ablate_data["q4_q5_inversions"]
            ] == expected_inv_months

            # 4. Mid-month missing-benchmark draft excludes unclosed month from E
            r_draft_bad = client.post(
                "/api/v1/research/study-drafts",
                json={
                    "preset_key": "momentum_5d",
                    "formula": "ts_pct_change(eq.close, 5)",
                    "start_date": "2026-05-01",
                    "end_date": "2026-06-18",
                    "question_type": "holding_inversion",
                    "validation_scope": "inversion_pair",
                    "origin_snapshot": {
                        "rule_version": "regime_rule_v1",
                        "direction_sign": 1,
                        "monthly_observations": [
                            {
                                "month": "2026-06",
                                "raw_ic": 0.02,
                                "trading_days": 12,
                                "regime": "undetermined",
                                "is_unclosed": "yes",
                            }
                        ],
                    },
                },
            )
            assert r_draft_bad.status_code == 422, r_draft_bad.text

            r_draft = client.post(
                "/api/v1/research/study-drafts",
                json={
                    "preset_key": "momentum_5d",
                    "formula": "ts_pct_change(eq.close, 5)",
                    "start_date": "2026-05-01",
                    "end_date": "2026-06-18",
                    "question_type": "holding_inversion",
                    "validation_scope": "inversion_pair",
                    "origin_snapshot": {
                        "rule_version": "regime_rule_v1",
                        "direction_sign": 1,
                        "monthly_observations": [
                            {
                                "month": "2026-05",
                                "raw_ic": -0.04,
                                "trading_days": 20,
                                "regime": "crash",
                                "q4_return": 0.02,
                                "q5_return": -0.01,
                            },
                            {
                                "month": "2026-06",
                                "raw_ic": 0.01,
                                "trading_days": 12,
                                "regime": "undetermined",
                                "regime_reason": "缺少独立宽基基准序列, 环境未判定",
                                "q4_return": 0.03,
                                "q5_return": 0.00,
                            },
                        ],
                    },
                },
            )
            assert r_draft.status_code == 201, r_draft.text
            scope_eval = r_draft.json()["data"]["scope_evaluation"]
            assert scope_eval["eligible_regime_month_count"] == 1
            assert scope_eval["included_month_count"] == 1
            june_row = next(r for r in scope_eval["rows"] if r["month"] == "2026-06")
            assert june_row["included"] is False
            assert (
                june_row["exclusion_reason"]
                == "本次未纳入 · 当月未完结或有效交易日不足 10 日"
            )
    finally:
        pool.close_all()
