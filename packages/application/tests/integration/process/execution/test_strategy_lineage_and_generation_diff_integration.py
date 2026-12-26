"""Integration tests for S5A: AST-scoped lineage capsule (D1) & generation diff (D5)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_application.exceptions import AppNotFoundError
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    Wave2AutomationStores,
    default_wave2_kill_switch_policy,
)
from ditto_application.processes.execution.strategy_generation_diff import (
    RECOMPUTE_SEMANTICS_NOTE,
    ActiveStrategyGenerationDiffService,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)
from ditto_application.queries.signals import SignalsQueryFacade
from ditto_application.queries.today_summary import (
    TodayStrategyDeps,
    TodaySummaryQueryService,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.reference.store import ReferenceStore
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    MacroRegimeFilterV3,
    RegimeExitBlock,
    StrategySpec,
    StrategySpecValidationError,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import (
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)


def _seed_calendar(ref: ReferenceStore, start: date, end: date) -> list[date]:
    rows: list[tuple[date, bool]] = []
    days: list[date] = []
    cur = start
    while cur <= end:
        is_open = cur.weekday() < 5
        rows.append((cur, is_open))
        if is_open:
            days.append(cur)
        cur += timedelta(days=1)
    ref.upsert_trading_calendar("SSE", rows)
    return days


def _seed_instruments(ref: ReferenceStore) -> None:
    ref.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="AlphaBank",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2010, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="000002.SZ",
                ticker="000002",
                name="BetaDev",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2010, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=3,
                vendor_code="600519.SH",
                ticker="600519",
                name="GammaLiquor",
                asset_class="stock",
                exchange="SSE",
                list_date=date(2010, 1, 1),
            ),
        ]
    )


def _write_eq_bars_and_vals(
    writer: LakePartitionWriter,
    days: list[date],
    *,
    source: str = "tushare",
) -> None:
    bar_rows = []
    val_rows = []
    for idx, day in enumerate(days):
        for iid, base_px in ((1, 10.0), (2, 20.0), (3, 30.0)):
            px = round(
                base_px + idx * (0.2 if iid == 1 else (0.1 if iid == 2 else 0.05)), 2
            )
            bar_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": day,
                    "open": px,
                    "high": px,
                    "low": px,
                    "close": px,
                    "pre_close": px,
                    "volume": 100_000.0,
                    "amount": 1_000_000.0,
                    "adj_factor": 1.0,
                    "up_limit": round(px * 1.1, 2),
                    "down_limit": round(px * 0.9, 2),
                    "limit_rule": "main_10pct",
                    "limit_source": "exchange",
                    "is_suspended": False,
                    "adj_status": "OK",
                }
            )
            val_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": day,
                    "pe": 10.0 + iid,
                    "pe_ttm": 10.0 + iid,
                    "pb": 1.5,
                    "ps": 2.0,
                    "ps_ttm": 2.0,
                    "dividend_yield": 0.02,
                    "dividend_yield_ttm": 0.02,
                    "total_market_cap": 1e10,
                    "float_market_cap": 8e9,
                    "turnover_rate": 0.02,
                    "free_float_turnover_rate": 0.02,
                    "volume_ratio": 1.0,
                    "total_shares": 1e9,
                    "float_shares": 8e8,
                    "free_float_shares": 6e8,
                }
            )
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(bar_rows),
        partition_key="2026",
        options=LakeWriteOptions(source=source),
    )
    writer.write_partition(
        "eq_valuation_daily",
        pl.DataFrame(val_rows),
        partition_key="2026",
    )


def _write_fin_metrics(
    writer: LakePartitionWriter,
    *,
    avail_date: date,
    roe_by_iid: dict[int, float],
    also_restatement_statement: bool = False,
) -> None:
    metric_cols = LAKE_SCHEMAS["fin_metric_vintages"]
    metric_rows = []
    for iid, roe in roe_by_iid.items():
        row: dict[str, object] = dict.fromkeys(metric_cols, None)
        row.update(
            {
                "instrument_id": iid,
                "period_end_date": date(2025, 12, 31),
                "available_date": avail_date,
                "first_ann_date": avail_date - timedelta(days=1),
                "ann_date": avail_date - timedelta(days=1),
                "roe_ttm": roe,
                "roa_ttm": roe * 0.5,
                "gross_margin": 0.35,
                "net_margin": 0.15,
                "debt_to_assets": 0.40,
                "current_ratio": 1.8,
                "revenue_yoy_q": 0.12,
                "net_profit_yoy_q": 0.18,
                "deducted_net_profit_yoy_q": 0.15,
                "roe_delta_yoy": 0.02,
                "roe_stability_8q": 0.85,
                "fcff_ttm": 1e8,
                "ocf_ttm": 1.5e8,
                "eps_ttm": 1.2,
                "bps": 8.0,
            }
        )
        metric_rows.append(row)
    writer.write_partition(
        "fin_metric_vintages",
        pl.DataFrame(metric_rows, schema=metric_cols),
        partition_key="all",
        options=LakeWriteOptions(allow_historical_rewrite=True),
    )
    if also_restatement_statement:
        stmt_cols = LAKE_SCHEMAS["fin_statement_vintages"]
        stmt_rows = []
        for iid, roe in roe_by_iid.items():
            srow: dict[str, object] = dict.fromkeys(stmt_cols, None)
            srow.update(
                {
                    "instrument_id": iid,
                    "period_end_date": date(2025, 12, 31),
                    "available_date": avail_date,
                    "first_ann_date": avail_date - timedelta(days=1),
                    "ann_date": avail_date - timedelta(days=1),
                    "statement_type": "income",
                    "report_type": "1",
                    "update_flag": "1",
                    "company_type": "1",
                    "period_type": "Q4",
                    "total_revenue": 1e9 * (1.0 + roe),
                    "operating_profit": 1.1e8,
                    "net_profit_parent": 1e8 * (1.0 + roe),
                    "total_assets": 5e9,
                    "total_liabilities": 2e9,
                    "parent_equity": 3e9,
                    "operating_cash_flow": 1.2e8,
                    "free_cashflow": 8e7,
                }
            )
            stmt_rows.append(srow)
        writer.write_partition(
            "fin_statement_vintages",
            pl.DataFrame(stmt_rows, schema=stmt_cols),
            partition_key="2026",
            options=LakeWriteOptions(allow_historical_rewrite=True),
        )


def _make_spec(
    *,
    strategy_id: str,
    name: str,
    expression: str,
    top_k: int = 1,
    macro_regime_filter: MacroRegimeFilterV3 = "none",
) -> StrategySpec:
    now = datetime(2026, 3, 20, 12, 0, tzinfo=UTC)
    return StrategySpec(
        strategy_id=strategy_id,
        version=1,
        name=name,
        description="S5A integration test spec",
        universe=UniverseMaskBlock(
            asset_class="stock",
            exclude_st=False,
            exclude_suspended=True,
            min_listing_days=1,
            exclude_one_word_limit=False,
        ),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="f1", expression=expression, weight=1.0),),
            composite_expression=expression,
            top_k=top_k,
        ),
        regime=RegimeExitBlock(macro_regime_filter=macro_regime_filter),
        allocation=AllocationRebalanceBlock(
            allocation_method="equal_weight",
            rebalance_freq="daily",
            enter_rank=top_k,
            exit_rank=top_k,
            max_single_weight=1.0,
        ),
        state="active",
        created_at=now,
        updated_at=now,
    )


def _build_env(tmp_path: Path):
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days = _seed_calendar(ref_store, date(2026, 3, 2), date(2026, 3, 31))
    _seed_instruments(ref_store)

    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)
    panel_builder = FactorPanelBuilder(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
    )

    ws_pool = SQLitePool(str(state_root / "workstation.sqlite"))
    strategy_store = SQLiteStrategySpecStore(ws_pool)
    strategy_store.init_schema()
    signal_store = SQLiteEodSignalStore(ws_pool)
    signal_store.init_schema()
    ws_client = SQLiteClient(ws_pool)
    paper_store = SqlitePaperSessionStore(ws_client)
    journal = SqliteAccountEventJournal(ws_client)
    operate_paper = OperatePaperSession(store=paper_store, account_journal=journal)

    stores = Wave2AutomationStores(
        strategy_store=strategy_store,
        signal_store=signal_store,
        reference_store=ref_store,
        paper_store=paper_store,
        account_journal=journal,
        catalog_store=cat_store,
    )
    wave2 = Wave2EodSignalAutomation(
        stores=stores,
        panel_builder=panel_builder,
        lake_query=lake_query,
        operate_paper=operate_paper,
        clock_fn=lambda: datetime(2026, 3, 20, 12, 30, tzinfo=UTC),
    )
    diff_service = ActiveStrategyGenerationDiffService(
        strategy_store=strategy_store,
        signal_store=signal_store,
        catalog_store=cat_store,
        wave2_automation=wave2,
    )
    signals_query = SignalsQueryFacade(
        strategy_store=strategy_store,
        signal_store=signal_store,
        reference_store=ref_store,
        account_journal=journal,
        lake_query=lake_query,
        catalog_store=cat_store,
    )
    today_query = TodaySummaryQueryService(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
        account_journal=journal,
        strategy_deps=TodayStrategyDeps(
            strategy_store=strategy_store,
            signal_store=signal_store,
        ),
    )
    return (
        days,
        writer,
        cat_store,
        strategy_store,
        signal_store,
        wave2,
        diff_service,
        signals_query,
        today_query,
    )


def test_lineage_capsule_distinguishes_statutory_vendor_modeled_and_emergency(
    tmp_path: Path,
) -> None:
    (
        days,
        writer,
        _cat_store,
        strategy_store,
        _signal_store,
        wave2,
        _diff_service,
        signals_query,
        today_query,
    ) = _build_env(tmp_path)
    target_day = days[-5]
    _write_eq_bars_and_vals(writer, days[: days.index(target_day) + 1])

    # 1. Pure price/volume strategy -> statutory_exchange only
    pv_spec = _make_spec(
        strategy_id="strat_pv",
        name="Pure PriceVol",
        expression="eq.close / eq.pe_ttm",
        top_k=1,
    )
    strategy_store.save(pv_spec)
    pkg = wave2.generate_signal_package(pv_spec, signal_date=target_day)
    assert pkg.data_lineage_summary is not None
    assert pkg.data_lineage_summary.authority_tiers == ("statutory_exchange",)
    assert pkg.data_lineage_summary.referenced_dataset_count == 2
    assert pkg.data_lineage_summary.emergency_provenance_datasets == ()

    sig_view = signals_query.get_today_signals(signal_date=target_day)
    assert sig_view.signals
    assert all(row.price_increment == 0.01 for row in sig_view.signals)
    assert sig_view.data_lineage_summary is not None
    assert sig_view.data_lineage_summary.authority_tiers == ("statutory_exchange",)
    assert sig_view.data_lineage_summary.emergency_provenance_datasets == ()

    today_view = today_query.get_summary(clock=QueryClock.post_close(target_day))
    assert today_view.data_lineage_summary is not None
    assert today_view.data_lineage_summary.authority_tiers == ("statutory_exchange",)

    # 2. Add strategy referencing vendor_modeled chip table
    chip_spec = _make_spec(
        strategy_id="strat_chip",
        name="Chip Momentum",
        expression="eq.winner_rate",
        top_k=1,
    )
    strategy_store.save(chip_spec)
    chip_sig_view = signals_query.get_today_signals(
        signal_date=target_day, strategy_id="strat_chip"
    )
    assert chip_sig_view.data_lineage_summary is not None
    assert "vendor_modeled" in chip_sig_view.data_lineage_summary.authority_tiers

    # 3. Rewrite eq_bar_daily with eltdx_emergency source -> emergency badge appears
    _write_eq_bars_and_vals(
        writer,
        days[: days.index(target_day) + 1],
        source="eltdx_emergency",
    )
    emerg_view = signals_query.get_today_signals(
        signal_date=target_day, strategy_id="strat_pv"
    )
    assert emerg_view.data_lineage_summary is not None
    assert emerg_view.data_lineage_summary.emergency_provenance_datasets == (
        "eq_bar_daily",
    )


def test_generation_diff_ignores_unrelated_c3_and_pinpoints_restated_financials(
    tmp_path: Path,
) -> None:
    (
        days,
        writer,
        _cat_store,
        strategy_store,
        signal_store,
        wave2,
        diff_service,
        _signals_query,
        _today_query,
    ) = _build_env(tmp_path)
    target_day = days[-5]
    _write_eq_bars_and_vals(writer, days[: days.index(target_day) + 1])
    _write_fin_metrics(
        writer,
        avail_date=days[2],
        roe_by_iid={1: 0.30, 2: 0.15, 3: 0.05},
        also_restatement_statement=True,
    )

    pv_spec = _make_spec(
        strategy_id="strat_pv_only",
        name="PV Only",
        expression="eq.close",
        top_k=1,
    )
    fin_spec = _make_spec(
        strategy_id="strat_fin_roe",
        name="ROE Quality",
        expression="fin.roe_ttm",
        top_k=1,
    )
    strategy_store.save(pv_spec)
    strategy_store.save(fin_spec)

    pv_pkg = wave2.generate_signal_package(pv_spec, signal_date=target_day)
    fin_pkg = wave2.generate_signal_package(fin_spec, signal_date=target_day)
    assert [i.instrument_id for i in fin_pkg.items if i.target_weight > 0] == [1]

    # Mutate an unrelated C3 dataset (eq_dragon_tiger_seat_daily)
    writer.write_partition(
        "eq_dragon_tiger_seat_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [target_day],
                "side": ["buy"],
                "seat_name": ["InstA"],
                "reason": ["limit"],
                "buy_amount": [1e7],
                "sell_amount": [0.0],
                "net_buy_amount": [1e7],
            },
            schema=LAKE_SCHEMAS["eq_dragon_tiger_seat_daily"],
        ),
        partition_key="2026",
    )

    pv_diff = diff_service.compute_diff("strat_pv_only", signal_date=target_day)
    assert pv_diff.changed_candidate_datasets == ()
    assert pv_diff.added_items == ()
    assert pv_diff.removed_items == ()
    assert pv_diff.reweighted_items == ()
    assert pv_diff.has_material_diff is False
    assert pv_diff.max_abs_weight_delta == 0.0
    assert pv_diff.recompute_semantics_note == RECOMPUTE_SEMANTICS_NOTE

    # Restate financial statements + metrics so instrument 3 overtakes instrument 1
    _write_fin_metrics(
        writer,
        avail_date=days[2],
        roe_by_iid={1: 0.05, 2: 0.15, 3: 0.45},
        also_restatement_statement=True,
    )

    fin_diff = diff_service.compute_diff("strat_fin_roe", signal_date=target_day)
    assert "fin_statement_vintages" in fin_diff.changed_candidate_datasets
    assert "fin_metric_vintages" in fin_diff.changed_candidate_datasets
    assert set(fin_diff.changed_candidate_datasets) <= set(fin_diff.referenced_datasets)
    assert (
        fin_diff.current_max_lake_generation_id
        == fin_diff.data_lineage_summary.max_lake_generation_id
    )
    assert "eq_dragon_tiger_seat_daily" not in fin_diff.changed_candidate_datasets
    assert [i.instrument_id for i in fin_diff.added_items] == [3]
    assert [i.instrument_id for i in fin_diff.removed_items] == [1]
    assert fin_diff.has_material_diff is True
    assert fin_diff.max_abs_weight_delta == pytest.approx(1.0)

    # Side-effect-free guarantee: persisted EodSignalPackage is untouched!
    persisted_after = signal_store.list_by_date(target_day, strategy_id="strat_fin_roe")
    assert len(persisted_after) == 1
    assert persisted_after[0].package_id == fin_pkg.package_id
    assert [
        i.instrument_id for i in persisted_after[0].items if i.target_weight > 0
    ] == [1]
    # PV package also untouched
    assert (
        signal_store.list_by_date(target_day, strategy_id="strat_pv_only")[0].package_id
        == pv_pkg.package_id
    )


@pytest.mark.pit
def test_pit_preopen_and_historical_lineage_do_not_leak_future_metadata(
    tmp_path: Path,
) -> None:
    (
        days,
        writer,
        _cat_store,
        strategy_store,
        signal_store,
        wave2,
        _diff_service,
        signals_query,
        today_query,
    ) = _build_env(tmp_path)
    day_d = days[-6]
    day_d_plus = days[-1]
    _write_eq_bars_and_vals(writer, days[: days.index(day_d) + 1])

    spec = _make_spec(
        strategy_id="strat_pit",
        name="PIT Strategy",
        expression="eq.close",
        top_k=1,
    )
    strategy_store.save(spec)

    # Emit POST_CLOSE(D) with eltdx_emergency provenance
    wave2.on_eod_signal_ready(
        day_d,
        data_provenance={"eq_bar_daily": "eltdx_emergency"},
    )

    # PRE_OPEN(D) must NOT see POST_CLOSE(D)'s emergency provenance
    pre_view = today_query.get_summary(clock=QueryClock.pre_open(day_d))
    assert pre_view.data_lineage_summary is not None
    assert pre_view.data_lineage_summary.emergency_provenance_datasets == ()

    # POST_CLOSE(D) DOES see POST_CLOSE(D)'s emergency provenance
    post_view = today_query.get_summary(clock=QueryClock.post_close(day_d))
    assert post_view.data_lineage_summary is not None
    assert post_view.data_lineage_summary.emergency_provenance_datasets == (
        "eq_bar_daily",
    )
    assert post_view.data_lineage_summary.emergency_provenance_sources == (
        "eltdx_emergency",
    )

    # Advance live watermarks to D+5 with clean tushare source -> historical D
    # query MUST remain pinned to D (no aligned_business_date > D)
    _write_eq_bars_and_vals(writer, days[: days.index(day_d_plus) + 1])
    hist_sig_view = signals_query.get_today_signals(
        signal_date=day_d, strategy_id="strat_pit"
    )
    assert hist_sig_view.data_lineage_summary is not None
    assert hist_sig_view.data_lineage_summary.aligned_business_date == day_d
    assert hist_sig_view.data_lineage_summary.emergency_provenance_datasets == (
        "eq_bar_daily",
    )

    # Archiving strat_pit must not drop its historical signal_date lineage
    archived = strategy_store.archive_strategy(
        "strat_pit", now=datetime(2026, 3, 25, 12, 0, tzinfo=UTC)
    )
    assert archived is not None
    hist_after_archive = signals_query.get_today_signals(signal_date=day_d)
    assert any(
        s.strategy_id == "strat_pit"
        for s in hist_after_archive.strategy_lineage_summaries
    )
    assert signal_store.list_by_date(day_d, strategy_id="strat_pit")


def test_generation_diff_respects_kill_switch_tz_fallback_and_fail_closed_spec(
    tmp_path: Path,
) -> None:
    (
        days,
        writer,
        cat_store,
        strategy_store,
        signal_store,
        wave2,
        diff_service,
        _signals_query,
        _today_query,
    ) = _build_env(tmp_path)
    target_day = days[-5]
    _write_eq_bars_and_vals(writer, days[: days.index(target_day) + 1])

    # Wire KillSwitch with industry cap breached (single stock = 100% > 0.25)
    gated_wave2 = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strategy_store,
            signal_store=signal_store,
            reference_store=wave2.paper_executor._reference_store,
            paper_store=wave2.paper_executor._paper_store,
            account_journal=wave2.paper_executor._account_journal,
            catalog_store=cat_store,
        ),
        panel_builder=wave2.signal_generator._panel_builder,
        lake_query=wave2.signal_generator._lake_query,
        operate_paper=wave2.paper_executor._operate_paper,
        kill_switch_policy=default_wave2_kill_switch_policy(),
        clock_fn=lambda: datetime(2026, 3, 20, 12, 30, tzinfo=UTC),
    )
    gated_diff = ActiveStrategyGenerationDiffService(
        strategy_store=strategy_store,
        signal_store=signal_store,
        catalog_store=cat_store,
        wave2_automation=gated_wave2,
    )
    spec = StrategySpec(
        strategy_id="strat_gated",
        version=1,
        name="Industry Capped",
        description="KillSwitch parity test",
        universe=UniverseMaskBlock(
            asset_class="stock",
            exclude_st=False,
            exclude_suspended=True,
            min_listing_days=1,
            exclude_one_word_limit=False,
        ),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="f1", expression="eq.close", weight=1.0),),
            composite_expression="eq.close",
            top_k=1,
        ),
        regime=RegimeExitBlock(),
        allocation=AllocationRebalanceBlock(
            allocation_method="equal_weight",
            rebalance_freq="daily",
            enter_rank=1,
            exit_rank=1,
            max_single_weight=1.0,
            max_industry_weight=0.25,
        ),
        state="active",
        created_at=datetime(2026, 3, 20, 12, 0, tzinfo=UTC),
        updated_at=datetime(2026, 3, 20, 12, 0, tzinfo=UTC),
    )
    strategy_store.save(spec)
    receipt = gated_wave2.on_eod_signal_ready(target_day)
    assert len(receipt.generated_packages) == 1

    # Unchanged lake -> recompute applies same KillSwitch -> zero material diff!
    diff = gated_diff.compute_diff("strat_gated", signal_date=target_day)
    assert diff.has_material_diff is False
    assert diff.added_items == ()

    # Timezone-aware UTC comparison for legacy package without dataset_generations
    shanghai_created = datetime(2020, 1, 1, 20, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert cat_store.has_generation_committed_after(
        "eq_bar_daily", committed_after=shanghai_created
    )

    # Fail-closed when exact spec_hash/version is missing
    orphan_pkg = EodSignalPackage(
        package_id="pkg-orphan",
        strategy_id="strat_gated",
        strategy_version=99,
        strategy_name="Orphan",
        signal_date=target_day - timedelta(days=1),
        intended_trade_date=target_day,
        spec_hash="deadbeef" * 8,
        created_at=datetime(2026, 3, 19, 12, 0, tzinfo=UTC),
        items=(),
    )
    signal_store.save_package(orphan_pkg)
    with pytest.raises(AppNotFoundError):
        diff_service.compute_diff(
            "strat_gated", signal_date=target_day - timedelta(days=1)
        )


@pytest.mark.integration
@pytest.mark.pit
def test_latest_queue_obeys_clock_and_does_not_step_over_a_real_zero(
    tmp_path: Path,
) -> None:
    days, writer, _, strategy_store, signal_store, wave2, _, query, _today = _build_env(
        tmp_path
    )
    signal_day, zero_day, future = days[-5], days[-3], days[-1]
    _write_eq_bars_and_vals(writer, days)
    empty = query.get_today_signals(signal_date=signal_day, is_latest_visible=True)
    assert empty.active_strategy_count == 0
    assert not empty.has_package
    strategy_store.save(
        _make_spec(strategy_id="queue", name="Queue", expression="eq.close", top_k=2)
    )
    wave2.on_eod_signal_ready(signal_day)
    pkg = signal_store.list_by_date(signal_day)[0]
    assert len(pkg.items) == 2
    signal_store.save_package(
        replace(
            pkg, signal_date=future, intended_trade_date=future, package_id="future"
        )
    )
    clock = QueryClock.post_close(zero_day)
    exact = query.get_today_signals(signal_date=zero_day, valuation_clock=clock)
    assert not exact.has_package
    latest = query.get_today_signals(
        signal_date=zero_day, valuation_clock=clock, is_latest_visible=True
    )
    assert latest.has_package
    assert latest.signal_date == signal_day
    assert [s.signal_id for s in latest.signals] == [s.signal_id for s in pkg.items]
    assert not query.get_today_signals(
        signal_date=signal_day,
        valuation_clock=QueryClock.pre_open(signal_day),
        is_latest_visible=True,
    ).has_package
    signal_store.save_package(
        replace(
            pkg,
            signal_date=zero_day,
            intended_trade_date=future,
            items=(),
            package_id="zero",
        )
    )
    zero = query.get_today_signals(
        signal_date=zero_day, valuation_clock=clock, is_latest_visible=True
    )
    assert zero.has_package
    assert zero.signal_date == zero_day
    assert not zero.signals
    still_prior = query.get_today_signals(
        signal_date=zero_day,
        valuation_clock=QueryClock.pre_open(zero_day),
        is_latest_visible=True,
    )
    assert still_prior.signal_date == signal_day
    assert still_prior.signals == latest.signals


@pytest.mark.parametrize("stored", ["2025-02-29", "20251231"])
def test_latest_signal_day_rejects_noncanonical_or_invalid_storage(
    tmp_path: Path, stored: str
) -> None:
    pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    try:
        store = SQLiteEodSignalStore(pool)
        store.init_schema()
        pool.execute(
            """INSERT INTO eod_signal_package
               (package_id, strategy_id, strategy_version, signal_date,
                intended_trade_date, spec_hash, created_at, payload_json)
               VALUES ('a', 'q', 1, ?, '2026-01-06', 'h',
                       '2026-01-05T20:00:00', '{}')""",
            [stored],
        )
        pool.commit()
        with pytest.raises(StrategySpecValidationError, match="stored signal date"):
            store.previous_package_date(date(2026, 1, 6), strategy_id="q")
    finally:
        pool.close_all()
