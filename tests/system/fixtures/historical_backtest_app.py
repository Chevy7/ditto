"""Ordinary historical request over synthetic 2014 facts seeded in Lake v2.

Production app, API, snapshot verifier, catalog builder and engine are unchanged.
Only this isolated fixture can install the missing adjustment payload.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Literal

import polars as pl
from ditto_application.exceptions import AppError
from ditto_apps.registry.container import make_app_container
from ditto_data.models.metadata import InstrumentRegistration
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_data.state.universe_store import UniverseReader, UniverseWriter
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from ditto_strategy.governance.service import GovernanceService
from ditto_strategy.storage.sqlite.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from fastapi import HTTPException
from pydantic import BaseModel, Field

from tests.system.fixtures._lake_v2_seed import (
    apply_fixture_overlays,
    default_etf_reference_rows,
    publish_staged_history,
    read_fixture_meta,
    register_fixture_instrument,
    reset_fixture_lake_dataset,
    stage_fixture_dataset,
)
from tests.system.fixtures.backtest_nav_app import app

_state = Path(os.environ["DITTO_STATE_ROOT"])
if os.environ.get(
    "DITTO_ENVIRONMENT"
) != "testing" or not _state.resolve().is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("historical fixture requires isolated testing state")

_ETF_REQUIRED_RULE_FIELDS: tuple[str, ...] = (
    "trading_category",
    "trading_currency",
    "lot_size",
    "tick_size",
    "settlement_cycle",
    "price_limit_pct",
)


class HistoryPreparationRequest(BaseModel):
    """Fixture-only preparation payload matching Playwright ``published-history.ts``."""

    universe: str
    asset_class: Literal["stock", "etf"]
    start: str
    trading_from: str
    end: str
    benchmark: dict[str, int] = Field(default_factory=dict)
    include_fundamentals: bool = False


@dataclass(frozen=True, slots=True)
class _PreparedMember:
    instrument_id: int
    ts_code: str
    list_date: date | None
    delist_date: date | None
    intervals: tuple[tuple[date, date | None], ...]


def _parse_optional_date(raw: object) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    return date.fromisoformat(text[:10]) if text else None


def retain_history_payload(
    dataset: str,
    frame: pl.DataFrame,
    *,
    period: tuple[str, str] = ("2014-01-01", "2014-12-31"),
    source: str = "tushare",
    factor_observation_time: time = time(hour=9),
) -> None:
    """Stage a synthetic historical payload until history preparation."""
    _ = (source, factor_observation_time)
    stage_fixture_dataset(_state, dataset, frame, period=period)


def retain_empty_dividends(period: tuple[str, str], dataset: str = "dividend") -> None:
    """Declare a completed empty announcement response for a synthetic window."""
    retain_history_payload(
        dataset,
        pl.DataFrame(
            schema={
                "source_ticker": pl.String,
                "knowledge_date": pl.Date,
                "div_proc": pl.String,
                "record_date": pl.Date,
                "ex_dividend_date": pl.Date,
                "pay_date": pl.Date,
                "implementation_date": pl.Date,
                "gross_dividend_per_share": pl.Float64,
                "stock_dividend_ratio": pl.Float64,
            }
        ),
        period=("1990-01-01", period[1]),
    )


def _daily(tickers: tuple[str, ...]) -> pl.DataFrame:
    days = pl.date_range(date(2014, 1, 1), date(2014, 12, 31), eager=True)
    dates = [day for day in days if day.weekday() < 5]
    return pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": 4.0 + i * 0.001,
                "high": 4.05 + i * 0.001,
                "low": 3.95 + i * 0.001,
                "close": 4.01 + i * 0.001,
                "pre_close": 4.009 + i * 0.001,
                "volume": 10000000.0,
                "amount": 4000000.0,
            }
            for ticker in tickers
            for i, day in enumerate(dates)
            if ticker != "510050.SH" or day >= date(2014, 10, 14)
        ]
    )


def _seed_history() -> None:
    # Clear backtest_nav_app's 2025-2026 seed bars so historical fixtures start
    # unpublished until /system-fixture/history/prepare validates & publishes.
    reset_fixture_lake_dataset(_state, "etf_daily")
    reset_fixture_lake_dataset(_state, "index_daily")
    today = datetime.now(UTC).date().isoformat()
    retain_empty_dividends(("1990-01-01", today), "etf_dividend")
    register_fixture_instrument(
        _state,
        3_000_001,
        InstrumentRegistration(
            source_ticker="000300.SH",
            ticker="000300",
            name="沪深300-历史验收",
            exchange="SSE",
            asset_class="index",
            list_date="2005-04-08",
        ),
    )
    register_fixture_instrument(
        _state,
        2_001_004,
        InstrumentRegistration(
            source_ticker="510050.SH",
            ticker="510050",
            name="晚上市-固定样例",
            exchange="SSE",
            asset_class="etf",
            list_date="2014-10-14",
        ),
    )
    retain_history_payload(
        "etf_reference",
        default_etf_reference_rows(("510300.SH", "510500.SH", "510050.SH")),
        period=(today, today),
        source="config",
    )
    pool = SQLitePool(str(_state / "metadata/metadata.sqlite"))
    client = SQLiteClient(pool)
    try:
        universe = UniverseWriter(client, DataCache())
        universe.create_universe(
            "csi_etf_broad",
            "历史请求验收池",
            description="Synthetic fixed pool; no historical membership certification",
        )
        universe.add_constituents(
            "csi_etf_broad",
            [
                {
                    "instrument_id": 2_001_001,
                    "effective_from": "2014-01-01",
                    "source": "synthetic",
                },
                {
                    "instrument_id": 2_001_002,
                    "effective_from": "2014-01-01",
                    "effective_to": "2014-10-20",
                    "source": "synthetic",
                },
                {
                    "instrument_id": 2_001_002,
                    "effective_from": "2014-11-03",
                    "source": "synthetic",
                },
                {
                    "instrument_id": 2_001_004,
                    "effective_from": "2014-01-01",
                    "source": "synthetic",
                },
            ],
        )
    finally:
        pool.close_all()
    retain_history_payload("etf_daily", _daily(("510300.SH", "510500.SH", "510050.SH")))
    retain_history_payload("index_daily", _daily(("000300.SH",)))
    dates = pl.date_range(date(2014, 1, 1), date(2014, 12, 31), eager=True)
    retain_history_payload(
        "calendar",
        pl.DataFrame({"trade_date": dates, "is_open": dates.dt.weekday() <= 5}),
    )

    container = make_app_container()
    try:
        catalog = container.get(StrategyCatalogService)
        original = catalog.get_spec("seed_etf_industry_rotation", 1)
        assert original is not None
        container.get(GovernanceService).create_draft(
            strategy_id=original.strategy_id,
            version=2,
            spec_record=replace(original, version=2, parent_version=1),
            created_at="2026-11-09T00:00:00Z",
        )
    finally:
        container.close()


_seed_history()


def _resolve_prepared_members(
    store: StateControlStore,
    request: HistoryPreparationRequest,
    start_d: date,
    end_d: date,
) -> list[_PreparedMember]:
    intervals_by_id: dict[int, list[tuple[date, date | None]]] = {}
    pool = SQLitePool(str(_state / "metadata/metadata.sqlite"))
    client = SQLiteClient(pool)
    try:
        history = UniverseReader(client, DataCache()).get_constituent_history(
            request.universe
        )
    except (RuntimeError, ValueError, LookupError):
        history = []
    finally:
        pool.close_all()

    for rec in history:
        raw_iid = rec.get("instrument_id")
        eff_from = _parse_optional_date(rec.get("effective_from"))
        eff_to = _parse_optional_date(rec.get("effective_to"))
        if raw_iid is None or eff_from is None:
            continue
        if eff_to is not None and eff_to <= eff_from:
            continue
        if eff_from > end_d or (eff_to is not None and eff_to <= start_d):
            continue
        intervals_by_id.setdefault(int(raw_iid), []).append((eff_from, eff_to))

    rows: list[InstrumentMasterRow] = store.list_instruments(
        asset_class=request.asset_class,
        instrument_ids=sorted(intervals_by_id) if intervals_by_id else None,
    )
    members: list[_PreparedMember] = []
    for row in rows:
        if row.list_date is not None and row.list_date > end_d:
            continue
        if row.delist_date is not None and row.delist_date <= start_d:
            continue
        ivs = tuple(
            sorted(
                intervals_by_id.get(row.instrument_id, [(start_d, None)]),
                key=lambda iv: (iv[0], iv[1] or date.max),
            )
        )
        members.append(
            _PreparedMember(
                instrument_id=row.instrument_id,
                ts_code=row.ts_code,
                list_date=row.list_date,
                delist_date=row.delist_date,
                intervals=ivs,
            )
        )
    if not members:
        raise ValueError(
            f"no {request.asset_class} constituents available for "
            f"{request.universe} in {request.start}..{request.end}"
        )
    return members


def _member_active_on(member: _PreparedMember, day: date) -> bool:
    if member.list_date is not None and day < member.list_date:
        return False
    if member.delist_date is not None and day >= member.delist_date:
        return False
    return any(
        eff_from <= day and (eff_to is None or day < eff_to)
        for eff_from, eff_to in member.intervals
    )


def _validate_adjustment_coverage(
    request: HistoryPreparationRequest,
    bars: pl.DataFrame,
    start_d: date,
    end_d: date,
) -> None:
    is_etf = request.asset_class == "etf"
    adj_dataset = "fund_adj" if is_etf else "adj_factor"
    adj_col = "fund_adj" if is_etf else "adj_factor"
    adj_meta = read_fixture_meta(_state, adj_dataset)
    if adj_meta is None or adj_meta.is_empty():
        raise ValueError(
            f"missing retained {adj_dataset}: {request.universe} "
            f"{request.start}..{request.end}"
        )
    bar_keys = {
        (int(row["instrument_id"]), row["trade_date"])
        for row in bars.select("instrument_id", "trade_date").iter_rows(named=True)
    }
    covered_meta = adj_meta.filter(
        pl.col("trade_date").is_between(start_d, end_d) & pl.col(adj_col).is_not_null()
    )
    covered_keys = {
        (int(row["instrument_id"]), row["trade_date"])
        for row in covered_meta.select("instrument_id", "trade_date").iter_rows(
            named=True
        )
    }
    if bar_keys - covered_keys:
        raise ValueError(
            f"missing retained {adj_dataset} coverage for {request.universe} "
            f"{request.start}..{request.end}"
        )
    if bars.filter(pl.col(adj_col).is_null()).height > 0:
        raise ValueError(
            f"missing retained {adj_dataset} values in Lake v2 for {request.universe}"
        )


def _validate_etf_reference_rules(
    members: list[_PreparedMember],
    trading_days: list[date],
) -> None:
    ref = read_fixture_meta(_state, "etf_reference")
    if ref is None or ref.is_empty():
        raise ValueError(
            f"missing retained etf_reference: {sorted(m.ts_code for m in members)}"
        )
    rules_by_key: dict[tuple[str, str], list[tuple[date, date | None]]] = {}
    for row in ref.to_dicts():
        ticker = str(row.get("source_ticker") or "")
        field = str(row.get("field") or "")
        eff_from = _parse_optional_date(row.get("effective_from")) or date.min
        eff_to = _parse_optional_date(row.get("effective_to"))
        if ticker and field:
            rules_by_key.setdefault((ticker, field), []).append((eff_from, eff_to))

    for member in sorted(members, key=lambda m: m.instrument_id):
        for day in trading_days:
            if not _member_active_on(member, day):
                continue
            for field in _ETF_REQUIRED_RULE_FIELDS:
                matches = [
                    iv
                    for iv in rules_by_key.get((member.ts_code, field), ())
                    if iv[0] <= day and (iv[1] is None or day <= iv[1])
                ]
                if len(matches) != 1:
                    raise ValueError(
                        f"missing/ambiguous ETF rule: "
                        f"{member.instrument_id} {day.isoformat()} {field}"
                    )


def _validate_stock_status_and_quotes(
    members: list[_PreparedMember],
    open_days: list[date],
    bars: pl.DataFrame,
) -> None:
    status_meta = read_fixture_meta(_state, "stock_status")
    status_map: dict[tuple[int, date], bool] = {}
    if status_meta is not None and not status_meta.is_empty():
        for row in status_meta.select(
            "instrument_id", "trade_date", "is_suspended"
        ).iter_rows(named=True):
            status_map[(int(row["instrument_id"]), row["trade_date"])] = bool(
                row["is_suspended"]
            )

    bar_keys = {
        (int(row["instrument_id"]), row["trade_date"])
        for row in bars.select("instrument_id", "trade_date").iter_rows(named=True)
    }
    unknown = sorted(key for key in bar_keys if key not in status_map)
    if unknown:
        sample = ", ".join(f"{iid} {day.isoformat()}" for iid, day in unknown[:5])
        raise ValueError(f"unknown stock status: {sample}")

    periods_meta = read_fixture_meta(_state, "retained_periods")
    stock_periods: list[tuple[date, date]] = []
    if periods_meta is not None and not periods_meta.is_empty():
        for row in periods_meta.filter(
            pl.col("dataset").is_in(["stock_daily", "equity_daily"])
        ).iter_rows(named=True):
            stock_periods.append((row["period_start"], row["period_end"]))

    for member in sorted(members, key=lambda m: m.instrument_id):
        for day in open_days:
            if not _member_active_on(member, day):
                continue
            key = (member.instrument_id, day)
            if key in bar_keys:
                continue
            if status_map.get(key) is True:
                continue
            covered_pull = any(p_lo <= day <= p_hi for p_lo, p_hi in stock_periods)
            if key in status_map and covered_pull:
                continue
            raise ValueError(
                f"stock_daily gap lacks a verified source pull: "
                f"{member.instrument_id} {day.isoformat()}"
            )


def _validate_etf_quotes(
    members: list[_PreparedMember],
    open_days: list[date],
    bars: pl.DataFrame,
) -> None:
    bar_keys = {
        (int(row["instrument_id"]), row["trade_date"])
        for row in bars.select("instrument_id", "trade_date").iter_rows(named=True)
    }
    for member in sorted(members, key=lambda m: m.instrument_id):
        for day in open_days:
            if not _member_active_on(member, day):
                continue
            if (member.instrument_id, day) not in bar_keys:
                raise ValueError(
                    f"canonical publication lacks required quotes: "
                    f"{member.instrument_id} {day.isoformat()}"
                )


def _collect_dividend_events(
    *,
    is_etf: bool,
    member_ids: set[int],
    start_d: date,
    end_d: date,
) -> set[tuple[int, date]]:
    div_dataset = "etf_dividend" if is_etf else "ref_dividend"
    div_frame = read_fixture_meta(_state, div_dataset)
    accounted: set[tuple[int, date]] = set()
    if div_frame is None or div_frame.is_empty():
        return accounted
    scoped = div_frame.filter(pl.col("instrument_id").is_in(list(member_ids)))
    for row in scoped.to_dicts():
        if (
            not is_etf
            and "div_proc" in row
            and str(row.get("div_proc") or "").strip() != "实施"
        ):
            continue
        iid = int(row["instrument_id"])
        ex_d = _parse_optional_date(row.get("ex_date"))
        rec_d = _parse_optional_date(row.get("record_date"))
        pay_d = _parse_optional_date(row.get("pay_date"))
        in_window = ex_d is None or (start_d <= ex_d <= end_d)
        if in_window and (ex_d is None or rec_d is None or pay_d is None):
            raise ValueError(f"unknown dividend implementation dates: {iid} {ex_d}")
        if not is_etf and in_window:
            raw_stk = row.get("stk_div")
            stk_ratio = float(raw_stk) if isinstance(raw_stk, int | float) else 0.0
            if (
                stk_ratio > 0.0
                and _parse_optional_date(row.get("share_listing_date")) is None
            ):
                raise ValueError(
                    f"share accounting requires listing dates and share ratios: "
                    f"{iid} {ex_d}"
                )
        if ex_d is not None:
            accounted.add((iid, ex_d))
    return accounted


def _collect_etf_conversion_events() -> set[tuple[int, date]]:
    accounted: set[tuple[int, date]] = set()
    conv_frame = read_fixture_meta(_state, "etf_share_conversions")
    if conv_frame is None or conv_frame.is_empty():
        return accounted
    for row in conv_frame.to_dicts():
        raw_iid = row.get("instrument_id")
        eff_d = _parse_optional_date(row.get("effective_date") or row.get("ex_date"))
        if raw_iid is not None and eff_d is not None:
            accounted.add((int(raw_iid), eff_d))
    return accounted


def _validate_dividends_and_corporate_actions(
    request: HistoryPreparationRequest,
    members: list[_PreparedMember],
    bars: pl.DataFrame,
    start_d: date,
    end_d: date,
) -> None:
    member_ids = {m.instrument_id for m in members}
    is_etf = request.asset_class == "etf"
    accounted_events = _collect_dividend_events(
        is_etf=is_etf,
        member_ids=member_ids,
        start_d=start_d,
        end_d=end_d,
    )
    if is_etf:
        accounted_events |= _collect_etf_conversion_events()

    adj_col = "fund_adj" if is_etf else "adj_factor"
    for member in sorted(members, key=lambda m: m.instrument_id):
        m_bars = (
            bars.filter(pl.col("instrument_id") == member.instrument_id)
            .select("trade_date", adj_col)
            .sort("trade_date")
            .to_dicts()
        )
        for prev_row, curr_row in pairwise(m_bars):
            prev_adj = prev_row.get(adj_col)
            curr_adj = curr_row.get(adj_col)
            if (
                not isinstance(prev_adj, int | float)
                or not isinstance(curr_adj, int | float)
                or prev_adj <= 0
                or curr_adj <= 0
            ):
                continue
            if abs(float(curr_adj) / float(prev_adj) - 1.0) > 1e-4:
                day = curr_row["trade_date"]
                if (
                    isinstance(day, date)
                    and (member.instrument_id, day) not in accounted_events
                ):
                    raise ValueError(
                        f"corporate action requires cash/share accounting: "
                        f"{member.instrument_id} {day.isoformat()}"
                    )


def _validate_history_preparation(request: HistoryPreparationRequest) -> str:
    start_d = date.fromisoformat(request.start)
    trading_d = date.fromisoformat(request.trading_from)
    end_d = date.fromisoformat(request.end)
    if not (start_d <= trading_d <= end_d):
        raise ValueError("preparation requires start <= trading_from <= end")

    store = StateControlStore(_state / "state")
    members = _resolve_prepared_members(store, request, start_d, end_d)
    open_days = store.list_trading_days(start_d, end_d)
    trading_days = [day for day in open_days if day >= trading_d]
    if not trading_days:
        raise ValueError("missing retained calendar")

    dataset_key = "etf_daily" if request.asset_class == "etf" else "equity_daily"
    member_ids = [m.instrument_id for m in members]
    raw_bars = read_fixture_meta(_state, f"staged_{dataset_key}")
    if raw_bars is None or raw_bars.is_empty():
        raise ValueError(f"missing retained {dataset_key} coverage")
    bars = raw_bars.filter(
        pl.col("instrument_id").is_in(member_ids)
        & pl.col("trade_date").is_in(open_days)
    )
    if bars.is_empty():
        raise ValueError(
            f"missing retained {dataset_key} coverage for {request.universe} "
            f"{request.start}..{request.end}"
        )
    bars = apply_fixture_overlays(_state, dataset_key, bars, explicit_cols=set())

    _validate_adjustment_coverage(request, bars, start_d, end_d)
    if request.asset_class == "etf":
        _validate_etf_reference_rules(members, trading_days)
        _validate_etf_quotes(members, open_days, bars)
    else:
        _validate_stock_status_and_quotes(members, open_days, bars)

    _validate_dividends_and_corporate_actions(request, members, bars, start_d, end_d)

    if request.include_fundamentals:
        fin = read_fixture_meta(_state, "staged_equity_financial_raw")
        if (
            fin is None
            or fin.is_empty()
            or fin.filter(pl.col("instrument_id").is_in(member_ids)).is_empty()
        ):
            raise ValueError("missing retained income_statement/balance_sheet")

    return publish_staged_history(
        _state,
        asset_class=request.asset_class,
        member_ids=member_ids,
        start_d=start_d,
        end_d=end_d,
        open_days=open_days,
    )


@app.post("/system-fixture/history/repair")
def repair() -> dict[str, bool]:
    """Install the missing synthetic input only in this isolated fixture."""
    frame = _daily(("510300.SH", "510500.SH", "510050.SH")).select(
        "source_ticker", "trade_date", "knowledge_date"
    )
    retain_history_payload(
        "fund_adj", frame.with_columns(pl.lit(1.0).alias("adj_factor"))
    )
    return {"repaired": True}


@app.post("/system-fixture/history/prepare")
def prepare_history(request: HistoryPreparationRequest) -> dict[str, str]:
    """Validate Lake v2 inputs and return the generation id covering ``request``."""
    try:
        return {"data_version_id": _validate_history_preparation(request)}
    except (AppError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
