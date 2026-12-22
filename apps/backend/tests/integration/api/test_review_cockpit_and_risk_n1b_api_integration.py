"""FastAPI ASGI integration tests for Stage N1B Part 2 Review Cockpit & Risk."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from dishka.integrations.fastapi import setup_dishka
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.container import make_async_app_container
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    Environment,
    ObservabilitySettings,
    Settings,
    SQLitePool,
    SystemSettings,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient

_NOW = datetime(2025, 3, 1, 16, 0, tzinfo=UTC)


def _seed_n1b_lake(state_root: Path) -> list[date]:
    lake_dir = state_root / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)

    days: list[date] = []
    cur = date(2025, 1, 2)
    while len(days) < 25:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])

    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="600001.SH",
                ticker="600001",
                name="BankOne",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2020, 1, 1),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="600002.SH",
                ticker="600002",
                name="TechTwo",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2020, 1, 1),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=300300,
                ts_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
                is_active=True,
            ),
        ]
    )

    eq_rows: list[dict[str, object]] = []
    for idx, d in enumerate(days):
        # Stock 1: drops early (20->15 on days 0..4), rebounds to 20 by day 10,
        # then dips mildly 20->19 on day 15 and ends at 21.
        if idx <= 4:
            px1 = 20.0 - idx * 1.25
        elif idx <= 10:
            px1 = 15.0 + (idx - 4) * (5.0 / 6.0)
        elif idx <= 15:
            px1 = 20.0 - (idx - 10) * 0.2
        else:
            px1 = 19.0 + (idx - 15) * 0.25
        px2 = 10.0 + idx * 0.4
        for iid, _ts, px in ((1, "600001.SH", px1), (2, "600002.SH", px2)):
            eq_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": d,
                    "open": round(px, 4),
                    "high": round(px * 1.02, 4),
                    "low": round(px * 0.98, 4),
                    "close": round(px, 4),
                    "pre_close": round(px, 4),
                    "volume": 1_000_000.0,
                    "amount": round(px * 1_000_000.0, 2),
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                    "limit_rule": "10pct",
                    "up_limit": round(px * 1.1, 2),
                    "down_limit": round(px * 0.9, 2),
                    "is_suspended": False,
                }
            )
    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            [
                {
                    "taxonomy": "sw_2021",
                    "instrument_id": 1,
                    "l1_code": "SW_BANK",
                    "raw_effective_from": date(2020, 1, 1),
                    "effective_from": date(2020, 1, 1),
                    "effective_to": date(9999, 12, 31),
                    "available_date": date(2020, 1, 1),
                },
                {
                    "taxonomy": "sw_2021",
                    "instrument_id": 2,
                    "l1_code": "SW_ELEC",
                    "raw_effective_from": date(2020, 1, 1),
                    "effective_from": date(2020, 1, 1),
                    "effective_to": date(9999, 12, 31),
                    "available_date": date(2020, 1, 1),
                },
            ]
        ),
        partition_key="all",
    )
    writer.write_partition(
        "idx_constituent_weight_monthly",
        pl.DataFrame(
            [
                {
                    "index_instrument_id": 300300,
                    "instrument_id": 1,
                    "obs_date": days[0],
                    "available_date": days[0],
                    "weight": 0.60,
                },
                {
                    "index_instrument_id": 300300,
                    "instrument_id": 2,
                    "obs_date": days[0],
                    "available_date": days[0],
                    "weight": 0.40,
                },
            ]
        ),
        partition_key="2025",
    )
    return days


@pytest.fixture
def n1b_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, list[date], Path]]:
    config = tmp_path / "config"
    state = tmp_path / "state_root"
    cache = tmp_path / "cache"
    logs = tmp_path / "logs"
    for p in (config, state, cache, logs):
        p.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config))
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(cache))
    monkeypatch.setenv("DITTO_LOG_DIR", str(logs))
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.setenv(
        "DITTO_WORKSTATION_SQLITE_PATH",
        str(state / "workstation" / "workstation.sqlite"),
    )
    monkeypatch.setenv("TUSHARE_HTTP_BASE_URL", "http://127.0.0.1:9/disabled")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    days = _seed_n1b_lake(state)

    container = make_async_app_container()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            await container.close()

    app = create_openapi_app(include_debug=False)
    app.router.lifespan_context = _lifespan
    setup_dishka(container=container, app=app)
    app.state.runtime_paths = RuntimePaths(
        config_root=config, state_root=state, cache_root=cache
    )
    app.state.runtime_initialized = True
    app.state.build_metadata = BuildMetadata(
        product_version="0.1.0",
        git_sha="a" * 40,
        api_contract_version="v1",
        api_contract_sha256="b" * 64,
    )
    app.state.settings = Settings(
        system=SystemSettings(environment=Environment.TESTING),
        observability=ObservabilitySettings(),
    )

    with TestClient(app) as client:
        yield client, days, state


def _seed_n1b_accounts_strategy_and_signals(
    client: TestClient, days: list[date], state_root: Path
) -> None:
    r_m = client.post(
        "/api/v1/portfolio/accounts",
        json={
            "account_id": "manual-n1b",
            "name": "Manual N1B",
            "opened_at": f"{days[0].isoformat()}T09:00:00+08:00",
        },
    )
    assert r_m.status_code == 201, r_m.text
    r_m_open = client.post(
        "/api/v1/portfolio/accounts/manual-n1b/events",
        headers={"Idempotency-Key": "m-open-n1b"},
        json={
            "event_type": "opening_cash",
            "trade_date": days[10].isoformat(),
            "settlement_date": days[10].isoformat(),
            "actor": "tester",
            "gross_amount": "100000",
            "net_cash": "100000",
        },
    )
    assert r_m_open.status_code == 201, r_m_open.text

    # Empty positions state -> 200 OK, cash=100%, tail risk=null
    r_empty = client.get(
        "/api/v1/portfolio/risk/overview",
        params={"account_id": "manual-n1b", "as_of_date": days[15].isoformat()},
    )
    assert r_empty.status_code == 200, r_empty.text
    d_empty = r_empty.json()["data"]
    assert d_empty["account_state"] == "empty_positions"
    assert d_empty["cash_weight"] == pytest.approx(1.0)
    assert d_empty["max_drawdown_rate"] is None

    # Record BUY on day 10 (price=20) so realized DD is mild vs 120d simulated (-25%)
    r_buy = client.post(
        "/api/v1/portfolio/accounts/manual-n1b/events",
        headers={"Idempotency-Key": "m-buy-n1b"},
        json={
            "event_type": "buy",
            "trade_date": days[10].isoformat(),
            "settlement_date": days[11].isoformat(),
            "actor": "tester",
            "instrument_id": 1,
            "quantity": "1000",
            "price": "20.00",
            "gross_amount": "20000",
            "fees": "6.00",
            "tax": "0.00",
            "net_cash": "-20006.00",
        },
    )
    assert r_buy.status_code == 201, r_buy.text

    r_p = client.post(
        "/api/v1/portfolio/paper/accounts",
        headers={"Idempotency-Key": "p-open-n1b"},
        json={
            "account_id": "paper-n1b",
            "name": "Paper N1B",
            "opened_at": f"{days[0].isoformat()}T09:00:00+08:00",
            "trade_date": days[10].isoformat(),
            "initial_cash": "100000",
        },
    )
    assert r_p.status_code == 201, r_p.text

    r_strat = client.post(
        "/api/v1/strategies",
        json={
            "strategy_id": "strat-n1b",
            "name": "N1B Strategy",
            "universe": {"asset_class": "stock", "universe_id": "csi300"},
            "alpha": {
                "factors": [{"name": "mom", "expression": "eq.close"}],
                "top_k": 2,
            },
            "allocation": {"rebalance_freq": "weekly", "enter_rank": 2, "exit_rank": 2},
        },
    )
    assert r_strat.status_code == 201, r_strat.text
    r_act = client.post(
        "/api/v1/strategies/strat-n1b/activate",
        json={"auto_follow_paper": False},
    )
    assert r_act.status_code == 200, r_act.text

    pool = SQLitePool(str(state_root / "workstation" / "workstation.sqlite"))
    try:
        sig_store = SQLiteEodSignalStore(pool)
        sig_store.init_schema()
        sig_store.save_package(
            EodSignalPackage(
                package_id="pkg-n1b-1",
                strategy_id="strat-n1b",
                strategy_version=1,
                strategy_name="N1B Strategy",
                signal_date=days[10],
                intended_trade_date=days[11],
                spec_hash="strategy-spec-v3:sha256:" + "c" * 64,
                created_at=_NOW,
                items=(
                    EodSignalItem(
                        signal_id="sig-1",
                        instrument_id=1,
                        ts_code="600001.SH",
                        name="BankOne",
                        direction="buy",
                        target_weight=0.50,
                        score=1.0,
                        rank=1,
                        reference_price=20.0,
                    ),
                ),
            )
        )
        sig_store.save_package(
            EodSignalPackage(
                package_id="pkg-n1b-2",
                strategy_id="strat-n1b",
                strategy_version=1,
                strategy_name="N1B Strategy",
                signal_date=days[15],
                intended_trade_date=days[16],
                spec_hash="strategy-spec-v3:sha256:" + "c" * 64,
                created_at=_NOW,
                items=(
                    EodSignalItem(
                        signal_id="sig-2",
                        instrument_id=2,
                        ts_code="600002.SH",
                        name="TechTwo",
                        direction="buy",
                        target_weight=0.60,
                        score=1.0,
                        rank=1,
                        reference_price=16.0,
                    ),
                ),
            )
        )
    finally:
        pool.close_all()


def _assert_cockpit_endpoints(client: TestClient, days: list[date]) -> None:
    # Review Cockpit without comparators -> is_comparable=False, alpha_waterfall=null
    r_incomp = client.get(
        "/api/v1/portfolio/reviews/cockpit",
        params={
            "account_id": "manual-n1b",
            "start_date": days[11].isoformat(),
            "end_date": days[20].isoformat(),
        },
    )
    assert r_incomp.status_code == 200, r_incomp.text
    d_incomp = r_incomp.json()["data"]
    assert d_incomp["comparability"]["is_comparable"] is False
    assert d_incomp["alpha_waterfall"] is None

    # Review Cockpit comparable + benchmark_index_code=000300.SH (PIT index_weights)
    r_comp = client.get(
        "/api/v1/portfolio/reviews/cockpit",
        params={
            "account_id": "manual-n1b",
            "start_date": days[11].isoformat(),
            "end_date": days[20].isoformat(),
            "paper_account_id": "paper-n1b",
            "strategy_id": "strat-n1b",
            "benchmark_code": "000300.SH",
        },
    )
    assert r_comp.status_code == 200, r_comp.text
    d_comp = r_comp.json()["data"]
    assert d_comp["comparability"]["is_comparable"] is True
    assert d_comp["comparability"]["missing_comparators"] == []
    assert "rebalanced_signal_packages" in d_comp["comparability"]["model_basis"]
    wf = d_comp["alpha_waterfall"]
    assert wf is not None
    assert len(wf["steps"]) == 8
    assert [leg["leg_id"] for leg in wf["legs"]] == [
        "friction",
        "timing",
        "veto",
        "override_exit",
        "unexplained_residual",
    ]
    assert abs(wf["identity_error"]) < 1e-9
    br = d_comp["brinson"]
    assert br["benchmark_code"] == "000300.SH"
    assert br["benchmark_caliber"] == "index_weights"
    assert br["benchmark_fallback_reason"] is None
    assert br["periods_count"] > 1
    assert abs(br["residual_error"]) <= 1e-10

    # Unseeded benchmark_index_code=000852.SH -> explicit equal_weight_fallback
    r_fb = client.get(
        "/api/v1/portfolio/reviews/cockpit",
        params={
            "account_id": "manual-n1b",
            "start_date": days[11].isoformat(),
            "end_date": days[20].isoformat(),
            "benchmark_code": "000852.SH",
        },
    )
    assert r_fb.status_code == 200, r_fb.text
    br_fb = r_fb.json()["data"]["brinson"]
    assert br_fb["benchmark_code"] == "000852.SH"
    assert br_fb["benchmark_caliber"] == "equal_weight_fallback"
    assert br_fb["benchmark_fallback_reason"] is not None


def test_n1b_review_cockpit_and_risk_http_contracts(
    n1b_client: tuple[TestClient, list[date], Path],
) -> None:
    """Exercise N1B Review Cockpit & Portfolio Risk over real FastAPI ASGI."""
    client, days, state_root = n1b_client

    # 1. Zero accounts -> 200 OK with missing_account & null risk/cash metrics!
    for probe_d in (days[-1].isoformat(), "0001-01-01", "9999-12-31"):
        r_miss = client.get(
            "/api/v1/portfolio/risk/overview",
            params={"as_of_date": probe_d},
        )
        assert r_miss.status_code == 200, r_miss.text
        d_miss = r_miss.json()["data"]
        assert d_miss["account_state"] == "missing_account"
        assert d_miss["cash_weight"] is None
        assert d_miss["max_drawdown_rate"] is None
        assert d_miss["annualized_volatility_rate"] is None
        assert d_miss["var_95_daily_rate"] is None
        assert d_miss["realized_account_max_drawdown_rate"] is None
        assert (
            d_miss["current_holdings_simulated_120d_risk"]["max_drawdown_rate"] is None
        )

    # 2. Seed accounts, strategy, signals & check empty_positions state
    _seed_n1b_accounts_strategy_and_signals(client, days, state_root)

    # 3. Risk overview ready state + realized vs simulated DD + factor denominator
    r_ready = client.get(
        "/api/v1/portfolio/risk/overview",
        params={"account_id": "manual-n1b", "as_of_date": days[20].isoformat()},
    )
    assert r_ready.status_code == 200, r_ready.text
    d_ready = r_ready.json()["data"]
    assert d_ready["account_state"] == "ready"
    assert d_ready["realized_account_max_drawdown_rate"] is not None
    assert (
        d_ready["current_holdings_simulated_120d_risk"]["max_drawdown_rate"] is not None
    )
    assert (
        d_ready["realized_account_max_drawdown_rate"]
        > d_ready["current_holdings_simulated_120d_risk"]["max_drawdown_rate"]
    )
    assert len(d_ready["factor_health"]) == 1
    assert d_ready["factor_health"][0]["target_window_days"] == 252
    assert d_ready["factor_health"][0]["valid_days"] < 252
    assert d_ready["factor_health"][0]["evaluation_status"] == "insufficient_sample"
    assert d_ready["factor_health"][0]["status"] == "insufficient_history"

    # 4. Review Cockpit comparability, 8-step waterfall & Carino Brinson contracts
    _assert_cockpit_endpoints(client, days)
