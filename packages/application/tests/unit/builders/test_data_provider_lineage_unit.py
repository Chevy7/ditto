"""Ticker-scoped snapshot lineage semantics for empty-vs-non-empty revisions.

Pin the mechanics local-013's empty-payload recheck relies on (correctness
F1）：同窗空载荷快照可被更晚的同窗非空快照治愈；ticker 类窗口优先于
wildcard，且类内 newest-wins——同 ticker 更晚的空快照也会遮蔽更早的非空。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest
from ditto_application.builders.data_provider import resolve_frozen_snapshot_rows
from ditto_data.catalog.source_snapshot import (
    DataAssetRef,
    ProviderSnapshot,
    ProviderSnapshotDraft,
)

_RECEIPT = datetime(2026, 11, 14, 8, 0, tzinfo=UTC)


def _snapshot(
    *,
    checksum: str,
    created_at: datetime,
    ticker: str | None,
    row_count: int,
) -> ProviderSnapshot:
    return ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="dividend",
            source="tushare",
            request_start="1970-01-02",
            request_end="2026-11-14",
            schema_version="fundamental.dividend.v4",
            checksum=checksum,
            canonical_asset=DataAssetRef("dividend", "market"),
            request_parameters_hash="f" * 32,
            response_metadata=(("source_ticker", ticker),) if ticker else (),
            row_count=row_count,
            payload_uri="dividend.parquet",
            payload_retained=True,
            created_at=created_at,
        )
    )


def _grid() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "trade_date": [date(2015, 6, 9), date(2020, 5, 10), date(2024, 7, 11)],
            "source_ticker": ["000001.SZ"] * 3,
            "source": ["tushare"] * 3,
        }
    )


@pytest.mark.unit
def test_newer_non_empty_same_window_heals_older_empty() -> None:
    """空→非空同窗修订：newest-wins 让非空快照赢回全部格子。"""
    older_empty = _snapshot(
        checksum="0" * 32,
        created_at=_RECEIPT,
        ticker="000001.SZ",
        row_count=0,
    )
    newer_rows = _snapshot(
        checksum="1" * 32,
        created_at=_RECEIPT + timedelta(seconds=1),
        ticker="000001.SZ",
        row_count=111,
    )
    resolved = resolve_frozen_snapshot_rows(_grid(), (older_empty, newer_rows))
    assert resolved["source_snapshot_id"].unique().to_list() == [newer_rows.snapshot_id]


@pytest.mark.unit
def test_newer_ticker_empty_shadows_older_ticker_non_empty() -> None:
    """反向（F1 危险面）：同 ticker 更晚的空快照会遮蔽真实分红——
    空载荷留存必须先于任何可能的真实非空快照或在其后立即治愈。"""
    older_rows = _snapshot(
        checksum="1" * 32,
        created_at=_RECEIPT,
        ticker="000001.SZ",
        row_count=111,
    )
    newer_empty = _snapshot(
        checksum="0" * 32,
        created_at=_RECEIPT + timedelta(seconds=1),
        ticker="000001.SZ",
        row_count=0,
    )
    resolved = resolve_frozen_snapshot_rows(_grid(), (older_rows, newer_empty))
    assert resolved["source_snapshot_id"].unique().to_list() == [
        newer_empty.snapshot_id
    ]


@pytest.mark.unit
def test_ticker_class_beats_wildcard_regardless_of_freshness() -> None:
    """ticker 类优先于 wildcard：全市场快照无法覆盖标的专属窗口。"""
    wildcard = _snapshot(
        checksum="2" * 32,
        created_at=_RECEIPT + timedelta(hours=1),
        ticker=None,
        row_count=5000,
    )
    ticker_scoped = _snapshot(
        checksum="1" * 32,
        created_at=_RECEIPT,
        ticker="000001.SZ",
        row_count=111,
    )
    resolved = resolve_frozen_snapshot_rows(_grid(), (wildcard, ticker_scoped))
    assert resolved["source_snapshot_id"].unique().to_list() == [
        ticker_scoped.snapshot_id
    ]
