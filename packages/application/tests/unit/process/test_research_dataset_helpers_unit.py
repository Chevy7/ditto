"""Unit tests for research dataset helper time precision (issue #287)."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_analysis.research.specs import KnownAtPolicy
from ditto_application.exceptions import AppQueryError
from ditto_application.processes.research_dataset_helpers import (
    _attach_known_at,
    _pit_join,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _sample_frame(*trade_dates: date) -> pl.DataFrame:
    """Spine-like left frame with SAMPLE_TIME known_at instants."""
    frame = pl.DataFrame(
        {
            "sample_row_id": range(len(trade_dates)),
            "instrument_id": [1] * len(trade_dates),
            "trade_date": list(trade_dates),
        }
    )
    return _attach_known_at(
        frame=frame,
        known_at_policy=KnownAtPolicy.SAMPLE_TIME,
        explicit_cutoff=None,
    )


class TestAttachKnownAt:
    """known_at must stay a timezone-aware instant, never a bare date."""

    def test_sample_time_uses_shanghai_midnight(self) -> None:
        frame = _sample_frame(date(2026, 3, 10), date(2026, 3, 11))
        assert frame["known_at"].to_list() == [
            datetime(2026, 3, 10, tzinfo=SHANGHAI),
            datetime(2026, 3, 11, tzinfo=SHANGHAI),
        ]

    def test_explicit_cutoff_keeps_intraday_precision(self) -> None:
        frame = pl.DataFrame({"instrument_id": [1], "trade_date": [date(2026, 3, 10)]})
        attached = _attach_known_at(
            frame=frame,
            known_at_policy=KnownAtPolicy.EXPLICIT_CUTOFF,
            explicit_cutoff="2026-03-12T15:30:00+08:00",
        )
        assert attached["known_at"].to_list() == [
            datetime(2026, 3, 12, 15, 30, tzinfo=SHANGHAI)
        ]

    @pytest.mark.parametrize(
        ("cutoff", "expected"),
        [
            ("2026-03-12", datetime(2026, 3, 12, tzinfo=SHANGHAI)),
            (
                "2026-03-12T07:30:00+00:00",
                datetime(2026, 3, 12, 15, 30, tzinfo=SHANGHAI),
            ),
        ],
    )
    def test_explicit_cutoff_normalizes_date_and_utc(
        self, cutoff: str, expected: datetime
    ) -> None:
        frame = pl.DataFrame({"instrument_id": [1], "trade_date": [date(2026, 3, 10)]})
        attached = _attach_known_at(
            frame=frame,
            known_at_policy=KnownAtPolicy.EXPLICIT_CUTOFF,
            explicit_cutoff=cutoff,
        )
        assert attached["known_at"].to_list() == [expected]

    def test_explicit_cutoff_equivalent_timezones_agree(self) -> None:
        frame = pl.DataFrame(
            {"instrument_id": [1, 2], "trade_date": [date(2026, 3, 10)] * 2}
        )
        attached_cst = _attach_known_at(
            frame=frame,
            known_at_policy=KnownAtPolicy.EXPLICIT_CUTOFF,
            explicit_cutoff="2026-03-12T15:30:00+08:00",
        )
        attached_utc = _attach_known_at(
            frame=frame,
            known_at_policy=KnownAtPolicy.EXPLICIT_CUTOFF,
            explicit_cutoff="2026-03-12T07:30:00+00:00",
        )
        assert attached_cst["known_at"].to_list() == attached_utc["known_at"].to_list()

    def test_explicit_cutoff_requires_value(self) -> None:
        frame = pl.DataFrame({"instrument_id": [1], "trade_date": [date(2026, 3, 10)]})
        with pytest.raises(AppQueryError):
            _attach_known_at(
                frame=frame,
                known_at_policy=KnownAtPolicy.EXPLICIT_CUTOFF,
                explicit_cutoff=None,
            )

    def test_explicit_cutoff_rejects_garbage(self) -> None:
        frame = pl.DataFrame({"instrument_id": [1], "trade_date": [date(2026, 3, 10)]})
        with pytest.raises(AppQueryError):
            _attach_known_at(
                frame=frame,
                known_at_policy=KnownAtPolicy.EXPLICIT_CUTOFF,
                explicit_cutoff="not-a-date",
            )


class TestPitJoinAvailabilityPrecision:
    """availability_time must be honored at full timestamp precision."""

    @pytest.mark.pit
    def test_same_day_intraday_availability_is_excluded_from_midnight_sample(
        self,
    ) -> None:
        """The exact #287 reproduction: a 15:30-known factor must not leak."""
        left = _sample_frame(date(2026, 3, 10))
        source = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": ["2026-03-09", "2026-03-10"],
                "availability_time": [
                    "2026-03-09T18:00:00+08:00",
                    "2026-03-10T15:30:00+08:00",
                ],
                "value": [1.0, 999999.0],
            }
        )
        joined = _pit_join(left_frame=left, source_frame=source, derived_id="factor")
        assert joined["factor"].to_list() == [1.0]

    @pytest.mark.pit
    def test_just_visible_instant_is_included_at_equality(self) -> None:
        left = _sample_frame(date(2026, 3, 10))
        source = pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": ["2026-03-09"],
                "availability_time": ["2026-03-10T00:00:00+08:00"],
                "value": [7.0],
            }
        )
        joined = _pit_join(left_frame=left, source_frame=source, derived_id="factor")
        assert joined["factor"].to_list() == [7.0]

    @pytest.mark.pit
    def test_date_only_availability_waits_for_end_of_day(self) -> None:
        """Date-only precision never claims the value was known at day start."""
        left = _sample_frame(date(2026, 3, 10), date(2026, 3, 11))
        source = pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 3, 10)],
                "availability_time": [date(2026, 3, 10)],
                "value": [5.0],
            }
        )
        joined = _pit_join(left_frame=left, source_frame=source, derived_id="factor")
        assert joined["factor"].to_list() == [None, 5.0]

    @pytest.mark.pit
    def test_utf8_date_only_availability_is_conservative(self) -> None:
        left = _sample_frame(date(2026, 3, 10), date(2026, 3, 11))
        source = pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": ["2026-03-10"],
                "availability_time": ["2026-03-10"],
                "value": [5.0],
            }
        )
        joined = _pit_join(left_frame=left, source_frame=source, derived_id="factor")
        assert joined["factor"].to_list() == [None, 5.0]

    @pytest.mark.pit
    def test_missing_availability_falls_back_to_conservative_trade_date(self) -> None:
        left = _sample_frame(date(2026, 3, 10), date(2026, 3, 11))
        source = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 3, 9), date(2026, 3, 10)],
                "value": [3.0, 4.0],
            }
        )
        joined = _pit_join(left_frame=left, source_frame=source, derived_id="factor")
        assert joined["factor"].to_list() == [3.0, 4.0]

    @pytest.mark.pit
    def test_null_availability_rows_fall_back_to_trade_date(self) -> None:
        left = _sample_frame(date(2026, 3, 10))
        source = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 3, 9), date(2026, 3, 10)],
                "availability_time": [None, None],
                "value": [3.0, 4.0],
            }
        )
        joined = _pit_join(left_frame=left, source_frame=source, derived_id="factor")
        assert joined["factor"].to_list() == [3.0]

    def test_naive_datetime_availability_is_exact_wall_time(self) -> None:
        left = _sample_frame(date(2026, 3, 10))
        source = pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 3, 10)],
                "availability_time": [datetime(2026, 3, 10, 0, 0, 0)],
                "value": [9.0],
            }
        )
        joined = _pit_join(left_frame=left, source_frame=source, derived_id="factor")
        assert joined["factor"].to_list() == [9.0]

    def test_utc_offset_availability_is_converted(self) -> None:
        left = _sample_frame(date(2026, 3, 10))
        source = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": ["2026-03-09", "2026-03-09"],
                "availability_time": [
                    "2026-03-09T18:00:00+08:00",
                    "2026-03-09T10:00:00+00:00",
                ],
                "value": [1.0, 2.0],
            }
        )
        joined = _pit_join(left_frame=left, source_frame=source, derived_id="factor")
        # Both rows declare the same instant; the later row in stable sort order
        # wins the backward-asof tie.
        assert joined["factor"].to_list() == [2.0]

    def test_unparseable_availability_fails_closed(self) -> None:
        left = _sample_frame(date(2026, 3, 10))
        source = pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 3, 10)],
                "availability_time": ["garbage"],
                "value": [1.0],
            }
        )
        with pytest.raises(AppQueryError):
            _pit_join(left_frame=left, source_frame=source, derived_id="factor")

    def test_empty_source_keeps_left_rows_with_nulls(self) -> None:
        left = _sample_frame(date(2026, 3, 10), date(2026, 3, 11))
        joined = _pit_join(
            left_frame=left, source_frame=pl.DataFrame(), derived_id="factor"
        )
        assert joined["factor"].to_list() == [None, None]

    def test_multiple_instruments_partition_independently(self) -> None:
        left = _attach_known_at(
            frame=pl.DataFrame(
                {
                    "sample_row_id": [0, 1],
                    "instrument_id": [1, 2],
                    "trade_date": [date(2026, 3, 10), date(2026, 3, 10)],
                }
            ),
            known_at_policy=KnownAtPolicy.SAMPLE_TIME,
            explicit_cutoff=None,
        )
        source = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [date(2026, 3, 10), date(2026, 3, 10)],
                "availability_time": [
                    "2026-03-10T15:30:00+08:00",
                    "2026-03-09T18:00:00+08:00",
                ],
                "value": [11.0, 22.0],
            }
        )
        joined = _pit_join(left_frame=left, source_frame=source, derived_id="factor")
        assert joined["factor"].to_list() == [None, 22.0]


class TestResearchDatasetSpineExplicitCutoffPit:
    """_build_spine_snapshot must clamp each session to min(PRE_OPEN(day), cutoff)."""

    @pytest.mark.pit
    def test_explicit_cutoff_end_of_window_does_not_leak_future_membership(
        self, tmp_path
    ) -> None:
        from unittest.mock import MagicMock

        from ditto_analysis.research.artifact_service import ResearchArtifactService
        from ditto_analysis.research.catalog_service import ResearchCatalogService
        from ditto_analysis.research.specs import SpineSpec
        from ditto_application.processes.research_dataset import (
            ResearchDatasetBuildProcess,
            _SpineBuildParams,
        )
        from ditto_features.services import DerivedArtifactReader
        from ditto_kernel.query_clock import QueryClock
        from packages.application.tests.lake_v2_test_support import (
            build_lake_fixture,
            seed_instruments,
            seed_weekday_calendar,
            write_equity_bars,
        )

        fx = build_lake_fixture(tmp_path)
        d0 = date(2026, 3, 9)
        d1, d2, d3 = date(2026, 3, 10), date(2026, 3, 11), date(2026, 3, 12)
        seed_weekday_calendar(fx.reference_store, date(2026, 3, 1), date(2026, 3, 20))
        # Inst 1 delists on d3 (investable on d1 & d2); Inst 2 lists on d2
        # (not yet listed on d1, becomes investable at PRE_OPEN(d3) after d2 bar).
        seed_instruments(
            fx.reference_store,
            [1, 2],
            asset_class="stock",
            list_dates={1: date(2020, 1, 1), 2: d2},
            delist_dates={1: d3},
        )
        bars = pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 2, 2],
                "trade_date": [d0, d1, d2, d2, d3],
                "close": [9.8, 10.0, 10.5, 20.0, 21.0],
            }
        )
        write_equity_bars(fx.writer, bars)

        artifact_service = ResearchArtifactService(
            artifact_root=tmp_path / "research_artifacts"
        )
        catalog_service = MagicMock(spec=ResearchCatalogService)
        process = ResearchDatasetBuildProcess(
            lake_market=fx.lake_market,
            research_catalog_service=catalog_service,
            artifact_reader=MagicMock(spec=DerivedArtifactReader),
            research_artifact_service=artifact_service,
        )
        spine_spec = SpineSpec(
            spine_id="spine-pit",
            universe_id="a_share_all",
            calendar="cn_stock",
            grain="1d",
            entity_key="instrument_id",
            version=1,
        )
        cal_df = pl.DataFrame({"trade_date": [d1, d2, d3]})

        # End-of-window explicit cutoff POST_CLOSE(d3) must NOT project d1 using d3!
        snap = process._build_spine_snapshot(
            spine_spec=spine_spec,
            calendar_frame=cal_df,
            params=_SpineBuildParams(
                start=d1.isoformat(),
                end=d3.isoformat(),
                asset_kind="stock",
                index_id=None,
                explicit_clock=QueryClock.post_close(d3),
                universe_version_id=fx.lake_market.version_id("equity_daily"),
            ),
        )
        spine = artifact_service.read_parquet(snap.data_path)
        manifest = artifact_service.read_json(
            f"{snap.data_path.rsplit('/', 1)[0]}/metadata.json"
        )
        history = manifest["universe_history"]
        assert isinstance(history, list)
        clocks = [entry["query_clock"] for entry in history]
        assert clocks == [
            f"{d1.isoformat()}:PRE_OPEN",
            f"{d2.isoformat()}:PRE_OPEN",
            f"{d3.isoformat()}:PRE_OPEN",
        ]
        inv_map = {
            (row["instrument_id"], row["trade_date"]): row["investable"]
            for row in spine.to_dicts()
        }
        assert inv_map[(1, d1)] is True
        assert inv_map.get((2, d1), False) is False
        assert inv_map[(1, d2)] is True
        assert inv_map.get((1, d3), False) is False
        assert inv_map[(2, d3)] is True

        # Earlier explicit cutoff POST_CLOSE(d1) must cap d2 & d3 at POST_CLOSE(d1)!
        capped_snap = process._build_spine_snapshot(
            spine_spec=spine_spec,
            calendar_frame=cal_df,
            params=_SpineBuildParams(
                start=d1.isoformat(),
                end=d3.isoformat(),
                asset_kind="stock",
                index_id=None,
                explicit_clock=QueryClock.post_close(d1),
                universe_version_id=fx.lake_market.version_id("equity_daily"),
            ),
        )
        capped_manifest = artifact_service.read_json(
            f"{capped_snap.data_path.rsplit('/', 1)[0]}/metadata.json"
        )
        capped_history = capped_manifest["universe_history"]
        assert isinstance(capped_history, list)
        capped_clocks = [entry["query_clock"] for entry in capped_history]
        assert capped_clocks == [
            f"{d1.isoformat()}:PRE_OPEN",
            f"{d1.isoformat()}:POST_CLOSE",
            f"{d1.isoformat()}:POST_CLOSE",
        ]
        capped_spine = artifact_service.read_parquet(capped_snap.data_path)
        capped_map = {
            (row["instrument_id"], row["trade_date"]): row["investable"]
            for row in capped_spine.to_dicts()
        }
        # Inst 2 lists on d2 -> still not visible when explicit_clock == POST_CLOSE(d1)
        assert capped_map.get((2, d2), False) is False
        assert capped_map.get((2, d3), False) is False
        # Inst 1 delists on d3 -> still active at POST_CLOSE(d1)
        assert capped_map[(1, d3)] is True
