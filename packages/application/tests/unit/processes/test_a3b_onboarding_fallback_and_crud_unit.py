"""Stage A3B tests: setup CLI, bootstrap, Tencent live fallback, Paper & CRUD."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import httpx
import pytest
from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
)
from ditto_application.commands.backtest import CancelRunHandler
from ditto_application.exceptions import AppCommandError, AppProcessError
from ditto_application.processes.ingestion.system_actions import (
    SystemOperatorActions,
)
from ditto_application.processes.portfolio.signal_plans import (
    SignalExecutionPlanService,
    UpsertSignalPlanCommand,
)
from ditto_application.queries.intraday.market_queries import (
    IntradayMarketQueryService,
)
from ditto_apps.cli.commands.setup import (
    build_tushare_tier_matrix,
    probe_tushare_points,
    run_setup_diagnosis,
    save_local_tushare_token,
)
from ditto_apps.models.paper import PaperAutoFollowRequest
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.errors import SourceFetchError
from ditto_data.ingestion.wave_scheduler import WaveTaskOutcome
from ditto_data.intraday_cache.ephemeral_live import EphemeralLiveStore
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tencent.intraday_fallback import (
    TENCENT_QT_LIVE_SOURCE_NAME,
    TencentIfzqFallbackSource,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_strategy.specs.lifecycle import StrategyLifecycleError
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import ScreenerSpec
from ditto_strategy.specs.store import (
    SQLiteScreenerStore,
    SQLiteStrategySpecStore,
)
from pydantic import ValidationError

SH_TZ = ZoneInfo("Asia/Shanghai")


def _sample_qt_line(tx_code: str, name: str, last: str, pre_close: str) -> str:
    fields = ["0"] * 45
    fields[0] = "1"
    fields[1] = name
    fields[2] = tx_code[2:]
    fields[3] = last
    fields[4] = pre_close
    fields[5] = pre_close
    fields[6] = "1200"  # lots -> 120000 shares
    fields[7] = "700"  # outer lots -> 70000 shares
    fields[8] = "500"  # inside lots -> 50000 shares
    fields[32] = "1.25"
    fields[33] = last
    fields[34] = pre_close
    fields[37] = "2050.5"  # wan CNY -> 20_505_000 CNY
    return f'v_{tx_code}="{"~".join(fields)}";\n'


def test_tencent_qt_live_quote_http_fallback_and_market_query_degradation(
    tmp_path: Path,
) -> None:
    """When eltdx fails during trading hours, live quotes degrade to Tencent HTTP."""
    payload = (
        _sample_qt_line("sh600519", "贵州茅台", "1720.50", "1700.00")
        + _sample_qt_line("sz000001", "平安银行", "11.20", "11.00")
    ).encode("gb18030")

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith("/q=")
        return httpx.Response(200, content=payload)

    settings = DataSourceSettings(tencent_intraday_fallback_enabled=True)
    fb = TencentIfzqFallbackSource(
        settings=settings,
        transport=httpx.MockTransport(_ok_handler),
        cst_clock=lambda: datetime(2026, 6, 3, 10, 15, tzinfo=SH_TZ),
    )
    quotes = fb.fetch_live_quotes(["600519.SH", "000001.SZ", "INVALID"])
    assert set(quotes.keys()) == {"600519.SH", "000001.SZ"}
    q_mt = quotes["600519.SH"]
    assert q_mt.last_price == pytest.approx(1720.50)
    assert q_mt.volume_shares == pytest.approx(120_000.0)
    assert q_mt.amount_cny == pytest.approx(20_505_000.0)
    assert q_mt.change_rate == pytest.approx(0.0125)

    # Wire into IntradayMarketQueryService where primary eltdx fails
    reference_store = ReferenceStore(tmp_path / "state")
    reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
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
    broken_source = MagicMock()
    broken_source.fetch_batch_quotes.side_effect = SourceFetchError(
        "eltdx circuit open", source="eltdx"
    )
    live_store = EphemeralLiveStore(
        settings=IntradayCacheSettings(cache_dir=tmp_path / "intraday_cache"),
        source=broken_source,
    )
    svc = IntradayMarketQueryService(
        bar_store=MagicMock(),
        tick_store=MagicMock(),
        live_store=live_store,
        reference_store=reference_store,
        lake_query=MagicMock(),
        fallback_quote_source=fb,
        cst_clock=lambda: datetime(2026, 6, 3, 10, 15, tzinfo=SH_TZ),
    )
    view = svc.get_live_quotes(instrument_ids=[101], clock_mode="live")
    assert view.freshness_semantics == "degraded_tencent_fallback"
    assert view.degraded_reason is not None
    assert TENCENT_QT_LIVE_SOURCE_NAME in view.degraded_reason
    assert len(view.items) == 1
    assert view.items[0].ticker == "600519.SH"
    assert view.items[0].last_price == pytest.approx(1720.50)
    fb.close()

    # Disabled fallback raises SourceFetchError cleanly
    disabled_fb = TencentIfzqFallbackSource(
        settings=DataSourceSettings(tencent_intraday_fallback_enabled=False),
        transport=httpx.MockTransport(_ok_handler),
    )
    with pytest.raises(SourceFetchError, match="disabled"):
        disabled_fb.fetch_live_quotes(["600519.SH"])
    disabled_fb.close()


def test_setup_cli_tier_matrix_probe_and_26_table_bootstrap(tmp_path: Path) -> None:
    """Exercise ditto setup tier probing, local token persistence, and bootstrap."""
    assert len(build_tushare_tier_matrix(5000)) == len(LAKE_SCHEMAS)
    assert all(row.available for row in build_tushare_tier_matrix(5000))
    mat_2000 = build_tushare_tier_matrix(2000)
    assert any(
        not row.available and row.dataset_key == "eq_chip_distribution_daily"
        for row in mat_2000
    )
    mat_0 = build_tushare_tier_matrix(None)
    assert (
        sum(1 for row in mat_0 if row.available) == 7
    )  # CN/US yields, FX, commodity, FRED, crypto, global futures

    def _mock_ts_2000(request: httpx.Request) -> httpx.Response:
        body = request.read().decode("utf-8")
        if '"daily_basic"' in body:
            return httpx.Response(200, json={"code": 0, "data": {}})
        return httpx.Response(200, json={"code": 40203, "msg": "points insufficient"})

    pts, err = probe_tushare_points(
        "tok-demo", transport=httpx.MockTransport(_mock_ts_2000)
    )
    assert pts == 2000
    assert err is None

    saved_path = save_local_tushare_token(tmp_path, "tok-secret-123")
    assert saved_path.is_file()
    diag = run_setup_diagnosis(
        data_root=tmp_path,
        token=None,
        save_token=False,
        probe_fn=lambda _t: (5000, None),
    )
    assert diag.token_configured is True
    assert diag.detected_points == 5000
    assert diag.ready_datasets == len(LAKE_SCHEMAS)

    # 34-table bootstrap action progress & error isolation
    scheduler = MagicMock()
    scheduler.run_date_range.side_effect = [
        WaveTaskOutcome(
            dataset_key="eq_bar_daily",
            status="success",
            rows_fetched=100,
            rows_written=100,
            generation_id=1,
            duration_ms=12.0,
        ),
        WaveTaskOutcome(
            dataset_key="etf_bar_daily",
            status="failed",
            rows_fetched=0,
            rows_written=0,
            generation_id=None,
            duration_ms=5.0,
            error_message="mock upstream error",
        ),
    ]
    actions = SystemOperatorActions(
        wave_scheduler=scheduler,
        doctor=MagicMock(),
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
    )
    assert actions.get_bootstrap_status().status == "idle"
    done = actions.start_bootstrap(
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 3),
        datasets=["eq_bar_daily", "etf_bar_daily"],
        run_async=False,
    )
    assert done.status == "completed"
    assert done.total_datasets == 2
    assert done.completed_datasets == 1
    assert done.failed_datasets == 1
    assert done.progress_pct == 100.0

    with pytest.raises(AppProcessError, match="unknown lake datasets"):
        actions.start_bootstrap(
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 2),
            datasets=["nonexistent_table"],
            run_async=False,
        )
    with pytest.raises(AppProcessError, match="must be >="):
        actions.start_bootstrap(
            start_date=date(2026, 6, 5),
            end_date=date(2026, 6, 1),
            run_async=False,
        )


def test_paper_portfolio_binding_and_a3b_crud_operations(tmp_path: Path) -> None:
    """Validate StrategyPortfolio Paper binding and safe CRUD deletes/renames."""
    # 1) PaperAutoFollowRequest accepts either strategy_id or strategy_portfolio_id
    body_port = PaperAutoFollowRequest(
        strategy_portfolio_id="sp-core",
        auto_follow=True,
    )
    assert body_port.strategy_portfolio_id == "sp-core"
    with pytest.raises(ValidationError, match="strategy_portfolio_id"):
        PaperAutoFollowRequest(auto_follow=True)

    # 2) Draft strategy delete (refuses active) + watched screener delete
    pool = SQLitePool(str(tmp_path / "ditto.sqlite"))
    strat_store = SQLiteStrategySpecStore(pool)
    strat_store.init_schema()
    now = datetime(2026, 6, 3, 9, 0, tzinfo=UTC)

    def _spec(sid: str) -> StrategySpec:
        return StrategySpec(
            strategy_id=sid,
            version=1,
            name=f"Name {sid}",
            description="desc",
            state="draft",
            created_at=now,
            updated_at=now,
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(
                factors=(AlphaFactorTerm(name="f1", expression="close"),),
                composite_expression="close",
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(),
            execution=ExecutionAssumptionsBlock(),
        )

    strat_store.create_draft(_spec("s-draft"))
    assert strat_store.delete_draft_strategy("s-draft") is True
    assert strat_store.get("s-draft") is None

    strat_store.create_draft(_spec("s-active"))
    strat_store.activate_version("s-active", now=now)
    with pytest.raises(StrategyLifecycleError, match="cannot delete non-draft"):
        strat_store.delete_draft_strategy("s-active")

    scr_store = SQLiteScreenerStore(pool)
    scr_store.init_schema()
    scr_store.upsert_watched_filter(
        ScreenerSpec(
            screener_id="scr-1",
            name="低波质量",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(
                factors=(AlphaFactorTerm(name="f1", expression="close"),),
                composite_expression="close",
            ),
        ),
        updated_at=now,
    )
    assert scr_store.delete_watched_filter("scr-1") is True
    assert scr_store.delete_watched_filter("scr-1") is False

    # 3) Unbooked signal plan delete (refuses booked plans)
    trading_pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    plan_store = SqliteSignalExecutionPlanStore(
        SQLiteClient(trading_pool), ensure_schema=True
    )
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-crud",
            name="旧账户名",
            opened_at=now,
        )
    )
    plan_svc = SignalExecutionPlanService(
        store=plan_store,
        manual_ledger=MagicMock(),
        clock=lambda: now,
    )
    plan_svc.upsert_plan(
        UpsertSignalPlanCommand(
            plan_id="plan-del-1",
            account_id="manual-crud",
            signal_date="2026-06-03",
            basis_close_date="2026-06-02",
            earliest_executable_date="2026-06-03",
            instrument_id=101,
            side="buy",
            planned_shares=200,
            plan_price=Decimal("10.00"),
        )
    )
    assert plan_svc.delete_plan("plan-del-1") is True

    # 4) Manual account display name rename without altering immutable events
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: now)
    renamed = manual_handler.rename_account(
        account_id="manual-crud", name="新实盘主账户"
    )
    assert renamed.name == "新实盘主账户"
    reloaded = journal.get_account("manual-crud")
    assert reloaded is not None
    assert reloaded.name == "新实盘主账户"

    # 5) Failed/cancelled backtest deletion via CancelRunHandler
    fake_run_svc = MagicMock()
    fake_run_svc.get_run.return_value = SimpleNamespace(status="completed")
    cancel_handler = CancelRunHandler(run_service=fake_run_svc)
    with pytest.raises(AppCommandError, match="only failed or cancelled"):
        cancel_handler.delete_terminal("run-ok")
    fake_run_svc.get_run.return_value = SimpleNamespace(status="failed")
    fake_run_svc.delete_terminal_run.return_value = True
    assert cancel_handler.delete_terminal("run-fail") is True

    journal.close()
    trading_pool.close()
    pool.close()
