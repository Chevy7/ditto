"""Stateless in-process ASGI harness for sunken backtest integration tests.

Replaces Playwright + Vite + Granian subprocess fixtures with direct
``httpx.AsyncClient(transport=httpx.ASGITransport(app=app))`` calls over an
isolated ``tmp_path`` Lake v2 + SQLite runtime.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

import httpx
import polars as pl
import pytest
from apps.backend.tests.fixtures.lake_v2_seed import (
    apply_fixture_overlays,
    default_etf_reference_rows,
    publish_staged_history,
    read_fixture_meta,
    register_fixture_instrument,
    reset_fixture_lake_dataset,
    stage_fixture_dataset,
)
from dishka.integrations.fastapi import setup_dishka
from ditto_application.commands.strategy import (
    CreateStrategyCommand,
    CreateStrategyHandler,
    PublishStrategyCommand,
    PublishStrategyHandler,
)
from ditto_apps.api.routes import backtest_run_routes
from ditto_apps.jobs.flows.backtest import execute_workbench_backtest
from ditto_apps.middleware import configure_exception_handlers
from ditto_apps.openapi_contract import register_application_routes
from ditto_apps.registry.container import (
    make_app_container,
    make_async_app_container,
)
from ditto_apps.registry.contexts.strategy import create_strategy_bundle
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_data.models.metadata import InstrumentRegistration
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.universe_store import UniverseReader, UniverseWriter
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from ditto_strategy.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from fastapi import FastAPI

DATA_VERSION_PATTERN = re.compile(r"^(?:[a-f0-9]{64}|lake-v2:[a-z0-9_]+:gen-[0-9]+)$")

_ETF_REQUIRED_RULE_FIELDS: tuple[str, ...] = (
    "trading_category",
    "trading_currency",
    "lot_size",
    "tick_size",
    "settlement_cycle",
    "price_limit_pct",
)

_ISOLATED_OBSERVABILITY_CONFIG = """\
LOG_LEVEL=WARNING
LOG_FORMAT=console
LOG_TO_CONSOLE=false
LOG_TO_FILE=false
TRACING_ENABLED=false
TRACING_EXPORTER=none
METRICS_ENABLED=false
METRICS_EXPORTER=none
"""


@dataclass(frozen=True, slots=True)
class HistoryPreparation:
    """Parameters matching the historical-data preparation boundary."""

    universe: str
    asset_class: Literal["stock", "etf"]
    start: str
    trading_from: str
    end: str
    benchmark: Mapping[str, int] | None = None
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


def _member_active_on(member: _PreparedMember, day: date) -> bool:
    if member.list_date is not None and day < member.list_date:
        return False
    if member.delist_date is not None and day >= member.delist_date:
        return False
    return any(
        eff_from <= day and (eff_to is None or day < eff_to)
        for eff_from, eff_to in member.intervals
    )


class BacktestAsgiEnv:
    """Isolated Lake v2 + SQLite + FastAPI ASGI runtime for one test."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path
        self.state = tmp_path / "state"
        self.config = tmp_path / "config"
        self.cache = tmp_path / "cache"
        self.logs = tmp_path / "logs"
        self._monkeypatch = monkeypatch
        self._pending_flows: list[asyncio.Future[Any]] = []

        for directory in (self.state, self.config, self.cache, self.logs):
            directory.mkdir(parents=True, exist_ok=True)
        obs_file = self.config / "config" / "testing" / "observability.env"
        obs_file.parent.mkdir(parents=True, exist_ok=True)
        obs_file.write_text(_ISOLATED_OBSERVABILITY_CONFIG, encoding="utf-8")

        fake_sha = "a" * 40
        env_values = {
            "ENVIRONMENT": "testing",
            "DITTO_ENVIRONMENT": "testing",
            "DITTO_CONFIG_ROOT": str(self.config),
            "DITTO_STATE_ROOT": str(self.state),
            "DITTO_CACHE_ROOT": str(self.cache),
            "DITTO_LOG_DIR": str(self.logs),
            "DITTO_WORKSTATION_SQLITE_PATH": str(
                self.state / "workstation/workstation.sqlite"
            ),
            "DITTO_GIT_SHA": fake_sha,
            "DITTO_RESEARCH_CODE_VERSION": fake_sha,
            "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": hashlib.sha256(
                b"asgi-integration-test"
            ).hexdigest(),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
            "OTEL_SDK_DISABLED": "true",
        }
        for key, value in env_values.items():
            monkeypatch.setenv(key, value)
        monkeypatch.delenv("SQLITE_PATH", raising=False)
        monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)

        create_fresh_runtime(self.state)
        self._seed_base_historical_runtime()

    def _seed_base_historical_runtime(self) -> None:
        """Seed shared baseline instruments, pool, and v2 draft."""
        reset_fixture_lake_dataset(self.state, "etf_bar_daily")
        reset_fixture_lake_dataset(self.state, "etf_nav_daily")
        reset_fixture_lake_dataset(self.state, "idx_bar_daily")
        today = datetime.now(UTC).date().isoformat()
        self.retain_empty_dividends(("1990-01-01", today), "etf_dividend")
        self.register_instrument(
            2_001_001,
            InstrumentRegistration(
                source_ticker="510300.SH",
                ticker="510300",
                name="沪深300ETF-固定样例",
                exchange="SSE",
                asset_class="etf",
                list_date="2012-05-28",
            ),
        )
        self.register_instrument(
            2_001_002,
            InstrumentRegistration(
                source_ticker="510500.SH",
                ticker="510500",
                name="中证500ETF-固定样例",
                exchange="SSE",
                asset_class="etf",
                list_date="2013-03-15",
            ),
        )
        self.register_instrument(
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
        self.register_instrument(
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
        self.retain_payload(
            "etf_reference",
            default_etf_reference_rows(("510300.SH", "510500.SH", "510050.SH")),
            period=(today, today),
            source="config",
        )
        self.create_universe(
            "csi_etf_broad",
            "历史请求验收池",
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
            description="Synthetic fixed pool; no historical membership certification",
        )
        base_bars = self.default_2014_daily(("510300.SH", "510500.SH", "510050.SH"))
        self.retain_payload("etf_daily", base_bars)
        self.retain_payload("index_daily", self.default_2014_daily(("000300.SH",)))
        dates = pl.date_range(date(2014, 1, 1), date(2014, 12, 31), eager=True)
        self.retain_payload(
            "calendar",
            pl.DataFrame({"trade_date": dates, "is_open": dates.dt.weekday() <= 5}),
        )
        with create_strategy_bundle() as bundle:
            assert bundle.seed_bootstrap is not None
            bundle.seed_bootstrap.run()
        container = make_app_container()
        try:
            catalog = container.get(StrategyCatalogService)
            original = catalog.get_spec("seed_etf_industry_rotation", 1)
            assert original is not None
            catalog.save_spec(
                replace(
                    original,
                    version=2,
                    parent_version=1,
                    created_at="2026-11-09T00:00:00Z",
                ),
                state="draft",
            )
        finally:
            container.close()

    @staticmethod
    def default_2014_daily(tickers: tuple[str, ...]) -> pl.DataFrame:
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

    def register_instrument(
        self,
        instrument_id: int,
        registration: InstrumentRegistration,
        *,
        etf_category: str | None = None,
        settlement_cycle: int | None = None,
        limit_pct: float | None = None,
    ) -> None:
        register_fixture_instrument(
            self.state,
            instrument_id,
            registration,
            etf_category=etf_category,
            settlement_cycle=settlement_cycle,
            limit_pct=limit_pct,
        )

    def create_universe(
        self,
        universe_id: str,
        name: str,
        constituents: Sequence[Mapping[str, Any]],
        *,
        description: str = "",
    ) -> None:
        pool = SQLitePool(str(self.state / "workstation/workstation.sqlite"))
        client = SQLiteClient(pool)
        try:
            writer = UniverseWriter(client, DataCache())
            writer.create_universe(universe_id, name, description=description)
            writer.add_constituents(universe_id, [dict(row) for row in constituents])
        finally:
            pool.close_all()

    def retain_payload(
        self,
        dataset: str,
        frame: pl.DataFrame,
        *,
        period: tuple[str, str] = ("2014-01-01", "2014-12-31"),
        source: str = "tushare",
        factor_observation_time: time = time(hour=9),
    ) -> None:
        _ = (source, factor_observation_time)
        stage_fixture_dataset(self.state, dataset, frame, period=period)

    def retain_empty_dividends(
        self, period: tuple[str, str], dataset: str = "dividend"
    ) -> None:
        self.retain_payload(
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

    def create_and_publish_strategy(
        self, strategy_id: str, name: str, spec_json: dict[str, Any]
    ) -> None:
        container = make_app_container()
        try:
            catalog = container.get(StrategyCatalogService)
            CreateStrategyHandler(catalog).handle(
                CreateStrategyCommand(
                    strategy_id=strategy_id, name=name, spec_json=spec_json
                )
            )
            PublishStrategyHandler(catalog).handle(
                PublishStrategyCommand(strategy_id=strategy_id, version=1)
            )
        finally:
            container.close()

    def seed_spec_template(self, seed_id: str) -> dict[str, Any]:
        container = make_app_container()
        try:
            record = container.get(StrategyCatalogService).get_spec(seed_id, 1)
            assert record is not None, f"missing seed strategy {seed_id}"
            return dict(record.spec_json)
        finally:
            container.close()

    def prepare_history(self, prep: HistoryPreparation) -> str:
        """Validate staged Lake v2 inputs and publish canonical history."""
        start_d = date.fromisoformat(prep.start)
        trading_d = date.fromisoformat(prep.trading_from)
        end_d = date.fromisoformat(prep.end)
        if not (start_d <= trading_d <= end_d):
            raise ValueError("preparation requires start <= trading_from <= end")

        store = ReferenceStore(self.state)
        members = self._resolve_prepared_members(store, prep, start_d, end_d)
        open_days = store.list_trading_days(start_d, end_d)
        trading_days = [day for day in open_days if day >= trading_d]
        if not trading_days:
            raise ValueError("missing retained calendar")

        dataset_key = "etf_bar_daily" if prep.asset_class == "etf" else "eq_bar_daily"
        member_ids = [m.instrument_id for m in members]
        raw_bars = read_fixture_meta(self.state, f"staged_{dataset_key}")
        if raw_bars is None or raw_bars.is_empty():
            raise ValueError(f"missing retained {dataset_key} coverage")
        bars = raw_bars.filter(
            pl.col("instrument_id").is_in(member_ids)
            & pl.col("trade_date").is_in(open_days)
        )
        if bars.is_empty():
            raise ValueError(
                f"missing retained {dataset_key} coverage for {prep.universe} "
                f"{prep.start}..{prep.end}"
            )
        bars = apply_fixture_overlays(
            self.state, dataset_key, bars, explicit_cols=set()
        )

        self._validate_adjustment_coverage(prep, bars, start_d, end_d)
        if prep.asset_class == "etf":
            self._validate_etf_reference_rules(members, trading_days)
            self._validate_etf_quotes(members, open_days, bars)
        else:
            self._validate_stock_status_and_quotes(members, open_days, bars)

        self._validate_dividends_and_corporate_actions(
            prep, members, bars, start_d, end_d
        )

        if prep.include_fundamentals:
            fin = read_fixture_meta(self.state, "staged_fin_statement_vintages")
            if (
                fin is None
                or fin.is_empty()
                or fin.filter(pl.col("instrument_id").is_in(member_ids)).is_empty()
            ):
                raise ValueError("missing retained income_statement/balance_sheet")

        version_id = publish_staged_history(
            self.state,
            asset_class=prep.asset_class,
            member_ids=member_ids,
            start_d=start_d,
            end_d=end_d,
            open_days=open_days,
        )
        assert DATA_VERSION_PATTERN.match(version_id)
        return version_id

    def _resolve_prepared_members(
        self,
        store: ReferenceStore,
        prep: HistoryPreparation,
        start_d: date,
        end_d: date,
    ) -> list[_PreparedMember]:
        intervals_by_id: dict[int, list[tuple[date, date | None]]] = {}
        pool = SQLitePool(str(self.state / "workstation/workstation.sqlite"))
        client = SQLiteClient(pool)
        try:
            history = UniverseReader(client, DataCache()).get_constituent_history(
                prep.universe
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
            asset_class=prep.asset_class,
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
                f"no {prep.asset_class} constituents available for "
                f"{prep.universe} in {prep.start}..{prep.end}"
            )
        return members

    def _validate_adjustment_coverage(
        self,
        prep: HistoryPreparation,
        bars: pl.DataFrame,
        start_d: date,
        end_d: date,
    ) -> None:
        is_etf = prep.asset_class == "etf"
        adj_dataset = "fund_adj" if is_etf else "adj_factor"
        adj_col = "adj_factor"
        adj_meta = read_fixture_meta(self.state, adj_dataset)
        if adj_meta is None or adj_meta.is_empty():
            raise ValueError(
                f"missing retained {adj_dataset}: {prep.universe} "
                f"{prep.start}..{prep.end}"
            )
        bar_keys = {
            (int(row["instrument_id"]), row["trade_date"])
            for row in bars.select("instrument_id", "trade_date").iter_rows(named=True)
        }
        covered_meta = adj_meta.filter(
            pl.col("trade_date").is_between(start_d, end_d)
            & pl.col(adj_col).is_not_null()
        )
        covered_keys = {
            (int(row["instrument_id"]), row["trade_date"])
            for row in covered_meta.select("instrument_id", "trade_date").iter_rows(
                named=True
            )
        }
        if bar_keys - covered_keys:
            raise ValueError(
                f"missing retained {adj_dataset} coverage for {prep.universe} "
                f"{prep.start}..{prep.end}"
            )
        if bars.filter(pl.col(adj_col).is_null()).height > 0:
            raise ValueError(
                f"missing retained {adj_dataset} values in Lake v2 for {prep.universe}"
            )

    def _validate_etf_reference_rules(
        self,
        members: list[_PreparedMember],
        trading_days: list[date],
    ) -> None:
        ref = read_fixture_meta(self.state, "etf_reference")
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
        self,
        members: list[_PreparedMember],
        open_days: list[date],
        bars: pl.DataFrame,
    ) -> None:
        status_meta = read_fixture_meta(self.state, "stock_status")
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

        periods_meta = read_fixture_meta(self.state, "retained_periods")
        stock_periods: list[tuple[date, date]] = []
        if periods_meta is not None and not periods_meta.is_empty():
            for row in periods_meta.filter(
                pl.col("dataset").is_in(
                    ["stock_daily", "equity_daily", "eq_bar_daily", "eq_bars_daily"]
                )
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
        self,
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
        self,
        *,
        is_etf: bool,
        member_ids: set[int],
        start_d: date,
        end_d: date,
    ) -> set[tuple[int, date]]:
        div_dataset = "etf_dividend_events" if is_etf else "corp_dividend_events"
        div_frame = read_fixture_meta(self.state, div_dataset)
        accounted: set[tuple[int, date]] = set()
        if div_frame is None or div_frame.is_empty():
            return accounted
        scoped = div_frame.filter(pl.col("instrument_id").is_in(list(member_ids)))
        for row in scoped.to_dicts():
            if (
                not is_etf
                and "stage" in row
                and str(row.get("stage") or "").strip() != "实施"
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
                raw_stk = row.get("stock_div_per_share")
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

    def _collect_etf_conversion_events(self) -> set[tuple[int, date]]:
        accounted: set[tuple[int, date]] = set()
        conv_frame = read_fixture_meta(self.state, "etf_share_conversions")
        if conv_frame is None or conv_frame.is_empty():
            return accounted
        for row in conv_frame.to_dicts():
            raw_iid = row.get("instrument_id")
            eff_d = _parse_optional_date(
                row.get("effective_date") or row.get("ex_date")
            )
            if raw_iid is not None and eff_d is not None:
                accounted.add((int(raw_iid), eff_d))
        return accounted

    def _validate_dividends_and_corporate_actions(
        self,
        prep: HistoryPreparation,
        members: list[_PreparedMember],
        bars: pl.DataFrame,
        start_d: date,
        end_d: date,
    ) -> None:
        member_ids = {m.instrument_id for m in members}
        is_etf = prep.asset_class == "etf"
        accounted_events = self._collect_dividend_events(
            is_etf=is_etf,
            member_ids=member_ids,
            start_d=start_d,
            end_d=end_d,
        )
        if is_etf:
            accounted_events |= self._collect_etf_conversion_events()

        adj_col = "adj_factor"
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

    @asynccontextmanager
    async def client(self) -> AsyncGenerator[httpx.AsyncClient]:
        """Yield an ASGI AsyncClient wired to a fresh Dishka container."""
        app = FastAPI()
        container = make_async_app_container()
        setup_dishka(container=container, app=app)
        register_application_routes(app, include_debug=False)
        configure_exception_handlers(app)

        def _tracked_submit(run_id: str) -> None:
            loop = asyncio.get_running_loop()
            fut = loop.run_in_executor(None, execute_workbench_backtest, run_id)
            self._pending_flows.append(fut)

        self._monkeypatch.setattr(
            backtest_run_routes, "submit_backtest_flow", _tracked_submit
        )

        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                headers={"X-Ditto-API-Contract-Version": "v1"},
            ) as async_client:
                yield async_client
        finally:
            try:
                await self.wait_pending()
            finally:
                await container.close()

    async def wait_pending(self) -> None:
        if not self._pending_flows:
            return
        pending, self._pending_flows = self._pending_flows, []
        await asyncio.gather(*pending)

    async def submit_and_wait(
        self,
        client: httpx.AsyncClient,
        payload: dict[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        """POST /api/v1/backtests/runs, await background flow, and assert completed."""
        resp = await client.post(
            "/api/v1/backtests/runs", json=payload, headers=dict(headers or {})
        )
        assert resp.status_code == 202, resp.text
        run_id = str(resp.json()["data"]["run_id"])
        await self.wait_pending()
        status_resp = await client.get(f"/api/v1/backtests/runs/{run_id}")
        assert status_resp.status_code == 200, status_resp.text
        assert status_resp.json()["data"]["status"] == "completed", status_resp.text
        return run_id

    async def participation_rows(
        self,
        client: httpx.AsyncClient,
        run_id: str,
        summary: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        """Read all bounded participation pages and assert identity & count."""
        rows: list[dict[str, Any]] = []
        total = int(summary["rows"])
        identity = str(summary["identity"])
        for offset in range(0, total, 100):
            resp = await client.get(
                f"/api/v1/backtests/runs/{run_id}/participation",
                params={"identity": identity, "offset": offset, "limit": 100},
            )
            assert resp.status_code == 200, resp.text
            page = resp.json()["data"]
            assert page["identity"] == identity
            assert len(page["items"]) <= 100
            rows.extend(page["items"])
        assert len(rows) == total
        return rows


def expect_missing_history_runs_zero(env_strategy: str) -> dict[str, str]:
    """Build query params for verifying zero persisted runs."""
    return {"strategy_id": env_strategy}


def assert_env_isolated() -> None:
    """Guardrail confirming test state never targets production data directories."""
    assert os.environ.get("ENVIRONMENT") == "testing"


_FEES_STOCKS = ((1_002_001, "600000.SH", "SSE"), (1_002_002, "000001.SZ", "SZSE"))
_FEES_PERIODS = (
    ("2014-01-01", "2014-02-28"),
    ("2015-06-01", "2015-09-30"),
    ("2022-03-01", "2022-06-30"),
    ("2023-07-01", "2023-09-30"),
)


def seed_fees_fixture(env: BacktestAsgiEnv) -> None:
    """Seed the shared two-stock fees fixture for fee/dividend tests."""
    for iid, ticker, exchange in _FEES_STOCKS:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="历史费用固定样例",
                exchange=exchange,
                asset_class="stock",
                list_date="2000-01-04",
            ),
        )
    env.create_universe(
        "historical_fees_fixture",
        "历史费用固定样例",
        [
            {
                "instrument_id": iid,
                "effective_from": "2014-01-01",
                "source": "synthetic",
            }
            for iid, _, _ in _FEES_STOCKS
        ],
    )
    holidays = [
        date(2014, 1, 1),
        date(2014, 1, 31),
        date(2022, 4, 4),
        date(2022, 4, 5),
        date(2022, 5, 2),
        date(2022, 5, 3),
        date(2022, 5, 4),
    ]
    for period in _FEES_PERIODS:
        env.retain_empty_dividends(period)
        days = pl.date_range(
            date.fromisoformat(period[0]), date.fromisoformat(period[1]), eager=True
        )
        calendar = pl.DataFrame({"trade_date": days}).with_columns(
            (
                (pl.col("trade_date").dt.weekday() <= 5)
                & ~pl.col("trade_date").is_in(holidays)
            ).alias("is_open")
        )
        env.retain_payload("calendar", calendar, period=period)
        open_days = calendar.filter(pl.col("is_open"))["trade_date"].to_list()
        prices = pl.DataFrame(
            [
                {
                    "source_ticker": ticker,
                    "trade_date": day,
                    "knowledge_date": day + timedelta(days=1),
                    "open": 10.0,
                    "high": 10.0,
                    "low": 10.0,
                    "close": 10.0,
                    "pre_close": 10.0,
                    "volume": 10000000.0,
                    "amount": 1000000.0,
                }
                for ticker in ("600000.SH", "000001.SZ", "000300.SH")
                for day in open_days
            ]
        )
        stocks = prices.filter(pl.col("source_ticker") != "000300.SH")
        env.retain_payload("stock_daily", stocks, period=period)
        env.retain_payload(
            "index_daily",
            prices.filter(pl.col("source_ticker") == "000300.SH"),
            period=period,
        )
        env.retain_payload(
            "adj_factor",
            stocks.select("source_ticker", "trade_date", "knowledge_date").with_columns(
                pl.lit(1.0).alias("adj_factor")
            ),
            period=period,
        )
        env.retain_payload(
            "stock_status",
            stocks.select("source_ticker", "trade_date").with_columns(
                pl.lit(False).alias("is_st"),
                pl.lit(False).alias("is_suspended"),
                pl.lit("L").alias("list_status"),
            ),
            period=period,
        )
        env.retain_payload(
            "stock_limit",
            stocks.select("source_ticker", "trade_date").with_columns(
                pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
            ),
            period=period,
        )
        income = pl.DataFrame(
            [
                {
                    "source_ticker": ticker,
                    "report_date": date(day.year - 1, 9, 30),
                    "knowledge_date": day,
                    "net_profit": 20.0 if (i + j) % 2 else 10.0,
                    "revenue": 100.0,
                    "eps": 1.0,
                }
                for j, (_, ticker, _) in enumerate(_FEES_STOCKS)
                for i, day in enumerate(open_days)
            ]
        )
        env.retain_payload("income_statement", income, period=period)
        env.retain_payload(
            "balance_sheet",
            income.select(
                "source_ticker", "report_date", "knowledge_date"
            ).with_columns(pl.lit(100.0).alias("net_assets")),
            period=period,
        )
    base = env.seed_spec_template("seed_stock_selection_rotation")
    spec: dict[str, Any] = {
        **base,
        "strategy_id": "historical_fees_fixture",
        "name": "历史费用固定样例",
        "universe": "historical_fees_fixture",
        "signal_expressions": ["quality_roe"],
        "signal_weights": [1.0],
    }
    spec["params"] = {**spec["params"], "top_k": 1, "rebalance_freq": "daily"}
    execution: dict[str, Any] = {
        **spec["execution"],
        "frequency": "D",
        "default_order_type": "market",
    }
    execution["cost_model"] = {
        **execution["cost_model"],
        "commission_rate": 0.0003,
        "slippage_bps": 0.0,
    }
    spec["execution"] = execution
    env.create_and_publish_strategy("historical_fees_fixture", "历史费用固定样例", spec)
