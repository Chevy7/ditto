"""Canonical labels use exact sessions and the factor's actual availability."""

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.forward_return_service import ForwardReturnService
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
)
from ditto_features.evaluation.evaluator._orchestrator import FactorEvaluator
from ditto_features.evaluation.evaluator._report_builder import EvaluationConfig
from ditto_features.evaluation.metrics.ic_computation import rank_ic
from ditto_platform.foundation.json_types import JsonValue
from packages.application.tests.published_materialization_support import (
    publish_market_inputs,
)


def _published(
    tmp_path: Path,
    *,
    missing_session: bool = False,
    asset_class: str = "stock",
    late_exit: bool = False,
    cutoff: datetime | None = None,
    future_close: float = 88.0,
    third_member: dict[str, JsonValue] | None = None,
    split_and_missing_exit: bool = False,
    include_adjustment: bool = True,
    adjustment_column: str = "adj_factor",
    suspension_at: date | None = None,
    delisted: bool = False,
    native_status_only: bool = False,
):
    canonical = CanonicalDataService(tmp_path / "canonical")
    days = [date(2026, 1, d) for d in (2, 5, 6, 7, 8, 9, 12)]
    bars = pl.DataFrame(
        {
            "instrument_id": [1] * 7 + [2] * 7,
            "trade_date": days * 2,
            "close": [10.0, 20.0, 22.0, future_close, 110.0, 121.0, 242.0] * 2,
        }
    )
    if third_member is not None:
        bars = pl.concat(
            [
                bars.with_columns(
                    pl.when(
                        (pl.col("instrument_id") == 2)
                        & (pl.col("trade_date") == days[2])
                    )
                    .then(24.0)
                    .otherwise(pl.col("close"))
                    .alias("close")
                ),
                pl.DataFrame(
                    {
                        "instrument_id": [3] * len(days),
                        "trade_date": days,
                        "close": [10.0, 20.0, 18.0, 25.0, 25.0, 25.0, 25.0],
                    }
                ),
            ]
        )
    if missing_session:
        bars = bars.filter(pl.col("trade_date") != date(2026, 1, 6))
    if split_and_missing_exit:
        bars = bars.filter(
            (pl.col("trade_date") != days[2]) | (pl.col("instrument_id") == 1)
        ).with_columns(
            pl.when(pl.col("trade_date") == days[2])
            .then(10.0)
            .otherwise(pl.col("close"))
            .alias("close")
        )
    calendar = pl.DataFrame(
        {"trade_date": pl.date_range(days[0], days[-1], eager=True)}
    ).with_columns(
        pl.col("trade_date").dt.weekday().le(5).cast(pl.Int64).alias("is_open")
    )
    bars = bars.with_columns(
        pl.col("close").alias(col) for col in ("open", "high", "low")
    )
    if cutoff is not None:
        bars = bars.with_columns(pl.col("trade_date").alias("knowledge_date"))
    if late_exit:
        bars = bars.with_columns(
            pl.when(pl.col("trade_date") == days[2])
            .then(date(2027, 1, 2))
            .otherwise(pl.col("trade_date"))
            .alias("knowledge_date")
        )
    factors = bars.select(
        "instrument_id",
        "trade_date",
        pl.when(pl.col("trade_date") >= days[2])
        .then(2.0)
        .otherwise(1.0)
        .alias(adjustment_column),
    )
    identity = publish_market_inputs(
        canonical,
        {
            f"{asset_class}_daily": bars,
            "calendar": calendar,
            **(
                {"adj_factor" if asset_class == "stock" else "fund_adj": factors}
                if include_adjustment
                else {}
            ),
            **(
                {
                    (
                        "stock_status" if native_status_only else "stock_execution"
                    ): pl.DataFrame(
                        {
                            "instrument_id": [2],
                            "trade_date": [days[2]],
                            "knowledge_date": [suspension_at],
                            "is_suspended": [True],
                            "suspend_timing": ["09:30-09:30"],
                            "is_valuation_only": [True],
                        }
                    )
                }
                if suspension_at is not None
                else {}
            ),
        },
        asset_class=asset_class,
        roster=[
            {"instrument_id": 1},
            {"instrument_id": 2, "delist_date": days[2].isoformat()},
        ]
        if delisted
        else None,
        sources=[
            {
                "dataset": "stock_status",
                "verified": True,
                "snapshot_id": "test-source",
                "observed_at": f"{suspension_at}T13:00:00Z",
            }
        ]
        if native_status_only
        else None,
        membership=(
            [
                *[
                    {"instrument_id": iid, "effective_from": "2026-01-02"}
                    for iid in (1, 2)
                ],
                third_member,
            ]
            if third_member is not None
            else None
        ),
        source_cutoff=cutoff or datetime(2027, 1, 1, tzinfo=UTC),
    )
    return canonical, canonical.bind(identity)


def _factor() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "trade_date": [date(2026, 1, 2)] * 2,
            "value": [1.0, 2.0],
            "availability_time": [
                datetime(2026, 1, 2, 7, tzinfo=UTC),
                datetime(2026, 1, 4, 16, tzinfo=UTC),
            ],
        }
    )


@pytest.mark.pit
def test_labels_start_when_complete_cross_section_is_known(tmp_path: Path):
    canonical, bound = _published(tmp_path)
    service = ForwardReturnService(
        canonical=canonical, publication=bound, factor_frame=_factor()
    )
    aligned = service.align_factor(_factor())
    assert aligned["trade_date"].to_list() == [date(2026, 1, 5)] * 2
    labels = service.compute("stock", "2026-01-05", "2026-01-05", 1)
    assert labels["forward_return"].to_list() == pytest.approx([0.1, 0.1])
    # Publishing a newer close does not alter the bound label input.
    _, corrected = _published(tmp_path, missing_session=True)
    assert corrected.version_id != bound.version_id
    assert service.compute("stock", "2026-01-05", "2026-01-05", 1).equals(labels)
    canonical.revoke(bound.version_id, "withdrawn")
    with pytest.raises(ValueError, match="revoked"):
        service.compute("stock", "2026-01-05", "2026-01-05", 1)


def test_missing_calendar_session_price_cannot_lengthen_holding_period(tmp_path: Path):
    canonical, bound = _published(tmp_path, missing_session=True)
    service = ForwardReturnService(
        canonical=canonical, publication=bound, factor_frame=_factor()
    )
    with pytest.raises(AppQueryError, match="label price"):
        service.compute("stock", "2026-01-05", "2026-01-05", 1)


@pytest.mark.parametrize("bad", ["naive", "null"])
def test_availability_is_required_for_label_alignment(tmp_path: Path, bad: str):
    canonical, bound = _published(tmp_path)
    frame = _factor().with_columns(
        pl.col("availability_time").dt.replace_time_zone(None)
        if bad == "naive"
        else pl.lit(None).alias("availability_time")
    )
    with pytest.raises(AppQueryError, match="availability"):
        ForwardReturnService(canonical=canonical, publication=bound, factor_frame=frame)


@pytest.mark.pit
def test_late_older_section_cannot_replace_newer_signal(tmp_path: Path):
    canonical, bound = _published(tmp_path)
    late_old = _factor().with_columns(
        pl.lit(datetime(2026, 1, 6, 7, tzinfo=UTC)).alias("availability_time")
    )
    newer = _factor().with_columns(
        pl.lit(date(2026, 1, 5)).alias("trade_date"),
        pl.lit(datetime(2026, 1, 5, 7, tzinfo=UTC)).alias("availability_time"),
    )
    service = ForwardReturnService(
        canonical=canonical,
        publication=bound,
        factor_frame=pl.concat([late_old, newer]),
    )
    assert service.factor_frame["trade_date"].to_list() == [date(2026, 1, 6)] * 2


@pytest.mark.parametrize("asset_class", ["stock", "etf"])
@pytest.mark.parametrize("adj", ["hfq", "qfq"])
def test_adjusted_labels_use_bound_factor_at_each_endpoint(
    tmp_path: Path, asset_class: str, adj: str
):
    canonical, bound = _published(tmp_path, asset_class=asset_class)
    service = ForwardReturnService(
        canonical=canonical, publication=bound, factor_frame=_factor()
    )
    labels = service.compute(asset_class, "2026-01-05", "2026-01-05", 1, adj)
    assert labels["forward_return"].to_list() == pytest.approx([1.2, 1.2])


def test_saved_labels_adjust_the_split_and_retain_the_unpriced_candidate(
    tmp_path: Path,
):
    canonical, bound = _published(tmp_path, split_and_missing_exit=True)
    service = ForwardReturnService(
        canonical=canonical,
        publication=bound,
        factor_frame=_factor(),
        saved_diagnostics=True,
    )
    day = "2026-01-05"
    labels = service.compute("stock", day, day, 1, "hfq")
    assert labels.select("instrument_id", "forward_return").rows() == [(1, 0.0)]
    raw = service.compute("stock", day, day, 1, "none")
    assert raw["forward_return"].to_list() == [-0.5]
    sample, _, _ = service.sample(day, day, 1, adj="hfq")
    assert sample.candidate_count == 2
    assert sample.labeled_count == 1
    assert sample.immature_label_count == 0
    assert sample.unpriced_label_count == 1


@pytest.mark.pit
@pytest.mark.parametrize(
    ("suspension_at", "delisted", "native_status_only", "expected"),
    [
        (date(2026, 1, 6), False, False, "exit_suspended"),
        (date(2026, 1, 9), False, False, "exit_unpriced"),
        (date(2026, 1, 6), False, True, "exit_suspended"),
        (date(2026, 1, 9), False, True, "exit_unpriced"),
        (None, True, False, "exit_delisted"),
    ],
)
def test_label_exclusion_uses_visible_endpoint_evidence(
    tmp_path: Path,
    suspension_at: date | None,
    delisted: bool,
    native_status_only: bool,
    expected: str,
):
    canonical, bound = _published(
        tmp_path,
        split_and_missing_exit=True,
        suspension_at=suspension_at,
        delisted=delisted,
        native_status_only=native_status_only,
        cutoff=datetime(2026, 1, 8, tzinfo=UTC),
    )
    service = ForwardReturnService(
        canonical=canonical,
        publication=bound,
        factor_frame=_factor(),
        saved_diagnostics=True,
    )
    day = "2026-01-05"
    sample, _, exclusions = service.sample(day, day, 1, adj="hfq")
    assert exclusions is not None
    (exclusion,) = exclusions
    assert sample.labeled_count == 1
    assert sample.unpriced_label_count == 1
    assert exclusion.trade_date == date.fromisoformat(day)
    assert exclusion.exit_date == date(2026, 1, 6)
    assert exclusion.instrument_ids == (2,)
    assert exclusion.reason == expected


@pytest.mark.parametrize("include_adjustment", [False, True])
def test_adjusted_labels_refuse_missing_publication_inputs(
    tmp_path: Path, include_adjustment: bool
):
    canonical, bound = _published(
        tmp_path,
        include_adjustment=include_adjustment,
        adjustment_column="wrong_factor",
    )
    service = ForwardReturnService(
        canonical=canonical,
        publication=bound,
        factor_frame=_factor(),
        saved_diagnostics=True,
    )
    with pytest.raises(AppQueryError, match="adj_factor") as failure:
        service.compute("stock", "2026-01-05", "2026-01-05", 1, "hfq")
    assert failure.value.details["data_version_id"] == bound.version_id


@pytest.mark.parametrize("finite_values", [True, False])
def test_diagnostic_axis_covers_a_mature_day_without_usable_inputs(
    tmp_path: Path, finite_values: bool
):
    canonical, bound = _published(tmp_path, missing_session=True)
    service = ForwardReturnService(
        canonical=canonical,
        publication=bound,
        factor_frame=_factor()
        if finite_values
        else _factor().with_columns(pl.lit(None, dtype=pl.Float64).alias("value")),
        saved_diagnostics=True,
    )
    series = FactorEvaluator(service).evaluate_series(
        service.factor_frame,
        config=EvaluationConfig(holding_period=1, adj="hfq"),
        start="2026-01-05",
        end="2026-01-05",
        gross_only=True,
        diagnostic_dates=service.candidate_frame.select("trade_date").unique(),
    )
    assert series.ic.select("trade_date", "ic").rows() == [(date(2026, 1, 5), None)]
    assert series.quantile_returns is not None
    assert series.quantile_returns["n_1"].to_list() == [0]
    sample, _, _ = service.sample("2026-01-05", "2026-01-05", 1, adj="hfq")
    assert (
        sample.candidate_count,
        sample.labeled_count,
        sample.unpriced_label_count,
    ) == (2, 0, 2 if finite_values else 0)


@pytest.mark.pit
def test_label_exit_disclosed_after_publication_is_unavailable(tmp_path: Path):
    canonical, bound = _published(tmp_path, late_exit=True)
    service = ForwardReturnService(
        canonical=canonical, publication=bound, factor_frame=_factor()
    )
    with pytest.raises(AppQueryError, match="label price"):
        service.compute("stock", "2026-01-05", "2026-01-05", 1)


@pytest.mark.pit
def test_missing_member_value_still_has_a_disclosure_time(tmp_path: Path):
    canonical, bound = _published(tmp_path)
    frame = _factor().with_columns(
        pl.Series("value", [1.0, None]),
        pl.Series(
            "availability_time",
            [datetime(2026, 1, 2, 6, tzinfo=UTC), datetime(2026, 1, 6, 7, tzinfo=UTC)],
        ),
    )
    service = ForwardReturnService(
        canonical=canonical, publication=bound, factor_frame=frame
    )
    assert service.factor_frame["trade_date"].to_list() == [date(2026, 1, 7)]


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_nonfinite_member_never_gets_a_label(tmp_path: Path, bad: float):
    canonical, bound = _published(tmp_path)
    service = ForwardReturnService(
        canonical=canonical,
        publication=bound,
        factor_frame=_factor().with_columns(pl.Series("value", [bad, 2.0])),
    )
    assert service.compute("stock", "2026-01-05", "2026-01-05", 1)[
        "instrument_id"
    ].to_list() == [2]


@pytest.mark.pit
def test_cutoff_includes_exact_close_and_excludes_future_label_and_signal(
    tmp_path: Path,
):
    cutoff = datetime(2026, 1, 6, 7, tzinfo=UTC)
    second = _factor().with_columns(
        pl.lit(date(2026, 1, 5)).alias("trade_date"),
        pl.lit(datetime(2026, 1, 6, 6, tzinfo=UTC)).alias("availability_time"),
        pl.Series("value", [float("inf"), 2.0]),
    )
    future = _factor().with_columns(
        pl.lit(date(2026, 1, 6)).alias("trade_date"),
        pl.lit(cutoff).alias("availability_time"),
        pl.lit(float("-inf")).alias("value"),
    )
    for future_close in (88.0, 1e20):
        canonical, bound = _published(
            tmp_path, cutoff=cutoff, future_close=future_close
        )
        service = ForwardReturnService(
            canonical=canonical,
            publication=bound,
            factor_frame=pl.concat([_factor(), second, future]),
        )
        labels = service.compute("stock", "2026-01-05", "2026-01-06", 1)
        assert labels["trade_date"].to_list() == [date(2026, 1, 5)] * 2
        assert labels["forward_return"].to_list() == pytest.approx([0.1, 0.1])
        sample, instruments, _ = service.sample("2026-01-05", "2026-01-06", 1)
        assert sample.knowledge_cutoff == cutoff
        assert instruments == ("1", "2")
        assert sample.candidate_count == 4
        assert sample.valid_value_count == 3
        assert sample.labeled_count == 2
        assert sample.nonfinite_value_count == 1
        assert sample.unaligned_count == 2


@pytest.mark.pit
@pytest.mark.parametrize(
    ("start", "end", "known_at", "exit_known_at", "expected"),
    [
        # An entry or exit takes effect at its day's close; when it was observed
        # does not move it (ADR 0020).
        ("2026-01-02", "2026-01-05", "2026-01-02", "2026-01-02", [1, 2]),
        ("2026-01-02", "2026-01-05", "2026-01-02", "2026-01-06", [1, 2]),
        ("2026-01-09", None, "2026-01-02", None, [1, 2]),
        ("2026-01-05", None, "2026-01-06", None, [1, 2, 3]),
        ("2026-01-05", None, "2026-01-05T06:59:59+00:00", None, [1, 2, 3]),
    ],
)
def test_evaluation_uses_members_at_aligned_decision(
    tmp_path: Path,
    start: str,
    end: str | None,
    known_at: str,
    exit_known_at: str | None,
    expected: list[int],
) -> None:
    canonical, bound = _published(
        tmp_path,
        third_member={
            "instrument_id": 3,
            "effective_from": start,
            "effective_to": end,
            "known_at": known_at,
            "effective_to_known_at": exit_known_at,
        },
    )
    frame = pl.concat(
        [
            _factor(),
            _factor()
            .head(1)
            .with_columns(
                pl.lit(3, dtype=pl.Int64).alias("instrument_id"),
                pl.lit(3.0).alias("value"),
            ),
        ]
    )
    service = ForwardReturnService(
        canonical=canonical, publication=bound, factor_frame=frame
    )
    labels = service.compute("stock", "2026-01-05", "2026-01-05", 1)
    sample, _, _ = service.sample("2026-01-05", "2026-01-05", 1)
    assert sample.candidate_count == sample.labeled_count == len(expected)
    assert labels["instrument_id"].to_list() == expected
    ic = rank_ic(service.factor_frame, labels)["ic"].item()
    if len(expected) == 2:
        assert ic is None
    else:
        assert ic == pytest.approx(-0.5)


def test_evaluation_refuses_an_unobserved_membership_exit(tmp_path: Path) -> None:
    canonical, bound = _published(
        tmp_path,
        third_member={
            "instrument_id": 3,
            "effective_from": "2026-01-02",
            "effective_to": "2026-01-05",
            "known_at": "2026-01-01",
        },
    )
    with pytest.raises(AppQueryError, match="entry or exit evidence") as refused:
        ForwardReturnService(
            canonical=canonical, publication=bound, factor_frame=_factor()
        )
    assert refused.value.details["reason"] == "MEMBERSHIP_EVIDENCE_MISSING"


@pytest.mark.pit
def test_cross_section_cannot_cross_a_membership_change(tmp_path: Path) -> None:
    canonical, bound = _published(
        tmp_path,
        third_member={
            "instrument_id": 3,
            "effective_from": "2026-01-05",
            "known_at": "2026-01-02",
        },
    )
    with pytest.raises(AppQueryError, match="membership changed before"):
        ForwardReturnService(
            canonical=canonical,
            publication=bound,
            factor_frame=_factor(),
            cross_section=True,
        )
    outside = ForwardReturnService(
        canonical=canonical,
        publication=bound,
        factor_frame=_factor(),
        cross_section=True,
        decision_window=(date(2026, 1, 6), None),
    )
    assert outside.candidate_frame.height == 2


@pytest.mark.pit
def test_future_member_cannot_delay_decision_and_missing_row_counts(tmp_path: Path):
    canonical, bound = _published(
        tmp_path,
        third_member={
            "instrument_id": 3,
            "effective_from": "2026-01-09",
            "known_at": "2026-01-02",
        },
    )
    frame = _factor()
    sentinel = frame.head(1).with_columns(
        pl.lit(3, dtype=pl.Int64).alias("instrument_id"),
        pl.lit(1e9).alias("value"),
        pl.lit(datetime(2026, 1, 6, 8, tzinfo=UTC)).alias("availability_time"),
    )
    baseline = ForwardReturnService(
        canonical=canonical, publication=bound, factor_frame=frame
    )
    polluted = ForwardReturnService(
        canonical=canonical,
        publication=bound,
        factor_frame=pl.concat([frame, sentinel]),
    )
    assert baseline.factor_frame.equals(polluted.factor_frame)
    labels = polluted.compute("stock", "2026-01-05", "2026-01-05", 1)
    assert labels["forward_return"].to_list() == pytest.approx([0.1, 0.2])
    assert rank_ic(polluted.factor_frame, labels)["ic"].item() is None

    missing = ForwardReturnService(
        canonical=canonical, publication=bound, factor_frame=frame.tail(1)
    )
    sample, _, _ = missing.sample("2026-01-05", "2026-01-05", 1)
    assert sample.candidate_count == 1
    assert sample.eligible_count == 2
    assert sample.missing_row_count == 1


@pytest.mark.pit
def test_coverage_keeps_a_session_with_no_artifact_rows(tmp_path: Path):
    canonical, bound = _published(tmp_path)
    first = _factor()
    last = first.with_columns(
        pl.lit(date(2026, 1, 7)).alias("trade_date"),
        pl.lit(datetime(2026, 1, 7, 6, tzinfo=UTC)).alias("availability_time"),
    )
    service = ForwardReturnService(
        canonical=canonical, publication=bound, factor_frame=pl.concat([first, last])
    )
    sample, _, _ = service.sample("2026-01-05", "2026-01-07", 1)
    assert sample.candidate_count == 4
    assert sample.eligible_count == 6
    assert sample.missing_row_count == 2


@pytest.mark.pit
def test_member_count_matches_distinct_keys_after_late_exit_and_reentry(tmp_path):
    from ditto_application.published_history import PublishedHistoryScope
    from ditto_application.published_membership import (
        active_member_keys,
        eligible_member_count,
        membership_timeline,
    )

    _, bound = _published(tmp_path)
    scope = PublishedHistoryScope.model_validate(bound.manifest.inputs.context)
    first = {
        "instrument_id": 1,
        "effective_from": "2026-01-05",
        "known_at": "2026-01-02",
        "effective_to": "2026-01-06",
        "effective_to_known_at": "2026-01-06T15:00:01+08:00",
    }
    reentry = {
        "instrument_id": 1,
        "effective_from": "2026-01-06",
        "known_at": "2026-01-06T15:00:00+08:00",
        "effective_to": "2026-01-08",
        "effective_to_known_at": "2026-01-07",
    }
    scope = scope.model_copy(
        update={
            "membership_intervals": [
                first,
                first,
                reentry,
                {
                    "instrument_id": 2,
                    "effective_from": "2026-01-09",
                    "known_at": "2026-01-08",
                },
            ],
            "sample_pool": {"universe_type": "sector"},
        }
    )
    dates = [date(2026, 1, day) for day in (2, 5, 6, 7, 8, 9)]
    timeline = membership_timeline(scope)
    sessions = pl.DataFrame({"trade_date": [*dates, dates[-1]]})
    expected = [(1, dates[1]), (1, dates[2]), (1, dates[3]), (2, dates[5])]
    assert (
        active_member_keys(timeline, sessions=sessions).sort("trade_date").rows()
        == expected
    )
    assert eligible_member_count(timeline, sessions) == len(expected)
    assert eligible_member_count(timeline, sessions.head(1)) == 0


def _published_ranks(
    tmp_path: Path, *, unpriced: int | None = None
) -> tuple[CanonicalDataService, BoundPublication]:
    """Ten members ranked 1..10; ``unpriced`` has no bar at the exit session."""
    canonical = CanonicalDataService(tmp_path / "canonical")
    days = [date(2026, 1, d) for d in (2, 5, 6, 7, 8, 9, 12)]
    members = list(range(1, 11))
    rows = [(member, day) for member in members for day in days]
    bars = pl.DataFrame(
        {
            "instrument_id": [member for member, _ in rows],
            "trade_date": [day for _, day in rows],
            # Everything closes at 10; only member 6 closes at 11 on the exit.
            "close": [
                11.0 if (member, day) == (6, days[2]) else 10.0 for member, day in rows
            ],
        }
    )
    if unpriced is not None:
        bars = bars.filter(
            ~((pl.col("instrument_id") == unpriced) & (pl.col("trade_date") == days[2]))
        )
    bars = bars.with_columns(
        pl.col("close").alias(col) for col in ("open", "high", "low")
    )
    calendar = pl.DataFrame(
        {"trade_date": pl.date_range(days[0], days[-1], eager=True)}
    ).with_columns(
        pl.col("trade_date").dt.weekday().le(5).cast(pl.Int64).alias("is_open")
    )
    identity = publish_market_inputs(
        canonical, {"stock_daily": bars, "calendar": calendar}, asset_class="stock"
    )
    return canonical, canonical.bind(identity)


def _ranks() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": list(range(1, 11)),
            "trade_date": [date(2026, 1, 2)] * 10,
            "value": [float(value) for value in range(1, 11)],
            "availability_time": [datetime(2026, 1, 2, 7, tzinfo=UTC)] * 10,
        }
    )


def _grouped_ranks(tmp_path: Path, *, unpriced: int | None) -> pl.DataFrame:
    """Wide quantile frame of one decision day, computed from real labels."""
    canonical, bound = _published_ranks(tmp_path, unpriced=unpriced)
    service = ForwardReturnService(
        canonical=canonical,
        publication=bound,
        factor_frame=_ranks(),
        saved_diagnostics=True,
    )
    series = FactorEvaluator(service).evaluate_series(
        service.factor_frame,
        config=EvaluationConfig(holding_period=1, n_quantiles=2),
        start="2026-01-05",
        end="2026-01-05",
        gross_only=True,
        diagnostic_dates=service.diagnostic_dates(1),
    )
    assert series.quantile_returns is not None
    return series.quantile_returns


@pytest.mark.pit
def test_groups_stay_fixed_while_a_member_lacks_its_future_price(tmp_path: Path):
    # Member 1 has no exit bar; values 1..5 are still the low group.
    pending = _grouped_ranks(tmp_path, unpriced=1)
    assert pending["trade_date"].to_list() == [date(2026, 1, 5)]
    assert pending["e_1"].to_list() == pending["e_2"].to_list() == [5]
    assert pending["n_1"].to_list() == [4]
    assert pending["n_2"].to_list() == [5]
    assert pending["q_1"].to_list() == pytest.approx([0.0])
    assert pending["q_2"].to_list() == pytest.approx([0.02])
    assert pending["spread"].to_list() == pytest.approx([0.02])

    # A later publication carrying the missing exit price only adds one priced label.
    complete = _grouped_ranks(tmp_path / "complete", unpriced=None)
    assert complete["e_1"].to_list() == pending["e_1"].to_list()
    assert complete["e_2"].to_list() == pending["e_2"].to_list()
    assert complete["n_1"].to_list() == [5]
    assert complete["n_2"].to_list() == pending["n_2"].to_list()
    assert complete["q_2"].to_list() == pending["q_2"].to_list()
    assert complete["spread"].to_list() == pytest.approx([0.02])
