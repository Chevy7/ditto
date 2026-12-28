"""Isolated ASGI + Dishka + Lake v2 integration tests for StrategyV3 Track 2 & Paper."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncGenerator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any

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
from ditto_execution.paper.session import (
    PaperAutoFollowBinding,
    PaperBindingExpectation,
)
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    Environment,
    ObservabilitySettings,
    Settings,
    SystemSettings,
)
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.store import SQLiteStrategySpecStore
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _build_trading_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _build_track2_equity_rows(
    days: list[date],
    *,
    mutate_after_idx: int | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    drifts = {1: -0.004, 2: 0.001, 3: 0.002, 4: 0.004, 5: 0.006, 6: 0.008}
    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []
    halt_idx = 11
    one_word_idx = 11

    for i in range(1, 7):
        px = 10.0 + i * 2.0
        for idx, d in enumerate(days):
            pre_close = round(px, 2)
            up_limit = round(pre_close * 1.10, 2)
            down_limit = round(pre_close * 0.90, 2)
            is_susp = i == 6 and idx == halt_idx
            is_ow = i == 5 and idx == one_word_idx

            if is_susp:
                close = open_p = high = low = pre_close
                vol = 0.0
            elif is_ow:
                close = open_p = high = low = up_limit
                vol = 500_000.0
            else:
                close = round(max(2.0, pre_close * (1.0 + drifts[i])), 2)
                open_p = round(max(2.0, pre_close * (1.0 + drifts[i] * 0.5)), 2)
                high = min(up_limit, round(max(open_p, close) * 1.01, 2))
                low = max(down_limit, round(min(open_p, close) * 0.99, 2))
                vol = 2_000_000.0

            if i == 6 and mutate_after_idx is not None and idx == mutate_after_idx + 1:
                # Move just the leading stock below the other candidates on D.
                close = round(pre_close * 0.91, 2)
                low = min(low, close)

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
                    "is_suspended": is_susp,
                }
            )
            basic_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "pe": 10.0 + i * 3.0,
                    "pe_ttm": 10.0 + i * 3.0,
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
                "l1_code": "SW_TECH" if i <= 3 else "SW_FIN",
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": date(9999, 12, 31),
                "available_date": date(2020, 1, 1),
            }
        )
    return eq_rows, basic_rows, ind_rows


def _seed_track2_lake(
    state_root: Path,
    *,
    start: date = date(2025, 3, 3),
    num_days: int = 35,
    mutate_after_idx: int | None = None,
) -> list[date]:
    """Seed deterministic Lake v2 data with halt, one-word limit, and dividend."""
    lake_dir = state_root / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)

    days = _build_trading_days(start, num_days)
    open_set = set(days)
    cal_rows: list[tuple[date, bool]] = []
    cur_cal = days[0]
    while cur_cal <= days[-1]:
        cal_rows.append((cur_cal, cur_cal in open_set))
        cur_cal += timedelta(days=1)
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
        for i in range(1, 7)
    ]
    ref_store.upsert_instruments(masters)

    eq_rows, basic_rows, ind_rows = _build_track2_equity_rows(
        days, mutate_after_idx=mutate_after_idx
    )
    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "eq_valuation_daily", pl.DataFrame(basic_rows), partition_key="2025"
    )
    writer.write_partition(
        "ref_industry_intervals", pl.DataFrame(ind_rows), partition_key="all"
    )
    # Cash dividend on Stock 4 (top-3 eligible, held through days[17])
    div_df = pl.DataFrame(
        [
            {
                "instrument_id": 4,
                "ann_date": days[8],
                "available_date": days[9],
                "event_key": "div-4-2025",
                "is_cancelled": False,
                "superseded_date": date(9999, 12, 31),
                "imp_ann_date": days[8],
                "record_date": days[15],
                "ex_date": days[16],
                "pay_date": days[18],
                "cash_div_per_share_pretax": 0.5,
                "stock_div_per_share": 0.0,
                "bonus_share_ratio": 0.0,
                "transfer_share_ratio": 0.0,
                "stage": "实施",
            }
        ]
    )
    writer.write_partition("corp_dividend_events", div_df, partition_key="all")
    return days


def _make_asgi_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mutate_after_idx: int | None = None,
) -> tuple[TestClient, list[date], Path]:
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
    monkeypatch.setenv(
        "DITTO_WORKSTATION_SQLITE_PATH",
        str(state / "workstation" / "workstation.sqlite"),
    )
    monkeypatch.setenv("TUSHARE_HTTP_BASE_URL", "http://127.0.0.1:9/disabled")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")

    days = _seed_track2_lake(state, mutate_after_idx=mutate_after_idx)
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
    return TestClient(app), days, state


@pytest.fixture
def track2_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, list[date], Path]]:
    client, days, state = _make_asgi_client(tmp_path, monkeypatch)
    with client:
        yield client, days, state


def _strategy_payload(
    strategy_id: str,
    *,
    name: str,
    max_single_weight: float = 0.25,
    breadth_min_ratio: float | None = None,
    april_small_cap_empty: bool = False,
    min_market_cap: float | None = None,
    filter_rules: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "strategy_id": strategy_id,
        "name": name,
        "universe": {
            "asset_class": "stock",
            "min_listing_days": 60,
            "exclude_suspended": True,
            "exclude_one_word_limit": True,
            "min_market_cap": min_market_cap,
        },
        "alpha": {
            "factors": [
                {
                    "name": "mom5",
                    "expression": "ts_pct_change(eq.close, 5)",
                    "weight": 1.0,
                }
            ],
            "top_k": 3,
            "filter_rules": filter_rules or [],
        },
        "regime": {
            "macro_regime_filter": "none",
            "breadth_min_ratio": breadth_min_ratio,
            "april_small_cap_empty": april_small_cap_empty,
        },
        "allocation": {
            "allocation_method": "equal_weight",
            "rebalance_freq": "weekly",
            "cash_target": 0.0,
            "max_single_weight": max_single_weight,
            "min_weight": 0.0,
            "enter_rank": 3,
            "exit_rank": 4,
        },
        "execution": {
            "price_mode": "next_open",
            "commission_rate": 0.0003,
            "stamp_duty_rate": 0.0005,
            "transfer_fee_rate": 0.00001,
            "base_slippage_bps": 2.0,
            "impact_model": "square_root",
            "impact_y": 0.25,
            "max_adv_participation": 0.05,
        },
    }


def _assert_track2_persistence_readback(
    client: TestClient,
    *,
    d25: dict[str, object],
    d05: dict[str, object],
    exec_day: str,
) -> None:
    r_runs = client.get("/api/v1/backtests/runs")
    assert r_runs.status_code == 200, r_runs.text
    runs_by_id = {row["run_id"]: row for row in r_runs.json()["data"]}
    run_id_25 = str(d25["run_id"])
    run_id_05 = str(d05["run_id"])
    assert run_id_25 in runs_by_id
    assert run_id_05 in runs_by_id
    assert runs_by_id[run_id_25]["engine_track"] == "track2"
    assert runs_by_id[run_id_25]["spec_hash"] == d25["spec_hash"]
    assert runs_by_id[run_id_05]["engine_track"] == "track2"
    assert runs_by_id[run_id_05]["spec_hash"] == d05["spec_hash"]

    r_rep = client.get(f"/api/v1/backtests/runs/{run_id_25}/report")
    assert r_rep.status_code == 200, r_rep.text
    rep = r_rep.json()["data"]
    assert rep["dividend_statement"] is not None
    assert len(rep["dividend_statement"]["events"]) >= 1
    assert rep["fee_statement"] is not None
    fills_25 = rep["fee_statement"]["fills"]
    assert len(fills_25) > 0

    r_rep_05 = client.get(f"/api/v1/backtests/runs/{run_id_05}/report")
    assert r_rep_05.status_code == 200, r_rep_05.text
    fills_05 = r_rep_05.json()["data"]["fee_statement"]["fills"]
    assert len(fills_05) > 0
    assert max(f["quantity"] for f in fills_05) < max(f["quantity"] for f in fills_25)
    assert all(f["commission"] >= 5.0 for f in fills_05)

    r_nav = client.get(f"/api/v1/backtests/runs/{run_id_25}/nav")
    assert r_nav.status_code == 200, r_nav.text
    screen_25 = d25["screen"]
    assert isinstance(screen_25, dict)
    assert len(r_nav.json()["data"]) == len(screen_25["nav_series"])

    r_trades_25 = client.get(
        f"/api/v1/backtests/runs/{run_id_25}/trades", params={"trade_date": exec_day}
    )
    r_trades_05 = client.get(
        f"/api/v1/backtests/runs/{run_id_05}/trades", params={"trade_date": exec_day}
    )
    assert r_trades_25.status_code == 200
    assert r_trades_05.status_code == 200
    trades_25 = r_trades_25.json()["data"]
    trades_05 = r_trades_05.json()["data"]
    assert len(trades_25) > 0
    assert len(trades_05) > 0
    assert max(t["quantity"] for t in trades_05) < max(t["quantity"] for t in trades_25)
    assert all(t["commission"] >= 5.0 for t in trades_05)


def test_strategy_v3_track2_5pct_vs_25pct_triggers_and_persistence_readback(
    track2_client: tuple[TestClient, list[date], Path],
) -> None:
    """StrategyV3 full-backtest runs Track 2, enforces 5%/25%, persists to /runs."""
    client, days, _ = track2_client
    start_s = days[10].isoformat()
    end_s = days[-1].isoformat()

    for sid, cap in (("strat-cap-25", 0.25), ("strat-cap-05", 0.05)):
        r = client.post(
            "/api/v1/strategies",
            json=_strategy_payload(
                sid, name=f"Cap {int(cap * 100)}%", max_single_weight=cap
            ),
        )
        assert r.status_code == 201, r.text

    r_25 = client.post(
        "/api/v1/strategies/strat-cap-25/full-backtest",
        json={
            "start_date": start_s,
            "end_date": end_s,
            "initial_cash": 200_000.0,
            "include_walk_forward": True,
            "include_capacity_curve": True,
            "capital_tiers": [200_000.0, 2_000_000.0],
        },
    )
    assert r_25.status_code == 200, r_25.text
    d25 = r_25.json()["data"]

    r_05 = client.post(
        "/api/v1/strategies/strat-cap-05/full-backtest",
        json={
            "start_date": start_s,
            "end_date": end_s,
            "initial_cash": 200_000.0,
            "include_walk_forward": True,
            "include_capacity_curve": False,
        },
    )
    assert r_05.status_code == 200, r_05.text
    d05 = r_05.json()["data"]

    assert d25["engine_track"] == "track2"
    assert d05["engine_track"] == "track2"
    assert d25["run_id"]
    assert d05["run_id"]
    assert d25["verified_spec_hash"] == d25["spec_hash"]
    assert d25["rule_triggers"]["single_weight_cap_clips"] > 0
    assert d05["rule_triggers"]["single_weight_cap_clips"] > 0
    assert d25["rule_triggers"]["suspension_deferrals"] >= 1
    assert d25["rule_triggers"]["one_word_limit_blocks"] >= 1
    assert d25["walk_forward"] is not None
    assert d25["walk_forward"]["verification_status"] == "insufficient_window"
    assert d25["walk_forward"]["required_min_days"] == 304
    assert d25["walk_forward"]["folds"] == []
    assert d05["final_nav"] != pytest.approx(d25["final_nav"], rel=1e-4)

    _assert_track2_persistence_readback(
        client, d25=d25, d05=d05, exec_day=days[11].isoformat()
    )

    r_25_again = client.post(
        "/api/v1/strategies/strat-cap-25/full-backtest",
        json={
            "start_date": start_s,
            "end_date": end_s,
            "initial_cash": 200_000.0,
            "include_walk_forward": False,
            "include_capacity_curve": False,
        },
    )
    assert r_25_again.status_code == 200, r_25_again.text
    d25_again = r_25_again.json()["data"]
    assert d25_again["screen"]["trial_count"] == d25["screen"]["trial_count"]
    assert d25_again["screen"]["trial_incremented"] is False


def test_strategy_v3_track2_breadth_100pct_april_and_filter_rules(
    track2_client: tuple[TestClient, list[date], Path],
) -> None:
    """100% breadth gate holds cash; April rule empties; filter rules apply."""
    client, days, _ = track2_client
    start_s = days[10].isoformat()
    end_s = days[-1].isoformat()

    # 100% breadth gate (Stock 1 declines -> breadth < 100% on every day)
    r_c = client.post(
        "/api/v1/strategies",
        json=_strategy_payload(
            "strat-breadth-100",
            name="Breadth 100%",
            breadth_min_ratio=1.0,
        ),
    )
    assert r_c.status_code == 201, r_c.text
    r_b = client.post(
        "/api/v1/strategies/strat-breadth-100/full-backtest",
        json={
            "start_date": start_s,
            "end_date": end_s,
            "initial_cash": 200_000.0,
            "include_walk_forward": False,
            "include_capacity_curve": False,
        },
    )
    assert r_b.status_code == 200, r_b.text
    db = r_b.json()["data"]
    assert db["rule_triggers"]["breadth_de_risk_days"] > 0
    assert db["total_trades"] == 0
    assert db["final_nav"] == pytest.approx(200_000.0)

    # April small-cap empty rule (days span March -> April 2025)
    r_ap_spec = client.post(
        "/api/v1/strategies",
        json=_strategy_payload(
            "strat-april",
            name="April Empty",
            april_small_cap_empty=True,
        ),
    )
    assert r_ap_spec.status_code == 201, r_ap_spec.text
    r_ap = client.post(
        "/api/v1/strategies/strat-april/full-backtest",
        json={
            "start_date": start_s,
            "end_date": end_s,
            "initial_cash": 200_000.0,
            "include_walk_forward": False,
            "include_capacity_curve": False,
        },
    )
    assert r_ap.status_code == 200, r_ap.text
    assert r_ap.json()["data"]["rule_triggers"]["april_empty_days"] > 0

    # Market-cap + filter_rules enforced in both Track 1 fast-screen and Track 2
    r_flt_spec = client.post(
        "/api/v1/strategies",
        json=_strategy_payload(
            "strat-filtered",
            name="Filtered PE",
            min_market_cap=10_000_000_000.0,
            filter_rules=[{"column": "eq.pe_ttm", "operator": "lt", "threshold": 22.0}],
        ),
    )
    assert r_flt_spec.status_code == 201, r_flt_spec.text
    r_base_spec = client.post(
        "/api/v1/strategies",
        json=_strategy_payload("strat-unfiltered", name="Unfiltered"),
    )
    assert r_base_spec.status_code == 201, r_base_spec.text

    r_fs_flt = client.post(
        "/api/v1/strategies/strat-filtered/fast-screen",
        json={"start_date": start_s, "end_date": end_s, "initial_cash": 200_000.0},
    )
    r_fs_base = client.post(
        "/api/v1/strategies/strat-unfiltered/fast-screen",
        json={"start_date": start_s, "end_date": end_s, "initial_cash": 200_000.0},
    )
    assert r_fs_flt.status_code == 200, r_fs_flt.text
    assert r_fs_base.status_code == 200, r_fs_base.text
    assert r_fs_flt.json()["data"]["total_return_rate"] != pytest.approx(
        r_fs_base.json()["data"]["total_return_rate"], rel=1e-4
    )

    r_t2_flt = client.post(
        "/api/v1/strategies/strat-filtered/full-backtest",
        json={
            "start_date": start_s,
            "end_date": end_s,
            "initial_cash": 200_000.0,
            "include_walk_forward": False,
            "include_capacity_curve": False,
        },
    )
    r_t2_base = client.post(
        "/api/v1/strategies/strat-unfiltered/full-backtest",
        json={
            "start_date": start_s,
            "end_date": end_s,
            "initial_cash": 200_000.0,
            "include_walk_forward": False,
            "include_capacity_curve": False,
        },
    )
    assert r_t2_flt.status_code == 200, r_t2_flt.text
    assert r_t2_base.status_code == 200, r_t2_base.text
    assert r_t2_flt.json()["data"]["final_nav"] != pytest.approx(
        r_t2_base.json()["data"]["final_nav"], rel=1e-4
    )


@pytest.mark.pit
def test_strategy_v3_track2_future_sentinel_zero_lookahead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PIT future sentinel: mutating bars strictly after as_of_date changes nothing."""
    cut_idx = 22
    spec_body = _strategy_payload("strat-pit", name="PIT Sentinel")

    c_base, days, _ = _make_asgi_client(tmp_path / "base", monkeypatch)
    start_s = days[10].isoformat()
    end_s = days[cut_idx].isoformat()
    with c_base:
        assert c_base.post("/api/v1/strategies", json=spec_body).status_code == 201
        r1 = c_base.post(
            "/api/v1/strategies/strat-pit/full-backtest",
            json={
                "start_date": start_s,
                "end_date": end_s,
                "as_of_date": end_s,
                "initial_cash": 200_000.0,
                "include_walk_forward": False,
                "include_capacity_curve": False,
            },
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()["data"]

    c_mut, _, _ = _make_asgi_client(
        tmp_path / "mut", monkeypatch, mutate_after_idx=cut_idx
    )
    with c_mut:
        assert c_mut.post("/api/v1/strategies", json=spec_body).status_code == 201
        r2 = c_mut.post(
            "/api/v1/strategies/strat-pit/full-backtest",
            json={
                "start_date": start_s,
                "end_date": end_s,
                "as_of_date": end_s,
                "initial_cash": 200_000.0,
                "include_walk_forward": False,
                "include_capacity_curve": False,
            },
        )
        assert r2.status_code == 200, r2.text
        d2 = r2.json()["data"]

    assert d1["final_nav"] == pytest.approx(d2["final_nav"], rel=1e-12)
    assert d1["total_trades"] == d2["total_trades"]
    assert d1["rule_triggers"] == d2["rule_triggers"]
    assert d1["screen"]["nav_series"] == d2["screen"]["nav_series"]


@pytest.mark.pit
@pytest.mark.parametrize("mode", ["fast-screen", "full-backtest"])
def test_studio_phase_caps_the_calculation_and_keeps_the_prior_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Only a post-close run ending on or after D may see the changed close."""
    observed = {}
    generations = set()
    for scope, sentinel in (("base", None), ("mutated", 21), ("tomorrow", 22)):
        client, days, _ = _make_asgi_client(
            tmp_path / scope, monkeypatch, mutate_after_idx=sentinel
        )
        rows, _, _ = _build_track2_equity_rows(days, mutate_after_idx=sentinel)
        prices = pl.DataFrame(rows).filter(
            pl.col("trade_date").is_in([days[17], days[22]])
        )
        ranking = (
            prices.group_by("instrument_id")
            .agg((pl.col("close").last() / pl.col("close").first()).alias("growth"))
            .sort("growth", descending=True)
        )
        assert ranking["instrument_id"][0] == (5 if scope == "mutated" else 6)
        with client:
            spec = client.post(
                "/api/v1/strategies",
                json=_strategy_payload("strat-phase", name="Phase sentinel"),
            ).json()["data"]
            for phase, idx in (("PRE_OPEN", 23), ("POST_CLOSE", 23), ("PRE_OPEN", 20)):
                args = {
                    "start_date": days[10].isoformat(),
                    "end_date": days[idx].isoformat(),
                    "as_of_date": days[22].isoformat(),
                    "phase": phase,
                    "initial_cash": 200_000.0,
                }
                if mode == "full-backtest":
                    args.update(
                        include_walk_forward=False, include_capacity_curve=False
                    )
                response = client.post(
                    f"/api/v1/strategies/strat-phase/{mode}", json=args
                )
                assert response.status_code == 200, response.text
                data = response.json()["data"]
                screen = data.get("screen", data)
                nav = screen["nav_series"]
                cutoff = days[min(idx, 21 if phase == "PRE_OPEN" else 22)].isoformat()
                assert nav[-1][0] == cutoff
                identity = screen["inputs"]
                assert identity["phase"] == phase
                assert identity["effective_end_date"] == cutoff
                assert identity["spec_hash"] == spec["spec_hash"]
                assert identity["strategy_version"] == spec["version"]
                assert identity["data_generation"] is not None
                generations.add(identity["data_generation"])
                observed[(scope, phase, idx)] = nav
    assert len(generations) == 1
    assert observed["base", "PRE_OPEN", 23] == observed["mutated", "PRE_OPEN", 23]
    assert observed["base", "POST_CLOSE", 23] != observed["mutated", "POST_CLOSE", 23]
    assert observed["base", "POST_CLOSE", 23] == observed["tomorrow", "POST_CLOSE", 23]


def _assert_zero_raw_id_paper_ergonomics(
    client: TestClient,
    days: list[date],
) -> None:
    r_accts = client.get("/api/v1/portfolio/paper/accounts")
    assert r_accts.status_code == 200, r_accts.text
    acct_rows = {a["account_id"]: a for a in r_accts.json()["data"]["accounts"]}
    assert "paper:strat-alpha" in acct_rows
    acct_entry = acct_rows["paper:strat-alpha"]
    assert acct_entry["bound_strategy_id"] == "strat-beta"
    assert acct_entry["bound_strategy_name"] == "Beta Challenger"
    assert acct_entry["auto_follow"] is True
    assert acct_entry["ledger_event_count"] >= 1
    assert acct_entry["ledger_hash"]

    sess_day = days[12].isoformat()
    r_sess = client.post(
        "/api/v1/portfolio/paper/sessions",
        json={"account_id": "paper:strat-alpha", "trade_date": sess_day},
    )
    assert r_sess.status_code == 201, r_sess.text
    sess_data = r_sess.json()["data"]["session"]
    assert sess_data["account_id"] == "paper:strat-alpha"
    assert sess_data["strategy_id"] == "strat-beta"
    assert sess_data["status"] == "running"

    acct_after = {
        a["account_id"]: a
        for a in client.get("/api/v1/portfolio/paper/accounts").json()["data"][
            "accounts"
        ]
    }["paper:strat-alpha"]
    assert acct_after["latest_session_id"] == sess_data["session_id"]
    assert acct_after["latest_session_trade_date"] == sess_day

    r_hist = client.get(
        "/api/v1/portfolio/paper/accounts/paper:strat-alpha/history",
        params={
            "start_date": days[-4].isoformat(),
            "end_date": days[-1].isoformat(),
        },
    )
    assert r_hist.status_code == 200, r_hist.text
    hist = r_hist.json()["data"]
    assert hist["account_id"] == "paper:strat-alpha"
    assert hist["ledger_revision"]["event_count"] >= 1
    assert len(hist["points"]) > 0
    assert float(hist["points"][-1]["total_value"]) == pytest.approx(250_000.0)


def test_clone_cannot_overwrite_an_existing_or_source_strategy(
    track2_client: tuple[TestClient, list[date], Path],
) -> None:
    client, _, state = track2_client
    base = "/api/v1/strategies"
    for key in ("source", "target"):
        created = client.post(base, json=_strategy_payload(key, name=key))
        assert created.status_code == 201, created.text
    active = client.post(
        f"{base}/target/activate",
        json={"paper_binding_mode": "none", "auto_follow_paper": False},
    )
    assert active.status_code == 200, active.text
    path = f"{base}/source/clone"
    db = state / "workstation" / "workstation.sqlite"
    with closing(sqlite3.connect(db, timeout=3)) as conn:
        query = "SELECT * FROM strategy_spec ORDER BY strategy_id, version"
        original = conn.execute(query).fetchall()
        assert len(original) == 2
        for target in (" target ", " source ", "target", "source", "\ttarget\u3000"):
            response = client.post(path, json={"new_strategy_id": target})
            assert response.status_code == 409, response.text
            assert conn.execute(query).fetchall() == original
        for body in (
            {"new_strategy_id": "  "},
            {"new_name": "  "},
            {"new_strategy_id": "\u001c", "new_name": "\u3000\t"},
        ):
            response = client.post(path, json=body)
            assert response.status_code == 422, response.text
            error = response.json()
            assert error["error_code"] == "VALIDATION_ERROR"
            assert {item["pointer"] for item in error["errors"]} == {
                f"#/{field}" for field in body
            }
            assert len(error["errors"]) == len(body)
            for issue in error["errors"]:
                assert issue["code"] == "INVALID_VALUE"
                assert issue["detail"].strip()
            assert conn.execute(query).fetchall() == original
        assert client.get(f"{base}/target").json()["data"]["state"] == "active"
        other = client.post(path, json={"new_strategy_id": " fresh "})
        assert other.status_code == 201, other.text
        spec = other.json()["data"]
        assert (spec["strategy_id"], spec["version"], spec["parent_version"]) == (
            "fresh",
            1,
            None,
        )
        assert client.get(f"{base}/fresh").json()["data"] == spec
        next_version = client.post(path, json={}).json()["data"]
        assert (
            next_version["strategy_id"],
            next_version["version"],
            next_version["parent_version"],
        ) == ("source", 2, 1)
        assert (
            conn.execute(
                "SELECT * FROM strategy_spec "
                "WHERE strategy_id IN ('source','target') AND version=1 "
                "ORDER BY strategy_id"
            ).fetchall()
            == original
        )


def test_draft_save_does_not_follow_a_payload_to_another_strategy(
    track2_client: tuple[TestClient, list[date], Path],
) -> None:
    client, _, state = track2_client
    base = "/api/v1/strategies"
    first, other = (
        client.post(base, json=_strategy_payload(key, name="同名同配置")).json()["data"]
        for key in ("draft-a", "draft-b")
    )
    assert first["spec_hash"] == other["spec_hash"]
    assert first["version"] == other["version"]
    db = state / "workstation" / "workstation.sqlite"
    with closing(sqlite3.connect(db, timeout=3)) as conn:
        with conn:
            conn.execute(
                "UPDATE strategy_spec SET payload_json=("
                "SELECT payload_json FROM strategy_spec WHERE strategy_id='draft-b'"
                ") WHERE strategy_id='draft-a'"
            )
        query = "SELECT * FROM strategy_spec ORDER BY strategy_id, version"
        original = conn.execute(query).fetchall()
        assert len(original) == 2
        identity = {
            "strategy_version": first["version"],
            "expected_spec_hash": first["spec_hash"],
        }
        for condition in (identity, {}):
            denied = client.put(
                f"{base}/draft-a", json={**condition, "name": "不能误写到另一份"}
            )
            assert denied.status_code == 409, denied.text
            assert conn.execute(query).fetchall() == original
        assert client.get(f"{base}/draft-a").status_code == 409
        assert client.get(f"{base}/draft-b").json()["data"] == other


@pytest.mark.parametrize("change", ["clone", "edit"])
@pytest.mark.parametrize("timing", ["before", "during"])
def test_draft_save_never_replaces_a_different_revision(
    track2_client: tuple[TestClient, list[date], Path],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    timing: str,
) -> None:
    client, _, _ = track2_client
    base = "/api/v1/strategies"
    path = f"{base}/local-draft"
    initial = client.post(
        base, json=_strategy_payload("local-draft", name="原稿")
    ).json()["data"]
    identity = {
        "strategy_version": initial["version"],
        "expected_spec_hash": initial["spec_hash"],
    }

    def advance() -> None:
        result = (
            client.post(f"{path}/clone", json={})
            if change == "clone"
            else client.put(path, json={"name": "另一份修改"})
        )
        assert result.status_code in {200, 201}, result.text

    if timing == "before":
        advance()
    else:
        write = SQLiteStrategySpecStore.update_draft

        def interleaved(
            self: SQLiteStrategySpecStore, spec: StrategySpec, **kwargs: Any
        ) -> StrategySpec:
            monkeypatch.setattr(SQLiteStrategySpecStore, "update_draft", write)
            advance()
            return write(self, spec, **kwargs)

        monkeypatch.setattr(SQLiteStrategySpecStore, "update_draft", interleaved)
    denied = client.put(path, json={**identity, "name": "本地未保存"})
    assert denied.status_code == 409, denied.text
    latest = client.get(path).json()["data"]
    if change == "clone":
        assert latest["version"] == 2
        assert client.get(path, params={"version": 1}).json()["data"]["name"] == "原稿"
    else:
        assert latest["version"] == 1
        assert latest["name"] == "另一份修改"
    assert (
        client.put(
            path, json={"strategy_version": latest["version"], "name": "单边"}
        ).status_code
        == 422
    )
    assert (
        client.put(
            path, json={"expected_spec_hash": latest["spec_hash"], "name": "单边"}
        ).status_code
        == 422
    )
    ok = client.put(
        path,
        json={
            "strategy_version": latest["version"],
            "expected_spec_hash": latest["spec_hash"],
            "name": "核对后更新",
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["version"] == latest["version"]
    assert client.get(path).json()["data"]["name"] == "核对后更新"


@pytest.mark.parametrize("timing", ["before", "during"])
def test_activating_a_verified_draft_checks_the_same_content_even_on_paper_rebind(
    track2_client: tuple[TestClient, list[date], Path],
    monkeypatch: pytest.MonkeyPatch,
    timing: str,
) -> None:
    client, days, _ = track2_client
    base = "/api/v1/strategies"
    for sid in ("current-paper", "challenger"):
        created = client.post(base, json=_strategy_payload(sid, name=sid))
        assert created.status_code == 201, created.text
    started = client.post(
        f"{base}/current-paper/activate",
        json={"paper_binding_mode": "auto_create_dedicated"},
    )
    assert started.status_code == 200, started.text
    target = started.json()["data"]["paper_binding"]["account_id"]
    path = f"{base}/challenger"
    report = client.post(
        f"{path}/full-backtest",
        json={
            "start_date": days[10].isoformat(),
            "end_date": days[22].isoformat(),
            "include_walk_forward": False,
            "include_capacity_curve": False,
        },
    )
    assert report.status_code == 200, report.text
    checked = report.json()["data"]
    identity = {
        "strategy_version": checked["strategy_version"],
        "expected_spec_hash": checked["verified_spec_hash"],
    }
    assert identity["expected_spec_hash"]
    binding = {
        "paper_binding_mode": "bind_existing",
        "target_paper_account_id": target,
        "confirm_rebind": True,
        "expected_bound_strategy_id": "current-paper",
    }

    def other_tab() -> None:
        body = _strategy_payload("challenger", name="changed", max_single_weight=0.35)
        changed = client.put(path, json={"allocation": body["allocation"]})
        assert changed.status_code == 200, changed.text
        assert changed.json()["data"]["version"] == identity["strategy_version"]
        assert changed.json()["data"]["spec_hash"] != identity["expected_spec_hash"]

    if timing == "before":
        other_tab()
    else:
        # Another connection changes the draft after binding preflight.
        activate = SQLiteStrategySpecStore.activate_version

        def interleaved(
            self: SQLiteStrategySpecStore, strategy_id: str, **kwargs: Any
        ) -> StrategySpec | None:
            other_tab()
            return activate(self, strategy_id, **kwargs)

        monkeypatch.setattr(SQLiteStrategySpecStore, "activate_version", interleaved)
    conflict = client.post(f"{path}/activate", json={**identity, **binding})
    assert conflict.status_code == 409, conflict.text
    assert "草稿" in conflict.text
    latest = client.get(path).json()["data"]
    assert latest["state"] == "draft"
    assert latest["paper_binding"] is None
    assert (
        client.get(f"{base}/current-paper").json()["data"]["paper_binding"][
            "account_id"
        ]
        == target
    )
    assert (
        client.post(f"{path}/activate", json={"strategy_version": 1}).status_code == 422
    )
    assert (
        client.post(
            f"{path}/activate", json={**identity, "paper_binding_mode": "none"}
        ).status_code
        == 409
    )
    if timing == "before":
        fresh = {
            "strategy_version": latest["version"],
            "expected_spec_hash": latest["spec_hash"],
        }
        assert (
            client.post(f"{path}/activate", json={**fresh, **binding}).status_code
            == 200
        )


def test_strategy_v3_dedicated_paper_activation_conflict_and_ergonomics(
    track2_client: tuple[TestClient, list[date], Path],
) -> None:
    """1:1 Paper auto-create, occupied guard, rebind, & zero-raw-ID Paper APIs."""
    client, days, _ = track2_client

    for sid, name in (("strat-alpha", "Alpha Core"), ("strat-beta", "Beta Challenger")):
        r = client.post(
            "/api/v1/strategies",
            json=_strategy_payload(sid, name=name),
        )
        assert r.status_code == 201, r.text

    r_act_a = client.post(
        "/api/v1/strategies/strat-alpha/activate",
        json={
            "paper_binding_mode": "auto_create_dedicated",
            "initial_cash": 250_000.0,
            "paper_price_mode": "next_open",
        },
    )
    assert r_act_a.status_code == 200, r_act_a.text
    act_a = r_act_a.json()["data"]
    assert act_a["state"] == "active"
    assert act_a["auto_follow_paper"] is True
    binding_a = act_a["paper_binding"]
    assert binding_a is not None
    assert binding_a["account_id"] == "paper:strat-alpha"
    assert binding_a["account_created"] is True
    assert binding_a["auto_follow"] is True
    assert binding_a["initial_cash"] == pytest.approx(250_000.0)
    assert binding_a["next_signal_date"] is not None

    r_get_a = client.get("/api/v1/strategies/strat-alpha")
    assert r_get_a.status_code == 200, r_get_a.text
    assert r_get_a.json()["data"]["paper_binding"]["account_id"] == "paper:strat-alpha"

    # Binding strat-beta to occupied paper:strat-alpha without confirm_rebind -> 409
    r_conflict = client.post(
        "/api/v1/strategies/strat-beta/activate",
        json={
            "paper_binding_mode": "bind_existing",
            "target_paper_account_id": "paper:strat-alpha",
            "confirm_rebind": False,
        },
    )
    assert r_conflict.status_code == 409, r_conflict.text
    err_body = r_conflict.json()
    assert err_body["error_code"] == "PAPER_ACCOUNT_BOUND_CONFLICT"
    assert err_body["details"]["target_paper_account_id"] == "paper:strat-alpha"
    assert err_body["details"]["bound_strategy_id"] == "strat-alpha"
    assert err_body["details"]["bound_strategy_name"] == "Alpha Core"

    # ZERO partial mutation on conflict: strat-beta stays draft & binding intact
    assert (
        client.get("/api/v1/strategies/strat-beta").json()["data"]["state"] == "draft"
    )
    assert (
        client.get(
            "/api/v1/portfolio/paper/accounts/paper:strat-alpha/auto-follow"
        ).json()["data"]["strategy_id"]
        == "strat-alpha"
    )

    r_rebind = client.post(
        "/api/v1/strategies/strat-beta/activate",
        json={
            "paper_binding_mode": "bind_existing",
            "target_paper_account_id": "paper:strat-alpha",
            "confirm_rebind": True,
        },
    )
    assert r_rebind.status_code == 200, r_rebind.text
    act_b = r_rebind.json()["data"]
    assert act_b["state"] == "active"
    assert act_b["paper_binding"]["account_id"] == "paper:strat-alpha"
    assert act_b["paper_binding"]["account_created"] is False
    assert act_b["paper_binding"]["rebound_from_strategy_id"] == "strat-alpha"
    assert act_b["paper_binding"]["rebound_from_strategy_name"] == "Alpha Core"

    _assert_zero_raw_id_paper_ergonomics(client, days)


def _paper_rebind_case(client: TestClient, owner: str) -> tuple[str, dict[str, object]]:
    base = "/api/v1/strategies"
    for sid in (owner, "candidate"):
        created = client.post(base, json=_strategy_payload(sid, name="同名策略"))
        assert created.status_code == 201, created.text
    first = client.post(
        f"{base}/{owner}/activate", json={"paper_binding_mode": "auto_create_dedicated"}
    )
    assert first.status_code == 200, first.text
    target = first.json()["data"]["paper_binding"]["account_id"]
    draft = client.get(f"{base}/candidate").json()["data"]
    return f"/api/v1/portfolio/paper/accounts/{target}/auto-follow", {
        "paper_binding_mode": "bind_existing",
        "target_paper_account_id": target,
        "strategy_version": draft["version"],
        "expected_spec_hash": draft["spec_hash"],
    }


def test_follow_directory_keeps_the_active_version_separate_from_newer_drafts(
    track2_client: tuple[TestClient, list[date], Path],
) -> None:
    client, _, _ = track2_client
    _paper_rebind_case(client, "alpha")
    base = "/api/v1/strategies"
    clone = client.post(f"{base}/alpha/clone", json={"new_name": "草稿二"})
    assert clone.status_code == 201, clone.text
    draft = clone.json()["data"]
    assert (draft["strategy_id"], draft["version"], draft["state"]) == (
        "alpha",
        2,
        "draft",
    )

    def read(
        state: str | None = None, *, prior: bool = False
    ) -> set[tuple[str, int, str, str]]:
        params = {"state": state} if state else {}
        if prior:
            params["include_prior_active"] = "true"
        response = client.get(base, params=params)
        assert response.status_code == 200, response.text
        return {
            (item["strategy_id"], item["version"], item["name"], item["state"])
            for item in response.json()["data"]["strategies"]
            if item["strategy_id"] in {"alpha", "candidate"}
        }

    latest = {("alpha", 2, "草稿二", "draft"), ("candidate", 1, "同名策略", "draft")}
    assert read() == read("draft") == latest
    # The catalog's continuation and clone operations take only the strategy
    # ID and therefore must never offer a non-latest version as their source.
    assert read("active") == set()
    assert read("active", prior=True) == {("alpha", 1, "同名策略", "active")}
    for params in (
        {"include_prior_active": "true"},
        {"include_prior_active": "true", "state": "draft"},
    ):
        invalid = client.get(base, params=params)
        assert invalid.status_code == 422
        error = invalid.json()
        assert error["error_code"] == "STRATEGY_INVALID"
        assert len(error["errors"]) == 1
        field = error["errors"][0]
        assert field["pointer"] == "query.include_prior_active"
        assert field["code"] == "STRATEGY_INVALID"
        assert "state=active" in field["detail"]
    assert client.get(f"{base}/alpha").json()["data"]["name"] == "草稿二"
    next_draft = client.post(f"{base}/alpha/clone", json={"new_name": "草稿三"}).json()[
        "data"
    ]
    assert next_draft["parent_version"] == 2
    assert next_draft["version"] == 3
    assert read("active") == set()
    assert read("active", prior=True) == {("alpha", 1, "同名策略", "active")}
    assert client.post(f"{base}/alpha/archive").status_code == 200
    assert read("active") == read("active", prior=True) == set()


@pytest.mark.parametrize("owner", ["owner", "o" * 128])
def test_portfolio_rebind_accepts_full_length_ids_from_its_own_conflict(
    track2_client: tuple[TestClient, list[date], Path], owner: str
) -> None:
    client, _, _ = track2_client
    binding_url, reviewed = _paper_rebind_case(client, owner)
    portfolio = "P" * 128
    configured = client.put(
        binding_url, json={"strategy_portfolio_id": portfolio, "auto_follow": True}
    )
    assert configured.status_code == 200, configured.text
    path = "/api/v1/strategies/candidate/activate"
    conflict = client.post(path, json=reviewed)
    assert conflict.status_code == 409, conflict.text
    prior = conflict.json()["details"]["bound_strategy_id"]
    assert prior == f"portfolio:{portfolio}"
    confirm = {**reviewed, "confirm_rebind": True}
    invalid = client.post(
        path, json={**confirm, "expected_bound_strategy_id": prior + "!"}
    )
    assert invalid.status_code == 422
    activated = client.post(path, json={**confirm, "expected_bound_strategy_id": prior})
    assert activated.status_code == 200, activated.text
    assert (
        activated.json()["data"]["paper_binding"]["rebound_from_strategy_id"] == prior
    )


def test_only_activation_releases_the_previous_revision_without_a_stale_receipt(
    track2_client: tuple[TestClient, list[date], Path],
) -> None:
    client, _, _ = track2_client
    binding_url, _ = _paper_rebind_case(client, "owner")
    path = "/api/v1/strategies/owner"
    clone = client.post(f"{path}/clone", json={})
    assert clone.status_code in (200, 201), clone.text
    draft = clone.json()["data"]
    assert draft["version"] == 2
    result = client.post(
        f"{path}/activate",
        json={
            "strategy_version": draft["version"],
            "expected_spec_hash": draft["spec_hash"],
            "auto_follow_paper": False,
            "paper_binding_mode": "none",
        },
    )
    assert result.status_code == 200, result.text
    assert client.get(binding_url).json()["data"]["auto_follow"] is False
    receipt = result.json()["data"]
    assert receipt["state"] == "active"
    assert receipt["version"] == 2
    assert receipt["paper_binding"] is None
    reopened = client.get(path).json()["data"]
    assert reopened["auto_follow_paper"] is False
    assert reopened["paper_binding"]["auto_follow"] is False
    assert reopened["paper_binding"]["next_signal_date"] is None


@pytest.mark.parametrize(
    ("change", "account_choice"),
    [
        ("confirm", "later"),
        ("confirm", "owner"),
        ("archive", "later"),
        ("archive", "owner"),
        ("disable", "later"),
        ("disable", "owner"),
        ("confirm_first", "later"),
    ],
)
def test_paper_binding_race_never_overwrites_a_later_account_choice(
    track2_client: tuple[TestClient, list[date], Path],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    account_choice: str,
) -> None:
    """Exercise both orders, keeping a later account edit authoritative."""
    client, _, _ = track2_client
    binding_url, reviewed = _paper_rebind_case(client, "owner")
    base = "/api/v1/strategies"
    if change in ("confirm", "confirm_first"):
        path = f"{base}/candidate/activate"
        conflict = client.post(path, json=reviewed)
        assert conflict.status_code == 409
        body = {
            **reviewed,
            "confirm_rebind": True,
            "expected_bound_strategy_id": conflict.json()["details"][
                "bound_strategy_id"
            ],
        }
    elif change == "archive":
        path, body = f"{base}/owner/archive", {}
    else:
        path, body = f"{base}/owner/activate", {"paper_binding_mode": "none"}
    ready, release = Event(), Event()
    write = SqlitePaperSessionStore.upsert_auto_follow_binding
    disable = SqlitePaperSessionStore.disable_auto_follow_for_strategy

    def interleave_release(
        store: SqlitePaperSessionStore, strategy_id: str, now: datetime
    ) -> None:
        ready.set()
        assert release.wait(timeout=10)
        disable(store, strategy_id, now)

    def interleave(
        store: SqlitePaperSessionStore,
        binding: PaperAutoFollowBinding,
        *,
        expected: PaperBindingExpectation = "any",
    ) -> PaperAutoFollowBinding:
        if change == "confirm_first" and not ready.is_set():
            saved = write(store, binding, expected=expected)
            ready.set()
            assert release.wait(timeout=10)
            return saved
        if not ready.is_set():
            ready.set()
            assert release.wait(timeout=10)
        return write(store, binding, expected=expected)

    monkeypatch.setattr(
        SqlitePaperSessionStore, "upsert_auto_follow_binding", interleave
    )
    monkeypatch.setattr(
        SqlitePaperSessionStore, "disable_auto_follow_for_strategy", interleave_release
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, path, json=body)
        try:
            assert ready.wait(timeout=10)
            later = client.put(
                binding_url,
                json={
                    "strategy_id": account_choice,
                    "auto_follow": True,
                    "price_mode": "next_vwap",
                },
            )
            assert later.status_code == 200, later.text
        finally:
            release.set()
        result = pending.result(timeout=10)
    actual = client.get(binding_url).json()["data"]
    assert actual["strategy_id"] == account_choice
    assert actual["auto_follow"] is (change == "confirm" or account_choice == "later")
    assert actual["price_mode"] == "next_vwap"
    if change == "confirm":
        assert result.status_code == 409, result.text
        assert result.json()["error_code"] == "PAPER_BINDING_CHANGED"
        assert client.get(f"{base}/candidate").json()["data"]["state"] == "draft"
    else:
        assert result.status_code == 200, result.text
        if change == "confirm_first":
            assert result.json()["data"]["state"] == "active"
            assert result.json()["data"]["paper_binding"] is None
            assert (
                client.get(f"{base}/candidate").json()["data"]["paper_binding"] is None
            )


def test_rebind_confirmation_is_only_for_the_displaced_strategy(
    track2_client: tuple[TestClient, list[date], Path],
) -> None:
    client, _, _ = track2_client
    base = "/api/v1/strategies"
    for sid in ("owner", "replacement", "candidate"):
        created = client.post(base, json=_strategy_payload(sid, name=sid))
        assert created.status_code == 201, created.text
    draft = client.get(f"{base}/candidate").json()["data"]
    first = client.post(
        f"{base}/owner/activate", json={"paper_binding_mode": "auto_create_dedicated"}
    )
    target = first.json()["data"]["paper_binding"]["account_id"]
    mode = {"paper_binding_mode": "bind_existing", "target_paper_account_id": target}
    reviewed = {
        **mode,
        "strategy_version": draft["version"],
        "expected_spec_hash": draft["spec_hash"],
    }
    path = f"{base}/candidate/activate"
    conflict = client.post(path, json=reviewed)
    assert conflict.status_code == 409
    prior = conflict.json()["details"]["bound_strategy_id"]
    assert prior == "owner"
    displaced = client.post(
        f"{base}/replacement/activate", json={**mode, "confirm_rebind": True}
    )
    assert displaced.status_code == 200, displaced.text
    confirm = {**reviewed, "confirm_rebind": True}
    for bound in ({}, {"expected_bound_strategy_id": prior}):
        stale = client.post(path, json={**confirm, **bound})
        assert stale.status_code == 409, stale.text
        assert stale.json()["details"]["bound_strategy_id"] == "replacement"
        assert client.get(f"{base}/candidate").json()["data"]["state"] == "draft"
        assert (
            client.get(f"{base}/replacement").json()["data"]["paper_binding"][
                "account_id"
            ]
            == target
        )
    result = client.post(
        path, json={**confirm, "expected_bound_strategy_id": "replacement"}
    )
    assert result.status_code == 200, result.text
    assert (
        result.json()["data"]["paper_binding"]["rebound_from_strategy_id"]
        == "replacement"
    )
