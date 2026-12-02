"""Production ETF/Paper app over isolated, admitted recorded evidence."""

from __future__ import annotations

import importlib
import os
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl
from ditto_application.commands.paper_account import (
    CreatePaperAccountCommand,
    CreatePaperAccountHandler,
)
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotDraft
from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleStatus,
)
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_data.models.metadata import InstrumentRegistration
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.market_status import attach_native_price_limits
from ditto_data.storage.metadata.instrument.instrument_writer import InstrumentWriter
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_platform.foundation import SQLiteClient, SQLitePool

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("ETF Paper fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("ETF Paper fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "SQLITE_PATH": str(_state / "metadata/metadata.sqlite"),
        "DITTO_TRADING_SQLITE_PATH": str(_state / "trading/trading.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

SIGNAL = date(2026, 9, 1)
TRADE = date(2026, 9, 2)
SIGNAL_VISIBLE = datetime(2026, 9, 1, 8, tzinfo=UTC)
EXECUTION_VISIBLE = datetime(2026, 9, 3, 7, tzinfo=UTC)
ETF_ID = 2_000_101
BLOCKED_ID = 2_000_102
ACCOUNT_ID = "etf-paper-browser"
_SOURCE = "recorded"
_RULES = {
    "asset_class": "etf",
    "trading_currency": "CNY",
    "lot_size": "100",
    "tick_size": "0.001",
    "settlement_cycle": "1",
    "price_limit_pct": "0.1",
    "commission_rate": "0.0003",
    "min_commission": "5",
    "stamp_duty_rate": "0",
    "transfer_fee_rate": "0",
}
_BAR_FIELDS = ("open", "high", "low", "close", "pre_close", "volume", "amount")


def _snapshot(
    client: SQLiteClient,
    payloads: FilesystemProviderPayloadStore,
    *,
    dataset: str,
    day: date,
    visible: datetime,
    frame: pl.DataFrame,
    request_end: date | None = None,
    complete: bool = True,
) -> ProviderSnapshot:
    artifact = payloads.retain_payload(
        dataset_id=dataset, source=_SOURCE, payload=frame
    )
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id=dataset,
            source=_SOURCE,
            request_start=day.isoformat(),
            request_end=(request_end or day).isoformat(),
            schema_version=f"fixture.{dataset}.v1",
            checksum=artifact.checksum,
            canonical_asset=DataAssetRef(dataset_id=dataset, namespace="market"),
            request_parameters_hash=f"fixture:{dataset}:{day}",
            response_metadata=(("fixture", "etf-paper-browser"),),
            row_count=artifact.row_count,
            payload_uri=artifact.uri,
            payload_retained=True,
            created_at=visible,
        )
    )
    SQLiteProviderSnapshotStore(client).append_snapshot(snapshot)
    lifecycle = SQLitePartitionLifecycleStore(client)
    chunk = f"etf-paper-{snapshot.snapshot_id}"
    lifecycle.plan_partition(
        PartitionCheckpoint(
            chunk_id=chunk,
            dataset_id=dataset,
            source=_SOURCE,
            request_start=snapshot.request_start,
            request_end=snapshot.request_end,
            status=PartitionLifecycleStatus.PLANNED,
            payload_id=None,
            complete_evidence_id=None,
            error_code=None,
            updated_at=visible,
        )
    )
    for stage in (
        PartitionLifecycleStatus.PAYLOAD_COMMITTED,
        PartitionLifecycleStatus.COMPLETE,
    ):
        if stage is PartitionLifecycleStatus.COMPLETE and not complete:
            break
        lifecycle.advance_partition(
            chunk,
            stage,
            occurred_at=visible,
            evidence_id=(
                f"payload:{snapshot.checksum}:{chunk}:{snapshot.snapshot_id}"
                if stage is PartitionLifecycleStatus.PAYLOAD_COMMITTED
                else snapshot.snapshot_id
            ),
        )
    return snapshot


def _reference_rows(
    snapshot: ProviderSnapshot, day: date
) -> list[list[Any] | tuple[Any, ...]]:
    """SQL 参数行（异构元素，与 executemany 的参数类型精确对齐）."""
    rows: list[list[Any] | tuple[Any, ...]] = []
    for instrument, restriction, tracking in (
        (ETF_ID, "none", "000300.SH"),
        (BLOCKED_ID, "suspended", "000300.SH"),
    ):
        values = {
            "tracking_index": tracking,
            "trading_restriction": restriction,
            "price_close": "10" if day == SIGNAL else "10.1",
            **_RULES,
        }
        for field, value in values.items():
            rows.append(
                [
                    instrument,
                    field,
                    value,
                    "text",
                    day.isoformat(),
                    snapshot.created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    day.isoformat(),
                    _SOURCE,
                    snapshot.snapshot_id,
                ]
            )
    return rows


def _paper_version(
    reader: SnapshotReadService,
    reference: ProviderSnapshot,
    market: ProviderSnapshot,
    calendar: ProviderSnapshot,
    limits: ProviderSnapshot,
    day: date,
    cutoff: datetime,
) -> str:
    """Publish a recorded, dated quote and its rules into the actual test catalog."""
    ids = [ETF_ID, BLOCKED_ID]
    tickers = ["510300", "510301"]
    units = {
        "lot_size": "count",
        "tick_size": "price",
        "settlement_cycle": "days",
        "commission_rate": "ratio",
        "min_commission": "currency",
        "stamp_duty_rate": "ratio",
        "transfer_fee_rate": "ratio",
        "price_limit_pct": "ratio",
    }
    rules = pl.DataFrame(
        [
            {
                "instrument_id": row[0],
                "field": row[1],
                "value": row[2],
                "unit": units.get(str(row[1]), "text"),
                "basis": reference.snapshot_id,
                "effective_from": day,
                "effective_to": None,
                "source_snapshot_id": reference.snapshot_id,
            }
            for row in _reference_rows(reference, day)
        ]
        + [
            {
                "instrument_id": iid,
                "field": "trading_category",
                "value": "equity",
                "unit": "text",
                "basis": reference.snapshot_id,
                "effective_from": day,
                "effective_to": None,
                "source_snapshot_id": reference.snapshot_id,
            }
            for iid in ids
        ]
    )
    rows = reader.read(market.snapshot_id, completed_before=cutoff).frame
    bars = rows.with_columns(
        pl.col("source_ticker")
        .replace_strict(dict(zip(["510300.SH", "510301.SH"], ids, strict=True)))
        .alias("instrument_id"),
        pl.col("trade_date").cast(pl.Date),
        pl.lit(day).alias("knowledge_date"),
        pl.lit(market.snapshot_id).alias("source_snapshot_id"),
        pl.lit(False).alias("is_suspended"),
    )
    limit_rows = reader.read(
        limits.snapshot_id, completed_before=cutoff
    ).frame.with_columns(
        pl.lit(limits.snapshot_id).alias("source_snapshot_id"),
    )
    bars = attach_native_price_limits(bars, limit_rows).with_columns(
        pl.lit("native").alias("price_limit_source")
    )
    sessions = reader.read(
        calendar.snapshot_id, completed_before=cutoff
    ).frame.with_columns(
        pl.col("trade_date").cast(pl.Date),
        pl.lit(calendar.snapshot_id).alias("source_snapshot_id"),
    )
    return CanonicalDataService(_state / "canonical").publish(
        {
            "etf_execution": CanonicalDataset(
                bars, "trade_date", ("instrument_id", "trade_date"), "execution"
            ),
            "etf_limit": CanonicalDataset(
                limit_rows, "trade_date", ("instrument_id", "trade_date"), "execution"
            ),
            "etf_reference": CanonicalDataset(
                rules,
                "effective_from",
                ("instrument_id", "field", "effective_from"),
                "execution",
            ),
            "calendar": CanonicalDataset(
                sessions, "trade_date", ("trade_date",), "calendar"
            ),
        },
        PublicationInputs(
            source_observations=tuple(
                sorted(
                    {
                        reference.snapshot_id,
                        market.snapshot_id,
                        calendar.snapshot_id,
                        limits.snapshot_id,
                    }
                )
            ),
            source_cutoff=cutoff,
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=("isolated system fixture",),
            scope_key="browser_etf",
            context={
                "asset_class": "etf",
                "sources": [
                    {"dataset": item.dataset_id, "snapshot_id": item.snapshot_id}
                    for item in (reference, market, calendar, limits)
                ],
                "source": _SOURCE,
                "execution_start": day.isoformat(),
                "end": day.isoformat(),
                "roster": [
                    {
                        "instrument_id": iid,
                        "ticker": ticker,
                        "exchange": "SSE",
                        "list_date": "2010-01-01",
                    }
                    for iid, ticker in zip(ids, tickers, strict=True)
                ],
            },
        ),
    )


def _seed() -> dict[str, str]:
    create_fresh_runtime(_state)
    pool = SQLitePool(str(_state / "metadata/metadata.sqlite"))
    client = SQLiteClient(pool)
    payloads = FilesystemProviderPayloadStore(_state)
    try:
        writer = InstrumentWriter(client=client, cache=None)
        for instrument, ticker, name in (
            (ETF_ID, "510300", "沪深300ETF-Paper验收"),
            (BLOCKED_ID, "510301", "受限ETF-Paper验收"),
        ):
            writer.register(
                instrument,
                InstrumentRegistration(
                    source_ticker=f"{ticker}.SH",
                    ticker=ticker,
                    name=name,
                    exchange="SSE",
                    asset_class="etf",
                    list_date="2020-01-01",
                    source=_SOURCE,
                ),
            )
        for day, previous, following in (
            ("2026-09-01", None, "2026-09-02"),
            ("2026-09-02", "2026-09-01", "2026-09-03"),
            ("2026-09-03", "2026-09-02", None),
        ):
            client.execute(
                """INSERT INTO trading_calendar
                   (trade_date, is_open, exchange, prev_trade_date, next_trade_date)
                   VALUES (?, 1, 'SSE', ?, ?)""",
                [day, previous, following],
            )
        client.commit()
        signal = _snapshot(
            client,
            payloads,
            dataset="etf_reference",
            day=SIGNAL,
            visible=SIGNAL_VISIBLE,
            frame=pl.DataFrame(
                {
                    "instrument_id": [ETF_ID, BLOCKED_ID],
                    "trade_date": [SIGNAL.isoformat()] * 2,
                }
            ),
        )
        execution = _snapshot(
            client,
            payloads,
            dataset="etf_reference",
            day=TRADE,
            visible=EXECUTION_VISIBLE,
            frame=pl.DataFrame(
                {
                    "instrument_id": [ETF_ID, BLOCKED_ID],
                    "trade_date": [TRADE.isoformat()] * 2,
                }
            ),
        )
        client.executemany(
            """INSERT INTO etf_reference_observation
               (instrument_id, field, value, unit, observed_on, published_at,
                effective_from, source, source_snapshot_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            _reference_rows(signal, SIGNAL) + _reference_rows(execution, TRADE),
        )
        client.commit()
        bar = _snapshot(
            client,
            payloads,
            dataset="etf_daily",
            day=TRADE,
            visible=EXECUTION_VISIBLE,
            frame=pl.DataFrame(
                {
                    "source_ticker": ["510300.SH"],
                    "trade_date": [TRADE.isoformat()],
                    "event_time": [datetime(2026, 9, 2, 7, tzinfo=UTC)],
                    "published_at": [EXECUTION_VISIBLE],
                    "available_at": [EXECUTION_VISIBLE],
                    "open": [10.0],
                    "high": [10.2],
                    "low": [9.9],
                    "close": [10.1],
                    "pre_close": [10.0],
                    "volume": [1_000_000.0],
                    "amount": [10_000_000.0],
                }
            ),
        )
        calendar = _snapshot(
            client,
            payloads,
            dataset="calendar",
            day=SIGNAL,
            visible=SIGNAL_VISIBLE,
            frame=pl.DataFrame(
                {
                    "trade_date": ["2026-09-01", "2026-09-02", "2026-09-03"],
                    "is_open": [True, True, True],
                }
            ),
            # Calendar payloads never carry rows outside their declared
            # request window; the three-session span is requested as such.
            request_end=date(2026, 9, 3),
        )
        signal_bars = _snapshot(
            client,
            payloads,
            dataset="etf_daily",
            day=SIGNAL,
            visible=SIGNAL_VISIBLE,
            frame=pl.DataFrame(
                [
                    {
                        "source_ticker": ticker,
                        "trade_date": SIGNAL.isoformat(),
                        "open": 10.0,
                        "high": 10.2,
                        "low": 9.9,
                        "close": 10.0,
                        "pre_close": 10.0,
                        "volume": 1000000.0,
                        "amount": 10000000.0,
                    }
                    for ticker in ("510300.SH", "510301.SH")
                ]
            ),
        )
        reader = SnapshotReadService(
            SQLiteProviderSnapshotStore(client),
            payloads,
            SQLitePartitionLifecycleStore(client),
        )

        def native_limits(day: date, visible: datetime) -> ProviderSnapshot:
            return _snapshot(
                client,
                payloads,
                dataset="etf_limit",
                day=day,
                visible=visible,
                frame=pl.DataFrame(
                    {
                        "instrument_id": [ETF_ID, BLOCKED_ID],
                        "trade_date": [day] * 2,
                        "knowledge_date": [day] * 2,
                        "up_limit": [11.0] * 2,
                        "down_limit": [9.0] * 2,
                    }
                ),
            )

        signal_version = _paper_version(
            reader,
            signal,
            signal_bars,
            calendar,
            native_limits(SIGNAL, SIGNAL_VISIBLE),
            SIGNAL,
            SIGNAL_VISIBLE,
        )
        execution_version = _paper_version(
            reader,
            execution,
            bar,
            calendar,
            native_limits(TRADE, EXECUTION_VISIBLE),
            TRADE,
            EXECUTION_VISIBLE,
        )
        review_day = datetime.now(UTC).date() + timedelta(days=2)
        review_time = datetime.combine(review_day, time(8), tzinfo=UTC)
        review_calendar = _snapshot(
            client,
            payloads,
            dataset="calendar",
            day=review_day,
            visible=review_time,
            frame=pl.DataFrame({"trade_date": [review_day], "is_open": [True]}),
        )
        review_bars = _snapshot(
            client,
            payloads,
            dataset="etf_daily",
            day=review_day,
            visible=review_time,
            frame=pl.DataFrame(
                [
                    {
                        "source_ticker": "510300.SH",
                        "trade_date": review_day,
                        "close": 10.1,
                    }
                ]
            ),
        )
        review_version = _paper_version(
            reader,
            execution,
            review_bars,
            review_calendar,
            native_limits(review_day, review_time),
            review_day,
            review_time,
        )
    finally:
        pool.close_all()
    with SqliteAccountEventJournal(str(_state / "trading/trading.sqlite")) as journal:
        CreatePaperAccountHandler(journal=journal, clock=lambda: SIGNAL_VISIBLE).handle(
            CreatePaperAccountCommand(
                account_id=ACCOUNT_ID,
                name="ETF Paper 浏览器验收",
                opened_at=SIGNAL_VISIBLE,
                trade_date=SIGNAL.isoformat(),
                initial_cash=Decimal("100000"),
                idempotency_key="etf-browser-opening",
            )
        )
    with SqliteAccountEventJournal(str(_state / "trading/trading.sqlite")) as journal:
        CreatePaperAccountHandler(journal=journal, clock=lambda: SIGNAL_VISIBLE).handle(
            CreatePaperAccountCommand(
                account_id="etf-composed-inputs",
                name="composed recorded test",
                opened_at=SIGNAL_VISIBLE,
                trade_date=SIGNAL.isoformat(),
                initial_cash=Decimal("100000"),
                idempotency_key="composed-opening",
            )
        )
    return {
        "signal_version": signal_version,
        "execution_version": execution_version,
        "review_version": review_version,
        "review_date": review_day.isoformat(),
        "signal_reference": signal.snapshot_id,
        "execution_reference": execution.snapshot_id,
        "market": bar.snapshot_id,
        "account_id": ACCOUNT_ID,
    }


_identity = _seed()
app = importlib.import_module("ditto_apps.main").app


@app.get("/system-fixture/etf-paper")
async def fixture_identity() -> dict[str, str]:
    """Expose only fixed test identities; requests use production routes."""
    return _identity


@app.get("/system-fixture/etf-paper/composed-rule-identity")
async def composed_rule_identity() -> dict[str, str | None]:
    """Inspect the persisted execution identity in this isolated test only."""
    with SqlitePaperSessionStore(str(_state / "trading/trading.sqlite")) as sessions:
        (record,) = sessions.list_executions("composed-session")
        return {
            "rule_snapshot_id": record.rule_snapshot_id,
            "rule_cutoff": record.rule_cutoff,
        }
