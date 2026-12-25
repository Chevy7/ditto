"""Unit & PIT tests for cb_bar_daily, rate_exchange_repo_daily, and cb_profile sync."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.fetchers.convertible_bonds import (
    CB_DAILY_TUSHARE_FIELDS,
    fetch_cb_bar_daily_dates,
    fetch_rate_exchange_repo_daily_dates,
    project_causal_cb_call_events,
    sync_cb_basic_and_profiles,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error
from ditto_data.sources.tushare.transport.gateway_response import (
    validate_tushare_response,
)
from ditto_kernel.reference import InstrumentMasterRow


def _seed_calendar_and_stock(
    ref_store: ReferenceStore,
) -> list[date]:
    days: list[date] = []
    cur = date(2025, 3, 3)
    while len(days) < 25:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    open_set = set(days)
    cal_rows: list[tuple[date, bool]] = []
    d = days[0]
    while d <= days[-1]:
        cal_rows.append((d, d in open_set))
        d += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_rows)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
            )
        ]
    )
    return days


class _FakeTushareClient:
    def __init__(
        self,
        responses: dict[str, pl.DataFrame | Exception],
    ) -> None:
        self._responses = responses
        self.calls: list[tuple[str, str | None, dict[str, Any]]] = []

    def query(
        self,
        api_name: str,
        fields: str | None = None,
        **params: Any,
    ) -> pl.DataFrame:
        self.calls.append((api_name, fields, dict(params)))
        resp = self._responses.get(api_name)
        if isinstance(resp, Exception):
            raise resp
        if resp is None:
            return pl.DataFrame()
        if api_name == "cb_daily" and "trade_date" in params:
            td = params["trade_date"]
            iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}" if len(td) == 8 else td
            return resp.filter(pl.col("trade_date").is_in([td, iso]))
        if api_name == "repo_daily" and "ts_code" in params:
            return resp.filter(pl.col("ts_code") == params["ts_code"])
        return resp


@pytest.mark.unit
@pytest.mark.pit
def test_cb_basic_profile_sync_cb_bar_daily_and_causal_call_pit(
    tmp_path: Path,
) -> None:
    """Sync cb_basic/cb_profile, fetch hidden valuation fields & gate cb_call PIT."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days = _seed_calendar_and_stock(ref_store)

    cb_basic_df = pl.DataFrame(
        {
            "ts_code": ["110099.SH"],
            "bond_short_name": ["茅台转债"],
            "stk_code": ["600519.SH"],
            "par": [100.0],
            "issue_size": [2_000_000_000.0],
            "maturity_date": ["20300301"],
            "list_date": ["20240301"],
            "delist_date": [None],
            "conv_start_date": [days[2].strftime("%Y%m%d")],
            "conv_end_date": ["20300301"],
            "first_conv_price": [10.0],
            "force_redeem_price": [13.0],
            "put_convert_price": [7.0],
        }
    )
    cb_daily_rows = [
        {
            "ts_code": "110099.SH",
            "trade_date": td.strftime("%Y%m%d"),
            "pre_close": 110.0,
            "open": 110.5,
            "high": 112.0,
            "low": 109.5,
            "close": 111.0,
            "vol": 5000.0,
            "amount": 555.0,
            "bond_value": 92.5,
            "bond_over_rate": 20.0,  # 20% -> 0.20
            "cb_value": 105.0,
            "cb_over_rate": 5.71,  # 5.71% -> 0.0571
        }
        for td in days[:10]
    ]
    # Announcement on day[5] (waive until day[12]) -> available_date = day[6]!
    # Days[0..5] MUST NOT see the waiver (zero retroactive look-ahead)!
    cb_call_df = pl.DataFrame(
        {
            "ts_code": ["110099.SH"],
            "call_type": ["不强赎"],
            "is_call": ["不强赎"],
            "ann_date": [days[5].strftime("%Y%m%d")],
            "call_date": [days[12].strftime("%Y%m%d")],
            "rem_end_date": [days[12].strftime("%Y%m%d")],
        }
    )
    cb_price_chg_df = pl.DataFrame(
        {
            "ts_code": ["110099.SH"],
            "change_date": [days[4].strftime("%Y%m%d")],
            "convertprice_aft": [9.5],
        }
    )
    client = _FakeTushareClient(
        {
            "cb_basic": cb_basic_df,
            "cb_daily": pl.DataFrame(cb_daily_rows),
            "cb_call": cb_call_df,
            "cb_price_chg": cb_price_chg_df,
        }
    )

    cb_cnt, prof_cnt = sync_cb_basic_and_profiles(
        client=cast(TushareClient, client),
        reference_store=ref_store,
    )
    assert cb_cnt == 1
    assert prof_cnt == 1
    assert ref_store.user_version() == 3

    cb_inst = ref_store.list_instruments(asset_class="cb")[0]
    assert cb_inst.vendor_code == "110099.SH"
    prof = ref_store.get_cb_profile(cb_inst.instrument_id)
    assert prof is not None
    assert prof.underlying_instrument_id == 1001
    assert prof.convert_start_date == days[2]
    assert prof.redeem_trigger_ratio == pytest.approx(1.30)

    repo_codes = {r.vendor_code for r in ref_store.list_instruments(asset_class="repo")}
    assert {"204001.SH", "131810.SZ"} <= repo_codes

    frame = fetch_cb_bar_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=days[:10],
        price_chg_df=cb_price_chg_df,
    )
    # Verify explicit hidden valuation fields were requested from Tushare cb_daily
    cb_daily_calls = [c for c in client.calls if c[0] == "cb_daily"]
    assert cb_daily_calls
    assert cb_daily_calls[0][1] == CB_DAILY_TUSHARE_FIELDS
    assert not any(c[0] == "cb_price_chg" for c in client.calls)

    assert frame.height == 10
    day3 = frame.filter(pl.col("trade_date") == days[3]).row(0, named=True)
    assert day3["current_convert_price"] == pytest.approx(10.0)
    assert day3["conversion_premium_rate"] == pytest.approx(0.0571)
    assert day3["pure_bond_premium_rate"] == pytest.approx(0.20)
    assert day3["active_call_waiver_until"] is None
    assert day3["call_status"] == "none"

    # On ann_date == days[5] itself, waiver is NOT yet visible (available_date=days[6])!
    day5 = frame.filter(pl.col("trade_date") == days[5]).row(0, named=True)
    assert day5["current_convert_price"] == pytest.approx(9.5)
    assert day5["active_call_waiver_until"] is None
    assert day5["call_status"] == "none"

    # On days[6] == available_date, waiver becomes visible!
    day6 = frame.filter(pl.col("trade_date") == days[6]).row(0, named=True)
    assert day6["active_call_waiver_until"] == days[12]
    assert day6["call_status"] == "waived"

    # Passes LakePartitionWriter + DQ gate cleanly
    writer = LakePartitionWriter(
        lake_root=lake_root, catalog_store=cat_store, reference_store=ref_store
    )
    dq = LakeDQGateService(catalog_store=cat_store).evaluate(
        "cb_bar_daily", frame, target_date=days[9]
    )
    assert dq.status == "ready"
    writer.write_partition("cb_bar_daily", dq.frame, partition_key="2025")

    # Permission-denied degradation on cb_basic returns (0, 0) without throwing
    perm_client = _FakeTushareClient({"cb_basic": RuntimeError("没有接口访问权限")})
    assert sync_cb_basic_and_profiles(
        client=cast(TushareClient, perm_client),
        reference_store=ref_store,
    ) == (0, 0)


@pytest.mark.unit
def test_rate_exchange_repo_daily_fetcher_and_doctor_39_tables(
    tmp_path: Path,
) -> None:
    """Fetch GC001/R-001 0..1 rates & verify DataLakeDoctor passes 39/39."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days = _seed_calendar_and_stock(ref_store)

    repo_df = pl.DataFrame(
        {
            "ts_code": ["204001.SH", "204001.SH", "131810.SZ"],
            "trade_date": [
                days[0].strftime("%Y%m%d"),
                days[1].strftime("%Y%m%d"),
                days[0].strftime("%Y%m%d"),
            ],
            "repo_maturity": ["001", "001", "001"],
            "pre_close": [2.10, 2.25, 2.05],
            "open": [2.20, 2.30, 2.10],
            "high": [2.50, 2.60, 2.40],
            "low": [2.00, 2.15, 1.95],
            "close": [2.25, 2.40, 2.15],
            "weight": [2.18, 2.35, 2.12],
            "weight_r": [2.18, 2.35, 2.12],
            "amount": [150_000.0, 180_000.0, 90_000.0],
            "num": [4500.0, 5200.0, 3100.0],
        }
    )
    client = _FakeTushareClient({"repo_daily": repo_df})
    frame = fetch_rate_exchange_repo_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=days[:2],
    )
    assert frame.height == 3
    rates = sorted(frame.get_column("weighted_avg_rate").to_list())
    assert rates == pytest.approx([0.0212, 0.0218, 0.0235])

    writer = LakePartitionWriter(
        lake_root=lake_root, catalog_store=cat_store, reference_store=ref_store
    )
    for ds_key, spec in LAKE_DATASET_SPECS.items():
        part_key = "2025" if spec.partitioned_by_year else "all"
        writer.write_partition(ds_key, empty_lake_frame(ds_key), partition_key=part_key)

    dq = LakeDQGateService(catalog_store=cat_store).evaluate(
        "rate_exchange_repo_daily", frame, target_date=days[1]
    )
    assert dq.status == "ready"
    writer.write_partition("rate_exchange_repo_daily", dq.frame, partition_key="2025")

    doctor = DataLakeDoctor(
        lake_reader=LakePartitionReader(lake_root=lake_root),
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    report = doctor.run()
    assert report.ok is True, f"Doctor failed: {report.checks}"
    assert report.parquet_files_checked == 39
    assert report.dataset_watermarks_count == 39


@pytest.mark.unit
@pytest.mark.pit
def test_project_causal_cb_call_events_status_transitions() -> None:
    """Cover announced, executed, and expired waiver transitions causally."""
    from unittest.mock import MagicMock

    ref = MagicMock()
    ref.first_trading_day_strictly_after.side_effect = lambda d: d + timedelta(days=1)
    call_df = pl.DataFrame(
        {
            "ts_code": ["110001.SH", "110001.SH", "110001.SH"],
            "ann_date": ["20250401", "20250410", "20250415"],
            "is_call": ["不强赎", "公告实施强赎", "已强赎"],
            "rem_end_date": ["20250405", None, None],
        }
    )
    proj = project_causal_cb_call_events(
        call_df,
        reference_store=ref,
        code_to_iid={"110001.SH": 5001},
        target_pairs=[
            (5001, date(2025, 4, 1)),  # before avail (04-02) -> none
            (5001, date(2025, 4, 3)),  # inside waiver -> waived
            (5001, date(2025, 4, 6)),  # waiver expired -> none
            (5001, date(2025, 4, 11)),  # announced visible -> announced
            (5001, date(2025, 4, 16)),  # executed visible -> executed
        ],
    )
    assert proj[(5001, date(2025, 4, 1))] == (None, "none")
    assert proj[(5001, date(2025, 4, 3))] == (date(2025, 4, 5), "waived")
    assert proj[(5001, date(2025, 4, 6))] == (date(2025, 4, 5), "none")
    assert proj[(5001, date(2025, 4, 11))] == (None, "announced")
    assert proj[(5001, date(2025, 4, 16))] == (None, "executed")


@pytest.mark.unit
def test_cb_and_repo_fetcher_empty_degraded_and_fallback_branches(
    tmp_path: Path,
) -> None:
    """Cover empty inputs, .SZ/.BJ exchanges, perm-denied cb_call & repo fallbacks."""
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2001,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=2002,
                vendor_code="830001.BJ",
                ticker="830001",
                name="北交测试",
                asset_class="stock",
                exchange="BSE",
                board="bse",
            ),
        ]
    )
    empty_client = _FakeTushareClient({})
    assert sync_cb_basic_and_profiles(
        client=cast(TushareClient, empty_client), reference_store=ref_store
    ) == (0, 0)
    assert fetch_cb_bar_daily_dates(
        client=cast(TushareClient, empty_client),
        reference_store=ref_store,
        trade_dates=[],
    ).is_empty()
    assert fetch_rate_exchange_repo_daily_dates(
        client=cast(TushareClient, empty_client),
        reference_store=ref_store,
        trade_dates=[],
    ).is_empty()
    assert fetch_rate_exchange_repo_daily_dates(
        client=cast(TushareClient, empty_client),
        reference_store=ref_store,
        trade_dates=[date(2025, 4, 1)],
    ).is_empty()

    # Sync SZ and BJ CBs with ISO dates and permission-denied cb_call/cb_price_chg
    client = _FakeTushareClient(
        {
            "cb_basic": pl.DataFrame(
                {
                    "ts_code": ["127001.SZ", "810001.BJ", ""],
                    "bond_short_name": ["深转债", "北转债", "空"],
                    "stk_code": ["000001.SZ", "830001.BJ", ""],
                    "par": [100.0, 100.0, 100.0],
                    "issue_size": [1e9, 5e8, None],
                    "maturity_date": ["2030-06-01", "bad-date", None],
                    "list_date": ["2024-01-02", None, None],
                    "delist_date": [None, None, None],
                    "conv_start_date": ["2024-07-02", None, None],
                    "conv_end_date": ["2030-06-01", None, None],
                    "first_conv_price": ["bad", "10.0", None],
                    "force_redeem_price": [None, 13.0, None],
                    "put_convert_price": [None, 7.0, None],
                }
            ),
            "cb_daily": pl.DataFrame(
                {
                    "ts_code": ["127001.SZ", "127001.SZ", "999999.SH"],
                    "trade_date": ["2025-04-01", "2025-04-01", "2025-04-01"],
                    "open": [105.0, 105.0, 100.0],
                    "high": [106.0, 106.0, 100.0],
                    "low": [104.0, 104.0, 100.0],
                    "close": [105.5, 105.5, 100.0],
                    "pre_close": [105.0, 105.0, 100.0],
                    "vol": [100.0, 100.0, 100.0],
                    "amount": [10.0, 10.0, 10.0],
                    "bond_value": [95.0, 95.0, 95.0],
                    "bond_over_rate": [11.0, 11.0, 11.0],
                    "cb_value": [100.0, 100.0, 100.0],
                    "cb_over_rate": [5.5, 5.5, 5.5],
                }
            ),
            "cb_call": RuntimeError("没有接口访问权限"),
            "cb_price_chg": RuntimeError("没有接口访问权限"),
            "repo_daily": pl.DataFrame(
                {
                    "ts_code": ["204001.SH", "131810.SZ"],
                    "trade_date": ["2025-04-01", "2025-04-01"],
                    "open": [2.0, 1.9],
                    "high": [2.2, 2.0],
                    "low": [1.8, 1.8],
                    "close": [2.1, 1.95],
                    "pre_close": [2.0, 1.9],
                    "weight": [None, None],
                    "weight_r": [2.05, None],
                    "amount": [1000.0, 500.0],
                    "num": [100.0, 50.0],
                }
            ),
        }
    )
    cb_cnt, prof_cnt = sync_cb_basic_and_profiles(
        client=cast(TushareClient, client), reference_store=ref_store
    )
    assert cb_cnt == 2
    assert prof_cnt == 2

    cb_df = fetch_cb_bar_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=[date(2025, 4, 1)],
    )
    assert cb_df.height == 1

    repo_df = fetch_rate_exchange_repo_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=[date(2025, 4, 1)],
    )
    assert repo_df.height == 2
    # 204001.SH falls back to weight_r (0.0205), 131810.SZ falls back to close (0.0195)
    assert sorted(repo_df["weighted_avg_rate"].to_list()) == pytest.approx(
        [0.0195, 0.0205]
    )


@pytest.mark.unit
@pytest.mark.pit
def test_cb_call_reminder_rows_deterministic_tiebreak_datetime_and_fail_closed_calendar(
    tmp_path: Path,
) -> None:
    """Reminder notices must not wipe waivers; missing calendar fails closed."""
    from datetime import datetime

    ref_store = ReferenceStore(tmp_path)
    open_days = _seed_calendar_and_stock(ref_store)
    # 1. Reminder row with call_type="强赎" & is_call="公告提示强赎" must NOT
    #    classify as "announced" or wipe an active waiver.
    ann_waive = open_days[1]
    avail_waive = open_days[2]
    ann_remind = open_days[3]
    waiver_end = open_days[10]
    rows_a = [
        {
            "ts_code": "110099.SH",
            "ann_date": ann_waive.strftime("%Y%m%d"),
            "call_type": "强赎",
            "is_call": "公告不强赎",
            "rem_end_date": waiver_end.strftime("%Y%m%d"),
        },
        {
            "ts_code": "110099.SH",
            "ann_date": ann_remind.strftime("%Y%m%d"),
            "call_type": "强赎",
            "is_call": "公告提示强赎",
            "rem_end_date": None,
        },
        {
            "ts_code": "110099.SH",
            "ann_date": ann_remind.strftime("%Y%m%d"),
            "call_type": "强赎",
            "is_call": "已满足强赎条件",
            "rem_end_date": None,
        },
        {
            "ts_code": "110099.SH",
            "ann_date": ann_remind.strftime("%Y%m%d"),
            "call_type": "强赎",
            "is_call": "",
            "rem_end_date": None,
        },
    ]
    proj_fwd = project_causal_cb_call_events(
        pl.DataFrame(rows_a),
        reference_store=ref_store,
        code_to_iid={"110099.SH": 9001},
        target_pairs=[(9001, d) for d in open_days[:8]],
    )
    proj_rev = project_causal_cb_call_events(
        pl.DataFrame(list(reversed(rows_a))),
        reference_store=ref_store,
        code_to_iid={"110099.SH": 9001},
        target_pairs=[(9001, d) for d in open_days[:8]],
    )
    assert proj_fwd == proj_rev
    # After ann_remind, waiver remains intact (never wiped by reminder notices)
    assert proj_fwd[(9001, avail_waive)] == (waiver_end, "waived")
    assert proj_fwd[(9001, open_days[5])][0] == waiver_end
    assert proj_fwd[(9001, open_days[5])][1] != "announced"

    # datetime ann_date column normalizes cleanly to date without TypeError
    dt_proj = project_causal_cb_call_events(
        pl.DataFrame(
            {
                "ts_code": ["110099.SH"],
                "ann_date": [
                    datetime(ann_waive.year, ann_waive.month, ann_waive.day, 18, 0)
                ],
                "is_call": ["公告不强赎"],
                "rem_end_date": [waiver_end.strftime("%Y%m%d")],
            }
        ),
        reference_store=ref_store,
        code_to_iid={"110099.SH": 9001},
        target_pairs=[(9001, avail_waive)],
    )
    assert dt_proj[(9001, avail_waive)] == (waiver_end, "waived")

    # 2. Missing calendar coverage beyond last open day must fail closed (LookupError)
    beyond_cal = open_days[-1]
    with pytest.raises(LookupError):
        project_causal_cb_call_events(
            pl.DataFrame(
                {
                    "ts_code": ["110099.SH"],
                    "ann_date": [beyond_cal.strftime("%Y%m%d")],
                    "is_call": ["公告不强赎"],
                    "rem_end_date": ["20251231"],
                }
            ),
            reference_store=ref_store,
            code_to_iid={"110099.SH": 9001},
            target_pairs=[(9001, beyond_cal)],
        )


@pytest.mark.unit
def test_bootstrap_sync_aliases_populates_cb_profiles_and_repo_instruments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cold-start bootstrap Phase 2 must populate cb_profile & repo instruments."""
    from contextlib import contextmanager

    from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
    from ditto_data.config.data_source import DataSourceSettings
    from ditto_data.lake.reader import LakePartitionReader
    from ditto_data.services import lake_runtime
    from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider

    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            )
        ]
    )

    stub_client = _FakeTushareClient(
        {
            "bse_mapping": pl.DataFrame(),
            "cb_basic": pl.DataFrame(
                {
                    "ts_code": ["110099.SH"],
                    "bond_short_name": ["茅台转债"],
                    "stk_code": ["600519.SH"],
                    "par": [100.0],
                    "issue_size": [1_000_000.0],
                    "maturity_date": ["20300101"],
                    "list_date": ["20240115"],
                    "delist_date": [None],
                    "conv_start_date": ["20240715"],
                    "conv_end_date": ["20300101"],
                    "first_conv_price": [10.0],
                    "force_redeem_price": [13.0],
                    "put_convert_price": [7.0],
                }
            ),
        }
    )

    @contextmanager
    def _fake_borrow(_settings: DataSourceSettings):
        yield stub_client

    monkeypatch.setattr(lake_runtime, "_borrow_tushare_client", _fake_borrow)
    fetchers = lake_runtime.build_lake_bootstrap_fetchers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=CnBondYieldProvider(),
        source_settings=DataSourceSettings(tushare_token="test-token"),
        year_range=(2025, 2025),
        lake_reader=LakePartitionReader(tmp_path / "lake"),
    )
    assert fetchers.alias_syncer is not None
    written = fetchers.alias_syncer()
    assert written >= 1
    cb_rows = ref_store.list_instruments(asset_class="cb")
    assert any(r.vendor_code == "110099.SH" for r in cb_rows)
    cb_row = next(r for r in cb_rows if r.vendor_code == "110099.SH")
    prof = ref_store.get_cb_profile(cb_row.instrument_id)
    assert prof is not None
    assert prof.underlying_instrument_id == 101
    repo_codes = {r.vendor_code for r in ref_store.list_instruments(asset_class="repo")}
    assert {"204001.SH", "131810.SZ"}.issubset(repo_codes)


def test_cb_and_repo_fetchers_use_explicit_schema_past_infer_length(
    tmp_path: Path,
) -> None:
    """Leading >100 nulls in nullable columns must not fail Polars schema inference."""
    ref_store = ReferenceStore(tmp_path)
    dates = [date(2018, 1, 2) + timedelta(days=i) for i in range(130)]
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in dates])
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
            )
        ]
    )
    date_strs = [d.strftime("%Y%m%d") for d in dates]

    # First 110 rows have None in nullable float/date columns; rows 110+ carry values.
    cb_basic = pl.DataFrame(
        {
            "ts_code": ["110053.SH"],
            "bond_short_name": ["苏银转债"],
            "stk_code": ["600519.SH"],
            "par": [100.0],
            "issue_size": [1_000_000.0],
            "maturity_date": ["20300101"],
            "list_date": ["20180102"],
            "delist_date": [None],
            "conv_start_date": ["20180702"],
            "conv_end_date": ["20300101"],
            "first_conv_price": [10.0],
            "force_redeem_price": [13.0],
            "put_convert_price": [7.0],
        }
    )
    repo_raw = pl.DataFrame(
        {
            "ts_code": ["204001.SH"] * len(dates),
            "trade_date": date_strs,
            "open": [2.0] * len(dates),
            "high": [2.2] * len(dates),
            "low": [1.8] * len(dates),
            "close": [2.1] * len(dates),
            "pre_close": [2.0] * len(dates),
            "weight": [2.05] * len(dates),
            "weight_r": [None] * len(dates),
            "amount": [None] * 110 + [68.3738] * 20,
            "num": [None] * 110 + [120.0] * 20,
        }
    )
    cb_raw = pl.DataFrame(
        {
            "ts_code": ["110053.SH"] * len(dates),
            "trade_date": date_strs,
            "open": [105.0] * len(dates),
            "high": [106.0] * len(dates),
            "low": [104.0] * len(dates),
            "close": [105.5] * len(dates),
            "pre_close": [105.0] * len(dates),
            "vol": [None] * 110 + [50.0] * 20,
            "amount": [None] * 110 + [52.5] * 20,
            "bond_value": [None] * 110 + [95.0] * 20,
            "bond_over_rate": [None] * 110 + [11.0] * 20,
            "cb_value": [None] * 110 + [100.0] * 20,
            "cb_over_rate": [None] * 110 + [5.5] * 20,
        }
    )
    call_raw = pl.DataFrame(
        {
            "ts_code": ["110053.SH"],
            "ann_date": [date_strs[109]],
            "call_type": ["不强赎"],
            "is_call": ["不强赎"],
            "call_date": [dates[-1].strftime("%Y%m%d")],
        }
    )

    client = _FakeTushareClient(
        {
            "cb_basic": cb_basic,
            "repo_daily": repo_raw,
            "cb_daily": cb_raw,
            "cb_call": call_raw,
            "cb_price_chg": pl.DataFrame(),
        }
    )
    sync_cb_basic_and_profiles(
        client=cast(TushareClient, client),
        reference_store=ref_store,
    )
    repo_df = fetch_rate_exchange_repo_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=dates,
    )
    assert repo_df.height == 130
    assert repo_df.schema["amount"] == pl.Float64
    assert repo_df["amount"][-1] == pytest.approx(683738.0)

    cb_df = fetch_cb_bar_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=dates,
    )
    assert cb_df.height == 130
    assert cb_df.schema["active_call_waiver_until"] == pl.Date
    assert cb_df["active_call_waiver_until"][-1] == dates[-1]


def test_cb_bar_daily_skips_price_chg_http_and_degrades_proxy_403_cb_call(
    tmp_path: Path,
) -> None:
    """Skip cb_price_chg HTTP, keep convert_price None, degrade 403 cb_call."""
    with pytest.raises(Exception) as exc_info:
        validate_tushare_response({"code": 403, "msg": "请联系管理员添加此权限"})
    proxy_403_exc = exc_info.value
    assert is_permission_denied_error(proxy_403_exc) is True

    ref_store = ReferenceStore(tmp_path / "reference.sqlite")
    days = _seed_calendar_and_stock(ref_store)
    td = days[2]
    client = _FakeTushareClient(
        {
            "cb_basic": pl.DataFrame(
                {
                    "ts_code": ["110059.SH"],
                    "bond_short_name": ["浦发转债"],
                    "stk_code": ["600519.SH"],
                    "list_date": ["20191115"],
                    "delist_date": [None],
                    "first_conv_price": [15.05],
                    "issue_size": [500.0],
                    "maturity_date": ["20251028"],
                    "conv_start_date": ["20200504"],
                    "conv_end_date": ["20251027"],
                    "call_clause": [None],
                    "put_clause": [None],
                    "reset_clause": [None],
                }
            ),
            "cb_daily": pl.DataFrame(
                {
                    "ts_code": ["110059.SH"],
                    "trade_date": [td.strftime("%Y%m%d")],
                    "pre_close": [110.0],
                    "open": [110.5],
                    "high": [111.0],
                    "low": [110.0],
                    "close": [110.8],
                    "vol": [1000.0],
                    "amount": [110.8],
                    "bond_value": [105.0],
                    "bond_over_rate": [5.5],
                    "cb_value": [95.0],
                    "cb_over_rate": [16.6],
                }
            ),
            "cb_call": proxy_403_exc,
            "cb_price_chg": RuntimeError("cb_price_chg must not be queried"),
        }
    )
    sync_cb_basic_and_profiles(
        client=cast(TushareClient, client),
        reference_store=ref_store,
    )
    cb_df = fetch_cb_bar_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=(td,),
    )
    assert not any(c[0] == "cb_price_chg" for c in client.calls)
    assert cb_df.height == 1
    assert cb_df["current_convert_price"][0] is None
    assert cb_df["call_status"][0] == "none"
