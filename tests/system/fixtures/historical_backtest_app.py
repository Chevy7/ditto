"""Ordinary historical request over synthetic 2014 facts seeded in Lake v2.

Production app, API, snapshot verifier, catalog builder and engine are unchanged.
Only this isolated fixture can install the missing adjustment payload.
"""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Literal

import polars as pl
from ditto_application.exceptions import AppError
from ditto_apps.registry.container import make_app_container
from ditto_data.models.metadata import InstrumentRegistration
from ditto_data.state.universe_store import UniverseWriter
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from ditto_strategy.governance.service import GovernanceService
from ditto_strategy.storage.sqlite.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from fastapi import HTTPException
from pydantic import BaseModel, Field

from tests.system.fixtures._lake_v2_seed import (
    default_etf_reference_rows,
    lake_version_id,
    register_fixture_instrument,
    write_fixture_dataset,
)
from tests.system.fixtures.backtest_nav_app import app

_state = Path(os.environ["DITTO_STATE_ROOT"])
if os.environ.get(
    "DITTO_ENVIRONMENT"
) != "testing" or not _state.resolve().is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("historical fixture requires isolated testing state")


class HistoryPreparationRequest(BaseModel):
    """Fixture-only preparation payload matching Playwright ``published-history.ts``."""

    universe: str
    asset_class: Literal["stock", "etf"]
    start: str
    trading_from: str
    end: str
    benchmark: dict[str, int] = Field(default_factory=dict)
    include_fundamentals: bool = False


def retain_history_payload(
    dataset: str,
    frame: pl.DataFrame,
    *,
    period: tuple[str, str] = ("2014-01-01", "2014-12-31"),
    source: str = "tushare",
    factor_observation_time: time = time(hour=9),
) -> None:
    """Write a synthetic historical payload into Lake v2 isolated state."""
    _ = (period, source, factor_observation_time)
    if (
        dataset in {"income_statement", "balance_sheet"}
        and "knowledge_date" in frame.columns
    ):
        frame = frame.with_columns(
            (pl.col("knowledge_date") - pl.duration(days=1)).alias("knowledge_date")
        )
    write_fixture_dataset(_state, dataset, frame)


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
    """Return the Lake v2 dataset generation id covering ``request``."""
    try:
        dataset_key = "etf_daily" if request.asset_class == "etf" else "equity_daily"
        return {"data_version_id": lake_version_id(_state, dataset_key)}
    except (AppError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
