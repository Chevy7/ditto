"""Tests for adj_factor jump auto-quarantine (local-154) and 3-level Lake DQ gate."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.adj_quarantine import (
    ADJ_STATUS_OK,
    ADJ_STATUS_SUSPECT_JUMP,
    quarantine_adj_factor_jumps,
)
from ditto_data.quality.lake_dq_gate import LakeDQGateError, LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.query_clock import QueryClock


def _seed_calendar(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


def _make_equity_daily_frame() -> pl.DataFrame:
    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)
    return pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 2, 2, 2, 3, 3, 3],
            "trade_date": [d1, d2, d3, d1, d2, d3, d1, d2, d3],
            "ticker": [
                "000001.SZ",
                "000001.SZ",
                "000001.SZ",  # Healthy with real ex-div on d2
                "920145.BJ",
                "920145.BJ",
                "920145.BJ",  # BSE reset-to-1.0 without dividend
                "920627.BJ",
                "920627.BJ",
                "920627.BJ",  # BSE alternating reverse jump
            ],
            "board": ["main"] * 3 + ["bse"] * 6,
            "open": [10.0] * 9,
            "high": [10.5] * 9,
            "low": [9.8] * 9,
            "close": [10.2] * 9,
            "pre_close": [10.0] * 9,
            "volume": [1e6] * 9,
            "amount": [1.02e7] * 9,
            "adj_factor": [
                2.0,
                2.10,
                2.10,  # 000001.SZ: +5% explained by dividend on d2
                8.0882,
                1.0,
                1.0,  # 920145.BJ: unexplained anchor reset to 1.0 on d2
                2.0,
                0.864,
                2.0,  # 920627.BJ: alternating -56.8% / +131.4%
            ],
            "up_limit": [11.0] * 9,
            "down_limit": [9.0] * 9,
            "limit_rule": ["NORMAL"] * 9,
            "is_suspended": [False] * 9,
            "is_st": [False] * 9,
            "is_limit_up": [False] * 9,
            "is_limit_down": [False] * 9,
            "is_one_word_limit": [False] * 9,
            "adj_status": [ADJ_STATUS_OK] * 9,
            "source": ["tushare"] * 9,
        }
    )


@pytest.mark.unit
@pytest.mark.pit
def test_bse_adj_jump_refetch_heals_one_and_quarantines_persistent_without_blocking(
    tmp_path: Path,
) -> None:
    """local-154: refetch heals 920145.BJ; persistent 920627.BJ is quarantined."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 5, 25), date(2026, 6, 15))
    frame = _make_equity_daily_frame()
    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)

    # Dividend ex-date explains 000001.SZ jump on d2
    ex_divs = [(1, d2)]
    refetch_calls: list[str] = []

    def _refetch(ts_code: str) -> pl.DataFrame:
        refetch_calls.append(ts_code)
        if ts_code == "920145.BJ":
            # Full-history refetch fixes anchor reset!
            return pl.DataFrame(
                {"trade_date": [d1, d2, d3], "adj_factor": [8.0882, 8.0882, 8.0882]}
            )
        # 920627.BJ stays corrupted upstream
        return pl.DataFrame(
            {"trade_date": [d1, d2, d3], "adj_factor": [2.0, 0.864, 2.0]}
        )

    result = quarantine_adj_factor_jumps(
        frame,
        dataset_key="eq_bars_daily",
        dividend_ex_dates=ex_divs,
        refetch_instrument=_refetch,
        catalog_store=cat_store,
    )

    # Healthy stock never refetched; both BSE anomalies refetched once
    assert refetch_calls == ["920145.BJ", "920627.BJ"]
    assert result.healed_ts_codes == ("920145.BJ",)
    assert result.quarantined_ts_codes == ("920627.BJ",)

    # 000001.SZ & healed 920145.BJ stay OK; 920627.BJ d2 & d3 are SUSPECT_JUMP
    by_key = {
        (r["ticker"], r["trade_date"]): r["adj_status"] for r in result.frame.to_dicts()
    }
    assert by_key[("000001.SZ", d2)] == ADJ_STATUS_OK
    assert by_key[("920145.BJ", d2)] == ADJ_STATUS_OK
    assert by_key[("920627.BJ", d2)] == ADJ_STATUS_SUSPECT_JUMP
    assert by_key[("920627.BJ", d3)] == ADJ_STATUS_SUSPECT_JUMP

    # Recorded in dq_anomalies as L2_QUARANTINE_ROW / ADJ_SUSPECT_JUMP
    anomalies = cat_store.list_dq_anomalies(
        dataset_key="eq_bars_daily", disposition="quarantined"
    )
    assert len(anomalies) == 2
    assert all(a.severity == "L2_QUARANTINE_ROW" for a in anomalies)
    assert all(a.rule_code == "ADJ_SUSPECT_JUMP" for a in anomalies)
    assert all(a.ts_code == "920627.BJ" for a in anomalies)

    # Write full frame to Tier 1 Lake: default query excludes SUSPECT_JUMP rows,
    # while healthy stocks and healed BSE stock remain visible!
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    qsvc = LakeQueryService(cache=cache, reference_store=ref_store)
    writer.write_partition("eq_bars_daily", result.frame, partition_key="2026")

    default_view = qsvc.query("eq_bars_daily", clock=QueryClock.post_close(d3))
    suspect_rows = default_view.filter(pl.col("ticker") == "920627.BJ")
    assert suspect_rows["trade_date"].to_list() == [d1]
    assert default_view.filter(pl.col("ticker") == "000001.SZ").height == 3
    assert default_view.filter(pl.col("ticker") == "920145.BJ").height == 3

    # Disclosure mode (include_quarantined=True) surfaces quarantined rows for UI
    disclosure_view = qsvc.query(
        "eq_bars_daily", clock=QueryClock.post_close(d3), include_quarantined=True
    )
    assert (
        disclosure_view.filter(pl.col("adj_status") == ADJ_STATUS_SUSPECT_JUMP).height
        == 2
    )


@pytest.mark.unit
def test_lake_dq_gate_enforces_three_levels_l1_l2_l3(tmp_path: Path) -> None:
    """L1 rejects write, L2 quarantines rows, L3 degrades with badge."""
    store = LakeCatalogStore(tmp_path / "state")
    gate = LakeDQGateService(catalog_store=store)

    # L1 reject: missing required columns
    with pytest.raises(LakeDQGateError):
        gate.evaluate("eq_bars_daily", pl.DataFrame({"instrument_id": [1]}))
    l1_anoms = store.list_dq_anomalies(dataset_key="eq_bars_daily", disposition="open")
    assert any(a.severity == "L1_REJECT_WRITE" for a in l1_anoms)

    # L2 quarantine + L3 business warning degrade
    frame = _make_equity_daily_frame().filter(pl.col("ticker") == "920627.BJ")
    outcome = gate.evaluate(
        "eq_bars_daily",
        frame,
        business_rules=[
            {
                "rule": "range_check",
                "column": "close",
                "min_ratio": 0.99,
                "max_ratio": 1.01,
                "message": "tight ratio warning",
            }
        ],
        target_date=date(2026, 6, 3),
    )
    assert outcome.status == "degraded"
    assert outcome.degraded_reason is not None
    assert len(outcome.quarantined_anomalies) == 2
    assert len(outcome.business_issues) == 1


@pytest.mark.unit
def test_prior_frame_detects_single_day_jump_alternating_and_infers_ex_dividend(
    tmp_path: Path,
) -> None:
    """Correctness #9a: single-day batch compares vs prior_frame & infers ex-div."""
    store = LakeCatalogStore(tmp_path / "state")
    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)

    prior = pl.DataFrame(
        {
            "instrument_id": [1, 2, 3, 3],
            "trade_date": [d2, d2, d1, d2],
            "ticker": ["600261.SH", "920145.BJ", "920627.BJ", "920627.BJ"],
            "board": ["main", "bse", "bse", "bse"],
            "open": [16.5, 10.0, 10.0, 10.0],
            "high": [16.8, 10.5, 10.5, 10.5],
            "low": [16.1, 9.8, 9.8, 9.8],
            "close": [16.22, 10.2, 10.2, 10.2],
            "pre_close": [16.76, 10.0, 10.0, 10.0],
            "volume": [1e6] * 4,
            "amount": [1.622e7, 1.02e7, 1.02e7, 1.02e7],
            "adj_factor": [7.107, 8.0882, 2.0, 0.864],
            "up_limit": [18.0, 13.0, 13.0, 13.0],
            "down_limit": [14.0, 7.0, 7.0, 7.0],
            "limit_rule": ["main_10pct", "bse_30pct", "bse_30pct", "bse_30pct"],
            "is_suspended": [False] * 4,
            "is_st": [False] * 4,
            "is_limit_up": [False] * 4,
            "is_limit_down": [False] * 4,
            "is_one_word_limit": [False] * 4,
            "adj_status": [ADJ_STATUS_OK] * 4,
            "source": ["tushare"] * 4,
        }
    )
    # Single-day incoming batch on d3:
    # - 600261.SH: genuine ex-dividend (16.22/10.71 == 10.7634/7.107) -> OK
    # - 920145.BJ: anchor reset to 1.0 (pre_close==prev_close) -> SUSPECT_JUMP
    # - 920627.BJ: alternating reverse jump back to 2.0 -> SUSPECT_JUMP
    incoming = pl.DataFrame(
        {
            "instrument_id": [1, 2, 3],
            "trade_date": [d3, d3, d3],
            "ticker": ["600261.SH", "920145.BJ", "920627.BJ"],
            "board": ["main", "bse", "bse"],
            "open": [10.8, 10.2, 10.2],
            "high": [10.9, 10.5, 10.5],
            "low": [10.7, 9.8, 9.8],
            "close": [10.84, 10.2, 10.2],
            "pre_close": [10.71, 10.2, 10.2],
            "volume": [1e6, 1e6, 1e6],
            "amount": [1.084e7, 1.02e7, 1.02e7],
            "adj_factor": [10.7634, 1.0, 2.0],
            "up_limit": [11.78, 13.26, 13.26],
            "down_limit": [9.64, 7.14, 7.14],
            "limit_rule": ["main_10pct", "bse_30pct", "bse_30pct"],
            "is_suspended": [False, False, False],
            "is_st": [False, False, False],
            "is_limit_up": [False, False, False],
            "is_limit_down": [False, False, False],
            "is_one_word_limit": [False, False, False],
            "adj_status": [ADJ_STATUS_OK, ADJ_STATUS_OK, ADJ_STATUS_OK],
            "source": ["tushare", "tushare", "tushare"],
        }
    )

    gate = LakeDQGateService(catalog_store=store)
    outcome = gate.evaluate(
        "eq_bars_daily",
        incoming,
        prior_frame=prior,
        target_date=d3,
    )
    # Only incoming day rows are returned (never prior rows)
    assert outcome.frame.height == 3
    assert outcome.frame["trade_date"].to_list() == [d3, d3, d3]
    status_by_code = {
        row["ticker"]: row["adj_status"] for row in outcome.frame.to_dicts()
    }
    assert status_by_code == {
        "600261.SH": ADJ_STATUS_OK,
        "920145.BJ": ADJ_STATUS_SUSPECT_JUMP,
        "920627.BJ": ADJ_STATUS_SUSPECT_JUMP,
    }
    assert {a.ts_code for a in outcome.quarantined_anomalies} == {
        "920145.BJ",
        "920627.BJ",
    }
    # Valid OHLC/prices pass default stock_daily.yml business rules -> status ready
    assert outcome.business_issues == ()
    assert outcome.status == "ready"


@pytest.mark.unit
def test_lake_dq_gate_loads_default_yaml_l2_business_rules_when_none(
    tmp_path: Path,
) -> None:
    """Correctness #9c / Spec c1: default YAML L2 rules run when business_rules=None."""
    store = LakeCatalogStore(tmp_path / "state")
    gate = LakeDQGateService(catalog_store=store)
    bad_ohlc = (
        _make_equity_daily_frame()
        .filter(pl.col("ticker") == "000001.SZ")
        .head(1)
        .with_columns(
            pl.lit(8.0).alias("high"),  # violates high >= low (9.8) in stock_daily.yml
        )
    )
    outcome = gate.evaluate(
        "eq_bars_daily",
        bad_ohlc,
        target_date=date(2026, 6, 1),
    )
    assert outcome.status == "degraded"
    assert any(
        issue.rule_name == "ohlc_consistency" for issue in outcome.business_issues
    )
    anoms = store.list_dq_anomalies(dataset_key="eq_bars_daily", disposition="open")
    assert any(a.rule_code == "L2_BUSINESS_OHLC_CONSISTENCY" for a in anoms)
