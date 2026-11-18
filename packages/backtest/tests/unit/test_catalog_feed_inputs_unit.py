"""Frozen ordinary pools cannot shrink to available rows."""

from datetime import date

import polars as pl
import pytest
from ditto_backtest.data_feed import (
    FeedInputRequirements,
    ProviderBackedDataFeed,
    SnapshotProviders,
)
from ditto_data.provider import BarQuery
from ditto_kernel.identity import InstrumentId
from packages.backtest.tests.unit.test_provider_data_feed_unit import _StubProvider

DATES = ["2026-10-08", "2026-10-09", "2026-10-12", "2026-10-13"]


class _Provider(_StubProvider):
    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        ids = (
            [3_000_001]
            if query.instruments == ("000300.SH",)
            else [2_000_001, 2_000_002]
        )
        return self._bars_df.filter(pl.col("instrument_id").is_in(ids))


def _feed(
    missing: tuple[int, str] | None = None,
    *,
    rank_available: bool = False,
    require_lineage: bool = False,
    start_date: str = DATES[2],
) -> ProviderBackedDataFeed:
    rows = [
        {
            "instrument_id": iid,
            "trade_date": day,
            "close": 4.0,
            "open": 4.0,
            "high": 4.0,
            "low": 4.0,
            "volume": 1000.0,
            "knowledge_date": date.fromisoformat(day),
            "source_snapshot_id": f"snapshot:{iid}",
            "adjustment_source_snapshot_id": f"adjustment:{iid}",
        }
        for iid in [2_000_001, 2_000_002, 3_000_001]
        for day in DATES
        if missing not in {(iid, day), (iid, "all")}
    ]
    return ProviderBackedDataFeed(
        _Provider(pl.DataFrame(rows), pl.DataFrame({"trade_date": DATES})),
        tickers=("510300.SH", "510500.SH"),
        start_date=DATES[0],
        end_date=DATES[-1],
        id_map={
            "510300.SH": InstrumentId(2_000_001),
            "510500.SH": InstrumentId(2_000_002),
        },
        benchmark_id=InstrumentId(3_000_001),
        snapshot_providers=SnapshotProviders(
            require_source_snapshot_lineage=require_lineage,
            requirements=FeedInputRequirements(
                start_date=start_date,
                warmup_days=2,
                benchmark_ticker="000300.SH",
                rank_available=rank_available,
            ),
        ),
    )


@pytest.mark.parametrize(
    "missing", [(2_000_002, "all"), (2_000_001, DATES[0]), (3_000_001, DATES[-1])]
)
def test_catalog_feed_rejects_missing_member_warmup_or_benchmark(missing) -> None:
    with pytest.raises(ValueError, match=str(missing[0])):
        _feed(missing).validate_inputs()


def test_catalog_feed_loads_benchmark_separately_without_trading_it() -> None:
    feed = _feed()
    feed.validate_inputs()
    slice_ = feed.get_slice(DATES[2])
    assert slice_.benchmark_close == 4.0
    assert set(slice_.bars) == {2_000_001, 2_000_002}


def test_weekend_start_uses_first_open_decision_cutoff() -> None:
    _feed(start_date="2026-10-10").validate_inputs()


def test_rank_available_uses_only_complete_windows_at_the_cutoff() -> None:
    missing = (2_000_001, DATES[0])
    ids = [InstrumentId(2_000_001), InstrumentId(2_000_002)]
    feed = _feed(missing, rank_available=True)
    assert feed.get_history(ids, DATES[2], 2)["instrument_id"].to_list() == [ids[1]] * 2
    assert feed.get_history(ids[:1], DATES[2], 2).is_empty()
    assert set(feed.get_history(ids, DATES[3], 2)["instrument_id"]) == set(ids)
    with pytest.raises(ValueError, match="insufficient warmup"):
        _feed(missing).get_history(ids, DATES[2], 2)


@pytest.mark.parametrize("input_kind", ["benchmark", "history"])
def test_consumed_inputs_cover_nontrading_dependencies(input_kind: str) -> None:
    from dataclasses import replace

    from ditto_backtest.replay import ReplayValidator
    from packages.backtest.tests.unit.test_manifest_unit import _make_manifest

    original, changed = _feed(), _feed()
    provider = changed._provider
    assert isinstance(provider, _Provider)
    iid = 3_000_001 if input_kind == "benchmark" else 2_000_001
    day = DATES[2] if input_kind == "benchmark" else DATES[0]
    provider._bars_df = provider._bars_df.with_columns(
        pl.when((pl.col("instrument_id") == iid) & (pl.col("trade_date") == day))
        .then(5.0)
        .otherwise(pl.col("close"))
        .alias("close")
    )
    for feed in (original, changed):
        feed.validate_inputs()
        feed.get_slice(DATES[2])
    refs = original.consumed_input_refs()
    assert {ref.instrument_id for ref in refs} == {2_000_001, 2_000_002, 3_000_001}
    stock_ref = next(ref for ref in refs if ref.instrument_id == 2_000_001)
    assert stock_ref.date_range == (DATES[0], DATES[2])
    manifest = replace(
        _make_manifest(),
        input_refs=(InstrumentId(2_000_001), InstrumentId(2_000_002)),
        input_ref_details=refs,
    )
    replay = replace(manifest, input_ref_details=changed.consumed_input_refs())
    assert not ReplayValidator.validate(manifest, replay, [], []).input_data_match


def test_actual_history_rejects_missing_lineage_after_preflight() -> None:
    feed = _feed()
    feed.validate_inputs()
    provider = feed._provider
    assert isinstance(provider, _Provider)
    provider._bars_df = provider._bars_df.with_columns(
        pl.lit(None, dtype=pl.String).alias("source_snapshot_id")
    )
    with pytest.raises(ValueError, match=r"history.*lineage"):
        feed.get_history([InstrumentId(2_000_001)], "2026-10-13", 2)


@pytest.mark.parametrize("monthly", [True, False])
def test_market_without_quotes_reports_empty_expected_scope(monthly: bool) -> None:
    feed = _feed()
    empty = feed._load_bars().clear()
    feed._bars_df = empty
    feed._execution = empty.lazy() if monthly else None
    with pytest.raises(ValueError, match=r"missing backtest inputs: \[\]"):
        feed._validate_market_window(empty.select("trade_date", "instrument_id").lazy())


def test_fixed_publication_refs_cover_each_actual_cutoff_and_version():
    class Published(_Provider):
        def __init__(self, version, bars, calendar):
            super().__init__(bars, calendar)
            self.data_version_id = version

        def recent_bars(self, query, lookback):
            return self.get_bars(query)

        def published_execution_view(self, benchmark_ticker, start):
            return self._bars_df.lazy()

    def read(version, days):
        sample = _feed()
        assert isinstance(sample._provider, _Provider)
        feed = ProviderBackedDataFeed(
            Published(
                version, sample._provider._bars_df, pl.DataFrame({"trade_date": DATES})
            ),
            tickers=sample._tickers,
            start_date=DATES[0],
            end_date=DATES[-1],
            id_map=sample._id_map,
            benchmark_id=sample._benchmark_id,
            snapshot_providers=sample._snapshots,
        )
        for day in days:
            feed.get_slice(day)
        feed.get_history([InstrumentId(2_000_001)], DATES[2], 1)
        assert not feed._consumed_inputs
        return feed.consumed_input_refs()

    first = read("a" * 64, DATES)
    assert first == read("a" * 64, list(reversed(DATES)) + DATES)
    assert first != read("b" * 64, DATES)
    assert first != read("a" * 64, DATES[:1] + DATES[2:])
    assert first[-1].instrument_id == 3_000_001
    assert first[-1].source_snapshot_id == "canonical:" + "a" * 64


def test_participation_attaches_one_decision_per_member_and_preserves_other_days():
    feed = _feed(rank_available=True)
    rows = pl.DataFrame(
        {"trade_date": [DATES[0], DATES[0], DATES[1]], "instrument_id": [1, 2, 1]}
    )
    signals = pl.DataFrame({"instrument_id": [1, 2], "signal_value": [None, 1.0]})
    feed.record_factor_coverage(DATES[0], signals, {}, {1: "missing"})
    actual = (
        feed.decision_participation(rows.lazy())
        .collect()
        .sort("trade_date", "instrument_id")
    )
    assert actual.select(
        "factor_candidates", "factor_available", "missing_factors"
    ).rows() == [(2, 1, "missing"), (2, 1, None), (None, None, None)]
    feed.record_factor_coverage(DATES[0], signals, {}, {1: "missing"})
    with pytest.raises(ValueError, match="duplicate factor exclusion"):
        feed.decision_participation(rows.lazy()).collect()


@pytest.mark.parametrize("quarantined", [True, False])
def test_all_window_gap_requires_lineage_only_for_actual_quotes(quarantined):
    feed = _feed((2_000_002, "all"), rank_available=True, require_lineage=True)
    feed.participation = pl.DataFrame(
        [
            {
                "instrument_id": iid,
                "trade_date": day,
                "requires_quote": True,
                "status": "suspended" if iid == 2_000_002 else "eligible",
                "execution_gap": "missing_valuation_factor"
                if quarantined and iid == 2_000_002
                else None,
            }
            for iid in (2_000_001, 2_000_002)
            for day in DATES
        ]
    ).lazy()
    if quarantined:
        feed.validate_inputs()
    else:
        with pytest.raises(ValueError, match="2000002"):
            feed.validate_inputs()


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("close", 0.0, "invalid OHLC"),
        ("source_snapshot_id", None, "source snapshot lineage"),
        ("execution_gap", None, "unresolved execution conflict"),
    ],
)
def test_limit_only_gap_still_requires_an_attested_mark(column, value, reason):
    feed = _feed(rank_available=True, require_lineage=True)
    provider = feed._provider
    assert isinstance(provider, _Provider)
    member = pl.col("instrument_id") == 2_000_002
    tags = pl.when(member).then(pl.lit("unverified_price_limit")).otherwise(None)
    provider._bars_df = provider._bars_df.with_columns(tags.alias("execution_gap"))
    feed.participation = (
        provider._bars_df.lazy()
        .filter(pl.col("instrument_id") != 3_000_001)
        .select(
            "instrument_id",
            "trade_date",
            "execution_gap",
            pl.lit(True).alias("requires_quote"),
            pl.lit("eligible").alias("status"),
        )
    )
    provider._bars_df = provider._bars_df.with_columns(
        pl.when(member).then(pl.lit(value)).otherwise(pl.col(column)).alias(column)
    )
    with pytest.raises(ValueError, match=reason):
        feed.validate_inputs()
