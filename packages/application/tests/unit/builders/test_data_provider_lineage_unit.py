"""Ticker-scoped snapshot lineage semantics for empty-vs-non-empty revisions.

Pin the mechanics local-013's empty-payload recheck relies on (correctness
F1）：同窗空载荷快照可被更晚的同窗非空快照治愈；ticker 类窗口优先于
wildcard，且类内 newest-wins——同 ticker 更晚的空快照也会遮蔽更早的非空。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest
from ditto_application.processes.ingestion.data_provider import (
    resolve_frozen_snapshot_rows,
)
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


@pytest.mark.unit
def test_many_overlapping_ranged_windows_resolve_freshest_per_row() -> None:
    """批量 ranged 路径（票 local-026）：同 ticker 多个交叠长窗时每行取类内
    最新者；未覆盖行保持 null（PIT fail-closed），不回落旧窗。"""
    stale = _snapshot(
        checksum="3" * 32,
        created_at=_RECEIPT,
        ticker="000001.SZ",
        row_count=10,
    )
    mid = _snapshot(
        checksum="4" * 32,
        created_at=_RECEIPT + timedelta(seconds=5),
        ticker="000001.SZ",
        row_count=20,
    )
    fresh = _snapshot(
        checksum="5" * 32,
        created_at=_RECEIPT + timedelta(seconds=9),
        ticker="000001.SZ",
        row_count=30,
    )
    grid = pl.DataFrame(
        {
            "trade_date": [date(2015, 6, 9), date(2020, 5, 10), date(2024, 7, 11)],
            "source_ticker": ["000001.SZ"] * 2 + ["688001.SH"],
            "source": ["tushare"] * 3,
        }
    )
    resolved = resolve_frozen_snapshot_rows(grid, (stale, mid, fresh))
    # 000001.SZ 的三窗同覆盖（1970..2026）→ 类内最新者统一胜出；
    # 688001.SH 无任何覆盖窗 → null lineage。
    assert resolved["source_snapshot_id"].to_list() == [
        fresh.snapshot_id,
        fresh.snapshot_id,
        None,
    ]


@pytest.mark.unit
def test_ranged_pairs_overflow_falls_back_to_single_window_rewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """溢出路径（票 local-026b）：pairs 预算超限时逐窗列式重写，与批量
    路径输出逐位一致（wildcard 月度回补窗形态的内存护栏）。"""
    import ditto_application.processes.ingestion.data_provider as provider

    wildcard_stale = _snapshot(
        checksum="6" * 32,
        created_at=_RECEIPT,
        ticker=None,
        row_count=4000,
    )
    wildcard_fresh = _snapshot(
        checksum="7" * 32,
        created_at=_RECEIPT + timedelta(seconds=3),
        ticker=None,
        row_count=4100,
    )
    grid = pl.DataFrame(
        {
            "trade_date": [date(2015, 6, 9), date(2024, 7, 11)],
            "source_ticker": ["000001.SZ", "688001.SH"],
            "source": ["tushare"] * 2,
        }
    )
    batched = provider.resolve_frozen_snapshot_rows(
        grid, (wildcard_stale, wildcard_fresh)
    )
    monkeypatch.setattr(provider, "_RANGED_PAIR_BUDGET_ROWS", 1)
    overflowed = provider.resolve_frozen_snapshot_rows(
        grid, (wildcard_stale, wildcard_fresh)
    )
    assert batched["source_snapshot_id"].to_list() == [
        wildcard_fresh.snapshot_id,
        wildcard_fresh.snapshot_id,
    ]
    assert overflowed.equals(batched)


def test_wildcard_resolution_work_is_bounded_by_dates_not_member_count(monkeypatch):
    """Repeated market dates share one decision; ticker overrides remain per row."""
    import ditto_application.processes.ingestion.data_provider as provider

    grid = pl.DataFrame(
        {"source_ticker": [f"{index:06}.SZ" for index in range(1000)]}
    ).join(_grid().drop("source_ticker"), how="cross")
    wildcard = _snapshot(
        checksum="8" * 32, created_at=_RECEIPT, ticker=None, row_count=3000
    )
    specific = _snapshot(
        checksum="9" * 32,
        created_at=_RECEIPT - timedelta(days=1),
        ticker="000001.SZ",
        row_count=3,
    )
    baseline = resolve_frozen_snapshot_rows(grid, (wildcard, specific))
    seen = []
    rewrite = provider._apply_ranged_single

    def counted(frame, window, *, lineage_class):
        if lineage_class == "wildcard":
            seen.append(frame.height)
        return rewrite(frame, window, lineage_class=lineage_class)

    monkeypatch.setattr(provider, "_RANGED_PAIR_BUDGET_ROWS", 1)
    monkeypatch.setattr(provider, "_apply_ranged_single", counted)
    actual = resolve_frozen_snapshot_rows(grid, (wildcard, specific))
    assert actual.equals(baseline)
    assert (
        actual.filter(pl.col("source_ticker") == "000001.SZ")[
            "source_snapshot_id"
        ].to_list()
        == [specific.snapshot_id] * 3
    )
    assert actual.filter(pl.col("source_ticker") != "000001.SZ")[
        "source_snapshot_id"
    ].unique().to_list() == [wildcard.snapshot_id]
    assert seen
    assert max(seen) <= 3
