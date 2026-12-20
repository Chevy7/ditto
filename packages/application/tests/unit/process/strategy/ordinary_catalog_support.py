"""Complete synthetic Lake v2 inputs for ordinary catalog assembly tests."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Literal
from unittest.mock import MagicMock

import polars as pl
from ditto_application.artifact_evidence import ArtifactFileLayout
from ditto_application.builders.service_factory import BacktestRuntimeBuilder
from ditto_data.provider import BarQuery, DataProvider, InstrumentQuery
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.reference import InstrumentMasterRow
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
    write_index_bars,
)

LISTINGS: dict[int, dict[str, object]] = {
    2_000_001: {
        "ticker": "510300",
        "asset_class": "etf",
        "exchange": "SSE",
        "list_date": "2012-05-28",
        "delist_date": None,
    },
    2_000_002: {
        "ticker": "510500",
        "asset_class": "etf",
        "exchange": "SSE",
        "list_date": "2013-03-15",
        "delist_date": None,
    },
    1_000_001: {
        "ticker": "000001",
        "asset_class": "stock",
        "exchange": "SZSE",
        "list_date": "1991-04-03",
        "delist_date": None,
    },
    3_000_001: {
        "ticker": "000300",
        "asset_class": "index",
        "exchange": "SSE",
        "list_date": "2005-04-08",
        "delist_date": None,
    },
}
TICKERS: dict[int, str] = {
    iid: f"{row['ticker']}.{'SZ' if row['exchange'] == 'SZSE' else 'SH'}"
    for iid, row in LISTINGS.items()
}


def make_metadata(asset_class: str = "etf") -> MagicMock:
    metadata = MagicMock(spec=MetadataService)
    metadata.resolve_instrument_id.return_value = 3_000_001
    metadata.get_universe.return_value = [
        iid for iid, record in LISTINGS.items() if record["asset_class"] == asset_class
    ]
    metadata.universe.get_constituent_instrument_ids.side_effect = (
        lambda universe_id, asof=None: metadata.get_universe(universe_id, asof=asof)
    )
    metadata.universe.get_constituent_history.side_effect = lambda universe_id: [
        {
            "instrument_id": iid,
            "effective_from": "2010-01-01",
            "effective_to": None,
        }
        for iid in metadata.get_universe(universe_id, asof=None)
    ]
    metadata.instrument.get_instrument.side_effect = LISTINGS.get
    metadata.instrument.get_source_ticker.side_effect = lambda iid, *_: TICKERS.get(iid)
    metadata.universe.get_universe_detail.return_value = {
        "universe_id": "synthetic",
        "name": "Synthetic",
        "description": "Synthetic inputs",
        "source_ref": "synthetic:catalog",
    }
    return metadata


class CatalogProvider:
    def __init__(self) -> None:
        self.missing: set[tuple[int, str]] = set()
        self.suspended = False
        self.missing_before: str | None = None

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        day, stop = date.fromisoformat(start), date.fromisoformat(end)
        days = []
        while day <= stop:
            if day.weekday() < 5:
                days.append(day.isoformat())
            day += timedelta(days=1)
        return pl.DataFrame({"trade_date": days}, schema={"trade_date": pl.String})

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        rows = []
        for iid, ticker in TICKERS.items():
            if ticker not in query.instruments:
                continue
            for day in self.get_schedule(query.start, query.end)["trade_date"]:
                if self.missing_before is not None and day < self.missing_before:
                    continue
                if (iid, "all") in self.missing or (iid, day) in self.missing:
                    continue
                rows.append(
                    {
                        "instrument_id": iid,
                        "trade_date": day,
                        "open": 10.0,
                        "high": 10.0,
                        "low": 10.0,
                        "close": 10.0,
                        "pre_close": 10.0,
                        "volume": 0.0 if self.suspended else 1_000_000.0,
                        "amount": 0.0 if self.suspended else 10_000_000.0,
                        "adj_factor": 1.0,
                        "is_suspended": self.suspended,
                        "is_st": False,
                        "up_limit": 11.0,
                        "down_limit": 9.0,
                        "ts_code": ticker,
                        "source": "tushare",
                    }
                )
        return pl.DataFrame(rows)

    def get_instruments(self, query: InstrumentQuery) -> pl.DataFrame:
        del query
        return pl.DataFrame()

    def get_factor(
        self,
        name: str,
        instruments: tuple[str, ...],
        start: str,
        end: str,
        asof: str | None = None,
    ) -> pl.DataFrame:
        del name, instruments, start, end, asof
        return pl.DataFrame()


def _seed_lake_from_provider(
    root: Path,
    *,
    metadata_service,
    data_provider: CatalogProvider | DataProvider,
    asset_class: str = "etf",
    universe: str = "cn_etf",
    membership_ends: dict[int, str | None] | None = None,
):
    fx = build_lake_fixture(root, name="lake_v2_catalog")
    first, last = "2025-09-01", "2026-12-31"
    seed_weekday_calendar(
        fx.reference_store, date.fromisoformat(first), date.fromisoformat(last)
    )

    members = list(metadata_service.get_universe(universe, asof=first))
    master_rows: list[InstrumentMasterRow] = []
    for iid in sorted({*members, 3_000_001}):
        info = (
            LISTINGS.get(iid) or metadata_service.instrument.get_instrument(iid) or {}
        )
        raw_ticker = str(info.get("ticker", f"{iid % 1_000_000:06d}"))
        raw_ex = str(info.get("exchange", "SSE"))
        ex = "SZSE" if raw_ex in {"SZSE", "XSHE"} else "SSE"
        ts_code = TICKERS.get(iid, f"{raw_ticker}.{'SZ' if ex == 'SZSE' else 'SH'}")
        raw_asset = str(info.get("asset_class", asset_class))
        cls: Literal["stock", "etf", "index"] = (
            "index"
            if raw_asset == "index"
            else "etf"
            if raw_asset == "etf"
            else "stock"
        )
        list_raw = info.get("list_date")
        delist_raw = (membership_ends or {}).get(iid) or info.get("delist_date")
        master_rows.append(
            InstrumentMasterRow(
                instrument_id=iid,
                ts_code=ts_code,
                ticker=raw_ticker,
                name=f"Synthetic {raw_ticker}",
                asset_class=cls,
                exchange=ex,
                list_date=date.fromisoformat(str(list_raw))
                if list_raw
                else date(2010, 1, 1),
                delist_date=date.fromisoformat(str(delist_raw)) if delist_raw else None,
                is_active=delist_raw is None,
                etf_category="broad_index" if cls == "etf" else None,
                settlement_cycle=1 if cls == "etf" else None,
                price_limit_rate=0.10 if cls == "etf" else None,
            )
        )
    fx.reference_store.upsert_instruments(master_rows)

    frame = data_provider.get_bars(
        BarQuery(instruments=tuple(TICKERS.values()), start=first, end=last)
    )
    if not frame.is_empty():
        frame = frame.with_columns(
            pl.col("trade_date").str.to_date(),
            pl.col("instrument_id").cast(pl.Int64),
        )
        market_ids = members or [
            iid for iid, row in LISTINGS.items() if row["asset_class"] == asset_class
        ]
        market = frame.filter(pl.col("instrument_id").is_in(market_ids))
        if not market.is_empty():
            if asset_class == "etf":
                etf_df = market.rename({"adj_factor": "fund_adj"}).drop(
                    [
                        c
                        for c in ("up_limit", "down_limit", "is_st", "is_suspended")
                        if c in market.columns
                    ]
                )
                write_etf_bars(fx.writer, etf_df)
            else:
                write_equity_bars(fx.writer, market)
        benchmark = frame.filter(pl.col("instrument_id") == 3_000_001)
        if not benchmark.is_empty():
            idx_df = benchmark.select(
                pl.col("ts_code").alias("index_code"),
                "trade_date",
                pl.lit("CN").alias("market"),
                "open",
                "high",
                "low",
                "close",
                "pre_close",
                "volume",
                "amount",
            )
            write_index_bars(fx.writer, idx_df)
    return fx


def catalog_runtime_builder(
    root: Path,
    *,
    strategy_runtime_builder,
    metadata_service,
    data_provider: CatalogProvider | DataProvider,
    asset_class: str = "etf",
    universe: str = "cn_etf",
    artifacts=None,
    membership_ends: dict[int, str | None] | None = None,
    execution_start: str | None = None,
) -> BacktestRuntimeBuilder:
    """Publish synthetic Lake v2 tables for runtime assembly tests."""
    _ = execution_start
    fx = _seed_lake_from_provider(
        root,
        metadata_service=metadata_service,
        data_provider=data_provider,
        asset_class=asset_class,
        universe=universe,
        membership_ends=membership_ends,
    )
    if artifacts is None:
        artifacts = MagicMock(spec=StrategyArtifactService)
        artifacts.get_artifact.return_value = None
    return BacktestRuntimeBuilder(
        strategy_runtime_builder=strategy_runtime_builder,
        metadata_service=metadata_service,
        lake_market=fx.lake_market,
        artifact_service=artifacts,
        evidence_layout=ArtifactFileLayout(root / "evidence"),
    )
