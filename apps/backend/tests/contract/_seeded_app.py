"""Isolated read-only seeded ASGI fixture app for OpenAPI contract conformance.

Seeds a tiny deterministic Tier 1 Lake v2 Parquet + Tier 2 SQLite runtime under
pytest's ``tmp_path_factory``, wires the real Dishka async container with external
network sources disabled, and tracks SQLite row counts to verify zero write
side-effects leak during contract fuzzing.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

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
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.jobs.scheduler import EmbeddedWaveScheduler, SchedulerOptions
from ditto_apps.openapi_contract import (
    canonical_openapi_bytes,
    create_openapi_app,
)
from ditto_apps.registry.container import _get_base_providers
from ditto_apps.registry.runtime_handles import RuntimeDatabaseHandles
from ditto_data.live import EldtxExQuote, LiveMarketOverviewService
from ditto_data.services.universe_store import UniverseWriter
from ditto_data.sources.binance import BinanceTicker24hr
from ditto_data.sources.cnbc import CnbcQuoteItem
from ditto_data.sources.yahoo import YahooQuoteSnapshot
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import (
    DataCache,
    Environment,
    ObservabilitySettings,
    Settings,
    SQLiteClient,
    SQLitePool,
    SystemSettings,
)
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import SQLiteStrategySpecStore
from fastapi import FastAPI
from starlette_testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[4]
CANONICAL_OPENAPI_PATH = REPO_ROOT / "contracts" / "openapi" / "v1.json"

SEEDED_ETF_ID = 2_001_001
SEEDED_STOCK_ID = 1_001_001
SEEDED_INDEX_ID = 3_000_001
SEEDED_UNIVERSE_ID = "conformance_core_pool"
SEEDED_STRATEGY_ID = "seed_etf_industry_rotation"
SEEDED_START = date(2024, 1, 2)
SEEDED_END = date(2024, 1, 15)

_ISOLATED_OBSERVABILITY_CONFIG = """\
LOG_LEVEL=ERROR
LOG_FORMAT=console
LOG_TO_CONSOLE=false
LOG_TO_FILE=false
TRACING_ENABLED=false
TRACING_EXPORTER=none
METRICS_ENABLED=false
METRICS_EXPORTER=none
"""


def load_canonical_openapi() -> dict[str, Any]:
    """Load the committed canonical OpenAPI v1 schema document."""
    return cast(
        "dict[str, Any]",
        json.loads(CANONICAL_OPENAPI_PATH.read_text(encoding="utf-8")),
    )


def assert_v1_validation_error_envelope(response: Any) -> None:
    """Assert Ditto's canonical RFC 9457-compatible HTTP 422 validation envelope."""
    assert response.status_code == 422
    payload = cast("dict[str, object]", response.json())
    assert payload["success"] is False
    assert payload["status_code"] == 422
    assert payload["error"] == "VALIDATION_ERROR"
    assert payload["error_code"] == "VALIDATION_ERROR"
    assert isinstance(payload["detail"], str)
    assert payload["detail"]
    errors = payload.get("errors")
    assert isinstance(errors, list)
    assert len(errors) >= 1
    for item in errors:
        assert isinstance(item, dict)
        pointer = item.get("pointer")
        assert isinstance(pointer, str)
        assert pointer
        assert isinstance(item.get("code"), str)
        assert item["code"]
        assert isinstance(item.get("detail"), str)
        assert item["detail"]
    assert isinstance(payload["timestamp"], str)
    datetime.fromisoformat(payload["timestamp"])
    headers_lower = {k.lower(): v for k, v in response.headers.items()}
    assert headers_lower.get("x-request-id")
    assert headers_lower.get("x-trace-id")


@dataclass(frozen=True, slots=True)
class SeededContractEnv:
    """Running in-process seeded ASGI client plus DB mutation detector."""

    client: TestClient
    state_root: Path
    baseline_db_counts: dict[str, dict[str, int]]

    def snapshot_db_counts(self) -> dict[str, dict[str, int]]:
        """Capture row counts for every user table across all isolated SQLite DBs."""
        return _snapshot_sqlite_row_counts(self.state_root)


def _snapshot_sqlite_row_counts(state_root: Path) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {}
    for db_path in sorted(state_root.rglob("*.sqlite")):
        rel = db_path.relative_to(state_root).as_posix()
        table_counts: dict[str, int] = {}
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            tables = [
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY name"
                ).fetchall()
            ]
            for table in tables:
                quoted = table.replace('"', '""')
                row = conn.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()
                table_counts[table] = int(row[0]) if row is not None else 0
        finally:
            conn.close()
        counts[rel] = table_counts
    return counts


def _synthetic_daily_bars(
    tickers: tuple[str, ...],
    days: list[date],
) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": 10.0 + idx * 0.05,
                "high": 10.15 + idx * 0.05,
                "low": 9.90 + idx * 0.05,
                "close": 10.05 + idx * 0.05,
                "pre_close": 10.0 + max(idx - 1, 0) * 0.05,
                "volume": 5_000_000.0,
                "amount": 50_000_000.0,
            }
            for ticker in tickers
            for idx, day in enumerate(days)
        ]
    )


def _seed_isolated_runtime(state: Path) -> None:
    """Seed minimal Lake v2 Parquet + SQLite records for read-only conformance."""
    create_fresh_runtime(state)
    reset_fixture_lake_dataset(state, "etf_bar_daily")
    reset_fixture_lake_dataset(state, "eq_bar_daily")
    reset_fixture_lake_dataset(state, "idx_bar_daily")

    register_fixture_instrument(
        state,
        SEEDED_ETF_ID,
        InstrumentRegistration(
            source_ticker="510300.SH",
            ticker="510300",
            name="沪深300ETF-契约样例",
            exchange="SSE",
            asset_class="etf",
            list_date="2012-05-28",
        ),
    )
    register_fixture_instrument(
        state,
        SEEDED_STOCK_ID,
        InstrumentRegistration(
            source_ticker="000001.SZ",
            ticker="000001",
            name="平安银行-契约样例",
            exchange="SZSE",
            asset_class="stock",
            list_date="1991-04-03",
        ),
    )
    register_fixture_instrument(
        state,
        SEEDED_INDEX_ID,
        InstrumentRegistration(
            source_ticker="000300.SH",
            ticker="000300",
            name="沪深300-契约样例",
            exchange="SSE",
            asset_class="index",
            list_date="2005-04-08",
        ),
    )

    today_iso = datetime.now(UTC).date().isoformat()
    stage_fixture_dataset(
        state,
        "etf_reference",
        default_etf_reference_rows(("510300.SH",)),
        period=(today_iso, today_iso),
    )

    all_dates = pl.date_range(SEEDED_START, SEEDED_END, eager=True)
    open_days = [day for day in all_dates if day.weekday() < 5]
    period = (SEEDED_START.isoformat(), SEEDED_END.isoformat())
    stage_fixture_dataset(
        state,
        "calendar",
        pl.DataFrame({"trade_date": all_dates, "is_open": all_dates.dt.weekday() <= 5}),
        period=period,
    )
    stage_fixture_dataset(
        state,
        "etf_daily",
        _synthetic_daily_bars(("510300.SH",), open_days),
        period=period,
    )
    stage_fixture_dataset(
        state,
        "stock_daily",
        _synthetic_daily_bars(("000001.SZ",), open_days),
        period=period,
    )
    stage_fixture_dataset(
        state,
        "index_daily",
        _synthetic_daily_bars(("000300.SH",), open_days),
        period=period,
    )
    publish_staged_history(
        state,
        asset_class="etf",
        member_ids=[SEEDED_ETF_ID],
        start_d=SEEDED_START,
        end_d=SEEDED_END,
        open_days=open_days,
    )
    publish_staged_history(
        state,
        asset_class="stock",
        member_ids=[SEEDED_STOCK_ID],
        start_d=SEEDED_START,
        end_d=SEEDED_END,
        open_days=open_days,
    )

    pool = SQLitePool(str(state / "workstation" / "workstation.sqlite"))
    try:
        client = SQLiteClient(pool)
        writer = UniverseWriter(client, DataCache())
        writer.create_universe(
            SEEDED_UNIVERSE_ID,
            "OpenAPI 契约只读种子池",
            description="Minimal isolated pool for Schemathesis conformance checks",
        )
        writer.add_constituents(
            SEEDED_UNIVERSE_ID,
            [
                {
                    "instrument_id": SEEDED_ETF_ID,
                    "effective_from": SEEDED_START.isoformat(),
                    "source": "synthetic",
                },
                {
                    "instrument_id": SEEDED_STOCK_ID,
                    "effective_from": SEEDED_START.isoformat(),
                    "source": "synthetic",
                },
            ],
        )
        seeded_now = datetime(2024, 1, 2, 0, 0, tzinfo=UTC)
        SQLiteStrategySpecStore(pool).save(
            StrategySpec(
                strategy_id=SEEDED_STRATEGY_ID,
                version=1,
                name="ETF 行业轮动-契约样例",
                description="Seeded 5-block strategy for OpenAPI conformance.",
                universe=UniverseMaskBlock(
                    asset_class="etf",
                    exclude_st=False,
                    exclude_suspended=True,
                    min_listing_days=0,
                    exclude_one_word_limit=False,
                    min_adv_20d=0.0,
                ),
                alpha=AlphaRankingBlock(
                    factors=(
                        AlphaFactorTerm(
                            name="mom_5d",
                            expression="ts_slope(etf.close, 5)",
                            weight=1.0,
                            direction="desc",
                        ),
                    ),
                    holding_period=5,
                    top_k=1,
                ),
                regime=RegimeExitBlock(),
                allocation=AllocationRebalanceBlock(
                    allocation_method="equal_weight",
                    rebalance_freq="weekly",
                    enter_rank=1,
                    exit_rank=2,
                ),
                execution=ExecutionAssumptionsBlock(),
                state="active",
                created_at=seeded_now,
                updated_at=seeded_now,
            )
        )
    finally:
        pool.close_all()


def _build_offline_live_overview_provider(fixed_now: datetime) -> Provider:
    """Provide deterministic zero-network Tier 2 live quotes for contract fuzzing."""

    class _OfflineBinance:
        async def afetch_24hr_tickers(
            self, symbols: Any = None
        ) -> list[BinanceTicker24hr]:
            del symbols
            return [
                BinanceTicker24hr(
                    "BTCUSDT",
                    42500.0,
                    500.0,
                    0.0119,
                    43000.0,
                    41900.0,
                    42000.0,
                    1000.0,
                    4.25e7,
                    fixed_now,
                ),
                BinanceTicker24hr(
                    "ETHUSDT",
                    2520.0,
                    20.0,
                    0.0080,
                    2550.0,
                    2490.0,
                    2500.0,
                    5000.0,
                    1.26e7,
                    fixed_now,
                ),
                BinanceTicker24hr(
                    "SOLUSDT",
                    96.5,
                    -1.5,
                    -0.0153,
                    99.0,
                    95.0,
                    98.0,
                    20000.0,
                    1.93e6,
                    fixed_now,
                ),
            ]

    class _OfflineCnbc:
        async def afetch_batch_quotes(self, symbols: Any) -> list[CnbcQuoteItem]:
            del symbols
            ts = fixed_now.isoformat()
            return [
                CnbcQuoteItem(
                    "US2Y",
                    "US 2Y",
                    0.0420,
                    True,
                    0.0002,
                    0.0048,
                    0.0422,
                    0.0418,
                    0.0418,
                    fixed_now,
                    ts,
                    True,
                    "REG_MKT",
                    "USD",
                ),
                CnbcQuoteItem(
                    "US10Y",
                    "US 10Y",
                    0.0405,
                    True,
                    0.0001,
                    0.0025,
                    0.0408,
                    0.0402,
                    0.0404,
                    fixed_now,
                    ts,
                    True,
                    "REG_MKT",
                    "USD",
                ),
                CnbcQuoteItem(
                    ".DXY",
                    "DXY",
                    102.4,
                    False,
                    -0.2,
                    -0.0019,
                    102.8,
                    102.1,
                    102.6,
                    fixed_now,
                    ts,
                    True,
                    "REG_MKT",
                    "USD",
                ),
            ]

    class _OfflineEldtx:
        async def afetch_quotes(
            self, alias_codes: Any, *, timeout_seconds: float = 1.5
        ) -> dict[str, EldtxExQuote]:
            del alias_codes, timeout_seconds
            return {}

    class _OfflineYahoo:
        async def afetch_quote(self, symbol: str) -> YahooQuoteSnapshot | None:
            del symbol
            return None

    class _OfflineLiveOverviewProvider(Provider):
        scope = Scope.APP

        @provide(override=True)
        def live_market_overview_service(
            self, reference_store: ReferenceReaderPort
        ) -> LiveMarketOverviewService:
            return LiveMarketOverviewService(
                reference_store=reference_store,
                binance_client=_OfflineBinance(),
                cnbc_client=_OfflineCnbc(),
                yahoo_client=_OfflineYahoo(),
                eltdx_client=_OfflineEldtx(),
                clock=lambda: fixed_now,
            )

    return _OfflineLiveOverviewProvider()


def open_seeded_contract_env(root: Path) -> Iterator[SeededContractEnv]:
    """Build and yield an isolated seeded ASGI contract environment."""
    state = root / "state"
    config = root / "config"
    cache = root / "cache"
    logs = root / "logs"
    for directory in (state, config, cache, logs):
        directory.mkdir(parents=True, exist_ok=True)
    obs_file = config / "config" / "testing" / "observability.env"
    obs_file.parent.mkdir(parents=True, exist_ok=True)
    obs_file.write_text(_ISOLATED_OBSERVABILITY_CONFIG, encoding="utf-8")

    monkeypatch = pytest.MonkeyPatch()
    fake_sha = "a" * 40
    env_values = {
        "ENVIRONMENT": "testing",
        "DITTO_ENVIRONMENT": "testing",
        "DITTO_CONFIG_ROOT": str(config),
        "DITTO_STATE_ROOT": str(state),
        "DITTO_CACHE_ROOT": str(cache),
        "DITTO_LOG_DIR": str(logs),
        "DITTO_WORKSTATION_SQLITE_PATH": str(
            state / "workstation" / "workstation.sqlite"
        ),
        "DITTO_GIT_SHA": fake_sha,
        "DITTO_RESEARCH_CODE_VERSION": fake_sha,
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": hashlib.sha256(
            b"openapi-conformance-fixture"
        ).hexdigest(),
        "TUSHARE_HTTP_BASE_URL": "http://127.0.0.1:9/disabled",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "OTEL_SDK_DISABLED": "true",
    }
    for key, value in env_values.items():
        monkeypatch.setenv(key, value)
    for secret_key in (
        "TUSHARE_TOKEN",
        "FRED_API_KEY",
        "FUYAO_API_KEY",
        "DITTO_DATA_TWELVEDATA_API_KEY",
        "TWELVEDATA_API_KEY",
    ):
        monkeypatch.delenv(secret_key, raising=False)

    try:
        _seed_isolated_runtime(state)

        canonical_schema = load_canonical_openapi()
        fixed_now = datetime(2024, 1, 15, 14, 30, tzinfo=UTC)
        container = make_async_container(
            *_get_base_providers(),
            _build_offline_live_overview_provider(fixed_now),
        )

        @asynccontextmanager
        async def _lifespan(target_app: FastAPI) -> AsyncGenerator[None]:
            handles = await container.get(RuntimeDatabaseHandles)
            scheduler = EmbeddedWaveScheduler(
                state_root=state,
                catchup_probe=handles.catchup_probe,
                alert_manager=handles.alert_manager,
                options=SchedulerOptions(
                    auto_catchup=False,
                    run_in_subprocess=False,
                ),
            )
            scheduler.start()
            target_app.state.runtime_handles = handles
            target_app.state.wave_scheduler = scheduler
            try:
                yield
            finally:
                scheduler.shutdown(wait=False)
                target_app.state.wave_scheduler = None
                target_app.state.runtime_handles = None
                await container.close()

        app = create_openapi_app(include_debug=False)
        app.router.lifespan_context = _lifespan
        setup_dishka(container=container, app=app)
        app.state.runtime_paths = RuntimePaths(
            config_root=config,
            state_root=state,
            cache_root=cache,
        )
        app.state.runtime_initialized = True
        app.state.build_metadata = BuildMetadata(
            product_version="0.1.0",
            git_sha=fake_sha,
            api_contract_version="v1",
            api_contract_sha256=hashlib.sha256(
                canonical_openapi_bytes(canonical_schema)
            ).hexdigest(),
        )
        app.state.settings = Settings(
            system=SystemSettings(environment=Environment.TESTING),
            observability=ObservabilitySettings(),
        )

        with TestClient(app, raise_server_exceptions=False) as client:
            # Warm up lazy SQLite schema initializations before baselining row counts.
            for warmup_path in (
                "/api/v1/strategies",
                "/api/v1/backtests/runs",
                "/api/v1/markets/universes",
                "/api/v1/portfolio/paper/accounts",
                "/api/v1/portfolio/accounts",
                "/api/v1/research/judgments",
                "/api/v1/portfolio/reviews",
                "/api/v1/markets/next-day-plans",
                "/api/v1/strategies",
                "/api/v1/markets/screener/watched",
                "/api/v1/portfolio/signals/today?signal_date=2024-01-15",
                "/api/v1/portfolio/signals/vetoes",
                "/api/v1/portfolio/risk/overview?as_of_date=2024-01-15",
                "/api/v1/portfolio/paper/accounts/warmup/auto-follow",
            ):
                client.get(warmup_path)

            baseline = _snapshot_sqlite_row_counts(state)
            env = SeededContractEnv(
                client=client,
                state_root=state,
                baseline_db_counts=baseline,
            )
            yield env
            _assert_zero_db_mutations(env)
    finally:
        monkeypatch.undo()


def _assert_zero_db_mutations(env: SeededContractEnv) -> None:
    """Assert no SQLite table rows were inserted, deleted, or dropped."""
    current = env.snapshot_db_counts()
    baseline = env.baseline_db_counts
    assert set(current) == set(baseline)
    for db_name, current_tables in current.items():
        base_tables = baseline[db_name]
        for table, count in current_tables.items():
            expected = base_tables.get(table, 0)
            assert count == expected, (
                f"Side-effect row mutation in {db_name}:{table}: "
                f"expected {expected}, got {count}"
            )
        for table, base_count in base_tables.items():
            assert table in current_tables, (
                f"Table {db_name}:{table} (had {base_count} rows) disappeared"
            )
