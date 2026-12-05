"""Publish ETF chart inputs for the entire registered ETF market."""

from contextlib import ExitStack
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from uuid import uuid4
from zoneinfo import ZoneInfo

import orjson
import polars as pl
from ditto_data.catalog.dataset_spec import ETF_DAILY_MARKET_CLASSIFIED_DATES
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.market_status import etf_quote_history, invalid_quote
from ditto_data.services.metadata.instrument import SecurityQuery
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.identity import InstrumentId

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.frozen_history import (
    FreezeScratchLayout,
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_application.processes.ingestion.workstation_baseline import (
    WorkstationBaselineService,
)
from ditto_application.published_history import (
    ETF_CHART_SCOPE,
    FUND_FACTOR_VERSIONS,
    visible_daily_facts,
    visible_stock_factor_versions,
)
from ditto_application.settings import ResearchExecutionSettings

_EARLIEST = "2014-01-01"
_TICK_ROUNDING_TOLERANCE = 1e-7
_LIMITS_ORIGIN = "rqalpha"
_LIMIT_COLUMNS = (
    "instrument_id",
    "source_ticker",
    "trade_date",
    "knowledge_date",
    "up_limit",
    "down_limit",
)
_SHANGHAI = ZoneInfo("Asia/Shanghai")


class PrepareEtfChartHistory:
    """Publish market-wide quotes, factors, and independently qualified limits."""

    def __init__(
        self,
        snapshots: SnapshotReadService,
        metadata: MetadataService,
        canonical: CanonicalDataService,
        implementation: ResearchExecutionSettings,
        scratch: FreezeScratchLayout,
        workstation: WorkstationBaselineService,
    ) -> None:
        self._snapshots = snapshots
        self._metadata = metadata
        self._canonical = canonical
        self._implementation = implementation
        self._scratch = scratch
        self._workstation = workstation

    def run(self, through: date) -> str:
        """Prepare one all-market binding through the requested closed session."""
        close = datetime.combine(through, time(15), _SHANGHAI)
        if close > datetime.now(UTC):
            raise AppProcessError("ETF chart publication requires a closed date")
        scratch = self._scratch.run_dir(f"etf-charts-{uuid4()}")
        with ExitStack() as resources, self._canonical.publication_batch():

            def build() -> (
                tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication
            ):
                provider = FrozenHistoryProvider(
                    self._snapshots, frozen_at=datetime.now(UTC), scratch_root=scratch
                )
                resources.callback(provider.release)
                return self._build(provider, through)

            version_id = self._canonical.publish_from(build)
            self._workstation.advance({ETF_CHART_SCOPE: version_id}, day=through)
            return version_id

    def _build(
        self, provider: FrozenHistoryProvider, through: date
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication:
        previous = self._canonical.current_for_preparation(ETF_CHART_SCOPE)
        if previous is not None and str(previous.manifest.inputs.context["end"]) > str(
            through
        ):
            raise AppProcessError(
                "ETF chart publication cannot move the active date back"
            )
        universe = self._metadata.instrument.find_securities(
            SecurityQuery(asset_class="etf", is_active=None)
        )
        aliases = self._metadata.instrument.get_ticker_aliases(
            universe["instrument_id"].to_list(), source="tushare"
        )
        tickers = {ticker: InstrumentId(iid) for ticker, iid, main in aliases if main}
        alternate = {
            ticker: InstrumentId(iid)
            for ticker, iid, main in aliases
            if not main and ticker not in tickers
        }
        if set(tickers.values()) != set(universe["instrument_id"]):
            raise AppProcessError("ETF chart market has unbound instrument identities")
        calendar_end = (through + timedelta(days=31)).isoformat()
        mapping_hash = sha256(orjson.dumps(sorted(aliases))).hexdigest()
        code_hash = sha256(self._implementation.code_version.encode()).hexdigest()
        environment = self._implementation.environment_lock_hash
        rules = sha256(
            b"etf-chart-observed-quotes-factors-and-native-limits/v4"
        ).hexdigest()
        identity = sha256(
            orjson.dumps([ETF_CHART_SCOPE, mapping_hash, code_hash, environment, rules])
        ).hexdigest()
        inventory = provider.pin_preparation_sources(
            identity, self._canonical, previous
        )
        preparation_hash = sha256(
            orjson.dumps([_EARLIEST, str(through), calendar_end, inventory])
        ).hexdigest()
        cached = self._canonical.find_prepared(ETF_CHART_SCOPE, preparation_hash)
        if cached is not None:
            return cached
        provider.freeze(
            HistoryFreezeRequest(
                ticker_ids=tickers,
                asset_class="etf",
                start=_EARLIEST,
                end=through.isoformat(),
                calendar_end=calendar_end,
                alias_ticker_ids=alternate,
                primary_tickers=frozenset(tickers),
                charts_only=True,
            )
        )
        if provider.get_schedule(str(through), str(through)).is_empty():
            raise AppProcessError(
                "ETF chart publication end is outside the open sessions"
            )
        datasets, inputs = provider.publication(
            PublicationInputs(
                scope_key=ETF_CHART_SCOPE,
                source_observations=tuple(
                    sorted({str(row["snapshot_id"]) for row in provider.sources})
                ),
                source_cutoff=provider.frozen_at,
                mapping_hash=mapping_hash,
                rules_hash=rules,
                code_hash=code_hash,
                environment_hash=environment,
                limitations=(
                    "ETF chart bars require observed OHLC and a visible factor "
                    + "for adjustment. Carried closes without a quote remain "
                    + "in the source receipt.",
                    "Historical ETF native limits carry the completed receipt time. "
                    + "Execution eligibility is checked in its execution scope.",
                ),
                preparation_hash=preparation_hash,
            ),
            start=_EARLIEST,
            end=through.isoformat(),
            execution=None,
        )
        quotes = self._require_closed_market(datasets, through, provider.frozen_at)
        limit_sources = self._qualify_native_limits(
            datasets, quotes, provider.frozen_at
        )
        return datasets, inputs.model_copy(
            update={
                "source_observations": tuple(
                    sorted(set(inputs.source_observations) | limit_sources)
                ),
            }
        )

    def _qualify_native_limits(
        self,
        datasets: dict[str, CanonicalDataset],
        quotes: pl.DataFrame,
        cutoff: datetime,
    ) -> set[str]:
        """Publish priced market bounds with completion time and native provenance."""
        primary = datasets.pop("etf_limit", None)
        frames = [] if primary is None else [primary.frame.lazy()]
        archived = self._archived_limits(cutoff)
        if archived is not None:
            frames.append(archived)
        if not frames:
            return set()
        keys = ["instrument_id", "trade_date"]
        priced = quotes.filter(pl.col("volume") > 0).select(
            *keys, "source_ticker", "high", "low"
        )
        candidates = (
            pl.concat(frames, how="diagonal_relaxed")
            .collect()
            .join(priced, on=[*keys, "source_ticker"], how="inner", validate="m:1")
            .filter(
                pl.col("up_limit").is_finite(),
                pl.col("down_limit").is_finite(),
                pl.col("down_limit") > 0,
                pl.col("up_limit") > pl.col("down_limit"),
                pl.all_horizontal(
                    ((pl.col(name) * 1000).round() - pl.col(name) * 1000).abs()
                    < _TICK_ROUNDING_TOLERANCE
                    for name in ("up_limit", "down_limit")
                ),
                pl.col("high") <= pl.col("up_limit") + 1e-9,
                pl.col("low") >= pl.col("down_limit") - 1e-9,
            )
        )
        if candidates.is_empty():
            return set()
        clocks = self._receipt_clocks(candidates, cutoff)
        selected = (
            candidates.drop("high", "low")
            .join(
                clocks,
                on="source_snapshot_id",
                how="inner",
                validate="m:1",
            )
            .sort(
                pl.col("source").eq("tushare"),
                "available_at",
                "source_snapshot_id",
                descending=True,
            )
            .unique(keys, keep="first")
        )
        datasets["etf_limit"] = CanonicalDataset(selected, "trade_date", tuple(keys))
        return set(selected["source_snapshot_id"])

    def _archived_limits(self, cutoff: datetime) -> pl.LazyFrame | None:
        """Read completed archival limits, preserving their actual observation clock."""
        receipts = tuple(
            snapshot
            for snapshot in self._snapshots.list_snapshots(
                dataset_id="etf_limit", source=_LIMITS_ORIGIN
            )
            if snapshot.created_at <= cutoff
            and snapshot.payload_retained
            and not snapshot.research_withdrawn
        )
        complete = self._snapshots.completion_times(receipts, cutoff)
        frames = [
            self._snapshots.read(item.snapshot_id, completed_before=cutoff)
            .frame.lazy()
            .select(_LIMIT_COLUMNS)
            .with_columns(
                pl.lit(item.source).alias("source"),
                pl.lit(item.snapshot_id).alias("source_snapshot_id"),
            )
            for item in receipts
            if item.snapshot_id in complete
        ]
        return pl.concat(frames) if frames else None

    def _receipt_clocks(self, rows: pl.DataFrame, cutoff: datetime) -> pl.DataFrame:
        ids = set(rows["source_snapshot_id"])
        receipts: list[ProviderSnapshot] = [
            item
            for item in self._snapshots.list_snapshots(dataset_id="etf_limit")
            if item.snapshot_id in ids
        ]
        completed = self._snapshots.completion_times(receipts, cutoff)
        if completed.keys() != ids:
            raise AppProcessError(
                "ETF limit publication lacks completed receipt clocks"
            )
        return pl.DataFrame(
            {
                "source_snapshot_id": [item.snapshot_id for item in receipts],
                "available_at": [
                    max(item.created_at, completed[item.snapshot_id]).astimezone(UTC)
                    for item in receipts
                ],
            }
        )

    def _require_closed_market(
        self, datasets: dict[str, CanonicalDataset], through: date, cutoff: datetime
    ) -> pl.DataFrame:
        latest = pl.col("trade_date") == through
        raw_quotes = datasets["etf_daily"].frame
        if isinstance(raw_quotes, pl.LazyFrame):
            raw_quotes = raw_quotes.collect()
        invalid = raw_quotes.filter(invalid_quote())
        if invalid.height:
            raise AppProcessError(
                "ETF chart history has invalid price or activity: "
                + invalid.select("source_ticker", "trade_date").head(5).write_json()
            )
        quotes = visible_daily_facts(raw_quotes, cutoff)
        latest_quotes = quotes.filter(latest)
        sources = latest_quotes["source_snapshot_id"].unique()
        if len(sources) != 1:
            raise AppProcessError(
                "ETF chart end requires one complete market quote receipt"
            )
        receipt = self._snapshots.read(
            sources.item(), completed_before=cutoff, row_filter=latest
        )
        classified_days = dict(receipt.snapshot.response_metadata).get(
            ETF_DAILY_MARKET_CLASSIFIED_DATES, ""
        )
        receipt_quotes = etf_quote_history(receipt.frame)
        if (
            not receipt.snapshot.market_wide
            or through.isoformat() not in classified_days.split(",")
            or latest_quotes.height != receipt_quotes.height
            or set(latest_quotes["source_ticker"])
            != set(receipt_quotes["source_ticker"])
        ):
            raise AppProcessError(
                "ETF chart end differs from the classified market scope"
            )
        raw_factors = datasets[FUND_FACTOR_VERSIONS].frame
        if isinstance(raw_factors, pl.LazyFrame):
            raw_factors = raw_factors.collect()
        factors = visible_stock_factor_versions(
            raw_factors,
            knowledge_date=cutoff.astimezone(_SHANGHAI).date(),
            publication_cutoff=cutoff,
            inclusive=True,
        ).filter(pl.col("adj_factor").is_finite(), pl.col("adj_factor") > 0)
        missing = quotes.join(
            factors.select("instrument_id"), on="instrument_id", how="anti"
        )
        if not missing.is_empty():
            raise AppProcessError(
                f"ETF chart history has {missing.height} unqualified factors: "
                + missing.select("source_ticker", "trade_date").head(5).write_json()
            )
        return quotes
