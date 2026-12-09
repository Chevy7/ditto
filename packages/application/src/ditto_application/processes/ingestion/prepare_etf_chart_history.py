"""Publish ETF chart inputs for the entire registered ETF market."""

from contextlib import ExitStack
from dataclasses import replace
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
from pydantic import JsonValue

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
    ETF_BASIC_DATASET,
    ETF_CHART_SCOPE,
    require_daily_identity,
)
from ditto_application.queries.published_etf_listings import read_etf_listings
from ditto_application.settings import ResearchExecutionSettings

_EARLIEST = "2014-01-01"
_TICK_ROUNDING_TOLERANCE = 1e-7
_LIMITS_ORIGIN = "rqalpha"
_QUOTES_ORIGIN = "sse"
_SESSION_KEYS = ("instrument_id", "trade_date")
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

    def published_through(self) -> date | None:
        """Latest session the active chart covers, its native limits included."""
        return self._covered_through(
            self._canonical.current_for_preparation(ETF_CHART_SCOPE)
        )

    @staticmethod
    def _covered_through(
        publication: BoundPublication | None,
    ) -> date | None:
        if publication is None:
            return None
        end = date.fromisoformat(str(publication.manifest.inputs.context["end"]))
        # Limits are optional when publishing, and the overnight repair can
        # fetch the end session's limits after the evening publication.
        limits = publication.manifest.datasets.get("etf_limit")
        if limits is None or max(item.end for item in limits.files) < end:
            return None
        return end

    def _build(
        self, provider: FrozenHistoryProvider, through: date
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication:
        previous = self._canonical.current_for_preparation(ETF_CHART_SCOPE)
        active = self._covered_through(previous)
        if active is not None and active > through:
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
        roster = self._canonical.current_for_preparation(ETF_BASIC_DATASET)
        mapping_hash = sha256(
            orjson.dumps([sorted(aliases), roster.version_id if roster else None])
        ).hexdigest()
        code_hash = sha256(self._implementation.code_version.encode()).hexdigest()
        environment = self._implementation.environment_lock_hash
        rules = sha256(
            b"etf-chart-observed-quotes-factors-and-native-limits/v6"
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
        quote_sources = self._merge_archived_quotes(
            datasets, universe, roster, through, provider.frozen_at
        )
        quotes = self._require_closed_market(datasets, through, provider.frozen_at)
        limit_sources = self._qualify_native_limits(
            datasets, quotes, provider.frozen_at
        )
        sources = inputs.context.get("sources")
        if not isinstance(sources, list):
            raise AppProcessError("ETF chart publication lacks source evidence")
        return datasets, inputs.model_copy(
            update={
                "source_observations": tuple(
                    sorted(
                        set(inputs.source_observations)
                        | limit_sources
                        | {str(item["snapshot_id"]) for item in quote_sources}
                    )
                ),
                "context": {
                    **inputs.context,
                    "sources": [*sources, *quote_sources],
                },
            }
        )

    def _archived_quote_inputs(
        self,
        through: date,
        cutoff: datetime,
    ) -> tuple[list[pl.LazyFrame], dict[str, dict[str, JsonValue]]]:
        """Verify the exact ticker and window of each historical quote receipt."""
        frames: list[pl.LazyFrame] = []
        sources: dict[str, dict[str, JsonValue]] = {}
        for snapshot, completed in self._completed_archives(
            "etf_daily", _QUOTES_ORIGIN, cutoff
        ):
            if snapshot.request_start >= through.isoformat():
                continue
            scope = snapshot.source_ticker_scope
            if len(scope) != 1:
                raise AppProcessError("exchange ETF quote requires one retained ticker")
            (ticker,) = scope
            identity = snapshot.snapshot_id
            data = self._snapshots.read(identity, completed_before=cutoff).frame
            if (
                data.filter(
                    (pl.col("source_ticker") == ticker)
                    & pl.col("trade_date").is_between(
                        date.fromisoformat(snapshot.request_start),
                        date.fromisoformat(snapshot.request_end),
                    )
                ).height
                != data.height
            ):
                raise AppProcessError(
                    "exchange ETF quote is outside its retained scope"
                )
            available = max(snapshot.created_at, completed).astimezone(UTC)
            sources[identity] = {
                "dataset": "etf_daily",
                "source": snapshot.source,
                "snapshot_id": identity,
                "received_at": available.isoformat(),
                "verified": True,
            }
            frames.append(
                data.lazy().with_columns(
                    pl.lit(available).alias("available_at"),
                    pl.lit(identity).alias("source_snapshot_id"),
                    pl.lit(snapshot.source).alias("source"),
                )
            )
        return frames, sources

    def _merge_archived_quotes(
        self,
        datasets: dict[str, CanonicalDataset],
        universe: pl.DataFrame,
        roster: BoundPublication | None,
        through: date,
        cutoff: datetime,
    ) -> list[dict[str, JsonValue]]:
        """Fill historical gaps with completed exchange quotes and listed identities."""
        frames, sources = self._archived_quote_inputs(through, cutoff)
        if not frames:
            return []
        if roster is None:
            raise AppProcessError("exchange ETF quotes require a published roster")
        facts = read_etf_listings(self._canonical, roster, cutoff=cutoff)
        if facts.is_empty():
            raise AppProcessError("exchange ETF quotes lack a visible roster")
        original = datasets["etf_daily"]
        primary = original.frame.lazy()
        open_days = datasets["calendar"].frame.lazy().filter(pl.col("is_open"))
        listed = (
            universe.lazy()
            .select("instrument_id", "source_ticker", pl.col("list_date").cast(pl.Date))
            .join(
                facts.lazy().select(
                    "source_ticker", "list_date", "list_status", "delist_date"
                ),
                on=("source_ticker", "list_date"),
                validate="m:1",
            )
        )
        supplement = (
            pl.concat(frames)
            .filter(
                pl.col("trade_date").is_between(
                    date.fromisoformat(_EARLIEST), through, closed="left"
                ),
                (pl.col("volume") > 0) & (pl.col("amount") > 0),
                ~invalid_quote(),
            )
            .join(open_days.select("trade_date"), on="trade_date", how="semi")
            .join(listed, on=("instrument_id", "source_ticker"), validate="m:1")
            .filter(
                pl.col("list_date") <= pl.col("trade_date"),
                (pl.col("list_status") == "L")
                | (pl.col("trade_date") < pl.col("delist_date")),
            )
            .drop("list_date", "list_status", "delist_date")
            .join(primary.select(_SESSION_KEYS), on=_SESSION_KEYS, how="anti")
            .filter(
                pl.col("available_at")
                == pl.col("available_at").max().over(*_SESSION_KEYS)
            )
            .collect()
        )
        if supplement.is_empty():
            return []
        if supplement.select(_SESSION_KEYS).is_duplicated().any():
            raise AppProcessError("exchange ETF history has tied quote revisions")
        if "available_at" not in primary.collect_schema():
            primary = primary.with_columns(
                pl.lit(None, dtype=pl.Datetime(time_zone="UTC")).alias("available_at")
            )
        archive = supplement.lazy().match_to_schema(
            primary.collect_schema(), missing_columns="insert", extra_columns="ignore"
        )
        datasets["etf_daily"] = replace(
            original,
            frame=pl.concat([primary, archive]),
            source_publication_id=None,
        )
        return [
            {
                "dataset": ETF_BASIC_DATASET,
                "snapshot_id": facts["source_snapshot_id"][0],
                "source": "tushare",
                "received_at": facts["available_at"][0].isoformat(),
                "verified": True,
            },
            *(sources[key] for key in sorted(set(supplement["source_snapshot_id"]))),
        ]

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
        frames = [
            self._snapshots.read(item.snapshot_id, completed_before=cutoff)
            .frame.lazy()
            .select(_LIMIT_COLUMNS)
            .with_columns(
                pl.lit(item.source).alias("source"),
                pl.lit(item.snapshot_id).alias("source_snapshot_id"),
            )
            for item, _ in self._completed_archives("etf_limit", _LIMITS_ORIGIN, cutoff)
        ]
        return pl.concat(frames) if frames else None

    def _completed_archives(
        self, dataset: str, source: str, cutoff: datetime
    ) -> tuple[tuple[ProviderSnapshot, datetime], ...]:
        """Pin only retained archive snapshots completed by the preparation cutoff."""
        receipts = tuple(
            snapshot
            for snapshot in self._snapshots.list_snapshots(
                dataset_id=dataset, source=source
            )
            if snapshot.created_at <= cutoff
            and snapshot.payload_retained
            and not snapshot.research_withdrawn
        )
        complete = self._snapshots.completion_times(receipts, cutoff)
        return tuple(
            (item, complete[item.snapshot_id])
            for item in receipts
            if item.snapshot_id in complete
        )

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
        """Require one classified receipt at the end and a factor for every bar."""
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
        require_daily_identity(raw_quotes)
        # The end session is received the evening it closes but stamped with the
        # next day's knowledge date. Readers apply that date; completeness is
        # judged on the receipt, so the chart can be published that evening.
        latest_quotes = raw_quotes.filter(latest)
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
        raw_factors = datasets["fund_adj"].frame
        if isinstance(raw_factors, pl.LazyFrame):
            raw_factors = raw_factors.collect()
        factors = raw_factors.filter(
            pl.col("adj_factor").is_finite(), pl.col("adj_factor") > 0
        )
        missing = raw_quotes.join(
            factors.select(_SESSION_KEYS), on=_SESSION_KEYS, how="anti"
        )
        if not missing.is_empty():
            raise AppProcessError(
                f"ETF chart history has {missing.height} unqualified factors: "
                + missing.select("source_ticker", "trade_date").head(5).write_json()
            )
        return raw_quotes
