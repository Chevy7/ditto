"""Domain rules and persistence for immutable factor evaluation run records."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast

import polars as pl
import pytest
from ditto_features.errors import EvaluationRunIntegrityError
from ditto_features.evaluation.input_identity import FactorEvaluationInput
from ditto_features.evaluation.r3_diagnostics_identity import (
    R3FactorDiagnosticsProvenance,
)
from ditto_features.evaluation.report import ICSummary
from ditto_features.evaluation.run_records import (
    FACTOR_EVALUATION_LABEL_DEFINITION_V2,
    FACTOR_EVALUATION_LABEL_DEFINITION_V7,
    FACTOR_EVALUATION_LABEL_DEFINITION_V8,
    FactorEvaluationRunRecord,
    MonthlyIcObservation,
    QuantileNavPath,
)
from ditto_features.evaluation.sample import (
    FactorDailyCoverage,
    FactorEvaluationSample,
    FactorLabelExclusion,
    GrossForwardReturns,
    QuantileForwardReturns,
)
from ditto_features.evaluation.series import FactorEvaluationSeries
from ditto_features.storage.sqlite.evaluation_run_store import (
    _GET_RUN,
    _INSERT_FENCE,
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
        input_identity=FactorEvaluationInput(
            "1" * 64, "factor-run", "2" * 64, ("historical reconstruction",)
        ),
        provenance=_provenance(),
        asset_class="etf",
        adj="none",
        holding_period=5,
        n_quantiles=2,
        rolling_ir_window=2,
        label_definition=FACTOR_EVALUATION_LABEL_DEFINITION_V2,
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
        input_identity=FactorEvaluationInput(
            "1" * 64, "factor-run", "2" * 64, ("historical reconstruction",)
        ),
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
    assert record.label_definition == FACTOR_EVALUATION_LABEL_DEFINITION_V2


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
    client.execute(
        "UPDATE factor_evaluation_run SET payload_json = ? WHERE run_id = ?",
        ("{broken", record.run_id),
    )
    client.commit()
    with pytest.raises(EvaluationRunIntegrityError):
        tuple(
            store.iter_diagnostics(
                factor_id="fx-momentum-20",
                factor_version=1,
                dataset_id="dataset-fx",
                universe="etf-fixture",
                data_version_id="1" * 64,
                period=(None, None),
            )
        )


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


# 泄漏的写事务会让第二个连接池在 busy_timeout（5s）后报 database is
# locked；回滚及时则远快于该预算。
_WRITE_LOCK_WAIT_BUDGET_SECONDS = 2.0


def _save_from_second_pool_immediately(
    db_path: Path,
    record: FactorEvaluationRunRecord,
    *,
    fence: tuple[str, str, str] | None = None,
) -> None:
    """另一连接池立即写同一文件成功——写锁已释放、无幻影未提交行。"""
    started = time.monotonic()
    pool = SQLitePool(str(db_path))
    try:
        second = SQLiteFactorEvaluationRunStore(SQLiteClient(pool))
        assert second.save(record, fence=fence).run_id == record.run_id
        if fence is not None:
            bound = second.find_fence(fence[0], fence[1])
            assert bound is not None
            assert bound.run_id == record.run_id
    finally:
        pool.close_all()
    assert time.monotonic() - started < _WRITE_LOCK_WAIT_BUDGET_SECONDS


def test_store_invalid_json_payload_fails_closed_as_integrity_error(
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    record = store.save(_record())
    client = store._sqlite_client
    # 未闭合字符串字面量——真正的非法 JSON：重哈希处的 json_loads 直接
    # 抛 JSONDecodeError（ValueError 族），必须收敛为完整性拒绝而不是裸 500。
    client.execute(
        "UPDATE factor_evaluation_run SET payload_json = ? WHERE run_id = ?",
        ('"{oops', record.run_id),
    )
    client.commit()
    with pytest.raises(EvaluationRunIntegrityError):
        store.get(record.run_id)


def test_store_reads_legacy_orjson_small_float_payload_hash(
    store: SQLiteFactorEvaluationRunStore,
) -> None:
    import hashlib

    from ditto_features.evaluation.run_records import record_payload_hash
    from ditto_platform.foundation import legacy_orjson_compat_bytes

    payload = dict(_record().payload)
    payload["legacy_small_floats"] = {"p_value": 1e-6, "fee": 0.00001}
    record = store.save(FactorEvaluationRunRecord.from_payload(payload))
    legacy_bytes = legacy_orjson_compat_bytes(payload)
    assert b"0.00001" in legacy_bytes
    assert b"1e-6" in legacy_bytes
    legacy_hash = hashlib.sha256(legacy_bytes).hexdigest()
    assert legacy_hash != record_payload_hash(record)

    client = store._sqlite_client
    client.execute(
        "UPDATE factor_evaluation_run SET payload_json = ?, payload_hash = ? "
        "WHERE run_id = ?",
        (legacy_bytes.decode("utf-8"), legacy_hash, record.run_id),
    )
    client.commit()
    loaded = store.get(record.run_id)
    assert loaded is not None
    assert loaded.run_id == record.run_id


def test_from_payload_short_evaluation_period_fails_closed() -> None:
    """畸形短序列（下标越界）也收敛为 not decodable，不裸 IndexError 逃逸。"""
    payload = dict(_record().payload)
    provenance = dict(cast("dict[str, object]", payload["provenance"]))
    provenance["evaluation_period"] = ["2026-01-05"]
    payload["provenance"] = provenance
    with pytest.raises(ValueError, match="not decodable"):
        FactorEvaluationRunRecord.from_payload(payload)


def test_save_verify_read_failure_rolls_back_and_releases_write_lock(
    store: SQLiteFactorEvaluationRunStore,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _record()
    client = store._sqlite_client
    original = client.fetchone
    run_reads = {"count": 0}

    def fetchone_locked_on_verify(
        sql: str, params: list[object] | tuple[object, ...] | None = None
    ) -> object:
        if sql == _GET_RUN:
            run_reads["count"] += 1
            if run_reads["count"] == 2:
                # save() 内 INSERT 之后的核对读：此处 database is locked。
                raise sqlite3.OperationalError("database is locked")
        return original(sql, params)

    monkeypatch.setattr(client, "fetchone", fetchone_locked_on_verify)
    with pytest.raises(sqlite3.OperationalError):
        store.save(record)
    assert client.conn.in_transaction is False
    # 幻影 run 已随回滚消失。
    assert store.get(record.run_id) is None
    _save_from_second_pool_immediately(db_path, record)


def test_save_fence_insert_failure_rolls_back_and_releases_write_lock(
    store: SQLiteFactorEvaluationRunStore,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _record()
    client = store._sqlite_client
    original = client.execute

    def execute_locked_on_fence_insert(
        sql: str, params: list[object] | tuple[object, ...] | None = None
    ) -> object:
        if sql == _INSERT_FENCE:
            raise sqlite3.OperationalError("database is locked")
        return original(sql, params)

    monkeypatch.setattr(client, "execute", execute_locked_on_fence_insert)
    fence = ("research_create_factor_evaluation_run", "keyhash-x", "reqhash-x")
    with pytest.raises(sqlite3.OperationalError):
        store.save(record, fence=fence)
    assert client.conn.in_transaction is False
    assert store.get(record.run_id) is None
    assert store.find_fence(fence[0], fence[1]) is None
    _save_from_second_pool_immediately(db_path, record, fence=fence)


def test_replay_fence_bind_failure_rolls_back_and_releases_write_lock(
    store: SQLiteFactorEvaluationRunStore,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = store.save(_record())
    client = store._sqlite_client
    original = client.execute

    def execute_fails_after_fence_insert(
        sql: str, params: list[object] | tuple[object, ...] | None = None
    ) -> object:
        # 围栏 INSERT 真实执行（写事务已打开），随后报 database is locked——
        # 失败落在突变中途，回滚必须把已插的围栏行一并撤销。
        result = original(sql, params)
        if sql == _INSERT_FENCE:
            raise sqlite3.OperationalError("database is locked")
        return result

    monkeypatch.setattr(client, "execute", execute_fails_after_fence_insert)
    fence = ("research_create_factor_evaluation_run", "keyhash-replay", "reqhash-r")
    with pytest.raises(sqlite3.OperationalError):
        # 已存 run 的重试路径：只补绑围栏，其突变中途失败同样不得泄漏写事务。
        store.save(record, fence=fence)
    assert client.conn.in_transaction is False
    assert store.find_fence(fence[0], fence[1]) is None
    _save_from_second_pool_immediately(db_path, record, fence=fence)


def test_final_input_validation_failure_rolls_back_run_and_fence(store):
    calls = 0

    def validate():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ValueError("input withdrawn during persistence")

    record = _record()
    with pytest.raises(ValueError, match="withdrawn"):
        store.save(record, fence=("evaluation", "key", "request"), validate=validate)
    assert calls == 2
    assert store.get(record.run_id) is None
    assert store.find_fence("evaluation", "key") is None
    assert store.save(record) == record


def test_exact_input_changes_saved_evaluation_identity():
    record = _record()
    for changed in (
        replace(record.input_identity, data_version_id="3" * 64),
        replace(record.input_identity, factor_run_id="corrected-factor-run"),
        replace(record.input_identity, factor_manifest_hash="4" * 64),
    ):
        assert replace(record, input_identity=changed).run_id != record.run_id


def _decision_day_record(
    *, unmatured_member: bool = False
) -> FactorEvaluationRunRecord:
    """Four members in two groups; each of the last two days loses a label."""
    days = tuple(date(2026, 1, day) for day in (5, 6, 7, 8))
    # (priced, unmatured, expired unpriced) per day. Day 3 optionally keeps an
    # unmatured member, which no carried series date is allowed to have.
    third = (2, 1, 1) if unmatured_member else (3, 0, 1)
    outcomes = ((4, 0, 0), (4, 0, 0), third, (3, 0, 1))
    third_unpriced = FactorLabelExclusion(
        trade_date=days[2],
        exit_date=date(2026, 1, 14),
        reason="exit_unpriced",
        instrument_ids=(1,),
    )
    return replace(
        _base_record(),
        schema_version=8,
        label_definition=FACTOR_EVALUATION_LABEL_DEFINITION_V8,
        sample=FactorEvaluationSample(
            asset_class="etf",
            scope_key="equities",
            source="test",
            source_observations=("test-source",),
            knowledge_cutoff=_CREATED,
            sample_hash="5" * 64,
            instrument_count=4,
            candidate_count=16,
            valid_value_count=16,
            labeled_count=sum(row[0] for row in outcomes),
            null_value_count=0,
            nonfinite_value_count=0,
            unaligned_count=0,
            eligible_count=16,
            missing_row_count=0,
            immature_label_count=sum(row[1] for row in outcomes),
            unpriced_label_count=sum(row[2] for row in outcomes),
            daily_coverage=tuple(
                FactorDailyCoverage(
                    trade_date=day,
                    eligible_count=4,
                    candidate_count=4,
                    valid_value_count=4,
                    labeled_count=priced,
                    immature_label_count=immature,
                    unpriced_label_count=unpriced,
                    nontradable_label_count=0,
                )
                for day, (priced, immature, unpriced) in zip(
                    days, outcomes, strict=True
                )
            ),
        ),
        gross_forward_returns=GrossForwardReturns(
            label_end_dates=tuple(date(2026, 1, day) for day in (12, 13, 14, 15)),
            quantiles=(
                QuantileForwardReturns(
                    quantile=1,
                    returns=(0.01, 0.02, 0.03, 0.04),
                    sample_counts=(2, 2, 1, 2),
                    expected_counts=(2, 2, 2, 2),
                ),
                QuantileForwardReturns(
                    quantile=2,
                    returns=(0.03, 0.04, 0.05, 0.06),
                    sample_counts=(2, 2, 1 if unmatured_member else 2, 1),
                    expected_counts=(2, 2, 2, 2),
                ),
            ),
            spread=(0.02, 0.02, 0.02, 0.02),
            instruments=("1", "2", "3", "4"),
            label_exclusions=(
                third_unpriced,
                *(
                    (
                        FactorLabelExclusion(
                            trade_date=days[2],
                            exit_date=None,
                            reason="immature",
                            instrument_ids=(2,),
                        ),
                    )
                    if unmatured_member
                    else ()
                ),
                FactorLabelExclusion(
                    trade_date=days[3],
                    exit_date=date(2026, 1, 15),
                    reason="exit_unpriced",
                    instrument_ids=(4,),
                ),
            ),
        ),
    )


def _former_payload(record: FactorEvaluationRunRecord) -> dict[str, object]:
    """The same series as stored before groups were fixed at the decision date."""
    payload = dict(record.payload)
    gross = dict(cast("dict[str, object]", payload["gross_forward_returns"]))
    gross["quantiles"] = [
        {key: value for key, value in column.items() if key != "expected_counts"}
        for column in cast("list[dict[str, object]]", gross["quantiles"])
    ]
    return {
        **payload,
        "schema_version": 7,
        "return_definition": {
            **cast("dict[str, object]", payload["return_definition"]),
            "label_definition": FACTOR_EVALUATION_LABEL_DEFINITION_V7,
        },
        "gross_forward_returns": gross,
    }


def test_decision_day_groups_form_their_own_run_identity() -> None:
    record = _decision_day_record()
    assert record.label_definition == FACTOR_EVALUATION_LABEL_DEFINITION_V8
    # The former priced-only grouping of the same series keeps a separate identity.
    former = FactorEvaluationRunRecord.from_payload(_former_payload(record))
    assert former.run_id != record.run_id
    assert FactorEvaluationRunRecord.from_payload(record.payload) == record


def test_former_report_reopens_with_its_original_method() -> None:
    record = _decision_day_record()
    gross = cast("GrossForwardReturns", record.gross_forward_returns)
    reopened = FactorEvaluationRunRecord.from_payload(_former_payload(record))
    assert reopened.schema_version == 7
    assert reopened.label_definition == FACTOR_EVALUATION_LABEL_DEFINITION_V7
    assert reopened.gross_forward_returns is not None
    assert reopened.gross_forward_returns.quantiles == tuple(
        column.model_copy(update={"expected_counts": None})
        for column in gross.quantiles
    )
    assert reopened.gross_forward_returns.spread == gross.spread


def test_decision_day_groups_must_match_the_daily_coverage() -> None:
    record = _decision_day_record()
    gross = cast("GrossForwardReturns", record.gross_forward_returns)
    low, high = gross.quantiles

    def regroup(*columns: QuantileForwardReturns) -> None:
        replace(
            record,
            gross_forward_returns=gross.model_copy(update={"quantiles": columns}),
        )

    # More members assigned than the day has finite values.
    with pytest.raises(ValueError, match="decision-day coverage"):
        regroup(
            low.model_copy(update={"expected_counts": (3, 2, 2, 2)}),
            high,
        )
    # Day totals still add up, but a label is priced without a group member.
    with pytest.raises(ValueError, match="expected counts are inconsistent"):
        regroup(
            low.model_copy(update={"sample_counts": (1, 2, 1, 2)}),
            high.model_copy(update={"sample_counts": (3, 2, 2, 1)}),
        )
    # A series date absent from the daily coverage.
    sample = cast("FactorEvaluationSample", record.sample)
    coverage = cast("tuple[FactorDailyCoverage, ...]", sample.daily_coverage)
    with pytest.raises(ValueError, match="decision-day coverage"):
        replace(
            record, sample=sample.model_copy(update={"daily_coverage": coverage[1:]})
        )
    # An unmatured decision date cannot carry group returns.
    with pytest.raises(ValueError, match="decision-day coverage"):
        _decision_day_record(unmatured_member=True)
    # The former schema never carried decision-day counts.
    with pytest.raises(ValueError, match="differ from its schema"):
        replace(
            record,
            schema_version=7,
            label_definition=FACTOR_EVALUATION_LABEL_DEFINITION_V7,
        )


def test_series_with_decision_day_counts_freezes_as_schema_eight() -> None:
    saved = _decision_day_record()
    gross = cast("GrossForwardReturns", saved.gross_forward_returns)
    dates = list(_DATES)
    series = FactorEvaluationSeries(
        input_identity=saved.input_identity,
        factor_id="fx-momentum-20",
        factor_version=1,
        period=("2026-01-05", "2026-01-08"),
        holding_period=5,
        n_quantiles=2,
        n_dates=4,
        ic=pl.DataFrame({"trade_date": dates, "ic": list(_IC)}),
        rolling_ir=pl.DataFrame(
            {"trade_date": dates, "rolling_ir": [None, None, 0.5, -1.5]}
        ),
        quantile_nav=pl.DataFrame(
            {"trade_date": dates, "q_1": [None] * 4, "q_2": [None] * 4}
        ),
        ls_nav=pl.DataFrame({"trade_date": dates, "ls_nav": [None] * 4}),
        monthly_ic=pl.DataFrame(
            {"year": [2026], "month": [1], "mean_ic": [0.0], "days": [4]}
        ),
        sample=saved.sample,
        gross_forward_returns=gross,
    )

    def freeze(current: FactorEvaluationSeries) -> FactorEvaluationRunRecord:
        return FactorEvaluationRunRecord.from_series(
            current,
            provenance=_provenance(),
            asset_class="etf",
            adj="none",
            rolling_ir_window=2,
            ic_summary_value=_summary(),
            created_at=_CREATED,
        )

    record = freeze(series)
    assert record.schema_version == 8
    assert record.run_id == saved.run_id
    former = freeze(
        replace(
            series,
            gross_forward_returns=gross.model_copy(
                update={
                    "quantiles": tuple(
                        column.model_copy(update={"expected_counts": None})
                        for column in gross.quantiles
                    )
                }
            ),
        )
    )
    assert former.schema_version == 7
    assert former.run_id != record.run_id


def test_runs_share_one_question_only_when_the_grouping_method_differs() -> None:
    corrected = _decision_day_record()
    former = FactorEvaluationRunRecord.from_payload(_former_payload(corrected))
    assert corrected.same_research_question_as(former)
    assert former.same_research_question_as(corrected)

    gross = cast("GrossForwardReturns", corrected.gross_forward_returns)
    sample = cast("FactorEvaluationSample", corrected.sample)
    empty_group = QuantileForwardReturns(
        quantile=3,
        returns=(None,) * len(corrected.dates),
        sample_counts=(0,) * len(corrected.dates),
        expected_counts=(0,) * len(corrected.dates),
    )
    for name, changed in (
        (
            "materialized run",
            replace(
                corrected,
                input_identity=replace(
                    corrected.input_identity, factor_run_id="another-factor-run"
                ),
            ),
        ),
        (
            "manifest",
            replace(
                corrected,
                input_identity=replace(
                    corrected.input_identity, factor_manifest_hash="4" * 64
                ),
            ),
        ),
        (
            "canonical version",
            replace(
                corrected,
                input_identity=replace(
                    corrected.input_identity, data_version_id="3" * 64
                ),
            ),
        ),
        (
            "sample",
            replace(
                corrected, sample=sample.model_copy(update={"sample_hash": "6" * 64})
            ),
        ),
        (
            "factor",
            replace(corrected, provenance=_provenance(factor_id="fx-other")),
        ),
        (
            "factor version",
            replace(corrected, provenance=_provenance(factor_version=2)),
        ),
        (
            "dataset",
            replace(corrected, provenance=_provenance(dataset_id="dataset-other")),
        ),
        ("pool", replace(corrected, provenance=_provenance(universe="etf-other"))),
        (
            "window",
            replace(
                corrected,
                provenance=_provenance(evaluation_period=("2026-01-06", "2026-01-08")),
            ),
        ),
        # The record pins the asset class to its sample, so both change together.
        (
            "asset class",
            replace(
                corrected,
                asset_class="stock",
                sample=sample.model_copy(update={"asset_class": "stock"}),
            ),
        ),
        ("adjustment", replace(corrected, adj="hfq")),
        ("holding period", replace(corrected, holding_period=10)),
        (
            "quantiles",
            replace(
                corrected,
                n_quantiles=3,
                gross_forward_returns=gross.model_copy(
                    update={"quantiles": (*gross.quantiles, empty_group)}
                ),
            ),
        ),
        ("rolling window", replace(corrected, rolling_ir_window=3)),
        ("cost note", replace(corrected, provenance=_provenance(cost_bps=5.0))),
    ):
        assert not changed.same_research_question_as(former), name
    # Without sample evidence two runs cannot prove one question.
    assert not _record().same_research_question_as(_record())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("factor_version", 2),
        ("dataset_id", "dataset-other"),
        ("universe", "etf-other"),
        ("catalog_snapshot_id", "9" * 64),
        ("evaluation_period", ("2026-01-05", "2026-01-07")),
        ("input_version", "9" * 64),
    ],
)
def test_evidence_key_is_what_one_saved_read_matches(store, field, value) -> None:
    # The save-side check trusts this key: every field a read matches on is in it.
    base = replace(
        _decision_day_record(), provenance=_provenance(catalog_snapshot_id="1" * 64)
    )
    other = (
        replace(
            base, input_identity=replace(base.input_identity, data_version_id=value)
        )
        if field == "input_version"
        else replace(base, provenance=_provenance(**{field: value}))
    )
    assert other.evidence_key != base.evidence_key
    # Only a new data version may still link a report to the one it was rebuilt from.
    assert other.revises_the_data_version_of(base) is (
        field in ("catalog_snapshot_id", "input_version")
    )
    # The same key under other conditions is not a data-version revision.
    assert not base.revises_the_data_version_of(base)
    for record in (base, other):
        store.save(record)
    provenance = base.provenance
    assert [
        record.run_id
        for record in store.iter_diagnostics(
            factor_id=provenance.factor_id,
            factor_version=provenance.factor_version,
            dataset_id=provenance.dataset_id,
            universe=provenance.universe,
            data_version_id=provenance.catalog_snapshot_id,
            period=provenance.evaluation_period,
        )
    ] == [base.run_id]
