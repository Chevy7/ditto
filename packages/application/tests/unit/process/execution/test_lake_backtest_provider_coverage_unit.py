"""Behavioral unit tests covering remaining branches of _lake_backtest_provider."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import polars as pl
import pytest
from ditto_application.processes.backtest_lake import (
    LakeBacktestDataProvider,
    assert_lake_version_usable,
    build_lake_etf_instrument_rules,
    build_lake_instrument_rules,
    build_lake_market_transform,
    financial_knowledge_clock,
    load_lake_announced_halts,
    load_lake_cash_dividends,
    load_lake_etf_reference,
    load_lake_etf_share_conversions,
    load_lake_stock_status,
    ordinary_rule_description,
    resolve_lake_benchmark,
    resolve_lake_roster,
)
from ditto_application.processes.backtest_lake import lake_market_adapter as adapter_mod
from ditto_application.processes.backtest_lake import lake_rules_and_actions as mod
from ditto_backtest.errors import BacktestError
from ditto_backtest.market_port import BarQuery, InstrumentQuery
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_kernel.trading import (
    DEFAULT_MIN_COMMISSION,
    FeeSchedule,
    InstrumentDefinition,
    TradingRuleSet,
)
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    fail_lake_dataset,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
    write_index_bars,
)


def _master_row(
    instrument_id: int,
    *,
    ts_code: str,
    ticker: str,
    asset_class: Literal["stock", "etf", "index", "futures"] = "stock",
    exchange: str = "SSE",
    board: str | None = "main",
    name: str = "Sample",
    list_date: date | None = date(2015, 1, 5),
    delist_date: date | None = None,
    etf_category: str | None = None,
    settlement_cycle: int | None = None,
    limit_pct: float | None = None,
) -> InstrumentMasterRow:
    return InstrumentMasterRow(
        instrument_id=instrument_id,
        vendor_code=ts_code,
        ticker=ticker,
        name=name,
        asset_class=asset_class,
        exchange=exchange,
        board=board,
        list_date=list_date,
        delist_date=delist_date,
        is_active=delist_date is None,
        etf_category=etf_category,
        settlement_cycle=settlement_cycle,
        price_limit_rate=limit_pct,
    )


def test_scalar_and_date_column_coercion_helpers() -> None:
    assert mod._coerce_optional_date(None) is None
    assert mod._coerce_optional_date(datetime(2026, 5, 2, 15, 0)) == date(2026, 5, 2)
    assert mod._coerce_optional_date(date(2026, 5, 3)) == date(2026, 5, 3)
    assert mod._coerce_optional_date("   ") is None
    assert mod._coerce_optional_date("2026-05-04T09:30:00") == date(2026, 5, 4)
    assert mod._coerce_optional_date("not-a-date") is None

    assert mod._coerce_optional_float(True) == 0.0
    assert mod._coerce_optional_float(False) == 0.0
    assert mod._coerce_optional_float(float("nan")) == 0.0
    assert mod._coerce_optional_float(float("inf")) == 0.0
    assert mod._coerce_optional_float("1.5") == 0.0
    assert mod._coerce_optional_float(2.5) == pytest.approx(2.5)

    frame_missing = pl.DataFrame({"other": [1]})
    assert mod._ensure_date_column(frame_missing, "trade_date").columns == ["other"]

    frame_date = pl.DataFrame({"trade_date": [date(2026, 5, 1)]})
    assert mod._ensure_date_column(frame_date, "trade_date").schema["trade_date"] == (
        pl.Date
    )

    frame_str = pl.DataFrame({"trade_date": ["2026-05-01T15:00:00"]})
    coerced_str = mod._ensure_date_column(frame_str, "trade_date")
    assert coerced_str.schema["trade_date"] == pl.Date
    assert coerced_str["trade_date"][0] == date(2026, 5, 1)

    frame_dt = pl.DataFrame({"trade_date": [datetime(2026, 5, 2, 14, 0)]})
    coerced_dt = mod._ensure_date_column(frame_dt, "trade_date")
    assert coerced_dt.schema["trade_date"] == pl.Date
    assert coerced_dt["trade_date"][0] == date(2026, 5, 2)


def test_parse_declared_int_variants() -> None:
    assert mod._parse_declared_int({}, "factor_drift_quanta") == 0
    assert (
        mod._parse_declared_int({"factor_drift_quanta": ""}, "factor_drift_quanta") == 0
    )
    assert (
        mod._parse_declared_int({"factor_drift_quanta": 3}, "factor_drift_quanta") == 3
    )
    assert (
        mod._parse_declared_int({"factor_drift_quanta": 4.0}, "factor_drift_quanta")
        == 4
    )

    with pytest.raises(BacktestError, match="invalid factor_drift_quanta"):
        mod._parse_declared_int({"factor_drift_quanta": True}, "factor_drift_quanta")
    with pytest.raises(BacktestError, match="invalid factor_drift_quanta"):
        mod._parse_declared_int({"factor_drift_quanta": 1.5}, "factor_drift_quanta")
    with pytest.raises(BacktestError, match="invalid factor_drift_quanta"):
        mod._parse_declared_int({"factor_drift_quanta": "bad"}, "factor_drift_quanta")


def test_config_share_conversions_resolution_and_validation_edges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_lake_fixture(tmp_path, name="conv_cfg")
    id_map = {"159941.SZ": InstrumentId(2008941)}

    # DITTO_CONFIG_ROOT fallback (missing under default/, present at root)
    cfg_root = tmp_path / "cfg_root"
    cfg_root.mkdir()
    conv_file = cfg_root / "etf_share_conversions.json"
    conv_file.write_text(
        json.dumps(
            {
                "conversions": [
                    {
                        "instrument_id": 2008941,
                        "ann_date": "2022-06-29",
                        "ex_date": "2022-07-05",
                        "split_ratio": 2.0,
                    },
                    "ignored-non-dict",
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(cfg_root))
    assert mod._resolve_config_conversions_path() == conv_file

    loaded, meta = load_lake_etf_share_conversions(
        fx.lake_market,
        clock=QueryClock.post_close(date(2022, 7, 10)),
        start=date(2022, 7, 1),
        end=date(2022, 7, 10),
        id_map=id_map,
    )
    assert meta is not None
    assert len(loaded) == 1
    assert loaded[0].source_ticker == "159941.SZ"
    assert loaded[0].ratio == pytest.approx(2.0)

    # Non-dict JSON payload yields empty conversions cleanly.
    conv_file.write_text(json.dumps(["not-a-dict"]), encoding="utf-8")
    empty_loaded, empty_meta = load_lake_etf_share_conversions(
        fx.lake_market,
        clock=QueryClock.post_close(date(2022, 7, 10)),
        start=date(2022, 7, 1),
        end=date(2022, 7, 10),
        id_map=id_map,
    )
    assert empty_loaded == ()
    assert empty_meta is not None
    assert empty_meta.rows == 0

    # Invalid ShareConversion ratio (ratio=1.0) raises BacktestError.
    conv_file.write_text(
        json.dumps(
            {
                "conversions": [
                    {
                        "instrument_id": 2008941,
                        "announcement_date": "2022-06-29",
                        "effective_date": "2022-07-05",
                        "ratio": 1.0,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(BacktestError, match="share conversion"):
        load_lake_etf_share_conversions(
            fx.lake_market,
            clock=QueryClock.post_close(date(2022, 7, 10)),
            start=date(2022, 7, 1),
            end=date(2022, 7, 10),
            id_map=id_map,
        )

    # Conflicting duplicate conversions on same identity raise BacktestError.
    conv_file.write_text(
        json.dumps(
            {
                "conversions": [
                    {
                        "instrument_id": 2008941,
                        "announcement_date": "2022-06-29",
                        "effective_date": "2022-07-05",
                        "ratio": 2.0,
                    },
                    {
                        "instrument_id": 2008941,
                        "announcement_date": "2022-06-29",
                        "effective_date": "2022-07-05",
                        "ratio": 3.0,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(BacktestError, match="conflicting conversion"):
        load_lake_etf_share_conversions(
            fx.lake_market,
            clock=QueryClock.post_close(date(2022, 7, 10)),
            start=date(2022, 7, 1),
            end=date(2022, 7, 10),
            id_map=id_map,
        )

    # Missing config file in all candidate paths returns None and empty conversions.
    # Also verify unknown conversion identity rows are skipped cleanly.
    conv_file.write_text(
        json.dumps(
            {
                "conversions": [
                    {
                        "instrument_id": 9999999,
                        "announcement_date": "2022-06-29",
                        "effective_date": "2022-07-05",
                        "ratio": 2.0,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    skipped_loaded, _ = load_lake_etf_share_conversions(
        fx.lake_market,
        clock=QueryClock.post_close(date(2022, 7, 10)),
        start=date(2022, 7, 1),
        end=date(2022, 7, 10),
        id_map=id_map,
    )
    assert skipped_loaded == ()

    isolated_dir = tmp_path / "isolated_no_config"
    isolated_dir.mkdir()
    fake_module_file = isolated_dir / "pkg" / "mod.py"
    fake_module_file.parent.mkdir(parents=True)
    fake_module_file.write_text("", encoding="utf-8")
    monkeypatch.delenv("DITTO_CONFIG_ROOT", raising=False)
    monkeypatch.setattr(mod, "__file__", str(fake_module_file))
    monkeypatch.chdir(isolated_dir)
    assert mod._resolve_config_conversions_path() is None
    assert load_lake_etf_share_conversions(
        fx.lake_market,
        clock=QueryClock.post_close(date(2022, 7, 10)),
        start=date(2022, 7, 1),
        end=date(2022, 7, 10),
        id_map=id_map,
    ) == ((), None)


def test_load_lake_etf_reference_variants(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="etf_ref_fx")
    id_map = {"510300.SH": InstrumentId(2000001)}
    meta_dir = fx.root / "fixture_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    ref_path = meta_dir / "etf_reference.parquet"

    assert (
        load_lake_etf_reference(fx.lake_market, id_map=id_map, instrument_ids=[2000001])
        is None
    )

    # No instrument_id and no ticker column -> None.
    pl.DataFrame({"field": ["lot_size"], "value": ["100"]}).write_parquet(ref_path)
    assert (
        load_lake_etf_reference(fx.lake_market, id_map=id_map, instrument_ids=[2000001])
        is None
    )

    # Resolve via source_ticker column.
    pl.DataFrame(
        {
            "source_ticker": ["510300.SH", "UNKNOWN.SH"],
            "field": ["lot_size", "lot_size"],
        }
    ).write_parquet(ref_path)
    resolved = load_lake_etf_reference(
        fx.lake_market, id_map=id_map, instrument_ids=[2000001]
    )
    assert resolved is not None
    assert resolved["instrument_id"].to_list() == [2000001]

    # Resolve via ts_code column, and miss when instrument_ids does not overlap.
    pl.DataFrame({"ts_code": ["510300.SH"], "field": ["lot_size"]}).write_parquet(
        ref_path
    )
    assert (
        load_lake_etf_reference(fx.lake_market, id_map=id_map, instrument_ids=[2999999])
        is None
    )

    # Explicit instrument_id column.
    pl.DataFrame({"instrument_id": [2000001], "field": ["lot_size"]}).write_parquet(
        ref_path
    )
    direct = load_lake_etf_reference(
        fx.lake_market, id_map=id_map, instrument_ids=[2000001]
    )
    assert direct is not None
    assert direct.height == 1


def test_load_lake_stock_status_and_announced_halts(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="status_halts")
    meta_dir = fx.root / "fixture_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    status_path = meta_dir / "stock_status.parquet"

    assert (
        load_lake_stock_status(
            fx.lake_market,
            clock=QueryClock.post_close(date(2026, 5, 10)),
            start=date(2026, 5, 1),
            end=date(2026, 5, 10),
            instrument_ids=[100001],
        )
        is None
    )

    # Empty or missing instrument_id returns frame unchanged.
    pl.DataFrame({"trade_date": ["2026-05-05"]}).write_parquet(status_path)
    raw_no_id = load_lake_stock_status(
        fx.lake_market,
        clock=QueryClock.post_close(date(2026, 5, 10)),
        start=date(2026, 5, 1),
        end=date(2026, 5, 10),
        instrument_ids=[100001],
    )
    assert raw_no_id is not None
    assert "instrument_id" not in raw_no_id.columns

    # Missing is_suspended / is_st columns get False defaults.
    pl.DataFrame(
        {"instrument_id": [100001], "trade_date": ["2026-05-05"]}
    ).write_parquet(status_path)
    defaulted = load_lake_stock_status(
        fx.lake_market,
        clock=QueryClock.post_close(date(2026, 5, 10)),
        start=date(2026, 5, 1),
        end=date(2026, 5, 10),
        instrument_ids=[100001],
    )
    assert defaulted is not None
    assert defaulted["is_suspended"].to_list() == [False]
    assert defaulted["is_st"].to_list() == [False]

    # Present is_suspended / is_st columns with nulls and PIT cutoff.
    pl.DataFrame(
        {
            "instrument_id": [100001, 100001, 100001],
            "trade_date": ["2026-05-05", "2026-05-06", "2026-05-12"],
            "is_suspended": [True, None, True],
            "is_st": [None, True, False],
        }
    ).write_parquet(status_path)
    loaded_status = load_lake_stock_status(
        fx.lake_market,
        clock=QueryClock.post_close(date(2026, 5, 10)),
        start=date(2026, 5, 1),
        end=date(2026, 5, 15),
        instrument_ids=[100001],
    )
    assert loaded_status is not None
    assert loaded_status["trade_date"].to_list() == [date(2026, 5, 5), date(2026, 5, 6)]
    assert loaded_status["is_suspended"].to_list() == [True, False]
    assert loaded_status["is_st"].to_list() == [False, True]

    # Announced halts: fallback to issuer_suspensions, missing columns, knowledge_date,
    # empty filter.
    assert (
        load_lake_announced_halts(
            fx.lake_market,
            clock=QueryClock.post_close(date(2026, 5, 10)),
            start=date(2026, 5, 1),
            end=date(2026, 5, 15),
            instrument_ids=[100001],
        )
        is None
    )
    susp_path = meta_dir / "issuer_suspensions.parquet"
    pl.DataFrame({"instrument_id": [100001]}).write_parquet(susp_path)
    assert (
        load_lake_announced_halts(
            fx.lake_market,
            clock=QueryClock.post_close(date(2026, 5, 10)),
            start=date(2026, 5, 1),
            end=date(2026, 5, 15),
            instrument_ids=[100001],
        )
        is None
    )

    pl.DataFrame(
        {"instrument_id": [100001], "trade_date": ["2026-05-06"]}
    ).write_parquet(susp_path)
    assert (
        load_lake_announced_halts(
            fx.lake_market,
            clock=QueryClock.post_close(date(2026, 5, 10)),
            start=date(2026, 5, 1),
            end=date(2026, 5, 15),
            instrument_ids=[100001],
        )
        is None
    )

    pl.DataFrame(
        {
            "instrument_id": [100001, 100001],
            "trade_date": ["2026-05-06", "2026-05-08"],
            "knowledge_date": ["2026-05-12", "2026-05-13"],
        }
    ).write_parquet(susp_path)
    assert (
        load_lake_announced_halts(
            fx.lake_market,
            clock=QueryClock.post_close(date(2026, 5, 10)),
            start=date(2026, 5, 1),
            end=date(2026, 5, 15),
            instrument_ids=[100001],
        )
        is None
    )

    halts_path = meta_dir / "announced_halts.parquet"
    pl.DataFrame(
        {
            "instrument_id": [100001, 100001],
            "trade_date": ["2026-05-06", "2026-05-08"],
            "halt_known_on": ["2026-05-05", "2026-05-12"],
        }
    ).write_parquet(halts_path)
    halts = load_lake_announced_halts(
        fx.lake_market,
        clock=QueryClock.post_close(date(2026, 5, 10)),
        start=date(2026, 5, 1),
        end=date(2026, 5, 15),
        instrument_ids=[100001],
    )
    assert halts is not None
    assert halts.to_dicts() == [
        {
            "instrument_id": 100001,
            "trade_date": "2026-05-06",
            "halt_known_on": date(2026, 5, 5),
        }
    ]


def test_assert_version_roster_and_benchmark_resolution(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="version_bench")
    with pytest.raises(BacktestError, match="invalid Lake v2 data_version_id"):
        assert_lake_version_usable(fx.lake_market, "not-a-lake-version")
    with pytest.raises(BacktestError, match="watermark missing"):
        assert_lake_version_usable(fx.lake_market, "lake:eq_bar_daily:gen-1")

    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {"instrument_id": [1], "trade_date": [date(2026, 1, 5)], "close": [10.0]}
        ),
    )
    fail_lake_dataset(fx, "eq_bar_daily")
    with pytest.raises(BacktestError, match="watermark is failed"):
        assert_lake_version_usable(fx.lake_market, "lake:eq_bar_daily:gen-1")

    # Empty roster raises BacktestError.
    with pytest.raises(BacktestError, match="no stock instruments available"):
        resolve_lake_roster(
            fx.lake_market,
            asset_class="stock",
            start=date(2026, 1, 1),
            end=date(2026, 1, 10),
        )

    seed_instruments(
        fx.reference_store,
        [300001],
        asset_class="index",
        ts_codes={300001: "000300.SH"},
    )
    assert resolve_lake_benchmark(fx.lake_market, None, None) == (None, None)
    assert resolve_lake_benchmark(
        fx.lake_market, "000300.SH", InstrumentId(300001)
    ) == (
        InstrumentId(300001),
        "000300.SH",
    )
    assert resolve_lake_benchmark(fx.lake_market, "FALLBACK", InstrumentId(999999)) == (
        InstrumentId(999999),
        "FALLBACK",
    )
    assert resolve_lake_benchmark(fx.lake_market, "000300.SH", None) == (
        InstrumentId(300001),
        "000300.SH",
    )
    # Index fallback search by short ticker "000300".
    assert resolve_lake_benchmark(fx.lake_market, "000300", None) == (
        InstrumentId(300001),
        "000300.SH",
    )
    # Non-matching partial search falls through to (None, code).
    assert resolve_lake_benchmark(fx.lake_market, "0003", None) == (None, "0003")


def test_rules_builders_and_fallback() -> None:
    assert mod._etf_board_segment("reit") == "reit_etf"
    assert mod._etf_board_segment("custom_etf") == "custom_etf"

    sz_etf = _master_row(
        200001,
        ts_code="159901.SZ",
        ticker="159901",
        asset_class="etf",
        exchange="SZSE",
        board=None,
        list_date=date(2015, 1, 5),
        etf_category="reit",
    )
    sse_etf_post = _master_row(
        200002,
        ts_code="510300.SH",
        ticker="510300",
        asset_class="etf",
        exchange="SSE",
        board=None,
        list_date=date(2026, 7, 10),
        etf_category="broad_index",
    )
    sse_etf_span = _master_row(
        200003,
        ts_code="510500.SH",
        ticker="510500",
        asset_class="etf",
        exchange="SSE",
        board=None,
        list_date=date(2015, 1, 5),
        etf_category="broad_index",
    )
    future_etf = _master_row(
        200004,
        ts_code="510999.SH",
        ticker="510999",
        asset_class="etf",
        exchange="SSE",
        board=None,
        list_date=date(2028, 1, 1),
    )

    # Non-SSE ETF has closing auction immediately; SSE post-2026-07-06 has closing
    # auction;
    # SSE spanning 2026-07-06 splits into two epochs; future ETF is skipped.
    etf_provider = build_lake_instrument_rules(
        [sz_etf, sse_etf_post, sse_etf_span, future_etf],
        asset_class="etf",
        start="2026-07-10",
        end="2026-08-01",
        trading_days=["2026-07-10", "2026-08-01"],
    )
    assert etf_provider.get_rules("2026-07-10", [InstrumentId(200004)]) == {}
    _, sz_tr, _ = etf_provider.get_rules("2026-07-10", [InstrumentId(200001)])[
        InstrumentId(200001)
    ]
    assert "market_on_close" in sz_tr.order_types_supported
    _, post_tr, _ = etf_provider.get_rules("2026-07-10", [InstrumentId(200002)])[
        InstrumentId(200002)
    ]
    assert "market_on_close" in post_tr.order_types_supported

    span_provider = build_lake_etf_instrument_rules(
        [sse_etf_span],
        start="2026-06-01",
        end="2026-08-01",
        trading_days=["2026-06-01", "2026-07-06", "2026-08-01"],
    )
    assert "2026-07-06" in span_provider.change_dates(InstrumentId(200003))
    _, before_tr, _ = span_provider.get_rules("2026-06-01", [InstrumentId(200003)])[
        InstrumentId(200003)
    ]
    _, after_tr, _ = span_provider.get_rules("2026-07-06", [InstrumentId(200003)])[
        InstrumentId(200003)
    ]
    assert "market_on_close" not in before_tr.order_types_supported
    assert "market_on_close" in after_tr.order_types_supported

    # Invalid ETF reference triggers ValueError -> BacktestError.
    bad_ref = pl.DataFrame(
        [
            {
                "instrument_id": 200003,
                "source_ticker": "510500.SH",
                "field": "lot_size",
                "value": "not-an-int",
                "unit": "count",
                "effective_from": "2014-01-01",
                "effective_to": "2026-12-31",
                "basis": "bad",
            }
        ]
    )
    with pytest.raises(BacktestError):
        build_lake_etf_instrument_rules(
            [sse_etf_span],
            start="2026-06-01",
            end="2026-06-05",
            trading_days=["2026-06-01", "2026-06-05"],
            etf_reference=bad_ref,
        )

    # Stock fallback rules: beijing (30%), star (20%), ST (5%), main (10%).
    bse_row = _master_row(
        100001, ts_code="430047.BJ", ticker="430047", exchange="BSE", board="beijing"
    )
    star_row = _master_row(
        100002, ts_code="688001.SH", ticker="688001", exchange="SSE", board="star"
    )
    st_row = _master_row(
        100003,
        ts_code="600001.SH",
        ticker="600001",
        exchange="SSE",
        board="main",
        name="*ST Sample",
    )
    future_stock = _master_row(
        100004,
        ts_code="600002.SH",
        ticker="600002",
        exchange="SSE",
        board="main",
        list_date=date(2028, 1, 1),
    )

    _, bse_tr, _ = mod._fallback_stock_rules(
        bse_row, commission_rate=0.0003, effective_from="2026-01-05"
    )
    assert bse_tr.price_limit_pct == pytest.approx(0.30)
    _, star_tr, _ = mod._fallback_stock_rules(
        star_row, commission_rate=0.0003, effective_from="2026-01-05"
    )
    assert star_tr.price_limit_pct == pytest.approx(0.20)
    _, st_tr, _ = mod._fallback_stock_rules(
        st_row, commission_rate=0.0003, effective_from="2026-01-05", is_st=True
    )
    assert st_tr.price_limit_pct == pytest.approx(0.05)
    _, main_tr, _ = mod._fallback_stock_rules(
        st_row, commission_rate=0.0003, effective_from="2026-01-05", is_st=False
    )
    assert main_tr.price_limit_pct == pytest.approx(0.10)

    # stock_rule_history skips future stock (list_date > end) and falls back on
    # ValueError
    # (when trading_days do not cover start..end for stock_rule_history).
    stock_provider = build_lake_instrument_rules(
        [future_stock, st_row],
        asset_class="stock",
        start="2026-05-05",
        end="2026-05-01",
        trading_days=["2026-05-01"],
    )
    assert stock_provider.get_rules("2026-05-01", [InstrumentId(100004)]) == {}
    assert InstrumentId(100003) in stock_provider.get_rules(
        "2026-05-01", [InstrumentId(100003)]
    )


def test_ordinary_rule_descriptions_variants() -> None:
    sse_etf_span = _master_row(
        200003,
        ts_code="510500.SH",
        ticker="510500",
        asset_class="etf",
        exchange="SSE",
        board=None,
        list_date=date(2015, 1, 5),
        etf_category="broad_index",
    )
    span_provider = build_lake_etf_instrument_rules(
        [sse_etf_span],
        start="2026-06-01",
        end="2026-08-01",
        trading_days=["2026-06-01", "2026-07-06", "2026-08-01"],
    )

    # Rule description variants: delisting first session, share reform (None & 5%),
    # pre-registration IPO day, no market orders, max_daily_buy_quantity, missing rule.
    iid = InstrumentId(100010)
    defn_main = InstrumentDefinition(
        instrument_id=iid,
        asset_class="stock",
        exchange="XSHG",
        currency="CNY",
        tick_size=0.01,
        lot_size=100,
        multiplier=1.0,
        board_segment="main",
        lifecycle_state="normal",
        ipo_date="2020-01-02",
        delisting_date=None,
    )
    fee = FeeSchedule(
        instrument_id=iid,
        as_of_date="2020-01-02",
        commission_rate=0.0003,
        min_commission=DEFAULT_MIN_COMMISSION,
        stamp_duty_rate=0.0005,
        transfer_fee_rate=0.00001,
    )
    rules_provider = InMemoryRuleProvider(
        definitions={iid: defn_main},
        trading_rules={
            iid: [
                TradingRuleSet(
                    instrument_id=iid,
                    as_of_date="2020-01-02",
                    settlement_cycle=1,
                    fund_settlement_cycle=0,
                    price_limit_pct=None,
                    order_types_supported=("limit",),
                    call_auction_sessions=("09:15-09:25",),
                    max_daily_buy_quantity=500_000,
                ),
                TradingRuleSet(
                    instrument_id=iid,
                    as_of_date="2020-02-03",
                    settlement_cycle=1,
                    fund_settlement_cycle=0,
                    price_limit_pct=0.05,
                    order_types_supported=("limit", "market"),
                    call_auction_sessions=("09:15-09:25",),
                    share_reform_rule=True,
                ),
                TradingRuleSet(
                    instrument_id=iid,
                    as_of_date="2020-03-02",
                    settlement_cycle=1,
                    fund_settlement_cycle=0,
                    price_limit_pct=None,
                    order_types_supported=("limit", "market"),
                    call_auction_sessions=("09:15-09:25",),
                    share_reform_rule=True,
                ),
                TradingRuleSet(
                    instrument_id=iid,
                    as_of_date="2020-04-01",
                    settlement_cycle=1,
                    fund_settlement_cycle=0,
                    price_limit_pct=None,
                    order_types_supported=("limit", "market"),
                    call_auction_sessions=("09:15-09:25",),
                    delisting_first_session=True,
                ),
            ]
        },
        fee_schedules={iid: [fee]},
    )
    assert ordinary_rule_description(rules_provider, 999999, "2020-01-02") is None
    assert ordinary_rule_description(rules_provider, 100010, "2019-12-31") is None
    desc_ipo = ordinary_rule_description(rules_provider, 100010, "2020-01-02") or ""
    assert "上市首日申报价格范围" in desc_ipo
    assert "不接受市价申报" in desc_ipo
    assert "≤500000 股" in desc_ipo
    assert "未股改股票涨跌幅 5%" in (
        ordinary_rule_description(rules_provider, 100010, "2020-02-03") or ""
    )
    assert "股改复牌首日无日涨跌幅限制" in (
        ordinary_rule_description(rules_provider, 100010, "2020-03-02") or ""
    )
    assert "退市整理期首日无日涨跌幅限制" in (
        ordinary_rule_description(rules_provider, 100010, "2020-04-01") or ""
    )
    etf_desc = ordinary_rule_description(span_provider, 200003, "2026-06-01") or ""
    assert "无收盘集合竞价" in etf_desc
    assert "ETF 历史品类与规则声明已冻结" in etf_desc


def test_etf_price_bounds_and_market_transform_edges() -> None:
    from ditto_execution.reality.price_limits import compute_price_limit_bounds

    # Tiny price where rounded percentage equals previous triggers 1-tick offset.
    bounds = compute_price_limit_bounds(0.001, 0.05, tick_size=0.001)
    assert bounds["limit_up"] == pytest.approx(0.002)
    assert bounds["limit_down"] == pytest.approx(0.001)

    etf_row = _master_row(
        200001,
        ts_code="510300.SH",
        ticker="510300",
        asset_class="etf",
        exchange="SSE",
        board=None,
        list_date=date(2015, 1, 5),
        etf_category="broad_index",
        settlement_cycle=1,
        limit_pct=0.10,
    )
    provider = build_lake_etf_instrument_rules(
        [etf_row],
        start="2026-05-01",
        end="2026-05-10",
        trading_days=["2026-05-05", "2026-05-06"],
    )
    transform = build_lake_market_transform(
        provider, start_date="2026-05-05", participation=None
    )

    empty = pl.DataFrame(
        schema={"instrument_id": pl.Int64, "trade_date": pl.Date, "close": pl.Float64}
    )
    assert transform(empty).is_empty()

    etf_bars = pl.DataFrame(
        {
            "instrument_id": [200001, 200001, 200001],
            "trade_date": [date(2026, 5, 5), date(2026, 5, 6), date(2026, 5, 7)],
            "pre_close": [1.0, 1.0, 0.0],
            "open": [1.0, 1.0, 1.0],
            "high": [1.0, 1.0, 1.0],
            "low": [1.0, 1.0, 1.0],
            "close": [1.0, 1.0, 1.0],
            "volume": [0.0, 1000.0, 500.0],
            "amount": [0.0, 1000.0, 500.0],
            "is_valuation_only": [True, False, False],
            "is_suspended": [True, False, False],
        }
    )
    out = transform(etf_bars)
    zero_vol = out.filter(pl.col("trade_date") == date(2026, 5, 5))
    assert zero_vol["limit_up"][0] is None
    assert zero_vol["limit_down"][0] is None
    assert zero_vol["is_suspended"][0] is True

    active_vol = out.filter(pl.col("trade_date") == date(2026, 5, 6))
    assert active_vol["limit_up"][0] == pytest.approx(1.1)
    assert active_vol["limit_down"][0] == pytest.approx(0.9)
    assert active_vol["is_suspended"][0] is False


def test_dividends_transfer_only_etf_zero_and_invalid_rows(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="div_edges")
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 1), date(2026, 5, 31))
    seed_instruments(
        fx.reference_store,
        [100001],
        asset_class="stock",
        ts_codes={100001: "601899.SH"},
    )
    seed_instruments(
        fx.reference_store, [200001], asset_class="etf", ts_codes={200001: "510300.SH"}
    )

    # Transfer-only (stk_co_rate > 0, stk_bo_rate == 0), zero row, invalid date row (ann
    # >= record).
    fx.writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [100001, 100001, 100001],
                "ann_date": [date(2026, 5, 1), date(2026, 5, 2), date(2026, 5, 20)],
                "available_date": [
                    date(2026, 5, 1),
                    date(2026, 5, 2),
                    date(2026, 5, 20),
                ],
                "event_key": ["div-1", "div-2", "div-3"],
                "is_cancelled": [False, False, False],
                "superseded_date": [date(9999, 12, 31)] * 3,
                "imp_ann_date": [date(2026, 5, 1), date(2026, 5, 2), date(2026, 5, 20)],
                "record_date": [date(2026, 5, 5), date(2026, 5, 10), date(2026, 5, 19)],
                "ex_date": [date(2026, 5, 6), date(2026, 5, 11), date(2026, 5, 21)],
                "pay_date": [date(2026, 5, 7), date(2026, 5, 12), date(2026, 5, 22)],
                "cash_div_per_share_pretax": [0.0, 0.0, 1.0],
                "stock_div_per_share": [0.3, 0.0, 0.0],
                "bonus_share_ratio": [0.0, 0.0, 0.0],
                "transfer_share_ratio": [0.3, 0.0, 0.0],
                "stage": ["实施", "实施", "实施"],
            }
        ),
    )
    stock_divs = load_lake_cash_dividends(
        fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2026, 5, 25)),
        start=date(2026, 5, 1),
        end=date(2026, 5, 25),
        instrument_ids=[100001],
    )
    assert len(stock_divs) == 1
    assert stock_divs[0].share_ratio == pytest.approx(0.3)
    assert stock_divs[0].taxable_share_income == 0.0

    # _build_distribution_from_row returns None when dates are missing or outside
    # window.
    assert (
        mod._build_distribution_from_row(
            {"instrument_id": 100001, "ex_date": None},
            asset_class="stock",
            window=(date(2026, 5, 1), date(2026, 5, 25)),
            version_id="lake:corp_dividend_events:gen-1",
        )
        is None
    )

    # ETF cash dividend path.
    fx.writer.write_partition(
        "etf_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [200001],
                "ann_date": [date(2026, 5, 1)],
                "available_date": [date(2026, 5, 1)],
                "event_key": ["etf-div-1"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "record_date": [date(2026, 5, 5)],
                "ex_date": [date(2026, 5, 6)],
                "pay_date": [date(2026, 5, 8)],
                "cash_div_per_unit": [0.05],
            }
        ),
    )
    etf_divs = load_lake_cash_dividends(
        fx.lake_market,
        asset_class="etf",
        clock=QueryClock.post_close(date(2026, 5, 25)),
        start=date(2026, 5, 1),
        end=date(2026, 5, 25),
        instrument_ids=[200001],
    )
    assert len(etf_divs) == 1
    assert etf_divs[0].asset_class == "etf"
    assert etf_divs[0].gross_per_share == pytest.approx(0.05)


def test_provider_empty_carry_index_instruments_factor_and_snapshots(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="provider_edges")
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 1), date(2026, 5, 9))
    seed_instruments(
        fx.reference_store,
        [100001, 100002],
        asset_class="stock",
        list_dates={100001: date(2026, 5, 4), 100002: date(2026, 5, 4)},
        delist_dates={100001: date(2026, 5, 8)},
        ts_codes={100001: "600001.SH", 100002: "600002.SH"},
    )

    # financial_knowledge_clock on trading day vs non-trading day after calendar end.
    assert financial_knowledge_clock(fx.reference_store, date(2026, 5, 8)) == (
        QueryClock.post_close(date(2026, 5, 8))
    )
    assert financial_knowledge_clock(fx.reference_store, date(2026, 5, 9)) == (
        QueryClock.post_close(date(2026, 5, 9))
    )
    assert (
        len(
            resolve_lake_roster(
                fx.lake_market,
                asset_class="stock",
                start=date(2026, 5, 4),
                end=date(2026, 5, 8),
            )
        )
        == 2
    )
    assert (
        load_lake_cash_dividends(
            fx.lake_market,
            asset_class="stock",
            clock=QueryClock.post_close(date(2026, 5, 8)),
            start=date(2026, 5, 4),
            end=date(2026, 5, 8),
            instrument_ids=[100001],
        )
        == ()
    )
    no_ann_df = pl.DataFrame({"instrument_id": [100001]})
    assert (
        adapter_mod._filter_effective_ann_cutoff(no_ann_df, date(2026, 5, 9)).height
        == 1
    )

    provider = LakeBacktestDataProvider(
        lake_market=fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2026, 5, 8)),
        id_map={
            "600001.SH": InstrumentId(100001),
            "600002.SH": InstrumentId(100002),
        },
        benchmark_ticker="000300.SH",
        benchmark_id=InstrumentId(300001),
    )

    # Unknown instrument returns empty canonical bar schema.
    empty_bars = provider.get_bars(
        BarQuery(instruments=("UNKNOWN.SH",), start="2026-05-04", end="2026-05-08")
    )
    assert empty_bars.is_empty()
    assert "source_snapshot_id" in empty_bars.columns

    # get_factor always returns empty factor schema.
    empty_factor = provider.get_factor(
        "mom", ("600001.SH",), "2026-05-04", "2026-05-08"
    )
    assert empty_factor.is_empty()
    assert empty_factor.columns == [
        "instrument_id",
        "trade_date",
        "value",
    ]

    # get_instruments: empty filter vs matching filter.
    assert provider.get_instruments(InstrumentQuery(asset_class="etf")).is_empty()
    inst_df = provider.get_instruments(InstrumentQuery(asset_class="stock"))
    assert inst_df.height == 2
    assert set(inst_df["vendor_code"].to_list()) == {"600001.SH", "600002.SH"}

    # _get_index_bars: empty lake, unmatched code, matched code.
    assert provider.get_bars(
        BarQuery(
            instruments=("000300.SH",),
            start="2026-05-04",
            end="2026-05-08",
            dataset_id="index_daily",
        )
    ).is_empty()
    write_index_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [300001],
                "trade_date": [date(2026, 5, 5)],
                "close": [3500.0],
            }
        ),
    )
    assert provider.get_bars(
        BarQuery(
            instruments=("999999.SH",),
            start="2026-05-04",
            end="2026-05-08",
            dataset_id="index_daily",
        )
    ).is_empty()
    idx_bars = provider.get_bars(
        BarQuery(
            instruments=("000300.SH",),
            start="2026-05-04",
            end="2026-05-08",
            dataset_id="index_daily",
        )
    )
    assert idx_bars.height == 1
    assert idx_bars["instrument_id"][0] == 300001

    # fundamental_snapshot / classification_snapshot empty ids, empty dataset, populated
    # dataset.
    assert provider.fundamental_snapshot([], date(2026, 5, 8)).is_empty()
    assert provider.classification_snapshot([], date(2026, 5, 8)).is_empty()
    assert provider.classification_snapshot(
        [InstrumentId(100001)], date(2026, 5, 8)
    ).is_empty()

    fx.writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit", "sw_pit"],
                "instrument_id": [100001, 100001],
                "l1_code": ["IND_OLD", "IND_NEW"],
                "raw_effective_from": [date(2025, 1, 1), date(2026, 5, 1)],
                "effective_from": [date(2025, 1, 1), date(2026, 5, 1)],
                "effective_to": [date(2026, 5, 1), date(9999, 12, 31)],
                "available_date": [date(2025, 1, 1), date(2026, 5, 1)],
            }
        ),
    )
    cls_snap = provider.classification_snapshot(
        [InstrumentId(100001)], date(2026, 5, 8)
    )
    assert cls_snap.to_dicts() == [{"instrument_id": 100001, "sector_id": "IND_NEW"}]


def test_provider_carry_bar_and_etf_adj_edges(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="provider_carry_edges")
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 1), date(2026, 5, 9))
    seed_instruments(
        fx.reference_store,
        [100001, 100002],
        asset_class="stock",
        list_dates={100001: date(2026, 5, 4), 100002: date(2026, 5, 4)},
        delist_dates={100001: date(2026, 5, 8)},
        ts_codes={100001: "600001.SH", 100002: "600002.SH"},
    )
    provider = LakeBacktestDataProvider(
        lake_market=fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2026, 5, 8)),
        id_map={
            "600001.SH": InstrumentId(100001),
            "600002.SH": InstrumentId(100002),
        },
    )
    empty_bars = provider.get_bars(
        BarQuery(instruments=("UNKNOWN.SH",), start="2026-05-04", end="2026-05-08")
    )

    # Stock status carry-bar edge cases:
    # 1. Direct _attach_stock_status_and_carry_marks when _stock_status is None.
    assert provider._attach_stock_status_and_carry_marks(
        empty_bars,
        start=date(2026, 5, 4),
        end=date(2026, 5, 8),
        clock=QueryClock.post_close(date(2026, 5, 8)),
        instrument_ids=[100001],
        adj="none",
    ).is_empty()

    # 2. _within_listing_bounds: unknown id (True), pre-list (False), on-delist (False).
    provider.bind_stock_status(
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 1)],
                "is_suspended": [True],
                "is_st": [False],
            }
        ),
        roster_bounds={100001: (date(2026, 5, 4), date(2026, 5, 8))},
    )
    assert provider._within_listing_bounds(999999, date(2026, 5, 5)) is True
    assert provider._within_listing_bounds(100001, date(2026, 5, 1)) is False
    assert provider._within_listing_bounds(100001, date(2026, 5, 8)) is False

    # 3. status outside query window -> status.is_empty() returns enriched unchanged.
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
    no_overlap = provider.get_bars(
        BarQuery(
            instruments=("600001.SH",),
            start="2026-05-04",
            end="2026-05-08",
            with_execution_state=True,
        )
    )
    assert no_overlap.height == 1

    # 4. status has only is_suspended=False -> carry is None, returns enriched.
    provider.bind_stock_status(
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 4)],
                "is_suspended": [False],
                "is_st": [True],
            }
        ),
        roster_bounds={100001: (date(2026, 5, 4), date(2026, 5, 8))},
    )
    not_susp = provider.get_bars(
        BarQuery(
            instruments=("600001.SH",),
            start="2026-05-04",
            end="2026-05-08",
            with_execution_state=True,
        )
    )
    assert not_susp["is_st"][0] is True

    # 5. Suspended day filtered out by roster bounds -> suspended becomes empty -> None.
    provider.bind_stock_status(
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 8)],
                "is_suspended": [True],
                "is_st": [False],
            }
        ),
        roster_bounds={100001: (date(2026, 5, 4), date(2026, 5, 8))},
    )
    filtered_out = provider.get_bars(
        BarQuery(
            instruments=("600001.SH",),
            start="2026-05-05",
            end="2026-05-08",
            with_execution_state=True,
        )
    )
    assert filtered_out.is_empty()

    # 6. Suspended instrument with NO history in lake at all -> history.is_empty() ->
    # None.
    provider.bind_stock_status(
        pl.DataFrame(
            {
                "instrument_id": [100002],
                "trade_date": [date(2026, 5, 6)],
                "is_suspended": [True],
                "is_st": [False],
            }
        ),
        roster_bounds={100002: (date(2026, 5, 4), None)},
    )
    no_hist = provider.get_bars(
        BarQuery(
            instruments=("600002.SH",),
            start="2026-05-05",
            end="2026-05-08",
            with_execution_state=True,
        )
    )
    assert no_hist.is_empty()

    # 7. Suspended day BEFORE the first bar in lake while cutoff includes that bar ->
    # matched.is_empty() -> None.
    provider.bind_stock_status(
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 3)],
                "is_suspended": [True],
                "is_st": [False],
            }
        ),
        roster_bounds=None,
    )
    no_prior_anchor = provider.get_bars(
        BarQuery(
            instruments=("600001.SH",),
            start="2026-05-01",
            end="2026-05-04",
            with_execution_state=True,
        )
    )
    assert no_prior_anchor["trade_date"].to_list() == [date(2026, 5, 4)]

    # get_schedule returns open sessions.
    sched = provider.get_schedule("2026-05-04", "2026-05-08")
    assert sched.height == 5

    # 8. Entire query window suspended (enriched is empty), prior anchor exists -> carry
    # only!
    provider.bind_stock_status(
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "trade_date": [date(2026, 5, 6)],
                "is_suspended": [True],
                "is_st": [False],
            }
        ),
        roster_bounds={100001: (date(2026, 5, 4), None)},
    )
    carry_only = provider.get_bars(
        BarQuery(
            instruments=("600001.SH",),
            start="2026-05-05",
            end="2026-05-07",
            with_execution_state=True,
        )
    )
    assert carry_only.height == 1
    assert carry_only["close"][0] == pytest.approx(10.0)
    assert carry_only["is_valuation_only"][0] is True

    # Also test ETF adjustment path in _load_asset_bars.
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
                "adj_factor": [1.0, 2.0],
            }
        ),
    )
    etf_prov = LakeBacktestDataProvider(
        lake_market=fx.lake_market,
        asset_class="etf",
        clock=QueryClock.post_close(date(2026, 5, 8)),
        id_map={"510300.SH": InstrumentId(200001)},
    )
    etf_adj_bars = etf_prov.get_bars(
        BarQuery(
            instruments=("510300.SH",),
            start="2026-05-04",
            end="2026-05-05",
            adj="qfq",
        )
    )
    assert etf_adj_bars.height == 2
