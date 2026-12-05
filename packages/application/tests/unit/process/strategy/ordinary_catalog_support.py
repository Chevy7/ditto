"""Complete synthetic inputs for ordinary catalog assembly tests."""

from datetime import date, timedelta
from unittest.mock import MagicMock

import polars as pl
from ditto_data.provider import BarQuery, InstrumentQuery
from ditto_data.services.metadata_service import MetadataService

LISTINGS = {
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
TICKERS = {
    iid: f"{row['ticker']}.{'SZ' if row['exchange'] == 'SZSE' else 'SH'}"
    for iid, row in LISTINGS.items()
}


def make_metadata(asset_class: str = "etf") -> MagicMock:
    metadata = MagicMock(spec=MetadataService)
    metadata.resolve_instrument_id.return_value = 3_000_001
    metadata.get_universe.return_value = [
        iid for iid, record in LISTINGS.items() if record["asset_class"] == asset_class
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
                        "knowledge_date": day,
                        "open": 10.0,
                        "high": 10.0,
                        "low": 10.0,
                        "close": 10.0,
                        "pre_close": 10.0,
                        "volume": 10000.0,
                        "amount": 1000.0,
                        "adj_factor": 1.0,
                        "is_suspended": self.suspended,
                        "is_st": False,
                        "list_status": "L",
                        "limit_up": 11.0,
                        "limit_down": 9.0,
                        "source": "tushare",
                        "source_ticker": ticker,
                        "source_snapshot_id": f"synthetic:{iid}",
                        "adjustment_source_snapshot_id": f"synthetic:adj:{iid}",
                    }
                )
        return pl.DataFrame(rows)

    def get_instruments(self, query: InstrumentQuery) -> pl.DataFrame:
        return pl.DataFrame()

    def get_factor(
        self,
        name: str,
        instruments: tuple[str, ...],
        start: str,
        end: str,
        asof: str | None = None,
    ) -> pl.DataFrame:
        return pl.DataFrame()


def catalog_runtime_builder(
    root,
    *,
    strategy_runtime_builder,
    metadata_service,
    data_provider,
    asset_class="etf",
    universe="cn_etf",
    artifacts=None,
    membership_ends=None,
    execution_start=None,
):
    """Publish synthetic canonical tables for runtime assembly tests."""
    from datetime import UTC, datetime

    from ditto_application.artifact_evidence import ArtifactFileLayout
    from ditto_application.builders.service_factory import BacktestRuntimeBuilder
    from ditto_application.published_history import (
        PublishedHistoryScope,
    )
    from ditto_data.services.canonical_data import (
        CanonicalDataService,
        CanonicalDataset,
        PublicationInputs,
    )
    from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
        StrategyArtifactService,
    )

    assert asset_class in {"stock", "etf"}
    first, last = "2025-09-01", "2026-12-31"
    members = metadata_service.get_universe(universe, asof=first)
    intervals = [
        {
            "instrument_id": iid,
            "effective_from": first,
            "effective_to": (membership_ends or {}).get(iid),
        }
        for iid in members
    ]
    roster = [
        {
            "delist_date": None,
            **metadata_service.instrument.get_instrument(iid),
            **interval,
            "source_ticker": TICKERS[iid],
        }
        for iid, interval in zip(members, intervals, strict=True)
    ]
    frame = data_provider.get_bars(
        BarQuery(
            instruments=tuple(TICKERS.values()),
            start=first,
            end=last,
        )
    ).with_columns(
        pl.col("trade_date").str.to_date(),
        pl.col("knowledge_date").str.to_date(),
        pl.col("instrument_id").cast(pl.Int64),
    )
    market_ids = members or [
        iid for iid, row in LISTINGS.items() if row["asset_class"] == asset_class
    ]
    market = frame.filter(pl.col("instrument_id").is_in(market_ids))
    datasets = {
        f"{asset_class}_daily": CanonicalDataset(
            market, "trade_date", ("instrument_id", "trade_date")
        ),
        f"{asset_class}_execution": CanonicalDataset(
            market.with_columns(
                pl.col("volume") * 100,
                pl.col("amount") * 1000,
                pl.lit(False).alias("is_valuation_only"),
                pl.col("trade_date").alias("valuation_date"),
            ),
            "trade_date",
            ("instrument_id", "trade_date"),
            "execution",
        ),
        "fund_adj" if asset_class == "etf" else "adj_factor": CanonicalDataset(
            market.select(
                "instrument_id",
                "source_ticker",
                "trade_date",
                "knowledge_date",
                "source_snapshot_id",
                "adj_factor",
            ),
            "trade_date",
            ("instrument_id", "trade_date"),
        ),
        "calendar": CanonicalDataset(
            pl.DataFrame(
                {
                    "trade_date": pl.date_range(
                        date.fromisoformat(first), date.fromisoformat(last), eager=True
                    )
                }
            ).with_columns(
                (pl.col("trade_date").dt.weekday() <= 5).alias("is_open"),
                pl.lit("synthetic:calendar").alias("source_snapshot_id"),
            ),
            "trade_date",
            ("trade_date",),
            "calendar",
        ),
    }
    benchmark = frame.filter(pl.col("instrument_id") == 3_000_001)
    if not benchmark.is_empty():
        datasets["index_daily"] = CanonicalDataset(
            benchmark, "trade_date", ("instrument_id", "trade_date")
        )
    if asset_class == "etf":
        declarations = {
            "trading_category": ("equity", "text"),
            "trading_currency": ("CNY", "text"),
            "lot_size": ("100", "count"),
            "tick_size": ("0.001", "price"),
            "settlement_cycle": ("1", "days"),
            "price_limit_pct": ("0.1", "ratio"),
        }
        facts = pl.DataFrame(
            [
                {
                    "instrument_id": row["instrument_id"],
                    "field": field,
                    "value": value,
                    "unit": unit,
                    "effective_from": date(2014, 1, 1),
                    "effective_to": None,
                    "basis": "synthetic",
                    "source_snapshot_id": "synthetic:reference",
                }
                for row in roster
                if row["ticker"] in {"510300", "510500"}
                for field, (value, unit) in declarations.items()
            ]
        )
        datasets["etf_reference"] = CanonicalDataset(
            facts,
            "effective_from",
            ("instrument_id", "field", "effective_from"),
            "execution",
        )
    if not {"limit_up", "limit_down", "is_suspended"}.issubset(market.columns):
        from ditto_application.processes.ingestion.ordinary_market import (
            HistoricalRuleInputs,
            build_ordinary_rules,
            ordinary_market_transform,
        )

        first_price, last_price = (
            str(market["trade_date"].min()),
            str(market["trade_date"].max()),
        )
        calendar = datasets["calendar"].frame
        assert isinstance(calendar, pl.DataFrame)
        reference = datasets["etf_reference"].frame if asset_class == "etf" else None
        assert reference is None or isinstance(reference, pl.DataFrame)
        days = (
            calendar.filter(pl.col("is_open"))["trade_date"].cast(pl.String).to_list()
        )
        rules = build_ordinary_rules(
            metadata_service,
            members,
            asset_class=asset_class,
            commission_rate=0,
            period=(first_price, last_price),
            historical_inputs=HistoricalRuleInputs(
                roster,
                days,
                market if asset_class == "stock" else None,
                reference,
            ),
        )
        execution = ordinary_market_transform(rules, start_date=first_price)(market)
        datasets[f"{asset_class}_execution"] = CanonicalDataset(
            execution.with_columns(
                pl.lit(False).alias("is_valuation_only"),
                pl.col("trade_date").alias("valuation_date"),
            ),
            "trade_date",
            ("instrument_id", "trade_date"),
            "execution",
        )
    if asset_class == "stock":
        dataset = datasets["adj_factor"]
        availability = pl.col("trade_date").cast(
            pl.Datetime("us", "UTC")
        ) + pl.duration(hours=10)
        datasets["adj_factor_versions"] = CanonicalDataset(
            dataset.frame.with_columns(
                availability.alias("observed_at"),
                availability.alias("available_at"),
                pl.lit(1).alias("priority"),
                pl.lit(True).alias("factor_present"),
            ),
            "trade_date",
            ("instrument_id", "trade_date", "source_ticker", "priority", "observed_at"),
        )
    scope = PublishedHistoryScope(
        asset_class="stock" if asset_class == "stock" else "etf",
        source="tushare",
        start=date.fromisoformat(first),
        end=date.fromisoformat(last),
        execution_start=date.fromisoformat(execution_start or first),
        ticker_ids={TICKERS[iid]: iid for iid in [*members, 3_000_001]},
        benchmark_ids={"000300.SH": 3_000_001},
        members=tuple(TICKERS[iid] for iid in members),
        sample_pool=metadata_service.universe.get_universe_detail(universe),
        roster=roster,
        membership_intervals=intervals,
        sources=[
            {"dataset": name, "snapshot_id": identity}
            for name, dataset in datasets.items()
            for identity in (
                dataset.frame.collect()
                if isinstance(dataset.frame, pl.LazyFrame)
                else dataset.frame
            )["source_snapshot_id"].unique()
        ],
        status_coverage={},
        cash_dividends=(),
        share_conversions=(),
    )
    canonical = CanonicalDataService(root / "canonical")
    canonical.publish(
        datasets,
        PublicationInputs(
            scope_key=universe,
            source_observations=tuple(
                sorted(
                    {
                        *frame["source_snapshot_id"],
                        "synthetic:calendar",
                        "synthetic:reference",
                    }
                )
            ),
            source_cutoff=datetime(2026, 11, 17, tzinfo=UTC),
            mapping_hash="a" * 64,
            rules_hash="b" * 64,
            code_hash="c" * 64,
            environment_hash="d" * 64,
            context=scope.model_dump(mode="json"),
            limitations=("synthetic test data",),
        ),
    )
    if artifacts is None:
        artifacts = MagicMock(spec=StrategyArtifactService)
        artifacts.get_artifact.return_value = None
    return BacktestRuntimeBuilder(
        strategy_runtime_builder=strategy_runtime_builder,
        metadata_service=metadata_service,
        canonical_data=canonical,
        artifact_service=artifacts,
        evidence_layout=ArtifactFileLayout(root / "evidence"),
    )
