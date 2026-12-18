"""Isolated ASGI + Dishka + Lake v2 integration tests for StrategyV3 Track 2 & Paper."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from dishka.integrations.fastapi import setup_dishka
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.container import make_async_app_container
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_platform.foundation import (
    Environment,
    ObservabilitySettings,
    Settings,
    SystemSettings,
)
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

            if mutate_after_idx is not None and idx > mutate_after_idx:
                close = round(pre_close * 1.09, 2)
                open_p = round(pre_close * 1.08, 2)
                high = up_limit
                low = round(pre_close * 1.05, 2)
                vol = 3_000_000.0
            elif is_susp:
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

            eq_rows.append(
                {
                    "instrument_id": i,
                    "ts_code": f"60000{i}.SH",
                    "board": "MAIN",
                    "trade_date": d,
                    "open": open_p,
                    "high": high,
                    "low": low,
                    "close": close,
                    "pre_close": pre_close,
                    "volume": vol,
                    "amount": round(close * vol, 2),
                    "adj_factor": 1.0,
                    "adj_status": "complete",
                    "limit_rule": "10pct",
                    "pct_chg": (close / pre_close - 1.0) * 100.0,
                    "up_limit": up_limit,
                    "down_limit": down_limit,
                    "is_suspended": is_susp,
                    "is_st": False,
                    "is_limit_up": close >= up_limit - 1e-6,
                    "is_limit_down": close <= down_limit + 1e-6,
                    "is_one_word_limit": is_ow,
                    "circ_mv": 5_000_000_000.0 * i,
                    "total_mv": 6_000_000_000.0 * i,
                    "pe_ttm": 10.0 + i * 3.0,
                    "pb": 2.0,
                    "turnover_rate": 1.5,
                    "source": "test",
                }
            )
            basic_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "ts_code": f"60000{i}.SH",
                    "pe": 10.0 + i * 3.0,
                    "pe_ttm": 10.0 + i * 3.0,
                    "pb": 2.0,
                    "ps": 1.5,
                    "ps_ttm": 1.5,
                    "dv_ratio": 1.0,
                    "dv_ttm": 1.0,
                    "total_mv": 6_000_000_000.0 * i,
                    "circ_mv": 5_000_000_000.0 * i,
                    "free_share": 100_000_000.0,
                    "turnover_rate_f": 1.5,
                    "volume_ratio": 1.0,
                }
            )
            px = close
        ind_rows.append(
            {
                "instrument_id": i,
                "ts_code": f"60000{i}.SH",
                "industry_code": "SW_TECH" if i <= 3 else "SW_FIN",
                "industry_name": "电子" if i <= 3 else "银行",
                "effective_from": date(2020, 1, 1),
                "effective_to": None,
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
    store = StateControlStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_dir, control_store=store)

    days = _build_trading_days(start, num_days)
    open_set = set(days)
    cal_rows: list[tuple[date, bool]] = []
    cur_cal = days[0]
    while cur_cal <= days[-1]:
        cal_rows.append((cur_cal, cur_cal in open_set))
        cur_cal += timedelta(days=1)
    store.upsert_trading_calendar("SSE", cal_rows)

    masters = [
        InstrumentMasterRow(
            instrument_id=i,
            ts_code=f"60000{i}.SH",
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
    store.upsert_instruments(masters)

    eq_rows, basic_rows, ind_rows = _build_track2_equity_rows(
        days, mutate_after_idx=mutate_after_idx
    )
    writer.write_partition("equity_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "equity_daily_basic", pl.DataFrame(basic_rows), partition_key="2025"
    )
    writer.write_partition(
        "ref_industry_member", pl.DataFrame(ind_rows), partition_key="all"
    )
    # Cash dividend on Stock 4 (top-3 eligible, held through days[17])
    div_df = pl.DataFrame(
        [
            {
                "instrument_id": 4,
                "ts_code": "600004.SH",
                "ann_date": days[8],
                "imp_ann_date": days[8],
                "record_date": days[15],
                "ex_date": days[16],
                "pay_date": days[18],
                "cash_div": 0.5,
                "cash_div_tax": 0.5,
                "stk_div": 0.0,
                "stk_bo_rate": 0.0,
                "stk_co_rate": 0.0,
                "div_proc": "实施",
            }
        ]
    )
    writer.write_partition("ref_dividend", div_df, partition_key="all")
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
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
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
    breadth_min_pct: float | None = None,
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
            "breadth_min_pct": breadth_min_pct,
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
            "/api/v1/strategies/v3/specs",
            json=_strategy_payload(
                sid, name=f"Cap {int(cap * 100)}%", max_single_weight=cap
            ),
        )
        assert r.status_code == 201, r.text

    r_25 = client.post(
        "/api/v1/strategies/v3/specs/strat-cap-25/full-backtest",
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
        "/api/v1/strategies/v3/specs/strat-cap-05/full-backtest",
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
        "/api/v1/strategies/v3/specs/strat-cap-25/full-backtest",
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
        "/api/v1/strategies/v3/specs",
        json=_strategy_payload(
            "strat-breadth-100",
            name="Breadth 100%",
            breadth_min_pct=100.0,
        ),
    )
    assert r_c.status_code == 201, r_c.text
    r_b = client.post(
        "/api/v1/strategies/v3/specs/strat-breadth-100/full-backtest",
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
        "/api/v1/strategies/v3/specs",
        json=_strategy_payload(
            "strat-april",
            name="April Empty",
            april_small_cap_empty=True,
        ),
    )
    assert r_ap_spec.status_code == 201, r_ap_spec.text
    r_ap = client.post(
        "/api/v1/strategies/v3/specs/strat-april/full-backtest",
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
        "/api/v1/strategies/v3/specs",
        json=_strategy_payload(
            "strat-filtered",
            name="Filtered PE",
            min_market_cap=10_000_000_000.0,
            filter_rules=[{"column": "eq.pe_ttm", "operator": "lt", "threshold": 22.0}],
        ),
    )
    assert r_flt_spec.status_code == 201, r_flt_spec.text
    r_base_spec = client.post(
        "/api/v1/strategies/v3/specs",
        json=_strategy_payload("strat-unfiltered", name="Unfiltered"),
    )
    assert r_base_spec.status_code == 201, r_base_spec.text

    r_fs_flt = client.post(
        "/api/v1/strategies/v3/specs/strat-filtered/fast-screen",
        json={"start_date": start_s, "end_date": end_s, "initial_cash": 200_000.0},
    )
    r_fs_base = client.post(
        "/api/v1/strategies/v3/specs/strat-unfiltered/fast-screen",
        json={"start_date": start_s, "end_date": end_s, "initial_cash": 200_000.0},
    )
    assert r_fs_flt.status_code == 200, r_fs_flt.text
    assert r_fs_base.status_code == 200, r_fs_base.text
    assert r_fs_flt.json()["data"]["total_return_pct"] != pytest.approx(
        r_fs_base.json()["data"]["total_return_pct"], rel=1e-4
    )

    r_t2_flt = client.post(
        "/api/v1/strategies/v3/specs/strat-filtered/full-backtest",
        json={
            "start_date": start_s,
            "end_date": end_s,
            "initial_cash": 200_000.0,
            "include_walk_forward": False,
            "include_capacity_curve": False,
        },
    )
    r_t2_base = client.post(
        "/api/v1/strategies/v3/specs/strat-unfiltered/full-backtest",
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
        assert (
            c_base.post("/api/v1/strategies/v3/specs", json=spec_body).status_code
            == 201
        )
        r1 = c_base.post(
            "/api/v1/strategies/v3/specs/strat-pit/full-backtest",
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
        assert (
            c_mut.post("/api/v1/strategies/v3/specs", json=spec_body).status_code == 201
        )
        r2 = c_mut.post(
            "/api/v1/strategies/v3/specs/strat-pit/full-backtest",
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


def _assert_zero_raw_id_paper_ergonomics(
    client: TestClient,
    days: list[date],
) -> None:
    r_accts = client.get("/api/v1/paper/accounts")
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
        "/api/v1/paper/sessions",
        json={"account_id": "paper:strat-alpha", "trade_date": sess_day},
    )
    assert r_sess.status_code == 201, r_sess.text
    sess_data = r_sess.json()["data"]["session"]
    assert sess_data["account_id"] == "paper:strat-alpha"
    assert sess_data["strategy_id"] == "strat-beta"
    assert sess_data["status"] == "running"

    acct_after = {
        a["account_id"]: a
        for a in client.get("/api/v1/paper/accounts").json()["data"]["accounts"]
    }["paper:strat-alpha"]
    assert acct_after["latest_session_id"] == sess_data["session_id"]
    assert acct_after["latest_session_trade_date"] == sess_day

    r_hist = client.get(
        "/api/v1/paper/accounts/paper:strat-alpha/history",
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


def test_strategy_v3_dedicated_paper_activation_conflict_and_ergonomics(
    track2_client: tuple[TestClient, list[date], Path],
) -> None:
    """1:1 Paper auto-create, occupied guard, rebind, & zero-raw-ID Paper APIs."""
    client, days, _ = track2_client

    for sid, name in (("strat-alpha", "Alpha Core"), ("strat-beta", "Beta Challenger")):
        r = client.post(
            "/api/v1/strategies/v3/specs",
            json=_strategy_payload(sid, name=name),
        )
        assert r.status_code == 201, r.text

    r_act_a = client.post(
        "/api/v1/strategies/v3/specs/strat-alpha/activate",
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

    r_get_a = client.get("/api/v1/strategies/v3/specs/strat-alpha")
    assert r_get_a.status_code == 200, r_get_a.text
    assert r_get_a.json()["data"]["paper_binding"]["account_id"] == "paper:strat-alpha"

    # Binding strat-beta to occupied paper:strat-alpha without confirm_rebind -> 409
    r_conflict = client.post(
        "/api/v1/strategies/v3/specs/strat-beta/activate",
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
        client.get("/api/v1/strategies/v3/specs/strat-beta").json()["data"]["state"]
        == "draft"
    )
    assert (
        client.get("/api/v1/paper/accounts/paper:strat-alpha/auto-follow").json()[
            "data"
        ]["strategy_id"]
        == "strat-alpha"
    )

    r_rebind = client.post(
        "/api/v1/strategies/v3/specs/strat-beta/activate",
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
