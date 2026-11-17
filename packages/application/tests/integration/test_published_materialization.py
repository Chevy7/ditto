"""Derived computation consumes an exact publication and its real knowledge times."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.processes.materialization.runtime_input_provider import (
    RuntimeDerivedInputProvider,
)
from ditto_application.processes.materialization.types import InputContext
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.materialization.contracts import (
    DerivedExecutionPlan,
    DerivedMaterializationRequest,
)
from ditto_features.materialization.models import DerivedRunMode, DerivedRunTrigger
from ditto_features.services.derived_catalog_service import DerivedCatalogService


def _publish(service, *, correction=0.0):
    days = [date(2026, 1, day) for day in (2, 5, 6, 7)]
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * 4,
            "trade_date": days,
            "knowledge_date": [day + timedelta(days=1) for day in days],
            "source_snapshot_id": [f"source-{correction}"] * 4,
            "close": [10.0 + correction, 11.0, 12.0, 13.0],
        }
    )
    return service.publish(
        {
            "stock_daily": CanonicalDataset(
                frame, "trade_date", ("instrument_id", "trade_date")
            )
        },
        PublicationInputs(
            source_observations=(f"source-{correction}",),
            source_cutoff=datetime(2026, 1, 8, tzinfo=UTC),
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=("historical reconstruction",),
            scope_key="equities",
            context={
                "asset_class": "stock",
                "source": "tushare",
                "start": "2026-01-02",
                "end": "2026-01-07",
                "execution_start": "2026-01-02",
                "ticker_ids": {"000001.SZ": 1},
                "benchmark_ids": {},
                "members": ["000001.SZ"],
                "sample_pool": {},
                "roster": [{"instrument_id": 1}],
                "membership_intervals": [],
                "sources": [],
                "status_coverage": {},
                "cash_dividends": [],
                "share_conversions": [],
            },
        ),
    )


def test_materialization_pins_prices_knowledge_and_rejects_revocation(tmp_path):
    service = CanonicalDataService(tmp_path / "canonical")
    original = _publish(service)
    _publish(service, correction=999.0)
    provider = RuntimeDerivedInputProvider(
        canonical=service,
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
        source_snapshot_id=f"canonical:{original}",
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
    result = loaded.frame
    # Whole published prefix preserves exact observations across weekend/holiday gaps.
    assert result["close"].to_list() == [10.0, 11.0, 12.0, 13.0]
    assert result.filter(
        pl.col("availability_time") <= datetime(2026, 1, 2, 15, tzinfo=UTC)
    ).is_empty()
    assert loaded.data_version_id == original
    assert loaded.data_limitations == ("historical reconstruction",)
    service.revoke(original, "corrected source")
    with pytest.raises(ValueError, match="revoked"):
        provider.assert_usable(loaded)
    with pytest.raises(ValueError, match="revoked"):
        provider.load_input(context)
