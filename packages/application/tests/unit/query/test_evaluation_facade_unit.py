"""Factor evaluation facade and immutable factor evaluation runs over Lake v2."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.processes.research.create_factor_evaluation_run import (
    CreateFactorEvaluationRun,
    CreateFactorEvaluationRunRequest,
)
from ditto_application.queries.evaluation import (
    EvaluationOptions,
    FactorEvaluationFacade,
)
from ditto_application.queries.factor_evaluation_runs import (
    FactorEvaluationRunQueryService,
)
from ditto_features.storage.sqlite.evaluation_run_store import (
    SQLiteFactorEvaluationRunStore,
)
from ditto_platform.foundation import SQLiteClient, SQLitePool
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    materialize_lake_factor,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)


@pytest.fixture
def sqlite_client():
    schema = (
        Path(__file__).resolve().parents[5]
        / "apps/backend/src/ditto_apps/registry/infra/workstation_v5_schema.sql"
    )
    pool = SQLitePool(":memory:", schema_path=schema)
    pool.init_schema()
    yield SQLiteClient(pool)
    pool.close()


def _seed_evaluation_lake(tmp_path: Path):
    fx = build_lake_fixture(tmp_path)
    days = [date(2026, 1, day) for day in (2, 5, 6, 7, 8, 9, 12)]
    seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 15))
    seed_instruments(fx.reference_store, [1, 2, 3], asset_class="stock")
    bars = pl.DataFrame(
        {
            "instrument_id": [1] * 7 + [2] * 7 + [3] * 7,
            "trade_date": days * 3,
            "close": [
                10.0,
                20.0,
                22.0,
                24.0,
                25.0,
                26.0,
                27.0,
                20.0,
                40.0,
                50.0,
                60.0,
                70.0,
                80.0,
                90.0,
                30.0,
                60.0,
                90.0,
                120.0,
                150.0,
                180.0,
                210.0,
            ],
        }
    )
    write_equity_bars(fx.writer, bars)
    return fx


@pytest.fixture
def evaluation_runtime(sqlite_client, tmp_path: Path):
    fx = _seed_evaluation_lake(tmp_path)
    reader, result, version_id = materialize_lake_factor(
        sqlite_client,
        tmp_path / "derived",
        fx.lake_market,
        factor_id="factor.test",
        expression="market.close",
        start="2026-01-02",
        end="2026-01-12",
    )
    facade = FactorEvaluationFacade(artifact_reader=reader, lake_market=fx.lake_market)
    return facade, fx, version_id, result.run_id, sqlite_client


@pytest.mark.pit
@pytest.mark.parametrize("version", [None, 1])
@pytest.mark.parametrize("kind", ["report", "series"])
def test_actual_evaluation_pins_identity_and_available_decision_dates(
    evaluation_runtime, version: int | None, kind: str
) -> None:
    facade, _fx, data_id, run_id, _client = evaluation_runtime
    call = facade.evaluate if kind == "report" else facade.evaluate_series
    result = call(
        "factor.test",
        version,
        options=EvaluationOptions(holding_period=1, n_quantiles=2),
    )
    assert result.factor_id == "factor.test"
    assert result.factor_version == 1
    assert result.input_identity.data_version_id == data_id
    assert result.input_identity.factor_run_id == run_id
    if kind == "report":
        assert result.rank_ic_summary.mean == pytest.approx(1.0)
        assert dict(result.ic_decay)[1] == pytest.approx(1.0)
        assert 20 not in dict(result.ic_decay)
    else:
        non_null_ic = result.ic["ic"].drop_nulls().to_list()
        assert len(non_null_ic) == 5
        assert non_null_ic == pytest.approx([1.0] * 5)


def test_empty_requested_window_is_explicit_missing_input(evaluation_runtime) -> None:
    facade, *_ = evaluation_runtime
    with pytest.raises(AppQueryError) as error:
        facade.evaluate(
            "factor.test",
            1,
            options=EvaluationOptions(start="2026-01-13", end="2026-01-15"),
        )
    assert error.value.details["reason"] == "MATERIALIZED_INPUT_MISSING"


def test_unpublished_factor_is_explicit_failure(evaluation_runtime) -> None:
    facade, *_ = evaluation_runtime
    with pytest.raises(AppQueryError):
        facade.evaluate("factor.missing")


def test_actual_cost_option_changes_metrics_without_forging_input(
    evaluation_runtime,
) -> None:
    facade, *_ = evaluation_runtime
    plain = facade.evaluate(
        "factor.test",
        1,
        options=EvaluationOptions(holding_period=1, n_quantiles=2, cost_bps=0),
    )
    costly = facade.evaluate(
        "factor.test",
        1,
        options=EvaluationOptions(holding_period=1, n_quantiles=2, cost_bps=100),
    )
    assert costly.input_identity == plain.input_identity
    assert costly.cost_bps == 100
    assert costly.net_return_after_cost <= plain.net_return_after_cost


@pytest.mark.pit
def test_create_and_read_immutable_factor_evaluation_run(
    evaluation_runtime,
) -> None:
    facade, fx, data_id, run_id, sqlite_client = evaluation_runtime
    store = SQLiteFactorEvaluationRunStore(sqlite_client)
    store.init_schema()
    creator = CreateFactorEvaluationRun(
        facade=facade,
        store=store,
        clock=lambda: datetime(2026, 1, 12, 8, 0, tzinfo=UTC),
        lake_market=fx.lake_market,
    )
    queries = FactorEvaluationRunQueryService(store, fx.lake_market)

    req = CreateFactorEvaluationRunRequest(
        factor_id="factor.test",
        version=1,
        start="2026-01-02",
        end="2026-01-12",
        holding_period=1,
        n_quantiles=2,
        asset_class="stock",
        adj="none",
        cost_bps=10.0,
    )
    created = creator.create(req)
    replayed = creator.create(req)

    assert created.run_id == replayed.run_id
    assert created.input_identity.data_version_id == data_id
    assert created.input_identity.factor_run_id == run_id

    loaded = queries.get("factor.test", created.run_id)
    assert loaded is not None
    assert loaded.summary.run_id == created.run_id
    assert loaded.ic_summary.mean == pytest.approx(1.0)
