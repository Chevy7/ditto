"""Single-day inputs bind a publication, never mutable market/identity services."""

from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from ditto_application.builders.runtime_builder import StrategyRuntimeBuilder
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.prepare_strategy_inputs import (
    PrepareStrategyInputs,
)
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_kernel.identity import InstrumentId
from packages.application.tests.unit.process.strategy.ordinary_catalog_support import (
    CatalogProvider,
    catalog_runtime_builder,
    make_metadata,
)

from .test_backtest_runtime_builder_unit import (
    _make_published_strategy_runtime,
    _make_strategy_spec,
)


def _published(
    tmp_path, *, asset_class="etf", required_datasets=(), empty=False, suspended=False
):
    spec = _make_strategy_spec(asset_class=asset_class, universe=f"cn_{asset_class}")
    spec = replace(spec, required_datasets=required_datasets)
    runtime = MagicMock(spec=StrategyRuntimeBuilder)
    runtime.build_published_runtime.return_value = _make_published_strategy_runtime(
        spec, version=2
    )
    metadata = make_metadata(asset_class)
    if empty:
        metadata.get_universe.return_value = []
    provider = CatalogProvider()
    provider.suspended = suspended
    catalog_runtime_builder(
        tmp_path,
        strategy_runtime_builder=runtime,
        metadata_service=metadata,
        data_provider=provider,
        asset_class=asset_class,
        universe=spec.universe,
    )
    canonical = CanonicalDataService(tmp_path / "canonical")
    builder = PrepareStrategyInputs(
        resolve_runtime=runtime.build_published_runtime,
        canonical_data=canonical,
    )
    return builder, canonical, runtime


@pytest.mark.parametrize("asset_class", ["stock", "etf"])
def test_single_day_reads_published_execution_and_identity(tmp_path, asset_class):
    builder, canonical, runtime = _published(tmp_path, asset_class=asset_class)
    bound = canonical.bind(scope_key=f"cn_{asset_class}")
    slice_ = builder.prepare("strategy", trade_date="2026-01-13", version=2)
    assert slice_.data_version_id == bound.version_id
    assert slice_.trade_date == "2026-01-13"
    expected = {1_000_001} if asset_class == "stock" else {2_000_001, 2_000_002}
    assert set(slice_.bars) == expected
    for bar in slice_.bars.values():
        assert (bar.close, bar.prev_close, bar.volume) == (10.0, 10.0, 1_000_000.0)
        assert (bar.limit_up, bar.limit_down) == (11.0, 9.0)
    assert slice_.benchmark_close == 10.0
    assert set(slice_.source_snapshot_ids) == {InstrumentId(iid) for iid in expected}
    runtime.build_published_runtime.assert_called_once_with("strategy", 2)


@pytest.mark.parametrize(
    "scenario", ["missing", "revoked", "window", "source", "empty"]
)
def test_single_day_rejects_unavailable_publication(tmp_path, scenario):
    builder, canonical, runtime = _published(
        tmp_path,
        asset_class="stock" if scenario == "empty" else "etf",
        empty=scenario == "empty",
    )
    if scenario == "revoked":
        canonical.revoke(canonical.bind(scope_key="cn_etf").version_id, "bad source")
    if scenario == "missing":
        builder = PrepareStrategyInputs(
            resolve_runtime=runtime.build_published_runtime,
            canonical_data=CanonicalDataService(tmp_path / "missing"),
        )
    with pytest.raises((AppBuilderError, ValueError)):
        builder.prepare(
            "strategy",
            trade_date="2027-01-13" if scenario == "window" else "2026-01-13",
            source="other" if scenario == "source" else "tushare",
        )


def test_single_day_preserves_experimental_gate(tmp_path):
    builder, _, _ = _published(tmp_path, required_datasets=("cash_flow",))
    with pytest.raises(AppBuilderError, match="cash_flow=experimental"):
        builder.prepare("strategy", trade_date="2026-01-13")


@pytest.mark.parametrize("revoke", [None, "before", "during"])
def test_daily_signal_records_publication_and_rechecks_before_persist(tmp_path, revoke):
    from ditto_application.processes.execution.strategy_input import (
        StrategyInputAssembler,
    )
    from ditto_application.processes.execution.strategy_run_process import (
        StrategyRunMode,
        StrategyRunService,
        StrategyRunServiceConfig,
    )
    from ditto_platform.foundation import SQLitePool
    from ditto_strategy.alpha.pipeline import StrategyPipeline
    from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
        StrategyArtifactService,
    )
    from ditto_strategy.storage.sqlite.services.strategy_run_service import (
        StrategyRunLifecycleStore,
    )
    from ditto_strategy.storage.sqlite.strategy_artifact_store import (
        SQLiteStrategyArtifactReader,
        SQLiteStrategyArtifactWriter,
    )
    from ditto_strategy.storage.sqlite.strategy_run_store import (
        SQLiteStrategyRunReader,
        SQLiteStrategyRunWriter,
    )
    from packages.application.tests.integration.test_canonical_backtest_flow import (
        _HoldHalf,
    )

    builder, canonical, _ = _published(tmp_path)
    slice_ = builder.prepare("strategy", trade_date="2026-01-13")
    version_id = slice_.data_version_id
    assert version_id is not None
    pool = SQLitePool(str(tmp_path / "runs.sqlite"))
    try:
        writer = SQLiteStrategyArtifactWriter(pool)
        writer.init_schema()
        artifacts = StrategyArtifactService(SQLiteStrategyArtifactReader(pool), writer)
        run_writer = SQLiteStrategyRunWriter(pool)
        run_writer.init_schema()
        runs = StrategyRunLifecycleStore(SQLiteStrategyRunReader(pool), run_writer)
        if revoke == "before":
            canonical.revoke(version_id, "incorrect source")
        service = StrategyRunService(
            StrategyRunServiceConfig(
                strategy_id="strategy",
                run_id="daily",
                mode=StrategyRunMode.RECOMMENDATION,
            ),
            StrategyPipeline(
                (
                    _HoldHalf(
                        (lambda: canonical.revoke(version_id, "incorrect source"))
                        if revoke == "during"
                        else None
                    ),
                )
            ),
            StrategyInputAssembler(strategy_id="strategy"),
            canonical_data=canonical,
            artifact_service=artifacts,
            run_service=runs,
        )
        if revoke is None:
            result = service.run(slice_.trade_date, slice_)
            assert result.target.positions == {2_000_001: 0.5, 2_000_002: 0.5}
            assert result.data_version_id == version_id
            signal = artifacts.get_artifact("signal-daily-2026-01-13")
            assert signal is not None
            assert signal.metadata["data_version_id"] == version_id
            run = runs.get_run("daily")
            assert run is not None
            assert run.status == "completed"
        else:
            with pytest.raises(ValueError, match="revoked: incorrect source"):
                service.run(slice_.trade_date, slice_)
            assert artifacts.get_artifact("signal-daily-2026-01-13") is None
            run = runs.get_run("daily")
            assert run is not None
            assert run.status == "failed"
    finally:
        pool.close()


def test_suspended_marks_remain_visible_but_do_not_become_new_signals(tmp_path):
    from ditto_application.processes.execution.strategy_input import (
        StrategyInputAssembler,
    )

    builder, _, _ = _published(tmp_path, asset_class="stock", suspended=True)
    slice_ = builder.prepare("strategy", trade_date="2026-01-13")
    assert slice_.bars[InstrumentId(1_000_001)].is_suspended
    assert slice_.eligible_ids == frozenset()
    bundle = StrategyInputAssembler().assemble(slice_.trade_date, slice_)
    assert bundle.instruments.is_empty()
    assert bundle.market_data.is_empty()
    assert bundle.signal_values is not None
    assert bundle.signal_values.is_empty()


@pytest.mark.pit
def test_daily_strategy_prepares_the_compiled_factor_columns(tmp_path):
    from ditto_application.factor_signal_spec import factor_value_column
    from ditto_application.processes.execution.factor_bridge import FactorBridge

    builder, canonical, runtime = _published(tmp_path)
    runtime.build_published_runtime.return_value = replace(
        runtime.build_published_runtime.return_value,
        compiled_expressions=FactorBridge().compile_and_validate(
            expressions=("close",), weights=(1.0,)
        ),
    )
    prepared = builder.prepare_run("strategy", trade_date="2026-01-13", version=2)
    assert (
        prepared.slice_.data_version_id == canonical.bind(scope_key="cn_etf").version_id
    )
    assert prepared.factor_inputs is not None
    signals = prepared.factor_inputs.signal_values
    assert signals is not None
    assert signals[factor_value_column(0)].to_list() == [10.0, 10.0]
