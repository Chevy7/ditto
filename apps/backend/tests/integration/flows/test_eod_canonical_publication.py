"""Real EOD publication/recovery must keep one data version through activation."""

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from ditto_application.builders.service_factory import StrategyServiceFactory
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.eod_coordinator import (
    DatasetReadiness,
    EodStrategyRequest,
)
from ditto_application.processes.execution.manual_sizing import (
    AShareTradeDateResolver,
    ManualSizingService,
)
from ditto_application.processes.execution.manual_sizing_context import (
    ManualSizingContext,
    ManualSizingContexts,
)
from ditto_application.processes.execution.prepare_strategy_inputs import (
    PrepareStrategyInputs,
)
from ditto_application.processes.execution.signal_package import SignalPackagePublisher
from ditto_application.processes.execution.signal_snapshot import (
    PositionReader,
    SignalSnapshotProcess,
)
from ditto_application.processes.execution.strategy_input import StrategyInputAssembler
from ditto_application.processes.execution.strategy_run_process import (
    StrategyFacade,
    StrategyRunService,
)
from ditto_apps.jobs.flows import eod
from ditto_data.services.canonical_data import CanonicalDataset
from ditto_strategy.alpha.pipeline import StrategyPipeline
from packages.application.tests.integration.test_canonical_backtest_flow import (
    _HoldHalf,
)
from packages.application.tests.integration.test_signal_package_atomicity import (
    _run_service,
    _stores,
)
from packages.application.tests.unit.process.strategy import (
    test_strategy_slice_builder_unit as daily_support,
)


@pytest.mark.integration
@pytest.mark.parametrize("failure", [None, "source", "sizing", "finalize"])
def test_eod_keeps_published_inputs_through_recovery_and_finalization(
    tmp_path, monkeypatch, failure
):
    _, canonical, runtime = daily_support._published(tmp_path)
    bound = canonical.bind(scope_key="cn_etf")
    pool, trade, artifacts = _stores(tmp_path)
    try:
        runs = _run_service(pool)
        builder = PrepareStrategyInputs(
            resolve_runtime=runtime.build_published_runtime,
            canonical_data=canonical,
            artifact_service=artifacts,
        )
        dates = AShareTradeDateResolver(trading_days=(), canonical_data=canonical)
        publisher = SignalPackagePublisher(
            snapshot_process=SignalSnapshotProcess(
                position_reader=MagicMock(
                    spec=PositionReader, get_current_positions=lambda _: {}
                ),
                sizing_service=ManualSizingService(),
            ),
            intent_port=trade,
            fill_port=trade,
            date_resolver=dates,
            artifact_service=artifacts,
            canonical_data=canonical,
        )

        def service(*, config, **_):
            return StrategyRunService(
                config,
                StrategyPipeline((_HoldHalf(),)),
                StrategyInputAssembler(strategy_id="strategy"),
                canonical_data=canonical,
                artifact_service=artifacts,
                run_service=runs,
            )

        facade = StrategyFacade(
            factory=MagicMock(
                spec=StrategyServiceFactory,
                build_strategy_run_service_from_catalog=service,
            ),
            slice_builder=builder,
        )

        def sizing(request):
            assert request.data_version_id == bound.version_id
            assert request.intended_trade_date == "2026-01-14"
            if failure == "sizing":
                canonical.revoke(bound.version_id, "revoked during sizing")
            return ManualSizingContexts(
                account_id="manual",
                sleeve_id="manual-manual-strategy",
                contexts={
                    iid: ManualSizingContext(
                        nav=100000,
                        current_quantity=0,
                        available_quantity=0,
                        cash_available=100000,
                        reference_price=10,
                    )
                    for iid in request.instrument_ids
                },
            )

        finalize = publisher.finalize

        def checked_finalize(package):
            if failure == "finalize":
                canonical.revoke(bound.version_id, "revoked before activation")
            return finalize(package)

        monkeypatch.setattr(publisher, "finalize", checked_finalize)
        bundle = SimpleNamespace(
            strategy_facade=facade,
            run_service=runs,
            signal_package_publisher=publisher,
            sizing_context_builder=SimpleNamespace(build=sizing),
            trade_date_resolver=dates,
        )
        monkeypatch.setattr(eod, "create_strategy_bundle", lambda: nullcontext(bundle))

        def run_eod():
            return eod._run_strategies(
                "2026-01-13",
                dataset_states={
                    "etf_daily": DatasetReadiness(
                        dataset="etf_daily",
                        status="ready",
                        snapshot_id="other-source"
                        if failure == "source"
                        else "synthetic:2000001",
                    )
                },
                strategy=EodStrategyRequest("strategy", "2", ("etf_daily",)),
                account_id="manual",
                source="tushare",
                allow_experimental_data=False,
            )

        outcomes, success = run_eod()
        key = "eod-2026-01-13-strategy-2"
        binding = artifacts.get_artifact(f"{key}:published_inputs")
        assert binding is not None
        assert binding.metadata["data_version_id"] == bound.version_id
        if failure:
            assert success is False
            assert outcomes[0]["status"] == "failed"
            assert not any(
                row.status == "active" and row.artifact_type == "signal_package"
                for row in artifacts.list_artifacts()
            )
            return
        assert success is True
        package = publisher.find_staged(
            strategy_id="strategy", run_id=key, signal_date="2026-01-13"
        )
        assert package is not None
        assert package.data_version_id == bound.version_id
        assert len(package.intents) == 2
        payload = artifacts.get_artifact(package.artifact_id)
        assert payload is not None
        business_payload = payload.metadata["business_payload"]
        assert isinstance(business_payload, dict)
        assert business_payload["data_version_id"] == bound.version_id
        _assert_eod_recovery_uses_original(
            canonical, bound, run_eod, publisher, package
        )
    finally:
        pool.close()


def _assert_eod_recovery_uses_original(canonical, bound, run_eod, publisher, package):
    datasets = {
        name: CanonicalDataset(
            canonical.read(bound, name),
            definition.date_column,
            definition.key_columns,
            definition.time_semantics,
        )
        for name, definition in bound.manifest.datasets.items()
    }
    corrected = canonical.publish(
        datasets, bound.manifest.inputs.model_copy(update={"code_hash": "b" * 64})
    )
    assert corrected != bound.version_id
    _, success = run_eod()
    assert success is True
    restored = publisher.find_staged(
        strategy_id="strategy", run_id=package.run_id, signal_date="2026-01-13"
    )
    assert restored is not None
    assert restored.data_version_id == bound.version_id
    assert restored.checksum == package.checksum
    canonical.revoke(bound.version_id, "original revoked")
    _, success = run_eod()
    assert success is False


@pytest.mark.pit
def test_eod_resolves_one_version_and_rejects_a_late_publication(tmp_path, monkeypatch):
    from ditto_application.processes.execution import prepare_strategy_inputs

    now = datetime(2026, 1, 13, 15, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)

    monkeypatch.setattr(prepare_strategy_inputs, "datetime", Clock)
    _, canonical, runtime = daily_support._published(tmp_path)
    original = canonical.bind(scope_key="cn_etf")
    datasets = {
        name: CanonicalDataset(
            canonical.read(original, name),
            definition.date_column,
            definition.key_columns,
            definition.time_semantics,
        )
        for name, definition in original.manifest.datasets.items()
    }
    inputs = original.manifest.inputs
    on_time = canonical.publish(
        datasets,
        inputs.model_copy(
            update={
                "source_cutoff": datetime(2026, 1, 13, 14, tzinfo=UTC),
                "code_hash": "e" * 64,
            }
        ),
    )
    pool, _, artifacts = _stores(tmp_path)
    try:
        builder = PrepareStrategyInputs(
            resolve_runtime=runtime.build_published_runtime,
            canonical_data=canonical,
            artifact_service=artifacts,
        )
        request = {
            "strategy_id": "strategy",
            "trade_date": "2026-01-13",
            "run_id": "eod-pin",
            "source": "tushare",
            "version": 2,
        }
        selected = builder.publication_for_eod(**request, admit=lambda _: False)
        assert selected.version_id == on_time
        assert artifacts.get_artifact("eod-pin:published_inputs") is None
        assert (
            builder.publication_for_eod(**request, admit=lambda _: True).version_id
            == on_time
        )
        assert "etf_daily" in selected.dataset_sources
        canonical.publish(
            datasets,
            inputs.model_copy(
                update={
                    "source_cutoff": datetime(2026, 1, 14, 0, tzinfo=UTC),
                    "code_hash": "f" * 64,
                }
            ),
        )
        now = datetime(2026, 1, 14, 1, tzinfo=UTC)
        with pytest.raises(AppBuilderError, match="unavailable by close"):
            builder.publication_for_eod(**{**request, "run_id": "unbound-late-day"})
        assert builder.publication_for_eod(**request).version_id == on_time
        slice_ = builder.prepare(
            **request,
            data_version_id=selected.version_id,
        )
        assert slice_.data_version_id == on_time
        assert builder.publication_for_eod(**request).version_id == on_time
    finally:
        pool.close()
