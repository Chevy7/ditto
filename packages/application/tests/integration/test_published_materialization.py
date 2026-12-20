"""Derived computation consumes Lake v2 facts under QueryClock."""

from __future__ import annotations

from datetime import date, timedelta
from math import log
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.materialization.runtime_input_provider import (
    RuntimeDerivedInputProvider,
    _previous_session_free_float,
)
from ditto_application.processes.materialization.types import (
    InputContext,
    prepare_input_frame,
)
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.materialization.contracts import (
    DerivedExecutionPlan,
    DerivedMaterializationRequest,
)
from ditto_features.materialization.models import DerivedRunMode, DerivedRunTrigger
from ditto_features.services.derived_catalog_service import DerivedCatalogService
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    fail_lake_dataset,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)


def _seed_materialization_lake(tmp_path: Path):
    fx = build_lake_fixture(tmp_path)
    days = [date(2026, 1, day) for day in (2, 5, 6, 7)]
    seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 10))
    seed_instruments(fx.reference_store, [1], list_dates={1: date(2020, 1, 1)})
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * 4,
            "trade_date": days,
            "close": [10.0, 11.0, 12.0, 13.0],
        }
    )
    write_equity_bars(fx.writer, frame)
    return fx, days


def test_materialization_reads_lake_prices_and_rejects_failed_dataset(
    tmp_path: Path,
) -> None:
    fx, _days = _seed_materialization_lake(tmp_path)
    version = fx.lake_market.version_id("eq_bars_daily")
    provider = RuntimeDerivedInputProvider(
        lake_market=fx.lake_market,
        catalog_service=MagicMock(spec=DerivedCatalogService),
        artifact_root=tmp_path,
    )
    request = DerivedMaterializationRequest(
        derived_id="factor",
        version=1,
        mode=DerivedRunMode.INCREMENTAL,
        request_start="2026-01-06",
        request_end="2026-01-07",
        trigger=DerivedRunTrigger.MANUAL,
        source_snapshot_id=version,
    )
    context = InputContext(
        spec=DerivedSpec(
            id="factor",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="market.close",
            universe_id="equities",
        ),
        request=request,
        plan=DerivedExecutionPlan(
            derived_id="factor",
            version=1,
            profile=MaterializationProfile.SERIES,
            mode=request.mode,
            request_start=request.request_start,
            request_end=request.request_end,
            compute_start="2026-01-04",
            compute_end=request.request_end,
            partitions=("2026",),
            lookback=2,
            requires_full_day=False,
        ),
        dependencies=("market.close",),
    )
    loaded = provider.load_input(context)
    result = loaded.frame.sort("trade_date")
    assert result["close"].to_list() == [10.0, 11.0, 12.0, 13.0]
    assert loaded.data_version_id == version
    fail_lake_dataset(fx, "eq_bars_daily")
    with pytest.raises(AppProcessError, match="failed"):
        provider.assert_usable(loaded)
    with pytest.raises(AppProcessError, match="failed"):
        provider.load_input(context)


def test_materialization_rejects_forward_and_backward_generation_drift(
    tmp_path: Path,
) -> None:
    fx, days = _seed_materialization_lake(tmp_path)
    gen1_version = fx.lake_market.version_id("eq_bars_daily")
    provider = RuntimeDerivedInputProvider(
        lake_market=fx.lake_market,
        catalog_service=MagicMock(spec=DerivedCatalogService),
        artifact_root=tmp_path,
    )
    request = DerivedMaterializationRequest(
        derived_id="factor",
        version=1,
        mode=DerivedRunMode.INCREMENTAL,
        request_start="2026-01-06",
        request_end="2026-01-07",
        trigger=DerivedRunTrigger.MANUAL,
        source_snapshot_id=gen1_version,
    )
    context = InputContext(
        spec=DerivedSpec(
            id="factor",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="market.close",
            universe_id="equities",
        ),
        request=request,
        plan=DerivedExecutionPlan(
            derived_id="factor",
            version=1,
            profile=MaterializationProfile.SERIES,
            mode=request.mode,
            request_start=request.request_start,
            request_end=request.request_end,
            compute_start="2026-01-04",
            compute_end=request.request_end,
            partitions=("2026",),
            lookback=2,
            requires_full_day=False,
        ),
        dependencies=("market.close",),
    )
    loaded_gen1 = provider.load_input(context)
    provider.assert_usable(loaded_gen1)

    # Mutate in-place Lake partition -> generation advances from gen-1 to gen-2.
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1] * 4,
                "trade_date": days,
                "close": [10.0, 11.0, 12.0, 99.0],
            }
        ),
    )
    assert fx.lake_market.version_id("eq_bars_daily") != gen1_version
    with pytest.raises(AppProcessError, match="drifted"):
        provider.assert_usable(loaded_gen1)

    # Pinning a non-existent future generation must also fail closed.
    with pytest.raises(AppProcessError, match="drifted"):
        provider._assert_version_usable("lake-v2:eq_bars_daily:gen-99")


@pytest.mark.pit
def test_free_float_uses_previous_open_session() -> None:
    friday, monday = date(2026, 11, 20), date(2026, 11, 23)
    calendar = pl.DataFrame(
        {"trade_date": [friday, date(2026, 11, 21), monday], "is_open": [1, 0, 1]}
    )
    base = pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "trade_date": [friday, date(2026, 11, 19)],
            "free_float_shares": [200.0, 400.0],
        }
    )
    eligible = _previous_session_free_float(base, calendar)
    assert eligible.select(
        "instrument_id", "trade_date", "free_float_shares"
    ).rows() == [(1, monday, 200.0)]


@pytest.mark.pit
def test_log_free_float_cap_binds_compiled_factor_to_lake_inputs(
    tmp_path: Path,
) -> None:
    fx, _days = _seed_materialization_lake(tmp_path)
    target = date(2026, 1, 7)
    daily_basic = pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [target - timedelta(days=1)],
            "ticker": ["000001.SH"],
            "pe": [10.0],
            "pe_ttm": [10.0],
            "pb": [1.5],
            "ps": [2.0],
            "ps_ttm": [2.0],
            "dividend_yield": [0.02],
            "dividend_yield_ttm": [0.02],
            "total_market_cap": [5000.0],
            "float_market_cap": [4000.0],
            "free_float_shares": [300.0],
            "free_float_turnover_rate": [0.05],
            "volume_ratio": [1.0],
        }
    )
    fx.writer.write_partition("eq_valuation_daily", daily_basic, partition_key="2026")
    version = fx.lake_market.version_id("eq_bars_daily")
    spec = DerivedSpec(
        id="log_free_float_cap",
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression="log(market.close * fundamentals.free_float_shares)",
        universe_id="equities",
    )
    request = DerivedMaterializationRequest(
        derived_id=spec.id,
        version=spec.version,
        mode=DerivedRunMode.INCREMENTAL,
        request_start="2026-01-06",
        request_end=target.isoformat(),
        trigger=DerivedRunTrigger.MANUAL,
        source_snapshot_id=version,
    )
    provider = RuntimeDerivedInputProvider(
        lake_market=fx.lake_market,
        catalog_service=MagicMock(spec=DerivedCatalogService),
        artifact_root=tmp_path,
    )
    compiled = ExpressionCompiler().compile(spec)
    loaded = provider.load_input(
        InputContext(
            spec=spec,
            request=request,
            plan=DerivedExecutionPlan(
                derived_id=spec.id,
                version=spec.version,
                profile=MaterializationProfile.SERIES,
                mode=request.mode,
                request_start=request.request_start,
                request_end=request.request_end,
                compute_start=request.request_start,
                compute_end=request.request_end,
                partitions=("2026",),
                lookback=1,
                requires_full_day=False,
            ),
            dependencies=("market.close", "fundamentals.free_float_shares"),
        )
    )
    assert loaded.data_version_id == version
    prepared = prepare_input_frame(
        frame=loaded.frame,
        spec=spec,
        dependencies=compiled.analysis.dependencies,
    )
    output = compiled.evaluate(prepared).filter(pl.col("trade_date") == target)
    assert output["value"].item() == pytest.approx(log(13.0 * 300.0))
