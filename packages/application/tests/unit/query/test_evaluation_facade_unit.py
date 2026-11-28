"""Factor evaluation through actual canonical data and immutable factor runs."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.evaluation import (
    EvaluationOptions,
    FactorEvaluationFacade,
)
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_features.evaluation.evaluator import FactorEvaluator
from ditto_platform.foundation import SQLiteClient, SQLitePool
from packages.application.tests.published_materialization_support import (
    materialize_factor,
    publish_market_inputs,
)


@pytest.fixture
def sqlite_client():
    schema = (
        Path(__file__).resolve().parents[5]
        / "packages/data/src/ditto_data/scripts/schema.sql"
    )
    pool = SQLitePool(":memory:", schema_path=schema)
    pool.init_schema()
    yield SQLiteClient(pool)
    pool.close()


@pytest.fixture
def evaluation_runtime(sqlite_client, tmp_path):
    days = [date(2026, 1, day) for day in (2, 5, 6, 7, 8, 9, 12)]
    frame = pl.DataFrame(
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
    calendar = pl.DataFrame(
        {"trade_date": pl.date_range(days[0], days[-1], eager=True)}
    ).with_columns(
        pl.col("trade_date").dt.weekday().le(5).cast(pl.Int64).alias("is_open")
    )
    canonical = CanonicalDataService(tmp_path / "canonical")
    version = publish_market_inputs(
        canonical,
        {
            "stock_daily": frame,
            "calendar": calendar,
            "adj_factor": frame.select(
                "instrument_id", "trade_date", pl.lit(1.0).alias("adj_factor")
            ),
        },
    )
    reader, result = materialize_factor(
        sqlite_client,
        tmp_path,
        canonical,
        version,
        factor_id="factor.test",
        expression="market.close",
        start="2026-01-02",
        end="2026-01-12",
    )
    facade = FactorEvaluationFacade(artifact_reader=reader, canonical=canonical)
    return facade, canonical, version, result.run_id


@pytest.mark.parametrize("version", [None, 1])
@pytest.mark.parametrize("kind", ["report", "series"])
def test_actual_evaluation_pins_identity_and_available_decision_dates(
    evaluation_runtime, version, kind
):
    facade, _canonical, data_id, run_id = evaluation_runtime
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
    assert result.input_identity.data_limitations == ("historical reconstruction",)
    period = result.evaluation_period if kind == "report" else result.period
    assert period[0] == "2026-01-05"
    if kind == "report":
        assert result.rank_ic_summary.mean == pytest.approx(1.0)
        assert dict(result.ic_decay)[1] == pytest.approx(1.0)
        assert 20 not in dict(result.ic_decay)
    else:
        assert result.ic["ic"].to_list() == pytest.approx([1.0] * result.ic.height)


@pytest.mark.parametrize("kind", ["report", "series"])
def test_withdrawal_during_calculation_prevents_result(
    evaluation_runtime, monkeypatch, kind
):
    facade, canonical, data_id, _ = evaluation_runtime
    method = "evaluate" if kind == "report" else "evaluate_series"
    original = getattr(FactorEvaluator, method)

    def withdraw(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        canonical.revoke(data_id, "withdrawn during metrics")
        return result

    monkeypatch.setattr(FactorEvaluator, method, withdraw)
    with pytest.raises(AppQueryError, match="revoked"):
        getattr(facade, method)(
            "factor.test", 1, options=EvaluationOptions(holding_period=1, n_quantiles=2)
        )


def test_empty_requested_window_is_explicit_missing_input(evaluation_runtime):
    facade, *_ = evaluation_runtime
    with pytest.raises(AppQueryError) as error:
        facade.evaluate(
            "factor.test",
            1,
            options=EvaluationOptions(start="2026-01-02", end="2026-01-02"),
        )
    assert error.value.details["reason"] == "MATERIALIZED_INPUT_MISSING"


def test_unpublished_factor_is_explicit_failure(evaluation_runtime):
    facade, *_ = evaluation_runtime
    with pytest.raises(AppQueryError):
        facade.evaluate("factor.missing")


def test_actual_cost_option_changes_metrics_without_forging_input(evaluation_runtime):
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
def test_saved_evaluation_and_idempotent_replay_recheck_input(
    evaluation_runtime, sqlite_client, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    from ditto_application.mutation_idempotency import MutationIdempotency
    from ditto_application.processes.research.create_factor_evaluation_run import (
        CreateFactorEvaluationRun,
        CreateFactorEvaluationRunRequest,
    )
    from ditto_application.queries.evidence_contracts import (
        EvidenceTemporalContext,
        FactorEvidenceQuery,
    )
    from ditto_application.queries.factor_evaluation_runs import (
        FactorEvaluationRunQueryService,
    )
    from ditto_features.storage.sqlite.evaluation_run_store import (
        SQLiteFactorEvaluationRunStore,
    )

    facade, canonical, version, _ = evaluation_runtime
    store = SQLiteFactorEvaluationRunStore(sqlite_client)
    store.init_schema()
    at = datetime(2027, 1, 1, tzinfo=UTC)
    written = at
    process = CreateFactorEvaluationRun(
        facade=facade,
        canonical=canonical,
        store=store,
        clock=lambda: written,
    )
    request = CreateFactorEvaluationRunRequest(
        factor_id="factor.test",
        holding_period=1,
        n_quantiles=2,
        rolling_ir_window=2,
        asset_class="stock",
        dataset_id="daily",
        catalog_snapshot_id=version,
        universe="equities",
        idempotency=MutationIdempotency(
            operation_id="evaluation",
            resource_id="factor.test",
            key_hash="a" * 64,
            request_hash="b" * 64,
        ),
    )
    record = process.create(request)
    query = FactorEvaluationRunQueryService(store, canonical)
    assert record.ic_summary is None
    assert query.get("factor.test", record.run_id).ic_summary.valid_days
    assert (
        query.get("factor.test", record.run_id).summary.input_identity
        == record.input_identity
    )
    evidence = FactorEvidenceQuery(
        "factor.test",
        1,
        "daily",
        version,
        "equities",
        *record.provenance.evaluation_period,
    )
    context = EvidenceTemporalContext(at, at, at, version)
    assert query.get_matching_diagnostic(evidence, context) == record
    with pytest.raises(AppQueryError, match="factor_report_not_saved"):
        query.get_matching_diagnostic(replace(evidence, start="2026-01-06"), context)
    written = at + timedelta(microseconds=1)
    later = replace(context, knowledge_cutoff=written)
    process.create(replace(request, n_quantiles=3, idempotency=None))
    assert query.get_matching_diagnostic(evidence, context) == record
    with pytest.raises(AppQueryError, match="factor_report_ambiguous"):
        query.get_matching_diagnostic(evidence, later)
    other = replace(request, universe="other", idempotency=None)
    process.create(other)
    with pytest.raises(AppQueryError, match="factor_report_future"):
        query.get_matching_diagnostic(replace(evidence, universe="other"), context)
    bind = canonical.bind

    def withdraw_after_binding(version_id, **kwargs):
        qualified = bind(version_id, **kwargs)
        canonical.revoke(version_id, "withdrawn while listing results")
        return qualified

    with monkeypatch.context() as patch:
        patch.setattr(canonical, "bind", withdraw_after_binding)
        listed = query.list_recent("factor.test")
        assert (
            listed[0].unavailable_reason
            == "canonical version revoked: withdrawn while listing results"
        )
        assert all(item.sample is None for item in listed)
    with pytest.raises(AppQueryError, match="revoked"):
        query.get("factor.test", record.run_id)
    assert query.list_recent("factor.test") == listed
    with pytest.raises(AppQueryError, match="revoked"):
        query.get_matching_diagnostic(evidence, context)
    with pytest.raises(AppQueryError, match="revoked"):
        process.create(request)
    assert store.get(record.run_id) == record


@pytest.mark.pit
@pytest.mark.parametrize(
    ("adj", "first_known", "values"),
    [
        ("hfq", date(2026, 1, 7), [10.0, 40.0, 90.0]),
        ("qfq", date(2026, 1, 8), [10.0 / 3.0, 40.0 / 3.0, 30.0]),
    ],
)
def test_etf_adjusted_factor_uses_actual_row_and_baseline_disclosures(
    sqlite_client, tmp_path, adj, first_known, values
):
    canonical = CanonicalDataService(tmp_path / "canonical")
    dates = [date(2026, 1, d) for d in [5, 6, 7]]
    bars = pl.DataFrame(
        {"instrument_id": [1] * 3, "trade_date": dates, "close": [10.0, 20.0, 30.0]}
    ).with_columns(pl.col("close").alias(col) for col in ("open", "high", "low"))
    factors = bars.select("instrument_id", "trade_date").with_columns(
        pl.Series("adj_factor", [1.0, 2.0, 3.0]),
        pl.Series(
            "knowledge_date",
            [first_known if adj == "hfq" else dates[0], dates[1], date(2026, 1, 8)],
        ),
    )
    data_id = publish_market_inputs(
        canonical, {"etf_daily": bars, "fund_adj": factors}, asset_class="etf"
    )
    reader, _ = materialize_factor(
        sqlite_client,
        tmp_path,
        canonical,
        data_id,
        factor_id="adjusted",
        expression="etf.close",
        start=str(dates[0]),
        end=str(dates[-1]),
        adj=adj,
    )
    frame = reader.read_publication("adjusted", 1).frame.sort("trade_date")
    assert frame["value"].to_list() == pytest.approx(values)
    assert (
        frame["availability_time"].dt.convert_time_zone("Asia/Shanghai").dt.date()[0]
        == first_known
    )
