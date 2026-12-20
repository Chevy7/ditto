"""Unit tests for the explicit factor evaluation run creation process."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppCommandError, AppQueryError
from ditto_application.processes.research.create_factor_evaluation_run import (
    CreateFactorEvaluationRun,
    CreateFactorEvaluationRunRequest,
)
from ditto_application.queries.evaluation import FactorEvaluationFacade
from ditto_application.runtime.mutation_idempotency import build_mutation_idempotency
from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    LakeCatalogStore,
)
from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.evaluation.input_identity import FactorEvaluationInput
from ditto_features.evaluation.sample import (
    FactorEvaluationSample,
    GrossForwardReturns,
    QuantileForwardReturns,
)
from ditto_features.evaluation.series import FactorEvaluationSeries
from ditto_features.storage.sqlite.evaluation_run_store import (
    SQLiteFactorEvaluationRunStore,
)
from ditto_platform.foundation import SQLiteClient, SQLitePool

_OPERATION = "research_create_factor_evaluation_run"


_VERSION_ID = "lake-v2:equity_daily:gen-1"


def _lake_market() -> MagicMock:
    store = MagicMock(spec=LakeCatalogStore)
    store.get_watermark.return_value = DatasetWatermarkRow(
        dataset_key="equity_daily",
        wave="wave1",
        source="tushare",
        latest_business_date=date(2026, 1, 31),
        lake_generation_id=1,
        status="ready",
        row_count=100,
        degraded_reason=None,
        optional_skip=False,
        updated_at="2026-01-31T08:00:00Z",
    )
    store.latest_generation_id.return_value = 1
    lake = MagicMock(spec=LakeMarketReader)
    lake.catalog_store = store
    lake.version_id.return_value = _VERSION_ID
    return lake


def _series(n_dates: int = 3) -> FactorEvaluationSeries:
    dates = [f"2026-01-0{index + 1}" for index in range(n_dates)]
    return FactorEvaluationSeries(
        input_identity=FactorEvaluationInput(_VERSION_ID, "factor-run", "2" * 64, ()),
        sample=FactorEvaluationSample(
            asset_class="etf",
            scope_key="equities",
            source="test",
            source_observations=("test",),
            knowledge_cutoff=datetime(2026, 1, 31, tzinfo=UTC),
            sample_hash="3" * 64,
            instrument_count=2,
            candidate_count=6,
            valid_value_count=6,
            labeled_count=6,
            null_value_count=0,
            nonfinite_value_count=0,
            unaligned_count=0,
        ),
        gross_forward_returns=GrossForwardReturns(
            label_end_dates=tuple(date(2026, 1, 8 + index) for index in range(n_dates)),
            quantiles=(
                QuantileForwardReturns(quantile=1, returns=(0.1,) * n_dates),
                QuantileForwardReturns(quantile=2, returns=(0.3,) * n_dates),
            ),
            spread=(0.2,) * n_dates,
            instruments=("A", "B"),
        ),
        factor_id="fx-momentum-20",
        factor_version=1,
        period=("2026-01-01", f"2026-01-0{n_dates}"),
        holding_period=5,
        n_quantiles=2,
        n_dates=n_dates,
        ic=pl.DataFrame(
            {"trade_date": dates, "ic": [0.2 * (1 + index) for index in range(n_dates)]}
        ),
        rolling_ir=pl.DataFrame(
            {
                "trade_date": dates,
                "rolling_ir": (
                    [None] * n_dates if n_dates < 1 else [None] * (n_dates - 1) + [1.5]
                ),
            }
        ),
        quantile_nav=pl.DataFrame(
            {
                "trade_date": dates,
                "q_1": [1.0 + 0.01 * index for index in range(n_dates)],
                "q_2": [1.0 + 0.02 * index for index in range(n_dates)],
            }
        ),
        ls_nav=pl.DataFrame(
            {
                "trade_date": dates,
                "ls_nav": [1.0 + 0.03 * index for index in range(n_dates)],
            }
        ),
        monthly_ic=pl.DataFrame(
            {"year": [2026], "month": [1], "mean_ic": [0.3], "days": [n_dates]}
        ),
    )


def _request(**overrides: object) -> CreateFactorEvaluationRunRequest:
    return replace(_base_request(), **overrides)


def test_replay_for_omitted_adjustment_can_reopen_legacy_raw_request(
    process: CreateFactorEvaluationRun,
    facade: MagicMock,
) -> None:
    def key(adj: str):
        return build_mutation_idempotency(
            operation_id=_OPERATION,
            resource_id="factor-evaluation:fx-momentum-20",
            raw_key="legacy-omission",
            request_payload={"adj": adj},
        )

    old = key("none")
    saved = process.create(_request(adj="none", idempotency=old))
    reopened = process.create(
        _request(idempotency=key("hfq"), legacy_omitted_adj_hash=old.request_hash)
    )
    assert reopened.run_id == saved.run_id
    assert reopened.adj == "none"
    facade.evaluate_series.assert_called_once()
    with pytest.raises(AppCommandError, match="different request"):
        process.create(_request(idempotency=key("hfq")))


def _base_request() -> CreateFactorEvaluationRunRequest:
    return CreateFactorEvaluationRunRequest(
        factor_id="fx-momentum-20",
        dataset_id="dataset-fx",
        catalog_snapshot_id="snap-fx",
        universe="etf-fixture",
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SQLiteFactorEvaluationRunStore]:
    pool = SQLitePool(str(tmp_path / "evaluation_runs.sqlite"))
    client = SQLiteClient(pool)
    value = SQLiteFactorEvaluationRunStore(client)
    value.init_schema()
    yield value
    pool.close_all()


@pytest.fixture
def facade() -> MagicMock:
    value = MagicMock(spec=FactorEvaluationFacade)
    value.evaluate_series.return_value = _series()
    return value


@pytest.fixture
def clock() -> Iterator[datetime]:
    return iter(datetime(2026, 11, 12, hour, tzinfo=UTC) for hour in range(9, 18))


@pytest.fixture
def process(
    store: SQLiteFactorEvaluationRunStore,
    facade: MagicMock,
    clock: Iterator[datetime],
) -> CreateFactorEvaluationRun:
    return CreateFactorEvaluationRun(
        lake_market=_lake_market(),
        facade=facade,
        store=store,
        clock=lambda: next(clock),
    )


def test_create_evaluates_and_saves_honest_artifact(
    process: CreateFactorEvaluationRun,
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    record = process.create(_request())

    assert record.run_id.startswith("factor-evaluation:sha256:")
    assert record.provenance.factor_version == 1
    assert record.provenance.evaluation_period == ("2026-01-01", "2026-01-03")
    assert record.n_dates == 3
    # summary 来自真实生产者（ic_summary of series.ic）
    assert record.ic_summary is not None
    assert record.ic_summary.mean == pytest.approx(0.4)
    assert record.ic_summary.win_rate == pytest.approx(1.0)
    stored = store.get(record.run_id)
    assert stored == record


def test_create_failure_leaves_no_fake_artifacts(
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    facade = MagicMock(spec=FactorEvaluationFacade)
    facade.evaluate_series.side_effect = AppQueryError(
        "无物化输入可评估",
        details={"reason": "MATERIALIZED_INPUT_MISSING"},
    )
    process = CreateFactorEvaluationRun(
        lake_market=_lake_market(),
        facade=facade,
        store=store,
        clock=lambda: datetime(2026, 11, 12, tzinfo=UTC),
    )
    with pytest.raises(AppQueryError):
        process.create(_request())
    assert store.list_for_factor("fx-momentum-20") == ()


def test_empty_evaluation_window_fails_closed(
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    facade = MagicMock(spec=FactorEvaluationFacade)
    facade.evaluate_series.return_value = _series(n_dates=0)
    process = CreateFactorEvaluationRun(
        lake_market=_lake_market(),
        facade=facade,
        store=store,
        clock=lambda: datetime(2026, 11, 12, tzinfo=UTC),
    )
    with pytest.raises(AppCommandError) as excinfo:
        process.create(_request())
    assert excinfo.value.details["code"] == "EVALUATION_WINDOW_EMPTY"
    assert store.list_for_factor("fx-momentum-20") == ()


def test_empty_ic_axis_fails_as_window_empty(
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    # n_dates>=1 但前向收益 join 为空 → ic 帧没有交易日轴：退化窗口须按
    # EVALUATION_WINDOW_EMPTY 分类，而不是落进记录形状校验误报身份不完整。
    facade = MagicMock(spec=FactorEvaluationFacade)
    facade.evaluate_series.return_value = replace(
        _series(n_dates=3),
        ic=pl.DataFrame(schema={"trade_date": pl.String, "ic": pl.Float64}),
    )
    process = CreateFactorEvaluationRun(
        lake_market=_lake_market(),
        facade=facade,
        store=store,
        clock=lambda: datetime(2026, 11, 12, tzinfo=UTC),
    )
    with pytest.raises(AppCommandError) as excinfo:
        process.create(_request())
    assert excinfo.value.details["code"] == "EVALUATION_WINDOW_EMPTY"
    assert excinfo.value.details["reason"] == "evaluation_ic_axis_empty"
    assert store.list_for_factor("fx-momentum-20") == ()


def test_short_ls_nav_axis_fails_as_window_empty(
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    # 分位组缺日期 → ls_nav 轴短于 ic 轴：同样是窗口退化，不落盘。
    facade = MagicMock(spec=FactorEvaluationFacade)
    facade.evaluate_series.return_value = replace(
        _series(n_dates=3),
        ls_nav=pl.DataFrame(
            {"trade_date": ["2026-01-01", "2026-01-02"], "ls_nav": [1.0, 1.02]}
        ),
    )
    process = CreateFactorEvaluationRun(
        lake_market=_lake_market(),
        facade=facade,
        store=store,
        clock=lambda: datetime(2026, 11, 12, tzinfo=UTC),
    )
    with pytest.raises(AppCommandError) as excinfo:
        process.create(_request())
    assert excinfo.value.details["code"] == "EVALUATION_WINDOW_EMPTY"
    assert excinfo.value.details["reason"] == "evaluation_series_axis_misaligned"
    assert excinfo.value.details["series"] == "ls_nav"
    assert store.list_for_factor("fx-momentum-20") == ()


def test_incomplete_sample_identity_fails_closed(
    process: CreateFactorEvaluationRun,
    facade: MagicMock,
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    facade.evaluate_series.return_value = replace(_series(), sample=None)
    with pytest.raises(AppCommandError) as excinfo:
        process.create(_request())
    assert excinfo.value.details["code"] == "EVALUATION_IDENTITY_INVALID"
    assert store.list_for_factor("fx-momentum-20") == ()


def test_duplicate_submission_converges_on_one_run(
    process: CreateFactorEvaluationRun,
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    first = process.create(_request())
    second = process.create(_request())

    assert second.run_id == first.run_id
    assert len(store.list_for_factor("fx-momentum-20")) == 1


def _idempotency(payload: object, key: str = "run-key-1"):
    return build_mutation_idempotency(
        operation_id=_OPERATION,
        resource_id="factor-evaluation:fx-momentum-20",
        raw_key=key,
        request_payload=payload,
    )


def test_same_idempotency_key_replays_without_recomputing(
    process: CreateFactorEvaluationRun,
    facade: MagicMock,
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    payload = {"factor_id": "fx-momentum-20", "holding_period": 5}
    first = process.create(_request(idempotency=_idempotency(payload)))
    assert facade.evaluate_series.call_count == 1

    replay = process.create(_request(idempotency=_idempotency(payload)))
    assert replay.run_id == first.run_id
    assert facade.evaluate_series.call_count == 1


def test_idempotency_key_reuse_with_different_request_fails_closed(
    process: CreateFactorEvaluationRun,
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    first = process.create(
        _request(idempotency=_idempotency({"factor_id": "fx-momentum-20", "a": 1}))
    )
    with pytest.raises(AppCommandError) as excinfo:
        process.create(
            _request(
                holding_period=10,
                idempotency=_idempotency({"factor_id": "fx-momentum-20", "a": 2}),
            )
        )
    assert excinfo.value.details["code"] == "IDEMPOTENCY_KEY_REUSED"
    # 只有首存 run；被拒请求没有产生第二个工件。
    listed = store.list_for_factor("fx-momentum-20")
    assert [item.run_id for item in listed] == [first.run_id]
