"""Domain rules and persistence for immutable factor evaluation run records."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_features.errors import EvaluationRunIntegrityError
from ditto_features.evaluation.r3_diagnostics_identity import (
    R3FactorDiagnosticsProvenance,
)
from ditto_features.evaluation.report import ICSummary
from ditto_features.evaluation.run_records import (
    FACTOR_EVALUATION_LABEL_DEFINITION_V1,
    FactorEvaluationRunRecord,
    MonthlyIcObservation,
    QuantileNavPath,
)
from ditto_features.evaluation.series import FactorEvaluationSeries
from ditto_features.storage.sqlite.evaluation_run_store import (
    SQLiteFactorEvaluationRunStore,
)
from ditto_platform.foundation import SQLiteClient, SQLitePool

_CREATED = datetime(2026, 11, 12, 9, 30, tzinfo=UTC)
_DATES = ("2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08")
# IC 序列 1→-1 交替：mean=0 时 summary 仍可计算（ic_summary 的空/零分支）。
_IC = (0.2, -0.1, 0.3, 0.05)


def _provenance(**overrides: object) -> R3FactorDiagnosticsProvenance:
    return replace(
        R3FactorDiagnosticsProvenance(
            factor_id="fx-momentum-20",
            factor_version=1,
            evaluation_period=("2026-01-05", "2026-01-08"),
            dataset_id="dataset-fx",
            catalog_snapshot_id="snap-fx",
            universe="etf-fixture",
            cost_bps=0.0,
        ),
        **overrides,
    )


def _summary() -> ICSummary:
    return ICSummary(
        mean=0.1125,
        std=0.1701,
        icir=0.6614,
        t_stat=1.3227,
        p_value=0.2788,
        win_rate=0.75,
    )


def _record(**overrides: object) -> FactorEvaluationRunRecord:
    return replace(_base_record(), **overrides)


def _base_record() -> FactorEvaluationRunRecord:
    return FactorEvaluationRunRecord(
        provenance=_provenance(),
        asset_class="etf",
        adj="none",
        holding_period=5,
        n_quantiles=2,
        rolling_ir_window=2,
        label_definition=FACTOR_EVALUATION_LABEL_DEFINITION_V1,
        n_dates=4,
        dates=_DATES,
        ic=_IC,
        rolling_ir=(None, None, 0.5, -1.5),
        quantile_nav=(
            QuantileNavPath(quantile=1, nav=(1.0, 0.99, 0.98, 1.01)),
            QuantileNavPath(quantile=2, nav=(1.0, 1.01, 1.03, 1.02)),
        ),
        ls_nav=(1.0, 1.02, 1.05, 1.01),
        monthly_ic=(MonthlyIcObservation(year=2026, month=1, mean_ic=0.1125, days=4),),
        ic_summary=_summary(),
        created_at=_CREATED,
    )


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "evaluation_runs.sqlite"


@pytest.fixture
def store(db_path: Path) -> Iterator[SQLiteFactorEvaluationRunStore]:
    pool = SQLitePool(str(db_path))
    client = SQLiteClient(pool)
    value = SQLiteFactorEvaluationRunStore(client)
    value.init_schema()
    yield value
    pool.close_all()


def test_run_is_content_addressed_and_created_at_stays_outside_identity() -> None:
    first = _record()
    later = replace(first, created_at=datetime(2026, 12, 1, tzinfo=UTC))
    assert first.run_id == later.run_id
    assert first.run_id.startswith("factor-evaluation:sha256:")


def test_changed_identity_fields_produce_separate_runs() -> None:
    base = _record()
    assert replace(base, holding_period=10).run_id != base.run_id
    assert (
        replace(
            base,
            provenance=_provenance(universe="etf-other"),
        ).run_id
        != base.run_id
    )
    assert replace(base, rolling_ir_window=3).run_id != base.run_id


def test_misaligned_series_shapes_fail_closed() -> None:
    with pytest.raises(ValueError, match="trade-date axis"):
        _record(ic=(0.1, 0.2))
    with pytest.raises(ValueError, match="at least one evaluation date"):
        _record(n_dates=0, dates=(), ic=(), rolling_ir=(), ls_nav=(), quantile_nav=())
    with pytest.raises(ValueError, match="non-empty unpadded"):
        _record(provenance=_provenance(dataset_id=" "))
    with pytest.raises(ValueError, match="positive integer"):
        _record(provenance=_provenance(factor_version=0))


def test_from_series_freezes_evaluator_output_shapes() -> None:
    series = FactorEvaluationSeries(
        factor_id="fx-momentum-20",
        factor_version=1,
        period=("2026-01-05", "2026-01-08"),
        holding_period=5,
        n_quantiles=2,
        n_dates=2,
        ic=pl.DataFrame(
            {"trade_date": ["2026-01-05", "2026-01-06"], "ic": [0.25, -0.25]}
        ),
        rolling_ir=pl.DataFrame(
            {"trade_date": ["2026-01-05", "2026-01-06"], "rolling_ir": [None, 1.0]}
        ),
        quantile_nav=pl.DataFrame(
            {
                "trade_date": ["2026-01-05", "2026-01-06"],
                "q_1": [1.0, 0.98],
                "q_2": [1.0, 1.02],
            }
        ),
        ls_nav=pl.DataFrame(
            {"trade_date": ["2026-01-05", "2026-01-06"], "ls_nav": [1.0, 1.04]}
        ),
        monthly_ic=pl.DataFrame(
            {"year": [2026], "month": [1], "mean_ic": [0.0], "days": [2]}
        ),
    )
    record = FactorEvaluationRunRecord.from_series(
        series,
        provenance=_provenance(evaluation_period=("2026-01-05", "2026-01-06")),
        asset_class="etf",
        adj="none",
        rolling_ir_window=2,
        ic_summary_value=_summary(),
        created_at=_CREATED,
    )
    assert record.dates == ("2026-01-05", "2026-01-06")
    assert record.ic == (0.25, -0.25)
    assert record.rolling_ir == (None, 1.0)
    assert [column.quantile for column in record.quantile_nav] == [1, 2]
    assert record.monthly_ic[0].days == 2
    assert record.label_definition == FACTOR_EVALUATION_LABEL_DEFINITION_V1


def test_store_round_trip_is_byte_stable(store: SQLiteFactorEvaluationRunStore) -> None:
    record = _record()
    stored = store.save(record)
    assert stored == record

    reopened = store.get(record.run_id)
    assert reopened is not None
    assert reopened == record
    assert reopened.payload == record.payload

    listed = store.list_for_factor("fx-momentum-20")
    assert [item.run_id for item in listed] == [record.run_id]


def test_store_replay_converges_on_first_entry(
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    first = store.save(_record())
    # 同一身份的稍后重试：created_at 不同，但收敛回首存条目。
    replay = store.save(replace(_record(), created_at=datetime(2027, 1, 1, tzinfo=UTC)))
    assert replay == first
    assert len(store.list_for_factor("fx-momentum-20")) == 1


def test_store_tampered_payload_fails_closed(
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    record = store.save(_record())
    client = store._sqlite_client
    row = client.fetchone(
        "SELECT payload_json FROM factor_evaluation_run WHERE run_id = ?",
        (record.run_id,),
    )
    assert row is not None
    tampered = str(row["payload_json"]).replace("0.1125", "0.9999")
    client.execute(
        "UPDATE factor_evaluation_run SET payload_json = ? WHERE run_id = ?",
        (tampered, record.run_id),
    )
    client.commit()
    with pytest.raises(EvaluationRunIntegrityError):
        store.get(record.run_id)


def test_store_idempotency_fence_binds_and_rejects_foreign_requests(
    store: SQLiteFactorEvaluationRunStore,
    db_path: Path,
) -> None:
    record = _record()
    store.save(
        record,
        fence=("research_create_factor_evaluation_run", "keyhash-1", "reqhash-1"),
    )
    fence = store.find_fence("research_create_factor_evaluation_run", "keyhash-1")
    assert fence is not None
    assert fence.request_hash == "reqhash-1"
    assert fence.run_id == record.run_id
    assert (
        store.find_fence("research_create_factor_evaluation_run", "keyhash-2") is None
    )
    # 同一运行的稍后重试带新 key：回放路径绑定围栏并提交——用第二个连接
    # 读取同一文件证明提交真实落盘（未提交会泄漏写锁并阻塞后续写入）。
    store.save(
        record,
        fence=("research_create_factor_evaluation_run", "keyhash-2", "reqhash-2"),
    )
    second_pool = SQLitePool(str(db_path))
    try:
        second = SQLiteFactorEvaluationRunStore(SQLiteClient(second_pool))
        late_fence = second.find_fence(
            "research_create_factor_evaluation_run", "keyhash-2"
        )
        assert late_fence is not None
        assert late_fence.run_id == record.run_id
    finally:
        second_pool.close_all()
    # 一个 key 绑定不同请求 → fail closed，不写第二个 run。
    other = replace(_record(), holding_period=10)
    with pytest.raises(EvaluationRunIntegrityError):
        store.save(
            other,
            fence=("research_create_factor_evaluation_run", "keyhash-1", "reqhash-2"),
        )
    assert store.get(other.run_id) is None
    surviving = store.find_fence("research_create_factor_evaluation_run", "keyhash-1")
    assert surviving is not None
    assert surviving.run_id == record.run_id
