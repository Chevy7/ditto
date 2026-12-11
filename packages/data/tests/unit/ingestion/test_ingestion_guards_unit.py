"""Unit & PIT tests for ingestion guards (bisection, EMPTY_SUSPECT, roots, fallback)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_data.ingestion.guards import (
    EmptySuspectError,
    EmptySuspectRetryConfig,
    FuyaoEmergencyFallbackGuard,
    evaluate_empty_suspect,
    fetch_with_bisection_guard,
    run_with_empty_suspect_retries,
    validate_explicit_data_roots,
)
from ditto_data.lake import LakePartitionWriter
from ditto_data.sources.throttle import parse_retry_after_seconds
from ditto_data.state import StateControlStore


@pytest.mark.unit
def test_retry_after_header_parsing() -> None:
    assert parse_retry_after_seconds("15") == 15.0
    assert parse_retry_after_seconds("200", cap_seconds=120.0) == 120.0
    assert parse_retry_after_seconds("invalid") is None
    assert parse_retry_after_seconds(None) is None


@pytest.mark.unit
@pytest.mark.pit
def test_bisection_guard_recovers_all_rows_when_full_page_cap_hit() -> None:
    # 10 trading days, 2 rows per day = 20 rows total; simulated provider cap = 6 rows
    all_days = [date(2026, 6, 1) + timedelta(days=i) for i in range(10)]
    full_table = pl.DataFrame(
        {
            "trade_date": [d for d in all_days for _ in range(2)],
            "instrument_id": [i for _ in all_days for i in (1, 2)],
        }
    )

    calls: list[tuple[date, date]] = []

    def _capped_fetch(start: date, end: date) -> pl.DataFrame:
        calls.append((start, end))
        subset = full_table.filter(
            (pl.col("trade_date") >= start) & (pl.col("trade_date") <= end)
        )
        return subset.head(6)  # Truncates at 6 rows!

    recovered = fetch_with_bisection_guard(
        _capped_fetch,
        start_date=all_days[0],
        end_date=all_days[-1],
        page_cap=6,
    )
    assert recovered.height == 20
    assert len(calls) > 1


@pytest.mark.unit
@pytest.mark.pit
def test_empty_suspect_refuses_to_advance_watermark_or_overwrite_parquet(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path / "state")
    writer = LakePartitionWriter(
        lake_root=tmp_path / "data" / "lake", control_store=store
    )

    # Seed good day 2026-06-04
    good_day = pl.DataFrame(
        {
            "instrument_id": [1, 2, 3, 4],
            "trade_date": [date(2026, 6, 4)] * 4,
            "ts_code": ["000001.SZ", "000002.SZ", "600000.SH", "600519.SH"],
            "board": ["MAIN"] * 4,
            "open": [10.0] * 4,
            "high": [10.5] * 4,
            "low": [9.5] * 4,
            "close": [10.2] * 4,
            "pre_close": [10.0] * 4,
            "volume": [1000.0] * 4,
            "amount": [10000.0] * 4,
            "adj_factor": [1.0] * 4,
            "up_limit": [11.0] * 4,
            "down_limit": [9.0] * 4,
            "limit_rule": ["NORMAL"] * 4,
            "is_suspended": [False] * 4,
            "is_st": [False] * 4,
            "is_limit_up": [False] * 4,
            "is_limit_down": [False] * 4,
            "is_one_word_limit": [False] * 4,
            "adj_status": ["OK"] * 4,
            "source": ["tushare"] * 4,
        }
    )
    writer.write_partition("equity_daily", good_day, partition_key="2026")
    initial_gen = store.latest_generation_id("equity_daily")

    # 0 rows on open day -> EMPTY_SUSPECT
    zero_decision = evaluate_empty_suspect(
        row_count=0,
        baseline_row_count=4,
        is_open_trading_day=True,
        high_cardinality_daily=True,
    )
    assert zero_decision.is_suspect is True

    # >30% drop (2 rows vs baseline 4 = 50% drop) -> EMPTY_SUSPECT
    drop_decision = evaluate_empty_suspect(
        row_count=2,
        baseline_row_count=4,
        is_open_trading_day=True,
        high_cardinality_daily=True,
    )
    assert drop_decision.is_suspect is True

    # Retry 3 times on 0-row response -> EmptySuspectError, preserves watermark.
    attempts = 0

    def _empty_fetcher() -> pl.DataFrame:
        nonlocal attempts
        attempts += 1
        return good_day.head(0)

    with pytest.raises(EmptySuspectError):
        run_with_empty_suspect_retries(
            _empty_fetcher,
            config=EmptySuspectRetryConfig(
                dataset_key="equity_daily",
                wave="wave1",
                target_date=date(2026, 6, 5),
                baseline_row_count=4,
                is_open_trading_day=True,
                max_attempts=3,
                backoff_seconds=0.0,
            ),
            control_store=store,
        )

    assert attempts == 3
    # Watermark date & generation MUST NOT advance!
    wm = store.get_watermark("equity_daily")
    assert wm is not None
    assert wm.latest_business_date == date(2026, 6, 4)
    assert wm.lake_generation_id == initial_gen
    assert wm.status == "empty_suspect"
    runs = store.list_ingestion_runs(dataset_key="equity_daily")
    assert runs[0].status == "empty_suspect"


@pytest.mark.unit
@pytest.mark.pit
def test_explicit_root_validation_and_fuyao_emergency_fallback_marking(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / ".git").mkdir()

    with pytest.raises(ValueError, match="absolute"):
        validate_explicit_data_roots(
            data_root=Path("relative/data"),
            state_root=tmp_path / "state",
        )

    with pytest.raises(ValueError, match="workspace"):
        validate_explicit_data_roots(
            data_root=workspace / "data",
            state_root=tmp_path / "state",
            forbidden_workspace_root=workspace,
        )

    validated = validate_explicit_data_roots(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
        forbidden_workspace_root=workspace,
    )
    assert validated == (tmp_path / "data", tmp_path / "state")

    # Fuyao emergency fallback toggle persists state and stamps source='fuyao_fallback'
    guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    assert guard.is_enabled() is False
    state = guard.set_enabled(True, reason="tushare outage > 2 days")
    assert state.enabled is True
    assert guard.is_enabled() is True
    assert guard.effective_source() == "fuyao_fallback"

    tagged = guard.tag_fallback_frame(
        pl.DataFrame({"instrument_id": [1], "close": [10.0], "source": ["fuyao"]})
    )
    assert tagged["source"].to_list() == ["fuyao_fallback"]
