"""The NAV reconciliation CLI compares the latest retained disclosure."""

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
import yaml
from ditto_application.commands.quality_reconciliation import ReconcileSourcesHandler
from ditto_application.queries.market import MarketQueryFacade
from ditto_apps.cli.main import app
from ditto_data.observability.metrics import register_metrics
from ditto_data.quality.engine import QualityEngine
from ditto_data.quality.spec import DatasetRules, DQSpec
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.market_service import MarketService
from pytest_mock import MockerFixture
from time_machine import TimeMachineFixture
from typer.testing import CliRunner


@pytest.mark.parametrize("secondary_nav", [2.2, 3.2])
def test_cli_nav_reconciliation_uses_latest_disclosure(
    tmp_path: Path,
    mocker: MockerFixture,
    secondary_nav: float,
    time_machine: TimeMachineFixture,
) -> None:
    register_metrics()
    available = datetime(2026, 11, 2, 10, tzinfo=UTC)
    time_machine.move_to(available, tick=False)
    canonical = CanonicalDataService(tmp_path / "canonical")
    rows = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [date(2026, 10, 30)] * 2,
            "disclosed_on": [date(2026, 10, 31), date(2026, 11, 2)],
            "unit_nav": [2.1365, 2.2],
        }
    ).with_columns(
        pl.lit(available).alias("available_at"),
        pl.col("disclosed_on").alias("knowledge_date"),
        pl.lit("verified-etf-nav").alias("source_snapshot_id"),
    )
    canonical.publish(
        {
            "etf_nav": CanonicalDataset(
                rows, "trade_date", ("instrument_id", "trade_date", "disclosed_on")
            )
        },
        PublicationInputs(
            scope_key="etf_nav",
            source_observations=("verified-etf-nav",),
            source_cutoff=available,
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=(),
        ),
    )
    root = next(
        p
        for p in Path(__file__).resolve().parents
        if (p / "config/default/dq_rules").is_dir()
    )
    rules = yaml.safe_load((root / "config/default/dq_rules/etf_nav.yml").read_text())
    engine = QualityEngine(DQSpec(datasets={"etf_nav": DatasetRules(**rules)}))
    instruments = MagicMock()
    instruments.enrich_with_ticker.side_effect = lambda frame: frame.with_columns(
        ticker=pl.lit("510300")
    )
    resolver = MagicMock()
    resolver.resolve_secondary_ids.return_value = {"510300.SH": 1}
    secondary = MagicMock()
    secondary.fetch_fund_nav.return_value = pl.DataFrame(
        {
            "ticker": ["510300.SH"],
            "trade_date": [date(2026, 10, 30)],
            "unit_nav": [secondary_nav],
        }
    )
    handler = ReconcileSourcesHandler(
        engine=engine,
        secondary_source=MagicMock(),
        comparison_store=MagicMock(),
        instrument_store=instruments,
        secondary_identity_resolver=resolver,
        secondary_fund_nav_source=secondary,
    )
    container = MagicMock()
    container.get.side_effect = {
        ReconcileSourcesHandler: handler,
        MarketQueryFacade: MarketQueryFacade(MagicMock(spec=MarketService), canonical),
        Path: tmp_path,
    }.__getitem__
    mocker.patch(
        "ditto_apps.cli.commands.ops.make_app_container", return_value=container
    )
    result = CliRunner().invoke(
        app, ["ops", "reconcile", "2026-10-30", "--dataset", "etf_nav"]
    )
    assert result.exit_code == 0, result.output
    assert "主源行数: 1" in result.output
    assert "主侧重复键=0" in result.output
    assert f"差异数={int(secondary_nav != 2.2)}" in result.output
    assert f"issues={int(secondary_nav != 2.2)}" in result.output
