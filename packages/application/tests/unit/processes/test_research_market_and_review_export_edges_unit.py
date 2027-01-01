"""Unit tests for research/market/calendar workspace edges & review markdown export."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import polars as pl
import pytest
from ditto_analysis.review_cockpit.tag_expectancy import TagExpectancyRow
from ditto_application.contracts.intraday_tca import IntradayTcaLoaderPort
from ditto_application.exceptions import AppCommandError, AppNotFoundError
from ditto_application.processes.markets.calendar_workspace import (
    CreateCalendarCustomEventCommand,
    MarketsCalendarService,
    UpdateCalendarCustomEventCommand,
    _parse_date,
)
from ditto_application.processes.markets.market_workspace import (
    CreateObservationCommand,
    MarketWorkspaceService,
    UpsertWatchlistItemCommand,
)
from ditto_application.processes.research.workspace import (
    _derive_monthly_points_from_diagnostics,
    _deserialize_bars,
    _deserialize_locked_decision,
    _deserialize_outcome,
    _extract_study_observations,
    _loads_dict,
    _loads_str_tuple,
)
from ditto_application.queries.live_backtest_drift import LiveBacktestDriftQueryService
from ditto_application.queries.review_cockpit import (
    ReviewCockpitQueryService,
    ReviewCockpitView,
)
from ditto_application.queries.review_markdown_export import (
    ReviewMarkdownExportQueryService,
    ReviewMarkdownExportRequest,
    _fmt_cny,
    render_periodic_review_markdown,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.market_workspace import SqliteMarketWorkspaceStore
from ditto_execution.storage.sqlite.schema import EXECUTION_DDL
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_features.evaluation.practical_diagnostics import (
    PracticalFactorDiagnostics,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_kernel.scalars import finite_float as _safe_float
from ditto_platform.foundation.db import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.specs.store import (
    SQLiteEodSignalStore,
    SQLiteScreenerStore,
)

NOW = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)


def test_research_workspace_deserialization_and_diagnostics_helpers() -> None:
    """Exercise JSON/bar/decision/outcome helpers and monthly diagnostics derivation."""
    assert _loads_str_tuple("bad-json") == ()
    assert _loads_str_tuple('{"not":"list"}') == ()
    assert _loads_dict("bad-json") == {}
    assert _loads_dict("[1,2]") == {}

    assert _extract_study_observations({"monthly_observations": "bad"}) == ()
    obs = _extract_study_observations(
        {
            "monthly_observations": [
                "not-a-map",
                {"month": 123, "raw_ic": 0.1},
                {
                    "month": "2026-01",
                    "raw_ic": 0.08,
                    "post_filter_ic": 0.06,
                    "regime": "bull",
                    "q4_return": 0.02,
                    "q5_return": 0.05,
                },
            ]
        }
    )
    assert len(obs) == 1
    assert obs[0].month == "2026-01"

    assert _deserialize_bars("bad-json") == ()
    assert _deserialize_bars("{}") == ()
    assert _deserialize_locked_decision(None) is None
    assert _deserialize_locked_decision("{}") is None
    dec = _deserialize_locked_decision(
        '{"decision_step":2,"action":"hold","rationale":"ok","locked_at":"2026-12-16"}'
    )
    assert dec is not None
    assert dec.decision_step == 2

    assert _deserialize_outcome(None) is None
    assert _deserialize_outcome("{}") is None
    outcome = _deserialize_outcome(
        '{"decision_step":2,"decision_price":10.0,"final_price":11.0,'
        '"max_favorable_price":12.0,"max_adverse_price":9.5,'
        '"subsequent_return_pct":10.0,"action_return_pct":10.0,'
        '"future_bars":[{"bar_index":3,"timestamp":"2026-12-17","open":10.5,'
        '"high":11.2,"low":10.1,"close":11.0,"volume":500}]}'
    )
    assert outcome is not None
    assert len(outcome.future_bars) == 1

    # _derive_monthly_points_from_diagnostics: empty & multi-month Q5/Q4
    empty_diag = cast(
        PracticalFactorDiagnostics,
        SimpleNamespace(dates=(), quantile_nav={}, monthly_ic=()),
    )
    assert _derive_monthly_points_from_diagnostics(empty_diag) == ()

    diag = cast(
        PracticalFactorDiagnostics,
        SimpleNamespace(
            dates=("2026-01-15", "2026-01-30", "2026-02-15", "2026-02-28"),
            quantile_nav={
                4: (1.01, 1.02, 1.03, 1.04),
                5: (1.02, 1.05, None, None),
            },
            monthly_ic=(SimpleNamespace(year=2026, month=1, mean_ic=0.05),),
        ),
    )
    pts = _derive_monthly_points_from_diagnostics(diag)
    assert len(pts) == 1
    assert pts[0].month == "2026-01"
    assert pts[0].q5_return == pytest.approx(0.05)
    assert pts[0].q4_return == pytest.approx(0.02)
    assert pts[0].rank_ic == pytest.approx(0.05)


def _exercise_market_workspace_edges(
    mw: MarketWorkspaceService,
    writer: LakePartitionWriter,
) -> None:
    assert mw._resolve_clock(None).as_of_date == NOW.date()

    # Validation & not-found errors
    with pytest.raises(AppCommandError, match="positive"):
        mw.upsert_watchlist_item(UpsertWatchlistItemCommand(instrument_id=0))
    with pytest.raises(AppCommandError, match="positive"):
        mw.batch_upsert_watchlist_items([UpsertWatchlistItemCommand(instrument_id=0)])
    with pytest.raises(AppNotFoundError):
        mw.delete_watchlist_item(999999)
    with pytest.raises(AppCommandError, match="positive"):
        mw.create_observation(
            CreateObservationCommand(
                instrument_id=0,
                basis_close_date="2026-12-15",
                earliest_executable_date="2026-12-16",
            )
        )
    with pytest.raises(AppCommandError, match="YYYY-MM-DD"):
        mw.create_observation(
            CreateObservationCommand(
                instrument_id=600519,
                basis_close_date="bad-date",
                earliest_executable_date="2026-12-16",
            )
        )
    with pytest.raises(AppNotFoundError):
        mw.delete_observation("missing-obs")
    with pytest.raises(AppCommandError, match="positive"):
        mw.get_instrument_dual_context(0)

    # Watchlist-only then observation candidate + suspended equity bar
    mw.batch_upsert_watchlist_items(
        [UpsertWatchlistItemCommand(instrument_id=600519, thesis="Watchlist only")]
    )
    ctx_wl = mw.get_instrument_dual_context(600519)
    assert ctx_wl.candidate_object is not None
    assert ctx_wl.candidate_object.source == "watchlist"
    assert ctx_wl.is_suspended is False
    # No holiday calendar is loaded. Do not suggest the next weekday.
    assert ctx_wl.next_trading_date is None
    assert ctx_wl.candidate_object.temporal_context.earliest_executable_date is None

    mw.create_observation(
        CreateObservationCommand(
            instrument_id=600519,
            basis_close_date="2026-12-15",
            earliest_executable_date="2026-12-16",
            thesis="Obs thesis",
        )
    )
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [600519],
                "trade_date": [date(2026, 12, 15)],
                "open": [1500.0],
                "high": [1500.0],
                "low": [1500.0],
                "close": [1500.0],
                "pre_close": [1500.0],
                "volume": [0.0],
                "amount": [0.0],
                "adj_factor": [1.0],
                "up_limit": [1650.0],
                "down_limit": [1350.0],
                "limit_rule": ["10pct"],
                "is_suspended": [True],
                "adj_status": ["OK"],
            }
        ),
        partition_key="2026",
    )
    ctx_obs = mw.get_instrument_dual_context(
        600519, clock=QueryClock.post_close(date(2026, 12, 16))
    )
    assert ctx_obs.candidate_object is not None
    assert ctx_obs.candidate_object.source == "observation"
    assert ctx_obs.is_suspended is True


def _exercise_calendar_workspace_edges(
    cal: MarketsCalendarService,
    journal: SqliteAccountEventJournal,
    control: ReferenceStore,
    writer: LakePartitionWriter,
) -> None:
    journal.create_account(
        AccountDefinition(
            account_id="paper-cal",
            name="Paper",
            kind=AccountKind.PAPER,
            opened_at=NOW,
            currency="CNY",
        )
    )
    m_acct = journal.create_account(
        AccountDefinition(
            account_id="manual-cal",
            name="Manual",
            kind=AccountKind.MANUAL,
            opened_at=NOW,
            currency="CNY",
        )
    )
    journal.create_account(
        AccountDefinition(
            account_id="manual-empty",
            name="Empty",
            kind=AccountKind.MANUAL,
            opened_at=NOW,
            currency="CNY",
        )
    )
    journal.append(
        create_account_event(
            account=m_acct,
            draft=AccountEventDraft(
                event_id="c-open",
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-12-01",
                settlement_date="2026-12-01",
                recorded_at=NOW,
                idempotency_key="c-open",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("200000"),
                net_cash=Decimal("200000"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=m_acct,
            draft=AccountEventDraft(
                event_id="c-buy",
                event_type=AccountEventType.BUY,
                trade_date="2026-12-05",
                settlement_date="2026-12-05",
                recorded_at=NOW,
                idempotency_key="c-buy",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(600519),
                quantity=Decimal("100"),
                price=Decimal("1500"),
                gross_amount=Decimal("150000"),
                net_cash=Decimal("-150000"),
            ),
        )
    )

    control.upsert_trading_calendar(
        "SSE",
        [(date(2026, 12, d), date(2026, 12, d).weekday() < 5) for d in range(1, 31)],
    )
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [600519, 600519],
                "event_type": ["forecast", "forecast"],
                "period_end_date": [date(2026, 9, 30), date(2026, 6, 30)],
                "ann_date": [date(2026, 12, 15), date(2026, 11, 1)],
                "available_date": [date(2026, 12, 16), date(2026, 11, 2)],
                "event_key": ["fe-1", "fe-2"],
                "event_stage": ["forecast", "forecast"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
                "net_profit_yoy_min": [10.0, 5.0],
                "net_profit_yoy_max": [20.0, 10.0],
                "net_profit_min": [1e9, 1e9],
                "net_profit_max": [2e9, 2e9],
                "total_revenue": [1e10, 1e10],
                "net_profit_parent": [1.5e9, 1.2e9],
                "summary": ["预增", "out-of-range"],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "corp_repurchase_events",
        pl.DataFrame(
            {
                "instrument_id": [600519],
                "ann_date": [date(2026, 12, 15)],
                "available_date": [date(2026, 12, 16)],
                "event_key": ["cr-1"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "cutoff_date": [date(2026, 12, 31)],
                "expiration_date": [date(2027, 6, 30)],
                "stage": ["实施"],
                "repurchased_shares": [100000.0],
                "amount": [1.5e8],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [600519],
                "ann_date": [date(2026, 12, 15)],
                "available_date": [date(2026, 12, 16)],
                "event_key": ["ci-1"],
                "event_stage": ["actual"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "holder_name": ["大股东A"],
                "holder_type": ["G"],
                "trade_direction": ["decrease"],
                "change_shares": [50000.0],
                "change_ratio": [0.005],
                "post_trade_shares": [1000000.0],
                "post_trade_holding_ratio": [0.10],
                "avg_price": [1500.0],
                "begin_date": [date(2026, 12, 15)],
                "close_date": [date(2026, 12, 15)],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [600519],
                "ann_date": [date(2026, 12, 1)],
                "available_date": [date(2026, 12, 2)],
                "event_key": ["cu-1"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "unlock_date": [date(2026, 11, 1)],
                "unlock_shares": [1000.0],
                "unlock_share_ratio": [0.02],
                "holder_name": ["HolderOld"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
        partition_key="all",
    )

    cal_view = cal.get_calendar(
        start_date=date(2026, 12, 15),
        end_date=date(2026, 12, 20),
        clock=QueryClock.post_close(date(2026, 12, 16)),
        account_id="manual-cal",
    )
    cats = {ev.category for ev in cal_view.events}
    assert {"earnings", "repurchase", "holder_trade"} <= cats

    cal.get_calendar(
        start_date=date(2026, 12, 15),
        end_date=date(2026, 12, 20),
        account_id="ALL_MANUAL",
        holdings_only=True,
    )
    with pytest.raises(AppCommandError, match="non-empty"):
        cal.create_custom_event(
            CreateCalendarCustomEventCommand(event_date="2026-12-18", title="   ")
        )
    with pytest.raises(AppCommandError, match="YYYY-MM-DD"):
        cal.create_custom_event(
            CreateCalendarCustomEventCommand(event_date="bad-date", title="Note")
        )
    created = cal.create_custom_event(
        CreateCalendarCustomEventCommand(event_date="2026-12-18", title="Memo")
    )
    with pytest.raises(AppNotFoundError):
        cal.update_custom_event(
            "missing-ev", UpdateCalendarCustomEventCommand(title="X")
        )
    with pytest.raises(AppCommandError, match="non-empty"):
        cal.update_custom_event(
            created.event_id, UpdateCalendarCustomEventCommand(title="   ")
        )
    with pytest.raises(AppNotFoundError):
        cal.delete_custom_event("missing-ev")


def test_market_and_calendar_workspace_service_edge_and_lake_event_branches(
    tmp_path: Path,
) -> None:
    """Exercise market_workspace & calendar_workspace edge/fallback/error branches."""
    assert _safe_float(None) is None
    assert _safe_float(True) is None
    assert _safe_float("bad") is None
    assert _parse_date("2026-12-20") == date(2026, 12, 20)
    assert _parse_date("not-a-date") is None
    assert _parse_date(123) is None

    trading_pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    t_client = SQLiteClient(trading_pool)
    t_client.executescript(EXECUTION_DDL)
    t_client.commit()
    journal = SqliteAccountEventJournal(t_client, ensure_schema=False)
    plan_store = SqliteSignalExecutionPlanStore(t_client, ensure_schema=False)
    market_store = SqliteMarketWorkspaceStore(t_client, ensure_schema=False)

    meta_pool = SQLitePool(str(tmp_path / "meta.sqlite"))
    screener_store = SQLiteScreenerStore(meta_pool)
    screener_store.init_schema()
    signal_store = SQLiteEodSignalStore(meta_pool)
    signal_store.init_schema()

    control = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    control.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=600519,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2001, 8, 27),
                is_active=True,
                price_limit_rate=0.10,
            )
        ]
    )
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=control,
    )

    try:
        mw = MarketWorkspaceService(
            account_journal=journal,
            market_store=market_store,
            plan_store=plan_store,
            screener_store=screener_store,
            signal_store=signal_store,
            catalog_store=cat_store,
            lake_query=lake_query,
            clock_fn=lambda: NOW,
        )
        _exercise_market_workspace_edges(mw, writer)

        cal = MarketsCalendarService(
            lake_query=lake_query,
            reference_store=control,
            account_journal=journal,
            plan_store=plan_store,
            market_store=market_store,
            clock_fn=lambda: NOW,
        )
        _exercise_calendar_workspace_edges(cal, journal, control, writer)
    finally:
        trading_pool.close_all()
        meta_pool.close_all()


def test_review_markdown_export_renders_all_optional_sections_and_error_fallbacks() -> (
    None
):
    """Cover waterfall, style=None, tca=None, tags, drift=None & fallback paths."""
    assert _fmt_cny(None) == "N/A"

    wf_step = SimpleNamespace(
        step_index=1,
        step_kind="delta",
        label="滑点损耗",
        start_value=0.05,
        delta_return=-0.01,
        end_value=0.04,
        detail_note="成交价差",
    )
    cockpit_ns = SimpleNamespace(
        account_id="manual-1",
        account_kind="manual",
        start_date=date(2026, 5, 1),
        end_date=date(2026, 5, 31),
        trade_count=5,
        r_sample_count=4,
        opening_valuation_complete=True,
        ending_valuation_complete=True,
        daily_valuation_complete=True,
        opening_quote_date=date(2026, 4, 30),
        ending_quote_date=date(2026, 5, 29),
        required_position_count=1,
        valued_position_count=1,
        missing_quote_instruments=(),
        cash_reconciled=True,
        cash_identity=SimpleNamespace(
            reconciles=False,
            discrepancy=12.5,
            opening_equity=100000.0,
            net_external_inflow=0.0,
            net_pnl_after_fees=1500.0,
            ending_equity=101512.5,
            total_change=1512.5,
            opening_valuation_complete=True,
            ending_valuation_complete=True,
            daily_valuation_complete=True,
            cash_reconciled=False,
            missing_quote_instruments=(),
        ),
        alpha_waterfall=SimpleNamespace(
            model_return=0.05,
            paper_return=0.04,
            manual_return=0.03,
            total_gap_return=-0.02,
            identity_error=0.0,
            steps=(wf_step,),
        ),
        comparability=SimpleNamespace(
            missing_comparators=(),
            model_basis="close",
            veto_counterfactual_rule="hold",
        ),
        brinson=SimpleNamespace(
            periods_count=3,
            benchmark_index_code="000300.SH",
            benchmark_caliber="equal_weight_fallback",
            benchmark_fallback_reason=(
                "cash_proxy_missing_prices(1/3 periods)+index_weights(2/3 periods)"
                "+index_constituent_prices_missing(1/3 periods)"
            ),
            portfolio_return=0.03,
            benchmark_return=0.01,
            excess_return=0.02,
            total_allocation=0.01,
            total_selection=0.01,
            total_interaction=0.0,
            residual_error=0.0,
            buckets=(),
        ),
        style_attribution=None,
        top_contributors=(),
        plan_deviations=(
            SimpleNamespace(
                observation_date=date(2026, 5, 10),
                instrument_id=101,
                status="confirmed_deviation",
                status_note="追高",
                plan_text="回踩买",
            ),
            SimpleNamespace(
                observation_date=date(2026, 5, 12),
                instrument_id=102,
                status="unlinked_record",
                status_note="未执行",
                plan_text="突破买",
            ),
        ),
    )
    cockpit_full = cast(ReviewCockpitView, cockpit_ns)
    tags = (
        TagExpectancyRow(
            tag="chasing_high",
            is_preset=True,
            is_discipline_violation=True,
            trade_count=2,
            win_count=0,
            loss_count=2,
            win_rate=0.0,
            avg_win_pnl=0.0,
            avg_loss_pnl=-400.0,
            payoff_ratio=None,
            total_net_pnl=-800.0,
            r_sample_count=2,
            expectancy_r=-1.0,
            avg_mae_r=-1.2,
            avg_mfe_r=0.2,
        ),
    )
    rendered = render_periodic_review_markdown(
        cockpit=cockpit_full,
        tag_stats=tags,
        intraday_tca=None,
        drift=None,
    )
    assert "滑点损耗" in rendered.markdown
    assert "风格面板样本不足" in rendered.markdown
    assert "暂未生成日内 TCA" in rendered.markdown
    assert "违纪标签整改" in rendered.markdown
    assert "资金恒等式核对" in rendered.markdown
    assert "1/3 个时段以零收益现金代理" in rendered.markdown
    assert "2/3 个时段采用指数权重" in rendered.markdown
    assert "1/3 个时段指数成分股价格缺失" in rendered.markdown
    cockpit_ns.brinson.benchmark_fallback_reason = (
        "equal_weight_fallback(1/3 periods)+index_weights(2/3 periods)"
        "+no_pit_visible_index_weights(1/3 periods)"
    )
    mixed = render_periodic_review_markdown(
        cockpit=cockpit_full, tag_stats=tags, intraday_tca=None, drift=None
    ).markdown
    assert "1/3 个时段采用行业等权" in mixed
    assert "2/3 个时段采用指数权重" in mixed
    assert "1/3 个时段无当时可见的指数权重" in mixed
    for count, reason in (
        (3, "no_active_portfolio_periods"),
        (0, None),
        (0, "no_active_portfolio_periods"),
    ):
        cockpit_ns.brinson.periods_count = count
        cockpit_ns.brinson.benchmark_fallback_reason = reason
        empty = render_periodic_review_markdown(
            cockpit=cockpit_full, tag_stats=tags, intraday_tca=None, drift=None
        ).markdown
        assert empty.count("没有可供比较的归因时段") == 2
        assert "no_active_portfolio_periods" not in empty
        assert "| 组合收益 | 基准收益 | 超额收益 |" not in empty
    assert "最新账本修订" in rendered.markdown
    assert "计划偏差复盘" in rendered.markdown
    assert "未关联计划核查" in rendered.markdown
    assert "本期计划日后未见该标的买卖" in rendered.markdown
    assert "跳过实盘-回测漂移对账" in rendered.markdown

    # Clean cockpit with zero action items triggers default checklist items
    cockpit_clean = cast(
        ReviewCockpitView,
        SimpleNamespace(
            **{
                **cockpit_ns.__dict__,
                "cash_identity": SimpleNamespace(
                    reconciles=True,
                    discrepancy=0.0,
                    opening_equity=100000.0,
                    net_external_inflow=0.0,
                    net_pnl_after_fees=0.0,
                    ending_equity=100000.0,
                    total_change=0.0,
                    opening_valuation_complete=True,
                    ending_valuation_complete=True,
                    daily_valuation_complete=True,
                    cash_reconciled=True,
                    missing_quote_instruments=(),
                ),
                "plan_deviations": (),
            }
        ),
    )
    clean_md = render_periodic_review_markdown(cockpit=cockpit_clean, tag_stats=())
    assert "归档本周期复盘文档" in clean_md.markdown

    # QueryService gracefully degrades when intraday_tca_loader or drift_query raises
    class _StubCockpitSvc:
        def get_cockpit(self, **_kw: object) -> ReviewCockpitView:
            return cockpit_clean

        def get_tag_stats(self, **_kw: object) -> tuple[TagExpectancyRow, ...]:
            return ()

    class _FailDriftSvc:
        def get_drift(self, **_kw: object) -> object:
            raise ValueError("no drift")

    def _fail_tca(**_kw: object) -> object:
        raise ValueError("no tca")

    exp_svc = ReviewMarkdownExportQueryService(
        cockpit_query=cast(ReviewCockpitQueryService, _StubCockpitSvc()),
        drift_query=cast(LiveBacktestDriftQueryService, _FailDriftSvc()),
        intraday_tca_loader=cast(IntradayTcaLoaderPort, _fail_tca),
    )
    out = exp_svc.export_markdown(
        ReviewMarkdownExportRequest(
            account_id="manual-1",
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
            paper_account_id="paper-1",
        )
    )
    assert out.filename.endswith(".md")


def test_workspace_ablation_and_blind_replay_fail_closed_on_mistyped_payloads(
    tmp_path: Path,
) -> None:
    """Mapping & Protocol inputs accept Decimal, reject bool/mistyped/missing fields."""
    from unittest.mock import MagicMock

    from ditto_analysis.storage.sqlite.research import SqliteResearchWorkspaceStore
    from ditto_application.exceptions import AppValidationError
    from ditto_application.processes.research.workspace import (
        ConcentrationAblationRequest,
        CreateBlindReplaySessionCommand,
        ResearchWorkspaceService,
    )
    from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
    from ditto_data.reference.store import ReferenceStore
    from ditto_platform.foundation import SQLiteClient, SQLitePool

    pool = SQLitePool(":memory:")
    try:
        store = SqliteResearchWorkspaceStore(SQLiteClient(pool), ensure_schema=True)
        ref_store = ReferenceStore(tmp_path / "state")
        cat_store = LakeCatalogStore(tmp_path / "state")
        svc = ResearchWorkspaceService(
            research_store=store,
            factor_lab=MagicMock(),
            lake_query=MagicMock(reference_store=ref_store),
            catalog_store=cat_store,
        )

        # 1. Decimal q4_return is preserved (never dropped to None) & detects Q4 > Q5!
        res = svc.compute_concentration_ablation(
            ConcentrationAblationRequest(
                monthly_points=[
                    {
                        "month": "2026-01",
                        "q5_return": Decimal("0.05"),
                        "q4_return": Decimal("0.08"),
                    },
                    {
                        "month": "2026-02",
                        "q5_return": Decimal("0.04"),
                        "q4_return": Decimal("0.01"),
                    },
                ],
                top_k=1,
            )
        )
        assert len(res.q4_q5_inversions) == 1
        assert res.q4_q5_inversions[0].month == "2026-01"

        # 2. Structural Protocol objects work directly without dict conversion.
        proto_point = SimpleNamespace(
            month="2026-01",
            q5_return=0.03,
            q4_return=0.06,
            benchmark_return=None,
            rank_ic=None,
            regime=None,
        )
        res_proto = svc.compute_concentration_ablation(
            ConcentrationAblationRequest(monthly_points=[proto_point], top_k=0)
        )
        assert len(res_proto.q4_q5_inversions) == 1

        # 3. Boolean q5_return, string q4_return, or missing month fails closed
        #    with AppValidationError (never silent None erasure or raw KeyError).
        for bad_point in (
            {"month": "2026-01", "q5_return": True},
            {"month": "2026-01", "q5_return": 0.05, "q4_return": "0.08"},
            {"q5_return": 0.05},
        ):
            with pytest.raises(AppValidationError):
                svc.compute_concentration_ablation(
                    ConcentrationAblationRequest(monthly_points=[bad_point])
                )

        # 4. Blind replay rejects missing/null/bool bar fields with AppCommandError.
        for bad_bar in (
            {"bar_index": 0, "timestamp": "2026-01-02", "open": True},
            {"bar_index": 0, "timestamp": "2026-01-02"},
            {"bar_index": None, "timestamp": "2026-01-02", "open": 10.0},
        ):
            with pytest.raises(AppCommandError):
                svc.create_blind_replay_session(
                    CreateBlindReplaySessionCommand(
                        account_id="manual-1",
                        trade_ref="tr-1",
                        instrument_id=1,
                        bars=[bad_bar],
                    )
                )
    finally:
        pool.close_all()
