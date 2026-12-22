"""Behavioral unit tests covering remaining branches of RuntimeDerivedInputProvider."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.materialization import runtime_input_provider as mod
from ditto_application.processes.materialization.runtime_input_provider import (
    RuntimeDerivedInputProvider,
)
from ditto_application.processes.materialization.types import DerivedInput, InputContext
from ditto_data.services.market_types import AdjType
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.materialization.contracts import (
    DerivedExecutionPlan,
    DerivedMaterializationRequest,
)
from ditto_features.materialization.models import DerivedRunMode, DerivedRunTrigger
from ditto_features.materialization.time_evidence import (
    CANONICAL_AVAILABILITY_VERSION,
    DECISION_MEMBERSHIP_VERSION,
)
from ditto_features.models.derived import DerivedPartitionRecord, DerivedRunRecord
from ditto_features.services.derived_catalog_service import DerivedCatalogService
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.strategy import ExecutionPolicy
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    fail_lake_dataset,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
)


def _make_context(
    *,
    dependencies: tuple[str, ...] = ("market.close",),
    entity_keys: tuple[str, ...] = ("instrument_id",),
    effective_time_keys: tuple[str, ...] = ("trade_date",),
    request_start: str = "2026-05-04",
    request_end: str = "2026-05-08",
    compute_end: str | None = None,
    source_snapshot_id: str | None = None,
    adj_type: str = "none",
    lookback: int = 0,
    requires_full_day: bool = False,
) -> InputContext:
    spec = DerivedSpec(
        id="factor_cov",
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression="close",
        entity_keys=entity_keys,
        time_keys=effective_time_keys,
        execution_policy=ExecutionPolicy(adj_type=adj_type),
    )
    end = compute_end or request_end
    req = DerivedMaterializationRequest(
        derived_id="factor_cov",
        version=1,
        mode=DerivedRunMode.FULL,
        request_start=request_start,
        request_end=request_end,
        trigger=DerivedRunTrigger.MANUAL,
        source_snapshot_id=source_snapshot_id,
    )
    plan = DerivedExecutionPlan(
        derived_id="factor_cov",
        version=1,
        profile=MaterializationProfile.SERIES,
        mode=DerivedRunMode.FULL,
        request_start=request_start,
        request_end=request_end,
        compute_start=request_start,
        compute_end=end,
        partitions=("2026",),
        lookback=lookback,
        requires_full_day=requires_full_day,
    )
    return InputContext(
        spec=spec,
        request=req,
        plan=plan,
        dependencies=dependencies,
    )


def test_membership_evidence_guard_and_availability_helpers() -> None:
    with pytest.raises(AppProcessError) as exc_info:
        mod._uses_decision_membership({"time_semantics_version": "legacy-unknown"})
    assert exc_info.value.details == {"reason": "MEMBERSHIP_EVIDENCE_MISSING"}

    # _with_availability handles existing availability_time, trade_date, available_date,
    # and none.
    ts = datetime(2026, 5, 4, 7, 0, tzinfo=UTC)
    already = pl.DataFrame({"availability_time": [ts]})
    assert RuntimeDerivedInputProvider._with_availability(already) is already

    with_trade = RuntimeDerivedInputProvider._with_availability(
        pl.DataFrame({"trade_date": [date(2026, 5, 4)]})
    )
    assert with_trade["availability_time"][0] == ts

    with_avail = RuntimeDerivedInputProvider._with_availability(
        pl.DataFrame({"available_date": [date(2026, 5, 5)]})
    )
    assert with_avail["availability_time"][0] == datetime(2026, 5, 5, 7, 0, tzinfo=UTC)

    with_none = RuntimeDerivedInputProvider._with_availability(
        pl.DataFrame({"instrument_id": [1]})
    )
    assert with_none["availability_time"][0] is None
    assert with_none.schema["availability_time"] == pl.Datetime(time_zone="UTC")

    # _previous_session_free_float empty valuation or empty calendar returns valuation
    # unchanged.
    empty_val = pl.DataFrame(schema={"instrument_id": pl.Int64, "trade_date": pl.Date})
    cal = pl.DataFrame({"trade_date": [date(2026, 5, 4)], "is_open": [1]})
    assert mod._previous_session_free_float(empty_val, cal).is_empty()
    non_empty_val = pl.DataFrame(
        {"instrument_id": [1], "trade_date": [date(2026, 5, 4)], "free_share": [100.0]}
    )
    empty_cal = pl.DataFrame(schema={"trade_date": pl.Date, "is_open": pl.Int64})
    assert mod._previous_session_free_float(non_empty_val, empty_cal).height == 1


def test_close_members_and_load_input_validation_errors(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="rip_val")
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 1), date(2026, 5, 15))
    seed_instruments(fx.reference_store, [100001], asset_class="stock")
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 4)],
                "close": [10.0],
            }
        ),
    )
    catalog = MagicMock(spec=DerivedCatalogService)
    provider = RuntimeDerivedInputProvider(
        lake_market=fx.lake_market,
        catalog_service=catalog,
        artifact_root=tmp_path / "artifacts",
    )
    eq_ver = fx.lake_market.version_id("eq_bar_daily")

    # Closed day (Saturday 2026-05-09) raises AppProcessError in close_members.
    with pytest.raises(AppProcessError, match="not an open session"):
        provider.close_members(eq_ver, "all", "2026-05-09")

    # Open day succeeds in close_members.
    keys, _cutoff = provider.close_members(eq_ver, "all", "2026-05-04")
    assert keys["instrument_id"].to_list() == [100001]

    # Invalid entity / effective time keys.
    with pytest.raises(AppProcessError, match="daily instrument inputs"):
        provider.load_input(_make_context(entity_keys=("sector_id",)))
    with pytest.raises(AppProcessError, match="daily instrument inputs"):
        provider.load_input(_make_context(effective_time_keys=("report_date",)))

    # request_start > compute_end.
    with pytest.raises(AppProcessError, match="window start precedes end"):
        provider.load_input(
            _make_context(request_start="2026-05-08", compute_end="2026-05-04")
        )

    # Mixed stock and ETF base dependencies.
    with pytest.raises(AppProcessError, match="cannot mix stock and ETF"):
        provider.load_input(_make_context(dependencies=("market.close", "etf.close")))

    # No input dependencies -> no frames.
    with pytest.raises(AppProcessError, match="no input dependencies"):
        provider.load_input(_make_context(dependencies=()))

    # assert_usable & _assert_version_usable errors.
    loaded_no_ver = DerivedInput(
        frame=pl.DataFrame(),
        source_snapshot_id="",
        source_snapshot_ids=(),
        data_version_id=None,
        data_limitations=(),
        knowledge_cutoff="",
        history_start="",
        history_end="",
        cross_section=False,
    )
    with pytest.raises(AppProcessError, match="lacks Lake v2 version identity"):
        provider.assert_usable(loaded_no_ver)

    with pytest.raises(AppProcessError, match="requires a Lake v2 version id"):
        provider._assert_version_usable("not-a-version")

    with pytest.raises(AppProcessError, match="watermark not found"):
        provider._assert_version_usable("lake-v2:etf_bar_daily:gen-1")

    fail_lake_dataset(fx, "eq_bar_daily")
    with pytest.raises(AppProcessError, match="failed status"):
        provider._assert_version_usable(eq_ver)


def test_prefix_start_and_contract_loaders_etf_status_valuation_and_generic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_lake_fixture(tmp_path, name="rip_contracts")
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 1), date(2026, 5, 15))
    seed_instruments(
        fx.reference_store,
        [100001],
        asset_class="stock",
        ts_codes={100001: "600001.SH"},
    )
    seed_instruments(
        fx.reference_store, [200001], asset_class="etf", ts_codes={200001: "510300.SH"}
    )
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [200001, 200001],
                "trade_date": [date(2026, 5, 4), date(2026, 5, 5)],
                "ticker": ["510300.SH", "510300.SH"],
                "close": [4.0, 2.0],
                "pre_close": [4.0, 4.0],
                "adj_factor": [1.0, 2.0],
            }
        ),
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 4)],
                "close": [10.0],
            }
        ),
    )
    fx.writer.write_partition(
        "ref_security_status_intervals",
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "is_st": [True],
                "raw_effective_from": [date(2026, 1, 1)],
                "effective_from": [date(2026, 1, 1)],
                "effective_to": [date(9999, 12, 31)],
                "available_date": [date(2026, 1, 1)],
            }
        ),
    )
    catalog = MagicMock(spec=DerivedCatalogService)
    provider = RuntimeDerivedInputProvider(
        lake_market=fx.lake_market,
        catalog_service=catalog,
        artifact_root=tmp_path / "artifacts",
    )
    clock = QueryClock.post_close(date(2026, 5, 8))

    # _resolve_prefix_start skips empty frames and null trade_date, falls back when
    # probe is empty.
    fallback = date(2026, 5, 4)
    empty_frame = pl.DataFrame(schema={"trade_date": pl.Date})
    null_date_frame = pl.DataFrame(
        {"trade_date": pl.Series("trade_date", [None], dtype=pl.Date)}
    )
    assert (
        provider._resolve_prefix_start(
            dataset_key="eq_bar_daily",
            clock=clock,
            scan_start=date(2026, 5, 6),
            end=date(2026, 5, 8),
            fallback=fallback,
            loaded_frames=[empty_frame, null_date_frame],
        )
        == fallback
    )
    # Probe returns frame with null trade_date -> falls back too (branch 333->335).
    monkeypatch.setattr(
        fx.lake_market, "query_dataset", lambda *a, **kw: null_date_frame
    )
    assert (
        provider._resolve_prefix_start(
            dataset_key="eq_bar_daily",
            clock=clock,
            scan_start=date(2026, 5, 4),
            end=date(2026, 5, 8),
            fallback=fallback,
            loaded_frames=[],
        )
        == fallback
    )
    monkeypatch.undo()

    # _load_etf_daily_contract with AdjType.QFQ (fund_adj -> adj_factor +
    # apply_lake_adjustment).
    etf_adj, etf_ver = provider._load_lake_contract(
        catalog_dataset_id="etf_daily",
        clock=clock,
        start=date(2026, 5, 4),
        end=date(2026, 5, 5),
        instrument_ids=[200001],
        adj=AdjType.QFQ,
    )
    assert etf_ver == fx.lake_market.version_id("etf_bar_daily")
    assert "pct_change" in etf_adj.columns
    assert "availability_time" in etf_adj.columns

    # _load_etf_daily_contract when frame ALREADY has adj_factor AND pct_change (skips
    # both transforms).
    pre_shaped_etf = pl.DataFrame(
        {
            "instrument_id": [200001],
            "trade_date": [date(2026, 5, 4)],
            "open": [2.0],
            "high": [2.0],
            "low": [2.0],
            "close": [2.0],
            "pre_close": [2.0],
            "adj_factor": [1.0],
            "pct_change": [0.0],
        }
    )
    monkeypatch.setattr(
        fx.lake_market, "query_dataset", lambda *a, **kw: pre_shaped_etf
    )
    etf_pre, _ = provider._load_etf_daily_contract(
        clock=clock,
        start=date(2026, 5, 4),
        end=date(2026, 5, 5),
        instrument_ids=[200001],
        adj=AdjType.QFQ,
    )
    assert etf_pre["pct_change"][0] == 0.0
    monkeypatch.undo()

    # _load_stock_status_contract: both missing status columns and pre-existing status
    # columns.
    st_default, _ = provider._load_stock_status_contract(
        catalog_dataset_id="stock_status",
        clock=clock,
        start=date(2026, 5, 4),
        end=date(2026, 5, 5),
        instrument_ids=[100001],
    )
    assert st_default["st_type"][0] == "ST"
    assert st_default["list_status"][0] == "L"

    pre_status = pl.DataFrame(
        {
            "instrument_id": [100001],
            "trade_date": [date(2026, 5, 4)],
            "is_st": [False],
            "suspend_timing": ["full"],
            "st_type": ["NONE"],
            "list_status": ["L"],
        }
    )
    monkeypatch.setattr(fx.lake_market, "query_dataset", lambda *a, **kw: pre_status)
    st_existing, _ = provider._load_stock_status_contract(
        catalog_dataset_id="stock_status",
        clock=clock,
        start=date(2026, 5, 4),
        end=date(2026, 5, 5),
        instrument_ids=[100001],
    )
    assert st_existing["suspend_timing"][0] == "full"
    monkeypatch.undo()

    # _load_lake_contract: valuation_metrics with empty equity_daily_basic (393->395 &
    # 613).
    val_empty, val_ver = provider._load_lake_contract(
        catalog_dataset_id="valuation_metrics",
        clock=clock,
        start=date(2026, 5, 4),
        end=date(2026, 5, 5),
        instrument_ids=[100001],
        adj=AdjType.NONE,
    )
    assert val_empty.is_empty()
    assert val_ver.startswith("lake-v2:eq_valuation_daily:")

    # _load_lake_contract: generic fallback dataset (lines 400-408).
    generic_df, generic_ver = provider._load_lake_contract(
        catalog_dataset_id="eq_bar_daily",
        clock=clock,
        start=date(2026, 5, 4),
        end=date(2026, 5, 5),
        instrument_ids=[100001],
        adj=AdjType.NONE,
    )
    assert generic_df.height == 1
    assert generic_ver == fx.lake_market.version_id("eq_bar_daily")


def test_load_derived_skips_mismatched_and_disjoint_runs_and_fails_on_missing_years(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_lake_fixture(tmp_path, name="rip_derived")
    catalog = MagicMock(spec=DerivedCatalogService)
    provider = RuntimeDerivedInputProvider(
        lake_market=fx.lake_market,
        catalog_service=catalog,
        artifact_root=tmp_path / "artifacts",
    )
    monkeypatch.setattr(
        provider._artifact_reader, "resolve_offline_version", lambda _: 1
    )

    target_ver = "lake-v2:eq_bar_daily:gen-1"

    def _run(run_id: str, start: str, end: str) -> DerivedRunRecord:
        return DerivedRunRecord(
            run_id=run_id,
            derived_id="up_fac",
            version=1,
            mode="full",
            trigger="manual",
            request_start=start,
            request_end=end,
            compute_start=start,
            compute_end=end,
            source_snapshot_id=target_ver,
            status="succeeded",
            rows_written=1,
            partitions_written=("2026",),
            error_message=None,
            created_at="2026-01-01T00:00:00Z",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:01:00Z",
        )

    run_wrong_ver = _run("r-wrong", "2025-01-01", "2025-12-31")
    run_other_year = _run("r-2024", "2024-01-01", "2024-12-31")
    run_2025 = _run("r-2025", "2025-01-01", "2025-12-31")
    run_2026 = _run("r-2026", "2026-01-01", "2026-12-31")

    manifests = {
        "r-wrong": {
            "data_version_id": "lake-v2:eq_bar_daily:gen-99",
            "manifest_hash": "h0",
        },
        "r-2024": {
            "data_version_id": target_ver,
            "manifest_hash": "h1",
            "time_semantics_version": CANONICAL_AVAILABILITY_VERSION,
        },
        "r-2025": {
            "data_version_id": target_ver,
            "manifest_hash": "h2",
            "time_semantics_version": CANONICAL_AVAILABILITY_VERSION,
        },
        "r-2026": {
            "data_version_id": target_ver,
            "manifest_hash": "h3",
            "time_semantics_version": CANONICAL_AVAILABILITY_VERSION,
        },
    }
    partitions = {
        "r-2024": [
            DerivedPartitionRecord("r-2024", "up_fac", 1, "2024", "p", 1, "c", "t")
        ],
        "r-2025": [
            DerivedPartitionRecord("r-2025", "up_fac", 1, "2025", "p", 1, "c", "t")
        ],
        "r-2026": [
            DerivedPartitionRecord("r-2026", "up_fac", 1, "2026", "p", 1, "c", "t")
        ],
    }
    frames_by_run = {
        "r-2025": pl.DataFrame(
            {"instrument_id": [1], "trade_date": [date(2025, 12, 31)], "value": [1.0]}
        ),
        "r-2026": pl.DataFrame(
            {"instrument_id": [1], "trade_date": [date(2026, 1, 5)], "value": [2.0]}
        ),
    }

    monkeypatch.setattr(
        provider._artifact_reader,
        "read_run_manifest",
        lambda _id, _ver, run_id: manifests.get(run_id),
    )
    monkeypatch.setattr(
        provider._artifact_reader,
        "read_run_frame",
        lambda _id, _ver, run_id: frames_by_run[run_id],
    )
    catalog.list_partitions.side_effect = lambda _id, _ver, run_id: partitions.get(
        run_id, []
    )

    # Multi-year load skips mismatched version & disjoint year, stitches 2025 + 2026.
    catalog.list_successful_runs.return_value = [
        run_2025,
        run_2026,
        run_other_year,
        run_wrong_ver,
    ]
    combined, identities, cross_section = provider._load_derived(
        "up_fac",
        data_version_id=target_ver,
        start=date(2025, 12, 1),
        end=date(2026, 1, 10),
    )
    assert combined.height == 2
    assert len(identities) == 2
    assert cross_section is False

    # Missing history when no successful runs exist raises AppProcessError (507->548,
    # 549).
    catalog.list_successful_runs.return_value = []
    with pytest.raises(AppProcessError, match="lacks this Lake v2 version's history"):
        provider._load_derived(
            "up_fac",
            data_version_id=target_ver,
            start=date(2026, 1, 1),
            end=date(2026, 1, 10),
        )

    # Prefix coverage gap raises AppProcessError (line 525).
    short_run = _run("r-short", "2026-01-05", "2026-01-10")
    manifests["r-short"] = {
        "data_version_id": target_ver,
        "manifest_hash": "h4",
        "time_semantics_version": DECISION_MEMBERSHIP_VERSION,
    }
    partitions["r-short"] = [
        DerivedPartitionRecord("r-short", "up_fac", 1, "2026", "p", 1, "c", "t")
    ]
    catalog.list_successful_runs.return_value = [short_run]
    with pytest.raises(AppProcessError, match="required published prefix"):
        provider._load_derived(
            "up_fac",
            data_version_id=target_ver,
            start=date(2026, 1, 1),
            end=date(2026, 1, 10),
        )


def test_load_input_end_to_end_with_derived_membership_lookback_and_adj_factor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_lake_fixture(tmp_path, name="rip_e2e")
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 1), date(2026, 5, 15))
    seed_instruments(
        fx.reference_store,
        [100001],
        asset_class="stock",
        ts_codes={100001: "600001.SH"},
        list_dates={100001: date(2020, 1, 2)},
    )
    seed_instruments(
        fx.reference_store, [200001], asset_class="etf", ts_codes={200001: "510300.SH"}
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 4)],
                "ticker": ["600001.SH"],
                "close": [10.0],
            }
        ),
    )
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [200001],
                "trade_date": [date(2026, 5, 4)],
                "ticker": ["510300.SH"],
                "close": [2.0],
            }
        ),
    )
    catalog = MagicMock(spec=DerivedCatalogService)
    provider = RuntimeDerivedInputProvider(
        lake_market=fx.lake_market,
        catalog_service=catalog,
        artifact_root=tmp_path / "artifacts",
    )
    eq_ver = fx.lake_market.version_id("eq_bar_daily")
    up_run = DerivedRunRecord(
        run_id="r-up",
        derived_id="up_fac",
        version=1,
        mode="full",
        trigger="manual",
        request_start="2026-01-01",
        request_end="2026-12-31",
        compute_start="2026-01-01",
        compute_end="2026-12-31",
        source_snapshot_id=eq_ver,
        status="succeeded",
        rows_written=1,
        partitions_written=("2026",),
        error_message=None,
        created_at="2026-01-01T00:00:00Z",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:01:00Z",
    )
    catalog.list_successful_runs.return_value = [up_run]
    catalog.list_partitions.return_value = [
        DerivedPartitionRecord("r-up", "up_fac", 1, "2026", "p", 1, "c", "t")
    ]
    monkeypatch.setattr(
        provider._artifact_reader, "resolve_offline_version", lambda _: 1
    )
    monkeypatch.setattr(
        provider._artifact_reader,
        "read_run_manifest",
        lambda _id, _ver, _rid: {
            "data_version_id": eq_ver,
            "manifest_hash": "h-up",
            "time_semantics_version": DECISION_MEMBERSHIP_VERSION,
        },
    )
    monkeypatch.setattr(
        provider._artifact_reader,
        "read_run_frame",
        lambda _id, _ver, _rid: pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 4)],
                "value": [1.5],
            }
        ),
    )

    loaded = provider.load_input(
        _make_context(
            dependencies=("market.close", "market.adj_factor", "derived.up_fac"),
            request_start="2026-05-04",
            request_end="2026-05-04",
            lookback=50,
            requires_full_day=True,
        )
    )
    assert loaded.cross_section is True
    assert "__ditto_member" in loaded.frame.columns
    assert loaded.frame["__ditto_member"][0] is True

    # ETF load_input with AdjType.NONE covers 427->431 cleanly.
    etf_loaded = provider.load_input(
        _make_context(
            dependencies=("etf.close",),
            request_start="2026-05-04",
            request_end="2026-05-04",
            adj_type="none",
        )
    )
    assert etf_loaded.frame.height == 1
