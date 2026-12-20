"""Historical universe reads through Tier 1 Parquet Lake + QueryClock."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.historical_universe import (
    HistoricalUniverseQuery,
    HistoricalUniverseSources,
)
from ditto_kernel.query_clock import QueryClock
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    fail_lake_dataset,
    restore_lake_dataset,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
)

_VISIBLE = datetime(2026, 3, 10, 10, 0, tzinfo=UTC)  # 18:00 Asia/Shanghai


def _seed_universe_lake(
    tmp_path: Path,
    *,
    asset_kind: str,
    ids: tuple[int, ...] = (1,),
    list_dates: dict[int, date] | None = None,
    delist_dates: dict[int, date] | None = None,
    suspended_days: set[tuple[int, date]] | None = None,
):
    fx = build_lake_fixture(tmp_path)
    days = seed_weekday_calendar(
        fx.reference_store, date(2026, 1, 1), date(2026, 3, 20)
    )
    seed_instruments(
        fx.reference_store,
        ids,
        asset_class="etf" if asset_kind == "etf" else "stock",
        list_dates=list_dates or {iid: date(2020, 1, 1) for iid in ids},
        delist_dates=delist_dates,
    )
    suspended = suspended_days or set()
    rows = []
    for iid in ids:
        for day in days:
            if day in {
                date(2026, 1, 14),
                date(2026, 1, 15),
                date(2026, 1, 16),
                date(2026, 3, 10),
                date(2026, 3, 11),
            }:
                row: dict[str, object] = {
                    "instrument_id": iid,
                    "trade_date": day,
                    "close": 10.0,
                }
                if asset_kind == "stock":
                    row["is_suspended"] = (iid, day) in suspended
                    row["is_st"] = False
                rows.append(row)
    frame = pl.DataFrame(rows)
    if asset_kind == "etf":
        write_etf_bars(fx.writer, frame)
    else:
        write_equity_bars(fx.writer, frame)
    return fx


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("asset_kind", ["stock", "etf"])
def test_history_uses_lake_identity_and_refuses_failed_dataset(
    tmp_path: Path, asset_kind: str
) -> None:
    fx = _seed_universe_lake(tmp_path, asset_kind=asset_kind, ids=(1,))
    dataset_key = "etf_bars_nav_daily" if asset_kind == "etf" else "eq_bars_daily"
    version_id = fx.lake_market.version_id(dataset_key)
    sources = HistoricalUniverseSources(
        universe_id="universe.cn.all",
        asset_kind="etf" if asset_kind == "etf" else "stock",
        master_snapshot_ids=(version_id,),
        status_snapshot_ids=(version_id,),
    )
    query = HistoricalUniverseQuery(fx.lake_market)
    result = query.resolve(
        sources,
        as_of=date(2026, 3, 10),
        knowledge_cutoff=_VISIBLE,
        publication_cutoff=_VISIBLE,
    )
    assert result.frame["instrument_id"].to_list() == [1]
    assert result.frame["investable"].to_list() == [True]
    assert result.source_snapshot_ids == (version_id,)

    # Deterministic replay reproduces exact frame and snapshot_id.
    replay = query.resolve(
        sources,
        as_of=date(2026, 3, 10),
        knowledge_cutoff=_VISIBLE,
        publication_cutoff=_VISIBLE,
    )
    assert replay.frame.equals(result.frame)
    assert replay.snapshot_id == result.snapshot_id

    # Mark dataset failed -> fail closed.
    fail_lake_dataset(fx, dataset_key)
    with pytest.raises(AppQueryError):
        query.resolve(
            sources,
            as_of=date(2026, 3, 10),
            knowledge_cutoff=_VISIBLE,
            publication_cutoff=_VISIBLE,
        )

    # Restore healthy dataset -> exact replay succeeds again.
    restore_lake_dataset(fx, dataset_key)
    restored = query.resolve(
        sources,
        as_of=date(2026, 3, 10),
        knowledge_cutoff=_VISIBLE,
        publication_cutoff=_VISIBLE,
    )
    assert restored.frame.equals(result.frame)
    assert restored.snapshot_id == result.snapshot_id


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("asset_kind", ["stock", "etf"])
def test_listing_and_delisting_boundaries_under_query_clock(
    tmp_path: Path, asset_kind: str
) -> None:
    fx = _seed_universe_lake(
        tmp_path,
        asset_kind=asset_kind,
        ids=(1, 2),
        list_dates={1: date(2020, 1, 1), 2: date(2026, 1, 16)},
        delist_dates={1: date(2026, 1, 15)},
    )
    sources = HistoricalUniverseSources(
        universe_id="universe.cn.all",
        asset_kind="etf" if asset_kind == "etf" else "stock",
    )
    query = HistoricalUniverseQuery(fx.lake_market)

    before = query.resolve(sources, clock=QueryClock.post_close(date(2026, 1, 14)))
    boundary = query.resolve(sources, clock=QueryClock.post_close(date(2026, 1, 15)))
    after = query.resolve(sources, clock=QueryClock.post_close(date(2026, 1, 16)))

    before_map = dict(
        zip(
            before.frame["instrument_id"].to_list(),
            before.frame["investable"].to_list(),
            strict=True,
        )
    )
    assert before_map.get(1) is True
    assert not before_map.get(2, False)

    boundary_map = dict(
        zip(
            boundary.frame["instrument_id"].to_list(),
            boundary.frame["investable"].to_list(),
            strict=True,
        )
    )
    assert not boundary_map.get(1, False)
    assert not boundary_map.get(2, False)

    after_map = dict(
        zip(
            after.frame["instrument_id"].to_list(),
            after.frame["investable"].to_list(),
            strict=True,
        )
    )
    assert not after_map.get(1, False)
    assert after_map.get(2) is True


@pytest.mark.integration
@pytest.mark.pit
def test_suspension_flag_reflected_only_on_suspended_session(tmp_path: Path) -> None:
    fx = _seed_universe_lake(
        tmp_path,
        asset_kind="stock",
        ids=(1,),
        suspended_days={(1, date(2026, 1, 15))},
    )
    sources = HistoricalUniverseSources(
        universe_id="universe.cn.all",
        asset_kind="stock",
    )
    query = HistoricalUniverseQuery(fx.lake_market)

    day_14 = query.resolve(sources, clock=QueryClock.post_close(date(2026, 1, 14)))
    day_15 = query.resolve(sources, clock=QueryClock.post_close(date(2026, 1, 15)))
    day_16 = query.resolve(sources, clock=QueryClock.post_close(date(2026, 1, 16)))

    assert day_14.frame["investable"].to_list() == [True]
    assert day_15.frame["investable"].to_list() == [False]
    assert "SUSPENDED" in day_15.frame["exclusion_reasons"].to_list()[0]
    assert day_16.frame["investable"].to_list() == [True]
