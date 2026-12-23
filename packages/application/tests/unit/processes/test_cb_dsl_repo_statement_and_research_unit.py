"""Tests for CB DSL, real repo rates, statement fingerprint/CB transfer & SDK."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
)
from ditto_application.exceptions import AppValidationError
from ditto_application.processes.strategy.portfolio_service import (
    JointCashSimulationInput,
    StrategyPortfolioDeps,
    StrategyPortfolioService,
)
from ditto_application.research import ResearchClient, open_research_client
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.cross_market_seed import seed_exchange_repo_instruments
from ditto_data.reference.store import ReferenceStore
from ditto_execution.statements import build_reference_symbol_resolver
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_features.errors import FactorValidationError
from ditto_features.panel.external_signals import (
    EXTERNAL_SIGNAL_ALLOWED_DIRS_ENV,
    ExternalSignalRegistryService,
)
from ditto_features.panel.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_features.panel.strategy_dependencies import (
    extract_expression_ast_datasets,
    extract_strategy_ast_datasets,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import CBProfileRow, InstrumentMasterRow
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_strategy.specs.portfolio_store import (
    StrategyPortfolio,
    StrategyPortfolioMember,
)


def _open_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


@pytest.mark.unit
@pytest.mark.pit
def test_cb_dsl_double_low_and_causal_call_trigger_waiver_pit(
    tmp_path: Path,
) -> None:
    """Verify cb.* DSL, convert_start_date gate, waiver reset & PIT future sentinel."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days = _open_days(date(2025, 3, 3), 20)
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=5001,
                ts_code="110099.SH",
                ticker="110099",
                name="茅台转债",
                asset_class="cb",
                exchange="SSE",
            ),
        ]
    )
    # Conversion starts on days[3]; redeem trigger = 1.30 * 10.0 = 13.0
    ref_store.upsert_cb_profiles(
        [
            CBProfileRow(
                instrument_id=5001,
                underlying_instrument_id=1001,
                par_value=100.0,
                convert_start_date=days[3],
                initial_convert_price=10.0,
                redeem_trigger_ratio=1.30,
                put_trigger_ratio=0.70,
            )
        ]
    )

    writer = LakePartitionWriter(
        lake_root=lake_root, catalog_store=cat_store, reference_store=ref_store
    )
    # Underlying trades at 14.0 (>= 13.0 trigger) on EVERY session
    eq_df = pl.DataFrame(
        {
            "instrument_id": [1001] * len(days),
            "trade_date": days,
            "open": [14.0] * len(days),
            "high": [14.1] * len(days),
            "low": [13.9] * len(days),
            "close": [14.0] * len(days),
            "pre_close": [14.0] * len(days),
            "volume": [100_000.0] * len(days),
            "amount": [1_400_000.0] * len(days),
            "adj_factor": [1.0] * len(days),
            "adj_status": ["OK"] * len(days),
            "limit_rule": ["10pct"] * len(days),
            "up_limit": [15.4] * len(days),
            "down_limit": [12.6] * len(days),
            "is_suspended": [False] * len(days),
        }
    )
    writer.write_partition("eq_bar_daily", eq_df, partition_key="2025")

    def _build_cb_rows(*, include_future_waiver: bool) -> pl.DataFrame:
        # Causal waiver announced on days[8], visible from days[9]..days[11]
        # (active_call_waiver_until = days[11]).
        # Optional future waiver on days[15] MUST NOT affect counts on <= days[14]!
        rows: list[dict[str, object]] = []
        for idx, td in enumerate(days):
            waiver: date | None = None
            status = "none"
            if 9 <= idx <= 11:
                waiver = days[11]
                status = "waived"
            elif include_future_waiver and idx >= 15:
                waiver = days[19]
                status = "waived"
            rows.append(
                {
                    "instrument_id": 5001,
                    "trade_date": td,
                    "open": 112.0,
                    "high": 113.0,
                    "low": 111.0,
                    "close": 112.0,
                    "pre_close": 112.0,
                    "volume": 50_000.0,
                    "amount": 5_600_000.0,
                    "current_convert_price": 10.0,
                    "conversion_value": 140.0,
                    "conversion_premium_rate": 0.08,
                    "pure_bond_value": 96.0,
                    "pure_bond_premium_rate": 0.1667,
                    "active_call_waiver_until": waiver,
                    "call_status": status,
                }
            )
        return pl.DataFrame(rows)

    writer.write_partition(
        "cb_bar_daily",
        _build_cb_rows(include_future_waiver=False),
        partition_key="2025",
    )
    lake_query = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(lake_root), catalog_store=cat_store
        ),
        reference_store=ref_store,
    )
    builder = FactorPanelBuilder(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
    )

    panel_clean = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(days[14]),
            start_date=days[0],
            end_date=days[14],
            asset_class="cb",
        )
    )
    assert {
        "cb.raw_close",
        "cb.conversion_value",
        "cb.conversion_premium_rate",
        "cb.pure_bond_value",
        "cb.pure_bond_premium_rate",
        "cb.double_low",
        "cb.call_trigger_days_30d",
    } <= set(panel_clean.columns)
    assert panel_clean["cb.double_low"][0] == pytest.approx(120.0)

    counts = panel_clean["cb.call_trigger_days_30d"].to_list()
    # idx 0..2: before convert_start_date -> 0, 0, 0
    assert counts[:3] == [0, 0, 0]
    # idx 3..8: 6 consecutive trigger days -> 1, 2, 3, 4, 5, 6
    assert counts[3:9] == [1, 2, 3, 4, 5, 6]
    # idx 9..11: inside causal waiver -> 0, 0, 0
    assert counts[9:12] == [0, 0, 0]
    # idx 12..14: waiver expired -> restarts fresh from 0 -> 1, 2, 3!
    assert counts[12:15] == [1, 2, 3]

    # PIT future-sentinel: adding a future waiver leaves <= days[14] identical
    writer.write_partition(
        "cb_bar_daily",
        _build_cb_rows(include_future_waiver=True),
        partition_key="2025",
    )
    panel_future = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(days[14]),
            start_date=days[0],
            end_date=days[14],
            asset_class="cb",
        )
    )
    assert panel_future["cb.call_trigger_days_30d"].to_list() == counts

    # AST dependency extractor resolves cb.* expressions to cb_bar_daily
    assert extract_expression_ast_datasets(
        "cb.double_low + cb.call_trigger_days_30d"
    ) == {"cb_bar_daily"}
    now = datetime(2025, 3, 1, tzinfo=UTC)
    cb_spec = SimpleNamespace(
        universe=SimpleNamespace(
            asset_class="cb",
            exclude_recent_unlock_30d=False,
            exclude_recent_holder_reduce_30d=False,
            exclude_recent_earnings_loss_30d=False,
            exclude_non_standard_audit=False,
        ),
        alpha=SimpleNamespace(
            factors=(SimpleNamespace(name="dl", expression="-cb.double_low"),),
            filter_rules=(),
            composite_expression=None,
        ),
        regime=SimpleNamespace(macro_regime_filter="none", benchmark_ma_window=None),
        created_at=now,
    )
    assert extract_strategy_ast_datasets(cb_spec) == {"cb_bar_daily"}


@pytest.mark.unit
@pytest.mark.pit
def test_joint_cash_backtest_consumes_real_exchange_repo_daily_rates(
    tmp_path: Path,
) -> None:
    """Joint-cash backtest loads real rate_exchange_repo_daily & reports coverage."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days = [date(2025, 6, 4), date(2025, 6, 5), date(2025, 6, 6), date(2025, 6, 9)]
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])
    repo_ids = seed_exchange_repo_instruments(ref_store)
    gc001_id = repo_ids["204001.SH"]
    r001_id = repo_ids["131810.SZ"]

    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            )
        ]
    )
    writer = LakePartitionWriter(
        lake_root=lake_root, catalog_store=cat_store, reference_store=ref_store
    )
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [1001] * len(days),
                "trade_date": days,
                "open": [100.0] * len(days),
                "high": [101.0] * len(days),
                "low": [99.0] * len(days),
                "close": [100.0] * len(days),
                "pre_close": [100.0] * len(days),
                "volume": [100_000.0] * len(days),
                "amount": [1e7] * len(days),
                "adj_factor": [1.0] * len(days),
                "adj_status": ["OK"] * len(days),
                "limit_rule": ["10pct"] * len(days),
                "up_limit": [110.0] * len(days),
                "down_limit": [90.0] * len(days),
                "is_suspended": [False] * len(days),
            }
        ),
        partition_key="2025",
    )
    # High 7.30% real repo rate on 2025-06-04 (GC001) & 2025-06-05 (R-001 fallback)
    writer.write_partition(
        "rate_exchange_repo_daily",
        pl.DataFrame(
            {
                "instrument_id": [gc001_id, r001_id],
                "trade_date": [date(2025, 6, 4), date(2025, 6, 5)],
                "open_rate": [0.073, 0.073],
                "high_rate": [0.073, 0.073],
                "low_rate": [0.073, 0.073],
                "close_rate": [0.073, 0.073],
                "pre_close_rate": [0.073, 0.073],
                "weighted_avg_rate": [0.073, 0.073],
                "volume": [1000.0, 1000.0],
                "amount": [1e9, 1e9],
            }
        ),
        partition_key="2025",
    )

    lake_query = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(lake_root), catalog_store=cat_store
        ),
        reference_store=ref_store,
    )
    now = datetime(2025, 6, 1, tzinfo=UTC)
    pf = StrategyPortfolio(
        portfolio_id="pf-repo-real",
        name="Repo Rate Test",
        weighting_mode="fixed",
        rebalance_sync_mode="independent",
        status="active",
        members=(
            StrategyPortfolioMember(strategy_id="s1", fixed_weight=0.5, enabled=True),
            StrategyPortfolioMember(strategy_id="s2", fixed_weight=0.5, enabled=True),
        ),
        created_at=now,
        updated_at=now,
    )
    pf_store = MagicMock()
    pf_store.get.return_value = pf
    # Tiny 10% position leaves 900k idle cash earning GC001
    sig_store = MagicMock()
    sig_store.list_for_strategy_range.return_value = [
        SimpleNamespace(
            signal_date=date(2025, 6, 3),
            intended_trade_date=date(2025, 6, 4),
            items=(SimpleNamespace(instrument_id=1001, target_weight=0.10),),
        )
    ]

    svc = StrategyPortfolioService(
        StrategyPortfolioDeps(
            portfolio_store=pf_store,
            strategy_store=MagicMock(),
            signal_store=sig_store,
            reference_store=ref_store,
            lake_query=lake_query,
            strategy_v3_service=MagicMock(),
            wave2_automation=MagicMock(),
        )
    )
    res_real = svc.simulate_joint_cash_backtest(
        "pf-repo-real",
        JointCashSimulationInput(
            start_date=date(2025, 6, 4),
            end_date=date(2025, 6, 9),
            as_of_date=date(2025, 6, 9),
            initial_cash_cny=1_000_000.0,
            enable_gc001=True,
            gc001_default_annual_rate=0.018,
        ),
    )
    # 2 of 3 accrual steps covered by real repo rates (06-04->05 & 06-05->06)
    assert res_real.gc001_real_rate_coverage_ratio == pytest.approx(2.0 / 3.0)
    # Real 7.3% beats 1.8% default by > 3x (~900k * 7.3% * 4/365 > 500 CNY)
    assert res_real.gc001_repo_income_cny > 500.0


def _seed_cb_statement_handler(
    tmp_path: Path,
) -> tuple[SqliteAccountEventJournal, ManualAccountCommandHandler]:
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=1002,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=5001,
                ts_code="110099.SH",
                ticker="110099",
                name="茅台转债",
                asset_class="cb",
                exchange="SSE",
            ),
        ]
    )
    ref_store.upsert_cb_profiles(
        [
            CBProfileRow(
                instrument_id=5001,
                underlying_instrument_id=1001,
                par_value=100.0,
                initial_convert_price=10.0,
            )
        ]
    )

    ws_db = state_root / "workstation" / "workstation.sqlite"
    ws_db.parent.mkdir(parents=True, exist_ok=True)
    journal = SqliteAccountEventJournal(str(ws_db))
    assert ref_store.user_version() == 3

    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="acct-cb-1",
            name="转债实盘账户",
            opened_at=datetime(2025, 1, 1, tzinfo=UTC),
        )
    )
    handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: datetime(2025, 6, 30, 12, 0, tzinfo=UTC),
        symbol_resolver=build_reference_symbol_resolver(ref_store),
        cb_profile_lookup=ref_store.get_cb_profile,
    )
    return journal, handler


@pytest.mark.unit
def test_statement_fingerprint_idempotency_and_cb_to_stock_lot_cost_transfer(
    tmp_path: Path,
) -> None:
    """Verify stmt:{fp} overlapping dedup, CB->stock PositionLot transfer & v7 DDL."""
    journal, handler = _seed_cb_statement_handler(tmp_path)

    # Statement 1 (May): deposit + buy 100 bonds @ 120.00 (cost = 12,005 CNY w/ fee=5)
    # + CB-to-stock conversion (price=0, gross=0) of 100 bonds -> 1200 shares
    stmt_may = "\n".join(
        [
            "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
            "2025-05-06\t\t\t银证转入\t0\t0\t50000\t0\t0\tDEP-1",
            "2025-05-07\t110099.SH\t茅台转债\t可转债买入\t100\t120.00\t12000\t5\t0\tORD-CB-1",
            "2025-05-12\t110099.SH\t茅台转债\t可转债转股\t-100\t0\t0\t0\t0\tCONV-1",
            "2025-05-12\t600519.SH\t贵州茅台\t可转债转股\t1200\t0\t0\t0\t0\tCONV-1",
        ]
    )
    preview1 = handler.preview_statement_import(
        account_id="acct-cb-1",
        raw_content=stmt_may,
        actor="user",
    )
    assert preview1.can_commit is True, (
        f"errors={preview1.errors} warns={preview1.warnings}"
    )
    assert preview1.new_count == 4
    assert preview1.duplicate_count == 0
    assert all(it.idempotency_key.startswith("stmt:") for it in preview1.items)

    imp1 = handler.import_csv(
        account_id="acct-cb-1",
        csv_text=stmt_may,
        actor="user",
    )
    assert imp1.failed_count == 0
    assert imp1.imported_count == 4

    # Verify PositionLot cost conservation: 100% of 12,005 CNY carried to 600519.SH,
    # cash unchanged by conversion (50,000 - 12,005 = 37,995 CNY)!
    events = tuple(journal.list_events("acct-cb-1"))
    acct = journal.get_account("acct-cb-1")
    assert acct is not None
    snap = AccountLedgerRebuilder().rebuild(
        account=acct,
        events=events,
        as_of="2025-05-12",
    )
    assert snap.cash.available == Decimal("37995.00")
    assert len(snap.positions) == 1
    stock_pos = snap.position(InstrumentId(1001))
    assert stock_pos.quantity == Decimal("1200.0000")
    assert stock_pos.average_cost == Decimal("10.0042")
    transfer_events = [
        ev for ev in events if ev.event_type.value in {"transfer_out", "transfer_in"}
    ]
    assert len(transfer_events) == 2
    assert all(ev.net_cash == Decimal("0.00") for ev in transfer_events)
    assert all(ev.gross_amount == Decimal("12005.00") for ev in transfer_events)
    pair_tags_out = [
        t for t in transfer_events[0].tags if t.startswith("transfer_pair:")
    ]
    pair_tags_in = [
        t for t in transfer_events[1].tags if t.startswith("transfer_pair:")
    ]
    assert pair_tags_out
    assert pair_tags_out == pair_tags_in

    # Statement 2 (overlapping May + new June buy): 4 old skipped, 1 new imported!
    stmt_overlap = "\n".join(
        [
            "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
            "2025-05-06\t\t\t银证转入\t0\t0\t50000\t0\t0\tDEP-1",
            "2025-05-07\t110099.SH\t茅台转债\t可转债买入\t100\t120.00\t12000\t5\t0\tORD-CB-1",
            "2025-05-12\t110099.SH\t茅台转债\t可转债转股\t-100\t0\t0\t0\t0\tCONV-1",
            "2025-05-12\t600519.SH\t贵州茅台\t可转债转股\t1200\t0\t0\t0\t0\tCONV-1",
            "2025-06-02\t000001.SZ\t平安银行\t证券买入\t100\t10.00\t1000\t5\t0\tORD-EQ-2",
        ]
    )
    preview2 = handler.preview_statement_import(
        account_id="acct-cb-1",
        raw_content=stmt_overlap,
        actor="user",
    )
    assert preview2.can_commit is True
    assert preview2.duplicate_count == 4
    assert preview2.new_count == 1

    imp2 = handler.import_csv(
        account_id="acct-cb-1",
        csv_text=stmt_overlap,
        actor="user",
    )
    assert imp2.failed_count == 0
    assert imp2.replayed_count == 4
    assert imp2.imported_count == 1
    assert len(journal.list_events("acct-cb-1")) == 5

    # Mismatched underlying stock (110099.SH -> 000001.SZ) fails closed!
    stmt_bad_underlying = "\n".join(
        [
            "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
            "2025-06-03\t110099.SH\t茅台转债\t可转债买入\t10\t110.00\t1100\t0\t0\tORD-CB-2",
            "2025-06-04\t110099.SH\t茅台转债\t可转债转股\t-10\t0\t0\t0\t0\tCONV-BAD",
            "2025-06-04\t000001.SZ\t平安银行\t可转债转股\t100\t0\t0\t0\t0\tCONV-BAD",
        ]
    )
    preview_bad = handler.preview_statement_import(
        account_id="acct-cb-1",
        raw_content=stmt_bad_underlying,
        actor="user",
    )
    assert preview_bad.can_commit is False
    assert any("对应正股" in err.reason for err in preview_bad.errors)

    # Ordinary BUY with price == 0 continues to be strictly rejected!
    stmt_zero_buy = "\n".join(
        [
            "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
            "2025-06-05\t000001.SZ\t平安银行\t证券买入\t100\t0\t0\t0\t0\tORD-ZERO",
        ]
    )
    preview_zero = handler.preview_statement_import(
        account_id="acct-cb-1",
        raw_content=stmt_zero_buy,
        actor="user",
    )
    assert preview_zero.can_commit is False
    assert any("price must be positive" in err.reason for err in preview_zero.errors)


@pytest.mark.unit
def test_research_client_facade_and_external_signal_path_whitelist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ditto_application.research facade & symlink/traversal path whitelist."""
    data_root = tmp_path / "ditto_data"
    data_root.mkdir(parents=True, exist_ok=True)
    client = open_research_client(data_root)
    assert isinstance(client, ResearchClient)
    assert client.data_root == data_root.resolve()

    allowed_dir = data_root / "external_signals"
    allowed_dir.mkdir(parents=True, exist_ok=True)
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir(parents=True, exist_ok=True)

    valid_csv = "trade_date,instrument_id,alpha_score\n2025-06-02,1001,1.25\n"
    outside_file = outside_dir / "leak.csv"
    outside_file.write_text(valid_csv, encoding="utf-8")

    # 1. Direct outside absolute path rejected
    with pytest.raises(AppValidationError, match="escapes allowed directories"):
        client.register_external_signal("outside_sig", outside_file)

    # 2. Path traversal (..) rejected
    traversal_path = allowed_dir / ".." / ".." / "outside_secret" / "leak.csv"
    with pytest.raises(AppValidationError, match="escapes allowed directories"):
        client.register_external_signal("trav_sig", traversal_path)

    # 3. Symlink inside allowed_dir pointing outside rejected (resolve(strict=True))
    evil_symlink = allowed_dir / "symlink_escape.csv"
    evil_symlink.symlink_to(outside_file)
    with pytest.raises(AppValidationError, match="escapes allowed directories"):
        client.register_external_signal("sym_sig", evil_symlink)

    # 4. File inside <state_root>/external_signals succeeds
    good_file = allowed_dir / "good.csv"
    good_file.write_text(valid_csv, encoding="utf-8")
    row = client.register_external_signal("good_sig", good_file)
    assert row.signal_name == "good_sig"

    # 5. DITTO_EXTERNAL_SIGNAL_ALLOWED_DIRS extends whitelist cleanly
    monkeypatch.setenv(EXTERNAL_SIGNAL_ALLOWED_DIRS_ENV, str(outside_dir))
    svc = ExternalSignalRegistryService(
        client.external_signal_store,
        state_root=data_root,
    )
    row_ext = svc.register_file(signal_name="env_allowed_sig", file_path=outside_file)
    assert row_ext.signal_name == "env_allowed_sig"

    # 6. Non-existent file raises EXTERNAL_SIGNAL_FILE_NOT_FOUND
    with pytest.raises(FactorValidationError, match="not found"):
        svc.register_file(
            signal_name="missing_sig",
            file_path=allowed_dir / "does_not_exist.csv",
        )


@pytest.mark.unit
def test_cb_conversion_edge_errors_and_cb_panel_fallback_branches(
    tmp_path: Path,
) -> None:
    """Cover unpaired CB conversion legs, missing profile, insufficient lots."""
    from ditto_features.panel._cb_panel import compute_causal_cb_call_trigger_days

    # 1. Empty CB frame & conversion_value fallback (>30d rolling window)
    empty_out = compute_causal_cb_call_trigger_days(
        pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "active_call_waiver_until": pl.Date,
                "underlying_close": pl.Float64,
                "current_convert_price": pl.Float64,
                "conversion_value": pl.Float64,
            }
        ),
        profiles={},
    )
    assert empty_out.is_empty()
    long_days = _open_days(date(2025, 1, 2), 35)
    long_cb = pl.DataFrame(
        {
            "instrument_id": [5001] * 35,
            "trade_date": long_days,
            "active_call_waiver_until": [None] * 35,
            "underlying_close": [None] * 35,
            "current_convert_price": [None] * 35,
            "conversion_value": [135.0] * 35,
        }
    )
    res_long = compute_causal_cb_call_trigger_days(long_cb, profiles={})
    # Rolling 30-session window caps strictly at 30
    assert res_long["cb.call_trigger_days_30d"][-1] == 30

    # 2. Unpaired single CB conversion leg & insufficient CB lot error paths
    journal, handler = _seed_cb_statement_handler(tmp_path)
    unpaired = "\n".join(
        [
            "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
            "2025-05-12\t110099.SH\t茅台转债\t可转债转股\t-100\t0\t0\t0\t0\tCONV-1",
        ]
    )
    p_unpaired = handler.preview_statement_import(
        account_id="acct-cb-1", raw_content=unpaired, actor="user"
    )
    assert p_unpaired.can_commit is False
    assert any("缺少配对双腿" in e.reason for e in p_unpaired.errors)

    insufficient = "\n".join(
        [
            "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
            "2025-05-12\t110099.SH\t茅台转债\t可转债转股\t-100\t0\t0\t0\t0\tCONV-2",
            "2025-05-12\t600519.SH\t贵州茅台\t可转债转股\t1200\t0\t0\t0\t0\tCONV-2",
        ]
    )
    p_insuff = handler.preview_statement_import(
        account_id="acct-cb-1", raw_content=insufficient, actor="user"
    )
    assert p_insuff.can_commit is False
    assert any("批次结转失败" in e.reason for e in p_insuff.errors)

    # 3. Missing cb_profile fails closed
    ref_store = ReferenceStore(tmp_path / "state")
    no_prof_handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: datetime(2025, 6, 30, 12, 0, tzinfo=UTC),
        symbol_resolver=build_reference_symbol_resolver(ref_store),
        cb_profile_lookup=lambda _iid: None,
    )
    p_noprof = no_prof_handler.preview_statement_import(
        account_id="acct-cb-1", raw_content=insufficient, actor="user"
    )
    assert p_noprof.can_commit is False
    assert any("缺少转债" in e.reason for e in p_noprof.errors)
