"""Qualification of actual sessions and source inputs in one workstation baseline."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock, call

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.processes.ingestion.advance_history import CLOSE_ETF_HISTORY
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.processes.ingestion.workstation_baseline import (
    FUND_SHARE_HISTORY_SCOPE,
    WorkstationBaselineService,
)
from ditto_application.published_history import ETF_CHART_SCOPE
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.exchange_fund_share import EXCHANGE_FUND_SHARE_SOURCE
from ditto_data.catalog.workstation_baseline import (
    BaselineObservation,
    BaselinePublication,
    WorkstationBaseline,
    WorkstationBaselineChanged,
)
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)

_PREVIOUS = date(2026, 12, 2)
_DAY = date(2026, 12, 3)
_CUTOFF = datetime(2026, 12, 3, 15, tzinfo=UTC)


def _baseline(*observations: BaselineObservation) -> WorkstationBaseline:
    return WorkstationBaseline(
        publications=(
            BaselinePublication(
                scope_key=FULL_A_SHARE_HISTORY,
                version_id="a" * 64,
                first=_PREVIOUS,
                through=_DAY,
                source_cutoff=_CUTOFF,
            ),
            BaselinePublication(
                scope_key=CLOSE_ETF_HISTORY,
                version_id="b" * 64,
                first=_PREVIOUS,
                through=_DAY,
                source_cutoff=_CUTOFF,
            ),
        ),
        observations=observations,
    )


@pytest.mark.parametrize("problem", ["closed session", "missing payload"])
def test_joint_qualification_checks_both_live_archives_and_calendars(problem):
    canonical = Mock(spec=CanonicalDataService)
    canonical.bind.return_value.manifest.datasets = {}
    canonical.read.side_effect = [
        pl.DataFrame({"is_open": [True]}),
        pl.DataFrame({"is_open": [False]}),
    ]
    if problem == "missing payload":
        canonical.assert_archive_present.side_effect = [None, ValueError("missing")]
    service = WorkstationBaselineService(
        canonical, Mock(), Mock(), Mock(), Mock(), Mock()
    )

    with pytest.raises(AppQueryError, match="same business date"):
        service.joint_versions(_baseline(), _DAY)


@pytest.mark.pit
def test_morning_share_only_refresh_uses_actual_cutoff_and_reloads_newer_baseline(
    monkeypatch, time_machine
):
    canonical = Mock(spec=CanonicalDataService)
    financial = BaselineObservation(
        dataset="income_statement",
        source="tushare",
        snapshot_id="financial",
        checksum="financial-checksum",
        first=_DAY,
        through=_DAY,
        knowledge_cutoff=_CUTOFF,
    )
    ready_at = datetime.fromisoformat("2026-12-04T10:46:00+08:00")
    share = financial.model_copy(
        update={
            "dataset": "fund_share",
            "snapshot_id": "late-share",
            "knowledge_cutoff": ready_at,
        }
    )
    active = _baseline(financial)
    canonical.workstation_baseline.return_value = active
    shares, reads = Mock(), Mock()
    shares.market_receipt.side_effect = lambda source, _: (
        share if source == "tushare" else None
    )
    reads.read.return_value.frame = pl.DataFrame(
        {"trade_date": [_DAY], "knowledge_date": [ready_at.date()], "fd_share": [999.0]}
    )
    service = WorkstationBaselineService(
        canonical, Mock(), Mock(), reads, shares, Mock()
    )
    monkeypatch.setattr(service, "_etf_sessions", lambda _: [_DAY])
    monkeypatch.setattr(service, "_binding", lambda snapshot, *, session: snapshot)
    monkeypatch.setattr(service, "_publish_observation", lambda item, **_: item)

    time_machine.move_to("2026-12-04T08:45:00+08:00", tick=False)
    service.refresh_listed_share()
    canonical.stage_workstation_baseline.assert_not_called()
    canonical.activate_workstation_baseline.assert_not_called()

    newer_financial = financial.model_copy(update={"snapshot_id": "financial-newer"})
    concurrent = _baseline(newer_financial)
    candidates = [_baseline(financial, share), _baseline(newer_financial, share)]
    canonical.workstation_baseline.side_effect = [active, concurrent]
    canonical.stage_workstation_baseline.side_effect = candidates
    canonical.activate_workstation_baseline.side_effect = [
        WorkstationBaselineChanged("active baseline advanced"),
        None,
    ]
    time_machine.move_to(ready_at, tick=False)
    service.refresh_listed_share()
    versions = {FULL_A_SHARE_HISTORY: "a" * 64, CLOSE_ETF_HISTORY: "b" * 64}
    assert canonical.stage_workstation_baseline.call_args_list == [
        call(versions, (financial, share)),
        call(versions, (newer_financial, share)),
    ]
    assert canonical.activate_workstation_baseline.call_args_list == [
        call(candidates[0].baseline_id, previous=active.baseline_id),
        call(candidates[1].baseline_id, previous=concurrent.baseline_id),
    ]


@pytest.mark.pit
def test_published_index_rows_preserve_the_receipt_cutoff_and_same_day_qualification(
    tmp_path,
):
    binding = BaselineObservation(
        dataset="global_index_daily",
        source="tushare",
        snapshot_id="id",
        checksum="checksum",
        first=_PREVIOUS,
        through=_DAY,
        knowledge_cutoff=_CUTOFF,
    )
    raw = pl.DataFrame(
        {
            "source_ticker": ["XIN9", "SPX", "SPX"],
            "trade_date": [_PREVIOUS, _DAY, _DAY],
            "available_at": [_CUTOFF, _CUTOFF, _CUTOFF + timedelta(microseconds=1)],
            "close": [3000.0, 4000.0, 999999.0],
        }
    )
    snapshots, reads = Mock(), Mock()
    snapshots.get_snapshot.return_value = Mock(
        dataset_id=binding.dataset,
        source=binding.source,
        checksum=binding.checksum,
        payload_retained=True,
        research_withdrawn=False,
    )
    reads.read.return_value.frame = raw
    service = WorkstationBaselineService(
        CanonicalDataService(tmp_path),
        snapshots,
        Mock(),
        reads,
        Mock(),
        ResearchExecutionSettings(),
    )
    (published,) = service.prepare_bound_observations(_baseline(binding))
    reads.read.side_effect = AssertionError("consumer opened provider payload")
    for ticker, expected in (("XIN9", []), ("SPX", [_DAY])):
        result = service.read_input(
            _baseline(binding),
            "global_index_daily",
            scope=None,
            day=_DAY,
            instrument_id=None,
            source_ticker=ticker,
            same_session=True,
        )
        assert result.identity == published.version_id
        assert result.frame["trade_date"].to_list() == expected
        if ticker == "SPX":
            assert result.frame["close"].to_list() == [4000.0]
    stale = service.read_input(
        _baseline(binding),
        "global_index_daily",
        scope=None,
        day=_DAY,
        instrument_id=None,
        source_ticker="XIN9",
    )
    assert stale.frame["trade_date"].to_list() == [_PREVIOUS]
    assert reads.read.call_count == 1


@pytest.mark.pit
def test_listed_share_history_uses_its_fixed_publication_without_bridging_a_gap(
    tmp_path, monkeypatch
):
    first, previous, missing, last = (
        date(2025, 5, 15),
        date(2025, 5, 16),
        date(2025, 5, 19),
        date(2025, 5, 20),
    )
    observed = {first: 80.0, previous: 100.0, last: 120.0}
    calendar_start = first - timedelta(days=1)
    days = [
        calendar_start + timedelta(days=i)
        for i in range((last - calendar_start).days + 1)
    ]
    source = EXCHANGE_FUND_SHARE_SOURCE
    snapshots = {
        day: BaselineObservation(
            dataset="fund_share",
            source=source,
            snapshot_id=f"shares-{day}",
            checksum="checksum",
            first=day,
            through=day,
            knowledge_cutoff=_CUTOFF,
        )
        for day in observed
    }
    shares, reads = Mock(), Mock()
    shares.market_receipt.side_effect = lambda origin, day: (
        snapshots.get(date.fromisoformat(day)) if origin == source else None
    )
    shares.qualifies.return_value = True
    shares.resolve_share_rows.side_effect = lambda frame, *args, **kwargs: frame

    def retained_share(snapshot_id, **_):
        day = date.fromisoformat(snapshot_id.removeprefix("shares-"))
        return Mock(
            frame=pl.DataFrame(
                {
                    "trade_date": [day, day],
                    "instrument_id": [1, 1],
                    "fd_share": [observed[day], 9999.0],
                    "knowledge_date": [_DAY, _DAY],
                    "available_at": [_CUTOFF, _CUTOFF + timedelta(microseconds=1)],
                }
            )
        )

    reads.read.side_effect = retained_share
    canonical = CanonicalDataService(tmp_path)
    chart = canonical.publish(
        {
            "calendar": CanonicalDataset(
                pl.DataFrame(
                    {
                        "trade_date": days,
                        "is_open": [day in observed or day == missing for day in days],
                        "source_snapshot_id": ["calendar"] * len(days),
                    }
                ),
                "trade_date",
                ("trade_date",),
                time_semantics="calendar",
            )
        },
        PublicationInputs(
            scope_key=ETF_CHART_SCOPE,
            source_observations=("calendar",),
            source_cutoff=_CUTOFF - timedelta(days=1),
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=(),
            context={"execution_start": str(calendar_start), "end": str(last)},
        ),
    )
    service = WorkstationBaselineService(
        canonical, Mock(), Mock(), reads, shares, ResearchExecutionSettings()
    )
    monkeypatch.setattr(service, "_binding", lambda snapshot, *, session: snapshot)
    monkeypatch.setattr(service, "_etf_sessions", lambda _: [_PREVIOUS, _DAY])
    with pytest.raises(AppQueryError, match="no qualified receipts"):
        service.prepare_listed_share_history(
            chart, checked_at=_CUTOFF - timedelta(microseconds=1)
        )
    datasets, inputs = service.prepare_listed_share_history(chart, checked_at=_CUTOFF)
    version = canonical.publish(datasets, inputs)
    baseline = _baseline()
    history = BaselinePublication(
        scope_key=FUND_SHARE_HISTORY_SCOPE,
        version_id=version,
        first=calendar_start,
        through=last,
        source_cutoff=inputs.source_cutoff,
    )
    with_history = baseline.model_copy(
        update={"publications": (*baseline.publications, history)}
    )
    assert service.listed_share(baseline, 1, last) is None
    reads.read.side_effect = AssertionError("the consumer opened a provider payload")
    assert service.listed_share(with_history, 1, calendar_start) is None
    for target, business_day, units, change in (
        (previous, previous, 100.0, 20.0),
        (missing, previous, 100.0, None),
        (last, last, 120.0, None),
    ):
        result = service.listed_share(with_history, 1, target)
        assert result is not None
        assert (result.trade_date, result.shares_10k, result.change_10k) == (
            business_day,
            units,
            change,
        )
        assert result.data_version_id == version
        assert result.knowledge_cutoff == _CUTOFF
    for target in (calendar_start, missing):
        exact_missing = service.read_input(
            with_history,
            "fund_share",
            scope=FUND_SHARE_HISTORY_SCOPE,
            day=target,
            instrument_id=1,
            source_ticker=None,
        )
        assert exact_missing.empty_reason == "LISTED_SHARE_TARGET_PENDING"
        assert exact_missing.frame.is_empty()


@pytest.mark.pit
def test_market_etf_limits_use_pinned_cutoff_and_report_absence(tmp_path):
    canonical = CanonicalDataService(tmp_path)
    late = _CUTOFF + timedelta(microseconds=1)
    limits = CanonicalDataset(
        pl.DataFrame(
            {
                "trade_date": [_DAY, _DAY],
                "instrument_id": [1, 2],
                "up_limit": [1.103, 999.999],
                "down_limit": [0.903, 0.111],
                "available_at": [_CUTOFF, late],
                "source_snapshot_id": ["on-time", "late"],
            }
        ),
        "trade_date",
        ("instrument_id", "trade_date"),
        time_semantics="execution",
    )
    inputs = PublicationInputs(
        scope_key=ETF_CHART_SCOPE,
        source_observations=("on-time", "late"),
        source_cutoff=_CUTOFF,
        mapping_hash="1" * 64,
        rules_hash="2" * 64,
        code_hash="3" * 64,
        environment_hash="4" * 64,
        limitations=(),
        context={"execution_start": str(_PREVIOUS), "end": str(_DAY)},
    )
    service = WorkstationBaselineService(
        canonical,
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        ResearchExecutionSettings(),
    )
    later = replace(
        limits,
        frame=limits.frame.with_columns(
            pl.when(pl.col("instrument_id") == 1)
            .then(pl.lit(1.104))
            .otherwise(pl.col("up_limit"))
            .alias("up_limit")
        ),
    )
    versions = (
        canonical.publish({"etf_limit": limits}, inputs),
        canonical.publish(
            {"etf_limit": later}, inputs.model_copy(update={"source_cutoff": late})
        ),
    )
    assert versions[0] != versions[1]

    def read(version, cutoff, instrument_id, day):
        return service.read_input(
            WorkstationBaseline(
                publications=(
                    BaselinePublication(
                        scope_key=ETF_CHART_SCOPE,
                        version_id=version,
                        first=_PREVIOUS,
                        through=_DAY,
                        source_cutoff=cutoff,
                    ),
                ),
            ),
            "etf_limit",
            scope=None,
            day=day,
            instrument_id=instrument_id,
            source_ticker=None,
        )

    assert read(versions[0], _CUTOFF, 1, _DAY).frame["up_limit"].to_list() == [1.103]
    assert read(versions[1], late, 2, _DAY).frame["up_limit"].to_list() == [999.999]
    for iid, target in ((2, _DAY), (1, _PREVIOUS)):
        missing = read(versions[0], _CUTOFF, iid, target)
        assert missing.identity == versions[0]
        assert missing.empty_reason == "ETF_NATIVE_LIMIT_UNAVAILABLE"
        assert missing.frame.is_empty()
