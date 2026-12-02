"""A missing comparison close can only affect the ordinary momentum report."""

from dataclasses import asdict, replace
from datetime import date
from unittest.mock import MagicMock, patch

import orjson
import polars as pl
import pytest
from ditto_application.artifact_evidence import ArtifactFileLayout
from ditto_application.builders.runtime_builder import StrategyRuntimeBuilder
from ditto_application.builders.service_factory import BacktestRuntimeBuilder
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
    BacktestService,
    BacktestServiceOptions,
)
from ditto_application.processes.ingestion.frozen_history import (
    FreezeScratchLayout,
    FrozenHistoryProvider,
)
from ditto_application.processes.ingestion.prepare_history import (
    HistoryPreparationRequest,
    PrepareCanonicalHistory,
)
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalDataset
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.seeds import SEED_STRATEGY_SPECS
from ditto_strategy.models import StrategySpecRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from packages.application.tests.integration.test_canonical_backtest_flow import (
    _frames,
    _retain,
)
from packages.application.tests.unit.process.strategy.ordinary_catalog_support import (
    make_metadata,
)


@pytest.mark.integration
@pytest.mark.pit
def test_frozen_missing_comparison_close_preserves_the_account(tmp_path):
    missing = date(2014, 10, 15)
    benchmark_id = InstrumentId(3000001)
    metadata = make_metadata("stock")
    metadata.universe.get_constituent_history.return_value = [
        {"instrument_id": 1000001, "effective_from": "2010-01-01", "effective_to": None}
    ]
    metadata.instrument.get_ticker_aliases.return_value = [("000001.SZ", 1000001, True)]
    canonical = CanonicalDataService(tmp_path / "canonical")
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        frames = _frames()
        price = 9.5 + pl.col("trade_date").rank() * 0.01
        frames["stock_daily"] = frames["stock_daily"].with_columns(
            *(price.alias(col) for col in ("open", "high", "low", "close")),
            (price - 0.01).alias("pre_close"),
        )
        frames["stock_limit"] = frames["stock_daily"].select(
            "trade_date",
            "source_ticker",
            (pl.col("pre_close") * 1.10)
            .round(2, mode="half_away_from_zero")
            .alias("up_limit"),
            (pl.col("pre_close") * 0.90)
            .round(2, mode="half_away_from_zero")
            .alias("down_limit"),
        )
        prepare = PrepareCanonicalHistory(
            metadata,
            _retain(SQLiteClient(pool), tmp_path, frames),
            canonical,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
        )
        complete = prepare.run(
            HistoryPreparationRequest(
                "cn_stock",
                "stock",
                "2014-09-01",
                "2014-10-24",
                "2014-10-13",
                benchmark={"000300.SH": benchmark_id},
            )
        )
        bound = canonical.bind(complete)
        datasets = {}
        for name, definition in bound.manifest.datasets.items():
            frame = canonical.read(bound, name)
            if name == "index_daily":
                frame = frame.filter(pl.col("trade_date") != missing)
            datasets[name] = CanonicalDataset(
                frame,
                definition.date_column,
                definition.key_columns,
                definition.time_semantics,
            )
        gap = canonical.publish(datasets, bound.manifest.inputs)
        assert complete != gap
        spec = replace(
            SEED_STRATEGY_SPECS["seed_stock_price_momentum"], universe="cn_stock"
        )
        catalog = MagicMock()
        catalog.get_spec.return_value = StrategySpecRecord(
            strategy_id=spec.strategy_id,
            name=spec.name,
            version=1,
            spec_json=asdict(spec),
        )
        strategy_builder = StrategyRuntimeBuilder(catalog_service=catalog)
        writer = SQLiteStrategyArtifactWriter(pool)
        writer.init_schema()
        artifacts = StrategyArtifactService(SQLiteStrategyArtifactReader(pool), writer)
        layout = ArtifactFileLayout(tmp_path / "evidence")
        builder = BacktestRuntimeBuilder(
            artifact_service=artifacts,
            evidence_layout=layout,
            strategy_runtime_builder=strategy_builder,
            metadata_service=metadata,
            canonical_data=canonical,
        )
        config = BacktestCatalogRequestConfig(
            strategy_id=spec.strategy_id,
            strategy_version="1",
            start_date="2014-10-13",
            end_date="2014-10-20",
            initial_cash=100_000,
            rebalance_freq="weekly",
        )

        def run(version, run_id):
            runtime = builder.build_published_runtime(
                config=replace(
                    config,
                    data_catalog_identities=(f"canonical:{version}",),
                    run_id=run_id,
                ),
                version=1,
            )
            return BacktestService(
                runtime.config,
                runtime.pipeline,
                runtime.planner,
                runtime.brokerage,
                runtime.pre_trade_check,
                runtime.data_feed,
                BacktestServiceOptions(
                    compiled_expressions=runtime.compiled_expressions,
                    rule_provider=runtime.rule_provider,
                    fee_model=runtime.fee_model,
                    artifact_service=artifacts,
                    evidence_layout=layout,
                    artifact_dir=str(tmp_path / "reports"),
                ),
            ).run()

        full = run(complete, "full")
        assert full.benchmark_series
        assert full.fill_log
        limited = run(gap, "gap")
        _assert_matching_account(full, limited)
        report = orjson.loads(
            (tmp_path / "reports/gap/backtest_report.json").read_bytes()
        )
        assert report["benchmark_gap"] == {
            "benchmark_id": benchmark_id,
            "benchmark_ticker": "000300.SH",
            "missing_dates": ["2014-10-15"],
            "reason": "missing_benchmark_close",
        }
        # A resumed prefix queries the run's original publication, including a
        # recorded gap even when a later publication contains that close.
        prefix = ["2014-10-14", "2014-10-15"]
        original = FrozenHistoryProvider.from_publication(
            canonical, canonical.bind(gap)
        )
        assert original.restored_benchmark_closes(
            benchmark_id, prefix, allow_missing=True
        ) == {"2014-10-14": 10.0}
        _assert_index_timing_requires_all_closes(strategy_builder, spec, run, gap)
        with pytest.raises(ValueError, match="missing backtest member/date"):
            builder.build_published_runtime(
                config=replace(
                    config,
                    data_catalog_identities=(f"canonical:{gap}",),
                    benchmark_id=benchmark_id,
                ),
                version=1,
            )
    finally:
        pool.close()


def _assert_matching_account(full, limited):
    assert limited.nav_series == full.nav_series
    assert limited.account_series == full.account_series
    assert [_fill_economics(fill) for fill in limited.fill_log] == [
        _fill_economics(fill) for fill in full.fill_log
    ]
    assert not limited.benchmark_series
    assert limited.alpha_stats.beta is None
    assert limited.alpha_stats.tracking_error is None
    assert limited.alpha_stats.alpha_annualized is None
    assert limited.alpha_stats.information_ratio is None


def _fill_economics(fill):
    fields = asdict(fill)
    del fields["order_id"], fields["fill_id"]
    return fields


def _assert_index_timing_requires_all_closes(strategy_builder, spec, run, version):
    class IndexTiming(StrategyPipeline):
        def run(self, context, input_bundle):
            if input_bundle.benchmark_close is None:
                raise AssertionError(
                    "incomplete timing inputs reached signal generation"
                )
            return super().run(context, input_bundle)

    runtime = strategy_builder.build_published_runtime(spec.strategy_id, 1)
    timing = replace(runtime, pipeline=IndexTiming(runtime.pipeline.stages))
    with patch.object(strategy_builder, "build_published_runtime", return_value=timing):
        with pytest.raises(ValueError, match="missing backtest member/date"):
            run(version, "index-timing")
