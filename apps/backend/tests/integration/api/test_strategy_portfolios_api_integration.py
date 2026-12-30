"""ASGI + Dishka + Lake v2 integration tests for StrategyPortfolio API & Wave 2."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from dishka import AsyncContainer
from dishka.integrations.fastapi import setup_dishka
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.container import make_async_app_container
from ditto_data.catalog.lake_catalog_store import IngestionRunInput, LakeCatalogStore
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    Environment,
    ObservabilitySettings,
    Settings,
    SystemSettings,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _trading_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _seed_lake(state_root: Path) -> list[date]:
    lake_dir = state_root / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)

    days = _trading_days(date(2025, 2, 10), 45)
    open_set = set(_trading_days(days[0], len(days) + 1))
    cal_rows: list[tuple[date, bool]] = []
    cur = days[0]
    end = max(open_set)
    while cur <= end:
        cal_rows.append((cur, cur in open_set))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_rows)

    masters = [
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
        for i in range(1, 5)
    ]
    ref_store.upsert_instruments(masters)

    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []

    # Deterministic varied drifts so momentum & reversal strategies diverge cleanly
    for i in range(1, 5):
        px = 10.0 + i * 2.0
        for idx, d in enumerate(days):
            pre_close = round(px, 2)
            up_limit = round(pre_close * 1.10, 2)
            down_limit = round(pre_close * 0.90, 2)
            # Flip leadership midway so strategies produce distinct return streams
            if idx < 22:
                ret = 0.002 * i if i % 2 == 0 else -0.001 * i
            else:
                ret = -0.0015 * i if i % 2 == 0 else 0.003 * i
            close = round(max(2.0, pre_close * (1.0 + ret)), 2)
            open_p = round(max(2.0, pre_close * (1.0 + ret * 0.5)), 2)
            high = min(up_limit, round(max(open_p, close) * 1.008, 2))
            low = max(down_limit, round(min(open_p, close) * 0.992, 2))
            vol = 2_000_000.0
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
                    "amount": round(close * vol, 2),
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                    "limit_rule": "10pct",
                    "up_limit": up_limit,
                    "down_limit": down_limit,
                    "is_suspended": False,
                }
            )
            basic_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "pe": 12.0 + i * 2.0,
                    "pe_ttm": 12.0 + i * 2.0,
                    "pb": 2.0,
                    "ps": 1.5,
                    "ps_ttm": 1.5,
                    "dividend_yield": 1.0,
                    "dividend_yield_ttm": 1.0,
                    "total_market_cap": 6_000_000_000.0 * i,
                    "float_market_cap": 5_000_000_000.0 * i,
                    "free_float_shares": 100_000_000.0,
                    "free_float_turnover_rate": 1.5,
                    "volume_ratio": 1.0,
                }
            )
            px = close
        ind_rows.append(
            {
                "taxonomy": "sw_2021",
                "instrument_id": i,
                "l1_code": "SW_ELEC" if i <= 2 else "SW_BANK",
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": date(9999, 12, 31),
                "available_date": date(2020, 1, 1),
            }
        )

    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "eq_valuation_daily", pl.DataFrame(basic_rows), partition_key="2025"
    )
    writer.write_partition(
        "ref_industry_intervals", pl.DataFrame(ind_rows), partition_key="all"
    )
    return days


def _create_strategy_payload(
    strategy_id: str,
    name: str,
    expression: str,
) -> dict[str, object]:
    return {
        "strategy_id": strategy_id,
        "name": name,
        "description": f"Test strategy {name}",
        "universe": {
            "asset_class": "stock",
            "exclude_st": False,
            "exclude_suspended": False,
            "min_listing_days": 0,
            "exclude_one_word_limit": False,
        },
        "alpha": {
            "factors": [{"name": "f1", "expression": expression, "weight": 1.0}],
            "top_k": 2,
        },
        "regime": {},
        "allocation": {
            "allocation_method": "equal_weight",
            "rebalance_freq": "weekly",
            "enter_rank": 2,
            "exit_rank": 3,
            "max_single_weight": 0.60,
        },
        "execution": {
            "price_mode": "next_open",
            "impact_model": "none",
            "base_slippage_bps": 0.0,
            "max_adv_participation": 1.0,
        },
    }


def test_openapi_schema_exposes_strategy_portfolio_routes() -> None:
    """OpenAPI schema exposes all 7 StrategyPortfolio routes with operation_ids."""
    schema = create_openapi_app(include_debug=False).openapi()
    paths = schema["paths"]
    assert "/api/v1/strategy-portfolios" in paths
    assert "/api/v1/strategy-portfolios/{portfolio_id}" in paths
    assert "/api/v1/strategy-portfolios/{portfolio_id}/analytics" in paths
    assert "/api/v1/strategy-portfolios/{portfolio_id}/netted-signals" in paths
    assert "/api/v1/strategy-portfolios/{portfolio_id}/simulate-joint" in paths
    assert (
        paths["/api/v1/strategy-portfolios"]["get"]["operationId"]
        == "strategy_portfolios_list"
    )
    assert (
        paths["/api/v1/strategy-portfolios"]["post"]["operationId"]
        == "strategy_portfolios_create"
    )
    assert (
        paths["/api/v1/strategy-portfolios/{portfolio_id}"]["get"]["operationId"]
        == "strategy_portfolios_get"
    )
    assert (
        paths["/api/v1/strategy-portfolios/{portfolio_id}"]["put"]["operationId"]
        == "strategy_portfolios_update"
    )
    assert (
        paths["/api/v1/strategy-portfolios/{portfolio_id}"]["delete"]["operationId"]
        == "strategy_portfolios_delete"
    )
    assert (
        paths["/api/v1/strategy-portfolios/{portfolio_id}/analytics"]["get"][
            "operationId"
        ]
        == "strategy_portfolios_get_analytics"
    )
    assert (
        paths["/api/v1/strategy-portfolios/{portfolio_id}/netted-signals"]["post"][
            "operationId"
        ]
        == "strategy_portfolios_netted_signals"
    )


def _build_asgi_test_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[FastAPI, AsyncContainer, list[date]]:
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
    monkeypatch.setenv("SQLITE_PATH", str(state / "metadata" / "metadata.sqlite"))
    monkeypatch.setenv(
        "DITTO_WORKSTATION_SQLITE_PATH",
        str(state / "workstation" / "workstation.sqlite"),
    )
    monkeypatch.setenv("TUSHARE_HTTP_BASE_URL", "http://127.0.0.1:9/disabled")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")

    days = _seed_lake(state)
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
    return app, container, days


async def _seed_offsetting_packages(
    container: AsyncContainer,
    *,
    prior_d: date,
    sig_d: date,
    next_d: date,
) -> None:
    sig_store = await container.get(SQLiteEodSignalStore)
    now = datetime(2025, 4, 1, 16, 0, tzinfo=UTC)

    def _item(sid: str, iid: int, w: float, d_str: str) -> EodSignalItem:
        return EodSignalItem(
            signal_id=f"sig:{sid}:{d_str}:{iid}",
            instrument_id=iid,
            ticker=f"60000{iid}.SH",
            name=f"Stock{iid}",
            direction="buy" if w > 0 else "sell",
            target_weight=w,
            score=1.0,
            rank=1,
            reference_price=12.0,
            industry="电子" if iid <= 2 else "银行",
        )

    for pkg in (
        EodSignalPackage(
            package_id=f"pkg:mom:{prior_d.isoformat()}",
            strategy_id="strat-mom",
            strategy_version=1,
            strategy_name="Momentum",
            signal_date=prior_d,
            intended_trade_date=sig_d,
            spec_hash="h1",
            created_at=now,
            items=(_item("strat-mom", 1, 1.0, prior_d.isoformat()),),
        ),
        EodSignalPackage(
            package_id=f"pkg:rev:{prior_d.isoformat()}",
            strategy_id="strat-rev",
            strategy_version=1,
            strategy_name="Reversal",
            signal_date=prior_d,
            intended_trade_date=sig_d,
            spec_hash="h2",
            created_at=now,
            items=(_item("strat-rev", 2, 1.0, prior_d.isoformat()),),
        ),
        EodSignalPackage(
            package_id=f"pkg:mom:{sig_d.isoformat()}",
            strategy_id="strat-mom",
            strategy_version=1,
            strategy_name="Momentum",
            signal_date=sig_d,
            intended_trade_date=next_d,
            spec_hash="h1",
            created_at=now,
            items=(
                _item("strat-mom", 2, 1.0, sig_d.isoformat()),
                _item("strat-mom", 1, 0.0, sig_d.isoformat()),
            ),
        ),
        EodSignalPackage(
            package_id=f"pkg:rev:{sig_d.isoformat()}",
            strategy_id="strat-rev",
            strategy_version=1,
            strategy_name="Reversal",
            signal_date=sig_d,
            intended_trade_date=next_d,
            spec_hash="h2",
            created_at=now,
            items=(
                _item("strat-rev", 1, 1.0, sig_d.isoformat()),
                _item("strat-rev", 2, 0.0, sig_d.isoformat()),
            ),
        ),
    ):
        sig_store.save_package(pkg)


def _create_member_strategies(client: TestClient) -> None:
    for sid, name, expr in (
        ("strat-mom", "Momentum", "ts_pct_change(eq.close, 5)"),
        ("strat-rev", "Reversal", "-1 * ts_pct_change(eq.close, 5)"),
        ("strat-draft", "DraftOnly", "ts_pct_change(eq.close, 3)"),
    ):
        r = client.post(
            "/api/v1/strategies",
            json=_create_strategy_payload(sid, name, expr),
        )
        assert r.status_code == 201, r.text
    for sid in ("strat-mom", "strat-rev"):
        r_act = client.post(
            f"/api/v1/strategies/{sid}/activate",
            json={"auto_follow_paper": False},
        )
        assert r_act.status_code == 200, r_act.text


def _assert_portfolio_crud_and_validation(client: TestClient) -> None:
    assert client.get("/api/v1/strategy-portfolios").json()["data"]["portfolios"] == []
    r_too_few = client.post(
        "/api/v1/strategy-portfolios",
        json={
            "portfolio_id": "port-bad",
            "name": "One Member",
            "weighting_mode": "inverse_vol",
            "members": [{"strategy_id": "strat-mom"}],
        },
    )
    assert r_too_few.status_code == 422

    r_draft = client.post(
        "/api/v1/strategy-portfolios",
        json={
            "portfolio_id": "port-draft",
            "name": "With Draft",
            "weighting_mode": "fixed",
            "members": [
                {"strategy_id": "strat-mom", "fixed_weight": 0.5},
                {"strategy_id": "strat-draft", "fixed_weight": 0.5},
            ],
        },
    )
    assert r_draft.status_code == 409

    r_create = client.post(
        "/api/v1/strategy-portfolios",
        json={
            "portfolio_id": "port-core",
            "name": "Core Mom+Rev",
            "weighting_mode": "fixed",
            "rebalance_sync_mode": "unified",
            "members": [
                {"strategy_id": "strat-mom", "fixed_weight": 0.5},
                {"strategy_id": "strat-rev", "fixed_weight": 0.5},
            ],
        },
    )
    assert r_create.status_code == 201, r_create.text
    assert r_create.json()["data"]["portfolio_id"] == "port-core"
    assert (
        client.get("/api/v1/strategy-portfolios/port-core").json()["data"]["name"]
        == "Core Mom+Rev"
    )


def test_portfolio_defaults_to_latest_bars_not_future_calendar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, container, days = _build_asgi_test_app(tmp_path, monkeypatch)
    last = days[-1]
    following = _trading_days(last + timedelta(days=1), 2)
    ref = ReferenceStore(tmp_path / "state_root")
    ref.upsert_trading_calendar(
        "SSE",
        [
            (day, day in following)
            for day in (last + timedelta(days=i) for i in range(1, 6))
        ],
    )
    with TestClient(app) as client:
        _create_member_strategies(client)
        _assert_portfolio_crud_and_validation(client)
        asyncio.run(
            _seed_offsetting_packages(
                container, prior_d=days[-2], sig_d=last, next_d=following[0]
            )
        )
        base = "/api/v1/strategy-portfolios/port-core"
        analytics = client.get(f"{base}/analytics")
        assert analytics.status_code == 200, analytics.text
        assert analytics.json()["data"]["as_of_date"] == last.isoformat()
        result = client.post(f"{base}/netted-signals", json={})
        assert result.status_code == 200, result.text
        package = result.json()["data"]
        assert package["signal_date"] == last.isoformat()
        assert package["intended_trade_date"] == following[0].isoformat()
        assert [item["reference_price"] for item in package["items"]] == [12.0, 12.0]
        missing = client.post(
            f"{base}/netted-signals", json={"signal_date": following[0].isoformat()}
        )
        assert missing.status_code == 422, missing.text
        assert "缺少当日行情" in missing.text

        async def check_no_writes() -> None:
            store = await container.get(SQLiteEodSignalStore)
            assert not store.list_by_date(following[0])
            assert not store.list_by_date(days[-4])

        preview = client.post(
            f"{base}/netted-signals",
            json={"signal_date": days[-4].isoformat(), "persist": False},
        )
        assert preview.status_code == 200, preview.text
        asyncio.run(check_no_writes())
        beyond = client.post(
            f"{base}/netted-signals", json={"signal_date": following[-1].isoformat()}
        )
        assert beyond.status_code == 422
        assert "下一交易日" in beyond.text

        # A failed same-day refresh keeps the watermark date and the saved packages.
        catalog = LakeCatalogStore(tmp_path / "state_root")
        catalog.record_ingestion_run(
            IngestionRunInput(
                wave="wave1",
                dataset_key="eq_bar_daily",
                target_date=last,
                status="failed",
                update_watermark_status="failed",
            )
        )
        blocked = client.post(f"{base}/netted-signals", json={})
        assert blocked.status_code == 422, blocked.text
        assert "行情" in blocked.text
        assert client.get(f"{base}/analytics").status_code == 200


def test_strategy_portfolios_crud_analytics_netting_and_wave2_asgi(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end ASGI test for CRUD, analytics, offsetting netting & Wave 2 hook."""
    app, container, days = _build_asgi_test_app(tmp_path, monkeypatch)

    with TestClient(app) as client:
        _create_member_strategies(client)
        _assert_portfolio_crud_and_validation(client)

        as_of_d = days[-2]
        r_ana = client.get(
            "/api/v1/strategy-portfolios/port-core/analytics",
            params={
                "as_of_date": as_of_d.isoformat(),
                "lookback_days": 30,
                "rolling_window": 10,
            },
        )
        assert r_ana.status_code == 200, r_ana.text
        ana = r_ana.json()["data"]
        assert len(ana["strategy_ids"]) == 2
        assert sum(ana["member_weights"].values()) == pytest.approx(1.0, abs=1e-6)
        assert ana["correlation_matrix"][0][0] == pytest.approx(1.0)
        assert len(ana["nav_series"]) > 5

        # Portfolio with 0 persisted signals auto-generates PIT joint backtest
        r_joint = client.post(
            "/api/v1/strategy-portfolios/port-core/simulate-joint",
            json={
                "start_date": days[12].isoformat(),
                "end_date": days[-2].isoformat(),
                "as_of_date": days[-2].isoformat(),
                "initial_cash_cny": 1_000_000.0,
                "enable_gc001": True,
            },
        )
        assert r_joint.status_code == 200, r_joint.text
        joint = r_joint.json()["data"]
        assert joint["signal_source"] == "pit_generated"
        assert len(joint["dates"]) > 5
        assert len(joint["netted_nav_series"]) == len(joint["dates"])
        assert joint["netted_order_count"] >= 1
        assert joint["realized_netting_savings_cny"] >= 0.0

        asyncio.run(
            _seed_offsetting_packages(
                container, prior_d=days[-3], sig_d=days[-2], next_d=days[-1]
            )
        )
        r_net = client.post(
            "/api/v1/strategy-portfolios/port-core/netted-signals",
            json={
                "signal_date": days[-2].isoformat(),
                "total_capital_cny": 1_000_000.0,
            },
        )
        assert r_net.status_code == 200, r_net.text
        net = r_net.json()["data"]
        assert net["gross_turnover"] == pytest.approx(2.0, abs=1e-6)
        assert net["net_turnover"] == pytest.approx(0.0, abs=1e-6)
        assert net["netting_saved_cny"] == pytest.approx(2_000_000.0, abs=1.0)
        assert net["netting_efficiency_ratio"] == pytest.approx(1.0, abs=1e-6)
        for sym_detail in net["symbol_details"]:
            assert sym_detail["offset_weight"] == pytest.approx(0.5, abs=1e-6)
            assert sym_detail["net_delta_weight"] == pytest.approx(0.0, abs=1e-6)

        # Wave 2 post-close automation emits unified netted package
        async def _run_wave2() -> int:
            wave2 = await container.get(Wave2EodSignalAutomation)
            receipt = wave2.on_eod_signal_ready(days[-1])
            return len(receipt.portfolio_netted_packages)

        assert asyncio.run(_run_wave2()) == 1

        r_put = client.put(
            "/api/v1/strategy-portfolios/port-core",
            json={
                "name": "Core RiskParity",
                "weighting_mode": "risk_parity",
                "rebalance_sync_mode": "independent",
                "status": "paused",
                "members": [
                    {"strategy_id": "strat-mom"},
                    {"strategy_id": "strat-rev"},
                ],
            },
        )
        assert r_put.status_code == 200, r_put.text
        assert r_put.json()["data"]["weighting_mode"] == "risk_parity"

        r_del = client.delete("/api/v1/strategy-portfolios/port-core")
        assert r_del.status_code == 200, r_del.text
        assert r_del.json()["data"]["deleted"] is True
        assert client.get("/api/v1/strategy-portfolios/port-core").status_code == 404
