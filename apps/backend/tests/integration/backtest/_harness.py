"""Stateless in-process 5-block ASGI harness for backtest integration tests."""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any, Literal

import httpx
import polars as pl
import pytest
from apps.backend.tests.fixtures.fresh_runtime import create_fresh_runtime
from apps.backend.tests.fixtures.lake_v2_seed import (
    InstrumentRegistration,
    default_etf_reference_rows,
    publish_staged_history,
    register_fixture_instrument,
    reset_fixture_lake_dataset,
    stage_fixture_dataset,
)
from dishka.integrations.fastapi import setup_dishka
from ditto_apps.api.routes import backtest_run_routes
from ditto_apps.jobs.flows.backtest import execute_workbench_backtest
from ditto_apps.middleware import configure_exception_handlers
from ditto_apps.openapi_contract import register_application_routes
from ditto_apps.registry.container import (
    make_app_container,
    make_async_app_container,
)
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.universe_store import UniverseWriter
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.store import StrategySpecStorePort
from fastapi import FastAPI

_ISOLATED_OBSERVABILITY_CONFIG = """\
LOG_LEVEL=WARNING
LOG_FORMAT=console
LOG_TO_CONSOLE=false
LOG_TO_FILE=false
TRACING_ENABLED=false
TRACING_EXPORTER=none
METRICS_ENABLED=false
METRICS_EXPORTER=none
"""


class BacktestAsgiEnv:
    """Isolated Lake v2 + 3-SQLite + FastAPI ASGI runtime for 5-block tests."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path
        self.state = tmp_path / "state"
        self.config = tmp_path / "config"
        self.cache = tmp_path / "cache"
        self.logs = tmp_path / "logs"
        self._monkeypatch = monkeypatch
        self._pending_flows: list[asyncio.Future[Any]] = []

        for directory in (self.state, self.config, self.cache, self.logs):
            directory.mkdir(parents=True, exist_ok=True)
        obs_file = self.config / "config" / "testing" / "observability.env"
        obs_file.parent.mkdir(parents=True, exist_ok=True)
        obs_file.write_text(_ISOLATED_OBSERVABILITY_CONFIG, encoding="utf-8")

        fake_sha = "a" * 40
        env_values = {
            "ENVIRONMENT": "testing",
            "DITTO_ENVIRONMENT": "testing",
            "DITTO_CONFIG_ROOT": str(self.config),
            "DITTO_STATE_ROOT": str(self.state),
            "DITTO_CACHE_ROOT": str(self.cache),
            "DITTO_LOG_DIR": str(self.logs),
            "DITTO_WORKSTATION_SQLITE_PATH": str(
                self.state / "workstation/workstation.sqlite"
            ),
            "DITTO_GIT_SHA": fake_sha,
            "DITTO_RESEARCH_CODE_VERSION": fake_sha,
            "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": hashlib.sha256(
                b"asgi-integration-test"
            ).hexdigest(),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
            "OTEL_SDK_DISABLED": "true",
        }
        for key, value in env_values.items():
            monkeypatch.setenv(key, value)
        monkeypatch.delenv("SQLITE_PATH", raising=False)

        create_fresh_runtime(self.state)
        self._seed_base_runtime()

    def _seed_base_runtime(self) -> None:
        reset_fixture_lake_dataset(self.state, "etf_bar_daily")
        reset_fixture_lake_dataset(self.state, "etf_nav_daily")
        reset_fixture_lake_dataset(self.state, "idx_bar_daily")
        today = datetime.now(UTC).date().isoformat()
        self.retain_empty_dividends(("1990-01-01", today), "etf_dividend")
        self.register_instrument(
            2_001_001,
            InstrumentRegistration(
                source_ticker="510300.SH",
                ticker="510300",
                name="沪深300ETF-固定样例",
                exchange="SSE",
                asset_class="etf",
                list_date="2012-05-28",
            ),
        )
        self.register_instrument(
            2_001_002,
            InstrumentRegistration(
                source_ticker="510500.SH",
                ticker="510500",
                name="中证500ETF-固定样例",
                exchange="SSE",
                asset_class="etf",
                list_date="2013-03-15",
            ),
        )
        self.register_instrument(
            3_000_001,
            InstrumentRegistration(
                source_ticker="000300.SH",
                ticker="000300",
                name="沪深300-历史验收",
                exchange="SSE",
                asset_class="index",
                list_date="2005-04-08",
            ),
        )
        self.retain_payload(
            "etf_reference",
            default_etf_reference_rows(("510300.SH", "510500.SH")),
            period=(today, today),
            source="config",
        )

    def register_instrument(
        self,
        instrument_id: int,
        registration: InstrumentRegistration,
        *,
        etf_category: str | None = None,
        settlement_cycle: int | None = None,
        limit_pct: float | None = None,
    ) -> None:
        register_fixture_instrument(
            self.state,
            instrument_id,
            registration,
            etf_category=etf_category,
            settlement_cycle=settlement_cycle,
            limit_pct=limit_pct,
        )

    def create_universe(
        self,
        universe_id: str,
        name: str,
        constituents: Sequence[Mapping[str, Any]],
        *,
        description: str = "",
    ) -> None:
        pool = SQLitePool(str(self.state / "workstation/workstation.sqlite"))
        client = SQLiteClient(pool)
        try:
            writer = UniverseWriter(client, DataCache())
            writer.create_universe(universe_id, name, description=description)
            writer.add_constituents(universe_id, [dict(row) for row in constituents])
        finally:
            pool.close_all()

    def retain_payload(
        self,
        dataset: str,
        frame: pl.DataFrame,
        *,
        period: tuple[str, str] = ("2014-01-01", "2014-12-31"),
        source: str = "tushare",
        factor_observation_time: time = time(hour=9),
    ) -> None:
        _ = (source, factor_observation_time)
        stage_fixture_dataset(self.state, dataset, frame, period=period)

    def retain_empty_dividends(
        self, period: tuple[str, str], dataset: str = "dividend"
    ) -> None:
        self.retain_payload(
            dataset,
            pl.DataFrame(
                schema={
                    "source_ticker": pl.String,
                    "knowledge_date": pl.Date,
                    "div_proc": pl.String,
                    "record_date": pl.Date,
                    "ex_dividend_date": pl.Date,
                    "pay_date": pl.Date,
                    "implementation_date": pl.Date,
                    "gross_dividend_per_share": pl.Float64,
                    "stock_dividend_ratio": pl.Float64,
                }
            ),
            period=("1990-01-01", period[1]),
        )

    def save_strategy_spec(self, spec: StrategySpec) -> None:
        """Persist one 5-block StrategySpec directly into workstation.sqlite."""
        container = make_app_container()
        try:
            container.get(StrategySpecStorePort).save(spec)
        finally:
            container.close()

    def publish_lake_history(
        self,
        *,
        asset_class: Literal["stock", "etf"],
        member_ids: Sequence[int],
        start: str,
        end: str,
    ) -> str:
        """Publish staged fixture frames into Lake v2 Parquet tables + watermarks."""
        start_d = date.fromisoformat(start)
        end_d = date.fromisoformat(end)
        store = ReferenceStore(self.state)
        open_days = store.list_trading_days(start_d, end_d)
        if not open_days:
            raise ValueError(f"missing retained calendar for {start}..{end}")
        return publish_staged_history(
            self.state,
            asset_class=asset_class,
            member_ids=list(member_ids),
            start_d=start_d,
            end_d=end_d,
            open_days=open_days,
        )

    @asynccontextmanager
    async def client(self) -> AsyncGenerator[httpx.AsyncClient]:
        """Yield an ASGI AsyncClient wired to a fresh Dishka container."""
        app = FastAPI()
        container = make_async_app_container()
        setup_dishka(container=container, app=app)
        register_application_routes(app, include_debug=False)
        configure_exception_handlers(app)

        loop = asyncio.get_running_loop()

        def _start_job(run_id: str) -> None:
            fut = loop.run_in_executor(None, execute_workbench_backtest, run_id)
            self._pending_flows.append(fut)

        def _tracked_submit(run_id: str) -> None:
            loop.call_soon_threadsafe(_start_job, run_id)

        self._monkeypatch.setattr(
            backtest_run_routes, "submit_backtest_flow", _tracked_submit
        )

        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                headers={"X-Ditto-API-Contract-Version": "v1"},
            ) as async_client:
                yield async_client
        finally:
            try:
                await self.wait_pending()
            finally:
                await container.close()

    async def wait_pending(self) -> None:
        if not self._pending_flows:
            return
        pending, self._pending_flows = self._pending_flows, []
        await asyncio.gather(*pending)

    async def submit_and_wait(
        self,
        client: httpx.AsyncClient,
        payload: dict[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        """POST /api/v1/backtests/runs, await background flow, and assert completed."""
        resp = await client.post(
            "/api/v1/backtests/runs", json=payload, headers=dict(headers or {})
        )
        assert resp.status_code == 202, resp.text
        run_id = str(resp.json()["data"]["run_id"])
        await self.wait_pending()
        status_resp = await client.get(f"/api/v1/backtests/runs/{run_id}")
        assert status_resp.status_code == 200, status_resp.text
        assert status_resp.json()["data"]["status"] == "completed", status_resp.text
        return run_id


def assert_env_isolated() -> None:
    """Guardrail confirming test state never targets production data directories."""
    assert os.environ.get("ENVIRONMENT") == "testing"
