"""Recent receipts must reach the ordinary consumer without future disclosures."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch

import polars as pl
import pytest
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.fundamental_snapshot import (
    build_fundamental_snapshot_fn,
)
from ditto_application.processes.ingestion import (
    frozen_history as frozen_history_module,
)
from ditto_application.processes.ingestion.frozen_history import (
    _PRECISION_EVIDENCE_COLUMNS,
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_backtest.data_feed import (
    FeedInputRequirements,
    ProviderBackedDataFeed,
    SnapshotProviders,
)
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.snapshot_reader import SnapshotContents, SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotDraft
from ditto_data.config.data_source import DividendAmountRuling
from ditto_data.provider import BarQuery
from ditto_data.services.canonical_data import PublicationInputs
from ditto_data.services.cash_dividends import (
    DIFFERENTIAL_DISTRIBUTION_REFERENCES,
    ISSUER_CASH_DIVIDENDS,
    implemented_cash_dividends,
)
from ditto_data.storage.fundamental.financial.income_statement_reader import (
    IncomeStatementReader,
)
from ditto_data.storage.fundamental.specs import INCOME_STATEMENT_SPEC
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.accounting.conversions import ShareConversion

pytestmark = pytest.mark.pit
_RECEIPT = datetime(2026, 11, 9, tzinfo=UTC)
_IID = InstrumentId(2_000_001)


def _eager(frame: pl.DataFrame | pl.LazyFrame) -> pl.DataFrame:
    """Narrow a frozen frame handle to its in-memory DataFrame form (local-002)."""
    return frame.collect() if isinstance(frame, pl.LazyFrame) else frame


def _provider(
    *,
    future_close: float = 999.0,
    newer: str | None = None,
    stock: bool = False,
    halted: bool = False,
    start: str = "2014-10-13",
    prior_quote: bool = True,
    revised_eps: float | None = None,
    revision_observed_at: datetime | None = None,
    original_reobserved_at: datetime | None = None,
    financial_report_types: tuple[str, str] | None = None,
    etf_reference: pl.DataFrame | None = None,
    etf_share_conversions: pl.DataFrame | None = None,
):
    days = [date(2014, 10, 13) + timedelta(days=i) for i in range(5)]
    bars = pl.DataFrame(
        {
            "source_ticker": ["510300.SH"] * 5,
            "trade_date": days,
            "knowledge_date": [day + timedelta(days=1) for day in days],
            "open": [10.0] * 5,
            "high": [11.0] * 5,
            "low": [9.0] * 5,
            "close": [10.0] * 4 + [future_close],
            "pre_close": [10.0] * 5,
            "volume": [1000.0] * 5,
            "amount": [100.0] * 5,
        }
    )
    frames = {
        "etf_daily": bars,
        "fund_adj": bars.select(
            "source_ticker", "trade_date", "knowledge_date"
        ).with_columns(pl.lit(1.0).alias("adj_factor")),
        "calendar": pl.DataFrame({"trade_date": days, "is_open": [True] * 5}),
        "income_statement": pl.DataFrame(
            {
                "source_ticker": ["510300.SH"] * 2,
                "report_date": [date(2014, 6, 30)] * 2,
                "knowledge_date": [days[0], days[-1]],
                "net_profit": [10.0, future_close],
                "revenue": [100.0, 100.0],
                "eps": [1.0, future_close],
            }
        ),
        "balance_sheet": pl.DataFrame(
            {
                "source_ticker": ["510300.SH"],
                "report_date": [date(2014, 6, 30)],
                "knowledge_date": [days[0]],
                "net_assets": [100.0],
            }
        ),
    }
    if stock:
        frames["stock_daily"] = frames.pop("etf_daily")
        frames["adj_factor"] = frames.pop("fund_adj")
        execution = bars.select("source_ticker", "trade_date")
        frames["stock_status"] = execution.with_columns(
            pl.col("trade_date").is_in(days[1:3]).alias("is_suspended")
            if halted
            else pl.lit(False).alias("is_suspended"),
            pl.lit("").alias("suspend_timing"),
            pl.lit(False).alias("is_st"),
            pl.lit("L").alias("list_status"),
        )
        frames["stock_limit"] = execution.with_columns(
            pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
        )
        if halted:
            for dataset in ("stock_daily", "stock_limit"):
                frames[dataset] = frames[dataset].filter(
                    ~pl.col("trade_date").is_in(days[1:3])
                )
        if not prior_quote:
            frames["stock_daily"] = frames["stock_daily"].filter(
                pl.col("trade_date") != days[0]
            )
        frames = {
            dataset: frame.with_columns(pl.lit("000001.SZ").alias("source_ticker"))
            if "source_ticker" in frame.columns
            else frame
            for dataset, frame in frames.items()
        }
    if etf_reference is not None:
        frames["etf_reference"] = etf_reference
    if etf_share_conversions is not None:
        frames["etf_share_conversions"] = etf_share_conversions
    if financial_report_types is not None:
        frames["income_statement"] = frames["income_statement"].with_columns(
            pl.Series("source_report_type", financial_report_types),
            pl.Series("knowledge_date", [days[0], days[2]]),
        )
    snapshots = []
    contents = {}
    for index, (dataset, frame) in enumerate(frames.items()):
        receipt = (
            _RECEIPT
            if financial_report_types is not None and dataset == "income_statement"
            else datetime(2014, 10, 13, 12, tzinfo=UTC)
            if revised_eps is not None and dataset == "income_statement"
            else datetime(2014, 10, 12, 12, tzinfo=UTC)
            if dataset in {"income_statement", "balance_sheet"}
            else _RECEIPT
        )
        snapshot = ProviderSnapshot.create(
            ProviderSnapshotDraft(
                dataset_id=dataset,
                source="config"
                if dataset in {"etf_reference", "etf_share_conversions"}
                else "tushare",
                request_start="2026-11-09"
                if dataset in {"etf_reference", "etf_share_conversions"}
                else "2014-10-13",
                request_end="2026-11-09"
                if dataset in {"etf_reference", "etf_share_conversions"}
                else "2014-10-17",
                schema_version=f"{dataset}.v1",
                checksum=f"{index:032x}",
                canonical_asset=DataAssetRef(dataset, "market"),
                request_parameters_hash="f" * 32,
                response_metadata=(),
                row_count=frame.height,
                payload_uri=f"{dataset}.parquet",
                payload_retained=True,
                created_at=receipt,
            )
        )
        snapshots.append(snapshot)
        contents[snapshot.snapshot_id] = SnapshotContents(
            snapshot, None, snapshot.created_at, frame
        )
    if revised_eps is not None:
        original = next(s for s in snapshots if s.dataset_id == "income_statement")
        if original_reobserved_at is not None:
            seen_again = replace(
                original, observations=(original.created_at, original_reobserved_at)
            )
            snapshots[snapshots.index(original)] = seen_again
            contents[original.snapshot_id] = replace(
                contents[original.snapshot_id], snapshot=seen_again
            )
        revision = replace(
            original,
            row_count=1,
            checksum="7" * 32,
            created_at=datetime(2014, 10, 14, 12, tzinfo=UTC),
            observations=(revision_observed_at,)
            if revision_observed_at is not None
            else (),
        )
        revision = replace(revision, snapshot_id=revision.expected_snapshot_id())
        snapshots.append(revision)
        contents[revision.snapshot_id] = SnapshotContents(
            revision,
            original.snapshot_id,
            revision.created_at,
            frames["income_statement"]
            .head(1)
            .with_columns(pl.lit(revised_eps).alias("eps")),
        )
    if newer:
        original = snapshots[0]
        # A newer request with different bytes must shadow, not fill from old data.
        draft = ProviderSnapshotDraft(
            dataset_id=original.dataset_id,
            source=original.source,
            request_start=original.request_start,
            request_end=original.request_end,
            schema_version=original.schema_version,
            checksum="e" * 32,
            canonical_asset=original.canonical_asset,
            request_parameters_hash=original.request_parameters_hash,
            response_metadata=(),
            row_count=0,
            payload_uri="empty.parquet",
            payload_retained=True,
            created_at=_RECEIPT + timedelta(seconds=1),
        )
        revision = ProviderSnapshot.create(draft)
        snapshots.append(revision)
        contents[revision.snapshot_id] = SnapshotContents(
            revision, original.snapshot_id, revision.created_at, bars.head(0)
        )
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.side_effect = lambda **kw: tuple(
        s for s in snapshots if s.dataset_id == kw.get("dataset_id", s.dataset_id)
    )

    def read(identity, **_):
        if newer == "incomplete" and identity == snapshots[-1].snapshot_id:
            raise ValueError("provider snapshot has no COMPLETE checkpoint")
        return contents[identity]

    reader.read.side_effect = read
    provider = FrozenHistoryProvider(
        reader, frozen_at=_RECEIPT + timedelta(seconds=1) if newer else _RECEIPT
    )
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids={"000001.SZ" if stock else "510300.SH": _IID},
            asset_class="stock" if stock else "etf",
            start=start,
            end="2014-10-17",
            financial_datasets=("income_statement", "balance_sheet") if True else (),
        )
    )
    return provider, snapshots, contents


def test_tushare_etf_execution_bounds_require_the_verified_price_precision_window():
    dates = [date(2023, 6, 15), date(2023, 6, 16)]
    frame = pl.DataFrame(
        {
            "source_ticker": ["510300.SH"] * 2,
            "trade_date": dates,
            "knowledge_date": [day + timedelta(days=1) for day in dates],
            "up_limit": [4.35, 4.351],
            "down_limit": [3.56, 3.559],
        }
    )
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="etf_limit",
            source="tushare",
            request_start=dates[0].isoformat(),
            request_end=dates[-1].isoformat(),
            schema_version="etf_limit.v1",
            checksum="a" * 32,
            canonical_asset=DataAssetRef("etf_limit", "market"),
            request_parameters_hash="b" * 32,
            response_metadata=(),
            row_count=frame.height,
            payload_uri="limits.parquet",
            payload_retained=True,
            created_at=_RECEIPT,
        )
    )
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = (snapshot,)
    reader.read.return_value = SnapshotContents(snapshot, None, _RECEIPT, frame)
    reader.completed_ids.return_value = frozenset({snapshot.snapshot_id})
    provider = FrozenHistoryProvider(reader, frozen_at=_RECEIPT)
    scope = {"510300.SH": _IID}

    provider._freeze_etf_limits(
        HistoryFreezeRequest(scope, "etf", dates[0].isoformat(), dates[-1].isoformat()),
        scope,
    )

    limits = _eager(provider._frames["etf_limit"])
    assert limits.select("trade_date", "up_limit", "down_limit").rows() == [
        (dates[-1], 4.351, 3.559)
    ]


@pytest.mark.parametrize("stock", [True, False])
@pytest.mark.parametrize("covered_start", ["2014-10-16", "2014-10-13", "2014-10-01"])
def test_dividend_coverage_includes_listing_to_run_announcements(covered_start, stock):
    provider, snapshots, contents = _provider(stock=stock)
    ticker = "000001.SZ" if stock else "510300.SH"
    dataset = "dividend" if stock else "etf_dividend"
    provider.roster.append({"source_ticker": ticker, "list_date": "2014-10-01"})
    frame = pl.DataFrame(
        {
            "source_ticker": [ticker],
            "knowledge_date": [date(2014, 10, 2)],
            "implementation_date": [date(2014, 10, 10)],
            "div_proc": ["实施"],
            "record_date": [date(2014, 10, 17)],
            "ex_dividend_date": [date(2014, 10, 20)],
            "pay_date": [date(2014, 10, 21)],
            "gross_dividend_per_share": [0.1],
            "stock_dividend_ratio": [0.0],
        }
    )
    if covered_start != "2014-10-01":
        frame = frame.head(0)
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id=dataset,
            source="tushare",
            request_start=covered_start,
            request_end="2014-10-17",
            schema_version="fundamental.dividend.v3",
            checksum="d" * 32,
            canonical_asset=DataAssetRef(dataset, "fundamental"),
            request_parameters_hash="e" * 32,
            response_metadata=(),
            row_count=frame.height,
            payload_uri="dividend.parquet",
            payload_retained=True,
            created_at=_RECEIPT,
        )
    )
    snapshots.append(snapshot)
    contents[snapshot.snapshot_id] = SnapshotContents(snapshot, None, _RECEIPT, frame)
    if covered_start != "2014-10-01":
        with pytest.raises(
            AppBuilderError, match=f"incomplete retained {dataset} coverage"
        ):
            provider.freeze_cash_dividends(start="2014-10-13", end="2014-10-17")
    else:
        provider.freeze_cash_dividends(start="2014-10-13", end="2014-10-17")
        assert len(provider.cash_dividends) == 1
        assert provider.cash_dividends[0].ex_date == date(2014, 10, 20)

        assert provider.cash_dividends[0].asset_class == ("stock" if stock else "etf")


@pytest.mark.parametrize("missing", [None, "listing_day", "post_exit"])
def test_dividend_coverage_uses_each_listing_and_keeps_post_exit_history(missing):
    _, snapshots, contents = _provider(stock=True)
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.side_effect = lambda **kw: tuple(
        s for s in snapshots if s.dataset_id == kw.get("dataset_id", s.dataset_id)
    )
    reader.read.side_effect = lambda identity, **_: contents[identity]
    provider = FrozenHistoryProvider(reader, frozen_at=_RECEIPT)
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids={"000001.SZ": _IID, "000002.SZ": InstrumentId(2_000_002)},
            asset_class="stock",
            start="2014-10-13",
            end="2014-10-17",
        )
    )
    for ticker, listed in (("000001.SZ", "2014-10-01"), ("000002.SZ", "2014-10-14")):
        provider.roster.append(
            {
                "source_ticker": ticker,
                "instrument_id": int(_IID) if ticker == "000001.SZ" else 2_000_002,
                "list_date": listed,
                "delist_date": "2014-10-17",
            }
        )
        frame = pl.DataFrame(
            schema={
                "source_ticker": pl.String,
                "knowledge_date": pl.Date,
                "implementation_date": pl.Date,
                "div_proc": pl.String,
                "record_date": pl.Date,
                "ex_dividend_date": pl.Date,
                "pay_date": pl.Date,
                "gross_dividend_per_share": pl.Float64,
                "stock_dividend_ratio": pl.Float64,
            }
        )
        snapshot = ProviderSnapshot.create(
            ProviderSnapshotDraft(
                dataset_id="dividend",
                source="tushare",
                request_start="2014-10-15"
                if ticker == "000002.SZ" and missing == "listing_day"
                else listed,
                request_end="2014-10-16"
                if ticker == "000002.SZ" and missing == "post_exit"
                else "2014-10-17",
                schema_version="fundamental.dividend.v4",
                checksum="d" * 32,
                canonical_asset=DataAssetRef("dividend", "fundamental"),
                request_parameters_hash="e" * 32,
                response_metadata=(("source_ticker", ticker),),
                row_count=0,
                payload_uri="dividend.parquet",
                payload_retained=True,
                created_at=_RECEIPT,
            )
        )
        snapshots.append(snapshot)
        contents[snapshot.snapshot_id] = SnapshotContents(
            snapshot, None, _RECEIPT, frame
        )
    if missing:
        with pytest.raises(
            AppBuilderError, match="incomplete retained dividend coverage"
        ):
            provider.freeze_cash_dividends(start="2014-10-13", end="2014-10-17")
    else:
        provider.freeze_cash_dividends(start="2014-10-13", end="2014-10-17")
        assert provider.cash_dividends == ()


def test_financial_snapshot_executes_one_plan_without_exposing_future_rows(monkeypatch):
    provider, _, _ = _provider()
    collect = pl.LazyFrame.collect
    calls = []

    def counted(frame, *args, **kwargs):
        calls.append(frame)
        return collect(frame, *args, **kwargs)

    monkeypatch.setattr(pl.LazyFrame, "collect", counted)
    result = provider.financial_snapshot([_IID], date(2014, 10, 16))
    assert result["eps"].to_list() == [1.0]
    assert len(calls) == 1


def test_same_disclosure_revision_respects_the_historical_cutoff():
    provider, _, _ = _provider(revised_eps=2.0)

    assert provider.financial_snapshot([_IID], date(2014, 10, 14))["eps"].item() == 1.0
    assert provider.financial_snapshot([_IID], date(2014, 10, 15))["eps"].item() == 2.0
    before = provider.get_income_statement(int(_IID), date(2014, 10, 14))
    assert before is not None
    assert before["eps"].item() == 1.0
    after = provider.get_income_statement(int(_IID), date(2014, 10, 15))
    assert after is not None
    assert after["eps"].item() == 2.0
    assert (
        provider.financial_snapshot([_IID], date(2014, 10, 17))["eps"].item() == 999.0
    )


def test_financial_versions_follow_recorded_observations():
    provider, _, _ = _provider(
        revised_eps=2.0, revision_observed_at=datetime(2014, 10, 15, 1, tzinfo=UTC)
    )
    assert provider.financial_snapshot([_IID], date(2014, 10, 15))["eps"].item() == 1.0
    assert provider.financial_snapshot([_IID], date(2014, 10, 16))["eps"].item() == 2.0


@pytest.mark.parametrize(
    ("revision_type", "later_eps"), [("4", 999.0), ("1", 1.0), ("11", 1.0)]
)
def test_financial_history_uses_dated_report_versions(
    revision_type, later_eps, monkeypatch
):
    monkeypatch.setattr(
        "ditto_application.processes.ingestion.frozen_history.verify_statement_publications",
        lambda _reader, _snapshot, frame, **_kwargs: frame,
    )
    provider, _, _ = _provider(financial_report_types=("5", revision_type))

    at_announcement = provider.get_income_statement(int(_IID), date(2014, 10, 13))
    assert at_announcement is not None
    assert at_announcement.is_empty()
    before_revision = provider.get_income_statement(int(_IID), date(2014, 10, 15))
    assert before_revision is not None
    assert before_revision["eps"].item() == 1.0
    after_revision = provider.get_income_statement(int(_IID), date(2014, 10, 16))
    assert after_revision is not None
    assert after_revision["eps"].item() == later_eps


def test_financial_reobservation_restores_previous_values_at_its_own_cutoff():
    provider, _, _ = _provider(
        revised_eps=2.0, original_reobserved_at=datetime(2014, 10, 15, 13, tzinfo=UTC)
    )
    assert provider.financial_snapshot([_IID], date(2014, 10, 15))["eps"].item() == 2.0
    assert provider.financial_snapshot([_IID], date(2014, 10, 16))["eps"].item() == 1.0


def test_sz_fund_same_day_record_ex_row_freezes_as_a_distribution():
    """159902.SZ 2014-03-13 real retained row (record==ex) freezes, not rejects.

    Real source facts: knowledge/implementation 2014-03-06, record=ex=2014-03-13,
    pay 2014-03-17, 0.02/share (local-001; unblocks the #767/#768 freeze stage).
    Ticker is the fixture member (510300.SH); the 159902.SZ identity is carried
    by the portfolio accounting regression test.
    """
    provider, snapshots, contents = _provider()
    provider.roster.append({"source_ticker": "510300.SH", "list_date": "2014-01-01"})
    _retained_dividend(
        snapshots,
        contents,
        stock=False,
        record=date(2014, 3, 13),
        ex=date(2014, 3, 13),
        pay=date(2014, 3, 17),
        knowledge=date(2014, 3, 6),
        gross=0.02,
    )
    provider.freeze_cash_dividends(start="2014-03-01", end="2014-03-31")
    (distribution,) = provider.cash_dividends
    assert (
        distribution.record_date,
        distribution.ex_date,
        distribution.pay_date,
    ) == (date(2014, 3, 13), date(2014, 3, 13), date(2014, 3, 17))
    assert distribution.announcement_date == date(2014, 3, 6)
    assert distribution.gross_per_share == 0.02
    assert distribution.asset_class == "etf"


def test_ordinary_history_reads_2014_with_2026_receipt_and_excludes_future():
    provider, snapshots, _ = _provider()
    feed = ProviderBackedDataFeed(
        provider,
        tickers=("510300.SH",),
        start_date="2014-10-13",
        end_date="2014-10-17",
        id_map={"510300.SH": _IID},
        snapshot_providers=SnapshotProviders(
            fundamental=build_fundamental_snapshot_fn(
                provider, allow_experimental_data=False
            ),
            require_source_snapshot_lineage=True,
            requirements=FeedInputRequirements(start_date="2014-10-16", warmup_days=1),
        ),
    )
    feed.validate_inputs()
    history = feed.get_history([_IID], "2014-10-16", 2)
    assert history["close"].to_list() == [10.0, 10.0]
    fundamentals = feed.get_fundamental_snapshot([_IID], date(2014, 10, 16))
    assert fundamentals["eps"].to_list() == [1.0]
    assert feed.get_fundamental_snapshot([_IID], date(2014, 10, 17))[
        "eps"
    ].to_list() == [999.0]
    financial = {"income_statement", "balance_sheet"}
    assert all(
        s.created_at == _RECEIPT for s in snapshots if s.dataset_id not in financial
    )
    assert provider.sources
    assert all(
        s["received_at"] == _RECEIPT.isoformat()
        for s in provider.sources
        if s["dataset"] not in financial
    )


def test_frozen_history_does_not_reread_after_source_revision():
    provider, _, contents = _provider()
    before = provider.get_income_statement(int(_IID), date(2014, 10, 16))
    contents.clear()
    after = provider.get_income_statement(int(_IID), date(2014, 10, 16))
    assert before is not None
    assert after is not None
    assert before.equals(after)


@pytest.mark.parametrize("newer", ["empty", "incomplete"])
def test_newer_missing_evidence_never_falls_back_to_older_prices(newer):
    if newer == "incomplete":
        with pytest.raises(AppBuilderError, match="COMPLETE"):
            _provider(newer=newer)
    else:
        provider, _, _ = _provider(newer=newer)
        assert provider.get_bars(
            BarQuery(
                instruments=("510300.SH",),
                start="2014-10-13",
                end="2014-10-17",
                frequency="daily",
                adj="none",
            )
        ).is_empty()


def test_warmup_expands_calendar_until_actual_sessions_exist():
    days = pl.date_range(date(2014, 8, 1), date(2014, 10, 17), eager=True)
    calendar = pl.DataFrame({"trade_date": days}).with_columns(
        pl.col("trade_date")
        .is_in(
            [date(2014, 8, 1), date(2014, 9, 1), date(2014, 10, 1), date(2014, 10, 16)]
        )
        .alias("is_open")
    )
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="calendar",
            source="tushare",
            request_start="2014-08-01",
            request_end="2014-10-17",
            schema_version="calendar.v1",
            checksum="1" * 32,
            canonical_asset=DataAssetRef("calendar", "market"),
            request_parameters_hash="2" * 32,
            response_metadata=(),
            row_count=calendar.height,
            payload_uri="calendar.parquet",
            payload_retained=True,
            created_at=_RECEIPT,
        )
    )
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = (snapshot,)
    reader.read.return_value = SnapshotContents(snapshot, None, _RECEIPT, calendar)
    provider = FrozenHistoryProvider(reader, frozen_at=_RECEIPT)
    assert (
        provider.prepare_calendar(start="2014-10-16", end="2014-10-17", warmup=3, lag=0)
        == "2014-08-01"
    )
    assert (
        provider.prepare_calendar(start="2014-10-02", end="2014-10-17", warmup=1, lag=1)
        == provider.prepare_calendar(
            start="2014-10-16", end="2014-10-17", warmup=1, lag=1
        )
        == "2014-10-01"
    )
    assert len(provider.sources) == 1
    assert provider.sources[0]["received_at"] == _RECEIPT.isoformat()


def test_actual_stock_execution_schema_does_not_require_invented_knowledge_dates():
    provider, _, _ = _provider(stock=True)
    bars = provider.get_bars(
        BarQuery(
            instruments=("000001.SZ",),
            start="2014-10-13",
            end="2014-10-16",
            with_execution_state=True,
        )
    )
    assert bars.height == 4
    assert bars["limit_up"].to_list() == [11.0] * 4
    assert bars["is_st"].to_list() == [False] * 4
    assert bars["status_source_snapshot_id"].null_count() == 0
    assert bars["limit_source_snapshot_id"].null_count() == 0


def test_confirmed_halts_keep_past_valuation_without_fabricating_signal_history():
    provider, _, _ = _provider(stock=True, halted=True, future_close=999.0)
    query = BarQuery(
        instruments=("000001.SZ",),
        start="2014-10-13",
        end="2014-10-16",
        with_execution_state=True,
    )
    bars = provider.get_bars(query)
    assert bars["close"].to_list() == [10.0] * 4
    assert bars["is_valuation_only"].to_list() == [False, True, True, False]
    assert bars["is_suspended"].to_list() == [False, True, True, False]
    assert bars["volume"].to_list() == [1000.0, 0.0, 0.0, 1000.0]
    marks = bars.filter(pl.col("is_valuation_only"))
    assert marks["valuation_date"].to_list() == [date(2014, 10, 13)] * 2
    assert marks["status_source_snapshot_id"].null_count() == 0
    assert marks["source_snapshot_id"].null_count() == 0
    history = provider.get_bars(
        BarQuery(
            instruments=("000001.SZ",),
            start="2014-10-13",
            end="2014-10-15",
            adj="qfq",
            asof="2014-10-16",
        )
    )
    assert history["trade_date"].cast(pl.String).to_list() == ["2014-10-13"]


def test_halt_without_a_past_valuation_cannot_take_a_future_quote():
    provider, _, _ = _provider(stock=True, halted=True, prior_quote=False)
    with pytest.raises(
        AppBuilderError, match=r"missing prior suspension valuation.*2014"
    ):
        provider.get_bars(
            BarQuery(
                instruments=("000001.SZ",),
                start="2014-10-14",
                end="2014-10-16",
                with_execution_state=True,
            )
        )


@pytest.mark.parametrize("overlap_visible", [True, False])
def test_huangtai_retained_halt_factors_require_a_same_source_predecessor(
    overlap_visible,
):
    from ditto_application.processes.ingestion.ordinary_market import (
        ordinary_market_transform,
    )
    from ditto_execution.reality.ordinary_equity import (
        CashEquityListing,
        ordinary_equity_rules,
    )
    from ditto_execution.rules import InMemoryRuleProvider

    ticker, iid = "000995.SZ", InstrumentId(1_000_410)
    days = [date(2019, 5, day) for day in (10, 13, 14)]
    source = "snapshot:tushare:adj_factor:sha256:"
    monthly = (
        source + "6901ce534a895bcd8e57f01f6636c26ab2a19f1147df1fd252979f1cee5be88c"
    )
    daily = source + "c3f2cc3895e50c004a0b7223a9991583a4ff12d48b10619707186cb3d3fd3060"
    bars = pl.DataFrame(
        {
            "instrument_id": [iid] * 3,
            "source_ticker": [ticker] * 3,
            "trade_date": days,
            "valuation_date": [date(2019, 4, 25)] * 3,
            "close": [7.47] * 3,
            "volume": [0.0] * 3,
            "amount": [0.0] * 3,
            "is_st": [False] * 3,
            "is_suspended": [True] * 3,
            "is_valuation_only": [True] * 3,
            "source": ["tushare"] * 3,
            "source_snapshot_id": ["snapshot:tushare:stock_daily:fixture"] * 3,
            "status_source_snapshot_id": ["snapshot:tushare:stock_status:fixture"] * 3,
        }
    )
    payload = pl.DataFrame(
        {
            "source_ticker": [ticker] * 3,
            "trade_date": days,
            "knowledge_date": [days[0] if overlap_visible else days[1], *days[1:]],
            "adj_factor": [1.686] * 3,
        }
    )
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="adj_factor",
            source="tushare",
            request_start="2019-05-06",
            request_end="2019-05-31",
            schema_version="adj_factor.v1",
            checksum="1" * 32,
            canonical_asset=DataAssetRef("adj_factor", "market"),
            request_parameters_hash="2" * 32,
            response_metadata=(),
            row_count=payload.height,
            payload_uri="adj_factor.parquet",
            payload_retained=True,
            created_at=_RECEIPT,
        )
    )
    snapshot = replace(snapshot, snapshot_id=monthly)
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = (snapshot,)
    reader.read.return_value = SnapshotContents(snapshot, None, _RECEIPT, payload)
    provider = FrozenHistoryProvider(
        reader, frozen_at=datetime(2026, 12, 1, 4, tzinfo=UTC)
    )
    provider._ticker_ids = {ticker: iid}
    provider._completed_ids = frozenset((monthly,))
    original = payload.head(1).with_columns(
        pl.lit(iid).alias("instrument_id"),
        pl.lit(daily).alias("source_snapshot_id"),
        pl.lit(days[0]).alias("knowledge_date"),
        pl.lit(1.6856).alias("adj_factor"),
    )
    query = BarQuery(instruments=(ticker,), start=str(days[0]), end=str(days[-1]))
    marks, factors = provider._reviewed_huangtai_suspension_factors(
        bars, original, query
    )
    execution = provider._with_adjustment_factors(marks, factors)
    definition, trading, fees = ordinary_equity_rules(
        CashEquityListing(iid, "000995", "stock", "SZSE", "2000-12-29", None),
        commission_rate=0.0,
        start=query.start,
        end=query.end,
        historical_reconstruction=True,
    )
    rules = InMemoryRuleProvider({iid: definition}, {iid: [trading]}, {iid: [fees]})
    verified = ordinary_market_transform(
        rules, start_date=query.start, retain_execution_conflicts=True
    )(execution)
    assert verified["adj_factor"].to_list() == [1.6856, 1.686, 1.686]
    assert verified["adjustment_source_snapshot_id"].to_list() == [
        daily,
        monthly,
        monthly,
    ]
    assert verified["execution_gap"].to_list() == [
        None,
        None if overlap_visible else "unverified_corporate_action",
        None,
    ]


def test_long_halt_retains_frozen_quote_before_warmup_without_adding_signal_history():
    provider, _, _ = _provider(stock=True, halted=True, start="2014-10-14")
    execution = provider.get_bars(
        BarQuery(
            instruments=("000001.SZ",),
            start="2014-10-14",
            end="2014-10-15",
            with_execution_state=True,
        )
    )
    assert execution["close"].to_list() == [10.0, 10.0]
    assert execution["valuation_date"].to_list() == [date(2014, 10, 13)] * 2
    assert execution["is_valuation_only"].to_list() == [True, True]
    history = provider.get_bars(
        BarQuery(instruments=("000001.SZ",), start="2014-10-14", end="2014-10-15")
    )
    assert history.is_empty()
    assert all(row["verified"] for row in provider.sources)


@pytest.mark.parametrize("incomplete", [False, True])
def test_long_halt_search_crosses_empty_snapshot_windows_but_not_invalid_evidence(
    incomplete,
):
    _, snapshots, contents = _provider(stock=True, halted=True, prior_quote=False)
    original = next(s for s in snapshots if s.dataset_id == "stock_daily")
    current = contents[original.snapshot_id].frame
    snapshots.remove(original)
    anchor = current.head(1).with_columns(
        pl.lit(date(2014, 8, 1)).alias("trade_date"),
        pl.lit(date(2014, 8, 2)).alias("knowledge_date"),
    )
    anchor_id = ""
    for first, last, frame, checksum in [
        ("2014-10-14", "2014-10-17", current, "c" * 32),
        ("2014-08-01", "2014-08-01", anchor, "a" * 32),
    ]:
        snapshot = ProviderSnapshot.create(
            ProviderSnapshotDraft(
                dataset_id="stock_daily",
                source="tushare",
                request_start=first,
                request_end=last,
                schema_version=original.schema_version,
                checksum=checksum,
                canonical_asset=original.canonical_asset,
                request_parameters_hash="f" * 32,
                response_metadata=(),
                row_count=frame.height,
                payload_uri="quotes.parquet",
                payload_retained=True,
                created_at=_RECEIPT,
            )
        )
        snapshots.append(snapshot)
        contents[snapshot.snapshot_id] = SnapshotContents(
            snapshot, None, _RECEIPT, frame
        )
        anchor_id = snapshot.snapshot_id
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.side_effect = lambda **kw: tuple(
        s for s in snapshots if s.dataset_id == kw["dataset_id"]
    )

    def read(identity, **_):
        if incomplete and identity == anchor_id:
            raise ValueError("provider snapshot has no COMPLETE checkpoint")
        return contents[identity]

    reader.read.side_effect = read
    provider = FrozenHistoryProvider(reader, frozen_at=_RECEIPT)
    if incomplete:
        with pytest.raises(AppBuilderError, match="no COMPLETE checkpoint"):
            provider.freeze(
                HistoryFreezeRequest(
                    ticker_ids={"000001.SZ": _IID},
                    asset_class="stock",
                    start="2014-10-14",
                    end="2014-10-17",
                )
            )
        return
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids={"000001.SZ": _IID},
            asset_class="stock",
            start="2014-10-14",
            end="2014-10-17",
        )
    )
    execution = provider.get_bars(
        BarQuery(
            instruments=("000001.SZ",),
            start="2014-10-14",
            end="2014-10-15",
            with_execution_state=True,
        )
    )
    assert execution["valuation_date"].to_list() == [date(2014, 8, 1)] * 2
    assert execution["source_snapshot_id"].to_list() == [anchor_id] * 2


def test_frozen_exit_fact_rejects_quotes_on_or_after_delisting():
    """A frozen delist_date must shadow any retained post-exit quote rows."""
    provider, _, _ = _provider(stock=True)
    provider.roster.append(
        {
            "instrument_id": int(_IID),
            "list_date": "2014-01-01",
            "delist_date": "2014-10-16",
            "ticker": "000001",
            "exchange": "SZSE",
            "asset_class": "stock",
            "source_ticker": "000001.SZ",
            "effective_from": "2014-10-13",
            "effective_to": None,
        }
    )
    with pytest.raises(
        AppBuilderError,
        match=r"delisted instrument quoted after exit.*000001.SZ.*2014-10-16",
    ):
        provider.get_bars(
            BarQuery(
                instruments=("000001.SZ",),
                start="2014-10-13",
                end="2014-10-17",
                with_execution_state=True,
            )
        )


def test_frozen_etf_exit_fact_rejects_quotes_on_or_after_termination():
    """The ETF channel enforces the same conflict the stock channel does."""
    provider, _, _ = _provider()
    provider.roster.append(
        {
            "instrument_id": int(_IID),
            "list_date": "2014-01-01",
            "delist_date": "2014-10-16",
            "ticker": "510300",
            "exchange": "SSE",
            "asset_class": "etf",
            "source_ticker": "510300.SH",
            "effective_from": "2014-10-13",
            "effective_to": None,
        }
    )
    with pytest.raises(
        AppBuilderError,
        match=r"delisted instrument quoted after exit.*510300.SH.*2014-10-16",
    ):
        provider.get_bars(
            BarQuery(
                instruments=("510300.SH",),
                start="2014-10-13",
                end="2014-10-17",
            )
        )


def test_suspension_status_cannot_create_a_new_market_mark_on_the_exit_day():
    provider, _, _ = _provider(stock=True, halted=True)
    provider.roster.append(
        {
            "instrument_id": int(_IID),
            "source_ticker": "000001.SZ",
            "asset_class": "stock",
            "delist_date": "2014-10-15",
        }
    )
    result = provider.get_bars(
        BarQuery(
            instruments=("000001.SZ",),
            start="2014-10-13",
            end="2014-10-15",
            with_execution_state=True,
        )
    )
    assert result["trade_date"].to_list() == [date(2014, 10, 13), date(2014, 10, 14)]
    assert result["is_valuation_only"].to_list() == [False, True]


def test_quotes_before_the_frozen_exit_fact_still_reach_both_channels():
    provider, _, _ = _provider(stock=True)
    provider.roster.append(
        {
            "instrument_id": int(_IID),
            "list_date": "2014-01-01",
            "delist_date": "2014-10-18",
            "ticker": "000001",
            "exchange": "SZSE",
            "asset_class": "stock",
            "source_ticker": "000001.SZ",
            "effective_from": "2014-10-13",
            "effective_to": None,
        }
    )
    execution = provider.get_bars(
        BarQuery(
            instruments=("000001.SZ",),
            start="2014-10-13",
            end="2014-10-17",
            with_execution_state=True,
        )
    )
    assert execution.height == 5


def test_etf_quotes_before_the_frozen_exit_fact_still_reach_both_channels():
    provider, _, _ = _provider()
    provider.roster.append(
        {
            "instrument_id": int(_IID),
            "list_date": "2014-01-01",
            "delist_date": "2014-10-18",
            "ticker": "510300",
            "exchange": "SSE",
            "asset_class": "etf",
            "source_ticker": "510300.SH",
            "effective_from": "2014-10-13",
            "effective_to": None,
        }
    )
    execution = provider.get_bars(
        BarQuery(
            instruments=("510300.SH",),
            start="2014-10-13",
            end="2014-10-17",
            with_execution_state=True,
        )
    )
    assert execution.height == 5


def test_exit_conflict_in_the_pre_window_valuation_slice_is_rejected():
    """A post-exit quote before the query start must not become an anchor."""
    provider, _, _ = _provider(stock=True)
    provider.roster.append(
        {
            "instrument_id": int(_IID),
            "list_date": "2014-01-01",
            "delist_date": "2014-10-14",
            "ticker": "000001",
            "exchange": "SZSE",
            "asset_class": "stock",
            "source_ticker": "000001.SZ",
            "effective_from": "2014-10-13",
            "effective_to": None,
        }
    )
    # Retained quotes stop on the frozen exit day; the queried window lies
    # entirely after it, so only the pre-start valuation slice can leak the
    # conflicting row into suspension anchoring.
    provider._frames["stock_daily"] = provider._frames["stock_daily"].filter(
        pl.col("trade_date") <= date(2014, 10, 14)
    )
    with pytest.raises(
        AppBuilderError,
        match=r"delisted instrument quoted after exit.*000001.SZ.*2014-10-14",
    ):
        provider.get_bars(
            BarQuery(
                instruments=("000001.SZ",),
                start="2014-10-15",
                end="2014-10-17",
                with_execution_state=True,
            )
        )


def _exit_roster(stock: bool, delist_date: str) -> dict[str, object]:
    return {
        "instrument_id": int(_IID),
        "list_date": "2014-01-01",
        "delist_date": delist_date,
        "ticker": "000001" if stock else "510300",
        "exchange": "SZSE" if stock else "SSE",
        "asset_class": "stock" if stock else "etf",
        "source_ticker": "000001.SZ" if stock else "510300.SH",
        "effective_from": "2014-10-13",
        "effective_to": None,
    }


def _retained_dividend(
    snapshots: list,
    contents: dict,
    *,
    stock: bool,
    ex: date,
    record: date,
    pay: date | None,
    knowledge: date,
    share_ratio: float = 0.0,
    gross: float = 0.1,
    tax_evidence: bool = True,
) -> None:
    """Retain one implemented dividend row the way ingestion would."""
    row: dict[str, object] = {
        "source_ticker": "000001.SZ" if stock else "510300.SH",
        "knowledge_date": knowledge,
        "implementation_date": knowledge,
        "div_proc": "实施",
        "record_date": record,
        "ex_dividend_date": ex,
        "pay_date": pay,
        "gross_dividend_per_share": gross,
        "stock_dividend_ratio": share_ratio,
    }
    if share_ratio:
        row.update(
            {
                "bonus_ratio": 0.1,
                "capitalization_ratio": share_ratio - 0.1,
                "share_listing_date": ex + timedelta(days=2),
                "taxable_share_income": 0.0,
                "share_tax_basis": "issuer statement",
                "share_tax_knowledge_date": knowledge - timedelta(days=1),
            }
        )
        if not tax_evidence:
            # 票 local-029 裁决 A：生产常态=发行商税务证据全 NULL（无税假设）。
            for field in (
                "taxable_share_income",
                "share_tax_basis",
                "share_tax_knowledge_date",
            ):
                row[field] = None
    frame = pl.DataFrame([row])
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="dividend" if stock else "etf_dividend",
            source="tushare",
            request_start="2014-01-01",
            request_end="2014-10-17",
            schema_version="fundamental.dividend.v4",
            checksum="b" * 32,
            canonical_asset=DataAssetRef(
                "dividend" if stock else "etf_dividend", "fundamental"
            ),
            request_parameters_hash="a" * 32,
            response_metadata=(),
            row_count=frame.height,
            payload_uri="dividend.parquet",
            payload_retained=True,
            created_at=_RECEIPT,
        )
    )
    snapshots.append(snapshot)
    contents[snapshot.snapshot_id] = SnapshotContents(snapshot, None, _RECEIPT, frame)


@pytest.mark.parametrize("stock", [True, False])
def test_frozen_exit_fact_rejects_dividends_landing_on_or_after_it(stock):
    """An ex event on/after the exit contradicts the fact; it mints nothing."""
    provider, snapshots, contents = _provider(stock=stock)
    provider.roster.append(_exit_roster(stock, "2014-10-16"))
    _retained_dividend(
        snapshots,
        contents,
        stock=stock,
        record=date(2014, 10, 15),
        ex=date(2014, 10, 16),
        pay=date(2014, 10, 20),
        knowledge=date(2014, 10, 10),
    )
    with pytest.raises(
        AppBuilderError,
        match=r"delisted instrument event after exit.*dividend ex"
        + (r".*000001.SZ" if stock else r".*510300.SH")
        + r".*2014-10-16",
    ):
        provider.freeze_cash_dividends(start="2014-10-13", end="2014-10-17")


def test_frozen_exit_fact_rejects_stock_share_distribution_on_or_after_it():
    """The送转 component rides the same row: its ex event is refused too."""
    provider, snapshots, contents = _provider(stock=True)
    provider.roster.append(_exit_roster(True, "2014-10-16"))
    _retained_dividend(
        snapshots,
        contents,
        stock=True,
        record=date(2014, 10, 15),
        ex=date(2014, 10, 16),
        pay=None,
        knowledge=date(2014, 10, 10),
        share_ratio=0.2,
        gross=0.0,
    )
    with pytest.raises(
        AppBuilderError, match=r"delisted instrument event after exit.*2014-10-16"
    ):
        provider.freeze_cash_dividends(start="2014-10-13", end="2014-10-17")


def test_share_distribution_without_tax_evidence_freezes_tax_free():
    """票 local-029 裁决 A：税务证据全 NULL 的送转按无税假设冻结——
    应税所得 0、无声明文本、公告日退回 implementation_date。"""
    provider, snapshots, contents = _provider(stock=True)
    provider.roster.append({"source_ticker": "000001.SZ", "list_date": "2014-01-01"})
    _retained_dividend(
        snapshots,
        contents,
        stock=True,
        record=date(2014, 10, 13),
        ex=date(2014, 10, 14),
        pay=None,
        knowledge=date(2014, 10, 10),
        share_ratio=0.2,
        gross=0.0,
        tax_evidence=False,
    )
    provider.freeze_cash_dividends(start="2014-10-13", end="2014-10-17")
    (distribution,) = provider.cash_dividends
    assert distribution.share_ratio == 0.2
    assert distribution.taxable_share_income == 0.0
    assert distribution.share_tax_basis == ""
    assert distribution.announcement_date == date(2014, 10, 10)


@pytest.mark.parametrize("stock", [True, False])
def test_dividend_registered_before_the_exit_stays_a_real_right(stock):
    """record < delist < pay keeps paying: only the ex event is checked."""
    provider, snapshots, contents = _provider(stock=stock)
    provider.roster.append(_exit_roster(stock, "2014-10-16"))
    _retained_dividend(
        snapshots,
        contents,
        stock=stock,
        record=date(2014, 10, 13),
        ex=date(2014, 10, 14),
        pay=date(2014, 10, 20),
        knowledge=date(2014, 10, 10),
    )
    provider.freeze_cash_dividends(start="2014-10-13", end="2014-10-17")
    (distribution,) = provider.cash_dividends
    assert distribution.ex_date == date(2014, 10, 14)
    assert distribution.pay_date == date(2014, 10, 20)


def test_frozen_exit_fact_rejects_share_conversion_effective_after_it():
    provider, _, _ = _provider(
        etf_share_conversions=_conversion_frame(
            announcement_date="2014-10-01", effective_date="2014-10-17", ratio=4.0
        )
    )
    provider.roster.append(_exit_roster(False, "2014-10-16"))
    with pytest.raises(
        AppBuilderError,
        match=r"delisted instrument event after exit.*share conversion"
        r".*510300.SH.*2014-10-17",
    ):
        provider.freeze_share_conversions(start="2014-10-13", end="2014-10-17")


def test_share_conversion_effective_before_the_exit_still_freezes():
    provider, _, _ = _provider(
        etf_share_conversions=_conversion_frame(
            announcement_date="2014-10-01", effective_date="2014-10-15", ratio=4.0
        )
    )
    provider.roster.append(_exit_roster(False, "2014-10-16"))
    provider.freeze_share_conversions(start="2014-10-13", end="2014-10-17")
    assert len(provider.share_conversions) == 1


def test_etf_rule_versions_freeze_from_current_receipt_without_backdating():
    facts = pl.DataFrame(
        {
            "source_ticker": ["510300.SH"] * 2,
            "field": ["settlement_cycle"] * 2,
            "value": ["1", "0"],
            "unit": ["days"] * 2,
            "effective_from": ["2014-01-01", "2027-01-01"],
            "effective_to": ["2027-01-01", None],
            "basis": ["synthetic old rule", "future sentinel"],
        }
    )
    provider, snapshots, contents = _provider(etf_reference=facts)
    frozen = provider.freeze_etf_reference()
    assert frozen["value"].to_list() == ["1", "0"]
    assert frozen["instrument_id"].to_list() == [int(_IID)] * 2
    reference = next(s for s in snapshots if s.dataset_id == "etf_reference")
    assert frozen["source_snapshot_id"].to_list() == [reference.snapshot_id] * 2
    assert provider.sources[-1]["received_at"] == _RECEIPT.isoformat()
    assert provider.sources[-1]["request_start"] == "2026-11-09"
    contents.clear()
    assert provider.freeze_etf_reference().equals(frozen)


def test_etf_missing_latest_reference_must_not_use_legacy_ticker_whitelist():
    provider, _, _ = _provider()
    with pytest.raises(AppBuilderError, match=r"etf_reference.*510300.SH"):
        provider.freeze_etf_reference()


@pytest.mark.parametrize("revision", ["empty", "incomplete", "future"])
def test_etf_latest_receipt_must_be_complete_without_future_or_old_fallback(revision):
    facts = pl.DataFrame(
        {
            "source_ticker": ["510300.SH"],
            "field": ["settlement_cycle"],
            "value": ["1"],
            "unit": ["days"],
            "effective_from": ["2014-01-01"],
            "effective_to": [None],
            "basis": ["synthetic historical declaration"],
        }
    )
    provider, snapshots, contents = _provider(etf_reference=facts)
    original = snapshots[-1]
    provider.frozen_at = _RECEIPT + timedelta(seconds=1)
    timestamp = _RECEIPT + timedelta(seconds=2 if revision == "future" else 1)
    newer = replace(
        original,
        snapshot_id="f" * 64,
        checksum="e" * 32,
        created_at=timestamp,
        row_count=0,
    )
    newer = replace(newer, snapshot_id=newer.expected_snapshot_id())
    snapshots.append(newer)
    contents[newer.snapshot_id] = SnapshotContents(
        newer, original.snapshot_id, timestamp, facts.head(0)
    )
    if revision == "incomplete":
        with (
            patch.object(
                provider._reader,
                "read",
                side_effect=ValueError("no COMPLETE checkpoint"),
            ),
            pytest.raises(AppBuilderError, match="COMPLETE"),
        ):
            provider.freeze_etf_reference()
        return
    if revision == "future":
        assert provider.freeze_etf_reference()["value"].to_list() == ["1"]
    else:
        with pytest.raises(AppBuilderError, match="lacks declarations"):
            provider.freeze_etf_reference()


def _conversion_frame(**overrides: object) -> pl.DataFrame:
    row: dict[str, object] = {
        "source_ticker": "510300.SH",
        "ratio": 4.0,
        "announcement_date": "2024-06-28",
        "effective_date": "2024-07-01",
        "basis": "synthetic issuer split announcement",
        "rounding_note": "1:4 整倍拆分、无碎份",
    }
    row.update(overrides)
    return pl.DataFrame([row])


def test_share_conversions_freeze_from_retained_config_declaration():
    provider, snapshots, _ = _provider(etf_share_conversions=_conversion_frame())
    provider.freeze_share_conversions(start="2014-10-13", end="2014-10-17")
    assert provider.share_conversions == ()
    provider.freeze_share_conversions(start="2024-07-01", end="2024-07-05")
    declaration = next(s for s in snapshots if s.dataset_id == "etf_share_conversions")
    (conversion,) = provider.share_conversions
    assert conversion.instrument_id == _IID
    assert conversion.effective_date == date(2024, 7, 1)
    assert conversion.announcement_date == date(2024, 6, 28)
    assert conversion.ratio == 4.0
    assert conversion.source_snapshot_id == declaration.snapshot_id
    assert declaration.source == "config"


def test_share_conversions_out_of_window_are_not_declared_for_the_run():
    provider, _, _ = _provider(
        etf_share_conversions=pl.concat(
            [
                _conversion_frame(),
                _conversion_frame(
                    source_ticker="510300.SH",
                    announcement_date="2014-10-01",
                    effective_date="2014-10-15",
                    ratio=2.0,
                ),
            ]
        )
    )
    provider.freeze_share_conversions(start="2014-10-13", end="2014-10-17")
    assert len(provider.share_conversions) == 1
    assert provider.share_conversions[0].effective_date == date(2014, 10, 15)


def test_missing_declaration_snapshots_do_not_block_the_run():
    provider, _, _ = _provider()
    provider.freeze_share_conversions(start="2014-10-13", end="2014-10-17")
    assert provider.share_conversions == ()


def test_conflicting_share_conversion_declarations_fail_closed():
    provider, _, _ = _provider(
        etf_share_conversions=pl.concat(
            [
                _conversion_frame(),
                _conversion_frame(ratio=2.0, basis="conflicting revision"),
            ]
        )
    )
    with pytest.raises(AppBuilderError, match="conflicting conversion revision"):
        provider.freeze_share_conversions(start="2024-06-30", end="2024-07-02")


def test_future_share_conversion_declaration_receipt_is_invisible():
    provider, _, _ = _provider(etf_share_conversions=_conversion_frame())
    provider.frozen_at = _RECEIPT - timedelta(days=1)
    provider.freeze_share_conversions(start="2024-07-01", end="2024-07-05")
    assert provider.share_conversions == ()


# -- 票 local-003：声明可选字段（漂移容差/碎份规则）的冻结与消费 ----------------


def test_adjudication_fields_freeze_from_the_retained_declaration():
    provider, _, _ = _provider(
        etf_share_conversions=_conversion_frame(
            ratio=2.0,
            factor_drift_quanta=2,
            odd_lot_rounding="floor_to_integer",
            odd_lot_remainder="fund_property",
        )
    )
    provider.freeze_share_conversions(start="2024-06-30", end="2024-07-05")
    (conversion,) = provider.share_conversions
    assert conversion.factor_drift_quanta == 2
    assert conversion.odd_lot_rounding == "floor_to_integer"
    assert conversion.odd_lot_remainder == "fund_property"


def test_legacy_declaration_snapshots_without_optional_columns_freeze_with_defaults():
    """存量留存快照（六列）在新增可选列后行为不变（缺省=严格容差/无规则）。"""
    provider, _, _ = _provider(etf_share_conversions=_conversion_frame())
    provider.freeze_share_conversions(start="2024-06-30", end="2024-07-05")
    (conversion,) = provider.share_conversions
    assert conversion.factor_drift_quanta == 0
    assert conversion.odd_lot_rounding == ""
    assert conversion.odd_lot_remainder == ""


@pytest.mark.parametrize("drift", [2.9, "2"])
def test_non_integer_declared_drift_fails_closed_at_the_freeze_boundary(drift):
    """留存快照里的漂移量子不是整数时拒绝，不静默截断（与 checkpoint 边界同强度）。"""
    frame = _conversion_frame(ratio=2.0).with_columns(
        pl.lit(drift).alias("factor_drift_quanta")
    )
    provider, _, _ = _provider(etf_share_conversions=frame)
    with pytest.raises(AppBuilderError, match="non-integer factor_drift_quanta"):
        provider.freeze_share_conversions(start="2024-06-30", end="2024-07-05")


def test_declared_drift_reaches_the_execution_factor_guard():
    """声明帧（factor_drift_quanta=2）→ 冻结 → ordinary_market_transform 生效。

    使用 159901.SZ 2021-04-12 留存真实数字：fund_adj 1.0307→2.0612（与 ×2
    差 2 个四位量子），bars 04-09 close 7.411 → 04-12 pre_close 3.706。
    """
    from ditto_application.processes.ingestion.ordinary_market import (
        ordinary_market_transform,
    )
    from ditto_execution.reality.ordinary_equity import CashEquityListing
    from ditto_execution.reality.ordinary_etf import etf_rule_history
    from ditto_execution.rules import InMemoryRuleProvider

    provider, _, _ = _provider(
        etf_share_conversions=_conversion_frame(
            announcement_date="2021-04-06",
            effective_date="2021-04-12",
            ratio=2.0,
            factor_drift_quanta=2,
        )
    )
    provider.freeze_share_conversions(start="2021-04-09", end="2021-04-12")
    (declared,) = provider.share_conversions
    assert declared.factor_drift_quanta == 2

    facts = [
        {
            "field": field,
            "value": value,
            "unit": unit,
            "effective_from": "2014-01-01",
            "effective_to": "2026-11-10",
            "basis": "synthetic dated exchange declaration",
        }
        for field, value, unit in [
            ("trading_category", "equity", "text"),
            ("trading_currency", "CNY", "text"),
            ("lot_size", "100", "count"),
            ("tick_size", "0.001", "price"),
            ("settlement_cycle", "1", "days"),
            ("price_limit_pct", "0.1", "ratio"),
        ]
    ]
    (definition, trading_rule, fee) = etf_rule_history(
        CashEquityListing(
            InstrumentId(2_000_001), "159901", "etf", "SZSE", "2006-04-24", None
        ),
        facts=facts,
        commission_rate=0.0003,
        start="2021-04-09",
        end="2021-04-12",
        trading_days=["2021-04-09", "2021-04-12"],
    )[0]
    rules = InMemoryRuleProvider(
        definitions={InstrumentId(2_000_001): definition},
        trading_rules={InstrumentId(2_000_001): [trading_rule]},
        fee_schedules={InstrumentId(2_000_001): [fee]},
    )
    frame = pl.DataFrame(
        {
            "instrument_id": [2_000_001, 2_000_001],
            "trade_date": ["2021-04-09", "2021-04-12"],
            "knowledge_date": ["2021-04-12", "2021-04-13"],
            "open": [7.45, 3.71],
            "high": [7.5, 3.73],
            "low": [7.38, 3.66],
            "close": [7.411, 3.629],
            "pre_close": [7.544, 3.706],
            "volume": [106_266.09, 454_479.52],
            "amount": [79_160.0, 168_640.0],
            "adj_factor": [1.0307, 2.0612],
            "source": ["tushare", "tushare"],
            "source_ticker": ["159901.SZ", "159901.SZ"],
            "source_snapshot_id": ["synthetic:1", "synthetic:1"],
        }
    )
    transformed = ordinary_market_transform(
        rules, start_date="2021-04-09", share_conversions=(declared,)
    )(frame)
    assert transformed["limit_up"].to_list()[1] == pytest.approx(
        round(3.706 * 1.1, 3), abs=0.0005
    )
    # 同一声明去掉裁决漂移（缺省严格容差）即被因子守卫拒绝：漂移确实
    # 从声明帧一路传播到执行校验消费点，而非全局放宽。
    strict = replace(declared, factor_drift_quanta=0)
    with pytest.raises(AppBuilderError, match="corporate action"):
        ordinary_market_transform(
            rules, start_date="2021-04-09", share_conversions=(strict,)
        )(frame)


# ---------------------------------------------------------------------------
# #765 历史财务因子按公开时间参与选股：同一冻结（代表运行）内的
# 公告门控、报告期对照、晚修订切换与未来哨兵矩阵。
# ---------------------------------------------------------------------------

_FIN_IID = InstrumentId(3_000_001)
_FIN_TICKER = "600001.SH"
# 代表运行窗口：2026-10-08..2026-11-13（交易日），knowledge_lag=1。
_RUN_START, _RUN_END = "2026-10-08", "2026-11-13"


def _financial_matrix_provider(
    income_rows: list[dict[str, object]],
    *,
    balance_rows: list[dict[str, object]] | None = None,
    end: str = _RUN_END,
    omit_financial_snapshots: bool = False,
    financial_received_at: datetime = datetime(2026, 10, 12, 12, tzinfo=UTC),
    financial_snapshots: list[tuple[str, str, pl.DataFrame, pl.DataFrame]]
    | None = None,
) -> FrozenHistoryProvider:
    """Build one frozen stock provider around a disclosure-row matrix.

    ``financial_snapshots`` overrides the default single wide financial window
    with explicit ``(request_start, request_end, income, balance)`` snapshot
    payloads — used to reproduce the production window shapes (quarter
    backfill wide windows vs single-day pull windows).
    """
    days = [
        day
        for day in pl.date_range(
            date(2026, 9, 1), date.fromisoformat(end), eager=True
        ).to_list()
        if day.weekday() < 5
    ]
    bars = pl.DataFrame(
        {
            "source_ticker": [_FIN_TICKER] * len(days),
            "trade_date": days,
            "knowledge_date": [day + timedelta(days=1) for day in days],
            "open": [10.0] * len(days),
            "high": [10.0] * len(days),
            "low": [10.0] * len(days),
            "close": [10.0] * len(days),
            "pre_close": [10.0] * len(days),
            "volume": [1000000.0] * len(days),
            "amount": [100000.0] * len(days),
        }
    )
    if balance_rows is None:
        balance_rows = [
            {
                "source_ticker": _FIN_TICKER,
                "report_date": date(2026, 6, 30),
                "knowledge_date": date(2026, 9, 1),
                "net_assets": 100.0,
            }
        ]
    frames = {
        "stock_daily": bars,
        "adj_factor": bars.select(
            "source_ticker", "trade_date", "knowledge_date"
        ).with_columns(pl.lit(1.0).alias("adj_factor")),
        "stock_status": bars.select("source_ticker", "trade_date").with_columns(
            pl.lit(False).alias("is_suspended"),
            pl.lit("").alias("suspend_timing"),
            pl.lit(False).alias("is_st"),
            pl.lit("L").alias("list_status"),
        ),
        "stock_limit": bars.select("source_ticker", "trade_date").with_columns(
            pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
        ),
        "calendar": pl.DataFrame(
            {
                "trade_date": pl.date_range(
                    date(2026, 9, 1), date(2026, 12, 31), eager=True
                )
            }
        ).with_columns(pl.col("trade_date").dt.weekday().le(5).alias("is_open")),
        "income_statement": pl.DataFrame(
            income_rows,
            schema={
                "source_ticker": pl.String,
                "report_date": pl.Date,
                "knowledge_date": pl.Date,
                "net_profit": pl.Float64,
                "revenue": pl.Float64,
                "eps": pl.Float64,
            },
        ),
        "balance_sheet": pl.DataFrame(
            balance_rows,
            schema={
                "source_ticker": pl.String,
                "report_date": pl.Date,
                "knowledge_date": pl.Date,
                "net_assets": pl.Float64,
            },
        ),
    }
    snapshots: list[ProviderSnapshot] = []
    contents: dict[str, SnapshotContents] = {}
    if omit_financial_snapshots:
        frames.pop("income_statement")
        frames.pop("balance_sheet")
    if financial_snapshots is not None:
        frames.pop("income_statement")
        frames.pop("balance_sheet")
    for index, (dataset, frame) in enumerate(frames.items()):
        receipt = (
            financial_received_at
            if dataset in {"income_statement", "balance_sheet"}
            else _RECEIPT
        )
        snapshot = ProviderSnapshot.create(
            ProviderSnapshotDraft(
                dataset_id=dataset,
                source="tushare",
                request_start="2026-09-01",
                request_end=end,
                schema_version=f"{dataset}.v1",
                checksum=f"{index + 16:032x}",
                canonical_asset=DataAssetRef(dataset, "market"),
                request_parameters_hash=f"{index + 16:032x}",
                response_metadata=(),
                row_count=frame.height,
                payload_uri=f"{dataset}-financial.parquet",
                payload_retained=True,
                created_at=receipt,
            )
        )
        snapshots.append(snapshot)
        contents[snapshot.snapshot_id] = SnapshotContents(
            snapshot, None, receipt, frame
        )
    for offset, (request_start, request_end, income, balance) in enumerate(
        financial_snapshots or []
    ):
        for dataset, frame in (
            ("income_statement", income),
            ("balance_sheet", balance),
        ):
            snapshot = ProviderSnapshot.create(
                ProviderSnapshotDraft(
                    dataset_id=dataset,
                    source="tushare",
                    request_start=request_start,
                    request_end=request_end,
                    schema_version=f"{dataset}.v1",
                    checksum=f"{len(snapshots) + offset + 64:032x}",
                    canonical_asset=DataAssetRef(dataset, "market"),
                    request_parameters_hash=f"{len(snapshots) + offset + 64:032x}",
                    response_metadata=(),
                    row_count=frame.height,
                    payload_uri=f"{dataset}-{offset}-window.parquet",
                    payload_retained=True,
                    created_at=datetime.fromisoformat(request_end).replace(
                        hour=12, tzinfo=UTC
                    ),
                )
            )
            snapshots.append(snapshot)
            contents[snapshot.snapshot_id] = SnapshotContents(
                snapshot, None, snapshot.created_at, frame
            )
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.side_effect = lambda **kw: tuple(
        s for s in snapshots if s.dataset_id == kw.get("dataset_id", s.dataset_id)
    )
    reader.read.side_effect = lambda identity, **_: contents[identity]
    provider = FrozenHistoryProvider(reader, frozen_at=_RECEIPT)
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids={_FIN_TICKER: _FIN_IID},
            asset_class="stock",
            start=_RUN_START,
            end=end,
            financial_datasets=("income_statement", "balance_sheet") if True else (),
        )
    )
    return provider


def test_standalone_statement_does_not_backdate_values_before_receipt():
    provider = _financial_matrix_provider(
        [
            {
                "source_ticker": _FIN_TICKER,
                "report_date": date(2026, 6, 30),
                "knowledge_date": date(2026, 10, 13),
                "net_profit": 20.0,
                "revenue": 100.0,
                "eps": 2.0,
            },
        ],
        financial_received_at=_RECEIPT,
    )
    before = provider.get_income_statement(int(_FIN_IID), date(2026, 11, 9))
    assert before is not None
    assert before.is_empty()
    after = provider.get_income_statement(int(_FIN_IID), date(2026, 11, 10))
    assert after is not None
    assert after["eps"].item() == 2.0


def test_haiqin_income_uses_the_values_proven_by_each_issuer_notice():
    scope = {"600753.SH": _IID}
    acquired = datetime(2026, 11, 20, 3, tzinfo=UTC)
    frame_provider = FrozenHistoryProvider(None, frozen_at=acquired)
    frame = frame_provider._merge_financial_payloads(
        "income_statement", (), scope, "2026-06-30"
    )
    assert frame.select("knowledge_date", "eps", "total_profit").rows() == [
        (date(2025, 8, 24), 0.032, 10_933_950.20),
        (date(2026, 4, 12), 0.032, 10_987_925.24),
        (date(2026, 6, 12), 0.033, 10_987_925.24),
    ]
    assert frame["rd_exp"].null_count() == 3
    assert {source["snapshot_id"] for source in frame_provider.sources} == set(
        frame["source_snapshot_id"]
    )
    frame_provider._frames["income_statement"] = frame
    frame_provider._frames["balance_sheet"] = pl.DataFrame(
        {
            "instrument_id": [int(_IID)] * 2,
            "report_date": [date(2024, 12, 31), date(2025, 6, 30)],
            "knowledge_date": [date(2025, 4, 30), date(2026, 6, 13)],
            "net_assets": [100_000_000.0, 200_000_000.0],
        }
    )
    for cutoff, eps, roe in (
        (date(2026, 4, 11), 0.032, None),
        (date(2026, 4, 12), 0.032, None),
        (date(2026, 6, 11), 0.032, None),
        (date(2026, 6, 12), 0.033, None),
        (date(2026, 6, 13), 0.033, 7_522_602.56 / 200_000_000.0),
    ):
        values = frame_provider.financial_snapshot([_IID], cutoff).row(0, named=True)
        assert values["eps"] == eps
        assert values["roe"] == roe
    earlier_build = FrozenHistoryProvider(None, frozen_at=acquired - timedelta(hours=1))
    with pytest.raises(AppBuilderError, match="missing retained income_statement"):
        earlier_build._merge_financial_payloads(
            "income_statement", (), scope, "2026-06-30"
        )


def test_reviewed_statement_obeys_the_issuer_code_on_the_notice_date():
    provider = FrozenHistoryProvider(
        None, frozen_at=datetime(2026, 11, 20, 3, tzinfo=UTC)
    )
    provider.disclosure_code_periods = [
        (int(_IID), "600753.SH", "2000-01-01", "2025-08-23"),
        (int(_IID), "600754.SH", "2025-08-24", None),
    ]
    frame = provider._merge_financial_payloads(
        "income_statement", (), {"600753.SH": _IID}, "2026-06-30"
    )
    assert frame["knowledge_date"].to_list() == [date(2025, 8, 24)]
    assert len(provider.sources) == 1


def test_reviewed_income_statement_wins_over_same_disclosure_vendor_capture(
    monkeypatch,
):
    provider = FrozenHistoryProvider(
        None, frozen_at=datetime(2026, 11, 20, 3, tzinfo=UTC)
    )
    anchor = date(2026, 4, 11)
    published, _, _ = _provider()
    template = next(
        snapshot
        for snapshot in published._reader.list_snapshots()
        if snapshot.dataset_id == "income_statement"
    )
    snapshot = replace(template, created_at=datetime(2026, 4, 11, 12, tzinfo=UTC))
    frame = pl.DataFrame(
        {
            "source_ticker": ["600753.SH"],
            "report_date": [date(2025, 6, 30)],
            "knowledge_date": [anchor],
            "eps": [999.0],
        }
    )
    monkeypatch.setattr(provider, "_read_verified_snapshot", lambda _: frame)
    versions = provider._merge_financial_payloads(
        "income_statement", (snapshot,), {"600753.SH": _IID}, "2026-04-30"
    )
    same_disclosure = versions.filter(pl.col("source_disclosure_date") == anchor)
    assert same_disclosure.select("source", "eps").rows() == [
        ("cninfo:issuer-disclosure", 0.032)
    ]


def test_report_period_is_not_a_knowledge_date_within_one_run():
    """公告前不可用、公告后可用；报告期早于运行起点不能替代披露锚。"""
    provider = _financial_matrix_provider(
        [
            {
                "source_ticker": _FIN_TICKER,
                "report_date": date(2026, 6, 30),
                "knowledge_date": date(2026, 10, 13),
                "net_profit": 20.0,
                "revenue": 100.0,
                "eps": 1.0,
            }
        ]
    )
    # 报告期 2026-06-30 早已过去，但公告（披露锚）2026-10-13 尚未到达：
    # 运行内 10-13 之前的会话不可消费该报告（报告期不是可知日期）。
    before = provider.get_income_statement(int(_FIN_IID), date(2026, 10, 12))
    assert before is not None
    assert before.is_empty()
    # 公告日当天即成为当时可见版本。
    on_announcement = provider.get_income_statement(int(_FIN_IID), date(2026, 10, 13))
    assert on_announcement is not None
    assert on_announcement.height == 1
    assert on_announcement["net_profit"].to_list() == [20.0]


def test_late_revision_switches_visible_version_inside_one_run():
    """同一报告期多次披露：修订公告前后，同一运行取到不同披露版本。"""
    provider = _financial_matrix_provider(
        [
            {
                "source_ticker": _FIN_TICKER,
                "report_date": date(2026, 6, 30),
                "knowledge_date": date(2026, 10, 13),
                "net_profit": 20.0,
                "revenue": 100.0,
                "eps": 1.0,
            },
            {
                "source_ticker": _FIN_TICKER,
                "report_date": date(2026, 6, 30),
                "knowledge_date": date(2026, 10, 20),
                "net_profit": 5.0,
                "revenue": 100.0,
                "eps": 1.0,
            },
        ]
    )
    # 修订公告（10-20）前的最后一个会话仍取首披版本。
    pre_revision = provider.get_income_statement(int(_FIN_IID), date(2026, 10, 19))
    assert pre_revision is not None
    assert pre_revision["net_profit"].to_list() == [20.0]
    # 修订公告当天的会话起收敛到新披露版本。
    post_revision = provider.get_income_statement(int(_FIN_IID), date(2026, 10, 20))
    assert post_revision is not None
    assert post_revision["net_profit"].to_list() == [5.0]


def test_future_disclosure_sentinel_never_enters_any_run_session():
    """披露锚晚于运行终点的哨兵行在任何会话都不可见；内侧阳性对照可见。"""
    provider = _financial_matrix_provider(
        [
            {
                "source_ticker": _FIN_TICKER,
                "report_date": date(2026, 6, 30),
                "knowledge_date": date(2026, 10, 13),
                "net_profit": 20.0,
                "revenue": 100.0,
                "eps": 1.0,
            },
            # 未来哨兵：同一报告期的更晚披露，披露锚在运行终点之后。
            {
                "source_ticker": _FIN_TICKER,
                "report_date": date(2026, 6, 30),
                "knowledge_date": date(2026, 12, 31),
                "net_profit": 999.0,
                "revenue": 100.0,
                "eps": 1.0,
            },
        ]
    )
    for asof in (date(2026, 10, 13), date(2026, 11, 12), date(2026, 11, 13)):
        visible = provider.get_income_statement(int(_FIN_IID), asof)
        assert visible is not None
        assert visible.height == 1
        assert visible["net_profit"].to_list() == [20.0]
    # 哨兵行从未进入冻结帧：冻结网格止于运行终点。
    frozen = _eager(provider._frames["income_statement"])
    assert frozen.filter(pl.col("knowledge_date") == date(2026, 12, 31)).is_empty()


def test_cross_weekend_disclosure_in_pull_only_snapshots_enters_freeze():
    """F1 回归：单日拉取窗内的跨周末公告不得被窗 lineage 静默剔除。

    生产形态：季度回补快照是宽公告日窗，日线增量快照窗=拉取日。公告日为
    非交易日（如周六 2026-10-31 的三季报）只出现在之后的单日拉取 payload
    里——窗不覆盖该公告日格。冻结必须按披露键直接归并全部候选 payload，
    不得依赖「拉取日窗包含公告日」，否则该披露静默缺失、缺证门不触发。
    """
    h1 = {
        "source_ticker": _FIN_TICKER,
        "report_date": date(2026, 6, 30),
        "knowledge_date": date(2026, 8, 28),
        "net_profit": 100.0,
        "revenue": 1000.0,
        "eps": 1.0,
    }
    # 周六公告的 Q3 报告：只存在于周一 11-02 拉取快照 payload。
    q3 = {
        "source_ticker": _FIN_TICKER,
        "report_date": date(2026, 9, 30),
        "knowledge_date": date(2026, 10, 31),
        "net_profit": 199.0,
        "revenue": 1000.0,
        "eps": 2.0,
    }
    income_schema = {
        "source_ticker": pl.String,
        "report_date": pl.Date,
        "knowledge_date": pl.Date,
        "net_profit": pl.Float64,
        "revenue": pl.Float64,
        "eps": pl.Float64,
    }
    balance_schema = {
        "source_ticker": pl.String,
        "report_date": pl.Date,
        "knowledge_date": pl.Date,
        "net_assets": pl.Float64,
    }

    def _balance(rows: list[dict[str, object]]) -> pl.DataFrame:
        return pl.DataFrame(
            [
                {
                    "source_ticker": row["source_ticker"],
                    "report_date": row["report_date"],
                    "knowledge_date": row["knowledge_date"],
                    "net_assets": 1000.0,
                }
                for row in rows
            ],
            schema=balance_schema,
        )

    # 晚到拉取快照同键重发 H1，修正值不得进入早于观察的会话。
    h1_reissued = {**h1, "net_profit": 101.0}
    provider = _financial_matrix_provider(
        [],
        financial_snapshots=[
            # 8 月宽窗回补：覆盖 H1 公告日。
            (
                "2026-08-01",
                "2026-08-31",
                pl.DataFrame([h1], schema=income_schema),
                _balance([h1]),
            ),
            # 11-02 单日拉取窗：payload 含周六 10-31 公告的 Q3 与重发的 H1。
            (
                "2026-11-02",
                "2026-11-02",
                pl.DataFrame([q3, h1_reissued], schema=income_schema),
                _balance([q3, h1]),
            ),
        ],
    )
    frozen = _eager(provider._frames["income_statement"])
    # Q3 行必须进入冻结帧（当前窗 lineage 剔除 → 红）。
    q3_rows = frozen.filter(pl.col("report_date") == date(2026, 9, 30))
    assert q3_rows.height == 1
    assert q3_rows["knowledge_date"].to_list() == [date(2026, 11, 3)]
    h1_rows = frozen.filter(pl.col("report_date") == date(2026, 6, 30))
    assert h1_rows["net_profit"].to_list() == [100.0, 101.0]
    # Q3 公告前只看见当时已经公开的 H1。
    before = provider.get_income_statement(int(_FIN_IID), date(2026, 10, 30))
    assert before is not None
    assert before["report_date"].to_list() == [date(2026, 6, 30)]
    assert before["net_profit"].to_list() == [100.0]
    received = provider.get_income_statement(int(_FIN_IID), date(2026, 11, 2))
    assert received is not None
    assert received["net_profit"].to_list() == [100.0]
    # 周一采集的值自上海时间周二可见。
    after = provider.get_income_statement(int(_FIN_IID), date(2026, 11, 3))
    assert after is not None
    assert after["report_date"].to_list() == [date(2026, 9, 30)]
    assert after["net_profit"].to_list() == [199.0]


def test_dirty_future_report_period_pins_lane_gates(tmp_path):
    """F2 对照：报告期晚于披露锚的脏行在两车道的既定门控（#765 留证）。

    活车道 SQLite 读取器（#628 收敛）闸门是 (knowledge_date, effective_from,
    effective_to) 版本轴，不含 report_date<=as_of；脏行（report_date 晚于
    knowledge_date）在其版本区间内可见并按 report_date 倒序居首。冻结车道
    ``_financial`` 另有 report_date<=asof 门，同一脏行被剔除——保守侧，未来
    报告期不参与历史因子。上游 ``_dedupe_fina_disclosure_key`` 去重后当前
    无可观察差异；两侧语义由此钉住，如需统一收敛另立票裁决。
    """
    dirty = {
        "source_ticker": _FIN_TICKER,
        "report_date": date(2026, 12, 31),
        "knowledge_date": date(2026, 10, 31),
        "net_profit": 777.0,
        "revenue": 1000.0,
        "eps": 7.0,
    }
    clean = {
        "source_ticker": _FIN_TICKER,
        "report_date": date(2026, 6, 30),
        "knowledge_date": date(2026, 8, 28),
        "net_profit": 100.0,
        "revenue": 1000.0,
        "eps": 1.0,
    }
    provider = _financial_matrix_provider([dirty, clean])
    frozen_visible = provider.get_income_statement(int(_FIN_IID), date(2026, 11, 6))
    assert frozen_visible is not None
    assert frozen_visible["report_date"].to_list() == [date(2026, 6, 30)]
    assert frozen_visible["net_profit"].to_list() == [100.0]

    # 活车道：同一行集写入真实 SQLite 读模型，#628 读取器无 report_date 门。
    pool = SQLitePool(str(tmp_path / "live.sqlite"))
    try:
        client = SQLiteClient(pool)
        pool.get_connection().execute(
            """CREATE TABLE IF NOT EXISTS income_statement (
            instrument_id INTEGER NOT NULL,
            report_date DATE NOT NULL,
            knowledge_date DATE NOT NULL,
            effective_from DATE NOT NULL,
            effective_to DATE,
            revenue REAL,
            operating_revenue REAL,
            operating_profit REAL,
            net_profit REAL,
            eps REAL,
            observed_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (instrument_id, report_date, effective_from)
        )"""
        )
        insert = (
            "INSERT INTO income_statement VALUES "
            "(?, ?, ?, ?, NULL, ?, NULL, NULL, ?, ?, '')"
        )
        pool.get_connection().executemany(
            insert,
            [
                (
                    int(_FIN_IID),
                    row["report_date"].isoformat(),
                    row["knowledge_date"].isoformat(),
                    row["knowledge_date"].isoformat(),
                    row["revenue"],
                    row["net_profit"],
                    row["eps"],
                )
                for row in (dirty, clean)
            ],
        )
        live = IncomeStatementReader(INCOME_STATEMENT_SPEC, client).get(
            int(_FIN_IID), date(2026, 11, 6)
        )
        assert live.height == 2
        # 定序（report_date 倒序）使脏行居首——快照闭包取首行即得脏值；
        # 这是活车道既定语义，与冻结车道的剔除构成钉住的对照。
        # （SQLite DATE 列读回为 ISO 字符串。）
        assert live["report_date"].to_list() == ["2026-12-31", "2026-06-30"]
    finally:
        pool.close_all()


def _freeze_without_financial_evidence(evidence: str) -> None:
    if evidence == "empty-payload":
        # 目录有快照，但运行范围内一份披露都冻不到。
        _financial_matrix_provider([])
    else:
        # 目录里根本没有财务快照。
        _financial_matrix_provider(
            [
                {
                    "source_ticker": _FIN_TICKER,
                    "report_date": date(2026, 6, 30),
                    "knowledge_date": date(2026, 10, 13),
                    "net_profit": 20.0,
                    "revenue": 100.0,
                    "eps": 1.0,
                }
            ],
            omit_financial_snapshots=True,
        )


@pytest.mark.parametrize("evidence", ["no-snapshot", "empty-payload"])
def test_stock_history_without_financial_evidence_fails_closed(evidence):
    """股票历史冻结缺财务证据必须显式阻断，不得静默全现金运行（#765）。"""
    with pytest.raises(
        AppBuilderError, match=r"missing retained (income_statement|balance_sheet)"
    ):
        _freeze_without_financial_evidence(evidence)


@pytest.mark.pit
def test_recent_history_matches_full_adjustment_with_sparse_and_late_factors():
    provider, _, _ = _provider()
    quote = provider._frame_view("etf_daily").limit(1).collect()
    factor = provider._frame_view("fund_adj").limit(1).collect()
    base = date(2014, 10, 1)

    def rows(template, offsets, iid):
        return pl.concat(
            [
                template.with_columns(
                    pl.lit(int(iid), dtype=pl.Int64).alias("instrument_id"),
                    pl.lit(base + timedelta(days=day)).alias("trade_date"),
                    pl.lit(base + timedelta(days=known)).alias("knowledge_date"),
                    pl.lit(f"{iid}-{day}-{known}").alias("source_snapshot_id"),
                )
                for day, known in offsets
            ]
        )

    sparse = InstrumentId(int(_IID) + 1)
    provider._ticker_ids["SPARSE"] = sparse
    provider._frames["etf_daily"] = pl.concat(
        [
            rows(quote, [(2, 2), (26, 26), (27, 27), (28, 35)], _IID),
            rows(quote, [(1, 1), (20, 20)], sparse),
        ]
    )
    provider._frames["fund_adj"] = pl.concat(
        [
            rows(factor, [(2, 2), (25, 25), (28, 28), (28, 35)], _IID),
            rows(factor, [(1, 1), (28, 28)], sparse),
        ]
    ).with_columns((pl.col("trade_date").dt.day() * 1.0).alias("adj_factor"))
    query = BarQuery(
        instruments=("510300.SH", "SPARSE"),
        start=base.isoformat(),
        end="2014-10-30",
        adj="qfq",
        asof="2014-10-31",
    )
    expected = (
        provider.get_bars(query).group_by("instrument_id", maintain_order=True).tail(2)
    )
    assert provider.recent_bars(query, 2).equals(expected)

    # The requested rows still have their native factors when an unused old price
    # predates all known factors. A smaller and a wider search agree.
    provider._frames["fund_adj"] = provider._frame_view("fund_adj").filter(
        ~(
            (pl.col("instrument_id") == int(_IID))
            & (pl.col("trade_date") == base + timedelta(days=2))
        )
    )
    assert provider.recent_bars(query, 2).equals(expected)
    assert provider.recent_bars(
        replace(
            query,
            start=(base + timedelta(days=2)).isoformat(),
            instruments=("510300.SH",),
        ),
        2,
    ).equals(expected.filter(pl.col("instrument_id") == int(_IID)))


def test_recent_history_counts_sessions_after_selecting_visible_quote_revisions():
    provider, _, _ = _provider()
    daily = provider._frame_view("etf_daily").collect()
    revision = daily.filter(pl.col("trade_date") == date(2014, 10, 15)).with_columns(
        pl.lit(date(2014, 10, 17)).alias("knowledge_date"),
        pl.lit(12.0).alias("close"),
        pl.lit("late-close").alias("source_snapshot_id"),
    )
    provider._frames["etf_daily"] = pl.concat([daily, revision])
    query = BarQuery(
        instruments=("510300.SH",),
        start="2014-10-13",
        end="2014-10-15",
        asof="2014-10-16",
        adj="qfq",
    )
    first = provider.recent_bars(query, 3)
    assert first["close"].to_list() == [10.0, 10.0, 10.0]
    revised = provider.recent_bars(replace(query, asof="2014-10-17"), 3)
    assert revised["trade_date"].equals(first["trade_date"])
    assert revised["close"].to_list() == [10.0, 10.0, 12.0]
    assert revised["source_snapshot_id"][-1] == "late-close"


@pytest.mark.parametrize("stock", [True, False])
def test_frozen_adjustment_uses_mode_specific_factor_lineage(stock):
    provider, _, _ = _provider(stock=stock, future_close=200.0)
    dataset = "adj_factor" if stock else "fund_adj"
    factors = provider._frame_view(dataset).collect()
    factors = factors.with_columns(
        pl.when(pl.col("trade_date") < date(2014, 10, 16))
        .then(2.0)
        .otherwise(4.0)
        .alias("adj_factor"),
        pl.when(pl.col("trade_date") < date(2014, 10, 16))
        .then(pl.lit("before-action"))
        .otherwise(pl.lit("after-action"))
        .alias("source_snapshot_id"),
    )
    late_revision = factors.tail(1).with_columns(
        pl.lit(5.0).alias("adj_factor"),
        pl.lit("revised-factor").alias("source_snapshot_id"),
    )
    provider._frames[dataset] = pl.concat([factors.head(4), late_revision])
    query = BarQuery(
        instruments=("000001.SZ" if stock else "510300.SH",),
        start="2014-10-13",
        end="2014-10-17",
        asof="2014-10-17",
        adj="hfq",
    )

    hfq = provider.get_bars(query)
    assert hfq["close"].to_list() == [20.0, 20.0, 20.0, 40.0]
    assert hfq["adjustment_source_snapshot_id"].to_list() == [
        "before-action",
        "before-action",
        "before-action",
        "after-action",
    ]
    later = provider.get_bars(replace(query, asof="2014-10-18"))
    assert later["close"][-1] == 1000.0
    assert later["adjustment_source_snapshot_id"][-1] == "revised-factor"

    qfq = provider.get_bars(replace(query, adj="qfq"))
    assert qfq["close"].to_list() == [5.0, 5.0, 5.0, 10.0]
    assert (
        qfq["adjustment_baseline_source_snapshot_id"].to_list() == ["after-action"] * 4
    )
    assert qfq["adjustment_source_snapshot_id"][0].startswith("snapshot-set:")
    assert qfq["adjustment_source_snapshot_id"][-1] == "after-action"


def test_issuer_restructuring_reference_requires_same_anchor_and_native_factors():
    provider, _, _ = _provider(stock=True)
    days = [date(2014, 10, day) for day in range(13, 18)]
    digest = "e3378810c79be1ee497c30f831a64954413174aeef19df97eaa76531d332a50f"
    factor_ids = [f"snapshot:tushare:adj_factor:sha256:{i:064x}" for i in range(5)]
    ruling = DividendAmountRuling.model_validate(
        {
            "source_ticker": "000001.SZ",
            "ex_date": days[2],
            "basis": "issuer notice",
            "suspension_reference": {
                "notice_url": "https://example.com/notice",
                "notice_sha256": digest,
                "observed_at": _RECEIPT,
                "notice_date": days[0],
                "prior_session": days[1],
                "anchor_date": days[0],
                "anchor_close": 8.41,
                "reference_close": 7.19,
            },
        }
    )
    ref = ruling.suspension_reference
    assert ref is not None
    with pytest.raises(ValueError, match="checksum mismatch"):
        ref.model_copy(update={"notice_sha256": "3" * 64}).verify_notice()
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = ()
    reader.completed_ids.return_value = frozenset()

    def recipe(time):
        prepared = FrozenHistoryProvider(
            reader, frozen_at=time, dividend_amount_rulings=(ruling,)
        )
        return prepared.pin_preparation_sources("immutable", MagicMock(), None)

    assert recipe(_RECEIPT - timedelta(seconds=1)) != recipe(_RECEIPT)
    assert recipe(_RECEIPT) == recipe(_RECEIPT + timedelta(seconds=1))
    provider._dividend_amount_rulings = (ruling,)
    provider._frames["adj_factor"] = pl.DataFrame(
        {
            "instrument_id": [int(_IID)] * 5,
            "trade_date": days,
            "adj_factor": [4.951, 4.951, 5.792, 5.792, 5.792],
            "source_snapshot_id": factor_ids,
            "knowledge_date": days,
        }
    )
    bars = pl.DataFrame(
        {
            "instrument_id": [int(_IID)] * 5,
            "trade_date": days,
            "knowledge_date": days,
            "is_valuation_only": [False, True, True, True, False],
            "valuation_date": [None, days[0], days[0], days[0], None],
            "source_ticker": ["000001.SZ"] * 5,
            "source_snapshot_id": ["snapshot:tushare:stock_daily:sha256:" + "a" * 64]
            * 5,
            "status_source_snapshot_id": [
                "snapshot:tushare:stock_status:sha256:" + "b" * 64
            ]
            * 5,
            "adjustment_source_snapshot_id": factor_ids,
            "adj_factor": [4.951, 4.951, 5.792, 5.792, 5.792],
            "is_suspended": [False, True, True, True, False],
            "volume": [1, 0, 0, 0, 1],
            "amount": [8.41, 0.0, 0.0, 0.0, 7.3],
            **{
                col: [8.41, 8.41, 8.41, 8.41, 7.3]
                for col in ("close", "open", "high", "low", "pre_close")
            },
        }
    )
    result = provider._apply_suspended_stock_references(bars)
    assert result["close"].to_list() == [8.41, 8.41, 7.19, 7.19, 7.3]
    assert result["issuer_reference_source_snapshot_id"].to_list() == [
        None,
        None,
        "cninfo:issuer-disclosure:sha256:" + digest,
        "cninfo:issuer-disclosure:sha256:" + digest,
        None,
    ]
    assert result["reference_ex_factor_source_snapshot_id"].to_list() == [
        None,
        None,
        factor_ids[2],
        factor_ids[2],
        None,
    ]
    assert result["valuation_date"].to_list() == bars["valuation_date"].to_list()
    unaffected = provider._apply_suspended_stock_references(bars.head(2))
    assert unaffected.schema == result.schema
    assert unaffected["issuer_reference_source_snapshot_id"].null_count() == 2
    complete_native = provider._frame_view("adj_factor").collect()
    provider._frames["adj_factor"] = complete_native.filter(
        pl.col("trade_date") >= days[3]
    )
    with patch.object(
        provider, "_freeze_dataset", return_value=complete_native.head(3)
    ) as read:
        narrowed = provider._apply_suspended_stock_references(bars.tail(2))
    assert narrowed.equals(result.tail(2))
    assert read.call_args.kwargs["start"] == str(days[1])
    provider._frames["adj_factor"] = complete_native
    broken = bars.with_columns(
        pl.when(pl.col("trade_date") == days[2])
        .then(pl.lit("derived:missing"))
        .otherwise(pl.col("adjustment_source_snapshot_id"))
        .alias("adjustment_source_snapshot_id")
    )
    with pytest.raises(AppBuilderError, match="issuer reference"):
        provider._apply_suspended_stock_references(broken)
    provider.sources.extend(
        {"snapshot_id": item, "verified": True} for item in factor_ids
    )
    native = provider._frame_view("adj_factor").collect()
    provider._frames["adj_factor"] = native.with_columns(
        pl.lit(date(2099, 1, 1)).alias("knowledge_date")
    )
    with pytest.raises(AppBuilderError, match="issuer reference"):
        provider._apply_suspended_stock_references(bars)
    provider._frames["adj_factor"] = native
    provider.isolate_active_gaps = True
    provider._frames["adj_factor"] = pl.concat(
        [
            provider._frames["adj_factor"].filter(pl.col("trade_date") != days[2]),
            provider._frames["adj_factor"].filter(pl.col("trade_date") == days[1]),
        ]
    )
    result = provider._apply_suspended_stock_references(bars)
    assert result["trade_date"].to_list() == [days[0], days[1], days[4]]
    assert (
        _eager(provider._frames["execution_gaps"])["trade_date"].to_list() == days[2:4]
    )


def test_issuer_halt_without_vendor_status_marks_only_the_requested_window():
    provider, _, _ = _provider(stock=True, halted=True)
    days = [date(2014, 10, 14), date(2014, 10, 15)]
    provider._frames["stock_status"] = provider._frame_view("stock_status").filter(
        ~pl.col("trade_date").is_in(days)
    )
    source = "cninfo:issuer-disclosure:sha256:" + "a" * 64
    provider._frames["issuer_suspensions"] = pl.DataFrame(
        {
            "instrument_id": [int(_IID)] * 2,
            "trade_date": days,
            "source_snapshot_id": [source] * 2,
            "vendor_status_snapshot_id": pl.Series([None, None], dtype=pl.String),
        }
    )
    query = BarQuery(
        instruments=("000001.SZ",),
        start="2014-10-14",
        end="2014-10-14",
        with_execution_state=True,
    )
    mark = provider.get_bars(query)
    assert mark.select(
        "trade_date",
        "valuation_date",
        "is_valuation_only",
        "is_suspended",
        "is_st",
        "list_status",
        "volume",
        "amount",
        "status_source_snapshot_id",
    ).rows() == [
        (days[0], date(2014, 10, 13), True, True, None, None, 0.0, 0.0, source)
    ]

    from ditto_application.processes.ingestion.ordinary_market import (
        HistoricalRuleInputs,
        build_ordinary_rules,
    )

    roster = [
        {
            "source_ticker": "000001.SZ",
            "ticker": "000001",
            "instrument_id": int(_IID),
            "list_date": "1991-04-03",
            "exchange": "SZSE",
            "asset_class": "stock",
        }
    ]
    # A fabricated notice on the synthetic fixture cannot set risk history.
    with pytest.raises(ValueError, match="issuer status is outside"):
        build_ordinary_rules(
            None,
            [int(_IID)],
            asset_class="stock",
            commission_rate=0,
            period=(query.start, query.end),
            historical_inputs=HistoricalRuleInputs(
                roster, [query.start], mark, source_cutoff=_RECEIPT
            ),
        )
    provider._frames["stock_daily"] = provider._frame_view("stock_daily").filter(
        pl.col("trade_date") > days[0]
    )
    with pytest.raises(AppBuilderError, match="missing prior suspension valuation"):
        provider.get_bars(query)
    provider.roster = roster
    provider.isolate_active_gaps = True
    provider.execution_required_from = query.start
    assert provider.get_bars(query).is_empty()
    gaps = provider.execution_gaps()
    assert gaps is not None
    assert gaps.select("instrument_id", "trade_date", "execution_gap").rows() == [
        (int(_IID), days[0], "missing_valuation_anchor")
    ]


def test_suspension_mark_without_a_native_factor_is_isolated_before_the_window():
    """A carried mark is derived: its lost factor is a gap in warmup too."""
    provider, _, _ = _provider(stock=True, halted=True)
    days = [date(2014, 10, 13) + timedelta(days=i) for i in range(3)]
    provider.roster = [{"source_ticker": "000001.SZ", "instrument_id": int(_IID)}]
    provider.isolate_active_gaps = True
    provider.execution_required_from = "2014-10-15"
    query = BarQuery(
        instruments=("000001.SZ",),
        start="2014-10-13",
        end="2014-10-15",
        with_execution_state=True,
    )
    provider._frames["adj_factor"] = provider._frame_view("adj_factor").filter(
        pl.col("trade_date") != days[1]
    )
    bars = provider.get_bars(query)
    assert bars.select("trade_date", "is_valuation_only").rows() == [
        (days[0], False),
        (days[2], True),
    ]
    gaps = provider.execution_gaps()
    assert gaps is not None
    assert gaps.select("instrument_id", "trade_date", "execution_gap").rows() == [
        (int(_IID), days[1], "missing_valuation_factor")
    ]
    expected = pl.DataFrame({"instrument_id": [int(_IID)] * 3, "trade_date": days})
    # The seed session feeds the first execution day; the recorded gap explains it,
    # and only that one reason does.
    provider.require_quote_coverage(expected, bars, execution_start="2014-10-14")
    recorded = provider._frames["execution_gaps"]
    provider._frames["execution_gaps"] = gaps.with_columns(
        pl.lit("missing_quote").alias("execution_gap")
    )
    with pytest.raises(AppBuilderError, match="lacks required quotes"):
        provider.require_quote_coverage(expected, bars, execution_start="2014-10-14")
    provider._frames["execution_gaps"] = recorded
    # An absence nothing recorded is still unexplained there.
    with pytest.raises(AppBuilderError, match="lacks required quotes"):
        provider.require_quote_coverage(
            expected, bars.tail(1), execution_start="2014-10-13"
        )
    # On the execution-state path an observed trade that lost its factor is a
    # contradiction before the window.
    provider._frames["adj_factor"] = provider._frame_view("adj_factor").filter(
        pl.col("trade_date") != days[0]
    )
    with pytest.raises(
        AppBuilderError, match="missing or invalid frozen execution adjustment factors"
    ):
        provider.get_bars(query)


def test_etf_warmup_halt_exempts_only_the_declared_day_and_keeps_its_source():
    day = date(2014, 10, 14)
    reference = pl.DataFrame(
        {
            "source_ticker": ["510300.SH"],
            "field": ["trading_restriction"],
            "value": ["full_session_suspension"],
            "unit": ["text"],
            "list_date": ["2012-05-28"],
            "effective_from": [day.isoformat()],
            "effective_to": [(day + timedelta(days=1)).isoformat()],
            "basis": ["https://example.test/issuer-notice"],
        }
    )
    provider, snapshots, _ = _provider(etf_reference=reference)
    provider.roster = [
        {
            "instrument_id": int(_IID),
            "source_ticker": "510300.SH",
            "ticker": "510300",
            "asset_class": "etf",
            "exchange": "SSE",
            "list_date": "2012-05-28",
            "delist_date": None,
        }
    ]
    provider.freeze_etf_reference()
    bars = provider.get_bars(
        BarQuery(
            instruments=("510300.SH",),
            start="2014-10-13",
            end="2014-10-16",
        )
    )
    expected = bars.select("instrument_id", "trade_date")
    missing = bars.filter(pl.col("trade_date") != day)
    provider.require_quote_coverage(expected, missing, execution_start="2014-10-16")
    receipt = next(s for s in snapshots if s.dataset_id == "etf_reference")
    halts = _eager(provider._frames["warmup_suspensions"])
    assert halts.select(
        "trade_date", "source_ticker", "source_snapshot_id", "basis"
    ).rows() == [
        (day, "510300.SH", receipt.snapshot_id, "https://example.test/issuer-notice")
    ]
    datasets, _ = provider.publication(
        PublicationInputs(
            source_observations=tuple(snapshot.snapshot_id for snapshot in snapshots),
            source_cutoff=provider.frozen_at,
            mapping_hash="a" * 64,
            rules_hash="b" * 64,
            code_hash="c" * 64,
            environment_hash="d" * 64,
            limitations=(),
        ),
        start="2014-10-13",
        end="2014-10-16",
        execution=missing,
    )
    assert datasets["warmup_suspensions"].time_semantics == "execution"
    with pytest.raises(AppBuilderError, match=r"suspension valuation.*2014-10-14"):
        provider.require_quote_coverage(expected, missing, execution_start="2014-10-14")
    placeholder = bars.with_columns(
        pl.when(pl.col("trade_date") == day)
        .then(0.0)
        .otherwise(pl.col(measure))
        .alias(measure)
        for measure in ("volume", "amount")
    )
    with pytest.raises(AppBuilderError, match=r"suspension valuation.*2014-10-14"):
        provider.require_quote_coverage(
            expected, placeholder, execution_start="2014-10-14"
        )
    with pytest.raises(AppBuilderError, match=r"lacks required quotes.*2014-10-15"):
        provider.require_quote_coverage(
            expected,
            missing.filter(pl.col("trade_date") != date(2014, 10, 15)),
            execution_start="2014-10-16",
        )
    with pytest.raises(AppBuilderError, match=r"quotes contradict.*2014-10-14"):
        provider.require_quote_coverage(expected, bars, execution_start="2014-10-14")
    provider.roster[0]["list_date"] = "2014-01-01"
    with pytest.raises(AppBuilderError, match=r"lacks required quotes.*2014-10-14"):
        provider.require_quote_coverage(expected, missing, execution_start="2014-10-16")


def test_etf_archived_zero_turnover_uses_only_the_prior_native_quote() -> None:
    day = date(2014, 10, 14)
    facts = pl.DataFrame(
        {
            "source_ticker": ["510300.SH"],
            "field": ["non_trading_valuation_close"],
            "value": ["10.0"],
            "unit": ["price"],
            "list_date": ["2012-05-28"],
            "effective_from": [day.isoformat()],
            "effective_to": [(day + timedelta(days=1)).isoformat()],
            "basis": ["https://example.test/zero-turnover-archive"],
        }
    )
    provider, snapshots, _ = _provider(etf_reference=facts)
    provider.roster = [
        {
            "instrument_id": int(_IID),
            "source_ticker": "510300.SH",
            "ticker": "510300",
            "asset_class": "etf",
            "exchange": "SSE",
            "list_date": "2012-05-28",
            "delist_date": None,
        }
    ]
    provider.freeze_etf_reference()
    factors = _eager(provider._frames["fund_adj"]).with_columns(
        pl.col("trade_date").alias("knowledge_date")
    )
    provider._frames["fund_adj"] = factors
    bars = provider.get_bars(
        BarQuery(instruments=("510300.SH",), start="2014-10-13", end="2014-10-17")
    ).with_columns(pl.lit(3.0).alias("pct_change"))
    expected = bars.select("instrument_id", "trade_date")
    missing = bars.filter(pl.col("trade_date") != day)
    completed = provider.attach_etf_non_trading_valuations(expected, missing)
    mark = completed.filter(pl.col("trade_date") == day).row(0, named=True)
    declaration = next(s for s in snapshots if s.dataset_id == "etf_reference")
    assert mark["valuation_source_snapshot_id"] == declaration.snapshot_id
    expected_mark = {
        "valuation_date": date(2014, 10, 13),
        "volume": 0.0,
        "amount": 0.0,
        "close": 10.0,
        "pre_close": 10.0,
        "pct_change": None,
        "is_valuation_only": True,
        "is_suspended": False,
    }
    assert {column: mark[column] for column in expected_mark} == expected_mark
    assert (
        mark["source_snapshot_id"] == missing.row(0, named=True)["source_snapshot_id"]
    )
    assert provider.get_bars(
        BarQuery(instruments=("510300.SH",), start="2014-10-13", end="2014-10-17")
    ).equals(bars.drop("pct_change"))

    with pytest.raises(AppBuilderError, match="contradicts ETF non-trading evidence"):
        provider.attach_etf_non_trading_valuations(expected, bars)
    no_past = missing.filter(pl.col("trade_date") > day)
    with pytest.raises(AppBuilderError, match="unverified ETF non-trading valuation"):
        provider.attach_etf_non_trading_valuations(expected, no_past)
    first_session = expected.filter(pl.col("trade_date") >= day)
    provider.require_quote_coverage(
        first_session, no_past, execution_start=(day + timedelta(days=1)).isoformat()
    )
    with pytest.raises(AppBuilderError, match="contradicts ETF non-trading evidence"):
        provider.require_quote_coverage(
            first_session, bars, execution_start=(day + timedelta(days=1)).isoformat()
        )
    provider._frames["fund_adj"] = factors.with_columns(
        pl.when(pl.col("trade_date") == day)
        .then(2.0)
        .otherwise(pl.col("adj_factor"))
        .alias("adj_factor")
    )
    with pytest.raises(AppBuilderError, match="unverified ETF non-trading valuation"):
        provider.attach_etf_non_trading_valuations(expected, missing)
    for late_day in (day, day - timedelta(days=1)):
        provider._frames["fund_adj"] = factors.with_columns(
            pl.when(pl.col("trade_date") == late_day)
            .then(day + timedelta(days=1))
            .otherwise(pl.col("knowledge_date"))
            .alias("knowledge_date")
        )
        with pytest.raises(
            AppBuilderError, match="unverified ETF non-trading valuation"
        ):
            provider.attach_etf_non_trading_valuations(expected, missing)
    provider._frames["fund_adj"] = factors

    provider.share_conversions = (
        ShareConversion(
            instrument_id=_IID,
            effective_date=day,
            ratio=2.0,
            announcement_date=day - timedelta(days=2),
            source_snapshot_id="settlement-notice",
            source_ticker="510300.SH",
            rounding_note="integer split",
        ),
    )
    with pytest.raises(AppBuilderError, match="corporate action inside ETF valuation"):
        provider.verify_etf_valuation_actions(completed)
    provider.share_conversions = ()

    former = provider.freeze_etf_reference()
    halt = former.with_columns(
        pl.lit("trading_restriction").alias("field"),
        pl.lit("full_session_suspension").alias("value"),
        pl.lit("text").alias("unit"),
    )
    provider._etf_reference = pl.concat([former, halt])
    suspended = provider.attach_etf_non_trading_valuations(expected, missing)
    assert suspended.filter(pl.col("trade_date") == day)["is_suspended"].item()
    provider.require_quote_coverage(
        expected, suspended, execution_start=day.isoformat()
    )
    provider._etf_reference = pl.concat(
        [
            former,
            halt.with_columns(pl.lit("full_session_share_conversion").alias("value")),
        ]
    )
    with pytest.raises(AppBuilderError, match="verified share conversion"):
        provider.attach_etf_non_trading_valuations(expected, missing)
    provider._etf_reference = former
    provider.roster[0]["list_date"] = "2012-05-29"
    assert provider.attach_etf_non_trading_valuations(expected, missing).equals(missing)


def test_quote_without_a_native_factor_is_isolated_only_before_the_window():
    """The warmup slice has no marks: an unfactored quote there is a gap, not a halt."""
    provider, _, _ = _provider(stock=True)
    days = [date(2014, 10, 13) + timedelta(days=i) for i in range(3)]
    provider.roster = [{"source_ticker": "000001.SZ", "instrument_id": int(_IID)}]
    query = BarQuery(instruments=("000001.SZ",), start="2014-10-13", end="2014-10-15")
    provider._frames["adj_factor"] = provider._frame_view("adj_factor").filter(
        pl.col("trade_date") != days[0]
    )
    halt_message = "missing or invalid frozen execution adjustment factors"
    # A reader that does not isolate gaps keeps failing closed.
    with pytest.raises(AppBuilderError, match=halt_message):
        provider.get_bars(query)
    provider.isolate_active_gaps = True
    # Inside the window the quote is not the warmup slice's to drop.
    provider.execution_required_from = "2014-10-13"
    with pytest.raises(AppBuilderError, match=halt_message):
        provider.get_bars(query)
    provider.execution_required_from = "2014-10-14"
    assert provider.get_bars(query)["trade_date"].to_list() == days[1:]
    gaps = provider.execution_gaps()
    assert gaps is not None
    assert gaps.select("trade_date", "execution_gap").rows() == [
        (days[0], "missing_quote_factor")
    ]
    # The published frame keeps no quote a non-isolating reader would halt on.
    frozen = provider._frame_view("stock_daily").collect()["trade_date"].to_list()
    assert days[0] not in frozen
    assert days[1] in frozen
    quarantined = provider._frame_view("quarantined_quotes").collect()
    assert quarantined.select("trade_date", "execution_gap").rows() == [
        (days[0], "missing_quote_factor")
    ]


def test_preparation_key_changes_when_the_second_issuer_document_becomes_visible():
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = ()
    reader.completed_ids.return_value = frozenset()
    received = datetime.fromisoformat("2026-11-18T17:16:02.766913+00:00")

    def recipe(at, ticker, iid):
        provider = FrozenHistoryProvider(reader, frozen_at=at)
        provider.roster = [{"source_ticker": ticker, "instrument_id": iid}]
        return provider.pin_preparation_sources("fixed inputs", MagicMock(), None)

    before = received - timedelta(microseconds=1)
    assert recipe(before, "300362.SZ", 1005888) != recipe(
        received, "300362.SZ", 1005888
    )
    assert recipe(received, "300362.SZ", 1005888) == recipe(
        received + timedelta(days=1), "300362.SZ", 1005888
    )
    assert recipe(before, "000001.SZ", 1000001) == recipe(
        received, "000001.SZ", 1000001
    )


def test_nonholder_original_is_scoped_to_receipt_and_security():
    from ditto_data.services.cash_dividends import reviewed_nonholder_distributions

    rule = next(
        r for r in reviewed_nonholder_distributions() if r.source_ticker == "000982.SZ"
    )
    terms = rule.nonholder_distribution
    assert terms is not None
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = ()
    reader.completed_ids.return_value = frozenset()

    def receipt(at, ticker, iid, configured=()):
        provider = FrozenHistoryProvider(
            reader, frozen_at=at, dividend_amount_rulings=configured
        )
        provider.roster = [{"source_ticker": ticker, "instrument_id": iid}]
        key = provider.pin_preparation_sources("same source", MagicMock(), None)
        provider._record_reference_notices(
            {ticker: InstrumentId(iid)}, terms.record_date
        )
        return key, provider.sources

    before = terms.observed_at - timedelta(microseconds=1)
    old, absent = receipt(before, "000982.SZ", 1005684)
    new, sources = receipt(terms.observed_at, "000982.SZ", 1005684)
    assert receipt(terms.observed_at, "000982.SZ", 1005684, (rule,)) == (new, sources)
    assert old != new
    assert not absent
    assert [
        (s["snapshot_id"], s["source_ticker"], s["ordinary_holder_share_ratio"])
        for s in sources
    ] == [(terms.source_snapshot_id, "000982.SZ", 0.0)]
    assert receipt(before, "000001.SZ", 1000001) == receipt(
        terms.observed_at, "000001.SZ", 1000001
    )


def test_unverified_dividend_is_visible_on_affected_sessions_only():
    provider = FrozenHistoryProvider(
        MagicMock(spec=SnapshotReadService), frozen_at=_RECEIPT
    )
    days = [date(2019, 12, day) for day in (23, 24, 25, 30)]
    provider._frames["calendar"] = pl.DataFrame(
        {"trade_date": days, "is_open": [True] * 4}
    )
    provider.sources.extend(
        {"snapshot_id": sid, "verified": True} for sid in ("cash:A", "cash:B")
    )
    rows = pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "source_ticker": ["A", "B"],
            "source_snapshot_id": ["cash:A", "cash:B"],
            "knowledge_date": [days[0], date(2019, 12, 28)],
            "record_date": [days[1]] * 2,
            "ex_dividend_date": [days[2]] * 2,
        }
    )
    provider._record_dividend_conflict(rows, end=days[-1])
    gaps = provider.execution_gaps()
    assert gaps is not None
    assert gaps.select("instrument_id", "trade_date", "source_snapshot_id").rows() == [
        (1, days[1], "cash:A"),
        (1, days[2], "cash:A"),
    ]
    market = pl.DataFrame(
        {"instrument_id": [1, 2, 2], "trade_date": [days[2], days[2], days[3]]}
    )
    assert provider.isolate_execution_conflicts(market, MagicMock()).rows() == [
        (2, days[2]),
        (2, days[3]),
    ]
    assert [
        (c.instrument_id, c.record_date, c.visible_on, c.source_snapshot_id)
        for c in provider.late_cash_claims
    ] == [
        (2, days[1], days[3], "cash:B"),
    ]


def _precision_evidence_provider(
    monkeypatch, days: list[date]
) -> FrozenHistoryProvider:
    """A provider whose only disputed executions are the ones a test hands over."""
    provider = FrozenHistoryProvider(
        MagicMock(spec=SnapshotReadService), frozen_at=_RECEIPT
    )
    provider._announced_ex_dates = pl.DataFrame(
        schema={"instrument_id": pl.Int64, "trade_date": pl.Date}
    )
    provider._frames["calendar"] = pl.DataFrame(
        {"trade_date": days, "is_open": [True] * len(days)}
    )
    provider._frames["adj_factor"] = pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "trade_date": [days[0], days[2]],
            "adj_factor": [1.0, 1.0],
            "source_snapshot_id": ["adj:A", "adj:C"],
        }
    )
    provider._frames["stock_daily"] = pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "trade_date": [days[0], days[2]],
            "volume": [100.0, 100.0],
            "amount": [1000.0, 2000.0],
            "close": [10.0, 20.0],
            "source_snapshot_id": ["quote:A", "quote:C"],
        }
    )
    provider.sources.extend(
        {"snapshot_id": sid, "verified": True, "dataset": dataset}
        for sid, dataset in (
            *((f"quote:{tag}", "stock_daily") for tag in "ABCD"),
            *((f"adj:{tag}", "adj_factor") for tag in "ABCD"),
            ("div:A", "dividend"),
            ("status:A", "stock_status"),
            ("limit:A", "stock_limit"),
        )
    )
    monkeypatch.setattr(provider, "_dataset_candidates", MagicMock(return_value=()))
    monkeypatch.setattr(
        frozen_history_module,
        "resolve_frozen_snapshot_rows",
        lambda frame, coverage: frame.with_columns(
            pl.lit("div:A").alias("source_snapshot_id")
        ),
    )
    monkeypatch.setattr(
        frozen_history_module,
        "historical_precision_bounds",
        lambda frame, rules: frame,
    )
    return provider


def _disputed_execution(instrument: int, day: date, prior_close: float) -> pl.DataFrame:
    """One disputed execution with every column the evidence takes from its batch."""
    tag = "BD"[instrument - 1]
    row: dict[str, object] = {
        "instrument_id": instrument,
        "source_ticker": f"{instrument:06d}.SZ",
        "trade_date": day,
        "knowledge_date": day,
        "open": prior_close,
        "high": prior_close,
        "low": prior_close,
        "close": prior_close,
        "pre_close": prior_close,
        "volume": 100.0,
        "amount": 1000.0,
        "pct_change": 0.0,
        "source_snapshot_id": f"quote:{tag}",
        "source": "tushare",
        "adj_factor": 1.0005,
        "adjustment_source_snapshot_id": f"adj:{tag}",
        "valuation_date": None,
        "is_valuation_only": False,
        "is_suspended": False,
        "is_st": False,
        "list_status": "L",
        "status_source_snapshot_id": "status:A",
        "vendor_status_snapshot_id": "status:A",
        "suspension_alias_ticker": None,
        "risk_warning_alias_ticker": None,
        "suspend_timing": None,
        "limit_up": prior_close * 1.1,
        "limit_down": prior_close * 0.9,
        "limit_source_snapshot_id": "limit:A",
        "issuer_reference_source_snapshot_id": None,
        "reference_prior_factor_source_snapshot_id": None,
        "reference_ex_factor_source_snapshot_id": None,
        "execution_gap": "unverified_corporate_action",
    }
    return pl.DataFrame(row)


# Columns the suspension helpers add to the ticker batch that holds their mark.
_BATCH_ONLY_COLUMNS = {
    "reviewed_marks": (
        "valuation_factor_source_snapshot_id",
        "valuation_factor_carried",
        "valuation_prior_factor_for_revision",
    ),
    "huangtai": ("valuation_prior_native_factor",),
    "research": (
        "prior_factor_source",
        "valuation_prior_native_factor",
        "valuation_trade_factor_source",
        "valuation_notice_sha256",
    ),
}
# Columns a whole scope may lack: no issuer halt rulings, no reviewed suspension
# reference, a quote frame without pct_change.
_SCOPE_OPTIONAL_COLUMNS = (
    "pct_change",
    "vendor_status_snapshot_id",
    "suspension_alias_ticker",
    "risk_warning_alias_ticker",
    "suspend_timing",
    "issuer_reference_source_snapshot_id",
    "reference_prior_factor_source_snapshot_id",
    "reference_ex_factor_source_snapshot_id",
)
# Columns the recorder derives from the calendar, factors, quotes and dividends.
_DERIVED_EVIDENCE_COLUMNS = frozenset(_PRECISION_EVIDENCE_COLUMNS) - set(
    _disputed_execution(1, date(2026, 12, 7), 10.0).columns
)


@pytest.mark.parametrize(
    "carried", list(_BATCH_ONLY_COLUMNS.values()), ids=list(_BATCH_ONLY_COLUMNS)
)
def test_precision_evidence_keeps_the_published_columns_whatever_the_batch_carries(
    monkeypatch, carried
):
    """Suspension helpers annotate only their own ticker batch (local-157)."""
    days = [date(2026, 11, 16) + timedelta(days=offset) for offset in range(4)]
    schemas = []
    for annotated_first in (False, True):
        provider = _precision_evidence_provider(monkeypatch, days)
        plain = _disputed_execution(1, days[1], 10.0)
        annotated = _disputed_execution(2, days[3], 20.0).with_columns(
            pl.lit(None, dtype=pl.String).alias(name) for name in carried
        )
        batches = (annotated, plain) if annotated_first else (plain, annotated)
        for batch in batches:
            provider.isolate_execution_conflicts(batch, MagicMock())

        evidence = _eager(provider._frames["factor_precision_differences"])
        order = [2, 1] if annotated_first else [1, 2]
        assert evidence["instrument_id"].to_list() == order
        schemas.append(evidence.collect_schema())
    # One schema whichever batch came first, and only the published columns in it.
    assert schemas[0] == schemas[1]
    assert schemas[0].names() == list(_PRECISION_EVIDENCE_COLUMNS)
    assert not set(carried) & set(schemas[0].names())
    assert len(_DERIVED_EVIDENCE_COLUMNS) == 8


def test_precision_evidence_keeps_the_published_columns_a_scope_carries(monkeypatch):
    """A scope without issuer halts or reviewed references carries fewer columns."""
    days = [date(2026, 11, 16) + timedelta(days=offset) for offset in range(4)]
    provider = _precision_evidence_provider(monkeypatch, days)
    batch = _disputed_execution(1, days[1], 10.0).drop(_SCOPE_OPTIONAL_COLUMNS)
    provider.isolate_execution_conflicts(
        batch.with_columns(pl.lit("x").alias("batch_only")), MagicMock()
    )
    evidence = _eager(provider._frames["factor_precision_differences"])
    assert evidence.columns == [
        name
        for name in _PRECISION_EVIDENCE_COLUMNS
        if name not in _SCOPE_OPTIONAL_COLUMNS
    ]
    assert len(evidence.columns) == 33


@pytest.mark.parametrize(
    "ref", DIFFERENTIAL_DISTRIBUTION_REFERENCES, ids=lambda ref: ref.source_ticker
)
def test_differential_reference_requires_an_exact_event_and_visible_receipt(ref):
    from ditto_portfolio.accounting.dividends import Distribution

    iid = InstrumentId(1000954)
    scope = {ref.source_ticker: iid}
    event = Distribution(
        instrument_id=iid,
        record_date=ref.record_date,
        ex_date=ref.ex_date,
        pay_date=ref.pay_date,
        gross_per_share=ref.cash_per_share,
        announcement_date=ref.notice_date,
        source_snapshot_id="provider:dividend",
        source_ticker=ref.source_ticker,
        share_ratio=ref.share_ratio,
        listing_date=ref.listing_date,
    )
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = ()
    reader.completed_ids.return_value = frozenset()

    def prepare(cutoff, *events):
        provider = FrozenHistoryProvider(reader, frozen_at=cutoff)
        provider.roster = [{"source_ticker": ref.source_ticker, "instrument_id": iid}]
        key = provider.pin_preparation_sources("same identity", MagicMock(), None)
        provider.cash_dividends = events
        result = provider.stock_distribution_references(
            scope, start=str(ref.record_date), end=str(ref.ex_date)
        )
        assert provider.cash_dividends == events
        return key, result, provider.sources

    before = ref.observed_at - timedelta(microseconds=1)
    old, absent, old_sources = prepare(before, event)
    new, reference, sources = prepare(ref.observed_at, event)
    assert old != new
    assert not absent
    assert not old_sources
    assert reference == {
        (iid, str(ref.ex_date)): (ref.reference_cash, ref.reference_share_ratio)
    }
    assert [item["snapshot_id"] for item in sources] == [ref.source_snapshot_id]
    _, conflict, conflict_sources = prepare(
        ref.observed_at, replace(event, gross_per_share=event.gross_per_share + 0.01)
    )
    assert not conflict
    assert not conflict_sources
    _, conflict, conflict_sources = prepare(
        ref.observed_at,
        event,
        replace(
            event,
            record_date=ref.record_date - timedelta(days=1),
            gross_per_share=0.3,
            share_ratio=0,
            listing_date=None,
        ),
    )
    assert not conflict
    assert not conflict_sources


def test_issuer_cash_dividend_is_frozen_from_verified_notice_and_never_counted_twice():
    ref = next(r for r in ISSUER_CASH_DIVIDENDS if r.source_ticker == "000333.SZ")
    scope = {ref.source_ticker: InstrumentId(1_002_380)}
    empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "report_date": pl.Date,
            "div_proc": pl.String,
            "record_date": pl.Date,
            "ex_dividend_date": pl.Date,
            "pay_date": pl.Date,
            "gross_dividend_per_share": pl.Float64,
            "stock_dividend_ratio": pl.Float64,
        }
    )
    early = FrozenHistoryProvider(
        None, frozen_at=ref.observed_at - timedelta(seconds=1)
    )
    assert early._append_issuer_cash_dividends(empty, scope, ref.ex_date).is_empty()
    provider = FrozenHistoryProvider(None, frozen_at=ref.observed_at)
    supplemented = provider._append_issuer_cash_dividends(empty, scope, ref.ex_date)
    frozen = implemented_cash_dividends(
        supplemented, start=ref.ex_date.isoformat(), end=ref.ex_date.isoformat()
    )
    assert frozen.select("gross_dividend_per_share", "source_snapshot_id").rows() == [
        (0.5, ref.source_snapshot_id)
    ]
    assert provider._append_issuer_cash_dividends(frozen, scope, ref.ex_date).equals(
        frozen
    )
    contradictory = frozen.with_columns(pl.lit(0.7).alias("gross_dividend_per_share"))
    with pytest.raises(
        AppBuilderError, match="issuer and provider cash terms conflict"
    ):
        provider._append_issuer_cash_dividends(contradictory, scope, ref.ex_date)


@pytest.mark.parametrize("ticker", ["300159.SZ", "300209.SZ"])
def test_restructuring_opening_reference_requires_received_notice_and_native_anchor(
    ticker,
):
    from ditto_data.services.cash_dividends import reviewed_nonholder_distributions

    ruling = next(
        r for r in reviewed_nonholder_distributions() if r.source_ticker == ticker
    )
    terms = ruling.nonholder_distribution
    assert terms is not None
    proof = terms.opening_reference
    assert proof is not None
    iid = InstrumentId(1001906)
    scope = {ruling.source_ticker: iid}
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = ()
    reader.completed_ids.return_value = frozenset()
    bars = pl.DataFrame(
        {
            "instrument_id": [iid, iid],
            "trade_date": [terms.record_date, ruling.ex_date],
            "valuation_date": [proof.anchor_date, ruling.ex_date],
            "close": [proof.anchor_close, 3.38],
            "pre_close": [proof.anchor_close, proof.reference_close],
            "adj_factor": [18.378, 21.6324],
            "source_snapshot_id": ["snapshot:tushare:stock_daily:sha256:quote"] * 2,
            "adjustment_source_snapshot_id": ["snapshot:tushare:adj_factor:sha256:adj"]
            * 2,
        }
    )

    def prepare(cutoff, rows, *, anchor_amount=4.0, reference=None, anchor_known=None):
        provider = FrozenHistoryProvider(reader, frozen_at=cutoff, source="tushare")
        changed = terms.model_copy(
            update={
                "opening_reference": proof.model_copy(
                    update={"reference_close": reference or proof.reference_close}
                )
            }
        )
        provider._dividend_amount_rulings = (
            ruling.model_copy(update={"nonholder_distribution": changed}),
        )
        provider._frames["stock_daily"] = bars.head(1).with_columns(
            pl.lit(proof.anchor_date).alias("trade_date"),
            pl.lit(anchor_known or terms.record_date).alias("knowledge_date"),
            pl.lit(10.0).alias("volume"),
            pl.lit(anchor_amount).alias("amount"),
        )
        provider._frames["adj_factor"] = bars.select(
            "instrument_id",
            "trade_date",
            pl.col("trade_date").alias("knowledge_date"),
            "adj_factor",
            pl.col("adjustment_source_snapshot_id").alias("source_snapshot_id"),
        )
        provider.roster = [
            {"source_ticker": ruling.source_ticker, "instrument_id": iid}
        ]
        key = provider.pin_preparation_sources("same identity", MagicMock(), None)
        references = provider.restructuring_opening_references(
            scope, rows, [str(terms.record_date), str(ruling.ex_date)]
        )
        return key, references, provider.sources

    before = proof.observed_at - timedelta(microseconds=1)
    old, unseen, old_sources = prepare(before, bars)
    new, verified, new_sources = prepare(proof.observed_at, bars)
    assert old != new
    assert prepare(before, bars, reference=2.87) == (old, unseen, old_sources)
    changed, _, _ = prepare(proof.observed_at, bars, reference=2.87)
    assert changed != new
    assert unseen == {}
    assert old_sources == []
    assert verified == {(iid, str(ruling.ex_date)): proof.reference_close}
    assert [source["snapshot_id"] for source in new_sources] == [
        proof.source_snapshot_id
    ]
    wrong_anchor = bars.with_columns(pl.col("trade_date").alias("valuation_date"))
    _, inaccessible, sources = prepare(proof.observed_at, wrong_anchor)
    assert inaccessible == {}
    assert sources == []

    _, missing_prior, _ = prepare(proof.observed_at, bars.tail(1))
    assert missing_prior == {}
    _, untraded_anchor, _ = prepare(proof.observed_at, bars, anchor_amount=0)
    assert untraded_anchor == {}
    _, late_anchor, _ = prepare(
        proof.observed_at, bars, anchor_known=ruling.ex_date + timedelta(days=1)
    )
    assert late_anchor == {}
    if proof.notice_date == ruling.ex_date:
        wrong_reference = bars.with_columns(
            (pl.col("pre_close") + 0.01).alias("pre_close")
        )
        _, disputed, disputed_sources = prepare(proof.observed_at, wrong_reference)
        assert disputed == {}
        assert disputed_sources == []


def test_financial_snapshot_bounds_eps_basis_only_after_an_observed_share_event():
    from ditto_portfolio.accounting.dividends import Distribution

    provider, _, _ = _provider(stock=True)
    ex_date = date(2014, 10, 16)
    provider.cash_dividends = (
        Distribution(
            instrument_id=_IID,
            record_date=date(2014, 10, 15),
            ex_date=ex_date,
            pay_date=None,
            gross_per_share=0.0,
            announcement_date=date(2014, 10, 14),
            source_snapshot_id="stock-distribution",
            listing_date=ex_date,
            share_ratio=1.0,
        ),
    )
    assert (
        "eps_basis_until"
        not in provider.financial_snapshot([_IID], date(2014, 10, 13)).columns
    )
    visible = provider.financial_snapshot([_IID], date(2014, 10, 14))
    assert visible["eps"].item() == 1.0
    assert visible["eps_basis_from"].item() is None
    assert visible["eps_basis_until"].item() == ex_date
