"""Targeted unit tests for local-240 Wave 1B (M01, M02, D03, G44, B13 audit)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_application.queries.instrument_risk_profile import (
    InstrumentRiskProfileQueryService,
)
from ditto_application.queries.markets import MarketsQueryFacade
from ditto_application.queries.system_data_health import (
    BUSINESS_USE_REQUIREMENTS,
    SystemDataHealthQueryService,
)
from ditto_data.catalog.lake_catalog_store import (
    IngestionRunInput,
    LakeCommitRecord,
)
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.ingestion.waves import WAVE_DEFINITIONS
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_weekday_calendar,
    write_etf_bars,
)


def _etf_history_rows(
    iid: int,
    days: list[date],
    *,
    close_start: float = 1.0,
    daily_step: float = 0.01,
    adj_status: str = "OK",
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for idx, d in enumerate(days):
        close = close_start + idx * daily_step
        pre = close_start + (idx - 1) * daily_step if idx > 0 else close_start
        rows.append(
            {
                "instrument_id": iid,
                "trade_date": d,
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "pre_close": pre,
                "volume": 100_000.0,
                "amount": close * 100_000.0,
                "adj_factor": 1.0,
                "adj_status": adj_status,
            }
        )
    return rows


@pytest.mark.unit
def test_m01_m02_etf_eligibility_stale_exclusion_and_reconciliation(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="m01_m02")
    store = fx.reference_store
    seed_weekday_calendar(store, date(2026, 11, 1), date(2027, 1, 15))
    days = store.list_trading_days(date(2026, 11, 20), date(2026, 12, 31))
    target = date(2026, 12, 31)
    assert days[-1] == target
    stale_day = date(2026, 11, 27)

    store.upsert_instruments(
        [
            # Real SZSE 158xxx.SZ ETF -> ELIGIBLE.
            InstrumentMasterRow(
                200101,
                "158008.SZ",
                "158008",
                "华夏国证储能电池ETF",
                "etf",
                "SZSE",
                list_date=date(2024, 3, 1),
                etf_category="sector_theme",
            ),
            # Real ETF without literal "ETF" in name -> ELIGIBLE (true 0.0 return).
            InstrumentMasterRow(
                200102,
                "158066.SZ",
                "158066",
                "某国证红利指数基金",
                "etf",
                "SZSE",
                list_date=date(2024, 3, 1),
                etf_category="dividend",
            ),
            # Off-exchange 158008.OF with stale 11-27 quote +8.28% -> EXCLUDED.
            InstrumentMasterRow(
                200103,
                "158008.OF",
                "158008",
                "华夏国证储能电池",
                "etf",
                "SZSE",
                list_date=None,
                etf_category="sector_theme",
            ),
            # REIT 181001.SZ -> EXCLUDED.
            InstrumentMasterRow(
                200104,
                "181001.SZ",
                "181001",
                "某基础设施REIT",
                "etf",
                "SZSE",
                list_date=date(2026, 9, 3),
                etf_category="sector_theme",
            ),
            # Feeder with literal "ETF" in name -> EXCLUDED.
            InstrumentMasterRow(
                200105,
                "510300.SH",
                "510300",
                "沪深300ETF联接A",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="broad_equity",
            ),
            # Missing list_date -> EXCLUDED.
            InstrumentMasterRow(
                200106,
                "510500.SH",
                "510500",
                "中证500ETF",
                "etf",
                "SSE",
                list_date=None,
                etf_category="broad_equity",
            ),
            # Future list_date -> EXCLUDED.
            InstrumentMasterRow(
                200107,
                "510880.SH",
                "510880",
                "红利ETF",
                "etf",
                "SSE",
                list_date=date(2027, 1, 4),
                etf_category="dividend",
            ),
            # Delisted on target_date -> EXCLUDED.
            InstrumentMasterRow(
                200108,
                "511010.SH",
                "511010",
                "国债ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                delist_date=target,
                etf_category="bond",
            ),
            # Unverified category -> EXCLUDED (no silent sector_theme fallback).
            InstrumentMasterRow(
                200109,
                "562920.SH",
                "562920",
                "某ETF",
                "etf",
                "SSE",
                list_date=date(2024, 1, 1),
                etf_category=None,
            ),
            # Quarantined adjustment -> target_date eligible, excluded from return_20d.
            InstrumentMasterRow(
                200110,
                "518880.SH",
                "518880",
                "黄金ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="gold_commodity",
            ),
            # 1d-only valid ETF -> enters change_rate, NOT return_20d or overview top-6.
            InstrumentMasterRow(
                200111,
                "159915.SZ",
                "159915",
                "创业板ETF",
                "etf",
                "SZSE",
                list_date=date(2020, 1, 1),
                etf_category="broad_equity",
            ),
        ]
    )

    bar_rows: list[dict[str, object]] = []
    # 158008.SZ: 25+ days ending 2026-12-31, close=0.686 (+2.69% on target day).
    bar_rows.extend(
        _etf_history_rows(200101, days[:-1], close_start=0.50, daily_step=0.005)
    )
    bar_rows.append(
        {
            "instrument_id": 200101,
            "trade_date": target,
            "open": 0.67,
            "high": 0.69,
            "low": 0.665,
            "close": 0.686,
            "pre_close": 0.668,
            "volume": 200_000.0,
            "amount": 137_200.0,
            "adj_factor": 1.0,
            "adj_status": "OK",
        }
    )
    # 158066.SZ: flat true 0.0 return across entire window -> stays eligible!
    bar_rows.extend(_etf_history_rows(200102, days, close_start=1.0, daily_step=0.0))
    # 158008.OF: stale 2026-11-27 quote 0.719 (+8.28%)
    bar_rows.append(
        {
            "instrument_id": 200103,
            "trade_date": stale_day,
            "open": 0.664,
            "high": 0.72,
            "low": 0.664,
            "close": 0.719,
            "pre_close": 0.664,
            "volume": 100_000.0,
            "amount": 71_900.0,
            "adj_factor": 1.0,
            "adj_status": "OK",
        }
    )
    # 181001.SZ REIT: huge fake +22% return
    bar_rows.extend(_etf_history_rows(200104, days, close_start=1.0, daily_step=0.05))
    # Orphan bar 200999 (no master row)
    bar_rows.extend(_etf_history_rows(200999, days, close_start=1.0, daily_step=0.02))
    # Quarantined gold ETF 200110
    bar_rows.extend(
        _etf_history_rows(
            200110, days, close_start=5.0, daily_step=0.02, adj_status="SUSPECT_JUMP"
        )
    )
    # 1d-only 200111
    bar_rows.append(
        {
            "instrument_id": 200111,
            "trade_date": target,
            "open": 2.0,
            "high": 2.1,
            "low": 1.99,
            "close": 2.05,
            "pre_close": 2.0,
            "volume": 500_000.0,
            "amount": 1_025_000.0,
            "adj_factor": 1.0,
            "adj_status": "OK",
        }
    )

    write_etf_bars(fx.writer, pl.DataFrame(bar_rows))
    svc = MarketsQueryFacade(
        lake_query=fx.lake_query,
        reference_store=store,
        catalog_store=fx.catalog_store,
    )
    full = svc.get_etf_rotation(clock=QueryClock.post_close(target))
    overview = svc.get_etf_rotation(clock=QueryClock.post_close(target), overview=True)

    assert full.target_date == target
    assert full.trade_date == target
    # 11 master rows + 1 orphan = 12 raw candidates.
    assert full.raw_candidate_count == 12
    assert full.category_eligible_count == 4
    assert full.target_date_eligible_count == 4
    assert full.raw_candidate_count == full.target_date_eligible_count + sum(
        full.exclusion_counts.values()
    )
    assert full.exclusion_counts["off_exchange_otc"] == 1
    assert full.exclusion_counts["non_etf_reit"] == 1
    assert full.exclusion_counts["non_etf_lof_or_feeder"] == 1
    assert full.exclusion_counts["listing_date_unverified"] == 1
    assert full.exclusion_counts["not_yet_listed"] == 1
    assert full.exclusion_counts["delisted"] == 1
    assert full.exclusion_counts["category_unverified"] == 1
    assert full.exclusion_counts["orphan_bar_no_master"] == 1

    # Excluded 158008.OF retains its stale trade_date/close/change_rate for inspection.
    ex_by_ticker = {ex.ticker: ex for ex in full.excluded_items}
    assert ex_by_ticker["158008.OF"].trade_date == stale_day
    assert ex_by_ticker["158008.OF"].close == pytest.approx(0.719)
    assert ex_by_ticker["158008.OF"].first_exclusion_reason == "off_exchange_otc"

    # Full eligible pool contains 158008.SZ, 158066.SZ, 518880.SH, 159915.SZ only.
    full_ids = {it.instrument_id for g in full.groups for it in g.items}
    assert full_ids == {200101, 200102, 200110, 200111}
    assert full.metric_eligible_counts["change_rate"] == 4
    # Only 158008.SZ and 158066.SZ (true 0.0) are eligible for return_20d!
    assert full.metric_eligible_counts["return_20d"] == 2
    # Overview returns exact count (<6) matching full rotation leaders key-for-key.
    ov_items = [it for g in overview.groups for it in g.items]
    assert [it.instrument_id for it in ov_items] == [200101, 200102]
    assert overview.ranked_count == 2
    assert [g.count for g in overview.groups] == [g.count for g in full.groups]


@pytest.mark.unit
def test_m02_post_close_incomplete_pool_does_not_fallback_to_prior_day(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="m02_incomplete")
    store = fx.reference_store
    # Include a holiday gap (Jan 1 closed, Jan 4 open) for PRE_OPEN check too.
    store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 12, 30), True),
            (date(2026, 12, 31), True),
            (date(2027, 1, 1), False),
            (date(2027, 1, 2), False),
            (date(2027, 1, 3), False),
            (date(2027, 1, 4), True),
        ],
    )
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                200201,
                "158008.SZ",
                "158008",
                "储能电池ETF",
                "etf",
                "SZSE",
                list_date=date(2024, 1, 1),
                etf_category="sector_theme",
            )
        ]
    )
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [200201],
                "trade_date": [date(2026, 12, 30)],
                "close": [1.0],
                "pre_close": [0.98],
            }
        ),
    )
    svc = MarketsQueryFacade(
        lake_query=fx.lake_query,
        reference_store=store,
        catalog_store=fx.catalog_store,
    )
    # POST_CLOSE on 12-31 with only 12-30 bar must NOT silently fall back to 12-30.
    post = svc.get_etf_rotation(clock=QueryClock.post_close(date(2026, 12, 31)))
    assert post.target_date == date(2026, 12, 31)
    assert post.trade_date is None
    assert post.data_available is False
    assert post.target_date_eligible_count == 0
    assert post.exclusion_counts == {"stale_quote": 1}
    assert post.excluded_items[0].trade_date == date(2026, 12, 30)

    # PRE_OPEN on 2027-01-04 resolves target_date across holiday to 2026-12-31.
    pre_holiday = svc.get_etf_rotation(clock=QueryClock.pre_open(date(2027, 1, 4)))
    assert pre_holiday.target_date == date(2026, 12, 31)


@pytest.mark.unit
def test_d03_system_data_health_lagging_wave_exec_and_fred_isolation(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="d03_health")
    seed_weekday_calendar(fx.reference_store, date(2026, 12, 1), date(2027, 1, 15))
    cat = fx.catalog_store
    target = date(2026, 12, 31)
    lag_date = date(2026, 12, 17)

    # Populate all required datasets for BUSINESS_USE_REQUIREMENTS, with
    # fin_statement_vintages lagging at 2026-12-17.
    all_req = sorted(
        {ds for spec in BUSINESS_USE_REQUIREMENTS for ds in spec.required_datasets}
    )
    wave2_ds = WAVE_DEFINITIONS["wave2"].datasets
    other_wave2 = [ds for ds in wave2_ds if ds != "fin_statement_vintages"]
    wave2_lagging = {"fin_statement_vintages", other_wave2[-2], other_wave2[-1]}
    planned_dates: dict[str, date] = {}
    for ds in wave2_ds:
        planned_dates[ds] = lag_date if ds in wave2_lagging else target
    for ds in all_req:
        if ds not in planned_dates:
            planned_dates[ds] = target
    for ds, bdate in sorted(planned_dates.items()):
        cat.commit_lake_write(
            LakeCommitRecord(
                dataset_key=ds,
                partition_key="2026",
                wave=LAKE_DATASET_SPECS[ds].wave,
                latest_business_date=bdate,
                row_count=100,
                checksum_sha256="abc",
                status="ready",
                source="tushare",
            )
        )
    cat.record_ingestion_run(
        IngestionRunInput(
            run_id="run-wave2-target",
            wave="wave2",
            dataset_key=wave2_ds[0],
            target_date=target,
            status="success",
            source="tushare",
            rows_fetched=10,
            rows_written=10,
            duration_ms=100.0,
        )
    )
    # wave4 has 0 datasets ready and NO run for target_date.
    svc = SystemDataHealthQueryService(
        catalog_store=cat,
        reference_store=fx.reference_store,
        fallback_guard=FuyaoEmergencyFallbackGuard(state_root=tmp_path),
        lake_reader=fx.reader,
        tushare_configured=True,
        fred_configured=False,
        cst_clock=lambda: datetime(2026, 12, 31, 21, 0, tzinfo=UTC),
    )
    health = svc.get_data_health()

    use_by_key = {u.use_key: u for u in health.use_readiness}
    factor_use = use_by_key["factor_research"]
    assert factor_use.status == "lagging"
    assert factor_use.target_date == target
    assert factor_use.latest_available_date == lag_date
    assert factor_use.lagging_datasets == ("fin_statement_vintages",)
    assert use_by_key["market_watch"].status == "ready"

    waves_by_name = {w.wave: w for w in health.waves}
    assert waves_by_name["wave2"].target_date_executed is True
    assert set(waves_by_name["wave2"].lagging_datasets) == wave2_lagging
    assert len(waves_by_name["wave2"].lagging_datasets) == 3
    assert waves_by_name["wave4"].target_date_executed is False

    fred = next(s for s in health.upstream_sources if s.provider == "fred")
    assert fred.active is False
    assert fred.status == "unconfigured"
    assert "macro_us_indicator_vintages" in fred.detail


@pytest.mark.unit
def test_g44_repurchase_structured_event_key_and_status(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="g44_repurchase")
    seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 12, 31))
    fx.reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                100001,
                "000001.SZ",
                "000001",
                "测试股份",
                "stock",
                "SZSE",
                list_date=date(2020, 1, 1),
            )
        ]
    )
    fx.writer.write_yearly_frame(
        "corp_repurchase_events",
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "ann_date": [date(2026, 6, 1)],
                "available_date": [date(2026, 6, 1)],
                "cutoff_date": [date(2026, 5, 31)],
                "expiration_date": [date(2026, 12, 31)],
                "stage": ["实施"],
                "repurchased_shares": [100_000.0],
                "amount": [1_000_000.0],
                "event_key": ["100001:repurchase:1"],
                "superseded_date": [date(9999, 12, 31)],
                "is_cancelled": [False],
            }
        ),
    )
    svc = InstrumentRiskProfileQueryService(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
    )
    profile = svc.get_risk_profile(
        instrument_id=100001,
        clock=QueryClock.post_close(date(2026, 6, 10)),
    )
    assert len(profile.repurchase_events) == 1
    ev = profile.repurchase_events[0]
    assert ev.event_key == "100001:repurchase:1"
    assert ev.disclosure_status == "effective"
    assert "实施" in ev.proc
