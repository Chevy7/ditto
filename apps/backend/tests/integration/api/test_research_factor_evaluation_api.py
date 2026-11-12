"""Real HTTP factor evaluation run routes over the real evaluation stack.

Seeds an isolated runtime (ETF bars parquet + published derived factor
artifact with durable partitions) and exercises the production path:
real POST evaluation -> persistence -> saved-artifact GET readback,
idempotent replay, and fail-closed missing-input behavior.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.processes.research.create_factor_evaluation_run import (
    CreateFactorEvaluationRun,
)
from ditto_application.queries.evaluation import FactorEvaluationFacade
from ditto_application.queries.factor_evaluation_runs import (
    FactorEvaluationRunQueryService,
)
from ditto_application.queries.forward_return_service import ForwardReturnService
from ditto_apps.api.routes.research_factor_evaluation_routes import router
from ditto_apps.middleware import configure_exception_handlers
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_data.services.deps import MarketReaders
from ditto_data.services.market_service import MarketService
from ditto_data.storage.market.etf.bars.bars_reader import EtfBarsReader
from ditto_data.storage.market.etf.status.status_reader import EtfStatusReader
from ditto_data.storage.market.stock.adj.adj_factor_reader import (
    StockAdjFactorReader,
)
from ditto_data.storage.market.stock.bars.bars_reader import StockBarsReader
from ditto_data.storage.market.stock.status.status_reader import (
    StockStatusReader,
)
from ditto_data.storage.metadata.instrument.instrument_reader import (
    InstrumentReader,
)
from ditto_features.models.derived import (
    DerivedCheckpointRecord,
    DerivedCheckpointStatus,
    DerivedSpecRecord,
    DerivedStateRecord,
    DerivedVersionRecord,
)
from ditto_features.services import DerivedArtifactReader
from ditto_features.services.derived.artifact_persistence_service import (
    ArtifactPersistenceService,
)
from ditto_features.services.derived_catalog_service import DerivedCatalogService
from ditto_features.storage.sqlite.derived import (
    SQLiteDerivedCatalogReader,
    SQLiteDerivedCatalogWriter,
)
from ditto_features.storage.sqlite.evaluation_run_store import (
    SQLiteFactorEvaluationRunStore,
)
from ditto_platform.foundation import (
    OnDuplicate,
    ParquetStore,
    SQLiteClient,
    SQLitePool,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient

FACTOR_ID = "fx-momentum-20"
EMPTY_FACTOR_ID = "fx-empty-window"
START_DATE = "2026-01-05"
END_DATE = "2026-02-13"
N_INSTRUMENTS = 6
INSTRUMENT_IDS = [2_010_000 + index for index in range(N_INSTRUMENTS)]

_TRADING_DAYS: list[date] = []
_cursor = date(2026, 1, 5)
while len(_TRADING_DAYS) < 30:
    if _cursor.weekday() < 5:
        _TRADING_DAYS.append(_cursor)
    _cursor += timedelta(days=1)


def _close_path(instrument_index: int) -> list[float]:
    """Deterministic drift ordered by instrument rank (positive IC by design)."""
    closes: list[float] = []
    base = 3.0 + instrument_index * 0.25
    for _ in range(len(_TRADING_DAYS)):
        drift = 0.0012 * (instrument_index - N_INSTRUMENTS / 2) / 6
        previous = closes[-1] if closes else base
        closes.append(round(previous * (1 + drift), 4))
    return closes


def _bars_frame(instrument_index: int, instrument_id: int) -> pl.DataFrame:
    closes = _close_path(instrument_index)
    rows = []
    previous_close = closes[0]
    for day, close in zip(_TRADING_DAYS, closes, strict=True):
        rows.append(
            {
                "instrument_id": instrument_id,
                "trade_date": day.isoformat(),
                "open": round(previous_close, 4),
                "high": round(max(previous_close, close) * 1.004, 4),
                "low": round(min(previous_close, close) * 0.996, 4),
                "close": close,
                "pre_close": previous_close,
                "volume": 400_000 + instrument_index * 1_000,
                "amount": round(close * 400_000, 2),
                "turnover_rate": 0.4,
            },
        )
        previous_close = close
    return pl.DataFrame(rows)


def _factor_frame() -> pl.DataFrame:
    """Factor value = normalized instrument rank (predictive by construction)."""
    rows = []
    for instrument_index, instrument_id in enumerate(INSTRUMENT_IDS):
        value = (instrument_index - (N_INSTRUMENTS - 1) / 2) / ((N_INSTRUMENTS - 1) / 2)
        for day in _TRADING_DAYS:
            rows.append(
                {
                    "instrument_id": instrument_id,
                    "trade_date": day.isoformat(),
                    "value": round(value, 6),
                },
            )
    return pl.DataFrame(rows).sort(["instrument_id", "trade_date"])


def _seed_factor(
    catalog: DerivedCatalogService,
    persistence: ArtifactPersistenceService,
    *,
    with_partitions: bool,
) -> None:
    spec = DerivedSpecRecord(
        derived_id=(FACTOR_ID if with_partitions else EMPTY_FACTOR_ID),
        version=1,
        role="factor",
        materialization_profile="series",
        spec_hash="f" * 64,
        spec_json={"factor_id": FACTOR_ID, "description": "integration factor"},
        created_at="2026-02-14T00:00:00Z",
    )
    catalog.save_spec(spec)
    catalog.save_version(
        DerivedVersionRecord(
            derived_id=spec.derived_id,
            version=1,
            status="published",
            engine_version="integration-v1",
            is_online=False,
            is_primary=True,
            created_at="2026-02-14T00:00:00Z",
            updated_at=None,
        ),
    )
    frame = _factor_frame()
    catalog.save_state(
        DerivedStateRecord(
            derived_id=spec.derived_id,
            active_version=1,
            coverage_start=START_DATE,
            coverage_end=END_DATE,
            watermark=END_DATE,
            latest_run_id="fx-seed-run-1",
            latest_run_status="succeeded",
            total_rows=frame.height if with_partitions else 0,
            updated_at="2026-02-14T00:00:00Z",
        ),
    )
    if not with_partitions:
        return
    partitions = persistence.write_durable_partitions(
        spec=spec,
        time_key="trade_date",
        run_id="fx-seed-run-1",
        frame=frame,
        request_start=START_DATE,
        request_end=END_DATE,
    )
    catalog.save_checkpoints(
        tuple(
            DerivedCheckpointRecord(
                derived_id=spec.derived_id,
                version=1,
                partition_key=partition.partition_key,
                status=DerivedCheckpointStatus.COMPLETE,
                rows_written=partition.row_count,
                checksum=partition.checksum,
                error_message=None,
                started_at="2026-02-14T00:00:00Z",
                completed_at="2026-02-14T00:00:00Z",
            )
            for partition in partitions
        )
    )


@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Seed an isolated real runtime and mount the real routes over it."""
    monkeypatch.setenv("ENVIRONMENT", "testing")
    root = tmp_path / "state"
    create_fresh_runtime(root)
    sqlite_path = root / "metadata" / "metadata.sqlite"
    pool = SQLitePool(str(sqlite_path))
    client = SQLiteClient(pool)
    parquet_store = ParquetStore(
        root,
        key_columns=("instrument_id", "trade_date"),
        date_column="trade_date",
        instrument_column="instrument_id",
    )
    parquet_store.write(
        "market/etf/bars",
        pl.concat(
            [
                _bars_frame(index, instrument_id)
                for index, instrument_id in enumerate(INSTRUMENT_IDS)
            ],
        ),
        OnDuplicate.ERROR.value,
        year=2026,
    )
    catalog = DerivedCatalogService(
        catalog_reader=SQLiteDerivedCatalogReader(client),
        catalog_writer=SQLiteDerivedCatalogWriter(client),
    )
    persistence = ArtifactPersistenceService(artifact_root=root)
    _seed_factor(catalog, persistence, with_partitions=True)
    _seed_factor(catalog, persistence, with_partitions=False)

    facade = FactorEvaluationFacade(
        artifact_reader=DerivedArtifactReader(
            catalog_service=catalog,
            artifact_root=root,
        ),
        forward_return_service=ForwardReturnService(
            market_service=MarketService(
                read_ports=MarketReaders(
                    stock_bars=StockBarsReader(parquet_store),
                    stock_status=StockStatusReader(parquet_store),
                    stock_adj=StockAdjFactorReader(parquet_store),
                    etf_bars=EtfBarsReader(parquet_store),
                    etf_status=EtfStatusReader(parquet_store),
                    instrument=InstrumentReader(client),
                ),
            ),
        ),
    )
    run_store = SQLiteFactorEvaluationRunStore(client)
    run_store.init_schema()
    clock = iter(datetime(2026, 11, 12, 9, minute, tzinfo=UTC) for minute in range(60))

    class TestProvider(Provider):
        scope = Scope.APP

        @provide
        def create_process(self) -> CreateFactorEvaluationRun:
            return CreateFactorEvaluationRun(
                facade=facade,
                store=run_store,
                clock=lambda: next(clock),
            )

        @provide
        def run_query(self) -> FactorEvaluationRunQueryService:
            return FactorEvaluationRunQueryService(run_store)

    app = FastAPI()
    configure_exception_handlers(app)
    setup_dishka(container=make_async_container(TestProvider()), app=app)
    app.include_router(router, prefix="/api/v1")
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    pool.close_all()


def _body(**overrides: object) -> dict[str, object]:
    baseline: dict[str, object] = {
        "start_date": START_DATE,
        "end_date": END_DATE,
        "dataset_id": "dataset-fx",
        "catalog_snapshot_id": "snap-fx",
        "universe": "etf-integration",
    }
    return {**baseline, **overrides}


def test_http_evaluation_run_create_readback_and_idempotent_replay(
    web: TestClient,
) -> None:
    created = web.post(
        f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs",
        json=_body(),
        headers={"Idempotency-Key": "key-run-1"},
    )
    assert created.status_code == 201, created.text
    data = created.json()["data"]
    assert data["run_id"].startswith("factor-evaluation:sha256:")
    assert data["n_dates"] > 0
    assert data["universe"] == "etf-integration"
    assert data["created_at"].startswith("2026-11-12T09")

    # 同一 key + 同一请求 → 同一 run（不产生第二个运行）。
    replay = web.post(
        f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs",
        json=_body(),
        headers={"Idempotency-Key": "key-run-1"},
    )
    assert replay.status_code == 201
    assert replay.json()["data"]["run_id"] == data["run_id"]

    listed = web.get(f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs")
    assert listed.status_code == 200, listed.text
    assert [item["run_id"] for item in listed.json()["data"]] == [data["run_id"]]

    # 完成态读取：GET 只读已保存工件，序列与汇总同值返回。
    detail = web.get(
        f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs/{data['run_id']}"
    )
    assert detail.status_code == 200, detail.text
    payload = detail.json()["data"]
    assert payload["run_id"] == data["run_id"]
    assert payload["series"]["n_dates"] == data["n_dates"]
    # 序列轴 = 有已成熟前向收益的日期（尾部持有期除外），各列同轴。
    series_axis = len(payload["series"]["dates"])
    assert series_axis == len(payload["series"]["ic"])
    assert series_axis == len(payload["series"]["ls_nav"])
    assert all(
        len(column["nav"]) == series_axis
        for column in payload["series"]["quantile_nav"]
    )
    assert 0 < series_axis <= data["n_dates"]
    assert payload["series"]["factor_id"] == FACTOR_ID
    # 因子秩与次日收益同向 → IC 为正。
    positive_ic = [value for value in payload["series"]["ic"] if value is not None]
    assert positive_ic
    assert all(value > 0 for value in positive_ic)
    assert payload["ic_summary"]["win_rate"] == pytest.approx(1.0)
    assert [column["quantile"] for column in payload["series"]["quantile_nav"]] == [
        1,
        2,
        3,
        4,
        5,
    ]


def test_http_evaluation_run_key_reuse_with_different_request_fails_closed(
    web: TestClient,
) -> None:
    created = web.post(
        f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs",
        json=_body(),
        headers={"Idempotency-Key": "key-reuse"},
    )
    assert created.status_code == 201, created.text
    reused = web.post(
        f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs",
        json=_body(holding_period=10),
        headers={"Idempotency-Key": "key-reuse"},
    )
    assert reused.status_code == 422, reused.text
    assert reused.json()["error_code"] == "IDEMPOTENCY_KEY_REUSED"
    listed = web.get(f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs")
    assert len(listed.json()["data"]) == 1


def test_http_missing_materialized_input_leaves_no_fake_artifacts(
    web: TestClient,
) -> None:
    missing = web.post(
        f"/api/v1/research/factors/{EMPTY_FACTOR_ID}/evaluation-runs",
        json=_body(catalog_snapshot_id="snap-fx"),
        headers={"Idempotency-Key": "key-empty"},
    )
    assert missing.status_code == 422, missing.text
    assert missing.json()["error_code"] == "MATERIALIZED_INPUT_MISSING"
    listed = web.get(f"/api/v1/research/factors/{EMPTY_FACTOR_ID}/evaluation-runs")
    assert listed.status_code == 200
    assert listed.json()["data"] == []


def test_http_unknown_run_and_cross_factor_read_are_not_found(
    web: TestClient,
) -> None:
    created = web.post(
        f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs",
        json=_body(),
        headers={"Idempotency-Key": "key-404"},
    )
    assert created.status_code == 201
    run_id = created.json()["data"]["run_id"]
    missing = web.get(
        f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs/"
        f"factor-evaluation:sha256:{'0' * 64}"
    )
    assert missing.status_code == 404
    cross = web.get(
        f"/api/v1/research/factors/{EMPTY_FACTOR_ID}/evaluation-runs/{run_id}"
    )
    assert cross.status_code == 404
