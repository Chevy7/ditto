"""Strategy storage provider unit tests."""

from __future__ import annotations

from pathlib import Path

from ditto_platform.foundation import SQLitePool, WorkstationDatabase
from ditto_strategy.di.storage import StrategyStorageProvider


def _seed_v6_backtest_run_row(pool: SQLitePool) -> None:
    conn = pool.get_connection()
    conn.execute(
        """
        INSERT INTO backtest_runs (run_id, strategy_id, strategy_version, status)
        VALUES ('v6-run', 'stock-selection', 1, 'completed')
        """
    )
    pool.commit()


def test_strategy_run_provider_reads_strict_v6_backtest_runs(tmp_path: Path) -> None:
    """Provider-built run services read & write canonical v6 backtest_runs cleanly."""
    pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    try:
        provider = StrategyStorageProvider()
        workstation_db = WorkstationDatabase(pool, schema_initialized=False)

        reader = provider.strategy_run_reader(workstation_db)
        writer = provider.strategy_run_writer(workstation_db)
        _seed_v6_backtest_run_row(pool)
        service = provider.strategy_run_service(reader, writer)

        runs = service.list_runs()

        assert [run.run_id for run in runs] == ["v6-run"]
        assert runs[0].strategy_version == "1"
        assert runs[0].parent_run_id == ""
    finally:
        pool.close()
