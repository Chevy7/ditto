"""Behavioral unit tests covering remaining branches of DataLakeWaveScheduler."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import IngestionRunInput
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveSchedulerHooks,
    WaveTaskPayload,
)
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.lake_dq_gate import LakeDQGateError, LakeDQGateService
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)


def _equity_frame(
    instrument_id: int,
    trade_date: date,
    close: float = 10.0,
) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [instrument_id],
            "trade_date": [trade_date],
            "open": [close],
            "high": [close],
            "low": [close],
            "close": [close],
            "pre_close": [close],
            "volume": [10_000.0],
            "amount": [close * 10_000.0],
            "adj_factor": [1.0],
            "up_limit": [close * 1.1],
            "down_limit": [close * 0.9],
            "limit_rule": ["main_10pct"],
            "is_suspended": [False],
            "adj_status": ["OK"],
        }
    )


def test_prior_bar_helper_edges_and_multi_partition_scan(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="ws_prior")
    seed_weekday_calendar(fx.reference_store, date(2025, 12, 1), date(2026, 2, 10))
    seed_instruments(fx.reference_store, [100001, 100002], asset_class="stock")

    # _resolve_lake_reader returns None when writer lacks a Path lake_root.
    stub_writer = MagicMock(spec=LakePartitionWriter)
    stub_writer.lake_root = None
    stub_writer._lake_root = None
    no_reader_sched = DataLakeWaveScheduler(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_writer=stub_writer,
        task_handlers={},
        lake_reader=None,
    )
    assert no_reader_sched._resolve_lake_reader() is None
    assert (
        no_reader_sched._load_prior_bar_frame(
            "eq_bar_daily",
            pl.DataFrame({"instrument_id": [100001], "trade_date": [date(2026, 1, 5)]}),
        )
        is None
    )

    # _min_incoming_trade_date: empty, missing column, string dates, all-null dates.
    assert DataLakeWaveScheduler._min_incoming_trade_date(pl.DataFrame()) is None
    assert (
        DataLakeWaveScheduler._min_incoming_trade_date(
            pl.DataFrame({"instrument_id": [100001]})
        )
        is None
    )
    assert DataLakeWaveScheduler._min_incoming_trade_date(
        pl.DataFrame({"trade_date": ["2026-01-06", "2026-01-05"]})
    ) == date(2026, 1, 5)
    assert (
        DataLakeWaveScheduler._min_incoming_trade_date(
            pl.DataFrame(
                {"trade_date": pl.Series("trade_date", [None, None], dtype=pl.Date)}
            )
        )
        is None
    )

    # _incoming_instrument_ids: missing column returns None.
    assert (
        DataLakeWaveScheduler._incoming_instrument_ids(
            pl.DataFrame({"trade_date": [date(2026, 1, 5)]})
        )
        is None
    )

    # _latest_prior_in_partition: empty / missing trade_date -> None; target_ids=None ->
    # keeps all.
    assert (
        DataLakeWaveScheduler._latest_prior_in_partition(
            pl.DataFrame(), cutoff_date=date(2026, 1, 5), target_ids=None
        )
        is None
    )
    assert (
        DataLakeWaveScheduler._latest_prior_in_partition(
            pl.DataFrame({"instrument_id": [100001]}),
            cutoff_date=date(2026, 1, 5),
            target_ids=None,
        )
        is None
    )
    all_latest = DataLakeWaveScheduler._latest_prior_in_partition(
        pl.DataFrame(
            {
                "instrument_id": [100001, 100001],
                "trade_date": [date(2026, 1, 2), date(2026, 1, 4)],
                "close": [10.0, 11.0],
            }
        ),
        cutoff_date=date(2026, 1, 5),
        target_ids=None,
    )
    assert all_latest is not None
    assert all_latest["close"].to_list() == [11.0]

    # Multi-partition prior scan: 100002 only in 2025 partition, 100001 in 2026
    # partition.
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100002],
                "trade_date": [date(2025, 12, 31)],
                "close": [20.0],
            }
        ),
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 1, 5)],
                "close": [12.0],
            }
        ),
    )
    sched = DataLakeWaveScheduler(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_writer=fx.writer,
        task_handlers={},
        lake_reader=None,  # exercises _resolve_lake_reader from writer.lake_root
    )
    # Remaining ids spans 2026 -> 2025 partitions (branch 192->178).
    prior_both = sched._load_prior_bar_frame(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [100001, 100002],
                "trade_date": [date(2026, 1, 6), date(2026, 1, 6)],
            }
        ),
    )
    assert prior_both is not None
    assert sorted(prior_both["instrument_id"].to_list()) == [100001, 100002]

    # Incoming without instrument_id -> remaining_ids is None -> breaks after first
    # partition (187->188).
    prior_no_ids = sched._load_prior_bar_frame(
        "eq_bar_daily",
        pl.DataFrame({"trade_date": [date(2026, 1, 6)]}),
    )
    assert prior_no_ids is not None
    assert prior_no_ids["instrument_id"].to_list() == [100001]


def test_wave_retry_callbacks_backup_failure_dq_gate_error_and_date_range(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="ws_waves")
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 1), date(2026, 5, 15))
    seed_instruments(fx.reference_store, [100001], asset_class="stock")

    # Seed a failed daily watermark for equity_daily so wave3 retries it (line 220).
    fx.catalog_store.record_ingestion_run(
        IngestionRunInput(
            wave="wave1",
            dataset_key="eq_bar_daily",
            target_date=date(2026, 5, 4),
            status="failed",
            error_message="earlier failure",
            update_watermark_status="failed",
        )
    )

    failing_backup = MagicMock(spec=WorkstationBackupService)
    failing_backup.backup.side_effect = RuntimeError("disk full")

    # Wave 3 retries failed equity_daily and isolates backup failure (lines 220,
    # 243-249).
    sched_w3 = DataLakeWaveScheduler(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_writer=fx.writer,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_equity_frame(100001, d, 10.0),
                partition_key=str(d.year),
            ),
        },
        backup_service=failing_backup,
    )
    report_w3 = sched_w3.run_wave("wave3", target_date=date(2026, 5, 4))
    assert any(
        o.dataset_key == "eq_bar_daily" and o.status == "success"
        for o in report_w3.outcomes
    )
    assert report_w3.backup_created is False
    assert report_w3.backup_path is None

    # Wave 3 without backup_service returns (False, None) (line 239).
    sched_no_backup = DataLakeWaveScheduler(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_writer=fx.writer,
        task_handlers={},
        backup_service=None,
    )
    report_no_bkp = sched_no_backup.run_wave(
        "wave3", target_date=date(2026, 5, 4), only_datasets=("etf_nav_daily",)
    )
    assert report_no_bkp.backup_created is False

    # Wave 2 without on_eod_signal_ready returns triggered_downstream_signal=False (line
    # 225).
    sched_w2 = DataLakeWaveScheduler(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_writer=fx.writer,
        task_handlers={},
        on_eod_signal_ready=None,
    )
    report_w2 = sched_w2.run_wave(
        "wave2", target_date=date(2026, 5, 4), only_datasets=("eq_moneyflow_daily",)
    )
    assert report_w2.triggered_downstream_signal is False

    # LakeDQGateError isolation in run_single_dataset (lines 398-420).
    blocking_gate = MagicMock(spec=LakeDQGateService)
    blocking_gate.evaluate.side_effect = LakeDQGateError(
        "eq_bar_daily", "synthetic L1 DQ block"
    )
    sched_dq = DataLakeWaveScheduler(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_writer=fx.writer,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_equity_frame(100001, d, 10.0),
                partition_key=str(d.year),
            )
        },
    ).with_hooks(WaveSchedulerHooks(dq_gate=blocking_gate))
    dq_out = sched_dq.run_single_dataset("eq_bar_daily", target_date=date(2026, 5, 5))
    assert dq_out.status == "failed"
    assert dq_out.error_message is not None
    assert "synthetic L1 DQ block" in dq_out.error_message
    wm = fx.catalog_store.get_watermark("eq_bar_daily")
    assert wm is not None
    assert wm.status == "failed"

    # run_date_range worst-status aggregation: skipped, degraded, and failed (lines
    # 515-524).
    def _range_handler(d: date) -> WaveTaskPayload:
        if d == date(2026, 5, 4):
            return WaveTaskPayload(
                frame=_equity_frame(100001, d, 10.0), partition_key="2026"
            )
        if d == date(2026, 5, 5):
            return WaveTaskPayload(
                frame=pl.DataFrame(),
                partition_key="2026",
                optional_skip=True,
                degraded_reason="holiday skip",
            )
        if d == date(2026, 5, 6):
            return WaveTaskPayload(
                frame=_equity_frame(100001, d, 10.2),
                partition_key="2026",
                degraded_reason="partial source",
            )
        raise RuntimeError("boom on day 4")

    sched_range = DataLakeWaveScheduler(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_writer=fx.writer,
        task_handlers={"eq_bar_daily": _range_handler},
    )
    # May 4 (success) + May 5 (skipped) -> worst_status == "skipped", last_error ==
    # "holiday skip".
    out_skip = sched_range.run_date_range(
        "eq_bar_daily", start_date=date(2026, 5, 4), end_date=date(2026, 5, 5)
    )
    assert out_skip.status == "skipped"
    assert out_skip.error_message == "holiday skip"

    # May 4 (success) + May 6 (degraded) -> test 2-day success + degraded directly.
    sched_deg = DataLakeWaveScheduler(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_writer=fx.writer,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_equity_frame(100001, d, 10.0),
                partition_key="2026",
                degraded_reason="partial" if d == date(2026, 5, 5) else None,
            )
        },
    )
    out_deg = sched_deg.run_date_range(
        "eq_bar_daily", start_date=date(2026, 5, 4), end_date=date(2026, 5, 5)
    )
    assert out_deg.status == "degraded"
    assert out_deg.error_message == "partial"

    # May 6 (degraded) + May 7 (failed) -> worst_status == "failed".
    out_fail = sched_range.run_date_range(
        "eq_bar_daily", start_date=date(2026, 5, 6), end_date=date(2026, 5, 7)
    )
    assert out_fail.status == "failed"
    assert out_fail.error_message is not None
    assert "boom on day 4" in out_fail.error_message


@pytest.mark.unit
def test_cli_services_wave_context_closes_source_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correctness #5: build_cli_services closes SourceRegistry on wave exit."""
    from ditto_application.processes.ingestion import cli_facade
    from ditto_data.config import DataSourceSettings
    from ditto_data.di.sources import build_lake_source_registry
    from ditto_data.sources.registry import SourceRegistry

    close_calls: list[int] = []
    real_build = build_lake_source_registry

    def _tracked_build(
        source_settings: DataSourceSettings | None = None,
    ) -> SourceRegistry:
        reg = real_build(source_settings=source_settings)
        orig_close = reg.close

        def _counting_close() -> None:
            close_calls.append(1)
            orig_close()

        monkeypatch.setattr(reg, "close", _counting_close)
        return reg

    monkeypatch.setattr(cli_facade, "build_lake_source_registry", _tracked_build)
    _, _, _, scheduler = cli_facade.build_cli_services(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    # Normal wave exit closes the registry.
    scheduler.run_wave(
        "wave3", target_date=date(2026, 5, 5), only_datasets=("rate_cn_yield_daily",)
    )
    assert len(close_calls) == 1

    # Exception inside wave context still closes the registry.
    ctx_factory = scheduler._wave_context_factory
    assert ctx_factory is not None
    with pytest.raises(RuntimeError, match="boom"), ctx_factory():
        raise RuntimeError("boom")
    assert len(close_calls) == 2

    # Finding #4: run_cli_heal_holes closes SourceRegistry on both success and failure.
    from ditto_data.ingestion.hole_healer import DataLakeHoleHealer

    close_calls.clear()
    cli_facade.run_cli_heal_holes(
        data_root=tmp_path / "data_heal",
        state_root=tmp_path / "state_heal",
        options=cli_facade.HealHolesOptions(is_dry_run=False),
    )
    assert len(close_calls) == 1

    def _boom_heal(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("heal_failed")

    monkeypatch.setattr(DataLakeHoleHealer, "heal", _boom_heal)
    with pytest.raises(RuntimeError, match="heal_failed"):
        cli_facade.run_cli_heal_holes(
            data_root=tmp_path / "data_heal_err",
            state_root=tmp_path / "state_heal_err",
            options=cli_facade.HealHolesOptions(is_dry_run=False),
        )
    assert len(close_calls) == 2

    # With Tushare credentials: exercises shared_tushare_wave_client in both CLI paths.
    from contextlib import nullcontext

    monkeypatch.setattr(
        cli_facade, "shared_tushare_wave_client", lambda _s: nullcontext()
    )
    _, _, _, sched_tok = cli_facade.build_cli_services(
        data_root=tmp_path / "data_tok",
        state_root=tmp_path / "state_tok",
        credentials=cli_facade.LakeCliCredentials(tushare_token="tok-cli"),
    )
    tok_ctx = sched_tok._wave_context_factory
    assert tok_ctx is not None
    with tok_ctx():
        pass
    assert len(close_calls) == 3

    with pytest.raises(RuntimeError, match="heal_failed"):
        cli_facade.run_cli_heal_holes(
            data_root=tmp_path / "data_heal_tok",
            state_root=tmp_path / "state_heal_tok",
            credentials=cli_facade.LakeCliCredentials(tushare_token="tok-cli"),
            options=cli_facade.HealHolesOptions(is_dry_run=False),
        )
    assert len(close_calls) == 4
