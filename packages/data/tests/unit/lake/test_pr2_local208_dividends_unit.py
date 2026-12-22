"""PR-2 tests for local-208 D1-D8 dividend schema, resolution, PIT, D4(a), and D6."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.dividends import (
    DIVIDEND_RULINGS,
    annotate_raw_dividends,
    resolve_implemented_dividends,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.quality.dividend_reconciliation import (
    KNOWN_DIFFERENTIAL_DIVIDEND_EXEMPTIONS,
    reconcile_dividends_with_eltdx,
)
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.eltdx.adapter import (
    EldtxCapitalChangeRecord,
    EldtxIntradayAdapter,
)
from ditto_data.sources.eltdx.client_pool import EldtxClientPool
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_TAXONOMY_CSV = (
    _REPO_ROOT
    / "docs"
    / "evidence"
    / "local-208-dividend-variants"
    / "dividend_dup_taxonomy.csv"
)


def _seed_calendar(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


def _seed_stock(store: ReferenceStore, iid: int, ts_code: str) -> None:
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=iid,
                ts_code=ts_code,
                ticker=ts_code.split(".", maxsplit=1)[0],
                name=f"Stock-{iid}",
                asset_class="stock",
                exchange="SSE" if ts_code.endswith(".SH") else "SZSE",
                board="main",
                is_active=True,
            )
        ]
    )


@pytest.mark.unit
def test_d1_10_column_pk_preserves_stage_and_multi_row_same_ex_date_events(
    tmp_path: Path,
) -> None:
    """D1: 10-col PK keeps stage rows + multi-row same-(ann_date, ex_date) intact."""
    spec = LAKE_DATASET_SPECS["corp_dividend_events"]
    assert spec.date_column == "imp_ann_date"
    # local-214 D2.5: 3 Float64 PK columns replaced with deterministic terms_hash.
    assert len(spec.primary_key_columns) == 8
    assert "terms_hash" in spec.primary_key_columns

    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    reader = LakePartitionReader(lake_root=tmp_path / "lake")

    df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 1],
            "event_key": [
                "1:2017-07-07:2016-12-31:0.46",
                "1:2017-07-07:2016-12-31:0.46",
                "1:2017-07-07:2016-12-31:2.51",
                "1:2017-07-07:2016-12-31:2.97",
            ],
            "ann_date": [
                date(2017, 3, 18),
                date(2017, 7, 3),
                date(2017, 7, 3),
                date(2017, 7, 3),
            ],
            "imp_ann_date": [
                None,
                date(2017, 7, 3),
                date(2017, 7, 3),
                date(2017, 7, 3),
            ],
            "available_date": [
                date(2017, 3, 20),
                date(2017, 7, 4),
                date(2017, 7, 4),
                date(2017, 7, 4),
            ],
            "ex_date": [date(2017, 7, 7)] * 4,
            "period_end_date": [
                date(2016, 12, 31),
                date(2016, 12, 31),
                date(2016, 12, 31),
                date(2016, 12, 31),
            ],
            "base_date": [date(2016, 12, 31)] * 4,
            "record_date": [date(2017, 7, 6)] * 4,
            "pay_date": [date(2017, 7, 7)] * 4,
            "cash_div_per_share_pretax": [0.46, 0.46, 2.51, 2.97],
            "stock_div_per_share": [0.0, 0.0, 0.0, 0.0],
            "stage": ["预案", "实施", "实施", "实施"],
            "is_cancelled": [False] * 4,
            "superseded_date": [date(9999, 12, 31)] * 4,
        }
    )
    receipt = writer.write_partition("corp_dividend_events", df, partition_key="all")
    assert receipt.row_count == 4
    stored = reader.read_partition("corp_dividend_events", "all")
    assert stored.height == 4
    assert sorted(stored["cash_div_per_share_pretax"].to_list()) == [
        0.46,
        0.46,
        2.51,
        2.97,
    ]


@pytest.mark.unit
def test_d2_resolution_covers_all_19_non_t1_taxonomy_cases_and_upstream_errors(
    tmp_path: Path,
) -> None:
    """D2: All 19 non-T1 taxonomy groups + 3 upstream errors resolve cleanly."""
    assert _TAXONOMY_CSV.exists(), f"Missing evidence CSV: {_TAXONOMY_CSV}"
    with _TAXONOMY_CSV.open(encoding="utf-8") as fh:
        taxonomy_rows = list(csv.DictReader(fh))
    non_t1 = [r for r in taxonomy_rows if not r["kind"].startswith("T1")]
    assert len(non_t1) == 19

    # Expected ruled / resolved cash_div_tax per (ts_code, ex_date)
    # (None means excluded fail-closed pending ruling or non-dividend).
    expected_cash: dict[tuple[str, date], float | None] = {
        ("601088.SH", date(2017, 7, 10)): 2.97,
        ("601601.SH", date(2021, 6, 30)): 1.30,
        ("600188.SH", date(2022, 7, 14)): 2.00,
        ("600188.SH", date(2023, 7, 17)): 4.30,
        ("002352.SZ", date(2024, 11, 7)): 1.40,
        ("600803.SH", date(2025, 7, 22)): 1.03,
        ("603259.SH", date(2025, 5, 21)): 1.33169,
        ("600989.SH", date(2024, 7, 24)): 0.3158,
        ("600317.SH", date(2014, 6, 16)): 0.529,
        ("300325.SZ", date(2016, 6, 16)): None,  # exclude_unruled
        ("000615.SZ", date(2025, 12, 29)): 0.0,
    }

    # Parse every non-T1 group directly from the CSV ``rows`` column.
    def _parse_d8(tok: str) -> date | None:
        if tok == "None" or len(tok) != 8:
            return None
        return date(int(tok[:4]), int(tok[4:6]), int(tok[6:8]))

    rows: list[dict[str, object]] = []
    for idx, rec in enumerate(non_t1, start=1):
        ts_code = rec["ts_code"].strip().upper()
        ex_d = _parse_d8(rec["ex_date"].strip())
        assert ex_d is not None
        for part in rec["rows"].split(" | "):
            tokens = part.strip().split()
            kv = dict(zip(tokens[0::2], tokens[1::2], strict=True))
            rows.append(
                {
                    "instrument_id": idx,
                    "ticker": ts_code,
                    "ann_date": _parse_d8(kv["ann"]) or (ex_d - timedelta(days=10)),
                    "imp_ann_date": _parse_d8(kv["imp"]) or (ex_d - timedelta(days=5)),
                    "ex_date": ex_d,
                    "period_end_date": _parse_d8(kv["end"]),
                    "record_date": ex_d - timedelta(days=1),
                    "pay_date": ex_d,
                    "cash_div_per_share_pretax": float(kv["cash"]),
                    "stock_div_per_share": float(kv["stk"]),
                    "stage": "实施",
                }
            )

    res = resolve_implemented_dividends(pl.DataFrame(rows))
    by_key = {(row["ticker"], row["ex_date"]): row for row in res.frame.to_dicts()}
    conflict_keys = {(c.ts_code, c.ex_date) for c in res.unresolved_conflicts}

    # Every one of the 19 groups is either cleanly resolved (1 row) or explicitly
    # recorded as excluded_unruled (300325.SZ).
    assert conflict_keys == {("300325.SZ", date(2016, 6, 16))}
    assert len(by_key) == 18

    for key, exp_val in expected_cash.items():
        if exp_val is None:
            assert key not in by_key
            assert key in conflict_keys
        else:
            assert key in by_key, f"Missing resolved event for {key}"
            assert by_key[key]["cash_div_per_share_pretax"] == pytest.approx(
                exp_val, abs=1e-4
            )

    # Verify the 3 upstream errors: Ninebot CDR (4 dates / 10), Baofeng 2021-05-20,
    # and DeRUCCI 001323.SZ 2025-06-09 (inject_missing with PIT cutoff).
    ninebot_expected = [
        (date(2024, 5, 24), 2.835, 0.2835),
        (date(2025, 6, 13), 11.31, 1.131),
        (date(2025, 10, 31), 4.2073, 0.42073),
        (date(2026, 8, 7), 12.3852, 1.23852),
    ]
    ninebot_df = pl.DataFrame(
        [
            {
                "instrument_id": 9001,
                "ticker": "689009.SH",
                "ann_date": ex_d - timedelta(days=5),
                "imp_ann_date": ex_d - timedelta(days=5),
                "ex_date": ex_d,
                "cash_div_per_share_pretax": raw_val,
                "stock_div_per_share": 0.0,
                "stage": "实施",
            }
            for ex_d, raw_val, _ in ninebot_expected
        ]
        + [
            {
                "instrument_id": 9002,
                "ticker": "600989.SH",
                "ann_date": date(2021, 5, 13),
                "imp_ann_date": date(2021, 5, 13),
                "ex_date": date(2021, 5, 20),
                "cash_div_per_share_pretax": 0.32091,
                "stock_div_per_share": 0.0,
                "stage": "实施",
            }
        ]
    )
    nb_res = resolve_implemented_dividends(ninebot_df)
    nb_map = {
        (r["ticker"], r["ex_date"]): r["cash_div_per_share_pretax"]
        for r in nb_res.frame.to_dicts()
    }
    for ex_d, _, exp_cdr in ninebot_expected:
        assert nb_map[("689009.SH", ex_d)] == pytest.approx(exp_cdr, abs=1e-6)
    assert nb_map[("600989.SH", date(2021, 5, 20))] == pytest.approx(0.32091, abs=1e-6)

    # DeRUCCI 001323.SZ 2025-06-09 inject_missing obeys PIT QueryClock!
    store = ReferenceStore(tmp_path / "derucci_state")
    _seed_calendar(store, date(2025, 5, 1), date(2025, 6, 30))
    _seed_stock(store, 1323, "001323.SZ")
    before_ann = resolve_implemented_dividends(
        pl.DataFrame(),
        clock=QueryClock.post_close(date(2025, 6, 2)),
        reference_store=store,
        instrument_ids=[1323],
    )
    assert before_ann.frame.is_empty()
    after_ann = resolve_implemented_dividends(
        pl.DataFrame(),
        clock=QueryClock.post_close(date(2025, 6, 3)),
        reference_store=store,
        instrument_ids=[1323],
    )
    assert after_ann.frame.height == 1
    assert after_ann.frame["cash_div_per_share_pretax"].to_list() == [
        pytest.approx(1.0)
    ]
    assert after_ann.frame["resolution_source"].to_list() == ["ruling_injected"]


@pytest.mark.unit
def test_d8_21_stk_div_rulings_and_unruled_conflict_fail_closed() -> None:
    """D8: All 21 stk_div discrepancies are ruled (14 override + 7 exclude_unruled)."""
    d8_override = [
        r
        for r in DIVIDEND_RULINGS.values()
        if "D8" in r.basis and r.action == "override"
    ]
    d8_exclude = [
        r
        for r in DIVIDEND_RULINGS.values()
        if "D8" in r.basis and r.action == "exclude_unruled"
    ]
    assert len(d8_override) == 14
    assert len(d8_exclude) == 7

    # Unruled ambiguous same-period different-amount rows MUST fail closed (Rule 4).
    ambiguous = pl.DataFrame(
        {
            "instrument_id": [55, 55],
            "ticker": ["600999.SH", "600999.SH"],
            "ann_date": [date(2026, 6, 1), date(2026, 6, 1)],
            "imp_ann_date": [date(2026, 6, 2), date(2026, 6, 2)],
            "ex_date": [date(2026, 6, 10), date(2026, 6, 10)],
            "period_end_date": [date(2025, 12, 31), date(2025, 12, 31)],
            "cash_div_per_share_pretax": [0.50, 0.80],
            "stock_div_per_share": [0.0, 0.0],
            "stage": ["实施", "实施"],
        }
    )
    res = resolve_implemented_dividends(ambiguous)
    assert res.frame.is_empty()
    assert len(res.unresolved_conflicts) == 1
    assert res.unresolved_conflicts[0].ts_code == "600999.SH"

    # Unruled distinct non-null period rows (e.g. annual + Q1) sum cleanly (Rule 3).
    distinct_periods = ambiguous.with_columns(
        pl.Series("period_end_date", [date(2025, 12, 31), date(2026, 3, 31)])
    )
    summed = resolve_implemented_dividends(distinct_periods)
    assert summed.frame.height == 1
    assert summed.frame["cash_div_per_share_pretax"].to_list() == [pytest.approx(1.30)]
    assert summed.frame["resolution_source"].to_list() == ["sum_distinct_periods"]


@pytest.mark.unit
@pytest.mark.pit
def test_d3_pit_uses_imp_ann_date_not_proposal_ann_date_and_hides_stage_rows(
    tmp_path: Path,
) -> None:
    """D3 future-sentinel: corp_dividend_events is invisible until imp_ann_date."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 3, 1), date(2026, 6, 30))
    _seed_stock(ref_store, 1, "600519.SH")

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )

    writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "event_key": ["1:2026-05-20:proposal", "1:2026-05-20:impl"],
                "ann_date": [date(2026, 4, 1), date(2026, 4, 1)],
                "imp_ann_date": [None, date(2026, 5, 11)],
                "available_date": [date(2026, 4, 2), date(2026, 5, 12)],
                "ex_date": [date(2026, 5, 20), date(2026, 5, 20)],
                "record_date": [date(2026, 5, 19), date(2026, 5, 19)],
                "pay_date": [date(2026, 5, 20), date(2026, 5, 20)],
                "cash_div_per_share_pretax": [10.0, 10.0],
                "stock_div_per_share": [0.0, 0.0],
                "stage": ["预案", "实施"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
            }
        ),
        partition_key="all",
    )

    # After proposal ann_date (Apr 1) but BEFORE imp_ann_date (May 11): ZERO rows!
    assert query_svc.query(
        "corp_dividend_events", clock=QueryClock.post_close(date(2026, 4, 15))
    ).is_empty()
    assert query_svc.query(
        "corp_dividend_events", clock=QueryClock.pre_open(date(2026, 5, 11))
    ).is_empty()

    # On POST_CLOSE(imp_ann_date = May 11): still hidden (T1.8 PRE_OPEN next day)!
    assert query_svc.query(
        "corp_dividend_events", clock=QueryClock.post_close(date(2026, 5, 11))
    ).is_empty()

    # On PRE_OPEN(May 12): only implemented row visible!
    vis = query_svc.query(
        "corp_dividend_events", clock=QueryClock.pre_open(date(2026, 5, 12))
    )
    assert vis.height == 1
    assert vis["stage"].to_list() == ["实施"]

    # Raw inspection query preserves stage rows and annotates them for UI/human view.
    raw = annotate_raw_dividends(
        query_svc.query_raw_dividends(clock=QueryClock.pre_open(date(2026, 5, 12)))
    )
    assert raw.height == 2
    assert sorted(raw["is_stage_row"].to_list()) == [False, True]
    assert raw["is_duplicate_ex_date"].to_list() == [True, True]


@pytest.mark.unit
def test_d4a_replace_window_eliminates_rescheduled_ghost_dividend(
    tmp_path: Path,
) -> None:
    """D4(a): replace_window removes rescheduled/retracted ghost rows cleanly."""
    store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=store)
    reader = LakePartitionReader(lake_root=tmp_path / "lake")

    # Seed historical 2025 row + initial 2026 row with ex_date=2026-05-20.
    initial = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "event_key": ["1:2025-05-20", "1:2026-05-20"],
            "ann_date": [date(2025, 4, 1), date(2026, 4, 1)],
            "imp_ann_date": [date(2025, 5, 10), date(2026, 5, 12)],
            "available_date": [date(2025, 5, 12), date(2026, 5, 13)],
            "ex_date": [date(2025, 5, 20), date(2026, 5, 20)],
            "record_date": [date(2025, 5, 19), date(2026, 5, 19)],
            "pay_date": [date(2025, 5, 20), date(2026, 5, 20)],
            "cash_div_per_share_pretax": [0.5, 0.8],
            "stock_div_per_share": [0.0, 0.0],
            "stage": ["实施", "实施"],
            "is_cancelled": [False, False],
            "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
        }
    )
    writer.write_partition("corp_dividend_events", initial, partition_key="all")

    # Upstream reschedules ex_date from 2026-05-20 to 2026-05-25 inside rolling window.
    rescheduled = pl.DataFrame(
        {
            "instrument_id": [1],
            "event_key": ["1:2026-05-25"],
            "ann_date": [date(2026, 4, 1)],
            "imp_ann_date": [date(2026, 5, 12)],
            "available_date": [date(2026, 5, 13)],
            "ex_date": [date(2026, 5, 25)],
            "record_date": [date(2026, 5, 24)],
            "pay_date": [date(2026, 5, 25)],
            "cash_div_per_share_pretax": [0.8],
            "stock_div_per_share": [0.0],
            "stage": ["实施"],
            "is_cancelled": [False],
            "superseded_date": [date(9999, 12, 31)],
        }
    )
    writer.write_partition(
        "corp_dividend_events",
        rescheduled,
        partition_key="all",
        options=LakeWriteOptions(
            replace_window=("imp_ann_date", date(2026, 4, 20), date(2026, 5, 19))
        ),
    )

    stored = reader.read_partition("corp_dividend_events", "all").sort("ex_date")
    # 2025 historical row preserved; old 2026-05-20 ghost removed; 2026-05-25 stored!
    assert stored["ex_date"].to_list() == [date(2025, 5, 20), date(2026, 5, 25)]


@pytest.mark.unit
def test_d6_eltdx_fetch_capital_changes_and_reconciliation_dq_anomalies(
    tmp_path: Path,
) -> None:
    """D6: EldtxIntradayAdapter chunks by 75 and reconciler flags unexempt diffs."""

    @dataclass
    class _FakeRec:
        category_raw: int
        date: str
        c1_value: float
        c2_value: float = 0.0
        c3_value: float = 0.0
        c4_value: float = 0.0

    @dataclass
    class _FakeBlock:
        full_code: str
        records: list[_FakeRec]

    @dataclass
    class _FakeResp:
        blocks: list[_FakeBlock]

    batches_seen: list[list[str]] = []

    class _FakeCorporate:
        def capital_changes(self, codes: list[str]) -> _FakeResp:
            batches_seen.append(list(codes))
            return _FakeResp(
                blocks=[
                    _FakeBlock(
                        full_code="sh600519",
                        records=[
                            _FakeRec(category_raw=1, date="2026-06-20", c1_value=250.0),
                            _FakeRec(category_raw=5, date="2026-06-21", c1_value=999.0),
                        ],
                    )
                ]
            )

    class _FakePool:
        def execute(self, fn: Any) -> Any:
            return fn(type("_Client", (), {"corporate": _FakeCorporate()})())

    adapter = EldtxIntradayAdapter(pool=cast(EldtxClientPool, _FakePool()))
    symbols = [f"{600000 + i}.SH" for i in range(80)]
    recs = adapter.fetch_capital_changes(symbols)
    assert [len(b) for b in batches_seen] == [75, 5]
    # Only category_raw == 1 is retained (category 5 filtered out).
    assert all(r.ts_code == "600519.SH" and r.cash_per_10_shares == 250.0 for r in recs)

    # Reconcile: 1 matched, 1 exempted, 1 cash mismatch, 1 missing in Tushare.
    exempt_code, exempt_date = next(
        iter(sorted(KNOWN_DIFFERENTIAL_DIVIDEND_EXEMPTIONS))
    )
    primary = pl.DataFrame(
        {
            "ticker": ["600519.SH", exempt_code, "000001.SZ"],
            "ex_date": [date(2026, 6, 20), exempt_date, date(2026, 6, 20)],
            "cash_div_per_share_pretax": [25.0, 0.50, 0.50],
            "stage": ["实施", "实施", "实施"],
        }
    )
    tdx_records = (
        EldtxCapitalChangeRecord(
            ts_code="600519.SH",
            ex_date=date(2026, 6, 20),
            cash_per_10_shares=250.0,
        ),
        EldtxCapitalChangeRecord(
            ts_code=exempt_code,
            ex_date=exempt_date,
            cash_per_10_shares=4.85,  # differs, but exempted
        ),
        EldtxCapitalChangeRecord(
            ts_code="000001.SZ",
            ex_date=date(2026, 6, 20),
            cash_per_10_shares=8.0,  # unexempt mismatch vs 5.0/10sh!
        ),
        EldtxCapitalChangeRecord(
            ts_code="000002.SZ",
            ex_date=date(2026, 6, 20),
            cash_per_10_shares=3.5,  # missing in Tushare!
        ),
    )
    store = LakeCatalogStore(tmp_path / "reconcile_state")
    report = reconcile_dividends_with_eltdx(
        primary_frame=primary,
        eltdx_records=tdx_records,
        catalog_store=store,
    )
    assert report.passed is False
    assert report.matched_count == 1
    assert report.exempted_count == 1
    kinds = {(d.ts_code, d.kind) for d in report.discrepancies}
    assert kinds == {
        ("000001.SZ", "cash_mismatch"),
        ("000002.SZ", "missing_in_tushare"),
    }
    anomalies = store.list_dq_anomalies(dataset_key="corp_dividend_events", limit=20)
    assert len(anomalies) == 2
    assert {a.rule_code for a in anomalies} == {"DIVIDEND_ELTDX_RECONCILE_DIFF"}


@pytest.mark.unit
@pytest.mark.pit
def test_correctness_ruling_visibility_fails_closed_on_missing_calendar_and_none_clock(
    tmp_path: Path,
) -> None:
    """Correctness #5: inject_missing fails closed on LookupError or clock=None."""
    store = ReferenceStore(tmp_path / "cal_state")
    # Calendar ends Friday 2025-06-06; Saturday 2025-06-07 is uncovered.
    _seed_calendar(store, date(2025, 6, 1), date(2025, 6, 6))
    _seed_stock(store, 1323, "001323.SZ")

    # 1. clock=None must fail closed (never inject without explicit QueryClock).
    res_no_clock = resolve_implemented_dividends(
        pl.DataFrame(),
        clock=None,
        reference_store=store,
        instrument_ids=[1323],
    )
    assert res_no_clock.frame.is_empty()

    # 2. Missing calendar coverage for a weekend ruling must fail closed.
    from ditto_data.lake.dividends import DividendRuling

    weekend_ruling = {
        ("001323.SZ", date(2025, 6, 9)): DividendRuling(
            ts_code="001323.SZ",
            ex_date=date(2025, 6, 9),
            action="inject_missing",
            cash_div_tax=1.0,
            imp_ann_date=date(2025, 6, 7),
            basis="weekend ruling beyond calendar",
        )
    }
    res_uncovered = resolve_implemented_dividends(
        pl.DataFrame(),
        clock=QueryClock.post_close(date(2025, 6, 7)),
        reference_store=store,
        instrument_ids=[1323],
        rulings=weekend_ruling,
    )
    assert res_uncovered.frame.is_empty()


@pytest.mark.unit
def test_correctness_writer_upgrades_legacy_12_col_ref_dividend_parquet(
    tmp_path: Path,
) -> None:
    """Correctness #1: write_partition aligns legacy 12-col parquet before drift."""
    store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=store)
    reader = LakePartitionReader(lake_root=lake_root)

    # Write a legacy pre-PR-2 12-column corp_dividend_events parquet directly to disk.
    target = lake_root / "corp" / "dividend_events.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    legacy = pl.DataFrame(
        {
            "instrument_id": [1],
            "event_key": ["1:2025-05-20"],
            "ann_date": [date(2025, 4, 1)],
            "available_date": [date(2025, 4, 2)],
            "ex_date": [date(2025, 5, 20)],
            "record_date": [date(2025, 5, 19)],
            "pay_date": [date(2025, 5, 20)],
            "cash_div_per_share_pretax": [0.5],
            "stock_div_per_share": [0.0],
            "bonus_share_ratio": [0.0],
            "transfer_share_ratio": [0.0],
            "share_listing_date": [None],
            "stage": ["实施"],
            "is_cancelled": [False],
            "superseded_date": [date(9999, 12, 31)],
        },
        schema_overrides={"share_listing_date": pl.Date},
    )
    legacy.write_parquet(target)

    incoming = pl.DataFrame(
        {
            "instrument_id": [1],
            "event_key": ["1:2026-05-20"],
            "ann_date": [date(2026, 4, 1)],
            "imp_ann_date": [date(2026, 5, 10)],
            "available_date": [date(2026, 5, 11)],
            "ex_date": [date(2026, 5, 20)],
            "record_date": [date(2026, 5, 19)],
            "pay_date": [date(2026, 5, 20)],
            "cash_div_per_share_pretax": [0.8],
            "stock_div_per_share": [0.0],
            "stage": ["实施"],
            "is_cancelled": [False],
            "superseded_date": [date(9999, 12, 31)],
        }
    )
    # Merge + replace_window must succeed without ColumnNotFoundError on drift.
    r1 = writer.write_partition(
        "corp_dividend_events",
        incoming,
        partition_key="all",
        options=LakeWriteOptions(
            merge_existing=True,
            replace_window=("imp_ann_date", date(2026, 4, 20), date(2026, 5, 20)),
        ),
    )
    assert r1.row_count == 2
    assert reader.read_partition("corp_dividend_events", "all").height == 2

    # Full overwrite (merge_existing=False) against legacy parquet also succeeds!
    legacy.write_parquet(target)
    r2 = writer.write_partition(
        "corp_dividend_events", incoming, partition_key="all", merge_existing=False
    )
    assert r2.row_count == 1


@pytest.mark.unit
def test_spec_v1_nonholder_migration_pure_transfer_fail_closed_and_lifecycle_reconcile(
    tmp_path: Path,
) -> None:
    """Spec (a)2, (c)1, (c)2 & Correctness #9: v1 rulings, pure transfer, lifecycle."""
    # 53 nonholder_distributions.json + local-033 exclusions are loaded.
    assert ("000410.SZ", date(2019, 12, 23)) in DIVIDEND_RULINGS
    assert ("000430.SZ", date(2025, 12, 29)) in DIVIDEND_RULINGS
    assert ("300362.SZ", date(2021, 6, 15)) in DIVIDEND_RULINGS
    assert ("000155.SZ", date(2016, 12, 14)) in DIVIDEND_RULINGS
    assert DIVIDEND_RULINGS[("000410.SZ", date(2019, 12, 23))].action == (
        "exclude_non_dividend"
    )

    # Unruled multi-row pure stock transfer (cash==0, stk>0) fails closed even with
    # distinct end_date values.
    pure_transfer = pl.DataFrame(
        {
            "instrument_id": [77, 77],
            "ticker": ["600888.SH", "600888.SH"],
            "ann_date": [date(2026, 5, 1), date(2026, 5, 2)],
            "imp_ann_date": [date(2026, 5, 10), date(2026, 5, 10)],
            "ex_date": [date(2026, 5, 20), date(2026, 5, 20)],
            "period_end_date": [date(2025, 12, 31), date(2026, 3, 31)],
            "cash_div_per_share_pretax": [0.0, 0.0],
            "stock_div_per_share": [0.5, 1.0],
            "stage": ["实施", "实施"],
        }
    )
    pt_res = resolve_implemented_dividends(pure_transfer)
    assert pt_res.frame.is_empty()
    assert len(pt_res.unresolved_conflicts) == 1
    assert "pure_stock_transfer" in pt_res.unresolved_conflicts[0].reason

    # Reconciler skips TDX events outside [list_date, delist_date] (pre-IPO NEEQ
    # and post-delist old transfer/relist codes like 000765.SZ).
    primary = pl.DataFrame(
        {
            "instrument_id": [1],
            "ticker": ["001267.SZ"],
            "ex_date": [date(2022, 5, 10)],
            "cash_div_per_share_pretax": [0.5],
            "stage": ["实施"],
        }
    )
    tdx = (
        EldtxCapitalChangeRecord("001267.SZ", date(2022, 5, 10), 5.0),
        EldtxCapitalChangeRecord("000765.SZ", date(2022, 5, 10), 5.0),  # post-delist
        EldtxCapitalChangeRecord("920799.BJ", date(2018, 6, 1), 2.0),  # pre-IPO NEEQ
    )
    lifecycles = {
        "000765.SZ": (date(1997, 5, 20), date(2019, 11, 1)),
        "001267.SZ": (date(2021, 11, 17), None),
        "920799.BJ": (date(2020, 7, 27), None),
    }
    store = LakeCatalogStore(tmp_path / "life_state")
    rep = reconcile_dividends_with_eltdx(
        primary_frame=primary,
        eltdx_records=tdx,
        catalog_store=store,
        min_ex_date=date(2015, 1, 1),
        max_ex_date=date(2025, 12, 31),
        instrument_lifecycles=lifecycles,
    )
    assert rep.passed is True
    assert rep.discrepancies == ()


@pytest.mark.unit
def test_query_raw_dividends_edge_cases_and_dividend_helpers(
    tmp_path: Path,
) -> None:
    """Cover query_raw_dividends empty/legacy/future paths and dividend helpers."""
    from ditto_data.lake.dividends import (
        _as_date,
        _as_float,
        _has_special_dividend_shape,
    )

    # Helper parsing & special dividend shape detection.
    assert _as_float("1.25") == pytest.approx(1.25)
    assert _as_float("not-a-number") == 0.0
    assert _as_float("nan") == 0.0
    assert _as_date("20260515") == date(2026, 5, 15)
    assert _as_date("2026-99-99") is None
    assert _has_special_dividend_shape([{"stage": "特别分红实施"}]) is True
    assert (
        _has_special_dividend_shape(
            [{"stage": "实施", "period_end_date": "20260510", "ann_date": "20260510"}]
        )
        is True
    )

    lake_root = tmp_path / "raw_div_lake"
    ref_store = ReferenceStore(tmp_path / "raw_div_state")
    cat_store = LakeCatalogStore(tmp_path / "raw_div_state")
    _seed_calendar(ref_store, date(2026, 5, 1), date(2026, 5, 31))

    def _svc() -> LakeQueryService:
        return LakeQueryService(
            cache=LakeHotCache(
                reader=LakePartitionReader(lake_root=lake_root),
                catalog_store=cat_store,
            ),
            reference_store=ref_store,
        )

    clock = QueryClock.post_close(date(2026, 5, 11))

    # Empty corp_dividend_events returns empty frame.
    assert _svc().query_raw_dividends(clock=clock).is_empty()

    # Parquet without imp_ann_date uses canonical available_date for PIT gating.
    target = lake_root / "corp" / "dividend_events.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "instrument_id": [1],
            "ann_date": [date(2026, 5, 12)],
            "available_date": [date(2026, 5, 13)],
            "ex_date": [date(2026, 5, 20)],
            "cash_div_per_share_pretax": [1.0],
            "stage": ["实施"],
        }
    ).write_parquet(target)
    svc_legacy = _svc()
    # Non-matching instrument_ids -> empty.
    assert svc_legacy.query_raw_dividends(clock=clock, instrument_ids=[999]).is_empty()
    # All rows in future relative to clock -> empty.
    assert svc_legacy.query_raw_dividends(clock=clock).is_empty()
    # T1.8: hidden at 2026-05-12 POST_CLOSE, visible at 2026-05-13 PRE_OPEN.
    assert svc_legacy.query_raw_dividends(
        clock=QueryClock.post_close(date(2026, 5, 12))
    ).is_empty()
    assert (
        svc_legacy.query_raw_dividends(
            clock=QueryClock.pre_open(date(2026, 5, 13))
        ).height
        == 1
    )

    # All-null dates -> empty.
    pl.DataFrame(
        {
            "instrument_id": [1],
            "ticker": ["600519.SH"],
            "ann_date": pl.Series([None], dtype=pl.Date),
            "imp_ann_date": pl.Series([None], dtype=pl.Date),
            "ex_date": [date(2026, 5, 20)],
            "cash_div_per_share_pretax": [1.0],
            "stage": ["实施"],
        }
    ).write_parquet(target)
    assert _svc().query_raw_dividends(clock=clock).is_empty()
