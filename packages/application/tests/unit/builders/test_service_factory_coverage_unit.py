"""Behavioral unit tests covering remaining branches of service_factory."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import date, datetime
from pathlib import Path
from typing import Literal, cast
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.artifact_evidence import ArtifactFileLayout
from ditto_application.builders import service_factory as mod
from ditto_application.builders.runtime_builder import StrategyRuntimeBuilder
from ditto_application.builders.service_factory import (
    BacktestRuntimeBuilder,
    StrategyServiceFactory,
    build_frozen_baseline_pipeline,
)
from ditto_application.exceptions import AppBuilderError, AppQueryError
from ditto_application.processes.execution._lake_backtest_provider import (
    LakeBacktestDataProvider,
    ShareConversionsSourceMeta,
)
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
    BacktestServiceOptions,
)
from ditto_application.processes.execution.factor_bridge import FactorBridge
from ditto_application.processes.execution.strategy_run_process import (
    StrategyRunServiceConfig,
)
from ditto_application.processes.execution.strategy_runtime import (
    PublishedStrategyRuntime,
)
from ditto_application.processes.execution.strategy_types import RunLifecycleService
from ditto_application.processes.experiments.baseline_registry import (
    BaselineRegistry,
    default_baseline_registry,
)
from ditto_application.processes.experiments.execution_bundle import (
    BaselineExecutorBinding,
)
from ditto_application.published_history import (
    BacktestPublicationCoverage,
    BacktestPublicationRequest,
)
from ditto_backtest.result import (
    BacktestAccountStateSnapshot,
    BacktestPositionSnapshot,
    BacktestRuntimeStateSnapshot,
    BacktestSettlementStateSnapshot,
    BacktestStrategyContextSnapshot,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_data.state.control_store import InstrumentMasterRow, LakeCommitRecord
from ditto_execution.audit import ExecutionAuditService
from ditto_execution.reality import AShareFeeModel
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_portfolio.accounting import Account, CashBook, Position
from ditto_portfolio.accounting.dividends import DividendBook
from ditto_strategy.alpha.node_registry import default_node_registry
from ditto_strategy.alpha.parameters import ParameterBinder
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.spec_codec import adapt_legacy_strategy_spec
from ditto_strategy.alpha.specs import StrategySpec
from ditto_strategy.models import (
    ArtifactKind,
    StrategyArtifactRecord,
    StrategySpecRecord,
)
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
    write_index_bars,
)
from packages.application.tests.unit.process.strategy.ordinary_catalog_support import (
    make_metadata,
)


def _make_runtime(
    *,
    asset_class: Literal["stock", "etf"] = "stock",
    universe: str = "a_share_all",
    required_datasets: tuple[str, ...] = (),
    benchmark: str | None = "000300.SH",
    version: int = 1,
) -> PublishedStrategyRuntime:
    spec = StrategySpec(
        strategy_id="strat-cov",
        name="Coverage Strategy",
        template="stock_selection" if asset_class == "stock" else "etf_rotation",
        universe=universe,
        asset_class=asset_class,
        benchmark=benchmark,
        required_datasets=required_datasets,
        params={"top_k": 2},
        tags=("coverage",),
    )
    binding = ParameterBinder(registry=default_node_registry()).bind(
        adapt_legacy_strategy_spec(spec),
        candidate_parameters=(),
    )
    return PublishedStrategyRuntime(
        record=StrategySpecRecord(
            strategy_id=spec.strategy_id,
            name=spec.name,
            spec_json=asdict(spec),
            version=version,
            tags=spec.tags,
        ),
        spec=spec,
        base_spec=binding.base_spec,
        resolved_spec=binding.resolved_spec,
        pipeline=StrategyPipeline(()),
        base_spec_hash=binding.base_spec_hash,
        spec_hash=binding.resolved_spec_hash,
        parameter_hash=binding.parameter_hash,
        effective_parameters=binding.effective_parameters,
    )


def _master(
    iid: int,
    *,
    ts_code: str,
    ticker: str,
    asset_class: Literal["stock", "etf", "index", "futures"] = "stock",
    exchange: str = "SSE",
    list_date: date | None = date(2015, 1, 5),
    delist_date: date | None = None,
) -> InstrumentMasterRow:
    return InstrumentMasterRow(
        instrument_id=iid,
        ts_code=ts_code,
        ticker=ticker,
        name=f"Inst {iid}",
        asset_class=asset_class,
        exchange=exchange,
        board="main" if asset_class == "stock" else None,
        list_date=list_date,
        delist_date=delist_date,
        is_active=delist_date is None,
    )


def _base_config(
    *,
    start_date: str = "2026-05-04",
    end_date: str = "2026-05-08",
    run_id: str = "run-cov-1",
    rebalance_freq: str = "daily",
) -> BacktestCatalogRequestConfig:
    return BacktestCatalogRequestConfig(
        strategy_id="strat-cov",
        strategy_version="1",
        run_id=run_id,
        start_date=start_date,
        end_date=end_date,
        rebalance_freq=rebalance_freq,
    )


def test_attach_participation_notes_and_frozen_baseline_type_guards() -> None:
    part_no_rule = pl.DataFrame(
        {
            "instrument_id": [100001],
            "trade_date": ["2026-05-05"],
            "status": ["eligible"],
            "execution_available": [True],
        }
    )
    facts_no_st = pl.DataFrame(
        {"instrument_id": [100001], "trade_date": ["2026-05-05"]}
    )
    out_other = mod._attach_participation_notes(
        part_no_rule, [], facts_no_st, asset_class="stock"
    )
    assert "execution_rule" in out_other.columns
    assert out_other["execution_rule"][0] is None

    # Stock with is_st present but WITHOUT valuation columns hits else branch (line
    # 231).
    part_with_rule = part_no_rule.with_columns(pl.lit("RULE").alias("execution_rule"))
    facts_st_only = pl.DataFrame(
        {
            "instrument_id": [100001],
            "trade_date": ["2026-05-05"],
            "is_st": [True],
        }
    )
    out_st = mod._attach_participation_notes(
        part_with_rule, [], facts_st_only, asset_class="stock"
    )
    assert out_st["execution_rule"][0] == "RULE · ST 风险警示"

    # Frozen baseline type checks (subclass is rejected by exact type() identity).
    class _BindingSub(BaselineExecutorBinding):
        pass

    class _RegistrySub(BaselineRegistry):
        def __init__(self) -> None:
            pass

    registry = default_baseline_registry()
    desc = next(
        d
        for d in registry.descriptors
        if d.ref.identity == "stock_universe_equal_weight.v1"
    )
    valid_binding = BaselineExecutorBinding(
        baseline_ref=desc.ref.identity,
        kind=desc.kind,
        descriptor_hash=desc.canonical_hash,
        implementation_key=desc.implementation_key,
        executor_contract_version=desc.executor_contract_version,
        registry_manifest_hash=registry.manifest_hash,
        factor_versions=(),
    )
    sub_binding = _BindingSub(**asdict(valid_binding))
    with pytest.raises(AppBuilderError, match="baseline execution binding"):
        build_frozen_baseline_pipeline(sub_binding)

    sub_registry = _RegistrySub()
    with pytest.raises(AppBuilderError, match="baseline execution binding"):
        build_frozen_baseline_pipeline(valid_binding, registry=sub_registry)


def test_resume_state_loaders_hash_pool_calendar_and_replay_guards(
    tmp_path: Path,
) -> None:
    cfg = _base_config()
    with pytest.raises(AppBuilderError, match="Invalid resume_account_state_json"):
        mod._load_account_state(replace(cfg, resume_account_state_json="{bad"))
    with pytest.raises(AppBuilderError, match="Invalid resume_settlement_state_json"):
        mod._load_settlement_state(replace(cfg, resume_settlement_state_json="{bad"))
    with pytest.raises(AppBuilderError, match="Invalid resume_runtime_state_json"):
        mod._load_runtime_state(replace(cfg, resume_runtime_state_json="{bad"))

    acct_snap = BacktestAccountStateSnapshot(
        cash_available=100_000.0,
        cash_settled=100_000.0,
        cash_frozen=0.0,
        total_value=100_000.0,
        nav=100_000.0,
        exposure=0.0,
        positions=(
            BacktestPositionSnapshot(
                instrument_id=InstrumentId(100099),
                quantity=100,
                available_quantity=100,
                average_cost=10.0,
                market_value=1000.0,
                unrealized_pnl=0.0,
                realized_pnl=0.0,
                total_fees=0.0,
            ),
        ),
        dividends=DividendBook(),
    )
    with pytest.raises(AppBuilderError, match="resume_account_state_hash mismatch"):
        mod._load_account_state(
            replace(
                cfg,
                resume_account_state_json=acct_snap.to_json(),
                resume_account_state_hash="wrong-hash",
            )
        )
    assert (
        mod._load_account_state(
            replace(
                cfg,
                resume_account_state_json=acct_snap.to_json(),
                resume_account_state_hash=acct_snap.state_hash,
            )
        )
        == acct_snap
    )

    settle_snap = BacktestSettlementStateSnapshot()
    with pytest.raises(AppBuilderError, match="resume_settlement_state_hash mismatch"):
        mod._load_settlement_state(
            replace(
                cfg,
                resume_settlement_state_json=settle_snap.to_json(),
                resume_settlement_state_hash="wrong",
            )
        )

    rt_snap = BacktestRuntimeStateSnapshot(
        strategy_context=BacktestStrategyContextSnapshot(),
        rebalance_calendar_start="2026-05-04",
    )
    with pytest.raises(AppBuilderError, match="resume_runtime_state_hash mismatch"):
        mod._load_runtime_state(
            replace(
                cfg,
                resume_runtime_state_json=rt_snap.to_json(),
                resume_runtime_state_hash="wrong",
            )
        )

    # _validate_resume_pool rejects held instrument missing from universe_ids.
    with pytest.raises(AppBuilderError, match="unresolved exit valuation"):
        mod._validate_resume_pool([100001], acct_snap, rt_snap)

    # _settlement_calendar rejects when schedule has no open day after end_date.
    fx = build_lake_fixture(tmp_path, name="settle_cal")
    all_tail = pl.date_range(date(2026, 5, 9), date(2026, 6, 15), eager=True).to_list()
    seed_weekday_calendar(
        fx.store,
        date(2026, 5, 4),
        date(2026, 6, 15),
        closed_days=set(all_tail),
    )
    provider = LakeBacktestDataProvider(
        lake_market=fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2026, 5, 8)),
        id_map={"600001.SH": InstrumentId(100001)},
    )
    with pytest.raises(AppBuilderError, match="missing next trading session"):
        mod._settlement_calendar(provider, cfg)

    # _verified_replay_version rejects mismatched artifact metadata/files.
    layout = ArtifactFileLayout(tmp_path / "evidence")
    bad_record = StrategyArtifactRecord(
        artifact_id="run-cov-1:historical_inputs",
        strategy_id="wrong-strategy",
        run_id="run-cov-1",
        artifact_type=ArtifactKind.HISTORICAL_INPUTS,
        file_path="missing-dir",
        metadata={"data_version_id": "lake-v2:equity_daily:gen-1"},
        created_at="2026-05-08T00:00:00Z",
    )
    with pytest.raises(AppBuilderError, match="verified original frozen inputs"):
        mod._verified_replay_version(
            layout, bad_record, cfg, _make_runtime(), ["lake-v2:equity_daily:gen-1"]
        )


def test_intersect_roster_missing_datasets_bounds_sources_and_financial_coverage(
    tmp_path: Path,
) -> None:
    row_delisted = _master(
        100001,
        ts_code="600001.SH",
        ticker="600001",
        list_date=date(2020, 1, 2),
        delist_date=date(2026, 5, 20),
    )
    row_unmatched = _master(
        100002,
        ts_code="600002.SH",
        ticker="600002",
        list_date=date(2020, 1, 5),
        delist_date=None,
    )
    active, roster, intervals = mod._intersect_universe_roster(
        [row_delisted, row_unmatched],
        {
            100001: [
                ("2019-01-01", "2020-01-01"),  # eff_to <= eff_from (skipped)
                ("2026-06-01", "2026-07-01"),  # eff_from > end_date (skipped)
                ("2026-05-01", "2026-05-25"),  # min(u_to, delist) = 2026-05-20
            ],
            100002: [("2025-01-01", "2025-12-31")],  # outside window -> not matched
        },
        start_date="2026-05-04",
        end_date="2026-05-15",
    )
    assert [r.instrument_id for r in active] == [100001]
    assert roster[0]["effective_to"] == "2026-05-20"
    assert len(intervals) == 1

    # _coerce_trade_date variants.
    assert mod._coerce_trade_date(datetime(2026, 5, 1, 9, 30)) == date(2026, 5, 1)
    assert mod._coerce_trade_date(date(2026, 5, 2)) == date(2026, 5, 2)
    assert mod._coerce_trade_date("2026-05-03T15:00:00") == date(2026, 5, 3)
    assert mod._coerce_trade_date("") is None
    assert mod._coerce_trade_date(None) is None

    # _find_first_eligible_date break on day > through and returning None.
    assert (
        mod._find_first_eligible_date(
            [date(2026, 5, 4), date(2026, 5, 5), date(2026, 5, 11)],
            through=date(2026, 5, 8),
            warmup=10,
            data_start=date(2026, 5, 4),
        )
        is None
    )

    fx = build_lake_fixture(tmp_path, name="bounds_sources")
    seed_weekday_calendar(fx.store, date(2026, 5, 1), date(2026, 5, 31))
    seed_instruments(fx.store, [100001], asset_class="stock")

    # _missing_lake_datasets includes financial & classification tables when missing.
    fin_cls_rt = _make_runtime(
        asset_class="stock",
        required_datasets=("balance_sheet", "industry_mapping"),
    )
    missing = mod._missing_lake_datasets(
        fx.store, primary_dataset="equity_daily", runtime=fin_cls_rt
    )
    assert missing == ["equity_daily", "equity_financial_ttm", "ref_industry_member"]

    # _primary_dataset_bounds: empty frame raises AppQueryError.
    with pytest.raises(AppQueryError, match="canonical data"):
        mod._primary_dataset_bounds(
            fx.lake_market,
            primary_dataset="equity_daily",
            through=date(2026, 5, 29),
            start_date=date(2026, 5, 4),
            end_date=date(2026, 5, 15),
            scope_key="a_share_all",
        )

    # _primary_dataset_bounds: null trade_date -> data_min is None -> raises
    # AppQueryError.
    stub_market = MagicMock()
    stub_market.query_dataset.return_value = pl.DataFrame(
        {"trade_date": pl.Series("trade_date", [None], dtype=pl.String)}
    )
    with pytest.raises(AppQueryError, match="canonical data"):
        mod._primary_dataset_bounds(
            stub_market,
            primary_dataset="equity_daily",
            through=date(2026, 5, 29),
            start_date=None,
            end_date=None,
        )

    # _primary_dataset_bounds: gap in window on open trading days raises AppQueryError.
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001, 100001],
                "trade_date": [date(2026, 5, 4), date(2026, 5, 25)],
                "close": [10.0, 11.0],
            }
        ),
    )
    with pytest.raises(AppQueryError, match="canonical data"):
        mod._primary_dataset_bounds(
            fx.lake_market,
            primary_dataset="equity_daily",
            through=date(2026, 5, 29),
            start_date=date(2026, 5, 11),
            end_date=date(2026, 5, 15),
        )
    # Weekend-only gap (no open trading days) succeeds cleanly.
    assert mod._primary_dataset_bounds(
        fx.lake_market,
        primary_dataset="equity_daily",
        through=date(2026, 5, 29),
        start_date=date(2026, 5, 9),
        end_date=date(2026, 5, 10),
    ) == (date(2026, 5, 4), date(2026, 5, 25))

    # _build_lake_sources: missing benchmark watermark skipped; financial + industry
    # appended.
    fx.writer.write_partition(
        "equity_financial_ttm",
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "ts_code": ["100001.SH"],
                "end_date": [date(2026, 3, 31)],
                "ann_date": [date(2026, 5, 4)],
                "f_ann_date": [date(2026, 5, 4)],
                "available_date": [date(2026, 5, 4)],
                "roe_ttm": [0.12],
                "roe_q": [0.12],
                "net_margin": [0.10],
                "eps_ttm": [1.0],
                "eps_q": [1.0],
                "revenue_q": [100.0],
                "net_profit_q": [10.0],
                "revenue_ttm": [400.0],
                "net_profit_ttm": [40.0],
                "profit_dedt_ttm": [40.0],
                "fcff_ttm": [30.0],
            }
        ),
    )
    fx.writer.write_partition(
        "ref_industry_member",
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "ts_code": ["100001.SH"],
                "industry_code": ["SW1"],
                "industry_name": ["Bank"],
                "effective_from": [date(2025, 1, 1)],
                "effective_to": [None],
            }
        ),
    )
    sources = mod._build_lake_sources(
        fx.lake_market,
        primary_dataset="equity_daily",
        asset_class="stock",
        runtime=fin_cls_rt,
        benchmark_id=InstrumentId(
            300001
        ),  # index_daily has no watermark -> skipped (line 871)
        window=("2026-05-04", "2026-05-25"),
    )
    ds_names = [s["dataset"] for s in sources]
    assert "equity_daily" in ds_names
    assert "equity_financial_ttm" in ds_names
    assert "balance_sheet" in ds_names
    assert "ref_industry_member" in ds_names
    assert "index_daily" not in ds_names

    # ETF sources with explicit etf_reference watermark AND conversions_meta=None vs
    # populated.
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [200001],
                "trade_date": [date(2026, 5, 4)],
                "close": [2.0],
            }
        ),
    )
    fx.store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="etf_reference",
            partition_key="all",
            wave="weekly",
            latest_business_date=date(2026, 5, 4),
            row_count=1,
            checksum_sha256="a" * 64,
            status="ready",
        )
    )
    etf_sources_no_conv = mod._build_lake_sources(
        fx.lake_market,
        primary_dataset="etf_daily",
        asset_class="etf",
        runtime=_make_runtime(asset_class="etf"),
        benchmark_id=None,
        window=("2026-05-04", "2026-05-25"),
        conversions_meta=None,
    )
    assert any(
        s["dataset"] == "etf_reference" and s["source"] == "config"
        for s in etf_sources_no_conv
    )
    etf_sources_with_conv = mod._build_lake_sources(
        fx.lake_market,
        primary_dataset="etf_daily",
        asset_class="etf",
        runtime=_make_runtime(asset_class="etf"),
        benchmark_id=None,
        window=("2026-05-04", "2026-05-25"),
        conversions_meta=ShareConversionsSourceMeta(
            snapshot_id="config:etf_share_conversions:1234",
            checksum="b" * 64,
            received_at="2026-05-04T00:00:00Z",
            rows=1,
        ),
    )
    assert any(s["dataset"] == "etf_share_conversions" for s in etf_sources_with_conv)

    # _evaluate_lake_financial_coverage: decision date with NO active members continues
    # cleanly.
    cov_base = BacktestPublicationCoverage(
        data_version_id="lake-v2:equity_daily:gen-1",
        scope_key="a_share_all",
        start_date=date(2026, 5, 4),
        end_date=date(2026, 5, 25),
    )
    fin_cov = mod._evaluate_lake_financial_coverage(
        fx.lake_market,
        coverage=cov_base,
        membership_intervals=[
            {
                "instrument_id": 100001,
                "effective_from": "2026-05-10",
                "effective_to": None,
            }
        ],
        decision_dates=("2026-05-05", "2026-05-12"),
    )
    assert fin_cov.reason is None
    assert fin_cov.financial_coverage[0]["candidate_count"] == 0
    assert fin_cov.financial_coverage[1]["common_count"] == 1


def test_evaluate_lake_window_warmup_planned_sessions_and_gaps(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="win_gaps")
    seed_weekday_calendar(fx.store, date(2026, 5, 4), date(2026, 5, 22))
    rt = _make_runtime(asset_class="stock")
    cov = BacktestPublicationCoverage(
        data_version_id="lake-v2:equity_daily:gen-1",
        scope_key="a_share_all",
        start_date=date(2026, 5, 11),
        end_date=date(2026, 5, 15),
        rebalance_freq="daily",
    )

    # req_start > req_end (reached via undated request when first_eligible > through)
    res_order = mod._evaluate_lake_window(
        fx.lake_market,
        coverage=cov,
        runtime=rt,
        request=BacktestPublicationRequest(
            strategy_id="strat-cov",
            strategy_version=1,
        ),
        first_eligible=date(2026, 5, 20),
    )
    assert res_order.reason is not None
    assert "开始日期不能晚于结束日期" in res_order.reason

    # req_end > cal_max
    res_cal = mod._evaluate_lake_window(
        fx.lake_market,
        coverage=cov,
        runtime=rt,
        request=BacktestPublicationRequest(
            strategy_id="strat-cov",
            strategy_version=1,
            start_date=date(2026, 5, 11),
            end_date=date(2026, 6, 1),
        ),
        first_eligible=date(2026, 5, 11),
    )
    assert res_cal.reason is not None
    assert "超出交易日历范围" in res_cal.reason

    # No open dates with req_end > through (Sat/Sun May 16-17 > May 15)
    res_no_open_after = mod._evaluate_lake_window(
        fx.lake_market,
        coverage=cov,
        runtime=rt,
        request=BacktestPublicationRequest(
            strategy_id="strat-cov",
            strategy_version=1,
            start_date=date(2026, 5, 16),
            end_date=date(2026, 5, 17),
        ),
        first_eligible=date(2026, 5, 11),
    )
    assert res_no_open_after.reason is not None
    assert "无可用开市日" in res_no_open_after.reason

    # No open dates with req_end <= through (Sat/Sun May 9-10 <= May 15)
    res_no_open_in = mod._evaluate_lake_window(
        fx.lake_market,
        coverage=cov,
        runtime=rt,
        request=BacktestPublicationRequest(
            strategy_id="strat-cov",
            strategy_version=1,
            start_date=date(2026, 5, 9),
            end_date=date(2026, 5, 10),
        ),
        first_eligible=date(2026, 5, 11),
    )
    assert res_no_open_in.reason is not None
    assert "所选窗口没有开市交易日" in res_no_open_in.reason

    # Open dates extend past through (May 11..18, May 18 > May 15)
    res_uncovered = mod._evaluate_lake_window(
        fx.lake_market,
        coverage=cov,
        runtime=rt,
        request=BacktestPublicationRequest(
            strategy_id="strat-cov",
            strategy_version=1,
            start_date=date(2026, 5, 11),
            end_date=date(2026, 5, 18),
        ),
        first_eligible=date(2026, 5, 11),
    )
    assert res_uncovered.reason is not None
    assert "首个尚未覆盖的开市日" in res_uncovered.reason

    # Start earlier than first_eligible (May 4 < May 11)
    res_early = mod._evaluate_lake_window(
        fx.lake_market,
        coverage=cov,
        runtime=rt,
        request=BacktestPublicationRequest(
            strategy_id="strat-cov",
            strategy_version=1,
            start_date=date(2026, 5, 4),
            end_date=date(2026, 5, 15),
        ),
        first_eligible=date(2026, 5, 11),
    )
    assert res_early.reason is not None
    assert "早于可用起点" in res_early.reason

    # _resolve_lake_warmup_start LookupError fallback.
    fallback_start = mod._resolve_lake_warmup_start(
        fx.lake_market, date(2026, 5, 4), warmup=20, lag_days=1
    )
    assert fallback_start < "2026-05-04"

    # _resolve_planned_sessions: no open days & mismatched resume checkpoint.
    provider = LakeBacktestDataProvider(
        lake_market=fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2026, 5, 22)),
        id_map={"600001.SH": InstrumentId(100001)},
    )
    with pytest.raises(AppBuilderError, match="所选窗口没有开市交易日"):
        mod._resolve_planned_sessions(
            provider,
            config=_base_config(start_date="2026-05-09", end_date="2026-05-10"),
            history_start="2026-05-09",
        )
    with pytest.raises(AppBuilderError, match="resume must start at the next"):
        mod._resolve_planned_sessions(
            provider,
            config=replace(
                _base_config(start_date="2026-05-08", end_date="2026-05-15"),
                resume_from_run_id="parent-1",
                resume_checkpoint_trade_date="2026-05-04",
            ),
            history_start="2026-05-04",
        )

    # _collect_lake_execution_gaps: conflict gap + attested missing_quote + empty path.
    stock_status = pl.DataFrame(
        {
            "instrument_id": [100001, 100001, 100002],
            "trade_date": [date(2026, 5, 4), date(2026, 5, 5), date(2026, 5, 5)],
            "is_suspended": [False, False, True],
            "is_st": [False, False, False],
        }
    )
    ctx = mod._LakeParticipationContext(
        asset_class="stock",
        start_date="2026-05-04",
        history_start="2026-05-04",
        data_start_date="2026-05-04",
        end_date="2026-05-05",
        trading_days=["2026-05-04", "2026-05-05"],
        max_lookback=1,
        knowledge_lag_days=0,
        commission_rate=0.0003,
        stock_status=stock_status,
    )
    participation = pl.DataFrame(
        {
            "instrument_id": [100001, 100001, 100002],
            "trade_date": ["2026-05-04", "2026-05-05", "2026-05-05"],
            "requires_quote": [True, True, True],
        }
    )
    validated_facts = pl.DataFrame(
        {
            "instrument_id": [100001],
            "trade_date": ["2026-05-04"],
            "execution_gap": ["unverified_price_limit"],
        }
    )
    gaps = mod._collect_lake_execution_gaps(participation, validated_facts, ctx=ctx)
    assert gaps is not None
    assert gaps.to_dicts() == [
        {
            "instrument_id": 100001,
            "trade_date": "2026-05-04",
            "execution_gap": "unverified_price_limit",
        },
        {
            "instrument_id": 100001,
            "trade_date": "2026-05-05",
            "execution_gap": "missing_quote",
        },
    ]

    # When validated_facts is empty and missing row is suspended in stock_status ->
    # None.
    part_susp_only = pl.DataFrame(
        {
            "instrument_id": [100002],
            "trade_date": ["2026-05-05"],
            "requires_quote": [True],
        }
    )
    empty_facts = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "trade_date": pl.String,
            "execution_gap": pl.String,
        }
    )
    assert (
        mod._collect_lake_execution_gaps(part_susp_only, empty_facts, ctx=ctx) is None
    )


def test_delisting_valuation_disclosure_happy_skip_missing_and_mismatch() -> None:
    delisted = _master(
        100001,
        ts_code="600001.SH",
        ticker="600001",
        delist_date=date(2026, 5, 10),
    )
    facts = pl.DataFrame(
        {
            "instrument_id": [100001],
            "trade_date": [date(2026, 5, 8)],
            "valuation_date": [date(2026, 5, 8)],
            "close": [12.5],
            "source_snapshot_id": ["lake-v2:equity_daily:gen-1"],
        }
    )
    disclose = mod._build_lake_delisting_valuation(
        roster_rows=[delisted], execution_facts=facts
    )
    acct = Account(
        cash=CashBook(available=50_000.0, settled=50_000.0, frozen=0.0),
        positions={
            InstrumentId(100001): Position(
                instrument_id=InstrumentId(100001),
                quantity=100,
                available_quantity=100,
                average_cost=10.0,
                market_value=1250.0,
                unrealized_pnl=250.0,
                realized_pnl=0.0,
                total_fees=0.0,
            )
        },
    )

    # Before delist_date -> skipped, retained value is 0.
    before = disclose(acct.get_view(), "2026-05-09")
    assert before.holdings == ()
    assert before.retained_value == 0.0

    # On/after delist_date -> discloses retained delisted holding.
    after = disclose(acct.get_view(), "2026-05-10")
    assert len(after.holdings) == 1
    assert after.holdings[0].mark == pytest.approx(12.5)
    assert after.retained_value == pytest.approx(1250.0)

    # Account market value mismatch raises AppBuilderError.
    bad_acct = Account(
        cash=CashBook(available=50_000.0, settled=50_000.0, frozen=0.0),
        positions={
            InstrumentId(100001): Position(
                instrument_id=InstrumentId(100001),
                quantity=100,
                available_quantity=100,
                average_cost=10.0,
                market_value=999.0,
                unrealized_pnl=0.0,
                realized_pnl=0.0,
                total_fees=0.0,
            )
        },
    )
    with pytest.raises(AppBuilderError, match="retained delisting mark differs"):
        disclose(bad_acct.get_view(), "2026-05-10")

    # Missing prior bar raises AppBuilderError.
    disclose_missing = mod._build_lake_delisting_valuation(
        roster_rows=[delisted], execution_facts=pl.DataFrame()
    )
    with pytest.raises(AppBuilderError, match="missing retained delisting mark"):
        disclose_missing(acct.get_view(), "2026-05-10")


def test_backtest_runtime_builder_qualify_publication_and_suggestions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_lake_fixture(tmp_path, name="qualify_pub")
    # Seed 2026-01-01 .. 2026-07-31 so 31-day buffer leaves through around 2026-05-29.
    open_days = seed_weekday_calendar(fx.store, date(2026, 1, 1), date(2026, 7, 31))
    seed_instruments(
        fx.store, [100001], asset_class="stock", ts_codes={100001: "600001.SH"}
    )
    bar_days = [d for d in open_days if d <= date(2026, 5, 29)]
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001] * len(bar_days),
                "trade_date": bar_days,
                "ts_code": ["600001.SH"] * len(bar_days),
                "close": [10.0] * len(bar_days),
            }
        ),
    )

    rt_builder = MagicMock(spec=StrategyRuntimeBuilder)
    rt_builder.build_published_runtime.return_value = _make_runtime(asset_class="stock")
    metadata = make_metadata("stock")

    # Missing lake_market raises AppBuilderError.
    unwired = BacktestRuntimeBuilder(
        strategy_runtime_builder=rt_builder,
        metadata_service=metadata,
        lake_market=None,
    )
    with pytest.raises(AppBuilderError, match="LakeMarketReader"):
        unwired.qualify_publication(
            BacktestPublicationRequest(strategy_id="strat-cov", strategy_version=1)
        )

    builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=rt_builder,
        metadata_service=metadata,
        lake_market=fx.lake_market,
        artifact_service=MagicMock(spec=StrategyArtifactService),
        evidence_layout=ArtifactFileLayout(tmp_path / "evidence"),
    )

    # Invalid data_version_id raises AppBuilderError.
    with pytest.raises(AppBuilderError, match="invalid Lake v2"):
        builder.qualify_publication(
            BacktestPublicationRequest(
                strategy_id="strat-cov",
                strategy_version=1,
                data_version_id="bad-version",
            )
        )

    # Request extending past through (2026-05-29) with include_alternatives=True
    # produces a shorter suggested_window with discarded sessions.
    with_alt = builder.qualify_publication(
        BacktestPublicationRequest(
            strategy_id="strat-cov",
            strategy_version=1,
            start_date=date(2026, 5, 4),
            end_date=date(2026, 6, 5),
        ),
        include_alternatives=True,
    )
    assert not with_alt.eligible
    assert with_alt.suggested_window is not None
    assert with_alt.suggested_window.start_date == date(2026, 5, 4)
    assert with_alt.suggested_window.end_date == date(2026, 5, 29)
    assert len(with_alt.suggested_window.discarded_sessions) > 0

    # confirmed_window with valid discarded sessions succeeds and records
    # discarded_sessions.
    eq_version = fx.lake_market.version_id("equity_daily")
    confirmed = builder.qualify_publication(
        BacktestPublicationRequest(
            strategy_id="strat-cov",
            strategy_version=1,
            data_version_id=eq_version,
            start_date=date(2026, 5, 4),
            end_date=date(2026, 6, 5),
            confirmed_window=(date(2026, 5, 4), date(2026, 5, 29)),
        )
    )
    assert confirmed.eligible
    assert len(confirmed.discarded_sessions) > 0

    # confirmed_window with NO discarded sessions (or None start/end or non-open
    # boundary) fails.
    with pytest.raises(AppBuilderError, match="确认区间"):
        builder.qualify_publication(
            BacktestPublicationRequest(
                strategy_id="strat-cov",
                strategy_version=1,
                data_version_id=eq_version,
                start_date=date(2026, 5, 4),
                end_date=date(2026, 5, 29),
                confirmed_window=(date(2026, 5, 4), date(2026, 5, 29)),
            )
        )
    assert (
        builder._discarded_open_sessions(
            fx.lake_market,
            BacktestPublicationRequest(strategy_id="strat-cov", strategy_version=1),
            date(2026, 5, 4),
            date(2026, 5, 29),
        )
        == ()
    )
    assert (
        builder._discarded_open_sessions(
            fx.lake_market,
            BacktestPublicationRequest(
                strategy_id="strat-cov",
                strategy_version=1,
                start_date=date(2026, 5, 4),
                end_date=date(2026, 5, 29),
            ),
            date(2026, 5, 9),  # Saturday, not an open session
            date(2026, 5, 29),
        )
        == ()
    )

    # _suggest_shorter_window edge returns: preview=True, first > last, ineligible
    # candidate.
    assert (
        builder._suggest_shorter_window(
            fx.lake_market,
            version_id=fx.lake_market.version_id("equity_daily"),
            primary_dataset="equity_daily",
            runtime=_make_runtime(),
            request=BacktestPublicationRequest(
                strategy_id="strat-cov",
                strategy_version=1,
                start_date=date(2026, 5, 4),
                end_date=date(2026, 6, 5),
                preview=True,
            ),
            coverage=with_alt,
        )
        is None
    )
    assert (
        builder._suggest_shorter_window(
            fx.lake_market,
            version_id=fx.lake_market.version_id("equity_daily"),
            primary_dataset="equity_daily",
            runtime=_make_runtime(),
            request=BacktestPublicationRequest(
                strategy_id="strat-cov",
                strategy_version=1,
                start_date=date(2026, 6, 1),
                end_date=date(2026, 6, 5),
            ),
            coverage=with_alt,
        )
        is None
    )

    # _suggest_shorter_window: candidate not eligible (weekend-only trimmed range) ->
    # None.
    assert (
        builder._suggest_shorter_window(
            fx.lake_market,
            version_id=eq_version,
            primary_dataset="equity_daily",
            runtime=_make_runtime(),
            request=BacktestPublicationRequest(
                strategy_id="strat-cov",
                strategy_version=1,
                start_date=date(2026, 5, 9),
                end_date=date(2026, 6, 5),
            ),
            coverage=replace(with_alt, end_date=date(2026, 5, 10)),
        )
        is None
    )

    # _suggest_shorter_window: ValueError from _discarded_open_sessions returns None.
    monkeypatch.setattr(
        builder,
        "_discarded_open_sessions",
        MagicMock(side_effect=ValueError("bad")),
    )
    assert (
        builder._suggest_shorter_window(
            fx.lake_market,
            version_id=eq_version,
            primary_dataset="equity_daily",
            runtime=_make_runtime(),
            request=BacktestPublicationRequest(
                strategy_id="strat-cov",
                strategy_version=1,
                start_date=date(2026, 5, 4),
                end_date=date(2026, 6, 5),
            ),
            coverage=with_alt,
        )
        is None
    )
    monkeypatch.undo()

    # Missing required dataset (balance_sheet) returns missing_datasets reason.
    rt_builder.build_published_runtime.return_value = _make_runtime(
        asset_class="stock", required_datasets=("balance_sheet",)
    )
    missing_ds = builder.qualify_publication(
        BacktestPublicationRequest(
            strategy_id="strat-cov",
            strategy_version=1,
            start_date=date(2026, 5, 4),
            end_date=date(2026, 5, 29),
        )
    )
    assert "equity_financial_ttm" in missing_ds.missing_datasets


def test_qualify_publication_short_calendar_and_insufficient_warmup(
    tmp_path: Path,
) -> None:
    rt_builder = MagicMock(spec=StrategyRuntimeBuilder)
    rt_builder.build_published_runtime.return_value = _make_runtime(asset_class="stock")
    metadata = make_metadata("stock")

    # Short calendar where through < max(cal_min, data_min).
    fx_short = build_lake_fixture(tmp_path, name="short_cal")
    seed_weekday_calendar(fx_short.store, date(2026, 5, 4), date(2026, 5, 15))
    seed_instruments(fx_short.store, [100001], asset_class="stock")
    write_equity_bars(
        fx_short.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 4)],
                "close": [10.0],
            }
        ),
    )
    rt_builder.build_published_runtime.return_value = _make_runtime(asset_class="stock")
    short_builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=rt_builder,
        metadata_service=metadata,
        lake_market=fx_short.lake_market,
    )
    short_cov = short_builder.qualify_publication(
        BacktestPublicationRequest(strategy_id="strat-cov", strategy_version=1)
    )
    assert short_cov.reason is not None
    assert "T+1 结算缓冲" in short_cov.reason

    # Calendar with buffer (31 days after May 4) but only 2 trading days before through
    # -> first_eligible is None.
    fx_tiny = build_lake_fixture(tmp_path, name="tiny_warmup")
    seed_weekday_calendar(fx_tiny.store, date(2026, 5, 4), date(2026, 6, 8))
    seed_instruments(fx_tiny.store, [100001], asset_class="stock")
    write_equity_bars(
        fx_tiny.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001, 100001],
                "trade_date": [date(2026, 5, 4), date(2026, 5, 5)],
                "close": [10.0, 10.1],
            }
        ),
    )
    tiny_builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=rt_builder,
        metadata_service=metadata,
        lake_market=fx_tiny.lake_market,
    )
    tiny_cov = tiny_builder.qualify_publication(
        BacktestPublicationRequest(strategy_id="strat-cov", strategy_version=1)
    )
    assert tiny_cov.reason is not None
    assert "预热窗口" in tiny_cov.reason


def test_backtest_runtime_builder_guards_universe_resume_and_execution_gap(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="builder_guards")
    open_days = seed_weekday_calendar(fx.store, date(2026, 1, 1), date(2026, 7, 31))
    seed_instruments(
        fx.store,
        [100001],
        asset_class="stock",
        list_dates={100001: date(2020, 1, 2)},
        ts_codes={100001: "600001.SH"},
    )
    seed_instruments(
        fx.store, [300001], asset_class="index", ts_codes={300001: "000300.SH"}
    )
    # Seed stock bars with a disputed price limit on 2026-05-05 so execution_gap
    # triggers!
    bar_days = [d for d in open_days if d <= date(2026, 5, 15)]
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001] * len(bar_days),
                "trade_date": bar_days,
                "ts_code": ["600001.SH"] * len(bar_days),
                "close": [10.0] * len(bar_days),
                "pre_close": [10.0] * len(bar_days),
                "up_limit": [15.0 if d == date(2026, 5, 5) else 11.0 for d in bar_days],
                "down_limit": [9.0] * len(bar_days),
            }
        ),
    )
    write_index_bars(
        fx.writer,
        pl.DataFrame(
            {
                "index_code": ["000300.SH"] * len(bar_days),
                "trade_date": bar_days,
                "close": [3500.0] * len(bar_days),
            }
        ),
    )
    # Stage fixture_meta/stock_status.parquet so provider.bind_stock_status (line 2167)
    # runs!
    meta_dir = fx.root / "fixture_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "instrument_id": [100001],
            "trade_date": [date(2026, 5, 5)],
            "is_suspended": [False],
            "is_st": [False],
        }
    ).write_parquet(meta_dir / "stock_status.parquet")

    rt_builder = MagicMock(spec=StrategyRuntimeBuilder)
    rt_stock = replace(
        _make_runtime(asset_class="stock", universe="a_share_all"),
        compiled_expressions=FactorBridge().compile_and_validate(
            expressions=("close",), weights=(1.0,)
        ),
    )
    rt_builder.build_published_runtime.return_value = rt_stock
    metadata = make_metadata("stock")
    artifacts = MagicMock(spec=StrategyArtifactService)
    artifacts.get_artifact.return_value = None
    layout = ArtifactFileLayout(tmp_path / "evidence")

    builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=rt_builder,
        metadata_service=metadata,
        lake_market=fx.lake_market,
        artifact_service=artifacts,
        evidence_layout=layout,
    )

    # Full stock build with stock_status + execution_gap exercises lines 1296, 2167,
    # 2311!
    built = builder.build_published_runtime(
        config=_base_config(start_date="2026-05-04", end_date="2026-05-08")
    )
    assert built.rule_provider is not None
    assert built.validate_inputs is not None
    built.validate_inputs()

    # expected_rebalance_freq mismatch raises AppBuilderError (1654).
    with pytest.raises(AppBuilderError, match="effective rebalance frequency"):
        builder.build_published_runtime(
            config=replace(_base_config(), expected_rebalance_freq="weekly")
        )

    # Missing artifact_service raises AppBuilderError (1666, 1810, 1825).
    no_art_builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=rt_builder,
        metadata_service=metadata,
        lake_market=fx.lake_market,
        artifact_service=None,
        evidence_layout=layout,
    )
    with pytest.raises(AppBuilderError, match="durable run"):
        no_art_builder.build_published_runtime(config=_base_config())
    with pytest.raises(AppBuilderError, match="durable artifact evidence"):
        no_art_builder._resumed_engine_version("parent-1")
    with pytest.raises(AppBuilderError, match="persistent historical inputs"):
        no_art_builder._resume_version(_base_config(), rt_stock, [])

    # prior artifact present without replay_frozen_inputs=True raises AppBuilderError
    # (1681).
    prior_rec = StrategyArtifactRecord(
        artifact_id="run-cov-1:historical_inputs",
        strategy_id="strat-cov",
        run_id="run-cov-1",
        artifact_type=ArtifactKind.HISTORICAL_INPUTS,
        file_path="ev",
        metadata={"data_version_id": "lake-v2:equity_daily:gen-1"},
        created_at="2026-05-08T00:00:00Z",
    )
    artifacts.get_artifact.return_value = prior_rec
    with pytest.raises(AppBuilderError, match="historical inputs already frozen"):
        builder.build_published_runtime(
            config=_base_config(), replay_frozen_inputs=False
        )


def test_backtest_runtime_builder_requested_and_resume_version_guards(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="builder_resume_ver")
    rt_builder = MagicMock(spec=StrategyRuntimeBuilder)
    rt_stock = _make_runtime(asset_class="stock", universe="a_share_all")
    rt_builder.build_published_runtime.return_value = rt_stock
    metadata = make_metadata("stock")
    artifacts = MagicMock(spec=StrategyArtifactService)
    artifacts.get_artifact.return_value = None
    layout = ArtifactFileLayout(tmp_path / "evidence")
    builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=rt_builder,
        metadata_service=metadata,
        lake_market=fx.lake_market,
        artifact_service=artifacts,
        evidence_layout=layout,
    )

    # _requested_version: 2 versions (1798) & replay without fixed version (1804).
    with pytest.raises(AppBuilderError, match="one Lake v2 data version"):
        builder._requested_version(
            replace(
                _base_config(),
                data_catalog_identities=(
                    "lake-v2:equity_daily:gen-1",
                    "lake-v2:equity_daily:gen-2",
                ),
            ),
            rt_stock,
            None,
            layout,
            False,
        )
    with pytest.raises(AppBuilderError, match="fixed Lake v2 version"):
        builder._requested_version(_base_config(), rt_stock, None, layout, True)

    # _resumed_engine_version when parent artifact missing (1813).
    artifacts.get_artifact.return_value = None
    with pytest.raises(AppBuilderError, match="verified original inputs"):
        builder._resumed_engine_version("missing-parent")

    # _resume_version: missing checkpoint (1841), metadata mismatch (1854), version
    # conflict (1861).
    rt_snap = BacktestRuntimeStateSnapshot(
        strategy_context=BacktestStrategyContextSnapshot(),
        rebalance_calendar_start="2026-05-04",
    )
    acct_snap = BacktestAccountStateSnapshot(
        cash_available=100_000.0,
        cash_settled=100_000.0,
        cash_frozen=0.0,
        total_value=100_000.0,
        nav=100_000.0,
        exposure=0.0,
        dividends=DividendBook(),
    )
    settle_snap = BacktestSettlementStateSnapshot()
    resume_cfg = replace(
        _base_config(start_date="2026-05-05", end_date="2026-05-08"),
        resume_from_run_id="parent-1",
        resume_runtime_state_json=rt_snap.to_json(),
        resume_runtime_state_hash=rt_snap.state_hash,
        resume_account_state_json=acct_snap.to_json(),
        resume_account_state_hash=acct_snap.state_hash,
        resume_settlement_state_json=settle_snap.to_json(),
        resume_settlement_state_hash=settle_snap.state_hash,
    )
    with pytest.raises(AppBuilderError, match="verified original inputs"):
        builder._resume_version(resume_cfg, rt_stock, [])

    artifacts.get_artifact.return_value = StrategyArtifactRecord(
        artifact_id="parent-1:historical_inputs",
        strategy_id="strat-cov",
        run_id="parent-1",
        artifact_type=ArtifactKind.HISTORICAL_INPUTS,
        file_path="ev",
        metadata={
            "input_status": "blocked",  # mismatch!
            "strategy_version": rt_stock.record.version,
            "spec_hash": rt_stock.spec_hash,
            "parameter_hash": rt_stock.parameter_hash,
            "rebalance_freq": resume_cfg.rebalance_freq,
            "end_date": resume_cfg.end_date,
            "rebalance_calendar_start": "2026-05-04",
            "data_version_id": "lake-v2:equity_daily:gen-1",
        },
        created_at="2026-05-08T00:00:00Z",
    )
    with pytest.raises(AppBuilderError, match="original strategy and rebalance"):
        builder._resume_version(resume_cfg, rt_stock, [])

    artifacts.get_artifact.return_value = StrategyArtifactRecord(
        artifact_id="parent-1:historical_inputs",
        strategy_id="strat-cov",
        run_id="parent-1",
        artifact_type=ArtifactKind.HISTORICAL_INPUTS,
        file_path="ev",
        metadata={
            "input_status": "ready",
            "strategy_version": rt_stock.record.version,
            "spec_hash": rt_stock.spec_hash,
            "parameter_hash": rt_stock.parameter_hash,
            "rebalance_freq": resume_cfg.rebalance_freq,
            "end_date": resume_cfg.end_date,
            "rebalance_calendar_start": "2026-05-04",
            "data_version_id": "lake-v2:equity_daily:gen-1",
        },
        created_at="2026-05-08T00:00:00Z",
    )
    with pytest.raises(AppBuilderError, match="original Lake v2 data version"):
        builder._resume_version(resume_cfg, rt_stock, ["lake-v2:equity_daily:gen-99"])


def test_backtest_runtime_builder_resume_order_universe_and_brokerage_rules(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="builder_universe_rules")
    seed_weekday_calendar(fx.store, date(2026, 1, 1), date(2026, 7, 31))
    seed_instruments(
        fx.store,
        [100001],
        asset_class="stock",
        list_dates={100001: date(2020, 1, 2)},
        ts_codes={100001: "600001.SH"},
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 4)],
                "ts_code": ["600001.SH"],
                "close": [10.0],
            }
        ),
    )
    rt_builder = MagicMock(spec=StrategyRuntimeBuilder)
    rt_stock = _make_runtime(asset_class="stock", universe="a_share_all")
    rt_builder.build_published_runtime.return_value = rt_stock
    metadata = make_metadata("stock")
    artifacts = MagicMock(spec=StrategyArtifactService)
    artifacts.get_artifact.return_value = None
    builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=rt_builder,
        metadata_service=metadata,
        lake_market=fx.lake_market,
        artifact_service=artifacts,
        evidence_layout=ArtifactFileLayout(tmp_path / "evidence"),
    )
    acct_snap = BacktestAccountStateSnapshot(
        cash_available=100_000.0,
        cash_settled=100_000.0,
        cash_frozen=0.0,
        total_value=100_000.0,
        nav=100_000.0,
        exposure=0.0,
        dividends=DividendBook(),
    )
    settle_snap = BacktestSettlementStateSnapshot()
    resume_cfg = replace(
        _base_config(start_date="2026-05-05", end_date="2026-05-08"),
        resume_from_run_id="parent-1",
        resume_account_state_json=acct_snap.to_json(),
        resume_account_state_hash=acct_snap.state_hash,
        resume_settlement_state_json=settle_snap.to_json(),
        resume_settlement_state_hash=settle_snap.state_hash,
    )

    # _build_lake_runtime rejects checkpoint calendar after resumed window (2110).
    later_rt_snap = BacktestRuntimeStateSnapshot(
        strategy_context=BacktestStrategyContextSnapshot(),
        rebalance_calendar_start="2026-05-10",
    )
    later_resume_cfg = replace(
        resume_cfg,
        resume_runtime_state_json=later_rt_snap.to_json(),
        resume_runtime_state_hash=later_rt_snap.state_hash,
    )
    with pytest.raises(AppBuilderError, match="checkpoint calendar starts after"):
        builder._build_lake_runtime(
            config=later_resume_cfg,
            runtime=rt_stock,
            asset_class="stock",
            version_id=fx.lake_market.version_id("equity_daily"),
            fee_model=None,
            slippage_model=None,
            allow_experimental_data=False,
        )

    # _resolve_universe_membership skips null/inverted/out-of-window rows (1889, 1903,
    # 1905)
    # and _resolve_lake_scoped_roster raises when intersection with listing bounds is
    # empty (1950).
    custom_rt = _make_runtime(asset_class="stock", universe="custom_pool")
    metadata.universe.get_constituent_history.side_effect = None
    metadata.universe.get_constituent_history.return_value = [
        {"instrument_id": None, "effective_from": "2020-01-01", "effective_to": None},
        {
            "instrument_id": 100001,
            "effective_from": date(2026, 5, 10),
            "effective_to": date(2026, 5, 5),
        },
        {
            "instrument_id": 100001,
            "effective_from": "2027-01-01",
            "effective_to": None,
        },
        {
            "instrument_id": 100001,
            "effective_from": "2019-01-01",
            "effective_to": "2020-01-02",  # ends on list_date -> empty intersection!
        },
    ]
    with pytest.raises(AppBuilderError, match="no active stock constituents"):
        builder._resolve_lake_scoped_roster(
            lake_market=fx.lake_market,
            runtime=custom_rt,
            asset_class="stock",
            history_start="2019-06-01",
            end_date="2020-01-02",
        )

    # _build_lake_brokerage rules_getter fails closed on unknown instrument (2042).
    empty_rules = InMemoryRuleProvider(
        definitions={}, trading_rules={}, fee_schedules={}
    )
    brokerage = builder._build_lake_brokerage(
        config=_base_config(),
        rule_provider=empty_rules,
        settlement_days=("2026-05-04", "2026-05-05", "2026-05-06"),
        fee_model=AShareFeeModel(),
        slippage_model=mod.build_slippage_model(mod.CostConfig()),
        actions=((), ()),
    )
    with pytest.raises(AppBuilderError, match="missing asset rule"):
        brokerage._rules_getter(InstrumentId(999999), "2026-05-05")


def test_strategy_service_factory_missing_wiring_and_catalog_version() -> None:
    with pytest.raises(AppBuilderError, match="audit, artifact and run persistence"):
        StrategyServiceFactory(services=BacktestServiceOptions())

    services = BacktestServiceOptions(
        audit_service=MagicMock(spec=ExecutionAuditService),
        artifact_service=MagicMock(spec=StrategyArtifactService),
        run_service=MagicMock(spec=RunLifecycleService),
    )
    unwired_factory = StrategyServiceFactory(services=services)
    with pytest.raises(AppBuilderError, match="StrategyRuntimeBuilder"):
        unwired_factory.build_strategy_run_service_from_catalog(
            config=StrategyRunServiceConfig(strategy_id="strat-cov")
        )
    with pytest.raises(AppBuilderError, match="BacktestRuntimeBuilder"):
        unwired_factory.build_backtest_service_from_catalog(config=_base_config())

    rt_builder = MagicMock(spec=StrategyRuntimeBuilder)
    rt_builder.build_published_runtime.return_value = _make_runtime(version=3)
    wired_factory = StrategyServiceFactory(
        services=services, runtime_builder=rt_builder
    )
    svc = wired_factory.build_strategy_run_service_from_catalog(
        config=StrategyRunServiceConfig(strategy_id="strat-cov", strategy_version="3")
    )
    assert svc is not None
    rt_builder.build_published_runtime.assert_called_once_with("strat-cov", 3)

    _ = cast(MetadataService, make_metadata("stock"))
