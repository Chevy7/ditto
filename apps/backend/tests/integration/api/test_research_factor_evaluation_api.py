"""Real HTTP factor evaluation run routes over the real evaluation stack.

Seeds an isolated runtime (ETF bars parquet + published derived factor
artifact with durable partitions) and exercises the production path:
real POST evaluation -> persistence -> saved-artifact GET readback,
idempotent replay, and fail-closed missing-input behavior.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import fmean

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
from ditto_apps.api.routes.research_factor_evaluation_routes import router
from ditto_apps.middleware import configure_exception_handlers
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_apps.registry.infra.workstation_storage import (
    initialize_legacy_compat_storage,
)
from ditto_features.models.derived import (
    DerivedSpecRecord,
    DerivedVersionRecord,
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
    SQLiteClient,
    SQLitePool,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    fail_lake_dataset,
    materialize_lake_factor,
    seed_instruments,
    seed_weekday_calendar,
    write_etf_bars,
)

FACTOR_ID = "fx-momentum-20"
EMPTY_FACTOR_ID = "fx-empty-window"
WARMUP_FACTOR_ID = "fx-rolling-window"
RANK_FACTOR_ID = "fx-cross-sectional-rank"
CONSTANT_FACTOR_ID = "fx-constant-cross-section"
MISSING_ROW_FACTOR_ID = "fx-missing-row"
UNPRICED_EXIT_FACTOR_ID = "fx-unpriced-exit"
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


def _seed_empty_factor(catalog: DerivedCatalogService) -> None:
    spec = DerivedSpecRecord(
        derived_id=EMPTY_FACTOR_ID,
        version=1,
        role="factor",
        materialization_profile="series",
        spec_hash="f" * 64,
        spec_json={"factor_id": EMPTY_FACTOR_ID, "description": "integration factor"},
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


@pytest.fixture
def evaluation_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, Callable[[], str], LakeV2Fixture]]:
    """Seed an isolated real Lake v2 runtime and mount the real routes over it."""
    monkeypatch.setenv("ENVIRONMENT", "testing")
    root = tmp_path / "state"
    create_fresh_runtime(root)
    sqlite_path = root / "runtime" / "_legacy_pre219_compat.sqlite"
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    pool = SQLitePool(str(sqlite_path))
    initialize_legacy_compat_storage(pool)
    client = SQLiteClient(pool)
    catalog = DerivedCatalogService(
        catalog_reader=SQLiteDerivedCatalogReader(client),
        catalog_writer=SQLiteDerivedCatalogWriter(client),
    )
    _seed_empty_factor(catalog)
    fx = build_lake_fixture(tmp_path, name="eval_lake")
    seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 3, 1))
    seed_instruments(
        fx.reference_store,
        INSTRUMENT_IDS,
        asset_class="etf",
        list_dates={iid: date(2020, 1, 1) for iid in INSTRUMENT_IDS},
    )
    bars = pl.concat(
        [_bars_frame(index, iid) for index, iid in enumerate(INSTRUMENT_IDS)]
    ).with_columns(pl.col("trade_date").str.to_date())

    # Materialize MISSING_ROW_FACTOR_ID from sparse_bars first, then restore full bars
    # so the factor artifact retains the missing row while full prices stay available.
    sparse_bars = bars.filter(
        (pl.col("instrument_id") != INSTRUMENT_IDS[-1])
        | (pl.col("trade_date") != _TRADING_DAYS[0])
    )
    write_etf_bars(fx.writer, sparse_bars)
    materialize_lake_factor(
        client,
        root,
        fx.lake_market,
        factor_id=MISSING_ROW_FACTOR_ID,
        expression="etf.close",
        start=START_DATE,
        end=END_DATE,
        dataset_key="etf_bars_nav_daily",
    )

    write_etf_bars(fx.writer, bars)
    reader, _, _ = materialize_lake_factor(
        client,
        root,
        fx.lake_market,
        factor_id=FACTOR_ID,
        expression="etf.close",
        start=START_DATE,
        end=END_DATE,
        dataset_key="etf_bars_nav_daily",
    )
    materialize_lake_factor(
        client,
        root,
        fx.lake_market,
        factor_id=CONSTANT_FACTOR_ID,
        expression="etf.close - etf.close",
        start=START_DATE,
        end=END_DATE,
        dataset_key="etf_bars_nav_daily",
    )
    materialize_lake_factor(
        client,
        root,
        fx.lake_market,
        factor_id=WARMUP_FACTOR_ID,
        expression="ts_mean(etf.close, 2)",
        start=START_DATE,
        end=END_DATE,
        dataset_key="etf_bars_nav_daily",
    )
    materialize_lake_factor(
        client,
        root,
        fx.lake_market,
        factor_id=RANK_FACTOR_ID,
        expression="cs_rank(etf.close)",
        start=START_DATE,
        end=END_DATE,
        dataset_key="etf_bars_nav_daily",
    )
    materialize_lake_factor(
        client,
        root,
        fx.lake_market,
        factor_id=UNPRICED_EXIT_FACTOR_ID,
        expression="etf.close",
        start=START_DATE,
        end=END_DATE,
        dataset_key="etf_bars_nav_daily",
    )

    def republish() -> str:
        revised = bars.with_columns((pl.col("close") + 0.01).alias("close"))
        write_etf_bars(fx.writer, revised)
        _, _, corrected = materialize_lake_factor(
            client,
            root,
            fx.lake_market,
            factor_id=FACTOR_ID,
            expression="etf.close",
            start=START_DATE,
            end=END_DATE,
            dataset_key="etf_bars_nav_daily",
        )
        return corrected

    facade = FactorEvaluationFacade(artifact_reader=reader, lake_market=fx.lake_market)
    run_store = SQLiteFactorEvaluationRunStore(client)
    run_store.init_schema()
    clock = iter(datetime(2026, 11, 12, 9, minute, tzinfo=UTC) for minute in range(60))

    class TestProvider(Provider):
        scope = Scope.APP

        @provide
        def create_process(self) -> CreateFactorEvaluationRun:
            return CreateFactorEvaluationRun(
                facade=facade,
                lake_market=fx.lake_market,
                store=run_store,
                clock=lambda: next(clock),
            )

        @provide
        def run_query(self) -> FactorEvaluationRunQueryService:
            return FactorEvaluationRunQueryService(run_store, fx.lake_market)

    app = FastAPI()
    configure_exception_handlers(app)
    setup_dishka(container=make_async_container(TestProvider()), app=app)
    app.include_router(router, prefix="/api/v1")
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client, republish, fx
    pool.close_all()


@pytest.fixture
def web(
    evaluation_runtime: tuple[TestClient, Callable[[], str], LakeV2Fixture],
) -> TestClient:
    return evaluation_runtime[0]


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
    assert payload["ic_statistics"] is None
    assert [column["quantile"] for column in payload["series"]["quantile_nav"]] == [
        1,
        2,
        3,
        4,
        5,
    ]


def test_http_withdrawal_isolates_one_run_and_refuses_its_detail_and_replay(
    evaluation_runtime: tuple[TestClient, Callable[[], str], LakeV2Fixture],
) -> None:
    web, republish, fx = evaluation_runtime
    path = f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs"
    headers = {"Idempotency-Key": "key-withdraw"}
    created = web.post(path, json=_body(), headers=headers)
    assert created.status_code == 201, created.text
    old = created.json()["data"]
    old_version = old["input_identity"]["data_version_id"]
    new_version = republish()
    created = web.post(
        path,
        json=_body(corrects_run_id=old["run_id"]),
        headers={"Idempotency-Key": "key-corrected"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["data"]["corrects_run_id"] == old["run_id"]
    current = created.json()["data"]
    assert current["input_identity"]["data_version_id"] == new_version != old_version

    fail_lake_dataset(fx, "etf_bars_nav_daily")
    listed = web.get(path)
    assert listed.status_code == 200, listed.text
    assert listed.headers["Cache-Control"] == "no-store"
    for entry in listed.json()["data"]:
        assert entry["unavailable_reason"] is not None
        assert "failed" in entry["unavailable_reason"]
        assert entry["sample"] is None
    for response in (
        web.get(f"{path}/{old['run_id']}"),
        web.post(path, json=_body(), headers=headers),
    ):
        assert response.status_code == 422, response.text
        assert response.json()["error_code"] == "EVALUATION_INPUT_REFUSED"


def test_http_changed_conditions_cannot_claim_a_same_question_correction(
    web: TestClient,
) -> None:
    path = f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs"
    former = web.post(path, json=_body(), headers={"Idempotency-Key": "key-former"})
    assert former.status_code == 201, former.text
    former_id = former.json()["data"]["run_id"]

    # Another holding period stays an independent study of the same key...
    independent = web.post(
        path,
        json=_body(holding_period=10),
        headers={"Idempotency-Key": "key-independent"},
    )
    assert independent.status_code == 201, independent.text
    # ...and cannot be declared its same-question correction.
    refused = web.post(
        path,
        json=_body(holding_period=10, corrects_run_id=former_id),
        headers={"Idempotency-Key": "key-refused"},
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error_code"] == "EVALUATION_CORRECTION_TARGET_INVALID"

    corrected = web.post(
        path,
        json=_body(corrects_run_id=former_id),
        headers={"Idempotency-Key": "key-corrected"},
    )
    assert corrected.status_code == 201, corrected.text
    assert corrected.json()["data"]["corrects_run_id"] == former_id
    # The key covers the target: dropping it reuses the key with another request.
    reused = web.post(path, json=_body(), headers={"Idempotency-Key": "key-corrected"})
    assert reused.status_code == 422, reused.text
    assert reused.json()["error_code"] == "IDEMPOTENCY_KEY_REUSED"

    listed = web.get(path)
    assert [item["run_id"] for item in listed.json()["data"]] == [
        corrected.json()["data"]["run_id"],
        independent.json()["data"]["run_id"],
        former_id,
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


def test_http_saved_diagnostics_are_gross_and_bound_to_the_actual_sample(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    path = f"/api/v1/research/factors/{FACTOR_ID}/evaluation-runs"
    end = _TRADING_DAYS[5].isoformat()
    results = []
    for index, cost in enumerate((0, 100)):
        response = web.post(
            path,
            json=_body(end_date=end, universe=f"manual pool {index}", cost_bps=cost),
            headers={"Idempotency-Key": f"diagnostics-{index}"},
        )
        assert response.status_code == 201, response.text
        run_id = response.json()["data"]["run_id"]
        saved = web.get(f"{path}/{run_id}")
        assert saved.status_code == 200, saved.text
        results.append(saved.json()["data"])
    plain, annotated = results
    assert plain["adj"] == "hfq"
    assert plain["sample"] == annotated["sample"]
    assert plain["sample"]["scope_key"] == "etf_bars_nav_daily"
    assert plain["sample"]["knowledge_cutoff"].startswith("2026-02-13")
    assert plain["sample"]["candidate_count"] == 30
    assert plain["sample"]["valid_value_count"] == 30
    assert plain["sample"]["labeled_count"] == 30
    assert plain["sample"]["unpriced_label_count"] == 0
    assert plain["period_end"] == end

    series = plain["series"]
    assert (
        series["gross_forward_returns"] == annotated["series"]["gross_forward_returns"]
    )
    gross = series["gross_forward_returns"]
    assert series["dates"] == [day.isoformat() for day in _TRADING_DAYS[1:6]]
    assert gross["label_end_dates"] == [day.isoformat() for day in _TRADING_DAYS[6:11]]
    assert series["ls_nav"] == [None] * 5
    q5_closes = _close_path(5)
    assert gross["quantiles"][-1]["returns"] == pytest.approx(
        [q5_closes[i + 5] / q5_closes[i] - 1 for i in range(1, 6)]
    )
    assert gross["spread"][0] == pytest.approx(
        (q5_closes[6] / q5_closes[1])
        - (_close_path(0)[6] / _close_path(0)[1]) / 2
        - (_close_path(1)[6] / _close_path(1)[1]) / 2
    )


def test_default_window_keeps_all_null_warmup_sessions_in_coverage(
    web: TestClient,
) -> None:
    path = f"/api/v1/research/factors/{WARMUP_FACTOR_ID}/evaluation-runs"
    response = web.post(path, json={}, headers={"Idempotency-Key": "warmup-coverage"})
    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert data["period_start"] == _TRADING_DAYS[1].isoformat()
    assert data["period_end"] == END_DATE
    assert data["sample"]["candidate_count"] == 29 * N_INSTRUMENTS
    # Inclusive 2-session rolling mean needs 2 observations (1 warmup null);
    # next-session alignment is enforced independently via availability_time.
    assert data["sample"]["null_value_count"] == 1 * N_INSTRUMENTS
    assert data["sample"]["valid_value_count"] == 28 * N_INSTRUMENTS
    assert data["sample"]["labeled_count"] == 23 * N_INSTRUMENTS
    saved = web.get(f"{path}/{data['run_id']}")
    assert saved.status_code == 200, saved.text
    exclusions = saved.json()["data"]["series"]["gross_forward_returns"][
        "label_exclusions"
    ]
    assert [group["trade_date"] for group in exclusions] == [
        day.isoformat() for day in _TRADING_DAYS[-5:]
    ]
    assert all(
        group["reason"] == "immature" and group["exit_date"] is None
        for group in exclusions
    )
    assert (
        sum(len(group["instrument_ids"]) for group in exclusions)
        == data["sample"]["immature_label_count"]
        == 5 * N_INSTRUMENTS
    )


def test_saved_constant_cross_section_records_unavailable_ic_and_group_counts(
    web: TestClient,
):
    path = f"/api/v1/research/factors/{CONSTANT_FACTOR_ID}/evaluation-runs"
    response = web.post(
        path,
        json=_body(end_date=_TRADING_DAYS[2].isoformat()),
        headers={"Idempotency-Key": "constant-cross-section"},
    )
    assert response.status_code == 201, response.text
    created = response.json()["data"]
    saved = web.get(f"{path}/{created['run_id']}")
    assert saved.status_code == 200, saved.text
    result = saved.json()["data"]
    assert (
        result["sample"]["candidate_count"] == result["sample"]["labeled_count"] == 12
    )
    assert result["ic_summary"]["valid_days"] == 0
    assert result["ic_statistics"] is None
    assert result["series"]["ic"] == [None, None]
    groups = result["series"]["gross_forward_returns"]["quantiles"]
    assert [sum(group["sample_counts"][i] for group in groups) for i in range(2)] == [
        6,
        6,
    ]
    assert sum(group["sample_counts"] == [0, 0] for group in groups) == 4
    # Every equal value sits in the first group; the others stay empty but counted.
    assert [group["expected_counts"] for group in groups] == [
        [6, 6],
        [0, 0],
        [0, 0],
        [0, 0],
        [0, 0],
    ]


@pytest.mark.pit
def test_http_keeps_an_unpriced_member_in_its_decision_day_group(
    evaluation_runtime: tuple[TestClient, Callable[[], str], LakeV2Fixture],
) -> None:
    """A missing future price changes a coverage count, never another group."""
    web, _, fx = evaluation_runtime
    # Rewrite etf_daily removing INSTRUMENT_IDS[0]'s exit-day bar (_TRADING_DAYS[2]).
    bars = pl.concat(
        [_bars_frame(index, iid) for index, iid in enumerate(INSTRUMENT_IDS)]
    ).with_columns(pl.col("trade_date").str.to_date())
    unpriced_exit_bars = bars.filter(
        (pl.col("instrument_id") != INSTRUMENT_IDS[0])
        | (pl.col("trade_date") != _TRADING_DAYS[2])
    )
    write_etf_bars(fx.writer, unpriced_exit_bars)

    decision, exit_day = (day.isoformat() for day in _TRADING_DAYS[1:3])
    path = f"/api/v1/research/factors/{UNPRICED_EXIT_FACTOR_ID}/evaluation-runs"
    response = web.post(
        path,
        json=_body(
            start_date=decision, end_date=decision, holding_period=1, n_quantiles=2
        ),
        headers={"Idempotency-Key": "unpriced-exit"},
    )
    assert response.status_code == 201, response.text
    saved = response.json()["data"]
    assert saved["label_definition"].endswith(".v8")
    reopened = web.get(f"{path}/{saved['run_id']}")
    assert reopened.status_code == 200, reopened.text
    result = reopened.json()["data"]
    gross = result["series"]["gross_forward_returns"]
    low, high = gross["quantiles"]
    # The lowest close keeps its low-group seat although it has no exit price.
    assert low["expected_counts"] == high["expected_counts"] == [3]
    assert low["sample_counts"] == [2]
    assert high["sample_counts"] == [3]
    closes = [_close_path(index) for index in range(N_INSTRUMENTS)]
    returns = [path[2] / path[1] - 1 for path in closes]
    assert low["returns"] == pytest.approx([fmean(returns[1:3])])
    assert high["returns"] == pytest.approx([fmean(returns[3:6])])
    assert gross["spread"] == pytest.approx([fmean(returns[3:6]) - fmean(returns[1:3])])
    assert result["sample"]["labeled_count"] == 5
    assert result["sample"]["unpriced_label_count"] == 1
    (exclusion,) = gross["label_exclusions"]
    assert (exclusion["reason"], exclusion["instrument_ids"]) == (
        "exit_unpriced",
        [INSTRUMENT_IDS[0]],
    )
    assert exclusion["exit_date"] == exit_day
    # Retrying the same request reuses the saved run instead of re-evaluating it.
    replay = web.post(
        path,
        json=_body(
            start_date=decision, end_date=decision, holding_period=1, n_quantiles=2
        ),
        headers={"Idempotency-Key": "unpriced-exit"},
    )
    assert replay.json()["data"]["run_id"] == result["run_id"]


def test_http_reports_missing_member_row_at_the_saved_decision(web: TestClient) -> None:
    decision = _TRADING_DAYS[1].isoformat()
    path = f"/api/v1/research/factors/{MISSING_ROW_FACTOR_ID}/evaluation-runs"
    response = web.post(
        path,
        json=_body(start_date=decision, end_date=decision, holding_period=1),
        headers={"Idempotency-Key": "missing-member-row"},
    )
    assert response.status_code == 201, response.text
    saved = response.json()["data"]
    assert saved["label_definition"].endswith(".v8")
    assert saved["sample"]["candidate_count"] == 5
    assert saved["sample"]["eligible_count"] == 6
    assert saved["sample"]["missing_row_count"] == 1
    reopened = web.get(f"{path}/{saved['run_id']}")
    assert reopened.status_code == 200, reopened.text
    detail = reopened.json()["data"]
    assert detail["sample"] == saved["sample"]
    assert detail["series"]["dates"] == [decision]
    assert detail["daily_coverage"] == [
        {
            "trade_date": decision,
            "eligible_count": 6,
            "candidate_count": 5,
            "valid_value_count": 5,
            "labeled_count": 5,
            "immature_label_count": 0,
            "unpriced_label_count": 0,
            "nontradable_label_count": 0,
        }
    ]
    quantiles = detail["series"]["gross_forward_returns"]["quantiles"]
    assert sum(group["sample_counts"][0] for group in quantiles) == 5
    assert [group["expected_counts"] for group in quantiles] == [[1]] * 5


@pytest.mark.pit
def test_http_saves_close_rank_at_the_next_legal_session(web: TestClient) -> None:
    first, decision, exit_day = (day.isoformat() for day in _TRADING_DAYS[:3])
    path = f"/api/v1/research/factors/{RANK_FACTOR_ID}/evaluation-runs"
    same_close = web.post(
        path,
        json=_body(start_date=first, end_date=first, holding_period=1),
        headers={"Idempotency-Key": "same-close-rank"},
    )
    assert same_close.status_code == 422, same_close.text
    response = web.post(
        path,
        json=_body(start_date=decision, end_date=decision, holding_period=1),
        headers={"Idempotency-Key": "next-close-rank"},
    )
    assert response.status_code == 201, response.text
    saved = response.json()["data"]
    reopened = web.get(f"{path}/{saved['run_id']}")
    assert reopened.status_code == 200, reopened.text
    result = reopened.json()["data"]
    assert (
        result["sample"]["eligible_count"]
        == result["sample"]["labeled_count"]
        == N_INSTRUMENTS
    )
    assert result["series"]["dates"] == [decision]
    assert result["series"]["gross_forward_returns"]["label_end_dates"] == [exit_day]
