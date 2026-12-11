"""Pure unit & PIT tests for ingestion guards (bisection, EMPTY_SUSPECT, roots)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_data.ingestion.guards import (
    FuyaoEmergencyFallbackGuard,
    evaluate_empty_suspect,
    fetch_with_bisection_guard,
    validate_explicit_data_roots,
)
from ditto_data.sources.throttle import (
    MinIntervalThrottle,
    parse_retry_after_seconds,
    retry_after_backoff_seconds,
)


@pytest.mark.unit
def test_retry_after_header_parsing() -> None:
    assert parse_retry_after_seconds("15") == 15.0
    assert parse_retry_after_seconds("200", cap_seconds=120.0) == 120.0
    assert parse_retry_after_seconds("-5") == 0.0
    assert parse_retry_after_seconds("   ") is None
    assert parse_retry_after_seconds("invalid") is None
    assert parse_retry_after_seconds(None) is None
    assert parse_retry_after_seconds("Mon, 01 Jan 2020 00:00:00 GMT") == 0.0
    assert retry_after_backoff_seconds("5", attempt=2) == 5.0
    assert retry_after_backoff_seconds(None, attempt=3, base_seconds=1.0) == 4.0

    throttle = MinIntervalThrottle(0.005)
    throttle.wait()
    throttle.wait()
    MinIntervalThrottle(0.0).wait()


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

    # Inverted window raises ValueError; single-day hit cap stops without infinite split
    with pytest.raises(ValueError, match="end_date"):
        fetch_with_bisection_guard(
            _capped_fetch,
            start_date=date(2026, 6, 5),
            end_date=date(2026, 6, 1),
            page_cap=6,
        )
    single_day = fetch_with_bisection_guard(
        lambda s, e: pl.DataFrame({"trade_date": [s, s]}),
        start_date=date(2026, 6, 5),
        end_date=date(2026, 6, 5),
        page_cap=2,
    )
    assert single_day.height == 2


@pytest.mark.unit
@pytest.mark.pit
def test_evaluate_empty_suspect_thresholds() -> None:
    closed_decision = evaluate_empty_suspect(
        row_count=0,
        baseline_row_count=4,
        is_open_trading_day=False,
        high_cardinality_daily=True,
    )
    assert closed_decision.is_suspect is False

    low_card = evaluate_empty_suspect(
        row_count=1,
        baseline_row_count=100,
        is_open_trading_day=True,
        high_cardinality_daily=False,
    )
    assert low_card.is_suspect is False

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

    ok_decision = evaluate_empty_suspect(
        row_count=4,
        baseline_row_count=4,
        is_open_trading_day=True,
        high_cardinality_daily=True,
    )
    assert ok_decision.is_suspect is False


@pytest.mark.unit
@pytest.mark.pit
def test_explicit_root_validation_and_fallback_frame_tagging(tmp_path: Path) -> None:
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

    guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    tagged = guard.tag_fallback_frame(
        pl.DataFrame({"instrument_id": [1], "close": [10.0], "source": ["fuyao"]})
    )
    assert tagged["source"].to_list() == ["fuyao_fallback"]
