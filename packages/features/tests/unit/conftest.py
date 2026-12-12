"""Shared pytest fixtures for features unit tests.

Keeps zero top-level ``ditto_*`` imports so ``module_graph`` does not fan out
domain edits across unrelated test modules. Expression cross-check helpers live
in ``packages.features.tests.unit._expression_helpers``.
"""

from __future__ import annotations

import polars as pl
import pytest


@pytest.fixture
def sample_frame() -> pl.DataFrame:
    """Controlled 3-entity x 6-date frame, sorted by [instrument_id, trade_date].

    Within every trade_date the ordering is stable (close_A < close_B < close_C
    and volume_A < volume_B < volume_C), making cross-section reference values
    trivial to derive by hand, while across-date variation exercises time-series
    operators. ``nullable`` carries an explicit null pattern for coalesce /
    if_else / ts null-edge coverage.
    """
    return pl.DataFrame(
        {
            "instrument_id": ["A"] * 6 + ["B"] * 6 + ["C"] * 6,
            "trade_date": [1, 2, 3, 4, 5, 6] * 3,
            "close": [
                10.0,
                12.0,
                11.0,
                13.0,
                10.0,
                14.0,
                20.0,
                19.0,
                22.0,
                21.0,
                23.0,
                20.0,
                30.0,
                32.0,
                29.0,
                33.0,
                31.0,
                34.0,
            ],
            "volume": [
                100.0,
                120.0,
                110.0,
                130.0,
                100.0,
                140.0,
                200.0,
                190.0,
                220.0,
                210.0,
                230.0,
                200.0,
                300.0,
                320.0,
                290.0,
                330.0,
                310.0,
                340.0,
            ],
            "nullable": [
                1.0,
                None,
                3.0,
                None,
                5.0,
                6.0,
                None,
                2.0,
                None,
                4.0,
                None,
                6.0,
                1.0,
                2.0,
                None,
                None,
                5.0,
                1.0,
            ],
        }
    ).sort(["instrument_id", "trade_date"])


# ---------------------------------------------------------------------------
# derived catalog fixtures（#418 spec registration 测试）
# ---------------------------------------------------------------------------


@pytest.fixture
def derived_sqlite_client():
    """Provide an in-memory SQLite client with the derived schema loaded."""
    from pathlib import Path as _Path

    from ditto_platform.foundation import SQLiteClient, SQLitePool

    schema_path = (
        _Path(__file__).resolve().parents[4]
        / "packages"
        / "data"
        / "src"
        / "ditto_data"
        / "scripts"
        / "schema.sql"
    )
    pool = SQLitePool(":memory:", schema_path=schema_path)
    pool.init_schema()
    try:
        yield SQLiteClient(pool)
    finally:
        pool.close()
