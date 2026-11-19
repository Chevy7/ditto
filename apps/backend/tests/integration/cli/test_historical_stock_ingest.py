"""Public single-stock command with isolated storage and a deterministic source."""

from datetime import date
from pathlib import Path
from shutil import copyfile
from unittest.mock import Mock

import polars as pl
import pytest
from ditto_apps.cli.main import app
from ditto_apps.registry.container import make_app_container
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.errors import SourceRateLimitError
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.sources.tushare.tushare_source import TushareSource
from ditto_platform.foundation import SQLiteClient, SQLitePool
from packages.data.tests.integration.test_historical_identifier import (
    make_historical_metadata,
)
from typer.testing import CliRunner

pytestmark = pytest.mark.cli_test


def _initialize_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("TUSHARE_TOKEN", "isolated-cli-test-token")
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    monkeypatch.delenv("FUYAO_API_KEY", raising=False)
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    monkeypatch.delenv("LOG_DIR", raising=False)
    rule_path = Path("config/default/dq_rules/stock_daily.yml")
    isolated_rule = tmp_path / "config" / rule_path
    isolated_rule.parent.mkdir(parents=True)
    copyfile(Path(__file__).resolve().parents[5] / rule_path, isolated_rule)
    runner = CliRunner()
    initialized = runner.invoke(app, ["init", "config"])
    assert initialized.exit_code == 0, (initialized.output, initialized.exception)
    pool = SQLitePool(str(state / "metadata" / "metadata.sqlite"))
    try:
        make_historical_metadata(SQLiteClient(pool))
    finally:
        pool.close()
    return state


def _bars(symbol: str) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "source_ticker": [symbol],
            "trade_date": [date(2012, 11, 15)],
            "knowledge_date": [date(2012, 11, 16)],
            "open": [10.0],
            "high": [10.5],
            "low": [9.5],
            "close": [10.0],
            "volume": [100.0],
            "amount": [1000.0],
        }
    )


def _read_evidence():
    container = make_app_container()
    try:
        return (
            container.get(ProviderSnapshotReader).list_snapshots(),
            container.get(PartitionLifecycleReader).list_complete(),
        )
    finally:
        container.close()


def test_historical_stock_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _initialize_state(tmp_path, monkeypatch)
    runner = CliRunner()
    fetch = Mock()
    monkeypatch.setattr(TushareSource, "fetch_stock_daily", fetch)
    monkeypatch.setattr(
        TushareSource, "fetch_stock_basic", Mock(side_effect=AssertionError)
    )

    def ingest(ticker: str, start: str = "2012-01-01", end: str = "2012-12-31"):
        return runner.invoke(
            app,
            [
                "--verbose",
                "ingest",
                "market",
                "stock",
                "--ticker",
                ticker,
                "-s",
                start,
                "-e",
                end,
            ],
        )

    for ticker, symbol in (("600247", "600247.SH"), ("000760", "000760.SZ")):
        fetch.return_value = _bars(symbol)
        success = ingest(ticker)
        assert success.exit_code == 0, (success.output, success.exception)
        assert "状态: success" in success.output
        fetch.assert_called_with(
            source_ticker=symbol, start_date="2012-01-01", end_date="2012-12-31"
        )

    recorded, complete = _read_evidence()
    assert len(recorded) == len(complete) == 2
    result_files = list((state / "market" / "stock" / "bars").rglob("*.parquet"))
    assert result_files
    assert sorted(pl.read_parquet(result_files)["instrument_id"].to_list()) == [1, 2]
    fetch.return_value = _bars("600247.SH")
    repeated = ingest("600247")
    assert repeated.exit_code == 0, (repeated.output, repeated.exception)
    repeated_snapshots, repeated_complete = _read_evidence()
    assert [row.snapshot_id for row in repeated_snapshots] == [
        row.snapshot_id for row in recorded
    ]
    assert repeated_complete == complete

    fetch.reset_mock()
    for ticker in ("600247", "920001"):
        ambiguous = ingest(ticker, end="2026-01-01")
        assert ambiguous.exit_code == 1, (ambiguous.output, ambiguous.exception)
        assert ticker in ambiguous.output
    fetch.assert_not_called()

    for out_of_scope in (
        _bars("000760.SZ"),
        _bars("600247.SH").with_columns(pl.lit(date(2025, 1, 2)).alias("trade_date")),
    ):
        fetch.return_value = out_of_scope
        refused = ingest("600247")
        assert refused.exit_code == 1
        assert "outside the requested instrument or dates" in refused.output

    fetch.return_value = _bars("600247.SH").with_columns(
        pl.lit(None, dtype=pl.Float64).alias("close")
    )
    dq_blocked = ingest("600247")
    assert dq_blocked.exit_code == 1, (dq_blocked.output, dq_blocked.exception)
    assert "DQ_BLOCKED" in dq_blocked.output
    assert _read_evidence() == (repeated_snapshots, complete)

    fetch.return_value = _bars("600247.SH").head(0)
    empty = ingest("600247", "2012-12-29", "2012-12-30")
    assert empty.exit_code == 0, (empty.output, empty.exception)
    assert "状态: success" in empty.output
    empty_evidence = _read_evidence()
    assert sorted(snapshot.row_count for snapshot in empty_evidence[0]) == [0, 1, 1]
    fetch.side_effect = SourceRateLimitError(
        message="injected rate limit", source="tushare"
    )
    failed = ingest("600247", "2012-12-29", "2012-12-30")
    assert failed.exit_code == 1
    assert "RATE_LIMIT" in failed.output
    assert _read_evidence() == empty_evidence
    assert sorted(pl.read_parquet(result_files)["instrument_id"].to_list()) == [1, 2]
