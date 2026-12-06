"""Retained SQLite/Parquet -> published inputs -> real trades -> restarted replay."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from unittest.mock import MagicMock

import orjson
import polars as pl
import pytest
from ditto_application.artifact_evidence import ArtifactFileLayout
from ditto_application.builders.service_factory import BacktestRuntimeBuilder
from ditto_application.commands.backtest import BacktestRunCommand, BacktestRunHandler
from ditto_application.exceptions import AppBuilderError, AppCommandError
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
    BacktestService,
    BacktestServiceOptions,
)
from ditto_application.processes.execution.factor_bridge import FactorBridge
from ditto_application.processes.execution.prepare_strategy_inputs import (
    PrepareStrategyInputs,
)
from ditto_application.processes.ingestion.advance_history import AdvanceAShareHistory
from ditto_application.processes.ingestion.frozen_history import (
    FreezeScratchLayout,
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_application.processes.ingestion.prepare_history import (
    HistoryPreparationRequest,
    PrepareCanonicalHistory,
)
from ditto_application.published_history import BacktestPublicationRequest
from ditto_application.queries.backtest import BacktestHistoricalCoverageQuery
from ditto_application.settings import ResearchExecutionSettings
from ditto_backtest.data_feed import (
    FeedInputRequirements,
    ProviderBackedDataFeed,
    SnapshotProviders,
)
from ditto_backtest.participation import apply_market_participation, daily_participation
from ditto_backtest.statistics import BacktestReport
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import (
    ProviderSnapshot,
    ProviderSnapshotDraft,
    request_parameters_hash,
)
from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleStatus,
)
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_data.provider import BarQuery
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.paid_rights import RetainedPaidRightsSnapshot
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.specs import ExecutionSpec
from ditto_strategy.storage.sqlite.services.backtest_artifact_reader import (
    BacktestArtifactReader,
)
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from packages.application.tests.unit.process.strategy import (
    test_backtest_runtime_builder_unit as runtime_support,
)
from packages.application.tests.unit.process.strategy.ordinary_catalog_support import (
    make_metadata,
)

_RECEIPT = datetime(2026, 11, 1, tzinfo=UTC)


class _HoldHalf:
    def __init__(self, on_process=None):
        self.on_process = on_process

    def process(self, frame, context):
        if self.on_process is not None:
            callback, self.on_process = self.on_process, None
            callback()
        return frame.with_columns(pl.lit(0.5).alias("weight"))


def _retain(client, root, frames, *, receipt=_RECEIPT, window=None, complete_at=None):
    # Default 2014 fixtures include real-time factor evidence as well as the
    # later bulk response. Explicitly dated receipts use only the supplied time.
    if (
        window is None
        and receipt == _RECEIPT
        and (factors := frames.get("adj_factor")) is not None
    ):
        for (day,), daily in factors.group_by("trade_date"):
            _retain(
                client,
                root,
                {"adj_factor": daily},
                receipt=datetime(day.year, day.month, day.day, 10, tzinfo=UTC),
                window=(day.isoformat(), day.isoformat()),
            )
    snapshots = SQLiteProviderSnapshotStore(client, now=lambda: receipt)
    lifecycle = SQLitePartitionLifecycleStore(client)
    payloads = FilesystemProviderPayloadStore(root)
    for dataset, frame in frames.items():
        artifact = (
            payloads.retain_payload(dataset_id=dataset, source="tushare", payload=frame)
            if frame is not None
            else None
        )
        checksum = (
            artifact.checksum if artifact is not None else "empty:sha256:" + "0" * 64
        )
        first, last = window or (
            "1991-04-03" if dataset == "dividend" else "2014-09-01",
            "2014-11-30",
        )
        snapshot = ProviderSnapshot.create(
            ProviderSnapshotDraft(
                dataset_id=dataset,
                source="tushare",
                request_start=first,
                request_end=last,
                schema_version="test.v1",
                checksum=checksum,
                canonical_asset=DataAssetRef(dataset_id=dataset, namespace="market"),
                request_parameters_hash=(
                    request_parameters_hash(dataset, "tushare", first, last, None)
                    if artifact is None
                    else "a" * 32
                ),
                response_metadata=(
                    (
                        ("snapshot_layer", "verified_empty_provider_observation"),
                        ("canonical_checksum", checksum),
                        ("canonical_row_count", "0"),
                    )
                    if artifact is None
                    else ()
                ),
                row_count=frame.height if frame is not None else 0,
                payload_uri=artifact.uri if artifact is not None else None,
                payload_retained=artifact is not None,
                created_at=receipt,
                schema_fingerprint=artifact.schema_fingerprint
                if artifact is not None
                else None,
            )
        )
        snapshots.append_snapshot(snapshot)
        lifecycle.plan_partition(
            PartitionCheckpoint(
                chunk_id=snapshot.snapshot_id,
                dataset_id=dataset,
                source="tushare",
                request_start=first,
                request_end=last,
                status=PartitionLifecycleStatus.PLANNED,
                payload_id=None,
                complete_evidence_id=None,
                error_code=None,
                updated_at=receipt,
            )
        )
        lifecycle.advance_partition(
            snapshot.snapshot_id,
            PartitionLifecycleStatus.PAYLOAD_COMMITTED,
            occurred_at=receipt,
            evidence_id=f"payload:{checksum}:fixture:{snapshot.snapshot_id}",
        )
        lifecycle.advance_partition(
            snapshot.snapshot_id,
            PartitionLifecycleStatus.COMPLETE,
            occurred_at=complete_at or receipt,
            evidence_id=snapshot.snapshot_id,
        )
    return SnapshotReadService(snapshots, payloads, lifecycle)


def _frames():
    days = pl.date_range(date(2014, 9, 1), date(2014, 11, 30), eager=True)
    calendar = pl.DataFrame({"trade_date": days}).with_columns(
        (pl.col("trade_date").dt.weekday() <= 5).alias("is_open")
    )
    dates = calendar.filter(pl.col("is_open"))["trade_date"]
    bars = pl.DataFrame({"trade_date": dates}).with_columns(
        pl.lit("000001.SZ").alias("source_ticker"),
        (pl.col("trade_date") + timedelta(days=1)).alias("knowledge_date"),
        *(
            pl.lit(10.0).alias(column)
            for column in ("open", "high", "low", "close", "pre_close")
        ),
        pl.lit(1_000_000.0).alias("volume"),
        pl.lit(10_000_000.0).alias("amount"),
    )
    identity = bars.select("source_ticker", "trade_date")
    dividend = pl.DataFrame(
        {"source_ticker": ["000001.SZ"], "knowledge_date": [date(2014, 9, 1)]}
    ).with_columns(
        pl.lit("预案").alias("div_proc"),
        *(
            pl.lit(None, dtype=pl.Date).alias(column)
            for column in (
                "record_date",
                "ex_dividend_date",
                "pay_date",
                "implementation_date",
            )
        ),
        pl.lit(0.0).alias("gross_dividend_per_share"),
        pl.lit(0.0).alias("stock_dividend_ratio"),
    )
    return {
        "stock_daily": bars,
        "index_daily": bars.with_columns(pl.lit("000300.SH").alias("source_ticker")),
        "calendar": calendar,
        "adj_factor": bars.select(
            "source_ticker", "trade_date", "knowledge_date"
        ).with_columns(pl.lit(1.0).alias("adj_factor")),
        "stock_status": identity.with_columns(
            pl.lit(False).alias("is_suspended"),
            pl.lit(False).alias("is_st"),
            pl.lit("L").alias("list_status"),
        ),
        "stock_limit": identity.with_columns(
            pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
        ),
        "dividend": dividend,
    }


def _frames_with_execution_conflict(gap_day, reason):
    frames = _frames()
    raw = frames["stock_daily"]
    if reason == "invalid_quote":
        frames["stock_daily"] = raw.with_columns(
            pl.when(pl.col("trade_date") == gap_day)
            .then(float("nan"))
            .otherwise(pl.col("close"))
            .alias("close")
        )
    elif reason == "missing_quote":
        frames["stock_daily"] = raw.filter(pl.col("trade_date") != gap_day)
    elif reason == "unverified_price_limit":
        frames["stock_limit"] = frames["stock_limit"].with_columns(
            pl.when(pl.col("trade_date") == gap_day)
            .then(12.0)
            .otherwise("up_limit")
            .alias("up_limit")
        )
    elif reason.startswith("precision"):
        frames["adj_factor"] = frames["adj_factor"].with_columns(
            pl.when(pl.col("trade_date") >= gap_day)
            .then(1.001)
            .otherwise("adj_factor")
            .alias("adj_factor")
        )
        if reason == "precision_bad_limit":
            frames["stock_limit"] = _frames_with_execution_conflict(
                gap_day, "unverified_price_limit"
            )["stock_limit"]
    else:
        # Holder sells after the record date but still owns the distribution right.
        frames["dividend"] = frames["dividend"].with_columns(
            pl.lit("实施").alias("div_proc"),
            pl.lit(date(2014, 10, 10)).alias("knowledge_date"),
            pl.lit(date(2014, 10, 10)).alias("implementation_date"),
            pl.lit(date(2014, 10, 13)).alias("record_date"),
            pl.lit(gap_day).alias("ex_dividend_date"),
            pl.lit(date(2014, 10, 16)).alias("pay_date"),
            pl.lit(1.0).alias("gross_dividend_per_share"),
        )
        frames["adj_factor"] = frames["adj_factor"].with_columns(
            pl.when(pl.col("trade_date") >= gap_day)
            .then(1.5)
            .otherwise("adj_factor")
            .alias("adj_factor")
        )
    return frames


def _assert_stock_preflight_uses_factor_vintage(service, version, request, iid):
    provider = FrozenHistoryProvider.from_publication(service, service.bind(version))
    provider.membership_intervals = [
        {
            "instrument_id": int(iid),
            "effective_from": request.start,
            "effective_to": None,
        }
    ]
    provider.decision_dates = ("2026-11-20",)
    provider.verify_published_readability(request, request.ticker_ids, stock_lookback=4)
    provider.decision_dates = ("2026-11-27",)
    with pytest.raises(
        AppBuilderError, match="决策日 2026-11-27 缺少已核验股票复权因子"
    ):
        provider.verify_published_readability(
            request, request.ticker_ids, stock_lookback=4
        )


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("nonempty_omission", [False, True])
def test_published_stock_history_keeps_the_factor_known_at_each_decision(
    tmp_path, nonempty_omission
):
    first, last = "2026-11-16", "2026-11-19"
    ticker, iid = "920892.BJ", InstrumentId(7_000_001)
    days = pl.date_range(
        date.fromisoformat(first), date.fromisoformat(last), eager=True
    )
    prices = [10.29, 10.42, 10.26, 9.93]
    keys = pl.DataFrame({"source_ticker": [ticker] * 4, "trade_date": days})
    dated = keys.with_columns(pl.col("trade_date").alias("knowledge_date"))
    prior_factors = [2.9167, 2.7916, 2.7916, 2.7916]
    frames = {
        "calendar": keys.select("trade_date").with_columns(
            pl.lit(True).alias("is_open")
        ),
        "stock_daily": dated.with_columns(
            *(
                pl.Series(name, prices)
                for name in ("open", "high", "low", "close", "pre_close")
            ),
            pl.lit(1000.0).alias("volume"),
            pl.lit(10000.0).alias("amount"),
        ),
        "adj_factor": dated.with_columns(pl.Series("adj_factor", prior_factors)),
        "stock_status": keys.with_columns(
            pl.lit(False).alias("is_suspended"),
            pl.lit(False).alias("is_st"),
            pl.lit("L").alias("list_status"),
        ),
        "stock_limit": keys.with_columns(
            pl.lit(12.0).alias("up_limit"), pl.lit(8.0).alias("down_limit")
        ),
    }
    pool = SQLitePool(str(tmp_path / "catalog.sqlite"))
    try:
        client = SQLiteClient(pool)
        root = tmp_path / "retained"
        _retain(
            client,
            root,
            frames,
            window=(first, last),
            receipt=datetime(2026, 11, 19, 13, tzinfo=UTC),
        )
        _retain(
            client,
            root,
            {
                "adj_factor": frames["adj_factor"]
                .head(1)
                .with_columns(pl.lit("OTHER.SH").alias("source_ticker"))
                if nonempty_omission
                else None
            },
            window=(first, first),
            receipt=datetime(2026, 11, 21, 13, tzinfo=UTC),
        )
        _retain(
            client,
            root,
            {
                "adj_factor": dated.with_columns(
                    (pl.col("trade_date").dt.day() * 1.0).alias("adj_factor")
                )
            },
            window=(first, last),
            receipt=datetime(2026, 11, 23, 16, tzinfo=UTC),
            complete_at=datetime(2026, 11, 27, 12, tzinfo=UTC),
        )
        reader = _retain(
            client,
            root,
            {"adj_factor": dated.with_columns(pl.lit(2.7917).alias("adj_factor"))},
            window=(first, last),
            receipt=datetime(2026, 11, 26, 15, 59, 59, tzinfo=UTC),
            complete_at=datetime(2026, 11, 26, 16, tzinfo=UTC),
        )
        service = CanonicalDataService(tmp_path / "canonical")
        prepared = FrozenHistoryProvider(
            reader, frozen_at=datetime(2026, 11, 29, tzinfo=UTC)
        )
        request = HistoryFreezeRequest({ticker: iid}, "stock", first, last)
        prepared.freeze(request)
        query = BarQuery(instruments=(ticker,), start=first, end=last)
        exec_query = replace(query, with_execution_state=True)
        datasets, inputs = prepared.publication(
            PublicationInputs(
                source_observations=tuple(
                    str(row["snapshot_id"]) for row in prepared.sources
                ),
                source_cutoff=prepared.frozen_at,
                mapping_hash="1" * 64,
                rules_hash="2" * 64,
                code_hash="3" * 64,
                environment_hash="4" * 64,
                limitations=(),
            ),
            start=first,
            end=last,
            execution=prepared.get_bars(exec_query),
        )
        version = service.publish(datasets, inputs)
    finally:
        pool.close()
    prepared.release()
    root.rename(tmp_path / "retained-unavailable")

    restarted = CanonicalDataService(service.root)
    _assert_stock_preflight_uses_factor_vintage(restarted, version, request, iid)
    provider = FrozenHistoryProvider.from_publication(
        restarted, restarted.bind(version)
    )
    provider.freeze(request)
    feed = ProviderBackedDataFeed(
        provider,
        tickers=(ticker,),
        start_date=first,
        end_date=last,
        id_map={ticker: iid},
        snapshot_providers=SnapshotProviders(
            requirements=FeedInputRequirements(first, 4)
        ),
    )
    expected = [
        price * factor / prior_factors[-1]
        for price, factor in zip(prices, prior_factors, strict=True)
    ]
    early = feed.get_history([iid], "2026-11-20", 4)
    assert early["close"].to_list() == pytest.approx(expected)
    with pytest.raises(
        AppBuilderError, match="missing verified stock factor before 2026-11-19"
    ):
        provider.get_bars(replace(query, adj="qfq", asof="2026-11-19"))
    with pytest.raises(
        AppBuilderError, match="missing verified stock factor before 2026-11-27"
    ):
        feed.get_history([iid], "2026-11-27", 4)
    revised = feed.get_history([iid], "2026-11-28", 4)
    assert revised["close"].to_list() == pytest.approx(prices)
    assert (
        early["adjustment_source_snapshot_id"][0]
        != revised["adjustment_source_snapshot_id"][0]
    )
    assert provider.get_bars(exec_query)["close"].to_list() == prices
    prior_source = early["adjustment_baseline_source_snapshot_id"][0]
    assert {
        str(row["dataset"])
        for row in provider.published_scope.sources
        if row["snapshot_id"] == prior_source
    } == {"adj_factor_versions"}

    legacy = restarted.bind(
        restarted.publish(
            {
                name: data
                for name, data in datasets.items()
                if name != "adj_factor_versions"
            },
            inputs,
        )
    )
    with pytest.raises(AppBuilderError, match="adj_factor_versions"):
        FrozenHistoryProvider.from_publication(restarted, legacy).freeze(request)


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    "reason",
    [
        "missing_quote",
        "invalid_quote",
        "unverified_corporate_action",
        "unverified_price_limit",
        "precision",
        "precision_bad_limit",
    ],
)
def test_gap_isolated_to_held_account_and_its_actual_decision_window(tmp_path, reason):
    from ditto_application.exceptions import AppProcessError

    gap_day = date(2014, 10, 15)
    frames = _frames_with_execution_conflict(gap_day, reason)
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        canonical = CanonicalDataService(tmp_path / "canonical")
        metadata = make_metadata("stock")
        iid = 1000001
        metadata.universe.get_constituent_history.return_value = [
            {"instrument_id": iid, "effective_from": "2010-01-01", "effective_to": None}
        ]
        metadata.instrument.get_ticker_aliases.return_value = [("000001.SZ", iid, True)]
        prepare = PrepareCanonicalHistory(
            metadata,
            _retain(SQLiteClient(pool), tmp_path, frames),
            canonical,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
        )
        version = prepare.run(
            HistoryPreparationRequest(
                "cn_stock", "stock", "2014-09-01", "2014-10-24", "2014-10-13"
            )
        )
        bound = canonical.bind(version)
        gaps = canonical.read(bound, "execution_gaps")
        assert gaps.select("trade_date", "execution_gap").rows() == [
            (
                gap_day,
                "unverified_corporate_action"
                if reason.startswith("precision")
                else reason,
            )
        ]
        _assert_native_precision_evidence(canonical, bound, gap_day, reason)
        assert (
            gaps["source_snapshot_id"].item()
            in bound.manifest.inputs.source_observations
        )
        disputed = canonical.read(bound, "stock_execution").filter(
            pl.col("trade_date") == gap_day
        )
        if reason == "unverified_price_limit":
            assert disputed.select("close", "volume", "execution_gap").row(0) == (
                10.0,
                100_000_000.0,
                reason,
            )
        else:
            assert disputed.is_empty()
        writer = SQLiteStrategyArtifactWriter(pool)
        writer.init_schema()
        artifacts = StrategyArtifactService(SQLiteStrategyArtifactReader(pool), writer)
        spec = replace(
            runtime_support._make_strategy_spec(
                asset_class="stock", template="stock_selection", universe="cn_stock"
            ),
            benchmark=None,
            execution=ExecutionSpec(frequency="D"),
        )

        class Allocation:
            def __init__(self, hold):
                self.hold = hold

            def process(self, frame, context):
                weight = 0.5 if self.hold else 0.0
                if reason == "unverified_corporate_action":
                    self.hold = False
                return frame.with_columns(pl.lit(weight).alias("weight"))

        for hold in (True, False):
            run_id = "held" if hold else "control"
            builder = MagicMock()
            builder.build_published_runtime.return_value = replace(
                runtime_support._make_published_strategy_runtime(spec, version=1),
                pipeline=StrategyPipeline((Allocation(hold),)),
                compiled_expressions=FactorBridge().compile_and_validate(
                    expressions=("close",), weights=(1.0,)
                ),
            )
            layout = ArtifactFileLayout(tmp_path / "evidence")
            runtime = BacktestRuntimeBuilder(
                strategy_runtime_builder=builder,
                metadata_service=metadata,
                canonical_data=canonical,
                artifact_service=artifacts,
                evidence_layout=layout,
            ).build_published_runtime(
                config=BacktestCatalogRequestConfig(
                    strategy_id=spec.strategy_id,
                    run_id=run_id,
                    data_catalog_identities=(f"canonical:{version}",),
                    start_date="2014-10-13",
                    end_date="2014-10-20",
                    initial_cash=100_000,
                )
            )
            service = BacktestService(
                runtime.config,
                runtime.pipeline,
                runtime.planner,
                runtime.brokerage,
                runtime.pre_trade_check,
                runtime.data_feed,
                BacktestServiceOptions(
                    fee_model=runtime.fee_model,
                    rule_provider=runtime.rule_provider,
                    compiled_expressions=runtime.compiled_expressions,
                    validate_inputs=runtime.validate_inputs,
                    artifact_service=artifacts,
                    artifact_dir=str(tmp_path / run_id),
                    evidence_layout=layout,
                ),
            )
            if hold and reason not in {
                "unverified_price_limit",
                "precision",
                "precision_bad_limit",
            }:
                with pytest.raises(AppProcessError, match=r"2014-10-15.*2014-10-14"):
                    service.run()
                _assert_unsettled_exposure(runtime.brokerage.get_account(), iid, reason)
                report = orjson.loads(
                    (tmp_path / run_id / run_id / "backtest_report.json").read_bytes()
                )
                assert report["period"] == {"start": "2014-10-13", "end": "2014-10-14"}
            else:
                report = service.run()
                if hold:
                    assert report.fill_log
                else:
                    assert not report.fill_log
                assert report.nav_series[-1][0] == "2014-10-20"
                _assert_gap_decisions(
                    layout,
                    artifacts,
                    run_id,
                    "unverified_price_limit"
                    if reason.startswith("precision")
                    else reason,
                )
    finally:
        pool.close()


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("historical_reconstruction", [False, True])
def test_frozen_paid_rights_quotes_reopen_only_for_declining_replay(
    tmp_path, historical_reconstruction
):
    day = date(2014, 10, 15)
    affected = pl.col("trade_date") == day
    frames = _frames()
    frames["stock_daily"] = frames["stock_daily"].with_columns(
        pl.when(affected).then(9.0).otherwise("pre_close").alias("pre_close"),
        *(
            pl.when(affected).then(9.5).otherwise(column).alias(column)
            for column in ("open", "high", "low", "close")
        ),
    )
    frames["adj_factor"] = frames["adj_factor"].with_columns(
        pl.col("trade_date").alias("knowledge_date"),
        pl.when(pl.col("trade_date") >= day)
        .then(1.111)
        .otherwise("adj_factor")
        .alias("adj_factor"),
    )
    frames["stock_limit"] = frames["stock_limit"].with_columns(
        pl.when(affected).then(9.9).otherwise("up_limit").alias("up_limit"),
        pl.when(affected).then(8.1).otherwise("down_limit").alias("down_limit"),
    )
    source = RetainedPaidRightsSnapshot(
        "a" * 64,
        _RECEIPT,
        pl.DataFrame(
            {
                "ticker": ["000001.SZ"],
                "trade_date": [day],
                "dividend_per_share": [0.0],
                "per_share_bonus": [0.0],
                "allotment_ratio": [0.3],
                "allotment_price": [5.0],
            }
        ),
    )
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        canonical = CanonicalDataService(tmp_path / "canonical")
        metadata = make_metadata("stock")
        iid = InstrumentId(1000001)
        metadata.universe.get_constituent_history.return_value = [
            {"instrument_id": iid, "effective_from": "2010-01-01", "effective_to": None}
        ]
        metadata.instrument.get_ticker_aliases.return_value = [("000001.SZ", iid, True)]
        prepare = PrepareCanonicalHistory(
            metadata,
            _retain(SQLiteClient(pool), tmp_path, frames),
            canonical,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
            paid_rights_reader=lambda _: source,
        )
        request = HistoryPreparationRequest(
            "cn_stock", "stock", "2014-09-01", "2014-10-24", "2014-10-13"
        )
        version = prepare.run(request)
        bound = canonical.bind(version)
        mark = canonical.read(bound, "reconstructed_paid_rights")
        assert mark.select(
            "trade_date", "close", "rights_source_snapshot_id"
        ).rows() == [(day, 9.5, source.source_snapshot_id)]
        assert source.source_snapshot_id in bound.manifest.inputs.source_observations
        assert canonical.read(bound, "stock_execution").filter(affected).is_empty()
        for decline in (False, True):
            provider = FrozenHistoryProvider.from_publication(canonical, bound)
            provider.freeze(
                HistoryFreezeRequest(
                    {"000001.SZ": iid},
                    "stock",
                    "2014-10-13",
                    "2014-10-17",
                    ordinary_replay=True,
                    reconstruct_declined_rights=decline,
                )
            )
            (receipt,) = [
                row
                for row in provider.sources
                if row["snapshot_id"] == source.source_snapshot_id
            ]
            assert (
                receipt["request_start"],
                receipt["request_end"],
                receipt["rows"],
            ) == (str(day), str(day), 1)
            assert provider.published_execution_view(None, "2014-10-13").filter(
                affected
            ).collect().height == int(decline)
            gaps = provider.execution_gaps()
            assert gaps is not None
            assert gaps.filter(affected).is_empty() == decline

        source = replace(source, checksum="c" * 64)
        revised_version = prepare.run(request)
        revised = canonical.bind(revised_version)
        assert version != revised_version
        assert (
            bound.manifest.inputs.context["preparation_parts"]
            == revised.manifest.inputs.context["preparation_parts"]
        )
        assert (
            canonical.read(revised, "reconstructed_paid_rights")[
                "rights_source_snapshot_id"
            ].item()
            == source.source_snapshot_id
        )

        _assert_paid_rights_preflight(
            tmp_path,
            canonical,
            metadata,
            pool,
            revised,
            historical_reconstruction=historical_reconstruction,
        )
    finally:
        pool.close()


def _assert_paid_rights_preflight(
    tmp_path, canonical, metadata, pool, revised, *, historical_reconstruction
):
    writer = SQLiteStrategyArtifactWriter(pool)
    writer.init_schema()
    artifacts = StrategyArtifactService(SQLiteStrategyArtifactReader(pool), writer)
    spec = replace(
        runtime_support._make_strategy_spec(
            asset_class="stock", template="stock_selection", universe="cn_stock"
        ),
        benchmark=None,
    )
    builder = MagicMock()
    candidate = replace(
        runtime_support._make_published_strategy_runtime(spec, version=1),
        pipeline=StrategyPipeline((_HoldHalf(),)),
        compiled_expressions=FactorBridge().compile_and_validate(
            expressions=("close",), weights=(1.0,)
        ),
    )
    builder.build_published_runtime.return_value = candidate
    runtime_builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=builder,
        metadata_service=metadata,
        canonical_data=canonical,
        artifact_service=artifacts,
        evidence_layout=ArtifactFileLayout(tmp_path / "evidence"),
    )
    proposed = BacktestPublicationRequest(
        spec.strategy_id,
        1,
        revised.version_id,
        date(2014, 10, 13),
        date(2014, 10, 17),
        historical_reconstruction=historical_reconstruction,
    )
    assert runtime_builder.qualify_publication(proposed).eligible
    runtime = runtime_builder.build_published_runtime(
        config=BacktestCatalogRequestConfig(
            strategy_id=spec.strategy_id,
            run_id="default-decline",
            data_catalog_identities=(f"canonical:{revised.version_id}",),
            start_date="2014-10-13",
            end_date="2014-10-17",
            initial_cash=100_000,
            historical_reconstruction=historical_reconstruction,
        )
    )
    bars = runtime.data_feed.get_slice("2014-10-15").bars
    assert InstrumentId(1000001) in bars
    assert bars[InstrumentId(1000001)].close == 9.5
    service = BacktestService(
        runtime.config,
        runtime.pipeline,
        runtime.planner,
        runtime.brokerage,
        runtime.pre_trade_check,
        runtime.data_feed,
        BacktestServiceOptions(
            fee_model=runtime.fee_model,
            rule_provider=runtime.rule_provider,
            compiled_expressions=runtime.compiled_expressions,
            validate_inputs=runtime.validate_inputs,
            frozen_inputs_release=runtime.frozen_inputs_release,
            artifact_service=artifacts,
            artifact_dir=str(tmp_path / "default-decline"),
        ),
    )
    report = service.run()
    assert report.fill_log[0].event_time.date() < date(2014, 10, 15)
    assert report.nav_series[-1][0] == "2014-10-17"
    part = revised.manifest.datasets["reconstructed_paid_rights"].files[0]
    (canonical.root / "objects" / f"{part.sha256}.parquet").write_bytes(b"corrupt")
    assert not runtime_builder.qualify_publication(proposed).eligible
    builder.build_published_runtime.return_value = replace(
        candidate,
        spec=replace(spec, params={"rights_issue_policy": "subscribe"}),
    )
    assert runtime_builder.qualify_publication(proposed).eligible


def _assert_native_precision_evidence(canonical, bound, gap_day, reason):
    if not reason.startswith("precision"):
        return
    # A narrow request predating every optional gap and precision partition is healthy.
    provider = FrozenHistoryProvider.from_publication(canonical, bound)
    provider.execution_required_from = "2014-10-13"
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids={"000001.SZ": InstrumentId(1000001)},
            asset_class="stock",
            start="2014-10-13",
            end="2014-10-14",
            ordinary_replay=True,
        )
    )
    assert provider.execution_gaps() is None
    assert (
        provider.get_bars(
            BarQuery(
                instruments=("000001.SZ",),
                start="2014-10-13",
                end="2014-10-14",
                with_execution_state=True,
            )
        ).height
        == 2
    )
    evidence = canonical.read(bound, "factor_precision_differences")
    assert evidence.select(
        "trade_date", "prior_factor", "adj_factor", "close"
    ).rows() == [(gap_day, 1.0, 1.001, 10.0)]
    for column in (
        "dividend_source_snapshot_id",
        "source_snapshot_id",
        "previous_quote_source_snapshot_id",
        "previous_factor_source_snapshot_id",
        "adjustment_source_snapshot_id",
    ):
        assert evidence[column].item() in bound.manifest.inputs.source_observations
    assert evidence["execution_gap"].item() == (
        "unverified_price_limit" if reason == "precision_bad_limit" else None
    )


def _assert_unsettled_exposure(account, iid, reason):
    if reason == "unverified_corporate_action":
        assert not any(position.quantity for position in account.positions.values())
        assert [right.quantity for right in account.dividends.rights] == [5_000]
        assert not account.dividends.rights[0].accrued
        assert not account.dividends.rights[0].paid
    else:
        assert account.positions[InstrumentId(iid)].quantity > 0


def _assert_gap_decisions(
    layout: ArtifactFileLayout,
    artifacts: StrategyArtifactService,
    run_id: str,
    reason: str,
) -> None:
    from ditto_application.artifact_evidence import (
        participation_page,
        participation_summary,
    )

    stored = artifacts.get_artifact(f"{run_id}:daily_participation")
    assert stored is not None
    record = layout.resolve(stored)
    assert record is not None
    identity = participation_summary(record)["identity"]
    assert isinstance(identity, str)
    for day, expected in (
        ("2014-10-15", (1, 1, None)),
        (
            "2014-10-17",
            (1, 1, None)
            if reason == "unverified_price_limit"
            else (
                1,
                0,
                "回看窗口公司行为未核实"
                if reason == "unverified_corporate_action"
                else "回看窗口缺报价",
            ),
        ),
        ("2014-10-20", (1, 1, None)),
    ):
        page = participation_page(record, identity=identity, trade_date=day)
        items = page["items"]
        assert isinstance(items, list)
        assert (
            page["factor_candidates"],
            page["factor_available"],
            items[0].get("missing_factors"),
        ) == expected


def _publish_corrected_prices(canonical, version_id):
    bound = canonical.bind(scope_key="cn_stock")
    corrected = {}
    for name, definition in bound.manifest.datasets.items():
        frame = canonical.read(bound, name)
        if "close" in frame.columns:
            frame = frame.with_columns(
                (pl.col(column) + 0.1).alias(column)
                for column in ("open", "high", "low", "close", "pre_close")
            )
        corrected[name] = CanonicalDataset(
            frame,
            definition.date_column,
            definition.key_columns,
            definition.time_semantics,
        )
    corrected_id = canonical.publish(corrected, bound.manifest.inputs)
    assert canonical.bind(scope_key="cn_stock").version_id == corrected_id != version_id


def _carried_dividend_frames(missing_baseline, conflicting_print, warmup_gap):
    frames = _frames()
    halted = pl.col("trade_date").is_between(date(2014, 9, 23), date(2014, 10, 14))
    after_ex = pl.col("trade_date") >= date(2014, 9, 26)
    frames["stock_daily"] = (
        frames["stock_daily"]
        .filter(~halted)
        .with_columns(
            pl.when(after_ex).then(9.0).otherwise(pl.col(column)).alias(column)
            for column in ("open", "high", "low", "close", "pre_close")
        )
    )
    placeholders = (
        _frames()["stock_daily"]
        .filter(
            pl.col("trade_date").is_in(
                [date(2014, 9, 23), date(2014, 10, 13), date(2014, 10, 14)]
            )
        )
        .with_columns(
            pl.lit(0.0).alias(column)
            for column in ("open", "high", "low", "close", "volume", "amount")
        )
    )
    frames["stock_daily"] = pl.concat([frames["stock_daily"], placeholders])
    if conflicting_print:
        frames["stock_daily"] = pl.concat(
            [
                frames["stock_daily"],
                _frames()["stock_daily"].filter(
                    pl.col("trade_date") == date(2014, 10, 13)
                ),
            ]
        )
    frames["stock_limit"] = (
        frames["stock_limit"]
        .filter(~halted)
        .with_columns(
            pl.when(after_ex).then(9.9).otherwise(pl.col("up_limit")).alias("up_limit"),
            pl.when(after_ex)
            .then(8.1)
            .otherwise(pl.col("down_limit"))
            .alias("down_limit"),
        )
    )
    frames["stock_status"] = frames["stock_status"].with_columns(
        (halted & (pl.col("trade_date") != date(2014, 10, 10))).alias("is_suspended")
        if missing_baseline
        else halted.alias("is_suspended")
    )
    if warmup_gap == "quote":
        frames["stock_daily"] = frames["stock_daily"].filter(
            pl.col("trade_date") != date(2014, 9, 17)
        )
    elif warmup_gap == "status":
        frames["stock_status"] = frames["stock_status"].filter(
            pl.col("trade_date") != date(2014, 9, 24)
        )
    elif warmup_gap in {"zero", "nan", "prelisting_zero"}:
        frames["stock_daily"] = frames["stock_daily"].with_columns(
            pl.when(pl.col("trade_date") == date(2014, 9, 17))
            .then(float("nan") if warmup_gap == "nan" else 0.0)
            .otherwise(pl.col(column))
            .alias(column)
            for column in ("open", "high", "low", "close")
        )
    frames["adj_factor"] = frames["adj_factor"].with_columns(
        pl.when(after_ex).then(10 / 9).otherwise(1.0).alias("adj_factor")
    )
    if warmup_gap == "factor":
        frames["adj_factor"] = frames["adj_factor"].with_columns(
            pl.when(pl.col("trade_date") == date(2014, 9, 17))
            .then(-1.0)
            .otherwise(pl.col("adj_factor"))
            .alias("adj_factor")
        )
    elif warmup_gap == "mark_factor":
        frames["adj_factor"] = frames["adj_factor"].filter(
            pl.col("trade_date") != date(2014, 10, 10)
        )
    elif warmup_gap == "prelisting_factor":
        # Pre-listing quotes lose their factor in the warmup; one in-window session
        # loses its too, so both kinds of isolated quote meet in one evidence frame.
        frames["adj_factor"] = frames["adj_factor"].filter(
            (pl.col("trade_date") >= date(2014, 9, 18))
            & (pl.col("trade_date") != date(2014, 10, 16))
        )
    frames["dividend"] = pl.DataFrame(
        {
            "source_ticker": ["000001.SZ"] * 2,
            "div_proc": ["实施"] * 2,
            "knowledge_date": [date(2014, 9, 24), date(2014, 9, 5)],
            "implementation_date": [date(2014, 9, 24), date(2014, 9, 5)],
            "record_date": [date(2014, 9, 25), date(2014, 9, 5)],
            "ex_dividend_date": [date(2014, 9, 26), date(2014, 9, 8)],
            "pay_date": [date(2014, 9, 26), date(2014, 9, 8)],
            "gross_dividend_per_share": [1.0, 0.1],
            "stock_dividend_ratio": [0.0] * 2,
        }
    )
    # The earlier same-day notice is outside accounting and every carried anchor.
    # It must remain in raw history, without broadening Distribution semantics.
    return frames


def _assert_carried_mark_gap(prepare, canonical, request):
    """The seed session's carried mark lost its vendor factor: a recorded gap."""
    version = prepare.run(request)
    bound = canonical.bind(version, scope_key="cn_stock")
    gaps = canonical.read(bound, "execution_gaps")
    # The factor jump across the dropped mark is unexplained a session later.
    assert gaps.select("instrument_id", "trade_date", "execution_gap").rows() == [
        (1000001, date(2014, 10, 10), "missing_valuation_factor"),
        (1000001, date(2014, 10, 13), "unverified_corporate_action"),
    ]
    carried = canonical.read(bound, "stock_execution").filter(
        pl.col("is_valuation_only").fill_null(False)
    )
    assert carried["trade_date"].to_list() == [date(2014, 10, 14)]


def _assert_prelisting_gaps(prepare, canonical, request):
    """The vendor no longer factors pre-listing quotes: gaps, none left to be read."""
    version = prepare.run(request)
    bound = canonical.bind(version, scope_key="cn_stock")
    gaps = canonical.read(bound, "execution_gaps")
    assert gaps.select("trade_date", "execution_gap").rows() == [
        *[
            (date(2014, 9, day), "missing_quote_factor")
            for day in (1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 15, 16, 17)
        ],
        (date(2014, 10, 16), "missing_quote_factor"),
    ]
    keys = ["instrument_id", "trade_date"]
    quarantined = canonical.read(bound, "quarantined_quotes")
    assert quarantined.select(keys).unique().height == 14
    assert quarantined.join(gaps.select(keys), on=keys, how="anti").is_empty()
    execution = canonical.read(bound, "stock_execution")
    assert execution.filter(pl.col("trade_date") < date(2014, 9, 18)).is_empty()
    assert execution.filter(pl.col("trade_date") == date(2014, 9, 18)).height == 1
    # A reader of the version never isolates: it must not meet a quote without a factor.
    reader = FrozenHistoryProvider.from_publication(canonical, bound)
    reader.freeze(
        HistoryFreezeRequest(
            ticker_ids={"000001.SZ": InstrumentId(1000001)},
            asset_class="stock",
            start="2014-09-01",
            end="2014-10-17",
            financial_datasets=(),
        )
    )
    bars = reader.get_bars(
        BarQuery(instruments=("000001.SZ",), start="2014-09-01", end="2014-10-17")
    )
    read_dates = bars["trade_date"].to_list()
    assert min(read_dates) == date(2014, 9, 18)
    assert date(2014, 10, 16) not in read_dates


def _listed_from(metadata, day):
    """The registry only knows the security from its listing day."""
    listed = metadata.instrument.get_instrument(InstrumentId(1000001))
    metadata.instrument.get_instrument.side_effect = None
    metadata.instrument.get_instrument.return_value = {**listed, "list_date": day}


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    ("missing_baseline", "conflicting_print", "warmup_gap"),
    [
        (False, False, None),
        (True, False, None),
        (False, True, None),
        (False, False, "quote"),
        (False, False, "status"),
        (False, False, "zero"),
        (False, False, "nan"),
        (False, False, "prelisting_zero"),
        (False, False, "factor"),
        (False, False, "mark_factor"),
        (False, False, "prelisting_factor"),
    ],
)
def test_warmup_keeps_real_quotes_and_carried_dividends_at_execution_boundary(
    tmp_path, missing_baseline, conflicting_print, warmup_gap
):
    frames = _carried_dividend_frames(missing_baseline, conflicting_print, warmup_gap)
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        reader = _retain(SQLiteClient(pool), tmp_path, frames)
        metadata = make_metadata("stock")
        metadata.universe.get_constituent_history.return_value = [
            {
                "instrument_id": 1000001,
                "effective_from": "2010-01-01",
                "effective_to": None,
            }
        ]
        metadata.instrument.get_ticker_aliases.return_value = [
            ("000001.SZ", 1000001, True)
        ]
        if warmup_gap in {"prelisting_zero", "prelisting_factor"}:
            _listed_from(metadata, "2014-09-18")
        canonical = CanonicalDataService(tmp_path / "canonical")
        prepare = PrepareCanonicalHistory(
            metadata,
            reader,
            canonical,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
        )
        request = HistoryPreparationRequest(
            "cn_stock", "stock", "2014-09-01", "2014-10-17", "2014-10-13"
        )
        if conflicting_print:
            with pytest.raises(AppBuilderError, match="duplicate stock quotes"):
                prepare.run(request)
            return
        if missing_baseline:
            with pytest.raises(
                AppBuilderError,
                match=r"lacks required quotes.*2014-10-10",
            ):
                prepare.run(request)
            return
        if warmup_gap == "mark_factor":
            _assert_carried_mark_gap(prepare, canonical, request)
            return
        if warmup_gap == "prelisting_factor":
            _assert_prelisting_gaps(prepare, canonical, request)
            return
        if warmup_gap is not None:
            halts = {
                "quote": r"lacks required quotes.*2014-09-17",
                "status": r"lacks required quotes.*2014-09-24",
                "zero": r"invalid OHLC.*2014, 9, 17",
                "nan": r"invalid OHLC.*2014, 9, 17",
                "prelisting_zero": r"invalid OHLC.*2014, 9, 17",
                # A required quote that lost its factor is isolated, then halts here.
                "factor": r"lacks required quotes.*2014-09-17.*missing_quote_factor",
            }
            with pytest.raises(AppBuilderError, match=halts[warmup_gap]):
                prepare.run(request)
            return
        version = prepare.run(request)
        provider = FrozenHistoryProvider.from_publication(
            canonical, canonical.bind(version, scope_key="cn_stock")
        )
        provider.execution_required_from = "2014-10-13"
        provider.prepare_calendar(start="2014-10-13", end="2014-10-17", warmup=5, lag=1)
        provider.freeze(
            HistoryFreezeRequest(
                ticker_ids={"000001.SZ": InstrumentId(1000001)},
                asset_class="stock",
                start="2014-09-01",
                end="2014-10-17",
                financial_datasets=(),
            )
        )
        query = BarQuery(
            instruments=("000001.SZ",), start="2014-09-01", end="2014-10-17"
        )
        bars = provider.get_bars(replace(query, with_execution_state=True))
        assert bars.filter(
            pl.col("trade_date").is_between(date(2014, 9, 23), date(2014, 10, 9))
        ).is_empty()
        carried = bars.filter(pl.col("is_valuation_only").fill_null(False))
        assert carried["trade_date"].to_list() == [
            date(2014, 10, 10),
            date(2014, 10, 13),
            date(2014, 10, 14),
        ]
        assert carried["close"].to_list() == [9.0] * 3
        assert carried["valuation_date"].to_list() == [date(2014, 9, 22)] * 3
        assert (
            bars["adj_factor"].null_count()
            == bars["adjustment_source_snapshot_id"].null_count()
            == 0
        )
        participation = apply_market_participation(
            daily_participation(
                provider.roster,
                provider.get_schedule(query.start, query.end)["trade_date"].to_list(),
                warmup_days=5,
                knowledge_lag_days=1,
            ),
            bars,
            provider.get_bars(query),
            knowledge_lag_days=1,
        )
        feed = ProviderBackedDataFeed(
            provider,
            tickers=("000001.SZ",),
            start_date=query.start,
            end_date=query.end,
            id_map={"000001.SZ": InstrumentId(1000001)},
            snapshot_providers=SnapshotProviders(
                requirements=FeedInputRequirements("2014-10-13", 5),
                participation=participation,
                require_source_snapshot_lineage=True,
            ),
        )
        feed.validate_inputs()
        history = feed.get_history([InstrumentId(1000001)], "2014-10-12", 5)
        assert history["close"].to_list() == [9.0] * 5  # QFQ at the decision cutoff.
        assert history["trade_date"].max() == date(2014, 9, 22)
        assert feed.get_slice("2014-10-13").bars[InstrumentId(1000001)].close == 9.0
    finally:
        pool.close()


def _assert_unchanged_preparation(prepare, request, reader, version_id, monkeypatch):
    with monkeypatch.context() as unchanged:
        unchanged.setattr(
            reader,
            "read",
            MagicMock(side_effect=AssertionError("unchanged source payload replay")),
        )
        assert prepare.run(request) == version_id


def _assert_bad_execution_preserves_current(
    prepare, request, client, root, canonical, version_id, reader, monkeypatch
):
    _assert_unchanged_preparation(prepare, request, reader, version_id, monkeypatch)
    execution = canonical.read(
        canonical.bind(version_id, scope_key="cn_stock"), "stock_execution"
    )
    assert execution["volume"].unique().to_list() == [100_000_000.0]
    assert execution["amount"].unique().to_list() == [10_000_000_000.0]
    bad_status = _frames()["stock_status"].with_columns(
        pl.lit("D").alias("list_status")
    )
    _retain(
        client, root, {"stock_status": bad_status}, receipt=_RECEIPT + timedelta(days=1)
    )
    with pytest.raises(AppBuilderError, match="unsupported stock lifecycle state"):
        prepare.run(request)
    assert canonical.bind(scope_key="cn_stock").version_id == version_id


def _assert_saved_input_evidence(
    run_id, artifacts, canonical, version_id, root, requested
):
    evidence = artifacts.get_artifact(f"{run_id}:historical_inputs")
    assert evidence is not None
    assert evidence.metadata["data_version_id"] == version_id
    assert (evidence.metadata["start_date"], evidence.metadata["end_date"]) == requested
    assert evidence.metadata["effective_start_date"] == "2014-10-13"
    assert evidence.metadata["effective_end_date"] == "2014-10-24"
    report = artifacts.get_artifact(f"artifact-{run_id}")
    assert report is not None
    resolved = ArtifactFileLayout(root / "strategy-artifacts").resolve(report)
    assert resolved is not None
    saved = orjson.loads(
        (Path(resolved.file_path) / "backtest_report.json").read_bytes()
    )
    label = " ".join(saved["usage_context"]["limitations"])
    assert "按冻结成员区间逐日筛选" in label
    assert "起始日固定池" not in label
    assert all(
        limitation in label
        for limitation in canonical.bind(version_id).manifest.inputs.limitations
    )


def _assert_public_replay_keeps_version(
    pool, root, metadata, strategy_builder, canonical, artifacts, version_id
):
    from ditto_application.builders.service_factory import StrategyServiceFactory
    from ditto_application.processes.execution.replay_process import ReplayProcess
    from ditto_application.processes.execution.strategy_run_process import (
        StrategyFacade,
    )
    from ditto_execution.audit.execution_audit_service import ExecutionAuditService
    from ditto_strategy.storage.sqlite.services.strategy_run_service import (
        StrategyRunLifecycleStore,
    )
    from ditto_strategy.storage.sqlite.strategy_run_store import (
        SQLiteStrategyRunReader,
        SQLiteStrategyRunWriter,
    )

    writer = SQLiteStrategyRunWriter(pool)
    writer.init_schema()
    runs = StrategyRunLifecycleStore(SQLiteStrategyRunReader(pool), writer)
    audit = ExecutionAuditService(pool)
    audit.init_schema()
    factory = StrategyServiceFactory(
        services=BacktestServiceOptions(
            audit_service=audit, artifact_service=artifacts, run_service=runs
        ),
        backtest_runtime_builder=BacktestRuntimeBuilder(
            strategy_runtime_builder=strategy_builder,
            metadata_service=metadata,
            canonical_data=CanonicalDataService(canonical.root),
            artifact_service=artifacts,
            evidence_layout=ArtifactFileLayout(root / "evidence"),
        ),
    )
    replay = ReplayProcess(
        StrategyFacade(factory=factory),
        artifacts,
        evidence_layout=ArtifactFileLayout(root / "strategy-artifacts"),
    ).replay("first")
    assert replay.validation.is_reproducible
    assert replay.validation.fill_match is True
    assert replay.validation.account_state_match is True
    saved = artifacts.get_artifact(f"{replay.new_run_id}:historical_inputs")
    assert saved is not None
    assert saved.metadata["data_version_id"] == version_id


def _assert_daily_matches_backtest(builder, canonical, spec, version_id, runtime):
    daily = PrepareStrategyInputs(
        resolve_runtime=builder.build_published_runtime,
        canonical_data=canonical,
    ).prepare(spec.strategy_id, trade_date="2014-10-17", data_version_id=version_id)
    assert daily.data_version_id == version_id
    assert daily.bars == runtime.data_feed.get_slice("2014-10-17").bars


def _assert_publication_preflight(builder, canonical, metadata, strategy, version_id):
    spec = strategy.spec
    query = BacktestHistoricalCoverageQuery(
        BacktestRuntimeBuilder(
            strategy_runtime_builder=builder,
            metadata_service=metadata,
            canonical_data=canonical,
        ).qualify_publication,
    )
    coverage_request = BacktestPublicationRequest(
        strategy_id=spec.strategy_id,
        strategy_version=1,
        start_date=date(2014, 10, 13),
        end_date=date(2014, 10, 17),
    )
    coverage = query.read(coverage_request)
    assert coverage.eligible
    assert coverage.rebalance_freq == "monthly"
    assert coverage.decision_dates == ("2014-10-13",)
    builder.build_published_runtime.return_value = replace(
        strategy,
        spec=replace(spec, required_datasets=("balance_sheet", "income_statement")),
        compiled_expressions=FactorBridge().compile_and_validate(
            expressions=("quality_roe",), weights=(1.0,)
        ),
    )
    blocked = query.read(coverage_request)
    assert not blocked.eligible
    assert blocked.data_version_id == version_id
    assert blocked.end_date == date(2014, 10, 24)
    assert blocked.missing_datasets == ("balance_sheet", "income_statement")
    builder.build_published_runtime.return_value = strategy


def _assert_closed_boundaries(query, request):
    weekend = replace(
        request, start_date=date(2014, 10, 12), end_date=date(2014, 10, 26)
    )
    for preview in (True, False):
        coverage = query.read(replace(weekend, preview=preview))
        assert coverage.eligible, coverage.reason
        assert coverage.effective_start_date == date(2014, 10, 13)
        assert coverage.effective_end_date == coverage.end_date == date(2014, 10, 24)
    monday = query.read(replace(weekend, end_date=date(2014, 10, 27)))
    assert not monday.eligible
    assert "首个尚未覆盖的开市日为 2014-10-27" in (monday.reason or "")
    assert monday.suggested_window is not None
    assert monday.suggested_window.end_date == date(2014, 10, 24)
    assert monday.suggested_window.discarded_sessions == ("2014-10-27",)
    empty = query.read(replace(weekend, start_date=date(2014, 10, 25)))
    assert not empty.eligible
    assert "没有开市交易日" in (empty.reason or "")


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    "defect",
    [
        "limit_up",
        "close",
        "later_calendar_gap",
        "no_t_plus_one",
        "missing_tables",
        "future_financials",
        "visible_financials",
        "unusable_financials",
        "mismatched_financials",
        "overflow_margin_financials",
        "ineligible_financials",
        "gap_financials",
    ],
)
def test_preflight_checks_only_the_run_inputs(tmp_path, defect, mocker):
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        reader = _retain(SQLiteClient(pool), tmp_path, _frames())
        metadata = make_metadata("stock")
        metadata.universe.get_constituent_history.return_value = [
            {
                "instrument_id": 1000001,
                "effective_from": "2010-01-01",
                "effective_to": None,
            }
        ]
        metadata.instrument.get_ticker_aliases.return_value = [
            ("000001.SZ", 1000001, True)
        ]
        canonical = CanonicalDataService(tmp_path / "canonical")
        PrepareCanonicalHistory(
            metadata,
            reader,
            canonical,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
        ).run(
            HistoryPreparationRequest(
                "cn_stock", "stock", "2014-09-01", "2014-10-24", "2014-10-13"
            )
        )
        bound = canonical.bind(scope_key="cn_stock")
        changed = _preflight_publication_fixture(canonical, bound, defect)
        version_id = canonical.publish(changed, bound.manifest.inputs)
        spec = replace(
            runtime_support._make_strategy_spec(
                asset_class="stock", template="stock_selection", universe="cn_stock"
            ),
            benchmark=None,
            required_datasets=(
                ("balance_sheet", "income_statement")
                if defect == "missing_tables" or defect.endswith("_financials")
                else ("stock_daily",)
            ),
        )
        builder = MagicMock()
        builder.build_published_runtime.return_value = replace(
            runtime_support._make_published_strategy_runtime(spec, version=1),
            compiled_expressions=FactorBridge().compile_and_validate(
                expressions=(
                    "quality_margin"
                    if defect == "overflow_margin_financials"
                    else "quality_roe"
                    if defect.endswith("_financials")
                    else "close",
                ),
                weights=(1.0,),
            ),
        )
        artifact_writer = SQLiteStrategyArtifactWriter(pool)
        artifact_writer.init_schema()
        runtime_builder = BacktestRuntimeBuilder(
            strategy_runtime_builder=builder,
            metadata_service=metadata,
            canonical_data=canonical,
            artifact_service=StrategyArtifactService(
                SQLiteStrategyArtifactReader(pool), artifact_writer
            ),
            evidence_layout=ArtifactFileLayout(tmp_path / "evidence"),
        )
        preflight = BacktestHistoricalCoverageQuery(
            partial(runtime_builder.qualify_publication, include_alternatives=True)
        )
        request = BacktestPublicationRequest(
            spec.strategy_id, 1, version_id, date(2014, 10, 13), date(2014, 10, 17)
        )
        _assert_metadata_preview(preflight, request, canonical, defect, mocker)
        coverage = preflight.read(request)
        assert not coverage.preview_only
        if defect in {"limit_up", "close"}:
            assert not coverage.eligible
            assert f"published execution lacks {[defect]}" in (coverage.reason or "")
            if defect == "limit_up":
                _assert_alternative_bound_once(
                    runtime_builder,
                    canonical,
                    BacktestPublicationRequest(
                        spec.strategy_id,
                        1,
                        version_id,
                        date(2014, 10, 13),
                        date(2014, 10, 17),
                    ),
                    bound.version_id,
                    mocker,
                )
        elif defect == "no_t_plus_one":
            assert not coverage.eligible
            assert "missing next trading session for T+1" in (coverage.reason or "")
        elif defect == "missing_tables":
            assert not coverage.eligible
            assert coverage.missing_datasets == ("balance_sheet", "income_statement")
            assert "规范数据缺少必需数据表" in (coverage.reason or "")
        elif defect in {
            "future_financials",
            "unusable_financials",
            "mismatched_financials",
            "overflow_margin_financials",
            "ineligible_financials",
        }:
            assert not coverage.eligible
            assert coverage.reason is not None
            assert "2014-10-12" in coverage.reason
            if defect == "mismatched_financials":
                _assert_ineligible_roe_coverage(coverage)
            with pytest.raises(AppBuilderError) as error:
                runtime_builder.build_published_runtime(
                    config=BacktestCatalogRequestConfig(
                        strategy_id=spec.strategy_id,
                        start_date="2014-10-13",
                        end_date="2014-10-17",
                        data_catalog_identities=(f"canonical:{version_id}",),
                    ),
                )
            assert coverage.reason.startswith(str(error.value))
        else:
            assert coverage.eligible, coverage.reason
        if defect == "visible_financials":
            _assert_preview_submission(
                request,
                canonical,
                changed,
                runtime_builder,
                builder.build_published_runtime.return_value.record,
                preflight,
            )
    finally:
        pool.close()


def _assert_metadata_preview(preflight, request, canonical, defect, mocker):
    reads = mocker.spy(canonical, "_verified_partitions")
    preview = preflight.read(replace(request, preview=True))
    assert preview.preview_only
    assert preview.eligible == (defect not in {"missing_tables", "no_t_plus_one"})
    assert not preview.financial_coverage
    assert {call.args[1] for call in reads.call_args_list} <= {"calendar"}


def _assert_preview_submission(request, canonical, changed, builder, record, query):
    _assert_closed_boundaries(query, request)
    too_early = query.read(replace(request, preview=True, start_date=date(2014, 9, 1)))
    assert not too_early.eligible
    assert "warmup" in (too_early.reason or "")
    beyond = query.read(replace(request, preview=True, end_date=date(2014, 10, 27)))
    assert not beyond.eligible
    assert beyond.end_date == date(2014, 10, 24)
    pinned = request.data_version_id
    publication = canonical.bind(pinned)
    calendar = changed["calendar"]
    missing_calendar = canonical.publish(
        {
            **changed,
            "calendar": replace(
                calendar,
                frame=calendar.frame.filter(pl.col("trade_date") != date(2014, 10, 25)),
            ),
        },
        publication.manifest.inputs,
    )
    unknown = query.read(
        replace(request, data_version_id=missing_calendar, end_date=date(2014, 10, 26))
    )
    assert not unknown.eligible
    assert "calendar" in (unknown.reason or "")
    statement = changed["income_statement"]
    replacement = canonical.publish(
        {
            **changed,
            "income_statement": replace(
                statement, frame=statement.frame.with_columns(pl.col("net_profit") + 1)
            ),
        },
        publication.manifest.inputs,
    )
    assert replacement != pinned
    assert canonical.bind(scope_key="cn_stock").version_id == replacement
    catalog, runs = MagicMock(), MagicMock()
    catalog.get_spec.return_value = record
    submit = BacktestRunHandler(
        catalog_service=catalog,
        run_service=runs,
        factor_bridge=FactorBridge(),
        qualify_publication=builder.qualify_publication,
    )
    command = BacktestRunCommand(
        strategy_id=request.strategy_id,
        strategy_version=request.strategy_version,
        start_date="2014-10-12",
        end_date="2014-10-26",
        data_version_id=pinned,
        historical_reconstruction=request.historical_reconstruction,
    )
    assert submit.handle(command).data_version_id == pinned
    runs.create_run.assert_called_once()
    saved = orjson.loads(runs.create_run.call_args.kwargs["config_json"])
    assert (saved["start_date"], saved["end_date"]) == ("2014-10-12", "2014-10-26")
    assert (saved["effective_start_date"], saved["effective_end_date"]) == (
        "2014-10-13",
        "2014-10-24",
    )
    runs.create_run.reset_mock()
    beyond = replace(command, end_date="2014-10-27")
    with pytest.raises(AppCommandError, match="2014-10-27"):
        submit.handle(beyond)
    runs.create_run.assert_not_called()
    submit.handle(
        replace(
            beyond,
            confirmed_window=(date(2014, 10, 13), date(2014, 10, 24)),
        )
    )
    trimmed = orjson.loads(runs.create_run.call_args.kwargs["config_json"])
    assert trimmed["requested_end_date"] == "2014-10-27"
    assert trimmed["end_date"] == "2014-10-24"
    assert trimmed["discarded_sessions"] == ["2014-10-27"]
    assert trimmed["data_version_id"] == pinned
    runs.create_run.reset_mock()
    part = publication.manifest.datasets["income_statement"].files[0]
    (canonical.root / "objects" / f"{part.sha256}.parquet").write_bytes(b"corrupt")
    assert query.read(replace(request, preview=True)).eligible
    assert not query.read(request).eligible
    with pytest.raises(AppCommandError, match="integrity"):
        submit.handle(command)
    canonical.revoke(pinned, "withdrawn after preview")
    with pytest.raises(AppCommandError, match="withdrawn after preview"):
        submit.handle(command)
    runs.create_run.assert_not_called()


def _assert_ineligible_roe_coverage(coverage):
    assert "ROE 同报告期 0/1" in coverage.reason
    (first, *_) = coverage.financial_coverage
    assert first["candidate_count"] == 1
    assert first["eligible_candidate_count"] == 1
    assert first["common_count"] == 0


def _assert_alternative_bound_once(builder, canonical, request, alternative, mocker):
    manifests = mocker.spy(canonical, "_manifest")
    alternatives = builder.qualify_publication(request, include_alternatives=True)
    assert not alternatives.eligible
    assert [item.data_version_id for item in alternatives.alternatives] == [alternative]
    assert [seen.args[0] for seen in manifests.call_args_list] == [
        request.data_version_id,
        alternative,
    ]


def _preflight_publication_fixture(canonical, bound, defect):
    changed = {}
    for name, definition in bound.manifest.datasets.items():
        frame = canonical.read(bound, name)
        if defect in {"limit_up", "close"} and name == "stock_execution":
            frame = frame.drop(defect)
        if name == "calendar":
            frame = _preflight_calendar_fixture(frame, defect)
        if defect == "gap_financials" and name == "stock_execution":
            frame = frame.filter(pl.col("trade_date") != date(2014, 10, 15))
        if defect == "ineligible_financials" and name == "stock_daily":
            frame = frame.with_columns(
                pl.lit(date(2014, 10, 14)).alias("knowledge_date")
            )
        changed[name] = CanonicalDataset(
            frame,
            definition.date_column,
            definition.key_columns,
            definition.time_semantics,
        )
    if defect.endswith("_financials"):
        known = (
            date(2014, 10, 14) if defect == "future_financials" else date(2014, 10, 12)
        )
        for name, values in (
            (
                "income_statement",
                {"net_profit": [1e300], "revenue": [1e-300]}
                if defect == "overflow_margin_financials"
                else {"net_profit": [2.0], "eps": [1.0]},
            ),
            (
                "balance_sheet",
                {"net_assets": [0.0 if defect == "unusable_financials" else 10.0]},
            ),
        ):
            changed[name] = CanonicalDataset(
                pl.DataFrame(
                    {
                        "instrument_id": [1000001],
                        "report_date": [
                            date(2014, 3, 31)
                            if defect == "mismatched_financials"
                            and name == "balance_sheet"
                            else date(2014, 6, 30)
                        ],
                        "source_snapshot_id": [
                            bound.manifest.inputs.source_observations[0]
                        ],
                        "knowledge_date": [known],
                        **values,
                    }
                ),
                "knowledge_date",
                ("instrument_id", "report_date", "knowledge_date"),
                "publication",
            )
    if defect == "gap_financials":
        changed["execution_gaps"] = CanonicalDataset(
            pl.DataFrame(
                {
                    "instrument_id": [1000001],
                    "trade_date": [date(2014, 10, 15)],
                    "execution_gap": ["missing_quote"],
                    "source_snapshot_id": [
                        bound.manifest.inputs.source_observations[0]
                    ],
                }
            ),
            "trade_date",
            ("instrument_id", "trade_date"),
            "execution",
        )
    return changed


def _preflight_calendar_fixture(frame: pl.DataFrame, defect: str) -> pl.DataFrame:
    if defect == "later_calendar_gap":
        return frame.filter(pl.col("trade_date") != date(2014, 11, 20))
    if defect == "missing_tables":
        return frame.filter(pl.col("trade_date") != date(2014, 11, 14))
    if defect == "no_t_plus_one":
        return frame.with_columns(
            pl.when(pl.col("trade_date") > date(2014, 10, 17))
            .then(0)
            .otherwise(pl.col("is_open"))
            .alias("is_open")
        )
    return frame


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    ("historical", "benchmark", "revoke"),
    [
        (True, None, None),
        (True, "000300.SH", None),
        (False, "000300.SH", None),
        (False, None, "before"),
        (False, None, "during"),
    ],
)
@pytest.mark.parametrize("bounded", [False, True])
def test_publication_real_trades_and_restart(
    tmp_path, historical, benchmark, revoke, monkeypatch, bounded
):
    if bounded:
        monkeypatch.setattr(
            "ditto_application.builders.service_factory._PARTICIPATION_BATCH_CELLS", 1
        )
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    try:
        reader = _retain(client, tmp_path, _frames())
        metadata = make_metadata("stock")
        metadata.universe.get_constituent_history.return_value = [
            {
                "instrument_id": 1000001,
                "effective_from": "2010-01-01",
                "effective_to": None,
            }
        ]
        metadata.instrument.get_ticker_aliases.return_value = [
            ("000001.SZ", 1000001, True)
        ]
        # No unrelated financial source exists: the price workload must still run.
        canonical = CanonicalDataService(tmp_path / "canonical")
        prepare = PrepareCanonicalHistory(
            metadata,
            reader,
            canonical,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
        )
        request = HistoryPreparationRequest(
            "cn_stock",
            "stock",
            "2014-09-01",
            "2014-10-24",
            "2014-10-13",
            benchmark={benchmark: InstrumentId(3000001)} if benchmark else None,
        )
        version_id = prepare.run(request)
        _assert_bad_execution_preserves_current(
            prepare,
            request,
            client,
            tmp_path,
            canonical,
            version_id,
            reader,
            monkeypatch,
        )
        artifact_writer = SQLiteStrategyArtifactWriter(pool)
        artifact_writer.init_schema()
        artifacts = StrategyArtifactService(
            SQLiteStrategyArtifactReader(pool), artifact_writer
        )
        spec = replace(
            runtime_support._make_strategy_spec(
                asset_class="stock", template="stock_selection", universe="cn_stock"
            ),
            benchmark=benchmark,
        )
        strategy = replace(
            runtime_support._make_published_strategy_runtime(spec, version=1),
            pipeline=StrategyPipeline(
                (
                    _HoldHalf(
                        (lambda: canonical.revoke(version_id, "incorrect source"))
                        if revoke == "during"
                        else None
                    ),
                )
            ),
            compiled_expressions=FactorBridge().compile_and_validate(
                expressions=("close",), weights=(1.0,)
            ),
        )
        builder = MagicMock()
        builder.build_published_runtime.return_value = strategy
        _assert_publication_preflight(
            builder, canonical, metadata, strategy, version_id
        )
        # Published identities remain sufficient without mutable source lookup.
        metadata.instrument.get_instrument.side_effect = AssertionError(
            "mutable identity read"
        )
        metadata.instrument.get_source_ticker.side_effect = AssertionError(
            "mutable mapping read"
        )
        metadata.resolve_instrument_id.side_effect = AssertionError(
            "mutable benchmark resolution"
        )
        metadata.universe.get_universe_detail.side_effect = AssertionError(
            "mutable pool read"
        )
        reports = []
        for run_id, start, end in (
            ("first", "2014-10-13", "2014-10-24"),
            ("restarted", "2014-10-12", "2014-10-26"),
        ):
            runtime = BacktestRuntimeBuilder(
                strategy_runtime_builder=builder,
                metadata_service=metadata,
                canonical_data=CanonicalDataService(canonical.root),
                artifact_service=artifacts,
                evidence_layout=ArtifactFileLayout(tmp_path / "evidence"),
            ).build_published_runtime(
                config=BacktestCatalogRequestConfig(
                    strategy_id=spec.strategy_id,
                    run_id=run_id,
                    historical_reconstruction=historical,
                    data_catalog_identities=(f"canonical:{version_id}",)
                    if run_id == "restarted"
                    else (),
                    start_date=start,
                    end_date=end,
                    initial_cash=100_000,
                )
            )
            service = BacktestService(
                runtime.config,
                runtime.pipeline,
                runtime.planner,
                runtime.brokerage,
                runtime.pre_trade_check,
                runtime.data_feed,
                BacktestServiceOptions(
                    fee_model=runtime.fee_model,
                    slippage_model=runtime.slippage_model,
                    rule_provider=runtime.rule_provider,
                    artifact_service=artifacts,
                    evidence_layout=ArtifactFileLayout(tmp_path / "strategy-artifacts"),
                    display_map=runtime.display_map,
                    compiled_expressions=runtime.compiled_expressions,
                    validate_inputs=runtime.validate_inputs,
                ),
            )
            if revoke is not None:
                if revoke == "before":
                    canonical.revoke(version_id, "incorrect source")
                with pytest.raises(AppBuilderError, match="revoked: incorrect source"):
                    service.run()
                return
            _assert_daily_matches_backtest(
                builder, canonical, spec, version_id, runtime
            )
            reports.append(service.run())
            if run_id == "first":
                _publish_corrected_prices(canonical, version_id)
            _assert_saved_input_evidence(
                run_id, artifacts, canonical, version_id, tmp_path, (start, end)
            )
            assert runtime.brokerage.get_account().positions
            assert runtime.brokerage.get_account().cash.available < 100_000
        assert all(
            report.strategy_decision_dates == ("2014-10-13",) for report in reports
        )
        trades = [
            [
                (
                    t.instrument_id,
                    t.entry_date,
                    t.entry_price,
                    t.quantity,
                    t.fees,
                    t.exit_date,
                    t.exit_price,
                    t.net_pnl,
                )
                for t in report.trade_log
            ]
            for report in reports
        ]
        assert trades[0] == trades[1]
        assert reports[0].final_account_state == reports[1].final_account_state
        _assert_durable_run_files(pool, artifact_writer, tmp_path, reports)
        _assert_public_replay_keeps_version(
            pool, tmp_path, metadata, builder, canonical, artifacts, version_id
        )
    finally:
        pool.close()


def _assert_durable_run_files(
    pool: SQLitePool,
    writer: SQLiteStrategyArtifactWriter,
    root: Path,
    reports: list[BacktestReport],
) -> None:
    report = reports[0]
    assert report.nav_series == reports[1].nav_series
    reopened = StrategyArtifactService(
        SQLiteStrategyArtifactReader(pool), writer
    ).get_artifact(f"artifact-{report.run_id}")
    assert reopened is not None
    directory = root / "strategy-artifacts" / "backtest-reports" / report.run_id
    assert root / "strategy-artifacts" / reopened.file_path == directory
    reader = BacktestArtifactReader()
    saved_report = reader.read_json(str(directory / "backtest_report.json"))
    assert saved_report is not None
    assert saved_report["final_nav"] == report.final_nav
    nav = reader.read_parquet(str(directory / "nav.parquet"))
    fills = reader.read_parquet(str(directory / "fill_log.parquet"))
    assert nav is not None
    assert nav["nav"].to_list() == [value for _, value in report.nav_series]
    assert fills is not None
    assert fills.height == len(report.fill_log) > 0


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("industry", ["visible", "future", "absent"])
def test_published_industry_reaches_real_neutralization(tmp_path, industry):
    """Source disclosure dates survive publication and guard the actual consumer."""
    from ditto_strategy.alpha.templates.stock_selection_trend_stages import (
        MultiFactorSignalStage,
    )

    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    try:
        frames = _frames()
        if industry != "absent":
            frames["industry_mapping"] = pl.DataFrame(
                {
                    "instrument_id": ["000002.SZ"] * 3,
                    "industry_id": ["801010.SI", "801010.SI", "801020.SI"],
                    "industry_date": [date(2010, 1, 1)] * 2 + [date(2014, 10, 16)],
                    "effective_to": [None, date(2014, 10, 16), None],
                    "knowledge_date": [
                        date(2014, 10, 10),
                        date(2014, 10, 16),
                        date(2014, 10, 16),
                    ],
                    "industry_level": [1] * 3,
                    "classification_version": ["SW2021"] * 3,
                    "source": ["sw"] * 3,
                }
            )
            if industry == "future":
                frames["industry_mapping"] = (
                    frames["industry_mapping"]
                    .with_columns(pl.lit(date(2014, 10, 16)).alias("knowledge_date"))
                    .tail(2)
                )
        if industry != "absent":
            frames["industry_mapping"] = pl.concat(
                [
                    frames["industry_mapping"],
                    frames["industry_mapping"]
                    .head(1)
                    .with_columns(
                        pl.lit("000003.SZ").alias("instrument_id"),
                        pl.lit("999999.SI").alias("industry_id"),
                    ),
                ]
            )
        snapshots = _retain(client, tmp_path, frames)
        metadata = make_metadata("stock")
        metadata.universe.get_constituent_history.return_value = [
            {
                "instrument_id": 1000001,
                "effective_from": "2010-01-01",
                "effective_to": None,
            }
        ]
        metadata.instrument.get_ticker_aliases.return_value = [
            ("000001.SZ", 1000001, True),
            ("000002.SZ", 1000001, False),
        ]
        canonical = CanonicalDataService(tmp_path / "canonical")
        prepare = PrepareCanonicalHistory(
            metadata,
            snapshots,
            canonical,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
        )
        prepare.run(
            HistoryPreparationRequest(
                "cn_stock",
                "stock",
                "2014-09-01",
                "2014-10-24",
                "2014-10-13",
                include_classification=industry != "absent",
            )
        )
        spec = replace(
            runtime_support._make_strategy_spec(
                asset_class="stock", template="stock_selection", universe="cn_stock"
            ),
            benchmark=None,
            params={},
        )
        strategy = replace(
            runtime_support._make_published_strategy_runtime(spec, version=1),
            pipeline=StrategyPipeline(
                (MultiFactorSignalStage(neutralize_by="sector_id"), _HoldHalf())
            ),
            compiled_expressions=FactorBridge().compile_and_validate(
                expressions=("close",), weights=(1.0,)
            ),
        )
        builder = MagicMock()
        builder.build_published_runtime.return_value = strategy
        metadata.instrument.get_stock_industry.side_effect = AssertionError(
            "mutable industry read"
        )
        writer = SQLiteStrategyArtifactWriter(pool)
        writer.init_schema()
        artifacts = StrategyArtifactService(SQLiteStrategyArtifactReader(pool), writer)
        runtime_builder = BacktestRuntimeBuilder(
            strategy_runtime_builder=builder,
            metadata_service=metadata,
            canonical_data=CanonicalDataService(canonical.root),
            artifact_service=artifacts,
            evidence_layout=ArtifactFileLayout(tmp_path / "evidence"),
        )
        config = BacktestCatalogRequestConfig(
            strategy_id=spec.strategy_id,
            run_id="industry",
            start_date="2014-10-13",
            end_date="2014-10-17",
            initial_cash=100_000,
        )
        if industry != "visible":
            with pytest.raises(
                (ValueError, AppBuilderError), match=r"industry_mapping|classification"
            ):
                runtime_builder.build_published_runtime(config=config)
            record = artifacts.get_artifact("industry:historical_inputs")
            assert record is not None
            assert record.metadata["input_status"] == "blocked"
            if industry == "future":
                rows = pl.read_parquet(
                    tmp_path / "evidence" / record.file_path / "participation.parquet"
                )
                assert rows.height > 0
                assert rows["execution_rule"].null_count() == 0
            return
        runtime = runtime_builder.build_published_runtime(config=config)
        iid = InstrumentId(1000001)
        assert (
            runtime.data_feed.get_classification_snapshot([iid], date(2014, 10, 15))[
                "sector_id"
            ].item()
            == "801010.SI"
        )
        assert (
            runtime.data_feed.get_classification_snapshot([iid], date(2014, 10, 16))[
                "sector_id"
            ].item()
            == "801020.SI"
        )
        report = BacktestService(
            runtime.config,
            runtime.pipeline,
            runtime.planner,
            runtime.brokerage,
            runtime.pre_trade_check,
            runtime.data_feed,
            BacktestServiceOptions(
                fee_model=runtime.fee_model,
                slippage_model=runtime.slippage_model,
                rule_provider=runtime.rule_provider,
                compiled_expressions=runtime.compiled_expressions,
                validate_inputs=runtime.validate_inputs,
            ),
        ).run()
        assert report.fill_log
    finally:
        pool.close()


@pytest.mark.integration
@pytest.mark.parametrize("withdraw", [False, True])
def test_incremental_source_correction_matches_clean_preparation(
    tmp_path, monkeypatch, withdraw
):
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    try:
        frames = _frames()
        reader = _retain(client, tmp_path, frames)
        metadata = make_metadata("stock")
        metadata.universe.get_constituent_history.return_value = [
            {
                "instrument_id": 1000001,
                "effective_from": "2010-01-01",
                "effective_to": None,
            }
        ]
        metadata.instrument.get_ticker_aliases.return_value = [
            ("000001.SZ", 1000001, True)
        ]
        request = HistoryPreparationRequest(
            universe="cn_stock",
            asset_class="stock",
            start="2014-09-01",
            end="2014-10-17",
            trading_from="2014-10-13",
            benchmark={"000300.SH": InstrumentId(9000001)},
        )

        def prepare(service):
            job = PrepareCanonicalHistory(
                metadata,
                reader,
                service,
                DataSourceSettings(),
                FreezeScratchLayout(tmp_path / "scratch"),
                ResearchExecutionSettings(
                    code_version="a" * 40, environment_lock_hash="b" * 64
                ),
            )
            return service.bind(job.run(request))

        canonical = CanonicalDataService(tmp_path / "incremental")
        original = prepare(canonical)
        revised = frames["index_daily"].with_columns(pl.lit(12.0).alias("close"))
        _retain(
            client,
            tmp_path,
            {"index_daily": revised},
            receipt=_RECEIPT + timedelta(hours=2),
        )
        observed = []
        read = reader.read

        def record(snapshot_id, **kwargs):
            result = read(snapshot_id, **kwargs)
            if (
                withdraw
                and result.snapshot.dataset_id == "index_daily"
                and "index_daily" not in observed
            ):
                canonical.revoke(original.version_id, "withdrawn during build")
            observed.append(result.snapshot.dataset_id)
            return result

        with monkeypatch.context() as tracked:
            tracked.setattr(reader, "read", record)
            if withdraw:
                with pytest.raises(ValueError, match="withdrawn during build"):
                    prepare(canonical)
                assert canonical.current_for_preparation("cn_stock") is None
                return
            incremental = prepare(canonical)
        assert "index_daily" in observed
        cutoff = "2014-10-14"
        # A resumed report retains its own pre-checkpoint index after a revision.
        for publication in (original, incremental):
            provider = FrozenHistoryProvider.from_publication(canonical, publication)
            previous = provider.restored_benchmark_closes(
                InstrumentId(9000001), [cutoff]
            )
            assert list(previous) == [cutoff]
            expected = (
                canonical.read(publication, "index_daily")
                .filter(pl.col("trade_date") == date.fromisoformat(cutoff))["close"]
                .item()
            )
            assert previous[cutoff] == expected
            with pytest.raises(AppBuilderError, match="invalid restored benchmark"):
                provider.restored_benchmark_closes(
                    InstrumentId(9000001), [cutoff, "2014-10-12"]
                )

        assert {"adj_factor", "stock_limit", "stock_status", "calendar"}.isdisjoint(
            observed
        )
        assert original.version_id != incremental.version_id
        assert canonical.read(incremental, "index_daily")[
            "close"
        ].unique().to_list() == [12.0]

        full = prepare(CanonicalDataService(tmp_path / "independent"))
        assert incremental.manifest.inputs.context == full.manifest.inputs.context
        assert (
            incremental.manifest.inputs.source_observations
            == full.manifest.inputs.source_observations
        )
        assert incremental.manifest.datasets == full.manifest.datasets
    finally:
        pool.close()


@pytest.mark.integration
@pytest.mark.parametrize("volume_value", [2**53, 2**53 + 1])
@pytest.mark.parametrize("spill_years", [False, True])
def test_narrowing_history_restores_native_year_schema_and_large_integer(
    tmp_path, monkeypatch, volume_value, spill_years
):
    if spill_years:
        monkeypatch.setattr(
            "ditto_application.processes.ingestion.frozen_history._SPILL_CELL_THRESHOLD",
            130,
        )
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    try:
        calendar = pl.DataFrame(
            {
                "trade_date": pl.date_range(
                    date(2014, 9, 1), date(2015, 2, 28), eager=True
                )
            }
        ).with_columns((pl.col("trade_date").dt.weekday() <= 5).alias("is_open"))
        sessions = calendar.filter("is_open").select("trade_date")
        for name, frame in _frames().items():
            if name in ("calendar", "dividend"):
                first = "1991-04-03" if name == "dividend" else "2014-09-01"
                _retain(
                    client,
                    tmp_path,
                    {name: calendar if name == "calendar" else frame},
                    window=(first, "2015-02-28"),
                )
                continue
            columns = [
                key
                for key in frame.columns
                if key not in ("trade_date", "knowledge_date")
            ]
            spanning = sessions.join(frame.select(columns).head(1), how="cross")
            if "knowledge_date" in frame.columns:
                spanning = spanning.with_columns(
                    (pl.col("trade_date") + timedelta(days=1)).alias("knowledge_date")
                )
            for year, start, end in [
                (2014, "2014-09-01", "2014-12-31"),
                (2015, "2015-01-01", "2015-02-28"),
            ]:
                part = spanning.filter(pl.col("trade_date").dt.year() == year)
                if name == "index_daily":
                    part = part.with_columns(
                        pl.lit(
                            volume_value, dtype=pl.Int64 if year == 2014 else pl.Float64
                        ).alias("volume")
                    )
                reader = _retain(client, tmp_path, {name: part}, window=(start, end))
        metadata = make_metadata("stock")
        metadata.universe.get_constituent_history.return_value = [
            {
                "instrument_id": 1000001,
                "effective_from": "2010-01-01",
                "effective_to": None,
            }
        ]
        metadata.instrument.get_ticker_aliases.return_value = [
            ("000001.SZ", 1000001, True)
        ]

        def prepare(service, end):
            job = PrepareCanonicalHistory(
                metadata,
                reader,
                service,
                DataSourceSettings(),
                FreezeScratchLayout(tmp_path / "scratch"),
                ResearchExecutionSettings(
                    code_version="a" * 40, environment_lock_hash="b" * 64
                ),
            )
            return service.bind(
                job.run(
                    HistoryPreparationRequest(
                        "cn_stock",
                        "stock",
                        "2014-09-01",
                        end,
                        "2014-10-13",
                        benchmark={"000300.SH": InstrumentId(9000001)},
                    )
                )
            )

        inc = CanonicalDataService(tmp_path / "incremental")
        if volume_value == 2**53:
            prepare(inc, "2015-01-15")
        else:
            prior = prepare(inc, "2014-12-31")
            with pytest.raises(AppBuilderError, match=r"numeric precision.*volume"):
                prepare(inc, "2015-01-15")
            assert inc.bind(scope_key="cn_stock").version_id == prior.version_id
        narrow = prepare(inc, "2014-12-31")
        clean = prepare(CanonicalDataService(tmp_path / "clean"), "2014-12-31")
        assert narrow.manifest.datasets == clean.manifest.datasets
        volume = inc.read(narrow, "index_daily")["volume"]
        assert volume.dtype == pl.Int64
        assert volume.unique().to_list() == [volume_value]
    finally:
        pool.close()


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("annual", [False, True])
def test_formal_preparation_publishes_issuer_lookback_proof_without_prices(
    tmp_path, monkeypatch, annual
):
    if annual:
        monkeypatch.setattr(
            "ditto_application.processes.ingestion.frozen_history._SPILL_CELL_THRESHOLD",
            100,
        )
    ticker, iid = "000693.SZ", 1005655
    frames = _frames()
    for name, frame in frames.items():
        if "source_ticker" in frame.columns:
            frames[name] = frame.with_columns(pl.lit(ticker).alias("source_ticker"))
    days = [date(2013, 1, day) for day in (4, 7, 8, 9, 10)]
    earlier = pl.DataFrame(
        {"trade_date": pl.date_range(date(2013, 1, 1), date(2014, 8, 31), eager=True)}
    ).with_columns(pl.col("trade_date").is_in(days).alias("is_open"))
    frames["calendar"] = pl.concat([earlier, frames["calendar"]])
    status = frames["stock_status"]
    frames["stock_status"] = pl.concat(
        [status, status.head(1).with_columns(pl.lit(days[0]).alias("trade_date"))]
    )
    metadata = make_metadata("stock")
    metadata.universe.get_constituent_history.return_value = [
        {"instrument_id": iid, "effective_from": "2010-01-01", "effective_to": None}
    ]
    metadata.instrument.get_instrument.side_effect = None
    metadata.instrument.get_instrument.return_value = {
        "ticker": ticker[:6],
        "exchange": "SZSE",
        "asset_class": "stock",
        "list_date": "1997-02-26",
    }
    metadata.instrument.get_source_ticker.side_effect = None
    metadata.instrument.get_source_ticker.return_value = ticker
    metadata.instrument.get_ticker_aliases.return_value = [(ticker, iid, True)]
    clock = MagicMock(wraps=datetime)
    clock.now.return_value = datetime(2026, 11, 19, tzinfo=UTC)
    monkeypatch.setattr(
        "ditto_application.processes.ingestion.prepare_history.datetime", clock
    )
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        client = SQLiteClient(pool)
        distributions = frames.pop("dividend")
        _retain(client, tmp_path, {"dividend": distributions})
        reader = _retain(client, tmp_path, frames, window=("2013-01-01", "2014-11-30"))
        catalog = CanonicalDataService(tmp_path / "canonical")
        prepare = PrepareCanonicalHistory(
            metadata,
            reader,
            catalog,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
        )
        request = HistoryPreparationRequest(
            "cn_stock", "stock", "2013-01-01", "2014-10-17", "2014-10-13"
        )
        version = prepare.run(request)
        assert prepare.run(request) == version
        bound = catalog.bind(version)
        proof = catalog.read(bound, "warmup_suspensions").sort("trade_date")
        assert proof.select("trade_date", "vendor_status_conflict").rows() == [
            (day, day == days[0]) for day in days
        ]
        assert set(proof["source_snapshot_id"]) <= set(
            bound.manifest.inputs.source_observations
        )
        assert (
            proof["vendor_status_snapshot_id"][0]
            in bound.manifest.inputs.source_observations
        )
        assert proof["vendor_status_snapshot_id"][1] is None
        for name in ("stock_daily", "stock_execution", "adj_factor"):
            assert (
                catalog.read(bound, name)
                .filter(pl.col("trade_date").is_in(days))
                .is_empty()
            )
        assert catalog.read(bound, "stock_status").filter(
            pl.col("trade_date").is_in(days)
        )["is_suspended"].to_list() == [False]
        # The same missing day cannot seed factor and price checks on the first trade.
        with pytest.raises(AppBuilderError, match="2013-01-10"):
            prepare.run(replace(request, trading_from="2014-09-01"))
        assert catalog.bind(scope_key="cn_stock").version_id == version
    finally:
        pool.close()


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("missing_mapping", [None, "financial", "dividend", "empty"])
def test_disclosures_follow_dated_code_through_rename(tmp_path, missing_mapping):
    old, new, iid = "000001.SZ", "001872.SZ", 1000001
    change = date(2014, 10, 15)
    frames = _frames()

    def report(symbol, day, profit):
        return {
            "source_ticker": symbol,
            "report_date": date(2014, 6, 30),
            "knowledge_date": day,
            "net_profit": profit,
            "revenue": 100.0,
            "eps": profit,
        }

    frames["income_statement"] = pl.DataFrame(
        [
            report(old, date(2014, 10, 13), 1.0),
            report(new, date(2014, 10, 13), 999.0),
            report(old, change, 999.0),
            report(new, change, 2.0),
        ]
    )
    frames["balance_sheet"] = frames["income_statement"].select(
        "source_ticker",
        "report_date",
        "knowledge_date",
        pl.lit(10.0).alias("net_assets"),
    )
    dividend = _frames_with_execution_conflict(
        date(2014, 10, 17), "unverified_corporate_action"
    )["dividend"].with_columns(
        pl.lit(new).alias("source_ticker"),
        pl.lit(change).alias("knowledge_date"),
        pl.lit(change).alias("implementation_date"),
        pl.lit(date(2014, 10, 16)).alias("record_date"),
        pl.lit(date(2014, 10, 20)).alias("pay_date"),
    )
    frames["dividend"] = pl.concat([frames["dividend"], dividend])
    if missing_mapping in {"empty", "dividend"}:
        for name in ("income_statement", "balance_sheet"):
            frames[name] = frames[name].filter(pl.col("knowledge_date") != change)
    if missing_mapping == "empty":
        frames["dividend"] = _frames()["dividend"]
    for name in ("stock_daily", "stock_status", "stock_limit", "adj_factor"):
        frames[name] = frames[name].with_columns(
            pl.when(pl.col("trade_date") >= change)
            .then(pl.lit(new))
            .otherwise("source_ticker")
            .alias("source_ticker")
        )
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        metadata = make_metadata("stock")
        metadata.universe.get_constituent_history.return_value = [
            {"instrument_id": iid, "effective_from": "2010-01-01", "effective_to": None}
        ]
        metadata.instrument.get_ticker_aliases.return_value = [
            (new, iid, True),
        ]
        metadata.instrument.retired_ticker_instruments.return_value = {iid}
        metadata.instrument.get_source_tickers.side_effect = (
            lambda instrument_id, *, source, asofs, cutoff: {
                d: None
                if missing_mapping and d == change.isoformat()
                else new
                if d >= change.isoformat()
                else old
                for d in asofs
            }
        )
        if missing_mapping is None:
            _retain(
                SQLiteClient(pool),
                tmp_path,
                {"income_statement": None},
                receipt=_RECEIPT + timedelta(hours=1),
                window=("2014-10-17", "2014-10-17"),
            )
        # This fixture tests identity at each disclosure, with pre-existing receipts.
        _retain(
            SQLiteClient(pool),
            tmp_path,
            {name: frames.pop(name) for name in ("income_statement", "balance_sheet")},
            receipt=datetime(2014, 10, 12, 12, tzinfo=UTC),
        )
        canonical = CanonicalDataService(tmp_path / "canonical")
        prepare = PrepareCanonicalHistory(
            metadata,
            _retain(SQLiteClient(pool), tmp_path, frames),
            canonical,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
        )
        request = HistoryPreparationRequest(
            "cn_stock",
            "stock",
            "2014-09-01",
            "2014-10-24",
            "2014-10-13",
            include_fundamentals=True,
        )
        if missing_mapping in {"financial", "dividend"}:
            expected = (
                "income_statement" if missing_mapping == "financial" else "dividend"
            )
            with pytest.raises(
                AppBuilderError,
                match=f"unresolved issuer identity for retained {expected}",
            ):
                prepare.run(request)
            return
        bound = canonical.bind(prepare.run(request))
        assert "disclosure_code_periods" not in metadata.universe.get_universe_detail(
            "cn_stock"
        )
        if missing_mapping == "empty":
            sample_pool = bound.manifest.inputs.context["sample_pool"]
            assert isinstance(sample_pool, dict)
            assert sample_pool["disclosure_code_gaps"] == [
                {
                    "instrument_id": iid,
                    "start": change.isoformat(),
                    "end": change.isoformat(),
                }
            ]
            return
        if missing_mapping is None:
            sources = bound.manifest.inputs.context["sources"]
            assert isinstance(sources, list)
            assert any(
                isinstance(row, dict)
                and row.get("dataset") == "income_statement"
                and row.get("request_end") == "2014-10-17"
                and row.get("rows") == 0
                and row.get("verified") is True
                for row in sources
            )
        assert canonical.read(bound, "income_statement").sort("knowledge_date").select(
            "source_ticker", "net_profit"
        ).rows() == [(old, 1.0), (new, 2.0)]
        dividends = bound.manifest.inputs.context["cash_dividends"]
        assert isinstance(dividends, list)
        assert len(dividends) == 1
        event = dividends[0]
        assert isinstance(event, dict)
        assert (event["source_ticker"], event["ex_date"]) == (new, "2014-10-17")
    finally:
        pool.close()


@pytest.mark.integration
def test_sharded_publication_preserves_every_security_and_precision_observation(
    tmp_path, monkeypatch
):
    tickers = {1000001: "000001.SZ", 1000002: "000002.SZ"}
    frames = _frames_with_execution_conflict(date(2014, 10, 15), "precision")
    for name, frame in frames.items():
        if name not in {"calendar", "index_daily"}:
            frames[name] = pl.concat(
                [frame, frame.with_columns(pl.lit("000002.SZ").alias("source_ticker"))]
            )
    metadata = make_metadata("stock")
    metadata.universe.get_constituent_history.return_value = [
        {"instrument_id": iid, "effective_from": "2010-01-01", "effective_to": None}
        for iid in tickers
    ]
    metadata.instrument.get_instrument.side_effect = lambda iid: {
        "ticker": tickers[iid][:6],
        "exchange": "SZSE",
        "asset_class": "stock",
        "list_date": "1991-04-03",
    }
    metadata.instrument.get_source_ticker.side_effect = lambda iid, *_: tickers[iid]
    metadata.instrument.get_ticker_aliases.return_value = [
        (t, i, True) for i, t in tickers.items()
    ]
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        snapshots = _retain(SQLiteClient(pool), tmp_path, frames)

        def publish(tag):
            catalog = CanonicalDataService(tmp_path / tag)
            prepare = PrepareCanonicalHistory(
                metadata,
                snapshots,
                catalog,
                DataSourceSettings(),
                FreezeScratchLayout(tmp_path / "scratch"),
                ResearchExecutionSettings(
                    code_version="a" * 40, environment_lock_hash="b" * 64
                ),
            )
            bound = catalog.bind(
                prepare.run(
                    HistoryPreparationRequest(
                        "cn_stock", "stock", "2014-09-01", "2014-10-24", "2014-10-13"
                    )
                )
            )
            return catalog, bound

        _, eager = publish("eager")
        monkeypatch.setattr(
            "ditto_application.processes.ingestion.prepare_history._EXECUTION_BATCH_CELLS",
            1,
        )
        catalog, sharded = publish("shards")
        assert catalog.read(sharded, "factor_precision_differences").height == 2
        assert eager.manifest.datasets == sharded.manifest.datasets
        assert (
            eager.manifest.inputs.source_observations
            == sharded.manifest.inputs.source_observations
        )
    finally:
        pool.close()


@pytest.mark.integration
def test_daily_close_keeps_the_previous_release_until_missing_benchmark_is_repaired(
    tmp_path,
):
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    day = "2014-10-20"
    try:
        frames = _frames()
        benchmark = frames["index_daily"]
        frames["index_daily"] = benchmark.filter(
            pl.col("trade_date") < date.fromisoformat(day)
        )
        reader = _retain(client, tmp_path, frames)
        metadata = make_metadata("stock")
        metadata.calendar.is_trading_day.return_value = True
        metadata.calendar.list_calendar_range.return_value = pl.DataFrame(
            {"trade_date": [day]}
        )
        metadata.list_trading_days.return_value = [day]
        metadata.universe.get_constituent_history.return_value = [
            {
                "instrument_id": 1000001,
                "effective_from": "2010-01-01",
                "effective_to": None,
                "source": "instrument_registry",
            }
        ]
        metadata.find_securities.return_value = pl.DataFrame(
            {
                "instrument_id": [1000001],
                "exchange": ["SZSE"],
                "list_date": ["2010-01-01"],
                "delist_date": [None],
                "source": ["tushare"],
                "source_ticker": ["000001.SZ"],
            }
        )
        metadata.instrument.get_ticker_aliases.return_value = [
            ("000001.SZ", 1000001, True)
        ]
        canonical = CanonicalDataService(tmp_path / "canonical")
        prepare = PrepareCanonicalHistory(
            metadata,
            reader,
            canonical,
            DataSourceSettings(),
            FreezeScratchLayout(tmp_path / "scratch"),
            ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
        )
        original = prepare.run(
            HistoryPreparationRequest(
                "csi_a_share",
                "stock",
                "2014-09-01",
                "2014-10-17",
                "2014-10-13",
                benchmark={"000300.SH": InstrumentId(9000001)},
            )
        )
        advance = AdvanceAShareHistory(metadata, canonical, prepare)
        publication_times: list[datetime] = []
        with pytest.raises(AppBuilderError, match="missing benchmark sessions"):
            advance.run(day, on_publish=publication_times.append)
        assert publication_times == []
        assert canonical.bind(scope_key="csi_a_share").version_id == original
        end = date.fromisoformat(day)
        _retain(
            client,
            tmp_path,
            {"index_daily": benchmark.filter(pl.col("trade_date") == end)},
            receipt=_RECEIPT + timedelta(hours=1),
            window=(day, day),
        )
        version_id = advance.run(day, on_publish=publication_times.append)
        bound = canonical.bind(scope_key="csi_a_share")
        assert bound.version_id == version_id != original
        assert bound.manifest.inputs.context["end"] == day
        assert len(publication_times) == 1
        assert advance.run(day, on_publish=publication_times.append) == version_id
        assert len(publication_times) == 1
        assert canonical.bind(original).manifest.inputs.context["end"] == "2014-10-17"
    finally:
        pool.close()
