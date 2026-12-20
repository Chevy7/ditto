"""Single-day inputs bind Lake v2 + QueryClock, never mutable market services."""

from __future__ import annotations

from dataclasses import replace
from typing import Literal
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.builders.runtime_builder import StrategyRuntimeBuilder
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.prepare_strategy_inputs import (
    PrepareStrategyInputs,
)
from ditto_data.catalog.lake_catalog_store import LakeCommitRecord
from ditto_kernel.identity import InstrumentId
from ditto_strategy.alpha.context import StrategyContext
from packages.application.tests.lake_v2_test_support import build_lake_fixture
from packages.application.tests.unit.process.strategy.ordinary_catalog_support import (
    CatalogProvider,
    _seed_lake_from_provider,
    make_metadata,
)

from .test_backtest_runtime_builder_unit import (
    _make_published_strategy_runtime,
    _make_strategy_spec,
)


class _HoldHalf:
    name = "hold_half"

    def process(self, frame: pl.DataFrame, context: StrategyContext) -> pl.DataFrame:
        del context
        return frame.with_columns(pl.lit(0.5).alias("weight"))


def _published(
    tmp_path,
    *,
    asset_class: Literal["stock", "etf"] = "etf",
    required_datasets=(),
    empty=False,
    suspended=False,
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
    fx = _seed_lake_from_provider(
        tmp_path,
        metadata_service=metadata,
        data_provider=provider,
        asset_class=asset_class,
        universe=spec.universe,
    )
    builder = PrepareStrategyInputs(
        resolve_runtime=runtime.build_published_runtime,
        lake_market=fx.lake_market,
        metadata_service=metadata,
    )
    return builder, fx, runtime


@pytest.mark.parametrize("asset_class", ["stock", "etf"])
def test_single_day_reads_lake_v2_execution_and_identity(tmp_path, asset_class):
    builder, fx, runtime = _published(tmp_path, asset_class=asset_class)
    ds_key = "etf_bars_nav_daily" if asset_class == "etf" else "eq_bars_daily"
    slice_ = builder.prepare("strategy", trade_date="2026-01-13", version=2)
    assert slice_.data_version_id == fx.lake_market.version_id(ds_key)
    assert slice_.trade_date == "2026-01-13"
    expected = {1_000_001} if asset_class == "stock" else {2_000_001, 2_000_002}
    assert set(slice_.bars) == expected
    for bar in slice_.bars.values():
        assert (bar.close, bar.prev_close, bar.volume) == (10.0, 10.0, 1_000_000.0)
        assert (bar.limit_up, bar.limit_down) == (11.0, 9.0)
    assert slice_.benchmark_close == 10.0
    assert set(slice_.source_snapshot_ids) == {InstrumentId(iid) for iid in expected}
    runtime.build_published_runtime.assert_called_once_with("strategy", 2)


@pytest.mark.parametrize("scenario", ["missing", "failed", "window", "empty"])
def test_single_day_rejects_unavailable_lake_state(tmp_path, scenario):
    builder, fx, runtime = _published(
        tmp_path,
        asset_class="stock" if scenario == "empty" else "etf",
        empty=scenario == "empty",
    )
    if scenario == "failed":
        fx.catalog_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="etf_bars_nav_daily",
                partition_key="2026",
                wave="wave1",
                latest_business_date=None,
                row_count=0,
                checksum_sha256="f" * 64,
                status="failed",
                degraded_reason="bad source",
            )
        )
    if scenario == "missing":
        empty_fx = build_lake_fixture(tmp_path, name="missing_lake")
        builder = PrepareStrategyInputs(
            resolve_runtime=runtime.build_published_runtime,
            lake_market=empty_fx.lake_market,
            metadata_service=make_metadata("etf"),
        )
    with pytest.raises((AppBuilderError, ValueError)):
        builder.prepare(
            "strategy",
            trade_date="2027-01-13" if scenario == "window" else "2026-01-13",
        )


def test_single_day_preserves_experimental_gate(tmp_path):
    builder, _, _ = _published(tmp_path, required_datasets=("cash_flow",))
    with pytest.raises(AppBuilderError, match="cash_flow=experimental"):
        builder.prepare("strategy", trade_date="2026-01-13")


def test_daily_signal_records_lake_version_and_persists(tmp_path):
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

    builder, fx, _ = _published(tmp_path)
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
        service = StrategyRunService(
            StrategyRunServiceConfig(
                strategy_id="strategy",
                run_id="daily",
                mode=StrategyRunMode.RECOMMENDATION,
            ),
            StrategyPipeline((_HoldHalf(),)),
            StrategyInputAssembler(strategy_id="strategy"),
            lake_market=fx.lake_market,
            artifact_service=artifacts,
            run_service=runs,
        )
        result = service.run(slice_.trade_date, slice_)
        assert result.target.positions == {2_000_001: 0.5, 2_000_002: 0.5}
        assert result.data_version_id == version_id
        signal = artifacts.get_artifact("signal-daily-2026-01-13")
        assert signal is not None
        assert signal.metadata["data_version_id"] == version_id
        run = runs.get_run("daily")
        assert run is not None
        assert run.status == "completed"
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

    builder, fx, runtime = _published(tmp_path)
    runtime.build_published_runtime.return_value = replace(
        runtime.build_published_runtime.return_value,
        compiled_expressions=FactorBridge().compile_and_validate(
            expressions=("close",), weights=(1.0,)
        ),
    )
    prepared = builder.prepare_run("strategy", trade_date="2026-01-13", version=2)
    assert prepared.slice_.data_version_id == fx.lake_market.version_id(
        "etf_bars_nav_daily"
    )
    assert prepared.factor_inputs is not None
    signals = prepared.factor_inputs.signal_values
    assert signals is not None
    assert signals[factor_value_column(0)].to_list() == [10.0, 10.0]


@pytest.mark.unit
@pytest.mark.pit
def test_prepare_run_scopes_custom_universe_and_fails_closed_when_empty(tmp_path):
    """PrepareStrategyInputs resolves custom universe at as_of and fails closed."""
    spec = _make_strategy_spec(asset_class="etf", universe="custom_focus_etf")
    runtime = MagicMock(spec=StrategyRuntimeBuilder)
    runtime.build_published_runtime.return_value = _make_published_strategy_runtime(
        spec, version=2
    )
    metadata = make_metadata("etf")
    fx = _seed_lake_from_provider(
        tmp_path,
        metadata_service=metadata,
        data_provider=CatalogProvider(),
        asset_class="etf",
        universe=spec.universe,
    )

    # Custom universe restricts to ONLY 2_000_001 on 2026-01-13 (2_000_002 excluded!)
    metadata.universe.get_constituent_instrument_ids.side_effect = (
        lambda uid, asof=None: [2_000_001] if asof == "2026-01-13" else []
    )
    builder = PrepareStrategyInputs(
        resolve_runtime=runtime.build_published_runtime,
        lake_market=fx.lake_market,
        metadata_service=metadata,
    )
    prepared = builder.prepare_run("strategy", trade_date="2026-01-13", version=2)
    assert set(prepared.slice_.bars) == {InstrumentId(2_000_001)}

    # Empty custom universe on 2026-01-14 MUST fail closed!
    with pytest.raises(AppBuilderError, match="custom universe"):
        builder.prepare_run("strategy", trade_date="2026-01-14", version=2)

    # Missing MetadataService on custom universe MUST also fail closed!
    unwired = PrepareStrategyInputs(
        resolve_runtime=runtime.build_published_runtime,
        lake_market=fx.lake_market,
    )
    with pytest.raises(AppBuilderError, match="MetadataService"):
        unwired.prepare_run("strategy", trade_date="2026-01-13", version=2)
