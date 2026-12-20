"""Regression tests for #16 & Spec C1: Active/historical version & gap fidelity."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from ditto_application.processes.strategy_v3.portfolio_service import (
    StrategyPortfolioDeps,
    StrategyPortfolioService,
)
from ditto_application.processes.strategy_v3.track2_runner import (
    Track2IsolatedSnapshotRequest,
    Track2V3RunRequest,
    run_strategy_v3_track2_isolated_snapshot,
)
from ditto_application.queries.live_backtest_drift import (
    DriftBacktestBackends,
    LiveBacktestDriftQueryService,
)
from ditto_application.review_cockpit_contracts import (
    AppLiveBacktestDriftReport,
    IsolatedTrack2Snapshot,
)
from ditto_backtest.audit.records import OrderExecutionGap
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.reference.store import ReferenceStore
from ditto_execution.paper.session import (
    InMemoryPaperSessionStore,
    PaperAutoFollowBinding,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation.db import SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.spec_v3.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    StrategySpecV3,
    UniverseMaskBlock,
)
from ditto_strategy.spec_v3.portfolio_store import (
    SQLiteStrategyPortfolioStore,
    StrategyPortfolio,
    StrategyPortfolioMember,
)
from ditto_strategy.spec_v3.store import (
    EodSignalItemV3,
    EodSignalPackageV3,
    SQLiteEodSignalV3Store,
    SQLiteStrategySpecV3Store,
)

NOW = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)


def _make_spec(
    strategy_id: str,
    *,
    version: int = 1,
    expr: str = "ts_pct_change(eq.close, 5)",
    asset_class: str = "stock",
) -> StrategySpecV3:
    return StrategySpecV3(
        strategy_id=strategy_id,
        version=version,
        name=f"Strat {strategy_id} v{version}",
        state="draft",
        universe=UniverseMaskBlock(
            asset_class="etf" if asset_class == "etf" else "stock"
        ),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="f1", expression=expr),),
            top_k=5,
        ),
        created_at=NOW,
        updated_at=NOW,
    )


def test_strategy_spec_v3_store_get_active_version_and_spec_hash(
    tmp_path: Path,
) -> None:
    """Regression (#16): store exposes get_active, get_version, get_by_spec_hash."""
    pool = SQLitePool(str(tmp_path / "meta.sqlite"))
    store = SQLiteStrategySpecV3Store(pool)
    store.init_schema()
    try:
        v1_draft = _make_spec("s-ver", version=1, asset_class="etf")
        store.create_draft(v1_draft)
        v1_active = store.activate_version("s-ver", now=NOW)
        assert v1_active is not None

        v2_draft = store.clone_latest("s-ver", now=NOW)
        assert v2_draft is not None
        assert v2_draft.version == 2
        v2_edited = StrategySpecV3(
            strategy_id="s-ver",
            version=2,
            name="Experimental Draft v2",
            state="draft",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="f2", expression="ts_pct_change(eq.close, 20)"
                    ),
                ),
                top_k=10,
            ),
            created_at=NOW,
            updated_at=NOW,
        )
        store.update_draft(v2_edited)

        latest = store.get("s-ver")
        assert latest is not None
        assert latest.version == 2  # latest is still Draft v2
        active = store.get_active("s-ver")
        assert active is not None
        assert active.version == 1
        assert active.spec_hash == v1_active.spec_hash

        exact_v1 = store.get_version("s-ver", 1)
        assert exact_v1 is not None
        assert exact_v1.version == 1
        by_hash = store.get_by_spec_hash("s-ver", v1_active.spec_hash)
        assert by_hash is not None
        assert by_hash.version == 1
    finally:
        pool.close_all()


def test_strategy_portfolio_analytics_uses_active_version_never_draft_v2(
    tmp_path: Path,
) -> None:
    """Regression (#16): StrategyPortfolio weighting ignores unactivated Draft v2."""
    pool = SQLitePool(str(tmp_path / "meta.sqlite"))
    strat_store = SQLiteStrategySpecV3Store(pool)
    strat_store.init_schema()
    port_store = SQLiteStrategyPortfolioStore(pool)
    port_store.init_schema()
    sig_store = SQLiteEodSignalV3Store(pool)
    sig_store.init_schema()
    control = ReferenceStore(tmp_path / "state")
    try:
        strat_store.create_draft(_make_spec("s-a", version=1, asset_class="etf"))
        strat_store.activate_version("s-a", now=NOW)
        # Create unactivated Draft v2 on s-a
        strat_store.clone_latest("s-a", now=NOW)

        strat_store.create_draft(_make_spec("s-b", version=1, asset_class="stock"))
        strat_store.activate_version("s-b", now=NOW)

        portfolio = StrategyPortfolio(
            portfolio_id="pf-1",
            name="PF 1",
            weighting_mode="inverse_vol",
            rebalance_sync_mode="unified",
            status="active",
            members=(
                StrategyPortfolioMember(strategy_id="s-a", enabled=True),
                StrategyPortfolioMember(strategy_id="s-b", enabled=True),
            ),
            created_at=NOW,
            updated_at=NOW,
        )
        port_store.create(portfolio)

        seen_versions: list[int | None] = []
        mock_v3 = MagicMock()

        def _fake_screen(
            strategy_id: str,
            *,
            start_date: date,
            end_date: date,
            as_of_date: date | None = None,
            record_trial: bool = True,
            version: int | None = None,
        ) -> object:
            _ = (strategy_id, start_date, end_date, as_of_date, record_trial)
            seen_versions.append(version)
            return SimpleNamespace(
                result=SimpleNamespace(
                    dates=("2026-04-28", "2026-04-29", "2026-04-30"),
                    daily_returns=(0.01, -0.005, 0.008),
                )
            )

        mock_v3.run_fast_screen.side_effect = _fake_screen
        svc = StrategyPortfolioService(
            StrategyPortfolioDeps(
                portfolio_store=port_store,
                strategy_store=strat_store,
                signal_store=sig_store,
                reference_store=control,
                lake_query=MagicMock(),
                strategy_v3_service=mock_v3,
                wave2_automation=MagicMock(),
            ),
            clock_fn=lambda: NOW,
        )
        svc.get_analytics("pf-1", as_of_date=date(2026, 4, 30), lookback_days=20)
        assert seen_versions == [1, 1]
    finally:
        pool.close_all()


def _seed_versioned_history(
    strat_store: SQLiteStrategySpecV3Store,
    sig_store: SQLiteEodSignalV3Store,
) -> StrategySpecV3:
    strat_store.create_draft(_make_spec("s-hist", version=1, asset_class="etf"))
    v1 = strat_store.activate_version(
        "s-hist", now=datetime(2026, 3, 30, 9, 0, tzinfo=UTC)
    )
    assert v1 is not None
    sig_store.save_package(
        EodSignalPackageV3(
            package_id="pkg-v1-apr2",
            strategy_id="s-hist",
            strategy_version=1,
            strategy_name=v1.name,
            signal_date=date(2026, 4, 2),
            intended_trade_date=date(2026, 4, 3),
            spec_hash=v1.spec_hash,
            created_at=datetime(2026, 4, 2, 16, 0, tzinfo=UTC),
            items=(
                EodSignalItemV3(
                    signal_id="sig-v1-1",
                    instrument_id=1,
                    ts_code="510300.SH",
                    name="HS300 ETF",
                    direction="buy",
                    target_weight=0.5,
                    score=1.0,
                    rank=1,
                    reference_price=4.0,
                ),
            ),
        )
    )
    # Create Draft v2, activate AFTER window (Apr 20), then create Draft v3!
    v2_draft = strat_store.clone_latest(
        "s-hist", now=datetime(2026, 4, 20, 9, 0, tzinfo=UTC)
    )
    assert v2_draft is not None
    strat_store.update_draft(
        StrategySpecV3(
            strategy_id="s-hist",
            version=2,
            name="Active v2 later",
            state="draft",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="f2", expression="ts_pct_change(eq.close, 20)"
                    ),
                ),
                top_k=10,
            ),
            created_at=v2_draft.created_at,
            updated_at=v2_draft.updated_at,
        )
    )
    strat_store.activate_version("s-hist", now=datetime(2026, 4, 20, 9, 5, tzinfo=UTC))
    strat_store.clone_latest("s-hist", now=datetime(2026, 4, 25, 9, 0, tzinfo=UTC))
    return v1


def test_live_backtest_drift_resolves_historical_version_and_preserves_sell_gap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression (#16 & Spec C1): drift uses historical version & real gap side/qty."""
    pool = SQLitePool(str(tmp_path / "meta.sqlite"))
    strat_store = SQLiteStrategySpecV3Store(pool)
    strat_store.init_schema()
    sig_store = SQLiteEodSignalV3Store(pool)
    sig_store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()
    control, cat_store = (
        ReferenceStore(tmp_path / "state"),
        LakeCatalogStore(tmp_path / "state"),
    )
    days = [date(2026, 4, 1), date(2026, 4, 2), date(2026, 4, 3)]
    control.upsert_trading_calendar("SSE", [(d, True) for d in days])
    try:
        v1 = _seed_versioned_history(strat_store, sig_store)

        paper_acct = AccountDefinition(
            account_id="paper:s-hist",
            kind=AccountKind.PAPER,
            name="Paper Hist",
            opened_at=datetime(2026, 4, 1, 9, 0, tzinfo=UTC),
        )
        journal.create_account(paper_acct)
        journal.append(
            create_account_event(
                account=paper_acct,
                draft=AccountEventDraft(
                    event_id="p-open",
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2026-04-01",
                    settlement_date="2026-04-01",
                    recorded_at=datetime(2026, 4, 1, 9, 0, tzinfo=UTC),
                    idempotency_key="p-open",
                    actor="paper",
                    source=AccountEventSource.PAPER_ENGINE,
                    gross_amount=Decimal("100000"),
                ),
            )
        )
        paper_store.upsert_auto_follow_binding(
            PaperAutoFollowBinding(
                account_id="paper:s-hist",
                strategy_id="s-hist",
                auto_follow=True,
                price_mode="next_open",
                slippage_bps=2.0,
                updated_at=datetime(2026, 4, 1, 9, 0, tzinfo=UTC),
            )
        )

        captured_calls: list[dict[str, object]] = []

        def _fake_runner(
            strategy_id: str,
            start_date: date,
            end_date: date,
            initial_cash: float,
            *,
            version: int | None = None,
            spec_hash: str | None = None,
        ) -> IsolatedTrack2Snapshot:
            _ = (start_date, end_date)
            captured_calls.append(
                {
                    "strategy_id": strategy_id,
                    "version": version,
                    "spec_hash": spec_hash,
                }
            )
            return IsolatedTrack2Snapshot(
                run_id="iso-1",
                nav_series=(
                    ("2026-04-01", initial_cash),
                    ("2026-04-02", initial_cash),
                    ("2026-04-03", initial_cash),
                ),
                fills=(),
                blocked_orders=(),
            )

        fake_math = MagicMock()
        fake_math.compute_live_backtest_drift.return_value = MagicMock(
            spec=AppLiveBacktestDriftReport
        )
        drift_svc = LiveBacktestDriftQueryService(
            journal=journal,
            paper_store=paper_store,
            lake_query=MagicMock(),
            reference_store=control,
            catalog_store=cat_store,
            strategy_store=strat_store,
            drift_math=fake_math,
            backends=DriftBacktestBackends(
                isolated_track2_runner=_fake_runner,
                signal_store=sig_store,
            ),
        )
        view = drift_svc.get_drift(
            paper_account_id="paper:s-hist",
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 3),
        )
        assert view.strategy_version == 1
        assert view.spec_hash == v1.spec_hash
        assert captured_calls == [
            {
                "strategy_id": "s-hist",
                "version": 1,
                "spec_hash": v1.spec_hash,
            }
        ]

        # Without signal_store: Active v2 is chosen, NEVER Draft v3!
        drift_no_sig = LiveBacktestDriftQueryService(
            journal=journal,
            paper_store=paper_store,
            lake_query=MagicMock(),
            reference_store=control,
            catalog_store=cat_store,
            strategy_store=strat_store,
            drift_math=fake_math,
            backends=DriftBacktestBackends(isolated_track2_runner=_fake_runner),
        )
        view_active = drift_no_sig.get_drift(
            paper_account_id="paper:s-hist",
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 3),
        )
        assert view_active.strategy_version == 2

        # Verify isolated snapshot resolves exact version & preserves sell gap!
        fake_report = SimpleNamespace(
            run_id="bt-gap-1",
            nav_series=(("2026-04-02", 100_000.0),),
            fill_log=(),
            order_execution_gaps=(
                OrderExecutionGap(
                    trade_date="2026-04-02",
                    order_id="ord-sell-1",
                    instrument_id=InstrumentId(1),
                    reason="limit_down_blocked",
                    can_retry=True,
                    side="sell",
                    target_quantity=500.0,
                ),
            ),
        )
        seen_specs: list[StrategySpecV3] = []

        def _fake_isolated(req: Track2V3RunRequest, **_kwargs: object) -> object:
            seen_specs.append(req.spec)
            return fake_report

        monkeypatch.setattr(
            "ditto_application.processes.strategy_v3.track2_runner.run_strategy_v3_track2_isolated",
            _fake_isolated,
        )
        fake_market = MagicMock()
        fake_market.reference_store.get_ts_codes_by_ids.return_value = {1: "510300.SH"}
        snap = run_strategy_v3_track2_isolated_snapshot(
            Track2IsolatedSnapshotRequest(
                strategy_id="s-hist",
                version=1,
                spec_hash=v1.spec_hash,
                start_date=date(2026, 4, 1),
                end_date=date(2026, 4, 3),
                initial_cash=100_000.0,
            ),
            strategy_store=strat_store,
            lake_market=fake_market,
            dual_speed=MagicMock(),
        )
        assert len(seen_specs) == 1
        assert seen_specs[0].version == 1
        assert seen_specs[0].spec_hash == v1.spec_hash
        assert len(snap.blocked_orders) == 1
        assert snap.blocked_orders[0].side == "sell"
        assert snap.blocked_orders[0].target_quantity == pytest.approx(500.0)
        assert snap.blocked_orders[0].is_halt_or_limit is True
    finally:
        journal.close()
        pool.close_all()
