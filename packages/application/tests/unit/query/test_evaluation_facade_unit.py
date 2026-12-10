"""Factor evaluation through actual canonical data and immutable factor runs."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from itertools import permutations
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import orjson
import polars as pl
import pytest
from ditto_application.exceptions import AppCommandError, AppQueryError
from ditto_application.mutation_idempotency import build_mutation_idempotency
from ditto_application.processes.research.create_factor_evaluation_run import (
    CreateFactorEvaluationRun,
    CreateFactorEvaluationRunRequest,
)
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_application.queries.evaluation import (
    EvaluationOptions,
    FactorEvaluationFacade,
)
from ditto_application.queries.evidence_contracts import (
    EvidenceTemporalContext,
    FactorEvidenceQuery,
)
from ditto_application.queries.experiments import ExperimentQueryFacade
from ditto_application.queries.factor_evaluation_runs import (
    FactorEvaluationRunQueryService,
)
from ditto_application.queries.research_evidence import ResearchEvidenceQueryFacade
from ditto_application.queries.strategy import StrategyQueryFacade
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_features.errors import EvaluationRunIntegrityError
from ditto_features.evaluation.evaluator import FactorEvaluator
from ditto_features.evaluation.run_records import FactorEvaluationRunRecord
from ditto_features.storage.sqlite.evaluation_run_store import (
    SQLiteFactorEvaluationRunStore,
    record_payload_hash_of_json,
)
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


def _market_frames() -> dict[str, pl.DataFrame]:
    """Seven sessions of three stocks; the higher the close, the faster it drifts."""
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
    return {
        "stock_daily": frame,
        "calendar": calendar,
        "adj_factor": frame.select(
            "instrument_id", "trade_date", pl.lit(1.0).alias("adj_factor")
        ),
    }


@pytest.fixture
def evaluation_runtime(sqlite_client, tmp_path):
    canonical = CanonicalDataService(tmp_path / "canonical")
    version = publish_market_inputs(canonical, _market_frames())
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


_PUBLISHED_AT = datetime(2027, 1, 1, tzinfo=UTC)
_FIRST_SAVE_AT = datetime(2027, 1, 2, tzinfo=UTC)
_NEXT_DAY = timedelta(days=1)


class _EvaluationLedger:
    """The real save entry, store and query service behind one published factor."""

    def __init__(
        self,
        runtime: tuple[FactorEvaluationFacade, CanonicalDataService, str, str],
        sqlite_client: SQLiteClient,
    ) -> None:
        facade, canonical, version, _ = runtime
        self.canonical = canonical
        self.version = version
        self.written = _FIRST_SAVE_AT
        self.store = SQLiteFactorEvaluationRunStore(sqlite_client)
        self.store.init_schema()
        self.process = CreateFactorEvaluationRun(
            facade=facade,
            canonical=canonical,
            store=self.store,
            clock=lambda: self.written,
        )
        self.query = FactorEvaluationRunQueryService(self.store, canonical)
        self.request = CreateFactorEvaluationRunRequest(
            factor_id="factor.test",
            holding_period=1,
            n_quantiles=2,
            rolling_ir_window=2,
            asset_class="stock",
            dataset_id="daily",
            catalog_snapshot_id=version,
            universe="equities",
        )
        self.evidence = FactorEvidenceQuery(
            "factor.test", 1, "daily", version, "equities"
        )

    def create(self, **changes: object) -> FactorEvaluationRunRecord:
        return self.process.create(replace(self.request, **changes))

    def matching(
        self,
        knowledge_cutoff: datetime,
        *,
        publication_cutoff: datetime = _PUBLISHED_AT,
    ) -> FactorEvaluationRunRecord:
        return self.query.get_matching_diagnostic(
            self.evidence,
            EvidenceTemporalContext(
                knowledge_cutoff, knowledge_cutoff, publication_cutoff, self.version
            ),
        )

    def saved(self) -> list[str]:
        return [item.run_id for item in self.store.list_for_factor("factor.test")]


@pytest.fixture
def evaluation_ledger(evaluation_runtime, sqlite_client) -> _EvaluationLedger:
    return _EvaluationLedger(evaluation_runtime, sqlite_client)


@contextmanager
def _grouped_after_pricing(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Save the pre-fix report: same sample and labels, groups drawn after pricing."""
    evaluate_series = FactorEvaluationFacade.evaluate_series

    def former_series(self, *args, **kwargs):
        series = evaluate_series(self, *args, **kwargs)
        gross = series.gross_forward_returns
        if gross is None:
            return series
        return replace(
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

    with monkeypatch.context() as patch:
        patch.setattr(FactorEvaluationFacade, "evaluate_series", former_series)
        yield


def _ambiguous(ledger: _EvaluationLedger, knowledge_cutoff: datetime) -> None:
    with pytest.raises(AppQueryError, match="factor_report_ambiguous") as error:
        ledger.matching(knowledge_cutoff)
    assert error.value.details["code"] == "EVIDENCE_IDENTITY_REQUIRED"


@pytest.mark.pit
def test_same_question_correction_takes_its_reports_place_once_visible(
    evaluation_ledger, monkeypatch
):
    with _grouped_after_pricing(monkeypatch):
        former = evaluation_ledger.create()
    evaluation_ledger.written += _NEXT_DAY
    corrected = evaluation_ledger.create(corrects_run_id=former.run_id)
    assert (former.schema_version, corrected.schema_version) == (7, 8)
    assert corrected.input_identity == former.input_identity
    assert corrected.sample == former.sample

    # The saved correction is a future sentinel until the caller's clock reaches it.
    assert evaluation_ledger.matching(former.created_at) == former
    assert (
        evaluation_ledger.matching(corrected.created_at - timedelta(microseconds=1))
        == former
    )
    assert evaluation_ledger.matching(corrected.created_at) == corrected


@pytest.mark.pit
def test_correction_keeps_the_publication_clock_and_reopens_by_run_id(
    evaluation_ledger, monkeypatch
):
    with _grouped_after_pricing(monkeypatch):
        former = evaluation_ledger.create()
    evaluation_ledger.written += _NEXT_DAY
    corrected = evaluation_ledger.create(corrects_run_id=former.run_id)
    late = corrected.created_at + _NEXT_DAY
    # A late knowledge cutoff does not publish the sample.
    with pytest.raises(AppQueryError, match="factor_report_future"):
        evaluation_ledger.matching(
            late, publication_cutoff=_PUBLISHED_AT - timedelta(microseconds=1)
        )
    reopened = partial(evaluation_ledger.query.get, "factor.test")
    assert reopened(former.run_id).summary.label_definition.endswith(".v7")
    assert reopened(corrected.run_id).summary.corrects_run_id == former.run_id
    evaluation_ledger.canonical.revoke(evaluation_ledger.version, "withdrawn")
    for read in (
        lambda: reopened(former.run_id),
        lambda: reopened(corrected.run_id),
        lambda: evaluation_ledger.matching(late),
    ):
        with pytest.raises(AppQueryError, match="revoked"):
            read()


def test_two_visible_corrections_of_one_report_stay_ambiguous(
    evaluation_ledger, monkeypatch
):
    with _grouped_after_pricing(monkeypatch):
        former = evaluation_ledger.create()
    evaluation_ledger.written += _NEXT_DAY
    first = evaluation_ledger.create(corrects_run_id=former.run_id)
    evaluation_ledger.written += _NEXT_DAY
    # The former method saved again under the same claim forks the correction.
    with _grouped_after_pricing(monkeypatch):
        second = evaluation_ledger.create(corrects_run_id=former.run_id)
    assert len({first.run_id, second.run_id, former.run_id}) == 3
    assert evaluation_ledger.matching(first.created_at) == first
    _ambiguous(evaluation_ledger, second.created_at)


@pytest.mark.pit
def test_correction_chain_resolves_to_its_visible_tip_whatever_the_store_returns_first(
    evaluation_ledger, monkeypatch
):
    with _grouped_after_pricing(monkeypatch):
        tips = [evaluation_ledger.create()]
    for _ in range(2):
        evaluation_ledger.written += _NEXT_DAY
        tips.append(evaluation_ledger.create(corrects_run_id=tips[-1].run_id))
    stream = evaluation_ledger.store.iter_diagnostics

    def permuted(order, **match):
        rows = list(stream(**match))
        return iter(rows[index] for index in order)

    for order in permutations(range(len(tips))):
        with monkeypatch.context() as patch:
            patch.setattr(
                evaluation_ledger.store, "iter_diagnostics", partial(permuted, order)
            )
            for tip in tips:
                assert evaluation_ledger.matching(tip.created_at) == tip


def test_mismatched_correction_on_record_does_not_hide_its_target(evaluation_ledger):
    former = evaluation_ledger.create()
    evaluation_ledger.written += _NEXT_DAY
    other_question = evaluation_ledger.create(holding_period=2)
    # Stored before saves checked the question: another holding period claims the
    # former report. It stays an independent candidate instead of replacing it.
    mismatched = evaluation_ledger.store.save(
        replace(
            other_question,
            corrects_run_id=former.run_id,
            created_at=former.created_at + timedelta(hours=1),
        )
    )
    _ambiguous(evaluation_ledger, mismatched.created_at)


@pytest.mark.parametrize(
    "changes",
    [
        {"holding_period": 2},
        {"n_quantiles": 3},
        {"rolling_ir_window": 3},
        {"adj": "qfq"},
        {"cost_bps": 5.0},
    ],
    ids=["holding period", "quantiles", "rolling window", "adjustment", "cost"],
)
def test_changed_conditions_cannot_claim_to_correct_the_same_key(
    evaluation_ledger, changes
):
    former = evaluation_ledger.create()
    evaluation_ledger.written += _NEXT_DAY
    independent = evaluation_ledger.create(**changes)
    assert (
        independent.provenance.evaluation_period == former.provenance.evaluation_period
    )
    with pytest.raises(AppCommandError) as error:
        evaluation_ledger.create(**changes, corrects_run_id=former.run_id)
    assert error.value.details["code"] == "EVALUATION_CORRECTION_TARGET_INVALID"
    assert evaluation_ledger.saved() == [independent.run_id, former.run_id]


def test_correction_of_another_window_keeps_its_link_and_replaces_nothing(
    evaluation_ledger,
):
    former = evaluation_ledger.create()
    evaluation_ledger.written += _NEXT_DAY
    other_window = evaluation_ledger.create(
        holding_period=2, start="2026-01-07", corrects_run_id=former.run_id
    )
    assert other_window.corrects_run_id == former.run_id
    assert other_window.provenance.evaluation_period != (
        former.provenance.evaluation_period
    )
    # Outside its target's key the link is a source note: each window is read alone,
    # and a query spanning both still finds two independent reports.
    start, end = other_window.provenance.evaluation_period
    read_window = partial(
        evaluation_ledger.query.get_matching_diagnostic,
        replace(evaluation_ledger.evidence, start=start, end=end),
        EvidenceTemporalContext(
            evaluation_ledger.written,
            evaluation_ledger.written,
            _PUBLISHED_AT,
            evaluation_ledger.version,
        ),
    )
    assert read_window() == other_window
    _ambiguous(evaluation_ledger, evaluation_ledger.written)


def test_revision_across_canonical_versions_leaves_the_former_key_to_its_report(
    evaluation_ledger, sqlite_client, tmp_path
):
    former = evaluation_ledger.create()
    corrected_version = publish_market_inputs(
        evaluation_ledger.canonical,
        _market_frames(),
        source_observations=("corrected-source",),
    )
    materialize_factor(
        sqlite_client,
        tmp_path,
        evaluation_ledger.canonical,
        corrected_version,
        factor_id="factor.test",
        expression="market.close",
        start="2026-01-02",
        end="2026-01-12",
    )
    evaluation_ledger.written += _NEXT_DAY
    revision = evaluation_ledger.create(
        corrects_run_id=former.run_id, catalog_snapshot_id=corrected_version
    )
    assert revision.input_identity.data_version_id == corrected_version
    assert corrected_version != evaluation_ledger.version
    # The relation only records where the revision came from.
    assert evaluation_ledger.matching(evaluation_ledger.written) == former
    read_revision = partial(
        evaluation_ledger.query.get_matching_diagnostic,
        replace(evaluation_ledger.evidence, catalog_snapshot_id=corrected_version),
        EvidenceTemporalContext(
            evaluation_ledger.written,
            evaluation_ledger.written,
            _PUBLISHED_AT,
            corrected_version,
        ),
    )
    assert read_revision() == revision
    evaluation_ledger.canonical.revoke(evaluation_ledger.version, "withdrawn")
    with pytest.raises(AppQueryError, match="revoked"):
        evaluation_ledger.matching(evaluation_ledger.written)
    with pytest.raises(AppQueryError, match="revoked"):
        evaluation_ledger.query.get("factor.test", former.run_id)
    assert read_revision() == revision


def test_correction_retry_converges_and_its_key_cannot_drop_the_target(
    evaluation_ledger, monkeypatch
):
    with _grouped_after_pricing(monkeypatch):
        former = evaluation_ledger.create()
    evaluation_ledger.written += _NEXT_DAY

    def key(target: str | None):
        # The route hashes the body, so the correction target belongs to the key.
        return build_mutation_idempotency(
            operation_id="research_create_factor_evaluation_run",
            resource_id="factor-evaluation:factor.test",
            raw_key="correction",
            request_payload={"corrects_run_id": target},
        )

    corrected = evaluation_ledger.create(
        corrects_run_id=former.run_id, idempotency=key(former.run_id)
    )
    evaluation_ledger.written += _NEXT_DAY
    assert (
        evaluation_ledger.create(
            corrects_run_id=former.run_id, idempotency=key(former.run_id)
        )
        == corrected
    )
    assert evaluation_ledger.create(corrects_run_id=former.run_id) == corrected
    with pytest.raises(AppCommandError) as error:
        evaluation_ledger.create(idempotency=key(None))
    assert error.value.details["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert evaluation_ledger.saved() == [corrected.run_id, former.run_id]


def test_independent_report_beside_an_explicit_correction_stays_ambiguous(
    evaluation_ledger, monkeypatch
):
    with _grouped_after_pricing(monkeypatch):
        former = evaluation_ledger.create()
    evaluation_ledger.written += _NEXT_DAY
    independent = evaluation_ledger.create()
    evaluation_ledger.written += _NEXT_DAY
    corrected = evaluation_ledger.create(corrects_run_id=former.run_id)
    assert corrected.run_id != independent.run_id
    assert evaluation_ledger.matching(former.created_at) == former
    _ambiguous(evaluation_ledger, independent.created_at)
    # Filling in the target later adds a run; the first save is not merged away.
    _ambiguous(evaluation_ledger, corrected.created_at)
    assert evaluation_ledger.store.get(independent.run_id) == independent
    assert evaluation_ledger.store.count_for_factor("factor.test") == 3


def _research_evidence(ledger: _EvaluationLedger) -> ResearchEvidenceQueryFacade:
    """The public evidence reader over the real query; its other kinds stay unused."""
    return ResearchEvidenceQueryFacade(
        experiment_query=cast(
            "ExperimentQueryFacade", MagicMock(spec=ExperimentQueryFacade)
        ),
        factor_evaluation=ledger.query,
        strategy_query=cast("StrategyQueryFacade", MagicMock(spec=StrategyQueryFacade)),
        backtest_query=cast("BacktestQueryFacade", MagicMock(spec=BacktestQueryFacade)),
    )


@pytest.mark.pit
def test_research_evidence_names_the_corrected_run_once_it_is_visible(
    evaluation_ledger, monkeypatch
):
    with _grouped_after_pricing(monkeypatch):
        former = evaluation_ledger.create()
    reopened = partial(evaluation_ledger.query.get, "factor.test")
    assert reopened(former.run_id).summary.run_id == former.run_id
    evaluation_ledger.written += _NEXT_DAY
    corrected = evaluation_ledger.create(corrects_run_id=former.run_id)

    def evidence(at: datetime):
        return _research_evidence(evaluation_ledger).get_factor_evidence(
            query=evaluation_ledger.evidence,
            context=EvidenceTemporalContext(
                at, at, _PUBLISHED_AT, evaluation_ledger.version
            ),
        )

    assert evidence(former.created_at).artifact_refs[0].artifact_id == former.run_id
    sealed = evidence(corrected.created_at)
    assert sealed.artifact_refs[0].artifact_id == corrected.run_id
    assert sealed.lineage[-1] == f"evaluation:{corrected.run_id}"
    report = cast("dict[str, object]", sealed.payload.value["factor_evaluation"])
    assert report["schema_version"] == 8
    assert report["corrects_run_id"] == former.run_id


def test_rollback_fails_the_factor_list_but_still_reopens_the_former_report(
    evaluation_ledger, sqlite_client, monkeypatch
):
    with _grouped_after_pricing(monkeypatch):
        former = evaluation_ledger.create()
    # A reader from before a method bump meets its row. This code stands in as
    # that reader against schema 9: the list must fail, the older report reopen.
    payload = {
        **former.payload,
        "schema_version": 9,
        "return_definition": {
            **cast("dict[str, object]", former.payload["return_definition"]),
            "label_definition": f"{former.label_definition[:-1]}9",
        },
    }
    payload_json = orjson.dumps(payload, option=orjson.OPT_SORT_KEYS).decode()
    newer_id = f"factor-evaluation:sha256:{'9' * 64}"
    sqlite_client.execute(
        "INSERT INTO factor_evaluation_run "
        "(run_id, factor_id, created_at, payload_hash, payload_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            newer_id,
            "factor.test",
            former.created_at.isoformat(),
            record_payload_hash_of_json(payload_json),
            payload_json,
        ),
    )
    sqlite_client.commit()
    reopened = partial(evaluation_ledger.query.get, "factor.test")
    assert reopened(former.run_id).summary.run_id == former.run_id
    for read in (
        lambda: reopened(newer_id),
        lambda: evaluation_ledger.query.recent_page("factor.test", limit=20),
        lambda: evaluation_ledger.matching(evaluation_ledger.written),
    ):
        with pytest.raises(EvaluationRunIntegrityError):
            read()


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
