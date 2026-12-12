"""End-to-end Lake v2 Parquet -> BacktestRuntimeBuilder -> real trades -> replay."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.artifact_evidence import ArtifactFileLayout
from ditto_application.builders.runtime_builder import (
    PublishedStrategyRuntime,
    StrategyRuntimeBuilder,
)
from ditto_application.builders.service_factory import BacktestRuntimeBuilder
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
    BacktestService,
    BacktestServiceOptions,
)
from ditto_application.processes.execution.prepare_strategy_inputs import (
    PrepareStrategyInputs,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import SQLitePool
from ditto_strategy.alpha.parameters import canonical_parameter_hash
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.spec_codec import adapt_legacy_strategy_spec
from ditto_strategy.alpha.specs import StrategySpec
from ditto_strategy.models import ArtifactKind, StrategySpecRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    fail_lake_dataset,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_index_bars,
)


class _HoldHalf:
    def process(self, frame: pl.DataFrame, context) -> pl.DataFrame:
        _ = context
        return frame.with_columns(pl.lit(0.5).alias("weight"))


def _strategy_spec() -> StrategySpec:
    return StrategySpec(
        strategy_id="lake_bt_flow",
        name="Lake v2 Backtest Flow",
        template="stock_selection",
        universe="a_share_all",
        asset_class="stock",
        params={"rebalance_freq": "daily", "benchmark": "000300.SH"},
        tags=("stock",),
    )


class _RuntimeBuilderStub:
    def __init__(self, spec: StrategySpec) -> None:
        self._spec = spec

    def build_published_runtime(
        self,
        strategy_id: str,
        version: int | None = None,
        *,
        candidate_parameters=(),
        evidence_sink=None,
    ) -> PublishedStrategyRuntime:
        _ = (strategy_id, version, candidate_parameters, evidence_sink)
        v2_spec = adapt_legacy_strategy_spec(self._spec)
        return PublishedStrategyRuntime(
            record=StrategySpecRecord(
                strategy_id=self._spec.strategy_id,
                name=self._spec.name,
                spec_json=asdict(self._spec),
                version=1,
                tags=self._spec.tags,
            ),
            spec=self._spec,
            base_spec=v2_spec,
            resolved_spec=v2_spec,
            pipeline=StrategyPipeline((_HoldHalf(),)),
            base_spec_hash="a" * 64,
            spec_hash="b" * 64,
            parameter_hash=canonical_parameter_hash(()),
            effective_parameters=(),
        )


def _stock_metadata() -> MagicMock:
    listings = {
        1_000_001: {
            "ticker": "000001",
            "exchange": "SZSE",
            "asset_class": "stock",
            "list_date": "2015-01-01",
            "delist_date": None,
        },
        1_000_002: {
            "ticker": "600000",
            "exchange": "SSE",
            "asset_class": "stock",
            "list_date": "2015-01-01",
            "delist_date": None,
        },
        3_000_300: {
            "ticker": "000300",
            "exchange": "SSE",
            "asset_class": "index",
            "list_date": "2005-01-01",
            "delist_date": None,
        },
    }
    tickers = {
        1_000_001: "000001.SZ",
        1_000_002: "600000.SH",
        3_000_300: "000300.SH",
    }
    metadata = MagicMock(spec=MetadataService)
    metadata.resolve_instrument_id.return_value = 3_000_300
    metadata.get_universe.return_value = [1_000_001, 1_000_002]
    metadata.universe.get_constituent_instrument_ids.side_effect = (
        lambda universe_id, asof=None: [1_000_001, 1_000_002]
    )
    metadata.instrument.get_instrument.side_effect = listings.get
    metadata.instrument.get_source_ticker.side_effect = lambda iid, *_: tickers.get(iid)
    return metadata


def _seed_backtest_lake(
    tmp_path: Path,
    *,
    future_poison_price: float | None = None,
    name: str = "bt_lake",
) -> LakeV2Fixture:
    fx = build_lake_fixture(tmp_path, name=name)
    open_days = seed_weekday_calendar(fx.store, date(2025, 7, 1), date(2026, 3, 1))
    seed_instruments(
        fx.store,
        [1_000_001, 1_000_002],
        asset_class="stock",
        list_dates={1_000_001: date(2015, 1, 1), 1_000_002: date(2015, 1, 1)},
        ts_codes={1_000_001: "000001.SZ", 1_000_002: "600000.SH"},
    )
    seed_instruments(
        fx.store,
        [3_000_300],
        asset_class="index",
        list_dates={3_000_300: date(2005, 1, 1)},
        ts_codes={3_000_300: "000300.SH"},
    )
    rows: list[dict[str, object]] = []
    idx_rows: list[dict[str, object]] = []
    for i, day in enumerate(open_days):
        if day > date(2026, 1, 20):
            if future_poison_price is not None and day == date(2026, 1, 21):
                for iid in (1_000_001, 1_000_002):
                    rows.append(
                        {
                            "instrument_id": iid,
                            "trade_date": day,
                            "close": future_poison_price,
                            "open": future_poison_price,
                            "high": future_poison_price,
                            "low": future_poison_price,
                            "pre_close": 10.0,
                            "volume": 1_000_000.0,
                            "amount": future_poison_price * 1_000_000.0,
                        }
                    )
            continue
        p1 = 10.0 + 0.1 * i
        p2 = 20.0 + 0.2 * i
        for iid, px in ((1_000_001, p1), (1_000_002, p2)):
            rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": day,
                    "open": px,
                    "high": px * 1.02,
                    "low": px * 0.98,
                    "close": px,
                    "pre_close": px,
                    "volume": 1_000_000.0,
                    "amount": px * 1_000_000.0,
                    "adj_factor": 1.0,
                    "up_limit": round(px * 1.1, 2),
                    "down_limit": round(px * 0.9, 2),
                }
            )
        idx_rows.append(
            {
                "index_code": "000300.SH",
                "trade_date": day,
                "close": 4000.0 + 5.0 * i,
            }
        )
    write_equity_bars(fx.writer, pl.DataFrame(rows))
    write_index_bars(fx.writer, pl.DataFrame(idx_rows))
    return fx


def _build_runtime_and_run(
    fx: LakeV2Fixture,
    tmp_path: Path,
    *,
    run_id: str,
    artifacts: StrategyArtifactService,
    layout: ArtifactFileLayout,
):
    builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=cast(
            StrategyRuntimeBuilder, _RuntimeBuilderStub(_strategy_spec())
        ),
        metadata_service=_stock_metadata(),
        lake_market=fx.lake_market,
        artifact_service=artifacts,
        evidence_layout=layout,
    )
    catalog_cfg = BacktestCatalogRequestConfig(
        strategy_id="lake_bt_flow",
        strategy_version="1",
        run_id=run_id,
        start_date="2026-01-05",
        end_date="2026-01-16",
        initial_cash=100_000.0,
    )
    runtime = builder.build_published_runtime(config=catalog_cfg, version=1)
    service = BacktestService(
        config=runtime.config,
        pipeline=runtime.pipeline,
        planner=runtime.planner,
        brokerage=runtime.brokerage,
        pre_trade_check=runtime.pre_trade_check,
        data_feed=runtime.data_feed,
        options=BacktestServiceOptions(
            fee_model=runtime.fee_model,
            slippage_model=runtime.slippage_model,
            rule_provider=runtime.rule_provider,
            display_map=runtime.display_map,
            artifact_dir=str(tmp_path / "artifacts"),
            artifact_service=artifacts,
            evidence_layout=layout,
            validate_inputs=runtime.validate_inputs,
        ),
    )
    report = service.run()
    return runtime, report


@pytest.mark.integration
@pytest.mark.pit
def test_lake_v2_backtest_produces_fills_persists_evidence_and_blocks_future_poison(
    tmp_path: Path,
) -> None:
    pool = SQLitePool(str(tmp_path / "artifacts.sqlite"))
    writer = SQLiteStrategyArtifactWriter(pool)
    writer.init_schema()
    artifacts = StrategyArtifactService(
        reader=SQLiteStrategyArtifactReader(pool),
        writer=writer,
    )
    layout = ArtifactFileLayout(tmp_path / "evidence")
    try:
        fx_clean = _seed_backtest_lake(tmp_path, name="clean")
        fx_poison = _seed_backtest_lake(
            tmp_path, future_poison_price=999_999.0, name="poison"
        )
        runtime_clean, report_clean = _build_runtime_and_run(
            fx_clean, tmp_path, run_id="bt-clean", artifacts=artifacts, layout=layout
        )
        _runtime_poison, report_poison = _build_runtime_and_run(
            fx_poison, tmp_path, run_id="bt-poison", artifacts=artifacts, layout=layout
        )

        assert len(report_clean.fill_log) > 0
        assert report_clean.final_nav > 0
        assert runtime_clean.config.data_catalog_identities == (
            fx_clean.lake_market.version_id("equity_daily"),
        )
        # Future sentinel: poisoning 2026-01-21 produces bit-identical NAV & fills.
        assert report_clean.final_nav == pytest.approx(report_poison.final_nav)
        assert len(report_clean.fill_log) == len(report_poison.fill_log)

        saved = artifacts.list_for_runs((report_clean.run_id,))
        kinds = {item.artifact_type for item in saved}
        assert ArtifactKind.BACKTEST_REPORT in kinds
    finally:
        pool.close()


@pytest.mark.integration
@pytest.mark.pit
def test_lake_v2_backtest_fails_closed_when_dataset_watermark_failed(
    tmp_path: Path,
) -> None:
    fx = _seed_backtest_lake(tmp_path)
    fail_lake_dataset(fx, "equity_daily")
    pool = SQLitePool(str(tmp_path / "artifacts.sqlite"))
    writer = SQLiteStrategyArtifactWriter(pool)
    writer.init_schema()
    artifacts = StrategyArtifactService(
        reader=SQLiteStrategyArtifactReader(pool),
        writer=writer,
    )
    try:
        builder = BacktestRuntimeBuilder(
            strategy_runtime_builder=cast(
                StrategyRuntimeBuilder, _RuntimeBuilderStub(_strategy_spec())
            ),
            metadata_service=_stock_metadata(),
            lake_market=fx.lake_market,
            artifact_service=artifacts,
            evidence_layout=ArtifactFileLayout(tmp_path / "evidence"),
        )
        with pytest.raises(AppBuilderError):
            builder.build_published_runtime(
                config=BacktestCatalogRequestConfig(
                    strategy_id="lake_bt_flow",
                    strategy_version="1",
                    run_id="bt-fail",
                    start_date="2026-01-05",
                    end_date="2026-01-16",
                    initial_cash=100_000.0,
                ),
                version=1,
            )
    finally:
        pool.close()


@pytest.mark.integration
@pytest.mark.pit
def test_prepare_strategy_inputs_builds_lake_v2_daily_slice(tmp_path: Path) -> None:
    fx = _seed_backtest_lake(tmp_path)
    stub = _RuntimeBuilderStub(_strategy_spec())
    preparer = PrepareStrategyInputs(
        resolve_runtime=stub.build_published_runtime,
        lake_market=fx.lake_market,
    )
    daily_slice = preparer.prepare("lake_bt_flow", trade_date="2026-01-15", version=1)
    assert daily_slice.trade_date == "2026-01-15"
    assert set(daily_slice.bars) == {
        InstrumentId(1_000_001),
        InstrumentId(1_000_002),
    }
