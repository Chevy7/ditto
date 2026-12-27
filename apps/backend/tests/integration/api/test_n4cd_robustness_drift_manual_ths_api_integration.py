"""FastAPI ASGI integration & PIT tests for Stage N4C + N4D Backend."""

from __future__ import annotations

import base64
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from dishka.integrations.fastapi import setup_dishka
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.container import make_async_app_container
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore, LakeCommitRecord
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    Environment,
    ObservabilitySettings,
    Settings,
    SystemSettings,
)
from ditto_strategy.storage.sqlite.trial_counter import SQLiteStrategyTrialCounterStore
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _write_yearly_partitions(
    writer: LakePartitionWriter,
    dataset: str,
    rows: list[dict[str, object]],
) -> None:
    for year in (2024, 2025):
        subset = [
            r
            for r in rows
            if isinstance(r["trade_date"], date) and r["trade_date"].year == year
        ]
        if subset:
            writer.write_partition(
                dataset, pl.DataFrame(subset), partition_key=str(year)
            )


def _seed_n4cd_lake(
    state_root: Path,
) -> tuple[list[date], LakeCatalogStore, LakePartitionWriter]:
    lake_dir = state_root / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)

    # 75 trading days spanning late 2024 into early 2025
    days: list[date] = []
    cal_rows: list[tuple[date, bool]] = []
    cur = date(2024, 10, 15)
    while len(days) < 75:
        is_open = cur.weekday() < 5
        cal_rows.append((cur, is_open))
        if is_open:
            days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_rows)

    n_stocks = 10
    ref_store.upsert_instruments(
        [
            *[
                InstrumentMasterRow(
                    instrument_id=i,
                    vendor_code=f"6002{i:02d}.SH",
                    ticker=f"6002{i:02d}",
                    name=f"N4CDStock{i}",
                    asset_class="stock",
                    exchange="SSE",
                    board="MAIN",
                    list_date=date(2020, 1, 1),
                    is_active=True,
                    price_limit_rate=0.10,
                )
                for i in range(1, n_stocks + 1)
            ],
            InstrumentMasterRow(
                instrument_id=300300,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
                is_active=True,
            ),
        ]
    )

    rng = np.random.default_rng(20250419)
    mkt_rets = rng.normal(0.0006, 0.011, size=len(days))
    idx_rows: list[dict[str, object]] = []
    idx_px = 3700.0
    for t_idx, d in enumerate(days):
        prev_idx = idx_px
        idx_px = max(1000.0, idx_px * (1.0 + float(mkt_rets[t_idx])))
        idx_rows.append(
            {
                "instrument_id": 300300,
                "trade_date": d,
                "open": prev_idx,
                "high": max(prev_idx, idx_px) * 1.004,
                "low": min(prev_idx, idx_px) * 0.996,
                "close": idx_px,
                "pre_close": prev_idx,
                "change_rate": float(mkt_rets[t_idx]),
                "volume": 2e8,
                "amount": 3e11,
            }
        )
    _write_yearly_partitions(writer, "idx_bar_daily", idx_rows)

    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []

    for i in range(1, n_stocks + 1):
        ind_rows.append(
            {
                "taxonomy": "sw_2021",
                "instrument_id": i,
                "l1_code": f"SW_{i % 3}",
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": date(9999, 12, 31),
                "available_date": date(2020, 1, 1),
            }
        )
        px = 10.0 + i * 2.0
        circ_mv = 1.5e10 * (1.0 + 0.35 * i)
        for t_idx, d in enumerate(days):
            prev_px = px
            osc = 0.002 * np.sin(2.0 * np.pi * (t_idx / 12.0) + i * 0.7)
            ret = 0.7 * float(mkt_rets[t_idx]) + osc + float(rng.normal(0.0005, 0.012))
            open_px = max(1.0, prev_px * (1.0 + 0.25 * ret))
            px = max(1.0, prev_px * (1.0 + ret))
            vol = 4e6 + i * 3e5
            amt = px * vol
            eq_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "open": round(open_px, 4),
                    "high": round(max(open_px, px) * 1.01, 4),
                    "low": round(min(open_px, px) * 0.99, 4),
                    "close": round(px, 4),
                    "pre_close": round(prev_px, 4),
                    "volume": round(vol, 2),
                    "amount": round(amt, 2),
                    "adj_factor": 1.0,
                    "up_limit": round(prev_px * 1.1, 2),
                    "down_limit": round(prev_px * 0.9, 2),
                    "limit_rule": "10pct",
                    "is_suspended": False,
                    "adj_status": "OK",
                }
            )
            basic_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "pe": 14.0 + i,
                    "pe_ttm": 13.0 + i,
                    "pb": 1.4 + 0.15 * i,
                    "ps": 2.0,
                    "ps_ttm": 2.0,
                    "dividend_yield": 0.02,
                    "dividend_yield_ttm": 0.02,
                    "total_market_cap": circ_mv * 1.2,
                    "float_market_cap": circ_mv,
                    "free_float_shares": circ_mv / px,
                    "free_float_turnover_rate": 0.025 + 0.002 * i,
                    "volume_ratio": 1.0,
                }
            )

    _write_yearly_partitions(writer, "eq_bar_daily", eq_rows)
    _write_yearly_partitions(writer, "eq_valuation_daily", basic_rows)
    writer.write_partition(
        "ref_industry_intervals", pl.DataFrame(ind_rows), partition_key="all"
    )
    writer.write_partition(
        "idx_constituent_weight_monthly",
        pl.DataFrame(
            [
                {
                    "index_instrument_id": 300300,
                    "instrument_id": i,
                    "obs_date": days[0],
                    "available_date": days[0],
                    "weight": 1.0 / float(n_stocks),
                }
                for i in range(1, n_stocks + 1)
            ]
        ),
        partition_key="2024",
    )
    return days, cat_store, writer


@pytest.fixture
def n4cd_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, list[date], LakeCatalogStore, LakePartitionWriter]]:
    """Isolated FastAPI ASGI client backed by real Lake v2 + SQLite state."""
    state_root = tmp_path / "ditto-n4cd-state"
    config_root = tmp_path / "ditto-n4cd-config"
    cache_root = tmp_path / "ditto-n4cd-cache"
    logs_root = tmp_path / "ditto-n4cd-logs"
    for p in (state_root, config_root, cache_root, logs_root):
        p.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config_root))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("DITTO_LOG_DIR", str(logs_root))
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    monkeypatch.setenv(
        "DITTO_WORKSTATION_SQLITE_PATH",
        str(state_root / "workstation" / "workstation.sqlite"),
    )
    monkeypatch.setenv("TUSHARE_HTTP_BASE_URL", "http://127.0.0.1:9/disabled")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")

    days, store, writer = _seed_n4cd_lake(state_root)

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
        config_root=config_root,
        state_root=state_root,
        cache_root=cache_root,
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
        yield client, days, store, writer


def test_n4cd_openapi_operations_registered() -> None:
    """All N4C+N4D routes expose explicit operation_ids & initial-focus maturity."""
    schema = create_openapi_app(include_debug=False).openapi()
    paths = schema["paths"]

    expected = {
        ("/api/v1/backtests/rebalance-timing-sensitivity", "post"): (
            "backtests_run_rebalance_timing_sensitivity"
        ),
        ("/api/v1/backtests/cost-sensitivity", "post"): (
            "backtests_run_cost_sensitivity"
        ),
        ("/api/v1/backtests/block-bootstrap", "post"): (
            "backtests_run_block_bootstrap"
        ),
        ("/api/v1/portfolio/reviews/live-backtest-drift", "get"): (
            "portfolio_review_live_backtest_drift"
        ),
        ("/api/v1/portfolio/reviews/report-markdown", "get"): (
            "portfolio_review_export_markdown"
        ),
        (
            "/api/v1/portfolio/accounts/{account_id}/statement-imports/preview",
            "post",
        ): "portfolio_preview_statement_import",
    }
    for (path, method), op_id in expected.items():
        assert path in paths, f"missing OpenAPI path: {path}"
        op = paths[path][method]
        assert op["operationId"] == op_id
        assert op["x-ditto-maturity"] == "initial-focus"


@pytest.mark.pit
def test_n4c_robustness_3pack_and_pit_future_sentinel(
    n4cd_env: tuple[TestClient, list[date], LakeCatalogStore, LakePartitionWriter],
) -> None:
    """Rebalance-timing, cost-sensitivity, block-bootstrap & PIT future sentinel."""
    client, days, _store, writer = n4cd_env
    start_s = days[10].isoformat()
    as_of_s = days[55].isoformat()
    end_s = days[55].isoformat()

    # 1. Rebalance-Timing 5-Slot Matrix
    rt_payload = {
        "expression": "ts_pct_change(eq.close, 5)",
        "start_date": start_s,
        "end_date": end_s,
        "as_of_date": as_of_s,
        "rebalance_freq": "weekly",
        "top_k": 3,
    }
    rt_before = client.post(
        "/api/v1/backtests/rebalance-timing-sensitivity", json=rt_payload
    )
    assert rt_before.status_code == 200, rt_before.text
    rt_data_before = rt_before.json()["data"]
    assert len(rt_data_before["slots"]) == 5
    assert [s["slot_index"] for s in rt_data_before["slots"]] == [0, 1, 2, 3, 4]
    assert rt_data_before["robustness_grade"] in (
        "robust",
        "moderate",
        "luck_sensitive",
    )

    # PIT future sentinel: write a future date after as_of_date with 10x price spike
    future_day = date(2026, 1, 5)
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": i,
                    "trade_date": future_day,
                    "open": 9999.0,
                    "high": 9999.0,
                    "low": 9999.0,
                    "close": 9999.0,
                    "pre_close": 10.0,
                    "volume": 1e9,
                    "amount": 1e13,
                    "adj_factor": 1.0,
                    "up_limit": 11000.0,
                    "down_limit": 9000.0,
                    "limit_rule": "10pct",
                    "is_suspended": False,
                    "adj_status": "OK",
                }
                for i in range(1, 11)
            ]
        ),
        partition_key="2026",
    )
    rt_after = client.post(
        "/api/v1/backtests/rebalance-timing-sensitivity", json=rt_payload
    )
    assert rt_after.status_code == 200
    rt_data_after = rt_after.json()["data"]
    assert rt_data_after["slots"] == rt_data_before["slots"]
    assert rt_data_after["sharpe_range"] == rt_data_before["sharpe_range"]

    # 2. Cost Multiplier Sensitivity [1.0, 1.5, 2.0, 3.0]
    cs_res = client.post(
        "/api/v1/backtests/cost-sensitivity",
        json={
            "expression": "ts_pct_change(eq.close, 5)",
            "start_date": start_s,
            "end_date": end_s,
            "as_of_date": as_of_s,
            "rebalance_freq": "weekly",
            "top_k": 3,
            "base_slippage_bps": 12.0,
            "impact_y": 0.4,
            "multipliers": [1.0, 1.5, 2.0, 3.0],
        },
    )
    assert cs_res.status_code == 200, cs_res.text
    cs_data = cs_res.json()["data"]
    assert [p["multiplier"] for p in cs_data["points"]] == [1.0, 1.5, 2.0, 3.0]
    rets = [p["total_return_rate"] for p in cs_data["points"]]
    for prev_r, next_r in pairwise(rets):
        assert next_r <= prev_r + 1e-6

    # 3. Block Bootstrap via explicit daily_returns
    bb_payload = {
        "daily_returns": [0.01, -0.015, 0.008, 0.012, -0.02, 0.005] * 20,
        "block_size": 10,
        "n_samples": 1000,
        "seed": 42,
    }
    bb1 = client.post("/api/v1/backtests/block-bootstrap", json=bb_payload)
    bb2 = client.post("/api/v1/backtests/block-bootstrap", json=bb_payload)
    assert bb1.status_code == 200, bb1.text
    d1, d2 = bb1.json()["data"], bb2.json()["data"]
    assert d1["source"] == "daily_returns"
    assert d1["max_drawdown_rate"] == d2["max_drawdown_rate"]
    assert d1["terminal_return_rate"] == d2["terminal_return_rate"]
    dd = d1["max_drawdown_rate"]
    assert dd["p50"] <= dd["p95"] <= dd["p99"]
    tr = d1["terminal_return_rate"]
    assert tr["p01"] <= tr["p05"] <= tr["p50"] <= tr["p95"] <= tr["p99"]

    # 4. Create StrategySpec -> Track 2 full-backtest -> Block Bootstrap via run_id
    strat_res = client.post(
        "/api/v1/strategies",
        json={
            "strategy_id": "strat-n4c-robust",
            "name": "N4C Robustness Strategy",
            "universe": {"asset_class": "stock"},
            "alpha": {"composite_expression": "ts_pct_change(eq.close, 5)"},
            "allocation": {"rebalance_freq": "weekly", "enter_rank": 3},
        },
    )
    assert strat_res.status_code in (200, 201), strat_res.text
    full_bt = client.post(
        "/api/v1/strategies/strat-n4c-robust/full-backtest",
        json={
            "start_date": days[15].isoformat(),
            "end_date": days[50].isoformat(),
            "as_of_date": days[50].isoformat(),
            "initial_cash": 1_000_000.0,
        },
    )
    assert full_bt.status_code == 200, full_bt.text
    run_id = full_bt.json()["data"]["run_id"]

    bb_run = client.post(
        "/api/v1/backtests/block-bootstrap",
        json={"run_id": run_id, "block_size": 10, "n_samples": 300, "seed": 42},
    )
    assert bb_run.status_code == 200, bb_run.text
    bb_run_data = bb_run.json()["data"]
    assert bb_run_data["source"] == "run_id"
    assert bb_run_data["run_id"] == run_id
    assert (
        bb_run_data["max_drawdown_rate"]["p50"]
        <= bb_run_data["max_drawdown_rate"]["p95"]
        <= bb_run_data["max_drawdown_rate"]["p99"]
    )


def _seed_two_manual_accounts(
    client: TestClient,
    d_open: str,
    opened_at: str,
) -> None:
    for acct_id, name, cash in (
        ("manual-alpha", "实盘账户A", "100000"),
        ("manual-beta", "实盘账户B", "80000"),
    ):
        r = client.post(
            "/api/v1/portfolio/accounts",
            json={"account_id": acct_id, "name": name, "opened_at": opened_at},
        )
        assert r.status_code == 201, r.text
        ev = client.post(
            f"/api/v1/portfolio/accounts/{acct_id}/events",
            headers={"Idempotency-Key": f"{acct_id}-open"},
            json={
                "event_type": "opening_cash",
                "trade_date": d_open,
                "settlement_date": d_open,
                "actor": "user",
                "gross_amount": cash,
            },
        )
        assert ev.status_code == 201, ev.text

    trades = (
        ("manual-alpha", 1, "1000", "10.00", "a-b1"),
        ("manual-alpha", 2, "500", "12.00", "a-b2"),
        ("manual-beta", 1, "500", "13.00", "b-b1"),
        ("manual-beta", 3, "600", "14.00", "b-b3"),
    )
    for acct_id, iid, qty, px, idem in trades:
        r = client.post(
            f"/api/v1/portfolio/accounts/{acct_id}/events",
            headers={"Idempotency-Key": idem},
            json={
                "event_type": "buy",
                "trade_date": d_open,
                "settlement_date": d_open,
                "actor": "user",
                "instrument_id": iid,
                "quantity": qty,
                "price": px,
                "fees": "0",
                "tags": ["ICT_FVG"],
                "risk_1r": "1000",
            },
        )
        assert r.status_code == 201, r.text


def _assert_all_manual_writes_rejected(
    client: TestClient,
    d_asof: str,
    opened_at: str,
) -> None:
    sample_csv = "event_type,trade_date,gross_amount\ndeposit,2025-01-02,100\n"
    write_probes: list[tuple[str, str, dict[str, object], dict[str, str]]] = [
        (
            "POST",
            "/api/v1/portfolio/accounts/ALL_MANUAL/events",
            {
                "event_type": "deposit",
                "trade_date": d_asof,
                "settlement_date": d_asof,
                "actor": "user",
                "gross_amount": "100",
            },
            {"Idempotency-Key": "bad-ev"},
        ),
        (
            "POST",
            "/api/v1/portfolio/accounts/ALL_MANUAL/corrections",
            {
                "expected_ledger_hash": "unavailable",
                "corrects_event_id": "fake-id",
                "replacement": {
                    "event_type": "deposit",
                    "trade_date": d_asof,
                    "settlement_date": d_asof,
                    "actor": "user",
                    "gross_amount": "100",
                },
            },
            {"Idempotency-Key": "bad-corr"},
        ),
        (
            "POST",
            "/api/v1/portfolio/accounts/ALL_MANUAL/reversals",
            {
                "expected_ledger_hash": "unavailable",
                "reverses_event_id": "fake-id",
                "trade_date": d_asof,
                "settlement_date": d_asof,
                "actor": "user",
            },
            {"Idempotency-Key": "bad-rev"},
        ),
        (
            "POST",
            "/api/v1/portfolio/accounts/ALL_MANUAL/reversals/preview",
            {"reverses_event_id": "fake-id", "as_of_date": d_asof},
            {},
        ),
        (
            "POST",
            "/api/v1/portfolio/accounts/ALL_MANUAL/import-csv",
            {"csv_text": sample_csv},
            {},
        ),
        (
            "POST",
            "/api/v1/portfolio/accounts/ALL_MANUAL/attachments",
            {
                "filename": "note.md",
                "content_base64": base64.b64encode(b"hello").decode("ascii"),
            },
            {},
        ),
        (
            "POST",
            "/api/v1/portfolio/accounts/ALL_MANUAL/statement-imports/preview",
            {"csv_text": sample_csv},
            {},
        ),
    ]
    for variant in ("ALL_MANUAL", "all_manual", "  ALL_MANUAL  "):
        write_probes.extend(
            [
                (
                    "POST",
                    "/api/v1/portfolio/accounts",
                    {"account_id": variant, "name": "Bad", "opened_at": opened_at},
                    {},
                ),
                (
                    "POST",
                    "/api/v1/portfolio/paper/accounts",
                    {
                        "account_id": variant,
                        "name": "Bad Paper",
                        "opened_at": opened_at,
                        "trade_date": d_asof,
                        "initial_cash": "100000",
                    },
                    {"Idempotency-Key": f"bad-paper-{variant.strip()}"},
                ),
                (
                    "POST",
                    "/api/v1/portfolio/signals/veto",
                    {
                        "signal_id": f"sig-{variant}",
                        "strategy_id": "strat-1",
                        "signal_date": d_asof,
                        "instrument_id": 1,
                        "direction": "buy",
                        "signal_weight": 0.1,
                        "reference_price": 10.0,
                        "veto_reason_code": "WYCKOFF_UTAD",
                        "account_id": variant,
                    },
                    {},
                ),
                (
                    "POST",
                    "/api/v1/portfolio/signal-plans",
                    {
                        "plan_id": f"plan-virtual-{variant.strip()}",
                        "account_id": variant,
                        "signal_date": d_asof,
                        "basis_close_date": d_asof,
                        "earliest_executable_date": d_asof,
                        "instrument_id": 1,
                        "side": "buy",
                        "planned_shares": 100,
                        "plan_price": "10.00",
                    },
                    {},
                ),
                (
                    "POST",
                    "/api/v1/portfolio/order-draft-batches",
                    {
                        "batch_id": f"batch-virtual-{variant.strip()}",
                        "account_id": variant,
                        "signal_date": d_asof,
                        "items": [],
                        "cash_summary": {},
                    },
                    {},
                ),
                (
                    "POST",
                    "/api/v1/portfolio/reviews/blind-replay/sessions",
                    {
                        "account_id": variant,
                        "trade_ref": "t-bad",
                        "instrument_id": 1,
                        "entry_bar_index": 0,
                        "bars": [
                            {
                                "bar_index": 0,
                                "timestamp": f"{d_asof}T09:35:00+08:00",
                                "open": 10.0,
                                "high": 10.5,
                                "low": 9.8,
                                "close": 10.2,
                                "volume": 1000.0,
                            }
                        ],
                    },
                    {},
                ),
            ]
        )
    for method, url, payload, headers in write_probes:
        resp = client.request(method, url, json=payload, headers=headers)
        assert resp.status_code in (400, 422), (
            f"{url} unexpectedly returned {resp.status_code}: {resp.text}"
        )
        body = resp.json()
        assert body["error_code"] == "CONSOLIDATED_ACCOUNT_READ_ONLY", f"{url}: {body}"


@pytest.mark.pit
def test_latest_review_exports_late_recorded_fills(
    monkeypatch: pytest.MonkeyPatch,
    n4cd_env: tuple[TestClient, list[date], LakeCatalogStore, LakePartitionWriter],
) -> None:
    from ditto_analysis.intraday import IntradayTradeMarketData
    from ditto_application.queries.intraday.tca_query import IntradayTcaQueryService

    # No remote tick source. Use the real journal, query, DI and Markdown loader.
    def market(*_args: object, **_kwargs: object) -> IntradayTradeMarketData:
        return IntradayTradeMarketData(
            prev_close=10,
            open_price=10,
            day_high=12,
            day_low=9,
            day_vwap=10,
            vwap_caliber="bar_5m_typical",
            val_price=None,
            vah_price=None,
            bars_5m=(),
        )

    monkeypatch.setattr(IntradayTcaQueryService, "_load_day_market_data", market)
    client, days, *_ = n4cd_env
    day = days[25].isoformat()
    _seed_two_manual_accounts(client, day, f"{day}T09:00:00+08:00")
    query = {
        "account_id": "manual-alpha",
        "start_date": day,
        "end_date": days[26].isoformat(),
    }
    route = "/api/v1/portfolio/reviews"
    latest = client.get(route + "/intraday-tca", params=query)
    assert latest.status_code == 200, latest.text
    assert latest.json()["data"]["total_trades"] == 2
    historic = client.get(
        route + "/intraday-tca",
        params={**query, "as_of_date": days[26].isoformat(), "phase": "POST_CLOSE"},
    )
    assert historic.status_code == 200, historic.text
    assert historic.json()["data"]["total_trades"] == 0
    exported = client.get(route + "/report-markdown", params=query)
    assert exported.status_code == 200, exported.text
    assert (
        "成交笔数: 2"
        in exported.json()["data"]["markdown"].split("## 4.")[1].split("## 5.")[0]
    )


def test_n4c_all_manual_consolidated_view_and_fail_closed_write_guard(
    n4cd_env: tuple[TestClient, list[date], LakeCatalogStore, LakePartitionWriter],
) -> None:
    """ALL_MANUAL consolidates 2 MANUAL accounts and rejects all write routes."""
    client, days, store, _writer = n4cd_env
    d_open = days[25].isoformat()
    d_asof = days[55].isoformat()
    opened_at = f"{d_open}T09:00:00+08:00"
    _seed_two_manual_accounts(client, d_open, opened_at)

    # 1. Catalog: default omits ALL_MANUAL; include_consolidated=true includes it
    cat_default = client.get("/api/v1/portfolio/accounts").json()["data"]["accounts"]
    assert [a["account_id"] for a in cat_default] == ["manual-alpha", "manual-beta"]
    cat_all = client.get(
        "/api/v1/portfolio/accounts", params={"include_consolidated": "true"}
    ).json()["data"]["accounts"]
    assert cat_all[0]["account_id"] == "ALL_MANUAL"

    # 2. Ledger: ALL_MANUAL equals sum of alpha + beta
    led_a = client.get(
        "/api/v1/portfolio/accounts/manual-alpha/ledger",
        params={"as_of_date": d_asof},
    ).json()["data"]
    led_b = client.get(
        "/api/v1/portfolio/accounts/manual-beta/ledger",
        params={"as_of_date": d_asof},
    ).json()["data"]
    led_all = client.get(
        "/api/v1/portfolio/accounts/ALL_MANUAL/ledger",
        params={"as_of_date": d_asof},
    )
    assert led_all.status_code == 200, led_all.text
    all_data = led_all.json()["data"]
    assert all_data["account"]["account_id"] == "ALL_MANUAL"
    assert float(all_data["snapshot"]["total_value"]) == pytest.approx(
        float(led_a["snapshot"]["total_value"])
        + float(led_b["snapshot"]["total_value"]),
        abs=0.01,
    )
    assert all_data["cash_flow"]["reconciles"] is True
    pos_by_id = {p["instrument_id"]: p for p in all_data["snapshot"]["positions"]}
    assert set(pos_by_id) == {1, 2, 3}
    assert float(pos_by_id[1]["quantity"]) == pytest.approx(1500.0)
    assert float(pos_by_id[1]["average_cost"]) == pytest.approx(11.0)

    # 3. Consolidated History via ALL_MANUAL revision
    eq_gen = store.latest_generation_id("eq_bar_daily")
    rev = all_data["ledger_revision"]
    cutoff_date = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()
    hist_res = client.get(
        "/api/v1/portfolio/accounts/ALL_MANUAL/history",
        params={
            "start_date": d_open,
            "end_date": d_asof,
            "as_of_date": cutoff_date,
            "phase": "POST_CLOSE",
            "data_version_ids": [f"lake:eq_bar_daily:g{eq_gen}"],
            "ledger_event_count": rev["event_count"],
            "ledger_hash": rev["ledger_hash"],
        },
    )
    assert hist_res.status_code == 200, hist_res.text
    hist_data = hist_res.json()["data"]
    assert hist_data["account_id"] == "ALL_MANUAL"
    assert len(hist_data["points"]) >= 10

    # 4. Portfolio Risk Overview via account_id=ALL_MANUAL & consolidated_manual=true
    risk_by_id = client.get(
        "/api/v1/portfolio/risk/overview",
        params={"account_id": "ALL_MANUAL", "as_of_date": d_asof},
    )
    risk_by_flag = client.get(
        "/api/v1/portfolio/risk/overview",
        params={"consolidated_manual": "true", "as_of_date": d_asof},
    )
    assert risk_by_id.status_code == 200, risk_by_id.text
    assert risk_by_flag.status_code == 200, risk_by_flag.text
    rk1 = risk_by_id.json()["data"]
    rk2 = risk_by_flag.json()["data"]
    assert rk1 == rk2
    assert rk1["account_id"] == "ALL_MANUAL"
    assert rk1["position_count"] == 3
    assert len(rk1["industry_exposures"]) == 3
    assert rk1["correlation_matrix_120d"] is not None
    assert len(rk1["correlation_matrix_120d"]["instrument_ids"]) == 3
    assert rk1["liquidity_days_to_liquidate"] is not None
    assert rk1["var_95_daily_rate"] is not None

    # 5. FAIL-CLOSED WRITE GUARD: 100% rejection with CONSOLIDATED_ACCOUNT_READ_ONLY
    _assert_all_manual_writes_rejected(client, d_asof, opened_at)

    # Verify zero mutations occurred to underlying accounts
    led_a_after = client.get(
        "/api/v1/portfolio/accounts/manual-alpha/ledger",
        params={"as_of_date": d_asof},
    ).json()["data"]
    assert led_a_after["ledger_revision"] == led_a["ledger_revision"]


def test_n4c_live_backtest_drift_and_markdown_export_end_to_end(
    n4cd_env: tuple[TestClient, list[date], LakeCatalogStore, LakePartitionWriter],
) -> None:
    """Live/Paper vs Backtest drift detects revision without mutating runs & exports."""
    client, days, store, _writer = n4cd_env
    win_start = days[20]
    win_end = days[40]
    opened_at = f"{win_start.isoformat()}T09:00:00+08:00"

    # 1. Create StrategySpec & Activate with dedicated Paper account
    create_s = client.post(
        "/api/v1/strategies",
        json={
            "strategy_id": "strat-n4c-drift",
            "name": "N4C Drift Strategy",
            "universe": {"asset_class": "stock"},
            "alpha": {"composite_expression": "ts_pct_change(eq.close, 5)"},
            "allocation": {"rebalance_freq": "weekly", "enter_rank": 2},
        },
    )
    assert create_s.status_code in (200, 201), create_s.text

    # Create Paper account with opening cash via /api/v1/portfolio/paper/accounts
    p_res = client.post(
        "/api/v1/portfolio/paper/accounts",
        headers={"Idempotency-Key": "p-drift-open"},
        json={
            "account_id": "paper-n4c-drift",
            "name": "N4C Drift Paper",
            "opened_at": opened_at,
            "trade_date": win_start.isoformat(),
            "initial_cash": "500000",
        },
    )
    assert p_res.status_code == 201, p_res.text

    # Seed one Paper fill with injected higher buy price vs market close
    from decimal import Decimal

    from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
    from ditto_kernel.identity import InstrumentId
    from ditto_portfolio.account_ledger import (
        AccountEventDraft,
        AccountEventSource,
        AccountEventType,
        create_account_event,
    )

    workstation_db = store.state_root / "workstation" / "workstation.sqlite"
    with SqliteAccountEventJournal(str(workstation_db)) as journal:
        paper_acct = journal.get_account("paper-n4c-drift")
        assert paper_acct is not None
        now = datetime(2025, 1, 20, 9, 0, tzinfo=UTC)
        # Record a Paper buy with deliberately high fill price on day win_start + 1
        trade_d = days[21].isoformat()
        journal.append(
            create_account_event(
                account=paper_acct,
                draft=AccountEventDraft(
                    event_type=AccountEventType.BUY,
                    event_id="p-drift-buy-1",
                    trade_date=trade_d,
                    settlement_date=trade_d,
                    recorded_at=now,
                    idempotency_key="p-drift-buy-1",
                    actor="paper-engine",
                    source=AccountEventSource.PAPER_ENGINE,
                    instrument_id=InstrumentId(1),
                    quantity=Decimal("10000"),
                    price=Decimal("25.00"),
                    fees=Decimal("25.00"),
                ),
            )
        )

    # Inject an upstream historical_drift_log overlapping [win_start, win_end]
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="eq_bar_daily",
            partition_key="2024",
            wave="wave1",
            latest_business_date=days[-1],
            row_count=100,
            checksum_sha256="abc123",
            drift_counts=(0, 0, 5),
            drift_date_range=(days[25], days[26]),
            drift_sample_keys=("600201.SH|2024-11-19",),
        )
    )

    # Snapshot trial counter before calling drift endpoint (prove strict isolation!)
    trial_store = SQLiteStrategyTrialCounterStore(
        store.state_root / "workstation" / "workstation.sqlite"
    )
    trial_before = trial_store.get_strategy_trial_counter("strat-n4c-drift")
    runs_before = client.get("/api/v1/backtests/runs").json()["data"]

    drift_res = client.get(
        "/api/v1/portfolio/reviews/live-backtest-drift",
        params={
            "paper_account_id": "paper-n4c-drift",
            "strategy_id": "strat-n4c-drift",
            "start_date": win_start.isoformat(),
            "end_date": win_end.isoformat(),
        },
    )
    assert drift_res.status_code == 200, drift_res.text
    drift = drift_res.json()["data"]
    assert drift["paper_account_id"] == "paper-n4c-drift"
    assert drift["strategy_id"] == "strat-n4c-drift"
    assert drift["backtest_source"] == "isolated_track2"
    assert drift["spec_hash"]
    rep = drift["report"]
    assert rep["aligned_days"] >= 10
    assert abs(rep["identity_error"]) < 1e-9
    assert len(rep["revision_events"]) >= 1
    assert any(pt["has_data_revision"] for pt in rep["daily_points"])

    # Verify strict isolation: ZERO trial counter or persisted run mutations
    assert trial_store.get_strategy_trial_counter("strat-n4c-drift") == trial_before
    runs_after = client.get("/api/v1/backtests/runs").json()["data"]
    assert len(runs_after) == len(runs_before)

    # 2. Export Structured Markdown Periodic Review Report (Paper account + drift)
    md_res = client.get(
        "/api/v1/portfolio/reviews/report-markdown",
        params={
            "account_id": "paper-n4c-drift",
            "strategy_id": "strat-n4c-drift",
            "start_date": win_start.isoformat(),
            "end_date": win_end.isoformat(),
        },
    )
    assert md_res.status_code == 200, md_res.text
    md_data = md_res.json()["data"]
    assert md_data["filename"].endswith(".md")
    md_text = md_data["markdown"]
    for heading in (
        "## 0. 周期元数据",
        "## 1. 资金恒等式",
        "## 2. 执行 Alpha 8 步归因瀑布",
        "## 3. Brinson 行业/选股归因与 CNE6-Lite 六大风格归因",
        "## 4. 日内执行 TCA 时段统计",
        "## 5. 纪律与结构标签期望",
        "## 6. 实盘/Paper vs 回测漂移摘要",
        "## 7. 未解复查清单与下周期行动项",
        "- [ ]",
    ):
        assert heading in md_text, f"Missing Markdown section: {heading}"


def _sample_ths_gbk_b64(days: list[date]) -> str:
    d0 = days[10].strftime("%Y%m%d")
    d1 = days[11].strftime("%Y%m%d")
    d2 = days[12].strftime("%Y%m%d")
    d3 = days[13].strftime("%Y%m%d")
    tsv_lines = [
        "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t"
        "成交均价\t成交金额\t佣金\t印花税\t过户费\t合同编号\t备注",
        f'="{d0}"\t="09:00:00"\t""\t""\t银证转入\t0\t0\t100000.00\t0\t0\t0\t=""\t入金',
        f'="{d1}"\t="09:35:00"\t="600201"\tN4CDStock1\t证券买入\t200\t10.00\t2000.00\t5.00\t0\t0.02\t="HT8801"\t分笔1',
        f'="{d1}"\t="09:36:10"\t="600201"\tN4CDStock1\t证券买入\t300\t11.00\t3300.00\t5.00\t0\t0.03\t="HT8801"\t分笔2',
        f'="{d2}"\t""\t="600201"\tN4CDStock1\t股息入账\t0\t0\t150.00\t0\t0\t0\t=""\t现金分红',
        f'="{d2}"\t""\t="600201"\tN4CDStock1\t红股入账\t100\t0\t0\t0\t0\t0\t=""\t10送2',
        f'="{d3}"\t""\t="600201"\tN4CDStock1\t股息红利税补缴\t0\t0\t15.00\t0\t0\t0\t=""\t红利税',
        f'="{d3}"\t="14:40:00"\t""\t""\t银证转出\t0\t0\t2000.00\t0\t0\t0\t=""\t出金',
    ]
    return base64.b64encode("\n".join(tsv_lines).encode("gbk")).decode("ascii")


def test_n4d_tonghuashun_gbk_preview_import_and_idempotent_reimport(
    n4cd_env: tuple[TestClient, list[date], LakeCatalogStore, LakePartitionWriter],
) -> None:
    """Tonghuashun GBK TSV preview, split-order merge, corp actions & idempotency."""
    client, days, _store, _writer = n4cd_env
    opened_at = f"{days[10].isoformat()}T08:30:00+08:00"
    r_acct = client.post(
        "/api/v1/portfolio/accounts",
        json={
            "account_id": "manual-ths",
            "name": "同花顺实盘",
            "opened_at": opened_at,
        },
    )
    assert r_acct.status_code == 201, r_acct.text
    gbk_b64 = _sample_ths_gbk_b64(days)

    # 1. Dry-run preview BEFORE commit
    prev1 = client.post(
        "/api/v1/portfolio/accounts/manual-ths/statement-imports/preview",
        json={
            "content_base64": gbk_b64,
            "parser_format": "auto",
            "merge_same_order": True,
        },
    )
    assert prev1.status_code == 200, prev1.text
    p1 = prev1.json()["data"]
    assert p1["parser_format_used"] == "tonghuashun"
    assert p1["detected_encoding"] in ("gb18030", "gbk")
    assert p1["delimiter"] == "\t"
    assert (p1["total_rows"], p1["merged_order_groups"], p1["new_count"]) == (7, 1, 6)
    assert (p1["duplicate_count"], p1["failed_count"], p1["can_commit"]) == (0, 0, True)

    # Confirm preview mutated ZERO events in the ledger
    led_pre = client.get(
        "/api/v1/portfolio/accounts/manual-ths/ledger",
        params={"as_of_date": days[13].isoformat()},
    ).json()["data"]
    assert led_pre["ledger_revision"]["event_count"] == 0

    # 2. Commit import
    imp1 = client.post(
        "/api/v1/portfolio/accounts/manual-ths/import-csv",
        json={
            "content_base64": gbk_b64,
            "parser_format": "auto",
            "merge_same_order": True,
            "batch_id": "ths-run-1",
        },
    )
    assert imp1.status_code == 201, imp1.text
    i1 = imp1.json()["data"]
    assert i1["parser_format_used"] == "tonghuashun"
    assert (i1["merged_order_groups"], i1["imported_count"]) == (1, 6)
    assert (i1["replayed_count"], i1["failed_count"]) == (0, 0)

    # Check resulting position: 500 bought (200+300) + 100 bonus = 600 shares
    led_post = client.get(
        "/api/v1/portfolio/accounts/manual-ths/ledger",
        params={"as_of_date": days[13].isoformat()},
    ).json()["data"]
    assert led_post["ledger_revision"]["event_count"] == 6
    assert led_post["cash_flow"]["reconciles"] is True
    pos = led_post["snapshot"]["positions"][0]
    assert pos["instrument_id"] == 1
    assert float(pos["quantity"]) == pytest.approx(600.0)

    # 3. Preview again -> 0 new, 6 duplicates
    p2 = client.post(
        "/api/v1/portfolio/accounts/manual-ths/statement-imports/preview",
        json={"content_base64": gbk_b64, "parser_format": "tonghuashun"},
    ).json()["data"]
    assert (p2["new_count"], p2["duplicate_count"]) == (0, 6)

    # 4. Re-import with DIFFERENT batch_id -> 0 new, 6 replayed, ZERO duplicates
    imp2 = client.post(
        "/api/v1/portfolio/accounts/manual-ths/import-csv",
        json={
            "content_base64": gbk_b64,
            "parser_format": "auto",
            "merge_same_order": True,
            "batch_id": "ths-run-2-completely-different-batch",
        },
    )
    assert imp2.status_code == 201, imp2.text
    i2 = imp2.json()["data"]
    assert (i2["imported_count"], i2["replayed_count"], i2["failed_count"]) == (0, 6, 0)

    led_final = client.get(
        "/api/v1/portfolio/accounts/manual-ths/ledger",
        params={"as_of_date": days[13].isoformat()},
    ).json()["data"]
    assert led_final["ledger_revision"] == led_post["ledger_revision"]
