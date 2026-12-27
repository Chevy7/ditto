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
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=5001,
                vendor_code="110099.SH",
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
                vendor_code="600519.SH",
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
            strategy_service=MagicMock(),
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
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=1002,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=5001,
                vendor_code="110099.SH",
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
    client = open_research_client(data_root, read_only=False)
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

    # 5. DITTO_EXTERNAL_SIGNAL_ALLOWED_DIRS extends whitelist cleanly via ResearchClient
    monkeypatch.setenv(EXTERNAL_SIGNAL_ALLOWED_DIRS_ENV, str(outside_dir))
    env_client = open_research_client(data_root, read_only=False)
    row_ext = env_client.register_external_signal("env_allowed_sig", outside_file)
    assert row_ext.signal_name == "env_allowed_sig"

    # 6. Non-existent file raises EXTERNAL_SIGNAL_FILE_NOT_FOUND
    svc = ExternalSignalRegistryService(
        client.external_signal_store,
        state_root=data_root,
    )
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
    assert any("缺少对应正股" in e.reason for e in p_unpaired.errors)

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

    # 4. cb_profile_lookup=None must fail closed (never silently pass)
    none_lookup_handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: datetime(2025, 6, 30, 12, 0, tzinfo=UTC),
        symbol_resolver=build_reference_symbol_resolver(ref_store),
        cb_profile_lookup=None,
    )
    p_none_lookup = none_lookup_handler.preview_statement_import(
        account_id="acct-cb-1", raw_content=insufficient, actor="user"
    )
    assert p_none_lookup.can_commit is False
    assert any("未配置 reference.cb_profile" in e.reason for e in p_none_lookup.errors)


@pytest.mark.unit
@pytest.mark.pit
def test_cb_call_trigger_waived_without_date_and_holiday_30d_lookback_not_truncated(
    tmp_path: Path,
) -> None:
    """Single-day CB panel keeps full 30-session window; waived status resets."""
    from ditto_features.panel._cb_panel import compute_causal_cb_call_trigger_days
    from ditto_features.panel.panel_builder import FactorPanelBuilder, PanelBuildRequest

    # 1. call_status == "waived" with active_call_waiver_until=None still resets window
    w_days = _open_days(date(2025, 4, 1), 6)
    waive_df = pl.DataFrame(
        {
            "instrument_id": [5001] * 6,
            "trade_date": w_days,
            "active_call_waiver_until": [None] * 6,
            "call_status": ["none", "none", "none", "waived", "none", "none"],
            "underlying_close": [15.0] * 6,
            "current_convert_price": [10.0] * 6,
            "conversion_value": [150.0] * 6,
        }
    )
    w_out = compute_causal_cb_call_trigger_days(waive_df, profiles={})
    assert w_out["cb.call_trigger_days_30d"].to_list() == [1, 2, 3, 0, 1, 2]

    # 2. Single-day CB panel (lookback_days=0) after a 7-day holiday keeps 15/30 count
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    holiday_span = {date(2025, 1, d) for d in range(28, 32)} | {
        date(2025, 2, d) for d in range(1, 5)
    }
    cal_rows: list[tuple[date, bool]] = []
    open_days: list[date] = []
    cur = date(2025, 1, 2)
    while len(open_days) < 35:
        is_open = cur.weekday() < 5 and cur not in holiday_span
        cal_rows.append((cur, is_open))
        if is_open:
            open_days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_rows)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=5001,
                vendor_code="110099.SH",
                ticker="110099",
                name="茅台转债",
                asset_class="cb",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            ),
        ]
    )
    ref_store.upsert_cb_profiles(
        [
            CBProfileRow(
                instrument_id=5001,
                underlying_instrument_id=101,
                convert_start_date=date(2024, 1, 1),
                initial_convert_price=10.0,
                redeem_trigger_ratio=1.30,
            )
        ]
    )
    # Trigger on 7 sessions BEFORE holiday (indices 5..11) + 8 sessions at tail (27..34)
    # Total within the final 30 sessions (indices 5..34) == 15!
    trigger_indices = set(range(5, 12)) | set(range(27, 35))
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 101,
                    "trade_date": td,
                    "open": 14.0 if i in trigger_indices else 10.0,
                    "high": 14.0 if i in trigger_indices else 10.0,
                    "low": 14.0 if i in trigger_indices else 10.0,
                    "close": 14.0 if i in trigger_indices else 10.0,
                    "pre_close": 10.0,
                    "volume": 1000.0,
                    "amount": 10_000.0,
                    "adj_factor": 1.0,
                    "up_limit": 20.0,
                    "down_limit": 5.0,
                    "is_suspended": False,
                    "limit_source": "exchange",
                    "limit_rule": "main_10pct",
                    "adj_status": "OK",
                }
                for i, td in enumerate(open_days)
            ]
        ),
        partition_key="2025",
    )
    writer.write_partition(
        "cb_bar_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 5001,
                    "trade_date": td,
                    "open": 120.0,
                    "high": 122.0,
                    "low": 119.0,
                    "close": 121.0,
                    "pre_close": 120.0,
                    "volume": 500.0,
                    "amount": 60_500.0,
                    "current_convert_price": 10.0,
                    "conversion_value": 140.0 if i in trigger_indices else 100.0,
                    "conversion_premium_rate": 0.10,
                    "pure_bond_value": 95.0,
                    "pure_bond_premium_rate": 0.27,
                    "active_call_waiver_until": None,
                    "call_status": "none",
                }
                for i, td in enumerate(open_days)
            ]
        ),
        partition_key="2025",
    )
    reader = LakePartitionReader(tmp_path / "lake")
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    builder = FactorPanelBuilder(
        lake_query=query_svc,
        reference_store=ref_store,
        catalog_store=cat_store,
    )
    target_day = open_days[-1]
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(target_day),
            start_date=target_day,
            end_date=target_day,
            asset_class="cb",
            lookback_days=0,
        )
    )
    last_row = panel.filter(pl.col("trade_date") == pl.lit(target_day))
    assert last_row["cb.call_trigger_days_30d"].item() == 15


@pytest.mark.unit
def test_repo_rates_empty_master_returns_empty_not_all_instruments(
    tmp_path: Path,
) -> None:
    """Absence of GC001/R-001 returns {} and never queries unrelated tenors."""
    from ditto_application.processes.strategy._joint_backtest_loader import (
        load_exchange_repo_rates,
    )

    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    days = _open_days(date(2025, 4, 1), 5)
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])
    # Only register unrelated repo tenor 204007.SH (GC007), NOT 204001.SH / 131810.SZ
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=9907,
                vendor_code="204007.SH",
                ticker="204007",
                name="GC007",
                asset_class="repo",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            )
        ]
    )
    writer.write_partition(
        "rate_exchange_repo_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 9907,
                    "trade_date": d,
                    "open_rate": 0.03,
                    "high_rate": 0.03,
                    "low_rate": 0.03,
                    "close_rate": 0.03,
                    "pre_close_rate": 0.03,
                    "weighted_avg_rate": 0.03,
                    "volume": 100.0,
                    "amount": 1_000_000.0,
                }
                for d in days
            ]
        ),
        partition_key="2025",
    )
    reader = LakePartitionReader(tmp_path / "lake")
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    rates = load_exchange_repo_rates(
        clock=QueryClock.post_close(days[-1]),
        start_date=days[0],
        cutoff=days[-1],
        lake_query=query_svc,
        reference_store=ref_store,
    )
    assert rates == {}


@pytest.mark.unit
def test_cb_conversion_multi_cb_inverted_ids_intraday_order_and_back_import_fifo(
    tmp_path: Path,
) -> None:
    """Match multi-CB same-day legs by underlying ID and preserve FIFO order."""
    state_dir = tmp_path / "multi_cb"
    ref_store = ReferenceStore(state_dir)
    # Inverted sort order: cb1 (501) < cb2 (502), while stock1 (200) > stock2 (100)!
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=100,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=200,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=501,
                vendor_code="110001.SH",
                ticker="110001",
                name="茅台转债",
                asset_class="cb",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=502,
                vendor_code="110002.SH",
                ticker="110002",
                name="平安转债",
                asset_class="cb",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            ),
        ]
    )
    ref_store.upsert_cb_profiles(
        [
            CBProfileRow(instrument_id=501, underlying_instrument_id=200),
            CBProfileRow(instrument_id=502, underlying_instrument_id=100),
        ]
    )
    db_path = state_dir / "workstation" / "workstation.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    journal = SqliteAccountEventJournal(str(db_path))
    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="acct-multi-cb",
            name="Multi CB",
            opened_at=datetime(2026, 5, 1, tzinfo=UTC),
        )
    )
    handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: datetime(2026, 6, 30, 12, 0, tzinfo=UTC),
        symbol_resolver=build_reference_symbol_resolver(ref_store),
        cb_profile_lookup=ref_store.get_cb_profile,
    )

    # Seed 2 lots of CB 501 (100@100 May 1, 100@150 May 10) + 1 lot of CB 502 (100@130)
    seed_csv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
            "2026-05-01\t09:00:00\t\t\t银证转入\t0\t0\t500000.00\t0\t0\tDEP-1",
            "2026-05-01\t09:31:00\t110001.SH\t茅台转债\t证券买入\t100\t100.00\t10000.00\t0\t0\tB1",
            "2026-05-10\t09:31:00\t110001.SH\t茅台转债\t证券买入\t100\t150.00\t15000.00\t0\t0\tB2",
            "2026-05-10\t09:32:00\t110002.SH\t平安转债\t证券买入\t100\t130.00\t13000.00\t0\t0\tB3",
            # Future sell of 50 CB 501 on June 20 already committed before back-import
            "2026-06-20\t14:00:00\t110001.SH\t茅台转债\t证券卖出\t-50\t160.00\t8000.00\t0\t0\tS-FUT",
        ]
    )
    seed_res = handler.import_csv(
        account_id="acct-multi-cb", csv_text=seed_csv, actor="user"
    )
    assert seed_res.imported_count == 5

    # Back-import June 10 with:
    # - 09:35 CB 501 -> stock 200 (takes May 1 lot = 10,000, not May 10 = 15,000)
    # - 09:36 CB 502 -> stock 100 (cost = 13,000)
    # - 14:30 same-day SELL of remaining CB 501 (executes AFTER 09:35 conv)
    june10_csv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
            "2026-06-10\t09:35:00\t110001.SH\t茅台转债\t可转债转股\t-100\t0\t0\t0\t0\tC1",
            "2026-06-10\t09:35:00\t600519.SH\t贵州茅台\t可转债转股\t100\t0\t0\t0\t0\tC1",
            "2026-06-10\t09:36:00\t110002.SH\t平安转债\t可转债转股\t-100\t0\t0\t0\t0\tC2",
            "2026-06-10\t09:36:00\t000001.SZ\t平安银行\t可转债转股\t1000\t0\t0\t0\t0\tC2",
            "2026-06-10\t14:30:00\t110001.SH\t茅台转债\t证券卖出\t-50\t155.00\t7750.00\t0\t0\tS-PM",
        ]
    )
    preview = handler.preview_statement_import(
        account_id="acct-multi-cb", raw_content=june10_csv, actor="user"
    )
    assert preview.can_commit is True, preview.errors
    stock_200_rows = [
        r
        for r in preview.items
        if r.instrument_id == 200 and r.event_type == "transfer_in"
    ]
    stock_100_rows = [
        r
        for r in preview.items
        if r.instrument_id == 100 and r.event_type == "transfer_in"
    ]
    assert len(stock_200_rows) == 1
    assert len(stock_100_rows) == 1
    # CB 501 converted at 09:35 took the May 1 ¥10,000 lot
    assert stock_200_rows[0].gross_amount == Decimal("10000.00")
    assert stock_100_rows[0].gross_amount == Decimal("13000.00")


@pytest.mark.unit
def test_external_signal_fail_closed_unconfigured_and_toctou_symlink_read_rejected(
    tmp_path: Path,
) -> None:
    """Empty allowed_dirs fails closed; post-registration symlink swap fails on read."""
    from ditto_features.storage.sqlite.custom_factors import (
        SQLiteExternalAlphaSignalStore,
    )

    store = SQLiteExternalAlphaSignalStore(tmp_path / "ws.sqlite")
    allowed_dir = tmp_path / "external_signals"
    allowed_dir.mkdir(parents=True, exist_ok=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True, exist_ok=True)

    valid_csv = "trade_date,instrument_id,alpha_score\n2025-05-06,101,0.5\n"
    good_csv = allowed_dir / "alpha.csv"
    good_csv.write_text(valid_csv, encoding="utf-8")
    outside_csv = outside_dir / "secret.csv"
    outside_csv.write_text(valid_csv, encoding="utf-8")

    # 1. Unconfigured service (no state_root, no allowed_dirs) MUST fail closed
    unconfigured = ExternalSignalRegistryService(store)
    with pytest.raises(FactorValidationError, match="escapes allowed") as e1:
        unconfigured.register_file(signal_name="blocked_unconf", file_path=good_csv)
    assert e1.value.error_code == "EXTERNAL_SIGNAL_PATH_NOT_ALLOWED"

    # 2. Explicit empty allowed_dirs=() MUST also fail closed
    empty_allowed = ExternalSignalRegistryService(store, allowed_dirs=())
    with pytest.raises(FactorValidationError, match="escapes allowed") as e2:
        empty_allowed.register_file(signal_name="blocked_empty", file_path=good_csv)
    assert e2.value.error_code == "EXTERNAL_SIGNAL_PATH_NOT_ALLOWED"

    # 3. TOCTOU symlink swap after registration MUST be rejected on load_pit_signal
    configured = ExternalSignalRegistryService(store, state_root=tmp_path)
    configured.register_file(signal_name="toctou_sig", file_path=good_csv)
    good_csv.unlink()
    good_csv.symlink_to(outside_csv)
    with pytest.raises(FactorValidationError, match="escapes allowed") as e3:
        configured.load_pit_signal(
            "toctou_sig",
            clock=QueryClock.post_close(date(2025, 5, 6)),
        )
    assert e3.value.error_code == "EXTERNAL_SIGNAL_PATH_NOT_ALLOWED"


@pytest.mark.unit
@pytest.mark.parametrize("gross", ["0", "12000"])
def test_transferred_bond_retains_lot_basis_on_conversion(
    tmp_path: Path, gross: str
) -> None:
    from ditto_application.commands.account_ledger import (
        ManualEventInput,
        RecordManualEventCommand,
    )
    from ditto_portfolio.account_ledger import AccountEventType

    journal, handler = _seed_cb_statement_handler(tmp_path)
    try:
        handler.record(
            RecordManualEventCommand(
                account_id="acct-cb-1",
                event=ManualEventInput(
                    event_type=AccountEventType.TRANSFER_IN,
                    trade_date="2025-05-07",
                    settlement_date="2025-05-07",
                    idempotency_key="transfer-110099",
                    actor="user",
                    instrument_id=InstrumentId(5001),
                    quantity=Decimal("100"),
                    price=Decimal("120"),
                    gross_amount=Decimal(gross),
                ),
            )
        )
        conversion = "\n".join(
            [
                "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
                "2025-05-12\t110099.SH\t茅台转债\t可转债转股\t-100\t0\t0\t0\t0\tCONV-1",
                "2025-05-12\t600519.SH\t贵州茅台\t可转债转股\t1200\t0\t0\t0\t0\tCONV-1",
            ]
        )
        preview = handler.preview_statement_import(
            account_id="acct-cb-1", raw_content=conversion, actor="user"
        )
        assert preview.can_commit, preview.errors
        assert [r.gross_amount for r in preview.items] == [Decimal("12000")] * 2
        assert (
            handler.import_csv(
                account_id="acct-cb-1", csv_text=conversion, actor="user"
            ).imported_count
            == 2
        )
        committed = journal.list_events("acct-cb-1")
        assert committed[0].gross_amount == Decimal(gross)
        assert [ev.gross_amount for ev in committed[1:]] == [Decimal("12000")] * 2
    finally:
        journal.close()
