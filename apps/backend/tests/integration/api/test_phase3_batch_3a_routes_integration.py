"""End-to-end ASGI HTTP integration tests for all Phase 3 Batch 3A routes."""

from __future__ import annotations

import base64
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import polars as pl
import pytest
from dishka.integrations.fastapi import setup_dishka
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.container import make_async_app_container
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    Environment,
    ObservabilitySettings,
    Settings,
    SystemSettings,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient

_PNG_B64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode("ascii")


def _seed_lake(state_root: Path) -> list[date]:
    """Seed a small deterministic Lake v2 Parquet + SQLite runtime."""
    lake_dir = state_root / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)

    days: list[date] = []
    cur = date(2025, 1, 2)
    while len(days) < 40:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar(
        "SSE",
        [(d, True) for d in days] + [(date(2026, 12, d), True) for d in range(22, 26)],
    )

    masters = [
        InstrumentMasterRow(
            instrument_id=i,
            vendor_code=f"60000{i}.SH" if i < 6 else "688981.SH",
            ticker=f"60000{i}" if i < 6 else "688981",
            name=f"Stock{i}",
            asset_class="stock",
            exchange="SSE",
            board="MAIN" if i < 6 else "STAR",
            list_date=date(2020, 1, 1),
            is_active=True,
        )
        for i in range(1, 7)
    ]
    ref_store.upsert_instruments(masters)

    rng = np.random.default_rng(77)
    eq_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []
    for i in range(1, 7):
        px = 10.0 + i * 2.0
        for d in days:
            pre_close = px
            close = round(
                max(2.0, pre_close * (1.0 + 0.002 * i + float(rng.normal(0.0, 0.008)))),
                4,
            )
            open_p = round(pre_close * 1.001, 4)
            high = round(max(open_p, close) * 1.015, 4)
            low = round(min(open_p, close) * 0.985, 4)
            vol = 1_500_000.0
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
                    "limit_rule": "10pct" if i < 6 else "20pct",
                    "up_limit": round(pre_close * 1.10, 2),
                    "down_limit": round(pre_close * 0.90, 2),
                    "is_suspended": False,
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
    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "ref_industry_intervals", pl.DataFrame(ind_rows), partition_key="all"
    )
    return days


@pytest.fixture
def phase3_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, list[date]]]:
    """Isolated full-stack ASGI client with real Dishka container & Lake v2."""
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

    with TestClient(app) as client:
        yield client, days


def _close_screener() -> dict[str, object]:
    return {
        "screener_id": "scr-close",
        "name": "收盘筛选",
        "universe": {"asset_class": "stock"},
        "alpha": {"factors": [{"name": "price", "expression": "eq.close"}]},
    }


def test_screener_without_quotes_does_not_save_a_zero_hit_run(
    phase3_client: tuple[TestClient, list[date]],
) -> None:
    client, _ = phase3_client
    spec = _close_screener()
    path = "/api/v1/markets/screener"
    watch = client.post(f"{path}/watched", json={"spec": spec, "enabled": True})
    assert watch.status_code == 201, watch.text
    day = "2026-12-27"
    run = client.post(
        f"{path}/run",
        json={"spec": spec, "as_of_date": day, "phase": "PRE_OPEN", "save_run": True},
    )
    assert run.status_code == 422, run.text
    assert run.json()["error_code"] == "SCREENER_DATA_UNAVAILABLE"
    changes = client.get(
        f"{path}/changes", params={"observation_date": day, "phase": "PRE_OPEN"}
    )
    assert changes.json()["data"]["status"] == "waiting_close"
    assert changes.json()["data"]["temporal_context"] is None


def test_screener_never_bridges_calendar_gaps(
    phase3_client: tuple[TestClient, list[date]], tmp_path: Path
) -> None:
    client, days = phase3_client
    path = "/api/v1/markets/screener"
    # The only later sessions seeded here are in December 2026.
    last = days[-1]
    changes = client.get(
        f"{path}/changes", params={"observation_date": last.isoformat()}
    )
    assert changes.json()["data"]["temporal_context"] is None
    # Known weekend, but Thursday/Friday's session status is unknown.
    sunday = last + timedelta(days=4)
    ReferenceStore(tmp_path / "state_root").upsert_trading_calendar(
        "SSE", [(sunday, False), (sunday + timedelta(days=1), True)]
    )
    run = client.post(
        f"{path}/run",
        json={
            "spec": _close_screener(),
            "as_of_date": sunday.isoformat(),
            "phase": "PRE_OPEN",
        },
    )
    assert run.status_code == 422, run.text
    assert run.json()["error_code"] == "SCREENER_DATA_UNAVAILABLE"


def test_screener_uses_the_scheduled_close_not_the_last_available_quote(
    phase3_client: tuple[TestClient, list[date]], tmp_path: Path
) -> None:
    client, days = phase3_client
    close = days[-1]
    holiday, next_open, later = (close + timedelta(days=n) for n in (1, 2, 5))
    ReferenceStore(tmp_path / "state_root").upsert_trading_calendar(
        "SSE",
        [
            (holiday, False),
            (next_open, True),
            (next_open + timedelta(days=1), False),
            (next_open + timedelta(days=2), False),
            (later, True),
        ],
    )
    path = "/api/v1/markets/screener/run"
    spec = _close_screener()
    request = {"spec": spec, "phase": "PRE_OPEN", "save_run": False}
    for day in (holiday, next_open):
        response = client.post(path, json={**request, "as_of_date": day.isoformat()})
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["candidates"]
        assert data["temporal_context"] == {
            "observation_date": day.isoformat(),
            "basis_close_date": close.isoformat(),
            "earliest_executable_date": next_open.isoformat(),
        }

    # The next session never published a close. Earlier rows still exist for warmup.
    for day, phase in ((next_open, "POST_CLOSE"), (later, "PRE_OPEN")):
        missing = client.post(
            path, json={**request, "as_of_date": day.isoformat(), "phase": phase}
        )
        assert missing.status_code == 422, missing.text
        assert missing.json()["error_code"] == "SCREENER_DATA_UNAVAILABLE"


def test_screener_distinguishes_no_matches_from_an_incomplete_requested_pool(
    phase3_client: tuple[TestClient, list[date]],
) -> None:
    client, days = phase3_client
    path = "/api/v1/markets/screener/run"
    spec = _close_screener()
    spec["universe"] = {"asset_class": "stock", "instrument_ids": [1, 2]}
    request = {"spec": spec, "as_of_date": days[-2].isoformat(), "save_run": False}
    baseline = client.post(path, json=request)
    assert baseline.status_code == 200, baseline.text
    assert {r["instrument_id"] for r in baseline.json()["data"]["candidates"]} == {1, 2}
    spec["filter_rules"] = [{"column": "score", "operator": "gt", "threshold": 100.0}]
    no_hits = client.post(path, json=request)
    assert no_hits.status_code == 200, no_hits.text
    assert no_hits.json()["data"]["candidates"] == []

    spec["universe"] = {"asset_class": "stock", "instrument_ids": [1, 2, 99]}
    incomplete = client.post(path, json=request)
    assert incomplete.status_code == 422, incomplete.text
    assert incomplete.json()["error_code"] == "SCREENER_DATA_UNAVAILABLE"


def test_screener_requires_some_evaluable_scores_when_members_are_tradable(
    phase3_client: tuple[TestClient, list[date]], tmp_path: Path
) -> None:
    client, days = phase3_client
    friday = days[1]
    ReferenceStore(tmp_path / "state_root").upsert_trading_calendar(
        "SSE", [(friday + timedelta(days=n), False) for n in (1, 2)]
    )
    spec = _close_screener()
    spec["alpha"] = {
        "factors": [{"name": "mom5", "expression": "ts_pct_change(eq.close, 5)"}]
    }
    path = "/api/v1/markets/screener/run"
    request = {"spec": spec, "phase": "POST_CLOSE"}
    early = client.post(path, json={**request, "as_of_date": friday.isoformat()})
    assert early.status_code == 422, early.text
    assert early.json()["error_code"] == "SCREENER_DATA_UNAVAILABLE"
    ready = client.post(path, json={**request, "as_of_date": days[5].isoformat()})
    assert ready.status_code == 200, ready.text
    assert ready.json()["data"]["candidates"]


@pytest.mark.parametrize("use_cap_bound", [True, False])
def test_screener_cannot_infer_exclusion_from_missing_valuation(
    phase3_client: tuple[TestClient, list[date]], use_cap_bound: bool
) -> None:
    client, days = phase3_client
    spec = _close_screener()
    if use_cap_bound:
        spec["universe"] = {"asset_class": "stock", "min_market_cap": 1.0}
    else:
        spec["filter_rules"] = [
            {"column": "eq.total_mv", "operator": "gt", "threshold": 1.0}
        ]
    run = client.post(
        "/api/v1/markets/screener/run",
        json={"spec": spec, "as_of_date": days[-2].isoformat()},
    )
    assert run.status_code == 422, run.text
    assert run.json()["error_code"] == "SCREENER_DATA_UNAVAILABLE"


def _exercise_screener_v2(client: TestClient, days: list[date]) -> dict[str, object]:
    d_prev = days[-3].isoformat()
    d_curr = days[-2].isoformat()

    # 1. Screener v2: watch -> run 2 days -> daily changes -> lossless strategy draft
    screener_spec: dict[str, object] = {
        "screener_id": "scr-mom-top3",
        "name": "动量前3选股",
        "universe": {"asset_class": "stock", "min_listing_days": 60},
        "alpha": {
            "factors": [
                {
                    "name": "mom5",
                    "expression": "ts_pct_change(eq.close, 5)",
                    "weight": 1.0,
                }
            ],
            "top_k": 3,
        },
        "filter_rules": [],
    }
    r_watch = client.post(
        "/api/v1/markets/screener/watched",
        json={"spec": screener_spec, "enabled": True},
    )
    assert r_watch.status_code == 201, r_watch.text
    r_watched_list = client.get("/api/v1/markets/screener/watched")
    assert r_watched_list.status_code == 200
    assert len(r_watched_list.json()["data"]["screeners"]) == 1

    r_run1 = client.post(
        "/api/v1/markets/screener/run",
        json={
            "spec": screener_spec,
            "as_of_date": d_prev,
            "phase": "POST_CLOSE",
            "save_run": True,
        },
    )
    assert r_run1.status_code == 200, r_run1.text
    assert len(r_run1.json()["data"]["candidates"]) == 3

    r_run2 = client.post(
        "/api/v1/markets/screener/run",
        json={
            "spec": screener_spec,
            "as_of_date": d_curr,
            "phase": "POST_CLOSE",
            "save_run": True,
        },
    )
    assert r_run2.status_code == 200, r_run2.text

    r_changes = client.get(
        "/api/v1/markets/screener/changes",
        params={"observation_date": d_curr},
    )
    assert r_changes.status_code == 200, r_changes.text
    assert r_changes.json()["data"]["comparable_screener_count"] == 1
    assert r_changes.json()["data"]["status"] in {"no_changes", "changes_found"}

    path = "/api/v1/markets/screener/changes"
    params = {"observation_date": d_curr, "phase": "PRE_OPEN"}
    # Existing D close and D-1 close. Only the latter may be read before D opens.
    early = client.get(path, params=params)
    assert early.status_code == 200, early.text
    assert early.json()["data"]["status"] == "waiting_close"
    invalid = client.get(path, params={**params, "phase": "unknown"})
    assert invalid.status_code == 422
    morning = client.post(
        "/api/v1/markets/screener/run",
        json={
            "spec": screener_spec,
            "as_of_date": d_curr,
            "phase": "PRE_OPEN",
            "save_run": True,
        },
    )
    assert morning.status_code == 200, morning.text
    ranks = {
        item["instrument_id"]: item["rank"]
        for item in r_run1.json()["data"]["candidates"]
    }
    morning_items = morning.json()["data"]["candidates"]
    assert morning_items
    assert all(c["prev_rank"] == ranks.get(c["instrument_id"]) for c in morning_items)
    visible = client.get(path, params=params).json()["data"]
    assert visible["comparable_screener_count"] == 1
    assert visible["temporal_context"] == morning.json()["data"]["temporal_context"]
    assert visible["temporal_context"]["basis_close_date"] == d_prev
    assert (
        client.get(path, params={"observation_date": d_curr}).json()["data"]
        == r_changes.json()["data"]
    )

    r_to_draft = client.post(
        "/api/v1/markets/screener/to-strategy-draft",
        json={"spec": screener_spec, "strategy_id": "strat-from-scr"},
    )
    assert r_to_draft.status_code == 201, r_to_draft.text
    draft = r_to_draft.json()["data"]
    assert draft["state"] == "draft"
    assert draft["source_screener_id"] == "scr-mom-top3"
    assert draft["alpha"]["top_k"] == 3
    return screener_spec


def _exercise_strategy_v3(client: TestClient, days: list[date]) -> None:
    d_last = days[-1].isoformat()

    # 2. Strategy v3: update -> activate -> reject edit -> clone -> diff -> backtest
    r_upd = client.put(
        "/api/v1/strategies/strat-from-scr",
        json={
            "allocation": {
                "enter_rank": 2,
                "exit_rank": 4,
                "allocation_method": "risk_parity",
            }
        },
    )
    assert r_upd.status_code == 200, r_upd.text
    assert r_upd.json()["data"]["allocation"]["exit_rank"] == 4

    r_act = client.post(
        "/api/v1/strategies/strat-from-scr/activate",
        json={"auto_follow_paper": True, "paper_price_mode": "next_open"},
    )
    assert r_act.status_code == 200, r_act.text
    assert r_act.json()["data"]["state"] == "active"

    # Active strategy cannot be edited in place
    r_edit_active = client.put(
        "/api/v1/strategies/strat-from-scr",
        json={"name": "Illegal Edit"},
    )
    assert r_edit_active.status_code == 409

    # Clone -> Draft v2 -> edit -> parent diff
    r_clone = client.post(
        "/api/v1/strategies/strat-from-scr/clone",
        json={"new_name": "Cloned V2"},
    )
    assert r_clone.status_code == 201, r_clone.text
    assert r_clone.json()["data"]["version"] == 2
    assert r_clone.json()["data"]["state"] == "draft"

    client.put(
        "/api/v1/strategies/strat-from-scr",
        json={"allocation": {"enter_rank": 3, "exit_rank": 5}},
    )
    r_diff = client.get("/api/v1/strategies/strat-from-scr/diff")
    assert r_diff.status_code == 200, r_diff.text
    diff_pairs = {(d["block"], d["path"]) for d in r_diff.json()["data"]["diffs"]}
    assert ("allocation", "enter_rank") in diff_pairs
    assert ("allocation", "exit_rank") in diff_pairs

    r_screen = client.post(
        "/api/v1/strategies/strat-from-scr/fast-screen",
        json={
            "start_date": days[5].isoformat(),
            "end_date": d_last,
            "initial_cash": 500000.0,
        },
    )
    assert r_screen.status_code == 200, r_screen.text
    assert "sharpe" in r_screen.json()["data"]

    r_full = client.post(
        "/api/v1/strategies/strat-from-scr/full-backtest",
        json={
            "start_date": days[5].isoformat(),
            "end_date": d_last,
            "include_walk_forward": False,
            "include_capacity_curve": True,
            "capital_tiers": [500000.0, 2000000.0],
        },
    )
    assert r_full.status_code == 200, r_full.text
    assert r_full.json()["data"]["capacity"] is not None

    r_arch = client.post("/api/v1/strategies/strat-from-scr/archive")
    assert r_arch.status_code == 200
    assert r_arch.json()["data"]["state"] == "archived"


def _exercise_manual_ledger_and_signals(client: TestClient, days: list[date]) -> None:
    d_curr = days[-2].isoformat()

    # 3. Manual Account v2: 1R/tags, negative-cash reject, attachments, reversal, CSV
    r_acct = client.post(
        "/api/v1/portfolio/accounts",
        json={
            "account_id": "manual-p3",
            "name": "Phase3 Manual",
            "opened_at": f"{days[0].isoformat()}T09:00:00+08:00",
        },
    )
    assert r_acct.status_code == 201, r_acct.text

    # Safe attachment upload (valid PNG + rejected traversal / bad ext)
    r_att = client.post(
        "/api/v1/portfolio/accounts/manual-p3/attachments",
        json={"filename": "setup.png", "content_base64": _PNG_B64},
    )
    assert r_att.status_code == 201, r_att.text
    att_ref = r_att.json()["data"]["relative_path"]
    assert not att_ref.startswith("/")

    r_att_bad = client.post(
        "/api/v1/portfolio/accounts/manual-p3/attachments",
        json={"filename": "../evil.png", "content_base64": _PNG_B64},
    )
    assert r_att_bad.status_code == 422

    # Opening cash
    r_open = client.post(
        "/api/v1/portfolio/accounts/manual-p3/events",
        headers={"Idempotency-Key": "m-open-1"},
        json={
            "event_type": "opening_cash",
            "trade_date": days[0].isoformat(),
            "settlement_date": days[0].isoformat(),
            "actor": "user",
            "gross_amount": "100000",
            "net_cash": "100000",
        },
    )
    assert r_open.status_code == 201, r_open.text

    # Negative cash withdrawal MUST fail closed with 422
    r_overdraw = client.post(
        "/api/v1/portfolio/accounts/manual-p3/events",
        headers={"Idempotency-Key": "m-overdraw-1"},
        json={
            "event_type": "withdrawal",
            "trade_date": days[1].isoformat(),
            "settlement_date": days[1].isoformat(),
            "actor": "user",
            "gross_amount": "250000",
            "net_cash": "-250000",
        },
    )
    assert r_overdraw.status_code == 422

    # Record BUY with extended 1R + PA/ICT tags + attachment_refs + signal_id
    # Unsafe attachment_refs on events MUST fail closed with 422!
    for bad_refs in (
        ["../../etc/passwd"],
        ["/etc/shadow"],
        ["evil.exe"],
        ["2026/03/evil.pdf"],
        [att_ref, att_ref, att_ref, att_ref],
    ):
        r_bad_ev = client.post(
            "/api/v1/portfolio/accounts/manual-p3/events",
            headers={"Idempotency-Key": f"m-bad-att-{len(bad_refs)}-{bad_refs[0]}"},
            json={
                "event_type": "deposit",
                "trade_date": days[5].isoformat(),
                "settlement_date": days[5].isoformat(),
                "actor": "user",
                "gross_amount": "100",
                "net_cash": "100",
                "attachment_refs": bad_refs,
            },
        )
        assert r_bad_ev.status_code == 422

    r_buy = client.post(
        "/api/v1/portfolio/accounts/manual-p3/events",
        headers={"Idempotency-Key": "m-buy-1"},
        json={
            "event_type": "buy",
            "trade_date": days[5].isoformat(),
            "settlement_date": days[6].isoformat(),
            "actor": "user",
            "instrument_id": 1,
            "quantity": "1000",
            "price": "12.00",
            "gross_amount": "12000",
            "fees": "5",
            "net_cash": "-12005",
            "planned_entry": "12.00",
            "planned_stop": "11.00",
            "planned_target": "15.00",
            "risk_1r": "1000.00",
            "tags": ["ICT_FVG", "PA_BOS_Retest"],
            "signal_id": "sig-001",
            "attachment_refs": [att_ref],
        },
    )
    assert r_buy.status_code == 201, r_buy.text
    buy_evt = r_buy.json()["data"]["event"]
    assert buy_evt["risk_1r"] == "1000.00"
    assert buy_evt["tags"] == ["ICT_FVG", "PA_BOS_Retest"]
    assert buy_evt["signal_id"] == "sig-001"

    # Reversal preview dry-run does NOT mutate ledger
    r_prev = client.post(
        "/api/v1/portfolio/accounts/manual-p3/reversals/preview",
        json={
            "reverses_event_id": buy_evt["event_id"],
            "as_of_date": days[7].isoformat(),
        },
    )
    assert r_prev.status_code == 200, r_prev.text
    prev_data = r_prev.json()["data"]
    assert prev_data["can_reverse"] is True
    assert prev_data["cash_delta"] == "12005.00"

    # Backdated reversal preview (as_of_date < trade_date) returns can_reverse=False
    r_prev_back = client.post(
        "/api/v1/portfolio/accounts/manual-p3/reversals/preview",
        json={
            "reverses_event_id": buy_evt["event_id"],
            "as_of_date": days[2].isoformat(),
        },
    )
    assert r_prev_back.status_code == 200, r_prev_back.text
    assert r_prev_back.json()["data"]["can_reverse"] is False

    # Record SELL to close the trade for Review Cockpit replay
    r_sell = client.post(
        "/api/v1/portfolio/accounts/manual-p3/events",
        headers={"Idempotency-Key": "m-sell-1"},
        json={
            "event_type": "sell",
            "trade_date": days[12].isoformat(),
            "settlement_date": days[12].isoformat(),
            "actor": "user",
            "instrument_id": 1,
            "quantity": "1000",
            "price": "14.00",
            "gross_amount": "14000",
            "fees": "5",
            "tax": "7",
            "net_cash": "13988",
            "tags": ["ICT_FVG"],
        },
    )
    assert r_sell.status_code == 201, r_sell.text

    # Idempotent CSV import
    csv_payload = (
        "event_type,trade_date,settlement_date,instrument_id,quantity,price,gross_amount,fees,tax,net_cash,note\n"
        f"deposit,{days[15].isoformat()},{days[15].isoformat()},,,,5000,0,0,5000,追加资金\n"
    )
    r_csv1 = client.post(
        "/api/v1/portfolio/accounts/manual-p3/import-csv",
        json={"csv_text": csv_payload, "actor": "csv-test", "batch_id": "b1"},
    )
    assert r_csv1.status_code == 201, r_csv1.text
    assert r_csv1.json()["data"]["imported_count"] == 1
    r_csv2 = client.post(
        "/api/v1/portfolio/accounts/manual-p3/import-csv",
        json={"csv_text": csv_payload, "actor": "csv-test", "batch_id": "b1"},
    )
    assert r_csv2.status_code == 201
    assert r_csv2.json()["data"]["replayed_count"] == 1

    # Distinct CSVs with batch_id omitted + UTF-8 BOM import cleanly without collision
    csv_no_batch_1 = (
        "\ufeffevent_type,trade_date,settlement_date,gross_amount,net_cash,note\n"
        f"deposit,{days[16].isoformat()},{days[16].isoformat()},1000,1000,BOM_1\n"
    )
    csv_no_batch_2 = (
        "event_type,trade_date,settlement_date,gross_amount,net_cash,note\n"
        f"deposit,{days[17].isoformat()},{days[17].isoformat()},2000,2000,NO_BATCH_2\n"
    )
    r_nb1 = client.post(
        "/api/v1/portfolio/accounts/manual-p3/import-csv",
        json={"csv_text": csv_no_batch_1, "actor": "csv-test"},
    )
    r_nb2 = client.post(
        "/api/v1/portfolio/accounts/manual-p3/import-csv",
        json={"csv_text": csv_no_batch_2, "actor": "csv-test"},
    )
    assert r_nb1.status_code == 201
    assert r_nb1.json()["data"]["failed_count"] == 0
    assert r_nb2.status_code == 201
    assert r_nb2.json()["data"]["failed_count"] == 0

    # 4. Signals v2: today, size-1r (Mainboard 100 & STAR 200), veto & vetoes list
    _exercise_signals_and_next_day_plan(client, days, d_curr)


def _exercise_signals_and_next_day_plan(
    client: TestClient, days: list[date], d_curr: str
) -> None:
    r_sig_today = client.get(
        "/api/v1/portfolio/signals/today",
        params={"signal_date": d_curr, "manual_account_id": "manual-p3"},
    )
    assert r_sig_today.status_code == 200, r_sig_today.text
    pre_open = client.get(
        "/api/v1/portfolio/signals/today",
        params={
            "signal_date": d_curr,
            "as_of_date": d_curr,
            "phase": "PRE_OPEN",
            "manual_account_id": "manual-p3",
        },
    )
    assert pre_open.status_code == 200, pre_open.text
    assert pre_open.json()["data"]["signal_date"] == d_curr
    assert pre_open.json()["data"]["signals"] == []
    future = client.get(
        "/api/v1/portfolio/signals/today",
        params={
            "signal_date": d_curr,
            "as_of_date": days[0].isoformat(),
            "phase": "PRE_OPEN",
        },
    )
    assert future.status_code == 200
    hidden = future.json()["data"]
    assert hidden["signals"] == []
    assert hidden["veto_count"] == 0
    assert hidden["data_lineage_summary"] is None
    assert hidden["strategy_lineage_summaries"] == []

    r_size_star = client.post(
        "/api/v1/portfolio/signals/size-1r",
        json={
            "total_capital": "100000",
            "risk_rate": "0.01",
            "entry_price": "50.00",
            "stop_price": "47.14",
            "ticker": "688981.SH",
            "account_id": "manual-p3",
            "as_of_date": d_curr,
        },
    )
    # The fixed 100k case is independent of this account after the deposits.
    assert r_size_star.status_code == 422, r_size_star.text
    assert r_size_star.json()["error_code"] == "ACCOUNT_BASE_OVERRIDE_FORBIDDEN"
    r_size_star = client.post(
        "/api/v1/portfolio/signals/size-1r",
        json={
            "total_capital": "100000",
            "risk_rate": "0.01",
            "entry_price": "50.00",
            "stop_price": "47.14",
            "ticker": "688981.SH",
            "as_of_date": d_curr,
        },
    )
    assert r_size_star.status_code == 200, r_size_star.text
    assert r_size_star.json()["data"]["lot_step"] == 200
    assert r_size_star.json()["data"]["is_star_board"] is True
    assert r_size_star.json()["data"]["suggested_shares"] == 349

    r_veto = client.post(
        "/api/v1/portfolio/signals/veto",
        json={
            "signal_id": "sig-veto-1",
            "strategy_id": "strat-from-scr",
            "signal_date": days[10].isoformat(),
            "instrument_id": 2,
            "direction": "buy",
            "signal_weight": 0.25,
            "reference_price": 14.0,
            "veto_reason_code": "ICT_BEARISH_OB",
            "veto_tags": ["Wyckoff_UTAD"],
            "note": "上方供给区拒绝追高",
            "account_id": "manual-p3",
        },
    )
    assert r_veto.status_code == 201, r_veto.text
    r_vetoes = client.get(
        "/api/v1/portfolio/signals/vetoes", params={"account_id": "manual-p3"}
    )
    assert r_vetoes.status_code == 200
    assert len(r_vetoes.json()["data"]["vetoes"]) == 1

    # 5. Extended NextDayPlan with account_id, screener_sources, 1R & tags
    r_plan = client.post(
        "/api/v1/markets/next-day-plans",
        json={
            "observation_date": days[4].isoformat(),
            "candidate_notes": [{"instrument_id": 1, "reason": "ICT FVG 回踩"}],
            "next_day_plan": "次日回踩 12.00 分批建仓 1000 股",
            "account_id": "manual-p3",
            "screener_sources": [
                {
                    "screener_id": "scr-mom-top3",
                    "screener_name": "动量前3选股",
                    "observation_date": days[4].isoformat(),
                    "change_kind": "added",
                    "hit_value": 0.08,
                    "threshold": 0.05,
                }
            ],
            "structured_condition": "close >= 11.80 AND rank <= 3",
            "planned_entry": "12.00",
            "planned_stop": "11.00",
            "planned_target": "15.00",
            "risk_1r": "1000.00",
            "tags": ["ICT_FVG"],
            "signal_id": "sig-001",
        },
    )
    assert r_plan.status_code == 201, r_plan.text
    plan_data = r_plan.json()["data"]
    assert plan_data["account_id"] == "manual-p3"
    assert plan_data["risk_1r"] == "1000.00"
    assert len(plan_data["screener_sources"]) == 1


def _exercise_paper_and_review_cockpit(client: TestClient, days: list[date]) -> None:
    d_last = days[-1].isoformat()

    # 6. Paper Auto-Follow routes
    r_paper = client.post(
        "/api/v1/portfolio/paper/accounts",
        headers={"Idempotency-Key": "p-open-1"},
        json={
            "account_id": "paper-p3",
            "name": "Phase3 Paper",
            "opened_at": f"{days[0].isoformat()}T09:00:00+08:00",
            "trade_date": days[0].isoformat(),
            "initial_cash": "100000",
        },
    )
    assert r_paper.status_code == 201, r_paper.text
    r_af_get = client.get("/api/v1/portfolio/paper/accounts/paper-p3/auto-follow")
    assert r_af_get.status_code == 200
    assert r_af_get.json()["data"]["auto_follow"] is False

    r_af_put = client.put(
        "/api/v1/portfolio/paper/accounts/paper-p3/auto-follow",
        json={
            "strategy_id": "strat-from-scr",
            "auto_follow": True,
            "price_mode": "next_vwap",
            "slippage_bps": 3.0,
        },
    )
    assert r_af_put.status_code == 200, r_af_put.text
    assert r_af_put.json()["data"]["price_mode"] == "next_vwap"

    r_af_run = client.post(
        "/api/v1/portfolio/paper/accounts/paper-p3/auto-follow/run",
        json={"trade_date": d_last},
    )
    assert r_af_run.status_code == 200, r_af_run.text
    assert r_af_run.json()["data"]["skipped_reason"] == "no_due_signal_package"

    # 7. Review Cockpit (cockpit, trades, tag-stats, calendar) & Risk Overview v2
    r_cockpit = client.get(
        "/api/v1/portfolio/reviews/cockpit",
        params={
            "account_id": "manual-p3",
            "start_date": days[1].isoformat(),
            "end_date": d_last,
            "paper_account_id": "paper-p3",
        },
    )
    assert r_cockpit.status_code == 200, r_cockpit.text
    cockpit = r_cockpit.json()["data"]
    assert cockpit["cash_identity"]["reconciles"] is True
    assert cockpit["comparability"]["is_comparable"] is False
    assert "model_strategy_missing" in cockpit["comparability"]["missing_comparators"]
    assert cockpit["alpha_waterfall"] is None
    assert cockpit["brinson"]["benchmark_caliber"] == "equal_weight_fallback"
    assert abs(cockpit["brinson"]["residual_error"]) <= 1e-10
    assert cockpit["trade_count"] == 1
    assert cockpit["r_sample_count"] == 1

    r_trades = client.get(
        "/api/v1/portfolio/reviews/trades",
        params={
            "account_id": "manual-p3",
            "start_date": days[1].isoformat(),
            "end_date": d_last,
        },
    )
    assert r_trades.status_code == 200, r_trades.text
    trades_data = r_trades.json()["data"]
    assert len(trades_data["trades"]) == 1
    assert trades_data["trades"][0]["realized_r"] is not None
    assert len(trades_data["overlays_by_instrument"]) == 1

    r_tags = client.get(
        "/api/v1/portfolio/reviews/tag-stats",
        params={
            "account_id": "manual-p3",
            "start_date": days[1].isoformat(),
            "end_date": d_last,
        },
    )
    assert r_tags.status_code == 200, r_tags.text
    tag_rows = {r["tag"]: r for r in r_tags.json()["data"]["rows"]}
    assert "ICT_FVG" in tag_rows
    assert tag_rows["ICT_FVG"]["r_sample_count"] == 1

    r_cal = client.get(
        "/api/v1/portfolio/reviews/calendar",
        params={"account_id": "manual-p3", "year": 2025, "month": 1},
    )
    assert r_cal.status_code == 200, r_cal.text
    cal_by_date = {d["trade_date"]: d for d in r_cal.json()["data"]["days"]}
    assert days[4].isoformat() in cal_by_date
    assert cal_by_date[days[4].isoformat()]["plan_count"] == 1
    assert days[12].isoformat() in cal_by_date
    assert cal_by_date[days[12].isoformat()]["realized_pnl"] == pytest.approx(1983.0)

    r_risk = client.get(
        "/api/v1/portfolio/risk/overview",
        params={"account_id": "manual-p3", "as_of_date": d_last},
    )
    assert r_risk.status_code == 200, r_risk.text
    assert r_risk.json()["data"]["account_id"] == "manual-p3"


def test_phase3_batch_3a_end_to_end_routes(
    phase3_client: tuple[TestClient, list[date]],
) -> None:
    """Exercise Screener v2, Strategy v3, Manual Ledger v2, Paper & Review Cockpit."""
    client, days = phase3_client
    _exercise_screener_v2(client, days)
    _exercise_strategy_v3(client, days)
    _exercise_manual_ledger_and_signals(client, days)
    _exercise_paper_and_review_cockpit(client, days)


def _check_pre_open_ledger_and_summary(client: TestClient, identity: str) -> None:
    for mode, total in (("historical", "1000.00"), ("working", "1800.00")):
        params = {"phase": "PRE_OPEN", "ledger_view": mode}
        semantics = "latest_available" if mode == "working" else "pit_asof"
        ledger_response = client.get(
            f"{identity}/ledger", params={**params, "as_of_date": "2026-12-25"}
        )
        assert ledger_response.json()["read_semantics"] == semantics
        ledger = ledger_response.json()["data"]
        assert ledger["snapshot"]["cash"]["total"] == total
        summary = client.get(
            f"{identity}/performance-summary",
            params={**params, "end_date": "2026-12-25"},
        )
        assert summary.status_code == 200, summary.text
        assert summary.json()["read_semantics"] == semantics
        result = summary.json()["data"]
        assert result["conservation"]["ending_equity"] == total
        assert result["valuation_end_date"] == "2026-12-24"
        assert isinstance(result["data_generation"], int)
        assert result["ledger_hash"] == ledger["ledger_revision"]["ledger_hash"]
        assert result["ending_ledger_hash"] == ledger["snapshot"]["ledger_hash"]
        assert result["twr_rate"] in (None, 0.0)
        pending = client.get(
            f"{identity}/pending-corporate-actions",
            params={**params, "as_of_date": "2026-12-25"},
        )
        assert pending.status_code == 200, pending.text
        assert pending.json()["read_semantics"] == semantics
        assert pending.json()["data"]["items"] == []


@pytest.mark.pit
def test_manual_cutoffs_and_preview_commit_are_one_revision(
    phase3_client: tuple[TestClient, list[date]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = phase3_client
    root = "/api/v1/portfolio/accounts"
    account = f"{root}/dual"
    assert (
        client.post(
            root,
            json={
                "account_id": "dual",
                "name": "two windows",
                "opened_at": "2026-12-22T09:00:00+08:00",
            },
        ).status_code
        == 201
    )

    def cash(key: str, kind: str, day: str, amount: str):
        return client.post(
            f"{account}/events",
            headers={"Idempotency-Key": key},
            json={
                "actor": "user",
                "event_type": kind,
                "trade_date": day,
                "settlement_date": day,
                "gross_amount": amount,
            },
        )

    def read(phase: str):
        response = client.get(
            f"{account}/ledger", params={"as_of_date": "2026-12-25", "phase": phase}
        )
        assert response.status_code == 200, response.text
        return response.json()["data"]

    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 22, 0, 0, tzinfo=UTC)
    monkeypatch.setattr("ditto_apps.registry.manual_attachments.datetime", clock)
    assert cash("open", "opening_cash", "2026-12-22", "1000").status_code == 201
    clock.now.return_value = datetime(2026, 12, 25, 6, 30, tzinfo=UTC)
    posted = cash("D", "deposit", "2026-12-25", "800")
    assert posted.status_code == 201, posted.text
    event = posted.json()["data"]["event"]
    assert event["recorded_at"].startswith("2026-12-25T06:30:00")
    retry = cash("D", "deposit", "2026-12-25", "800").json()["data"]
    assert retry["status"] == "replayed"
    assert retry["event"] == event
    assert cash("D", "deposit", "2026-12-25", "801").status_code == 409
    phases = ["PRE_OPEN", "POST_CLOSE", "PRE_OPEN"]
    assert [read(p)["snapshot"]["cash"]["total"] for p in phases] == [
        "1000.00",
        "1800.00",
        "1000.00",
    ]

    def preview(phase: str, mode: str = "historical", target: str | None = None):
        response = client.post(
            f"{account}/reversals/preview",
            json={
                "reverses_event_id": target or event["event_id"],
                "ledger_view": mode,
                "as_of_date": "2026-12-25",
                "phase": phase,
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["read_semantics"] == (
            "pit_asof" if mode == "historical" else "latest_available"
        )
        return response.json()["data"]

    rejected = client.get(
        f"{account}/history",
        params={
            "as_of_date": "2026-12-25",
            "phase": "PRE_OPEN",
            "start_date": "2026-12-22",
            "end_date": "2026-12-25",
            "data_version_ids": ["snapshot:stock_daily:1"],
            "ledger_event_count": 2,
            "ledger_hash": read("POST_CLOSE")["ledger_revision"]["ledger_hash"],
        },
    )
    assert rejected.status_code == 422, rejected.text
    assert "end_date" in rejected.text
    assert rejected.json()["errors"][0]["pointer"] == "/end_date"

    for identity in (account, f"{root}/ALL_MANUAL"):
        for phase, day, total in (
            ("PRE_OPEN", 24, "1000.00"),
            ("POST_CLOSE", 25, "1800.00"),
            ("PRE_OPEN", 24, "1000.00"),
        ):
            query = {"phase": phase, "as_of_date": "2026-12-25"}
            basis = client.get(f"{identity}/ledger", params=query).json()["data"][
                "ledger_revision"
            ]
            history = client.get(
                f"{identity}/history",
                params={
                    **query,
                    "start_date": "2026-12-22",
                    "end_date": f"2026-12-{day}",
                    "data_version_ids": ["lake:eq_bar_daily:gen-1"],
                    "ledger_hash": basis["ledger_hash"],
                    "ledger_event_count": basis["event_count"],
                },
            )
            assert history.status_code == 200, history.text
            result = history.json()["data"]
            assert result["ledger_revision"] == basis
            assert result["points"][-1]["total_value"] == total
        _check_pre_open_ledger_and_summary(client, identity)
    working = preview("PRE_OPEN", "working")
    assert working["can_reverse"]
    assert working["before_cash_available"] == "1800.00"
    before = preview("PRE_OPEN")
    assert not before["can_reverse"]
    assert before["before_cash_available"] == "1000.00"
    current = preview("POST_CLOSE")
    assert current["can_reverse"]
    assert current["cash_delta"] == "-800.00"
    assert (
        current["ledger_hash"] == read("POST_CLOSE")["ledger_revision"]["ledger_hash"]
    )
    assert cash("other", "deposit", "2026-12-25", "50").status_code == 201

    def reverse(revision: str):
        return client.post(
            f"{account}/reversals",
            headers={"Idempotency-Key": "undo"},
            json={
                "reverses_event_id": event["event_id"],
                "trade_date": "2026-12-25",
                "settlement_date": "2026-12-25",
                "actor": "user",
                "note": "duplicate",
                "expected_ledger_hash": revision,
            },
        )

    assert reverse(current["ledger_hash"]).status_code == 409
    assert read("POST_CLOSE")["snapshot"]["cash"]["total"] == "1850.00"
    updated = preview("POST_CLOSE")["ledger_hash"]
    assert reverse(updated).json()["data"]["status"] == "created"
    assert reverse(updated).json()["data"]["status"] == "replayed"
    final = read("POST_CLOSE")
    assert final["snapshot"]["cash"]["total"] == "1050.00"
    assert final["ledger_revision"]["event_count"] == 4

    # Recorded after both historical cutoffs, but economically backdated.
    clock.now.return_value = datetime(2026, 12, 26, 3, tzinfo=UTC)
    backfill = cash("backfill", "deposit", "2026-12-24", "60")
    assert backfill.status_code == 201
    late = backfill.json()["data"]["event"]["event_id"]
    for phase, amount in (("PRE_OPEN", "1000.00"), ("POST_CLOSE", "1050.00")):
        historical_preview = preview(phase, target=late)
        assert historical_preview["before_cash_available"] == amount
        assert not historical_preview["can_reverse"]
    assert preview("PRE_OPEN", "working", late)["before_cash_available"] == "1110.00"
    for identity in (account, f"{root}/ALL_MANUAL"):
        for phase, total in (("PRE_OPEN", "1000.00"), ("POST_CLOSE", "1050.00")):
            params = {"phase": phase, "ledger_view": "historical"}
            historical = client.get(
                f"{identity}/ledger", params={**params, "as_of_date": "2026-12-25"}
            ).json()["data"]
            assert historical["snapshot"]["cash"]["total"] == total
            assert historical["ledger_revision"]["event_count"] == 5
            metrics = client.get(
                f"{identity}/performance-summary",
                params={**params, "end_date": "2026-12-25"},
            ).json()["data"]
            assert metrics["conservation"]["ending_equity"] == total
            assert (
                metrics["ledger_hash"] == historical["ledger_revision"]["ledger_hash"]
            )
    assert read("POST_CLOSE")["snapshot"]["cash"]["total"] == "1110.00"


@pytest.mark.integration
def test_reversing_external_cash_does_not_create_investment_returns(
    phase3_client: tuple[TestClient, list[date]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = phase3_client
    root = "/api/v1/portfolio/accounts"
    account = f"{root}/flows"
    clock = Mock(wraps=datetime)
    monkeypatch.setattr("ditto_apps.registry.manual_attachments.datetime", clock)
    assert (
        client.post(
            root,
            json={
                "account_id": "flows",
                "name": "cash only",
                "opened_at": "2026-12-22T08:00:00+08:00",
            },
        ).status_code
        == 201
    )

    def post(day: int, amount: str, kind: str) -> str:
        clock.now.return_value = datetime(2026, 12, day, 6, tzinfo=UTC)
        response = client.post(
            f"{account}/events",
            headers={"Idempotency-Key": f"cash-{day}"},
            json={
                "event_type": kind,
                "actor": "user",
                "trade_date": f"2026-12-{day}",
                "settlement_date": f"2026-12-{day}",
                "gross_amount": amount,
                "flow_position": "end_of_day" if kind == "deposit" else None,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["data"]["event"]["event_id"]

    post(22, "1000", "opening_cash")
    target = post(23, "800", "deposit")
    post(24, "200", "deposit")
    clock.now.return_value = datetime(2026, 12, 25, 6, tzinfo=UTC)
    revision = client.get(
        f"{account}/ledger", params={"as_of_date": "2026-12-25"}
    ).json()["data"]["ledger_revision"]
    undo = client.post(
        f"{account}/reversals",
        headers={"Idempotency-Key": "undo-a"},
        json={
            "actor": "user",
            "trade_date": "2026-12-25",
            "settlement_date": "2026-12-25",
            "note": "duplicate",
            "reverses_event_id": target,
            "expected_ledger_hash": revision["ledger_hash"],
        },
    )
    assert undo.status_code == 201, undo.text
    for identity in (account, f"{root}/ALL_MANUAL"):
        for end_day in (24, 25):
            end = f"2026-12-{end_day}"
            params = {"as_of_date": end, "phase": "POST_CLOSE"}
            basis = client.get(
                f"{identity}/ledger", params={**params, "ledger_view": "historical"}
            ).json()["data"]["ledger_revision"]
            history = client.get(
                f"{identity}/history",
                params={
                    **params,
                    "start_date": "2026-12-22",
                    "end_date": end,
                    "data_version_ids": ["lake:eq_bar_daily:gen-1"],
                    "ledger_hash": basis["ledger_hash"],
                    "ledger_event_count": basis["event_count"],
                },
            )
            assert history.status_code == 200, history.text
            points = history.json()["data"]["points"]
            assert [Decimal(p["external_flow"]) for p in points] == [
                1000,
                800,
                200,
                -800,
            ][: end_day - 21]
            assert [Decimal(p["total_value"]) for p in points] == [
                1000,
                1800,
                2000,
                1200,
            ][: end_day - 21]
            assert all(
                Decimal(p["period_return"]) == 0
                and Decimal(p["cumulative_return"]) == 0
                for p in points[1:]
            )
            for start_day in (22, 24):
                response = client.get(
                    f"{identity}/performance-summary",
                    params={
                        "start_date": f"2026-12-{start_day}",
                        "end_date": end,
                        "ledger_view": "historical",
                    },
                )
                assert response.status_code == 200, response.text
                result = response.json()["data"]
                assert result["conservation"]["is_reconciled"]
                assert result["twr_rate"] == 0.0
                assert result["mwr_xirr_rate"] == pytest.approx(0, abs=1e-7)

                if end_day == 25:
                    review = client.get(
                        "/api/v1/portfolio/reviews/cockpit",
                        params={
                            "account_id": identity.rsplit("/", 1)[1],
                            "start_date": f"2026-12-{start_day}",
                            "end_date": end,
                        },
                    )
                    assert review.status_code == 200, review.text
                    cockpit = review.json()["data"]
                    assert cockpit["twr_rate"] == pytest.approx(0, abs=1e-9)
                    cash = cockpit["cash_identity"]
                    assert cash["reconciles"]
                    assert cash["net_external_inflow"] == (
                        1200 if start_day == 22 else -600
                    )
                    assert cash["net_pnl_after_fees"] == 0


@pytest.mark.integration
def test_legal_backfill_preserves_journal_order_in_consolidated_review(
    phase3_client: tuple[TestClient, list[date]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = phase3_client
    root = "/api/v1/portfolio/accounts"
    account = f"{root}/flows"
    clock = Mock(wraps=datetime)
    monkeypatch.setattr("ditto_apps.registry.manual_attachments.datetime", clock)
    assert (
        client.post(
            root,
            json={
                "account_id": "flows",
                "name": "cash only",
                "opened_at": "2026-12-22T08:00:00+08:00",
            },
        ).status_code
        == 201
    )

    def post(day: int, amount: str, kind: str) -> str:
        clock.now.return_value = datetime(2026, 12, 24, 6, tzinfo=UTC)
        response = client.post(
            f"{account}/events",
            headers={"Idempotency-Key": f"cash-{day}-{kind}"},
            json={
                "event_type": kind,
                "actor": "user",
                "trade_date": f"2026-12-{day}",
                "settlement_date": f"2026-12-{day}",
                "gross_amount": amount,
                "flow_position": "end_of_day" if kind == "deposit" else None,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["data"]["event"]["event_id"]

    post(22, "1000", "opening_cash")
    post(24, "800", "withdrawal")
    post(24, "800", "deposit")
    post(23, "800", "withdrawal")
    for identity in ("flows", "ALL_MANUAL"):
        window = {"start_date": "2026-12-22", "end_date": "2026-12-24"}
        ledger = client.get(
            f"{root}/{identity}/ledger",
            params={
                "as_of_date": window["end_date"],
                "phase": "POST_CLOSE",
                "ledger_view": "historical",
            },
        )
        assert ledger.status_code == 200, ledger.text
        assert Decimal(ledger.json()["data"]["snapshot"]["cash"]["total"]) == 200
        perf = client.get(
            f"{root}/{identity}/performance-summary",
            params={**window, "ledger_view": "historical"},
        )
        assert perf.status_code == 200, perf.text
        assert Decimal(perf.json()["data"]["conservation"]["ending_equity"]) == 200
        response = client.get(
            "/api/v1/portfolio/reviews/cockpit",
            params={**window, "account_id": identity},
        )
        assert response.status_code == 200, response.text
        summary = response.json()["data"]["cash_identity"]
        assert summary["ending_equity"] == summary["net_external_inflow"] == 200
        assert summary["reconciles"]
        assert summary["net_pnl_after_fees"] == 0
        prior = {**window, "end_date": "2026-12-23"}
        historical = client.get(
            f"{root}/{identity}/performance-summary",
            params={**prior, "ledger_view": "historical"},
        )
        assert historical.status_code == 200, historical.text
        assert Decimal(historical.json()["data"]["conservation"]["ending_equity"]) == 0
        review = client.get(
            "/api/v1/portfolio/reviews/cockpit",
            params={**prior, "account_id": identity},
        )
        assert review.status_code == 200, review.text
        assert review.json()["data"]["cash_identity"]["ending_equity"] == 200
        assert review.json()["read_semantics"] == "latest_available"


@pytest.mark.pit
def test_technical_analysis_rejects_replaced_publication_on_a_fresh_http_read(
    phase3_client: tuple[TestClient, list[date]],
    tmp_path: Path,
) -> None:
    client, days = phase3_client
    endpoint = "/api/v1/instruments/1/technical-analysis"
    body = {
        "instrument_name": "Stock1",
        "ticker": "600001.SH",
        "as_of_date": days[-1].isoformat(),
        "phase": "PRE_OPEN",
        "spec": {
            "spec_id": "technical-core",
            "spec_version": "1",
            "timeframes": ["daily"],
        },
    }

    first = client.post(endpoint, json=body)
    assert first.status_code == 200, first.text
    old = first.json()["data"]
    previous = old["source_snapshot_ids"]
    assert len(previous) == 1
    assert previous[0].startswith("lake:eq_bar_daily:gen-")
    pinned = {**body, "source_snapshot_ids": previous}
    assert client.post(endpoint, json=pinned).json()["data"] == old

    state = tmp_path / "state_root"
    root = state / "lake"
    bars = LakePartitionReader(root).read_partition("eq_bar_daily", "2025")
    affected = (pl.col("instrument_id") == 1) & (pl.col("trade_date") == days[-2])
    corrected = bars.with_columns(
        pl.when(affected)
        .then(pl.col("close") * 1.1)
        .otherwise(pl.col("close"))
        .alias("close"),
        pl.when(affected)
        .then(pl.col("high") * 1.1)
        .otherwise(pl.col("high"))
        .alias("high"),
    )
    writer = LakePartitionWriter(lake_root=root, catalog_store=LakeCatalogStore(state))
    receipt = writer.write_partition("eq_bar_daily", corrected, partition_key="2025")
    stale = client.post(endpoint, json=pinned)
    assert stale.status_code == 422, stale.text
    assert "TECHNICAL_ANALYSIS_INVALID" in stale.text
    assert "readings" not in stale.text
    current = client.post(endpoint, json={**body, "source_snapshot_ids": []})
    assert current.status_code == 200, current.text
    new = current.json()["data"]
    assert new["source_snapshot_ids"] == [
        f"lake:eq_bar_daily:gen-{receipt.lake_generation_id}"
    ]
    assert new["readings"] != old["readings"]
    assert new["as_of"] == old["as_of"]
    assert new["last_visible_bar_at"] == old["last_visible_bar_at"]
    assert new["last_visible_bar_at"].startswith(days[-2].isoformat())
