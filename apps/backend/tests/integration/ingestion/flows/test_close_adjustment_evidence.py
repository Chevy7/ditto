"""Drive the actual close task, retained artifacts and readiness API projection."""

import multiprocessing
import os
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import orjson
import polars as pl
import pytest
import yaml
from dishka import make_async_container
from dishka.integrations.fastapi import setup_dishka
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.ingestion.advance_history import (
    CLOSE_ETF_HISTORY,
    PublishCloseHistory,
)
from ditto_application.processes.ingestion.eod_readiness import EodReadinessReport
from ditto_application.processes.ingestion.frozen_history import (
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.processes.quality.adjustment_reconciliation import (
    AdjustmentReconciler,
)
from ditto_application.published_history import PublishedHistoryScope
from ditto_apps.api.routes import ingestion as ingestion_routes
from ditto_apps.cli.commands import ops
from ditto_apps.cli.main import app as cli_app
from ditto_apps.jobs import close_session
from ditto_apps.jobs.close_session import CloseSessionEvidence
from ditto_apps.jobs.flows.history_publication import closed_a_share_history_flow
from ditto_apps.jobs.tasks import dq_reconcile
from ditto_apps.models.close_session import (
    ClosePublicationReceipt,
    CloseReadinessResponse,
)
from ditto_apps.registry.contexts import canonical_recovery, ingestion
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import (
    ProviderSnapshot,
    ProviderSnapshotDraft,
    request_parameters_hash,
)
from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleStatus,
)
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_data.models.ingestion import IngestionResult
from ditto_data.provider import BarQuery
from ditto_data.quality.engine import QualityEngine
from ditto_data.quality.spec import DatasetRules, DQSpec
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    CanonicalRead,
    PublicationInputs,
)
from ditto_data.sources.fuyao.client import date_to_ms
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import SQLiteClient, SQLitePool
from fastapi import FastAPI
from fastapi.testclient import TestClient
from time_machine import travel
from typer.testing import CliRunner

_DAY = date(2026, 11, 19)
_EARLIER = _DAY - timedelta(days=1)
_NOW = datetime(2026, 11, 19, 14, 10, tzinfo=UTC)
_CODES = [f"60000{i}.SH" for i in range(1, 7)]


class Sources:
    def __init__(self, root: Path, client: SQLiteClient) -> None:
        self.snapshots = SQLiteProviderSnapshotStore(client)
        self.lifecycle = SQLitePartitionLifecycleStore(client)
        self.payloads = FilesystemProviderPayloadStore(root)
        self.reader = SnapshotReadService(self.snapshots, self.payloads, self.lifecycle)

    def snapshot(
        self,
        dataset: str,
        field: str,
        rows: list[tuple[str, date, float]],
        at: datetime,
    ) -> str:
        frame = pl.DataFrame(
            rows,
            schema=[
                ("source_ticker", pl.String),
                ("trade_date", pl.Date),
                (field, pl.Float64),
            ],
            orient="row",
        )
        return self.retain(dataset, frame, at)

    def retain(
        self,
        dataset: str,
        frame: pl.DataFrame,
        at: datetime,
        *,
        day: date | None = None,
        completed_at: datetime | None = None,
    ) -> str:
        artifact = self.payloads.retain_payload(
            dataset_id=dataset, source="tushare", payload=frame
        )
        if day is None:
            start = min(frame["trade_date"]).isoformat()
            end = max(frame["trade_date"]).isoformat()
        else:
            start = end = day.isoformat()
        item = ProviderSnapshot.create(
            ProviderSnapshotDraft(
                dataset_id=dataset,
                source="tushare",
                request_start=start,
                request_end=end,
                schema_version="v1",
                checksum=artifact.checksum,
                canonical_asset=DataAssetRef(dataset, "market"),
                request_parameters_hash="fixture",
                response_metadata=(),
                row_count=len(frame),
                payload_uri=artifact.uri,
                payload_retained=True,
                created_at=at,
            )
        )
        return self.complete(item, at=completed_at)

    def observe_empty_calendar(self, day: date, at: datetime) -> str:
        date_key = day.isoformat()
        checksum = "empty:sha256:" + sha256(date_key.encode()).hexdigest()
        return self.complete(
            ProviderSnapshot.create(
                ProviderSnapshotDraft(
                    dataset_id="calendar",
                    source="tushare",
                    request_start=date_key,
                    request_end=date_key,
                    schema_version="v1",
                    checksum=checksum,
                    canonical_asset=DataAssetRef("calendar", "market"),
                    request_parameters_hash=request_parameters_hash(
                        "calendar", "tushare", date_key, date_key, None
                    ),
                    response_metadata=(
                        ("snapshot_layer", "verified_empty_provider_observation"),
                        ("canonical_checksum", checksum),
                        ("canonical_row_count", "0"),
                    ),
                    row_count=0,
                    payload_uri=None,
                    payload_retained=False,
                    created_at=at,
                )
            )
        )

    def complete(self, item: ProviderSnapshot, *, at: datetime | None = None) -> str:
        self.snapshots.append_snapshot(item)
        key = item.snapshot_id
        self.lifecycle.plan_partition(
            PartitionCheckpoint(
                key,
                item.dataset_id,
                "tushare",
                item.request_start,
                item.request_end,
                PartitionLifecycleStatus.PLANNED,
                None,
                None,
                None,
                item.created_at,
            )
        )
        self.lifecycle.advance_partition(
            key,
            PartitionLifecycleStatus.PAYLOAD_COMMITTED,
            occurred_at=item.created_at,
            evidence_id=f"payload:{item.checksum}:fixture:{key}",
        )
        self.lifecycle.advance_partition(
            key,
            PartitionLifecycleStatus.COMPLETE,
            occurred_at=at or item.created_at,
            evidence_id=key,
        )
        return key


def _retain_dump(
    root: Path,
    rows: list[tuple[str, date, float]],
    at: datetime,
    *,
    rights_prices: tuple[float | None, ...] = (),
) -> dict[str, object]:
    frame = pl.DataFrame(
        {
            "thscode": [item[0] for item in rows],
            "ex_date_ms": [date_to_ms(item[1]) for item in rows],
            "currency": ["CNY"] * len(rows),
            "dividend_per_share": [item[2] for item in rows],
            "per_share_bonus": [0.0] * len(rows),
            "allotment_ratio": [0.1 if rights_prices else 0.0] * len(rows),
            "allotment_price": list(rights_prices)
            if rights_prices
            else [0.0] * len(rows),
        }
    )
    buffer = BytesIO()
    frame.write_parquet(buffer)
    content = buffer.getvalue()
    digest = sha256(content).hexdigest()
    path = root / "fuyao/dumps/adjustment-factors/retained" / f"{digest}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return {"status": "success", "sha256": digest, "observed_at": at.isoformat()}


def _wire_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reader: SnapshotReadService
) -> None:
    config = yaml.safe_load(Path("config/default/dq_rules/adj_factor.yml").read_text())
    engine = QualityEngine(DQSpec(datasets={"adj_factor": DatasetRules(**config)}))
    metadata = Mock()
    registered = dict(zip(_CODES, range(1, 7), strict=True))
    metadata.instrument.resolve_instrument_ids_batch.side_effect = lambda codes, *_: {
        key: registered[key] for key in codes if key in registered
    }
    metadata.instrument.resolve_fuyao_instrument_ids.side_effect = lambda codes, **_: {
        key: registered[key] for key in codes if key in registered
    }
    by_sid = {sid: ticker for ticker, sid in registered.items()}

    def mapping(sid, *, source, asofs, cutoff):
        assert datetime.fromisoformat(cutoff) == datetime.now(UTC)
        return {
            day: (
                "600099.SH"
                if sid == 6 and day < _DAY.isoformat() and source == "tushare"
                else by_sid[sid]
            )
            for day in asofs
        }

    metadata.instrument.get_source_tickers.side_effect = mapping
    container = Mock()
    container.get.side_effect = {
        Path: tmp_path,
        CanonicalDataService: CanonicalDataService(tmp_path / "canonical"),
        AdjustmentReconciler: AdjustmentReconciler(reader, engine, metadata),
    }.__getitem__
    monkeypatch.setattr(
        dq_reconcile, "create_prefect_host", lambda: nullcontext(container)
    )
    monkeypatch.setattr(dq_reconcile, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(close_session, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(
        close_session, "latest_close_release", lambda *_, **__: ("a" * 64, _DAY)
    )
    monkeypatch.setattr(
        close_session,
        "read_close_margin",
        lambda *_: {"status": "calendar_missing"},
    )
    verifier = Mock()
    verifier.verify.side_effect = lambda trade_date, **_: EodReadinessReport(
        trade_date, "open", datetime.now(UTC), (), ()
    )
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )


def _assert_original_receipt(report: CloseReadinessResponse, digest: object) -> None:
    assert report.first_adjustment_reconciliation is not None
    assert report.first_adjustment_reconciliation.status == "conflict"
    assert report.deadlines[0].adjustment_reconciliation is not None
    assert report.deadlines[0].adjustment_reconciliation.fuyao_sha256 == digest


@pytest.mark.pit
@pytest.mark.parametrize(
    ("other_list_date", "other_delist_date"),
    [(_EARLIER, None), (_DAY, _DAY)],
    ids=["already_listed", "contradictory_listing"],
)
def test_close_first_listing_evidence_is_cutoff_bound_and_keeps_pair_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    time_machine,
    other_list_date: date,
    other_delist_date: date | None,
) -> None:
    time_machine.move_to(_NOW, tick=False)
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        sources = Sources(tmp_path, SQLiteClient(pool))
        before = _NOW - timedelta(minutes=4)
        later = _NOW + timedelta(minutes=10)
        paired, ipo, listed_earlier, invalid, duplicate, same_day_event = _CODES
        unmapped = "688845.SH"
        sources.snapshot(
            "adj_factor",
            "adj_factor",
            [(paired, _EARLIER, 10.0), (paired, _DAY, 10.0 / 0.95)]
            + [
                (ticker, _DAY, 1.0)
                for ticker in (ipo, listed_earlier, duplicate, same_day_event, unmapped)
            ]
            + [(invalid, _DAY, 0.0), (duplicate, _DAY, 2.0)],
            before,
        )
        sources.snapshot("stock_daily", "close", [(paired, _EARLIER, 10.0)], before)
        sources.retain(
            "calendar",
            pl.DataFrame({"trade_date": [_EARLIER], "is_open": [True]}),
            before,
        )
        listings = pl.DataFrame(
            {
                "source_ticker": _CODES[1:],
                "list_date": [_DAY, other_list_date, _DAY, _DAY, _DAY],
                "list_status": ["L"] * 5,
                "delist_date": [None, other_delist_date, None, None, None],
            },
            schema_overrides={"delist_date": pl.Date},
        )
        stock_basic = sources.retain("stock_basic", listings, before, day=_DAY)
        late_listing = sources.retain(
            "stock_basic",
            listings.vstack(
                pl.DataFrame(
                    {
                        "source_ticker": [unmapped],
                        "list_date": [_DAY],
                        "list_status": ["L"],
                        "delist_date": [None],
                    },
                    schema_overrides={"delist_date": pl.Date},
                )
            ),
            later,
            day=_DAY,
        )
        _wire_close(monkeypatch, tmp_path, sources.reader)
        dump = _retain_dump(
            tmp_path, [(paired, _DAY, 0.5), (same_day_event, _DAY, 0.5)], before
        )
        result = dq_reconcile.run_close_dq_reconcile(_DAY.isoformat(), dump)
        assert result["status"] == "partial"
        assert stock_basic in result["primary_snapshot_ids"]
        assert late_listing not in result["primary_snapshot_ids"]
        assert (
            result["paired"],
            result["comparable"],
            result["within_tolerance"],
            result["conflicts"],
        ) == (1, 1, 1, 0)
        assert {(row["ticker"], row["reason"]) for row in result["findings"]} == {
            (ipo, "first_listing_no_prior_factor"),
            (listed_earlier, "primary_underivable"),
            (invalid, "primary_underivable"),
            (duplicate, "primary_underivable"),
            (duplicate, "primary_duplicate"),
            (same_day_event, "primary_underivable"),
            (same_day_event, "secondary_only"),
            (same_day_event, "missing_prev_close"),
            (unmapped, "primary_underivable"),
            (unmapped, "primary_unmapped"),
        }

        store = CloseSessionEvidence(tmp_path)
        publication = ClosePublicationReceipt(
            trade_date=_DAY, checked_at=_NOW, status="waiting", factor_status="waiting"
        )
        store.write(publication)
        store.record_cutoff(publication, _NOW, _NOW, ())
        time_machine.move_to(later, tick=False)
        recovered = dq_reconcile.run_close_dq_reconcile(_DAY.isoformat(), dump)
        assert late_listing in recovered["primary_snapshot_ids"]
        assert (
            recovered["paired"],
            recovered["comparable"],
            recovered["within_tolerance"],
        ) == (1, 1, 1)
        result_by_ticker = {
            row["reason"] for row in recovered["findings"] if row["ticker"] == unmapped
        }
        assert result_by_ticker == {"first_listing_no_prior_factor", "primary_unmapped"}
        report = close_session.read_close_session(_DAY)
        original = report.first_adjustment_reconciliation
        assert original is not None
        assert original.primary_cutoff == _NOW
        assert report.deadlines[0].adjustment_reconciliation == original
        assert {row.reason for row in original.findings if row.ticker == unmapped} == {
            "primary_underivable",
            "primary_unmapped",
        }

        # A valid retained dump covering other dates alone cannot vouch for D.
        no_coverage = _retain_dump(tmp_path, [(paired, _EARLIER, 0.5)], later)
        quiet = dq_reconcile.run_close_dq_reconcile(_DAY.isoformat(), no_coverage)
        assert quiet["comparable"] == 0
        assert not quiet["passed"]
        assert (ipo, "primary_underivable") in {
            (row["ticker"], row["reason"]) for row in quiet["findings"]
        }
    finally:
        pool.close_all()


@pytest.mark.pit
def test_original_day_retains_first_conflict_and_late_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, time_machine
) -> None:
    time_machine.move_to(_NOW, tick=False)
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        sources = Sources(tmp_path, SQLiteClient(pool))
        first = _NOW - timedelta(minutes=4)
        later = _NOW + timedelta(minutes=10)
        factor = sources.snapshot(
            "adj_factor",
            "adj_factor",
            [(ticker, _EARLIER, 10.0) for ticker in _CODES]
            + [
                (ticker, _DAY, value)
                for ticker, value in zip(
                    _CODES, [10.5, 11.0, 12.0, 10.0, 11.0, 10.0], strict=True
                )
            ],
            first,
        )
        sources.snapshot("adj_factor", "adj_factor", [(_CODES[0], _DAY, 10.0)], later)
        price = sources.snapshot(
            "stock_daily",
            "close",
            [(ticker, _EARLIER, 10.0) for ticker in _CODES if ticker != _CODES[4]]
            + [(_CODES[4], _DAY + timedelta(days=1), 10.0)],
            first,
        )
        calendar = sources.retain(
            "calendar",
            pl.DataFrame({"trade_date": [_EARLIER], "is_open": [True]}),
            first,
        )
        _wire_close(monkeypatch, tmp_path, sources.reader)

        dump = _retain_dump(
            tmp_path,
            [
                (_CODES[0], _DAY, 0.5),
                (_CODES[1], _DAY, 1.8),
                (_CODES[3], _DAY, 1.0),
                (_CODES[4], _DAY, 1.0),
                ("699999.SH", _DAY, 1.0),
                (_CODES[0], _DAY + timedelta(days=1), 9.0),
            ],
            first,
        )
        # The replaceable daily alias is unrelated to the observed digest.
        (tmp_path / "fuyao/dumps/adjustment-factors/20261119.parquet").write_bytes(
            b"stale"
        )
        result = dq_reconcile.run_close_dq_reconcile(_DAY.isoformat(), dump)
        assert result["status"] == "conflict"
        assert not result["passed"]
        assert (result["primary_changes"], result["secondary_events"]) == (4, 5)
        assert (
            result["paired"],
            result["comparable"],
            result["within_tolerance"],
            result["conflicts"],
        ) == (3, 2, 1, 1)
        assert set(result["primary_snapshot_ids"]) == {factor, price, calendar}
        assert {(row["ticker"], row["reason"]) for row in result["findings"]} == {
            (_CODES[1], "ratio_conflict"),
            (_CODES[2], "primary_only"),
            (_CODES[3], "secondary_only"),
            (_CODES[4], "missing_prev_close"),
            (_CODES[5], "primary_underivable"),
            ("699999.SH", "secondary_unmapped"),
        }
        assert dq_reconcile.run_close_dq_reconcile(_DAY.isoformat(), dump) == result

        store = close_session.CloseSessionEvidence(tmp_path)
        publication = ClosePublicationReceipt(
            trade_date=_DAY,
            checked_at=_NOW,
            status="published",
            data_version_id="a" * 64,
            factor_status="not_configured",
        )
        store.write(publication)
        store.record_cutoff(publication, _NOW, _NOW, ())

        time_machine.move_to(later, tick=False)
        verified_path = (
            tmp_path
            / "fuyao/dumps/adjustment-factors/retained"
            / f"{dump['sha256']}.parquet"
        )
        verified_path.write_bytes(b"replaced")
        tampered = dq_reconcile.run_close_dq_reconcile(_DAY.isoformat(), dump)
        assert tampered["reason"] == "FUYAO_ARTIFACT_UNVERIFIED"
        report = close_session.read_close_session(_DAY)
        _assert_legacy_publication(report, store, publication)
        assert report.adjustment_reconciliation is not None
        assert report.adjustment_reconciliation.reason == tampered["reason"]
        _assert_original_receipt(report, dump["sha256"])
        assert (
            close_session.read_close_session(_EARLIER).adjustment_reconciliation is None
        )
        time_machine.move_to(later + timedelta(minutes=1), tick=False)
        empty_target = _retain_dump(
            tmp_path,
            [(_CODES[0], _EARLIER, 1.0), (_CODES[0], _DAY + timedelta(days=1), 3.0)],
            datetime.now(UTC),
        )
        recovered = dq_reconcile.run_close_dq_reconcile(_DAY.isoformat(), empty_target)
        assert (recovered["status"], recovered["reason"], recovered["passed"]) == (
            "pending",
            "FUYAO_COVERAGE_UNVERIFIED",
            False,
        )
        assert (
            recovered["primary_changes"],
            recovered["secondary_events"],
            recovered["comparable"],
        ) == (0, 0, 0)
        report = close_session.read_close_session(_DAY)
        assert report.adjustment_reconciliation is not None
        assert (
            report.adjustment_reconciliation.status,
            report.adjustment_reconciliation.reason,
        ) == ("pending", "FUYAO_COVERAGE_UNVERIFIED")
        assert report.deadlines[0].adjustment_reconciliation is not None
        assert report.deadlines[0].adjustment_reconciliation.status == "conflict"
    finally:
        pool.close_all()


@pytest.mark.pit
def test_close_rejects_invalid_rights_prices_even_when_primary_would_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, time_machine
) -> None:
    time_machine.move_to(_NOW, tick=False)
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        sources = Sources(tmp_path, SQLiteClient(pool))
        tickers = _CODES[:4]
        # Without the allotment-price guard the negative price would match.
        for dataset, field, rows in (
            (
                "adj_factor",
                "adj_factor",
                [(ticker, _EARLIER, 10.0) for ticker in tickers]
                + [
                    (tickers[0], _DAY, 110.0 / 9.8),
                    (tickers[1], _DAY, 11.0),
                    (tickers[2], _DAY, 11.0),
                    (tickers[3], _DAY, 110.0 / 10.2),
                ],
            ),
            ("stock_daily", "close", [(ticker, _EARLIER, 10.0) for ticker in tickers]),
        ):
            sources.snapshot(dataset, field, rows, _NOW)
        sources.retain(
            "calendar",
            pl.DataFrame({"trade_date": [_EARLIER], "is_open": [True]}),
            _NOW,
        )
        _wire_close(monkeypatch, tmp_path, sources.reader)
        dump = _retain_dump(
            tmp_path,
            [(ticker, _DAY, 0.0) for ticker in tickers],
            _NOW,
            rights_prices=(-2.0, None, float("inf"), 2.0),
        )

        result = dq_reconcile.run_close_dq_reconcile(_DAY.isoformat(), dump)
        assert (result["status"], result["paired"], result["comparable"]) == (
            "partial",
            4,
            1,
        )
        assert result["within_tolerance"] == 1
        assert {(row["ticker"], row["reason"]) for row in result["findings"]} == {
            (tickers[0], "invalid_allotment_price"),
            (tickers[1], "missing_allotment_price"),
            (tickers[2], "invalid_allotment_price"),
        }
        later = _NOW + timedelta(minutes=1)
        time_machine.move_to(later, tick=False)
        repeated = dq_reconcile.run_close_dq_reconcile(
            _DAY.isoformat(), dump | {"observed_at": later.isoformat()}
        )
        assert repeated["findings"] == result["findings"]
        report = close_session.read_close_session(_DAY)
        assert report.first_adjustment_reconciliation is not None
        assert report.adjustment_reconciliation is not None
        assert report.first_adjustment_reconciliation.fuyao_observed_at == _NOW
        assert report.adjustment_reconciliation.fuyao_observed_at == later
        assert report.first_adjustment_reconciliation.fuyao_sha256 == dump["sha256"]
    finally:
        pool.close_all()


@pytest.mark.pit
@pytest.mark.parametrize(
    ("prior_session", "comparable"),
    [
        ("latest_close", True),
        ("missing", False),
        ("full_suspension", True),
        ("adjusted_during_suspension", False),
        ("unproved_suspension_basis", False),
        ("intraday_suspension", False),
        ("late_suspension", False),
        ("calendar_gap", False),
        ("empty_calendar_revision", False),
        ("factor_gap", False),
    ],
)
def test_previous_close_requires_evidence_for_skipped_sessions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    time_machine,
    prior_session: str,
    comparable: bool,
) -> None:
    target = date(2026, 11, 23)
    friday = target - timedelta(days=3)
    thursday = friday - timedelta(days=1)
    now = datetime(2026, 11, 23, 14, 10, tzinfo=UTC)
    time_machine.move_to(now, tick=False)
    ticker = _CODES[0]
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        sources = Sources(tmp_path, SQLiteClient(pool))
        anchor = 10.0 if "suspension" in prior_session else 20.0
        factor_day = thursday if prior_session == "factor_gap" else friday
        factor_rows = [(ticker, factor_day, anchor - 1), (ticker, target, anchor)]
        if prior_session == "full_suspension":
            factor_rows.insert(0, (ticker, thursday, anchor - 1))
        if prior_session == "adjusted_during_suspension":
            factor_rows.insert(0, (ticker, thursday, anchor - 2))
        sources.snapshot("adj_factor", "adj_factor", factor_rows, now)
        price_rows = [(ticker, thursday, 10.0)]
        if prior_session in {"latest_close", "empty_calendar_revision", "factor_gap"}:
            price_rows.append((ticker, friday, 20.0))
        sources.snapshot("stock_daily", "close", price_rows, now)
        calendar_days = [
            thursday,
            friday,
            friday + timedelta(days=1),
            target - timedelta(days=1),
        ]
        if prior_session == "calendar_gap":
            calendar_days.remove(friday)
        time_machine.move_to(now - timedelta(seconds=1), tick=False)
        sources.retain(
            "calendar",
            pl.DataFrame(
                {
                    "trade_date": calendar_days,
                    "is_open": [day <= friday for day in calendar_days],
                }
            ),
            datetime.now(UTC),
        )
        time_machine.move_to(now, tick=False)
        if prior_session == "empty_calendar_revision":
            sources.observe_empty_calendar(friday, now)
        if prior_session.endswith("suspension"):
            sources.retain(
                "stock_status",
                pl.DataFrame(
                    {
                        "source_ticker": [ticker],
                        "trade_date": [friday],
                        "is_suspended": [True],
                        "suspend_timing": [
                            "09:30-10:00"
                            if prior_session == "intraday_suspension"
                            else ""
                        ],
                    }
                ),
                now + timedelta(seconds=int(prior_session == "late_suspension")),
            )
        _wire_close(monkeypatch, tmp_path, sources.reader)
        dump = _retain_dump(tmp_path, [(ticker, target, 1.0)], now)

        result = dq_reconcile.run_close_dq_reconcile(target.isoformat(), dump)

        assert result["conflicts"] == 0
        assert result["comparable"] == int(comparable)
        assert result["status"] == ("consistent" if comparable else "partial")
        if comparable or prior_session == "factor_gap":
            assert result["previous_closes"] == [
                {
                    "ticker": ticker,
                    "trade_date": (
                        thursday if prior_session == "full_suspension" else friday
                    ).isoformat(),
                    "close": anchor,
                }
            ]
        else:
            assert not result["previous_closes"]
        if not comparable:
            reasons = {
                finding["reason"]
                for finding in result["findings"]
                if finding["ticker"] == ticker
            }
            expected = (
                "primary_underivable"
                if prior_session == "factor_gap"
                else "missing_prev_close"
            )
            assert expected in reasons
    finally:
        pool.close_all()


def _assert_legacy_publication(report, store, publication):
    assert store.read(_DAY) == publication
    assert report.publication is not None
    assert report.publication.status == "blocked"
    assert report.publication.scope_issues == {
        CLOSE_ETF_HISTORY: "SCOPE_RECEIPT_MISSING"
    }


def _publish_fixture_scope(
    canonical,
    scope_key,
    asset,
    iid,
    *,
    day=_DAY,
    start=None,
    native_limits=True,
    execution_gap=None,
    source_cutoff=None,
):
    past = day.replace(year=2025)
    frame = pl.DataFrame(
        {
            "instrument_id": [iid, iid],
            "trade_date": [past, day],
            "source_snapshot_id": ["fixture", "fixture"],
            "knowledge_date": [past, day],
        },
    )
    scope = PublishedHistoryScope(
        asset_class=asset,
        source="tushare",
        start=start or day,
        end=day,
        execution_start=start or day,
        ticker_ids={},
        benchmark_ids={"000300.SH": 3},
        members=(),
        sample_pool={},
        roster=[],
        membership_intervals=[],
        sources=[],
        status_coverage={},
        cash_dividends=(),
        share_conversions=(),
    )
    observations = ("fixture",)
    datasets = {
        name: CanonicalDataset(frame, "trade_date", ("instrument_id", "trade_date"))
        for name in (
            "calendar",
            f"{asset}_daily",
            f"{asset}_execution",
            "fund_adj" if asset == "etf" else "adj_factor",
        )
    }
    if asset == "etf":
        origin = "snapshot:tushare:etf_limit:sha256:" + "e" * 64
        execution = frame.with_columns(
            pl.lit(f"{iid:06d}.SH").alias("source_ticker"),
            pl.lit(100.0).alias("volume"),
            pl.lit(11.0).alias("limit_up"),
            pl.lit(9.0).alias("limit_down"),
            pl.lit(origin if native_limits else None, dtype=pl.String).alias(
                "limit_source_snapshot_id"
            ),
            pl.lit("native" if native_limits else "rule_derived").alias(
                "price_limit_source"
            ),
            pl.lit(execution_gap, dtype=pl.String).alias("execution_gap"),
        )
        datasets["etf_execution"] = CanonicalDataset(
            execution, "trade_date", ("instrument_id", "trade_date"), "execution"
        )
        if native_limits:
            datasets["etf_limit"] = CanonicalDataset(
                frame.select(
                    "instrument_id",
                    "trade_date",
                    "knowledge_date",
                    pl.lit(origin).alias("source_snapshot_id"),
                    pl.lit(11.0).alias("up_limit"),
                    pl.lit(9.0).alias("down_limit"),
                ),
                "trade_date",
                ("instrument_id", "trade_date"),
                "execution",
            )
            observations += (origin,)
    return canonical.publish(
        datasets,
        PublicationInputs(
            source_observations=observations,
            source_cutoff=source_cutoff or _NOW + (day - _DAY),
            mapping_hash="a" * 64,
            rules_hash="b" * 64,
            code_hash="c" * 64,
            environment_hash="d" * 64,
            limitations=(),
            scope_key=scope_key,
            context=scope.model_dump(mode="json"),
        ),
    )


@pytest.fixture
def close_publications(tmp_path, monkeypatch):
    """Two different fixed versions for the same isolated business day."""
    canonical = CanonicalDataService(tmp_path / "canonical")
    container = Mock()
    container.get.return_value = canonical
    monkeypatch.setattr(canonical_recovery, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(
        close_session, "read_close_margin", lambda *_: {"status": "calendar_missing"}
    )
    report = EodReadinessReport(_DAY, "open", _NOW, (), ())
    monkeypatch.setattr(
        close_session,
        "build_eod_readiness_verifier",
        lambda _: Mock(verify=Mock(return_value=report)),
    )
    monkeypatch.setattr(close_session, "_notify", Mock())

    with canonical.publication_batch():
        stock = _publish_fixture_scope(canonical, FULL_A_SHARE_HISTORY, "stock", 1)
        etf = _publish_fixture_scope(canonical, CLOSE_ETF_HISTORY, "etf", 2)
    return canonical, stock, etf


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("rechecked", [False, True])
def test_delayed_cutoff_uses_the_scope_recovery_time(
    tmp_path,
    time_machine,
    close_publications,
    rechecked,
):
    canonical, stock, etf = close_publications
    store = CloseSessionEvidence(tmp_path)
    store.write(
        ClosePublicationReceipt(
            trade_date=_DAY,
            checked_at=_NOW,
            status="published",
            data_version_id=stock,
            etf_data_version_id=etf,
            published_at=_NOW,
            etf_published_at=_NOW,
            factor_status="not_configured",
        )
    )
    time_machine.move_to(_NOW, tick=False)
    assert close_session.run_close_session(_DAY).status == "published"
    part = canonical.bind(etf).manifest.datasets["etf_daily"].files[0]
    obj = canonical.root / "objects" / f"{part.sha256}.parquet"
    original = obj.read_bytes()
    obj.write_bytes(b"corrupted")
    time_machine.move_to(_NOW + timedelta(minutes=25), tick=False)
    blocked = close_session.run_close_session(_DAY)
    assert blocked.status == "blocked"
    if rechecked:
        # A retained receipt from a repeated check may only have the shared
        # original invalidation time and a newer per-scope check time.
        store.write(
            blocked.model_copy(update={"checked_at": _NOW + timedelta(minutes=40)})
        )
    obj.write_bytes(original)
    time_machine.move_to(_NOW + timedelta(minutes=50), tick=False)
    cutoff = _NOW + timedelta(minutes=35)
    close_session.run_close_session(_DAY, scheduled_cutoff=cutoff)
    (receipt,) = store.read_cutoffs(_DAY)
    assert receipt.status == "published_after_deadline"
    assert receipt.scope_status == {
        FULL_A_SHARE_HISTORY: "ready_by_deadline",
        CLOSE_ETF_HISTORY: "unknown_at_deadline"
        if rechecked
        else "published_after_deadline",
    }


@pytest.mark.integration
@pytest.mark.pit
def test_repeated_scope_loss_keeps_its_own_cutoff_with_other_scope_pending(
    tmp_path, mocker, time_machine, close_publications
) -> None:
    canonical, stock, _ = close_publications
    time_machine.move_to(_NOW, tick=False)
    with canonical.publication_batch():
        canonical.register_release(_DAY, {FULL_A_SHARE_HISTORY: stock}, {})
    mocker.patch.object(close_session, "_stale_code_identity", return_value=None)
    mocker.patch.object(close_session, "_finish_factors", side_effect=lambda r: r)
    mocker.patch.object(
        close_session,
        "publish_close_history",
        side_effect=AppBuilderError(
            "ETF source pending", details={"close_inputs_pending": True}
        ),
    )
    part = canonical.bind(stock).manifest.datasets["stock_daily"].files[0]
    obj = canonical.root / "objects" / f"{part.sha256}.parquet"
    original = obj.read_bytes()
    close_session.run_close_session(_DAY)
    for minutes, content in (
        (5, b"corrupted"),
        (10, original),
        (25, b"corrupted"),
        (40, b"corrupted"),
        (50, original),
    ):
        time_machine.move_to(_NOW + timedelta(minutes=minutes), tick=False)
        obj.write_bytes(content)
        assert close_session.run_close_session(_DAY).status == "blocked"

    cutoff = _NOW + timedelta(minutes=35)
    close_session.run_close_session(_DAY, scheduled_cutoff=cutoff)
    (receipt,) = CloseSessionEvidence(tmp_path).read_cutoffs(_DAY)
    assert receipt.scope_status == {
        FULL_A_SHARE_HISTORY: "published_after_deadline",
        CLOSE_ETF_HISTORY: "open_at_check",
    }


@pytest.mark.integration
@pytest.mark.pit
def test_frozen_etf_limit_waits_for_the_latest_checkpoint(tmp_path: Path) -> None:
    ticker = "510300.SH"
    start, end = _EARLIER.isoformat(), _DAY.isoformat()
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        sources = Sources(tmp_path, SQLiteClient(pool))
        canonical = CanonicalDataService(tmp_path / "canonical")
        days = [_EARLIER, _DAY]
        keys = pl.DataFrame(
            {
                "source_ticker": [ticker, ticker],
                "trade_date": days,
                "knowledge_date": [day + timedelta(days=1) for day in days],
            }
        )
        bars = keys.with_columns(
            open=pl.lit(4.4),
            close=pl.lit(4.4),
            pre_close=pl.lit(4.4),
            high=pl.lit(4.5),
            low=pl.lit(4.3),
            volume=pl.lit(100.0),
            amount=pl.lit(100.0),
        )
        sources.retain("etf_daily", bars, _NOW)
        sources.retain("fund_adj", keys.with_columns(adj_factor=pl.lit(1.0)), _NOW)
        sources.retain(
            "calendar",
            pl.DataFrame({"trade_date": days, "is_open": [True, True]}),
            _NOW,
        )
        limits = keys.with_columns(up_limit=pl.lit(4.84), down_limit=pl.lit(3.96))
        original = sources.retain("etf_limit", limits.head(1), _NOW)
        current = sources.retain("etf_limit", limits.tail(1), _NOW)
        revision = sources.retain(
            "etf_limit",
            limits.head(1).with_columns(up_limit=pl.lit(4.841)),
            _NOW + timedelta(minutes=2),
            completed_at=_NOW + timedelta(minutes=4),
        )

        def frozen_prices(minutes: int) -> list[tuple[object, ...]]:
            cutoff = _NOW + timedelta(minutes=minutes)
            provider = FrozenHistoryProvider(sources.reader, frozen_at=cutoff)
            provider.pin_preparation_sources("fixture", canonical, None)
            provider.freeze(
                HistoryFreezeRequest(
                    {ticker: InstrumentId(2_000_001)}, "etf", start, end
                )
            )
            frame = provider.get_bars(
                BarQuery(
                    instruments=(ticker,),
                    start=start,
                    end=end,
                    with_execution_state=True,
                )
            )
            return (
                frame.sort("trade_date")
                .select("close", "limit_up", "limit_source_snapshot_id")
                .rows()
            )

        assert frozen_prices(1) == [(4.4, 4.84, original), (4.4, 4.84, current)]
        assert frozen_prices(3) == [(4.4, None, None), (4.4, 4.84, current)]
        assert frozen_prices(5) == [(4.4, 4.841, revision), (4.4, 4.84, current)]
    finally:
        pool.close()


@pytest.mark.integration
@pytest.mark.pit
def test_etf_close_accepts_verified_derived_limits_after_an_execution_conflict(
    close_publications,
    time_machine,
):
    canonical, _, old_etf = close_publications
    day = _DAY + timedelta(days=1)
    time_machine.move_to(_NOW + timedelta(days=1), tick=False)
    candidate = Mock()
    publisher = PublishCloseHistory(
        canonical,
        Mock(is_trading_session=Mock(return_value=True)),
        candidate,
        Mock(),
        Mock(),
    )
    candidate.run.side_effect = lambda _: _publish_fixture_scope(
        canonical,
        CLOSE_ETF_HISTORY,
        "etf",
        4,
        day=day,
        native_limits=False,
        execution_gap="unverified_price_limit",
    )
    verify = Mock()
    with pytest.raises(AppBuilderError, match="ETF 当日涨跌停价") as raised:
        publisher.run_scope(day.isoformat(), CLOSE_ETF_HISTORY, verify)
    assert raised.value.details["close_inputs_pending"] is False
    verify.assert_not_called()
    assert canonical.bind(scope_key=CLOSE_ETF_HISTORY).version_id == old_etf
    assert canonical.release_registrations(day) == {}
    research = _publish_fixture_scope(
        canonical, CLOSE_ETF_HISTORY, "etf", 4, day=day, native_limits=False
    )

    candidate.run.side_effect = lambda _: _publish_fixture_scope(
        canonical, CLOSE_ETF_HISTORY, "etf", 4, day=day, native_limits=False
    )
    latest = publisher.run_scope(day.isoformat(), CLOSE_ETF_HISTORY, verify)
    verify.assert_called_once_with(latest)
    assert (
        canonical.release_registrations(day)[CLOSE_ETF_HISTORY].version_id
        == latest[CLOSE_ETF_HISTORY]
    )
    assert canonical.bind(old_etf).version_id == old_etf
    assert canonical.bind(research).version_id == research
    assert canonical.read(
        canonical.bind(latest[CLOSE_ETF_HISTORY]),
        "etf_execution",
        CanonicalRead(start=day, end=day),
    )["price_limit_source"].to_list() == ["rule_derived"]


@pytest.mark.integration
@pytest.mark.pit
def test_close_repair_upgrades_a_derived_release_only_after_native_arrival(
    close_publications, time_machine, monkeypatch
):
    canonical, stock, _ = close_publications
    day = _DAY + timedelta(days=1)
    first_cutoff = _NOW + timedelta(days=1)
    received_at = first_cutoff + timedelta(minutes=5)
    origin = "snapshot:tushare:etf_limit:sha256:" + "e" * 64
    source_reader = Mock(spec=SnapshotReadService)
    source_reader.list_snapshots.return_value = (
        Mock(
            market_wide=True,
            request_start=day.isoformat(),
            request_end=day.isoformat(),
            payload_retained=True,
            snapshot_id=origin,
        ),
    )
    source_reader.completed_ids.side_effect = lambda _, cutoff: (
        frozenset({origin}) if cutoff >= received_at else frozenset()
    )
    source_reader.read.return_value.frame = pl.DataFrame(
        {
            "source_ticker": ["000004.SH"],
            "trade_date": [day],
            "up_limit": [11.0],
            "down_limit": [9.0],
        }
    )
    candidate = Mock()
    candidate.run.side_effect = lambda _: _publish_fixture_scope(
        canonical, CLOSE_ETF_HISTORY, "etf", 4, day=day, native_limits=False
    )
    publisher = PublishCloseHistory(
        canonical,
        Mock(is_trading_session=Mock(return_value=True)),
        candidate,
        Mock(),
        source_reader,
    )
    verify = Mock()
    time_machine.move_to(first_cutoff, tick=False)
    derived = publisher.run_scope(day.isoformat(), CLOSE_ETF_HISTORY, verify)
    derived_id = derived[CLOSE_ETF_HISTORY]
    candidate.run.side_effect = lambda _: _publish_fixture_scope(
        canonical, CLOSE_ETF_HISTORY, "etf", 4, day=day, source_cutoff=received_at
    )
    assert publisher.run_scope(day.isoformat(), CLOSE_ETF_HISTORY, verify) == derived
    source_reader.read.assert_not_called()

    time_machine.move_to(received_at, tick=False)
    late_snapshots = source_reader.list_snapshots.return_value
    source_reader.list_snapshots.return_value = ()

    def ingest_native(*_, **__):
        source_reader.list_snapshots.return_value = late_snapshots
        return ("etf_limit",)

    repair = Mock(side_effect=ingest_native)
    monkeypatch.setattr(close_session, "repair_missing_close_inputs", repair)
    prior = ClosePublicationReceipt(
        trade_date=day,
        checked_at=first_cutoff,
        status="published",
        data_version_id=stock,
        etf_data_version_id=derived_id,
    )
    monkeypatch.setattr(close_session, "_stale_code_identity", lambda: None)
    monkeypatch.setattr(
        close_session,
        "publish_close_history",
        lambda trade_date, scope_key: publisher.run_scope(
            trade_date, scope_key, verify
        ),
    )

    def observe(*_, scopes):
        assert scopes == (close_session.CloseScope.ETF,)
        version = canonical.release_registrations(day)[CLOSE_ETF_HISTORY].version_id
        return prior.model_copy(update={"etf_data_version_id": version}), None

    monkeypatch.setattr(close_session, "_observe_committed_publication", observe)
    container = Mock(get=Mock(return_value=publisher))
    report = EodReadinessReport(day, "open", received_at, (), ())
    recovered = close_session._recover_published_etf_limits(
        container,
        Mock(),
        report,
        prior,
        3,
    )
    assert recovered is not None
    assert recovered.etf_data_version_id != derived_id
    assert recovered.data_version_id == stock
    assert canonical.bind(derived_id).version_id == derived_id
    repair.assert_called_once_with(
        container, report, 3, stock_current=True, etf_limits_pending=True
    )


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("first", [FULL_A_SHARE_HISTORY, CLOSE_ETF_HISTORY])
def test_daily_close_releases_each_scope_with_its_original_time(
    tmp_path, monkeypatch, time_machine, close_publications, first
):
    canonical, old_stock, old_etf = close_publications
    day = _DAY + timedelta(days=1)
    started = _NOW + timedelta(days=1)
    verifier = Mock(
        verify=Mock(return_value=EodReadinessReport(day, "open", started, (), ()))
    )
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )
    monkeypatch.setattr(close_session, "_stale_code_identity", lambda: None)
    monkeypatch.setattr(
        close_session,
        "_finish_factors",
        lambda receipt: receipt.model_copy(update={"factor_status": "not_configured"}),
    )
    pending = (
        CLOSE_ETF_HISTORY if first == FULL_A_SHARE_HISTORY else FULL_A_SHARE_HISTORY
    )
    ready = {first}
    external_reader = CanonicalDataService(canonical.root)

    def prepare(scope, asset, key):
        if scope not in ready:
            raise ValueError(f"{scope} adjusted close evidence missing")
        return _publish_fixture_scope(canonical, scope, asset, key, day=day)

    publisher = PublishCloseHistory(
        canonical,
        Mock(
            run=Mock(
                side_effect=lambda *_, **__: prepare(FULL_A_SHARE_HISTORY, "stock", 3)
            ),
            is_trading_session=Mock(return_value=True),
        ),
        Mock(run=Mock(side_effect=lambda _: prepare(CLOSE_ETF_HISTORY, "etf", 4))),
        Mock(),
        Mock(),
    )
    qualified = []

    def qualify(versions):
        qualified.extend(versions)
        (version,) = versions.values()
        with pytest.raises(ValueError, match="not completed"):
            external_reader.bind(version)

    def publish(trade_date, *, scope_key):
        return publisher.run_scope(trade_date, scope_key, qualify)

    monkeypatch.setattr(close_session, "publish_close_history", publish)
    time_machine.move_to(started, tick=False)
    first_receipt = close_session.run_close_session(day)
    assert set(first_receipt.scope_issues or ()) == {pending}
    assert first_receipt.invalidated_at is None
    registrations = external_reader.release_registrations(day)
    first_id = registrations[first].version_id
    assert registrations[first].registered_at == started
    assert set(registrations) == {first}
    assert external_reader.bind(scope_key=first).version_id == first_id
    assert external_reader.bind(scope_key=pending).version_id == (
        old_etf if first == FULL_A_SHARE_HISTORY else old_stock
    )
    assert close_session.read_close_session(day).publication == first_receipt

    cutoff = started + timedelta(minutes=35)
    time_machine.move_to(cutoff, tick=False)
    close_session.run_close_session(day, scheduled_cutoff=cutoff)
    store = CloseSessionEvidence(tmp_path)
    (first_cutoff,) = store.read_cutoffs(day)
    assert first_cutoff.scope_status == {
        first: "ready_by_deadline",
        pending: "open_at_check",
    }

    ready.add(pending)
    resumed = started + timedelta(hours=1)
    time_machine.move_to(resumed, tick=False)
    current = close_session.run_close_session(day)
    assert current.status == "published"
    assert external_reader.release_registrations(day)[first] == registrations[first]
    assert external_reader.release_registrations(day)[pending].registered_at == resumed
    assert close_session.run_close_session(day) == current
    assert qualified == [first, pending]
    assert store.read_cutoffs(day) == [first_cutoff]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source_error", "issue", "mail_count"),
    [
        ("SOURCE_TIMEOUT", "REQUIRED_INPUTS_PENDING", 0),
        ("EMPTY_DATA", "REQUIRED_INPUTS_PENDING", 0),
        ("SOURCE_PERMISSION_DENIED", "SCOPE_PUBLICATION_BLOCKED", 1),
    ],
)
def test_etf_dividend_arrival_and_permanent_error_have_distinct_alerts(
    mocker, time_machine, close_publications, source_error, issue, mail_count
) -> None:
    canonical, stock, _ = close_publications
    time_machine.move_to(_NOW, tick=False)
    with canonical.publication_batch():
        canonical.register_release(_DAY, {FULL_A_SHARE_HISTORY: stock}, {})
    mocker.patch.object(close_session, "_stale_code_identity", return_value=None)
    mocker.patch.object(close_session, "_finish_factors", side_effect=lambda r: r)
    notices = mocker.patch.object(close_session, "_notify")
    container = mocker.patch.object(ingestion, "make_app_container").return_value
    day = _DAY.isoformat()
    gap = Mock(instrument_id=1, start_date=day, end_date=day)
    container.get.return_value.missing_etf_dividend_tails.return_value = (gap,)
    bundle = Mock()
    bundle.coordinator.ingest_by_instrument.return_value = IngestionResult(
        "etf_dividend", day, "failed", error=source_error
    )
    mocker.patch.object(
        ingestion, "create_ingestion_bundle", return_value=nullcontext(bundle)
    )

    publication = close_session.run_close_session(_DAY)
    assert publication.data_version_id == stock
    assert publication.scope_issues == {CLOSE_ETF_HISTORY: issue}
    assert source_error in (publication.scope_issue_details or {})[CLOSE_ETF_HISTORY]
    cutoff = _NOW + timedelta(minutes=35)
    time_machine.move_to(cutoff, tick=False)
    close_session.run_close_session(_DAY, scheduled_cutoff=cutoff)
    assert notices.call_count == mail_count


@pytest.mark.integration
@pytest.mark.parametrize(
    ("error_code", "missing_today", "issue"),
    [
        ("EMPTY_DATA_UNEXPECTED", True, "REQUIRED_INPUTS_PENDING"),
        ("SOURCE_PERMISSION_DENIED", True, "SCOPE_PUBLICATION_BLOCKED"),
        ("EMPTY_DATA_UNEXPECTED", False, "SCOPE_PUBLICATION_BLOCKED"),
    ],
)
def test_etf_quotes_wait_only_for_a_current_day_source_gap(
    mocker, time_machine, close_publications, error_code, missing_today, issue
) -> None:
    canonical, stock, _ = close_publications
    time_machine.move_to(_NOW, tick=False)
    with canonical.publication_batch():
        canonical.register_release(_DAY, {FULL_A_SHARE_HISTORY: stock}, {})
    mocker.patch.object(close_session, "_stale_code_identity", return_value=None)
    mocker.patch.object(close_session, "_finish_factors", side_effect=lambda r: r)
    notices = mocker.patch.object(close_session, "_notify")
    container = mocker.patch.object(ingestion, "make_app_container").return_value
    publisher = container.get.return_value
    publisher.missing_etf_dividend_tails.return_value = ()
    missing_day = _DAY if missing_today else _DAY - timedelta(days=1)
    publisher.run_scope.side_effect = AppBuilderError(
        "canonical publication lacks required quotes",
        details={"missing_quote_days": [missing_day.isoformat()]},
    )
    publisher.get_log.return_value = Mock(error_code=error_code)

    publication = close_session.run_close_session(_DAY)
    assert publication.data_version_id == stock
    assert publication.scope_issues == {CLOSE_ETF_HISTORY: issue}
    cutoff = _NOW + timedelta(minutes=35)
    time_machine.move_to(cutoff, tick=False)
    close_session.run_close_session(_DAY, scheduled_cutoff=cutoff)
    assert notices.call_count == int(issue == "SCOPE_PUBLICATION_BLOCKED")


@pytest.mark.integration
@pytest.mark.pit
def test_archive_close_repairs_an_exact_pair_and_preserves_the_original_cutoff(
    tmp_path, monkeypatch, time_machine, close_publications
):
    canonical, old_stock, _ = close_publications
    new_day = _DAY + timedelta(days=1)
    _publish_fixture_scope(canonical, FULL_A_SHARE_HISTORY, "stock", 3, day=new_day)
    _publish_fixture_scope(
        canonical, CLOSE_ETF_HISTORY, "etf", 4, day=new_day, start=_DAY
    )
    active = canonical.current_version_ids()
    observer = CanonicalDataService(canonical.root)
    store = CloseSessionEvidence(tmp_path)
    missing_etf = ClosePublicationReceipt(
        trade_date=_DAY,
        checked_at=_NOW,
        status="blocked",
        factor_status="not_configured",
        published_at=_NOW,
        data_version_id=old_stock,
        scope_issues={CLOSE_ETF_HISTORY: "SCOPE_RECEIPT_MISSING"},
    )
    store.write(missing_etf)
    cutoff = _NOW + timedelta(minutes=35)
    first = store.record_cutoff(missing_etf, cutoff, cutoff, ())
    fetched_at = _NOW + timedelta(days=3)
    time_machine.move_to(fetched_at, tick=False)
    prepare = Mock(
        run=Mock(
            side_effect=lambda request: _publish_fixture_scope(
                canonical,
                CLOSE_ETF_HISTORY,
                "etf",
                6,
                day=date.fromisoformat(request.end),
            )
        )
    )
    advance = Mock()
    publisher = PublishCloseHistory(canonical, advance, prepare, Mock(), Mock())
    qualify = Mock(side_effect=ValueError("historical qualification failed"))
    publish = Mock(
        side_effect=lambda day, **kwargs: publisher.run(day, qualify, **kwargs)
    )
    monkeypatch.setattr(close_session, "publish_close_history", publish)
    args = [
        "data-products",
        "publish-closed-history",
        "--date",
        _DAY.isoformat(),
        "--archive",
    ]
    monkeypatch.setattr(close_session, "_stale_code_identity", lambda: "stale")
    assert CliRunner().invoke(cli_app, args).exit_code == 1
    publish.assert_not_called()
    monkeypatch.setattr(close_session, "_stale_code_identity", lambda: None)
    assert CliRunner().invoke(cli_app, args).exit_code == 1
    assert observer.release_registrations(_DAY) == {}
    assert observer.current_version_ids() == active

    def verify_uncommitted(versions):
        assert observer.current_version_ids() == active
        assert set(versions) == {CLOSE_ETF_HISTORY}
        with pytest.raises(ValueError, match="not completed"):
            observer.bind(versions[CLOSE_ETF_HISTORY])

    qualify.side_effect = verify_uncommitted
    assert (response := CliRunner().invoke(cli_app, args)).exit_code == 0, (
        response.output
    )
    report = close_session.read_close_session(_DAY)
    assert report.publication is not None
    retained = {
        "status": "published",
        "factor_status": "not_configured",
        "data_version_id": old_stock,
        "published_at": _NOW,
        "scope_issues": None,
    }
    assert report.publication.model_dump(include=set(retained)) == retained
    assert report.publication.etf_data_version_id is not None
    assert (
        observer.bind(report.publication.etf_data_version_id).manifest.inputs.context[
            "end"
        ]
        == _DAY.isoformat()
    )
    assert report.publication.etf_published_at == fetched_at
    assert report.publication.recovered_at == fetched_at
    assert report.deadlines == [first]
    assert any(receipt == missing_etf for receipt in report.publication_history)
    assert observer.current_version_ids() == active
    assert CliRunner().invoke(cli_app, args).exit_code == 0
    assert publish.call_count == 2
    advance.run.assert_not_called()
    close_session._notify.assert_not_called()


@pytest.mark.integration
@pytest.mark.parametrize("damage", ["revoked", "corrupt"])
def test_close_rechecks_both_durable_releases_at_reentry_and_cutoff(
    tmp_path, time_machine, damage, close_publications
):
    canonical, stock, etf = close_publications
    store = CloseSessionEvidence(tmp_path)
    receipt = ClosePublicationReceipt(
        trade_date=_DAY,
        checked_at=_NOW,
        status="published",
        data_version_id=stock,
        etf_data_version_id=etf,
        factor_status="not_configured",
        published_at=_NOW,
        etf_published_at=_NOW,
    )
    store.write(receipt)
    assert close_session.read_close_session(_DAY).publication == receipt
    publisher = PublishCloseHistory(
        canonical, Mock(run=Mock(return_value=stock)), Mock(), Mock(), Mock()
    )
    times = Mock()
    assert publisher.run(_DAY.isoformat(), Mock(), on_publish=times) == {
        FULL_A_SHARE_HISTORY: stock,
        CLOSE_ETF_HISTORY: etf,
    }
    times.assert_called_once_with({})

    if damage == "revoked":
        canonical.revoke(etf, "fixture")
    else:
        bound = canonical.bind(etf)
        part = min(
            bound.manifest.datasets["etf_daily"].files, key=lambda file: file.start
        )
        assert part.start.year == 2025
        (canonical.root / "objects" / f"{part.sha256}.parquet").write_bytes(b"damaged")
        with pytest.raises(ValueError, match="canonical file integrity"):
            publisher.run(_DAY.isoformat(), Mock(), on_publish=times)
        times.assert_called_once_with({})
    time_machine.move_to(_NOW + timedelta(hours=1), tick=False)
    blocked = close_session.run_close_session(_DAY)
    assert blocked.status == "blocked"
    assert blocked.data_version_id == stock
    assert blocked.etf_data_version_id == etf
    assert blocked.scope_issues == {CLOSE_ETF_HISTORY: "VERSION_UNAVAILABLE"}
    assert close_session.close_needs_followup(blocked)
    assert store.read(_DAY) == blocked
    assert store.publications(_DAY) == [receipt]
    assert (
        close_session.run_close_session(
            _DAY, scheduled_cutoff=_NOW + timedelta(minutes=35)
        )
        == blocked
    )
    assert store.read_cutoffs(_DAY)[0].status == "open_at_check"
    recovered_view = close_session.read_close_session(_DAY)
    assert recovered_view.last_available_release is not None
    assert recovered_view.last_available_release.data_version_id == stock
    assert recovered_view.last_available_etf_release is None


@pytest.fixture
def close_receipt_view(tmp_path, monkeypatch, close_publications):
    """Read the exact API payload consumed by the homepage."""
    canonical, _, _ = close_publications
    context = Mock()
    context.root = tmp_path
    context.verifier = close_session.build_eod_readiness_verifier(Mock())
    context.verifications = canonical_recovery.CloseReleaseVerifications(
        canonical, tmp_path
    )
    context.margin.return_value = {"status": "missing"}
    monkeypatch.setattr(
        ingestion_routes, "close_receipt_context", AsyncMock(return_value=context)
    )
    app = FastAPI()
    setup_dishka(container=make_async_container(), app=app)
    app.include_router(ingestion_routes.router, prefix="/api/v1")
    with TestClient(app) as client:

        def view():
            response = client.get(
                "/api/v1/ingestion/close-readiness",
                params={"trade_date": _DAY.isoformat(), "view": "receipt"},
            )
            assert response.status_code == 200, response.text
            return CloseReadinessResponse.model_validate(response.json()["data"])

        yield view


@pytest.mark.integration
def test_close_worker_and_cli_keep_scope_verification_evidence(
    tmp_path, monkeypatch, time_machine, close_publications, close_receipt_view
):
    canonical, stock, etf = close_publications
    versions = {FULL_A_SHARE_HISTORY: stock, CLOSE_ETF_HISTORY: etf}

    def publish(day, *, scope_key):
        assert day == _DAY.isoformat()
        selected = {scope_key: versions[scope_key]}
        with canonical.publication_batch():
            canonical.register_release(_DAY, selected, {})
        return selected

    monkeypatch.setattr(close_session, "publish_close_history", publish)
    monkeypatch.setattr(
        close_session,
        "_finish_factors",
        lambda receipt: receipt.model_copy(update={"factor_status": "not_configured"}),
    )
    time_machine.move_to(_NOW, tick=False)
    store = close_session.CloseSessionEvidence(tmp_path)
    assert store.read(_DAY) is None
    assert closed_a_share_history_flow.fn(_DAY.isoformat())["status"] == "published"

    view = close_receipt_view
    original = view()
    assert original.publication is not None
    assert original.publication.status == "published"
    assert original.scope_verified_at == dict.fromkeys(versions, _NOW)
    assert original.last_available_release.data_version_id == stock
    assert original.last_available_etf_release.data_version_id == etf

    part = canonical.bind(etf).manifest.datasets["etf_daily"].files[0]
    path = canonical.root / "objects" / f"{part.sha256}.parquet"
    raw = path.read_bytes()
    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    assert path.stat().st_size == len(raw)
    retry_at = _NOW + timedelta(hours=1)
    time_machine.move_to(retry_at, tick=False)
    args = ["verify-close-receipt", "--date", _DAY.isoformat()]
    runner = CliRunner()
    result = runner.invoke(ops.app, args)
    assert result.exit_code == 1, result.output
    observed = orjson.loads(result.output)
    assert observed["status"] == "partial"
    assert set(observed["requested_scopes"]) == versions.keys()
    assert observed["scope_issues"] == {CLOSE_ETF_HISTORY: "VERSION_UNAVAILABLE"}
    invalidated = view()
    assert invalidated.publication is not None
    assert invalidated.publication.scope_issues == {
        CLOSE_ETF_HISTORY: "VERSION_UNAVAILABLE"
    }
    assert invalidated.publication.invalidated_at == retry_at
    assert len(invalidated.publication_history) == len(original.publication_history) + 1
    assert original.publication in invalidated.publication_history
    assert all(
        receipt in invalidated.publication_history
        for receipt in original.publication_history
    )
    assert invalidated.last_available_release.data_version_id == stock
    assert invalidated.last_available_etf_release is None
    assert CloseSessionEvidence(tmp_path).open_days(_DAY + timedelta(days=1)) == (_DAY,)
    assert runner.invoke(ops.app, args).exit_code == 1
    assert (
        runner.invoke(ops.app, [*args, "--scope", FULL_A_SHARE_HISTORY]).exit_code == 0
    )
    assert view().publication_history == invalidated.publication_history

    _repair_verified_etf(
        path,
        raw,
        view,
        retry_at,
        runner,
        args,
        time_machine,
        original,
        invalidated,
        store,
    )


def _repair_verified_etf(
    path, raw, view, retry_at, runner, args, time_machine, original, invalidated, store
):
    path.write_bytes(raw)
    assert view().publication.status == "blocked"
    time_machine.move_to(retry_at + timedelta(hours=1), tick=False)
    assert runner.invoke(ops.app, [*args, "--scope", CLOSE_ETF_HISTORY]).exit_code == 0
    repaired = view()
    assert repaired.publication.status == "published"
    assert repaired.publication.etf_published_at == _NOW
    assert repaired.publication.recovered_at == retry_at + timedelta(hours=1)
    assert len(repaired.publication_history) == len(invalidated.publication_history) + 1
    assert invalidated.publication in repaired.publication_history
    assert all(
        receipt in repaired.publication_history
        for receipt in invalidated.publication_history
    )
    assert not store.open_days(_DAY + timedelta(days=1))
    history = store.root / "verified-publications" / "history"
    (first_proof,) = history.glob("*/*.json")
    assert orjson.loads(first_proof.read_bytes())[
        "verified_at"
    ] == _NOW.isoformat().replace("+00:00", "Z")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("commit_minutes", "proof_minutes"),
    [(-1, -1), (-1, 1), (1, 1)],
)
def test_close_deadline_uses_first_qualifying_witness(
    tmp_path,
    monkeypatch,
    time_machine,
    close_publications,
    commit_minutes,
    proof_minutes,
):
    canonical, stock, etf = close_publications
    deadline = _NOW + timedelta(minutes=35)
    committed = deadline + timedelta(minutes=commit_minutes)
    first_verified = deadline + timedelta(minutes=proof_minutes)
    checked = deadline + timedelta(minutes=2)
    verifier = Mock()
    verifier.verify.side_effect = lambda **_: EodReadinessReport(
        _DAY, "open", datetime.now(UTC), (), ()
    )
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )
    store = CloseSessionEvidence(tmp_path)
    store.write(
        ClosePublicationReceipt(
            trade_date=_DAY,
            checked_at=committed,
            status="published",
            data_version_id=stock,
            etf_data_version_id=etf,
            published_at=committed,
            etf_published_at=committed,
            factor_status="not_configured",
        )
    )
    proofs = canonical_recovery.CloseReleaseVerifications(canonical, store.root)
    time_machine.move_to(first_verified, tick=False)
    proofs.record(stock, FULL_A_SHARE_HISTORY, _DAY)
    proofs.record(etf, CLOSE_ETF_HISTORY, _DAY)
    time_machine.move_to(checked, tick=False)
    close_session.run_close_deadline(_DAY.isoformat(), morning=False)
    (checkpoint,) = store.read_cutoffs(_DAY)
    assert checkpoint.scheduled_at == deadline
    assert checkpoint.checked_at == checked
    timely = proof_minutes < 0
    assert checkpoint.status == (
        "ready_by_deadline" if timely else "published_after_deadline"
    )
    latest = proofs.read(etf, CLOSE_ETF_HISTORY)
    assert latest.verified_at == checked
    earliest = proofs.read_first(etf, CLOSE_ETF_HISTORY)
    assert earliest.verified_at == first_verified
    assert checkpoint.publication.published_at == committed
    close_session._notify.assert_not_called()
    time_machine.move_to(checked + timedelta(hours=1), tick=False)
    close_session.run_close_deadline(_DAY.isoformat(), morning=False)
    assert store.read_cutoffs(_DAY) == [checkpoint]


def _exit_after_close_commit(root: Path) -> None:
    with travel(_NOW, tick=False):
        canonical = CanonicalDataService(root)
        publish_stock = Mock(
            side_effect=lambda *_, **__: _publish_fixture_scope(
                canonical, FULL_A_SHARE_HISTORY, "stock", 1
            )
        )
        publish_etf = Mock(
            side_effect=lambda *_: _publish_fixture_scope(
                canonical, CLOSE_ETF_HISTORY, "etf", 2
            )
        )
        publisher = PublishCloseHistory(
            canonical, Mock(run=publish_stock), Mock(run=publish_etf), Mock(), Mock()
        )
        publisher.run(_DAY.isoformat(), Mock(), on_publish=lambda _: os._exit(73))


@pytest.fixture
def crashed_close_catalog(tmp_path):
    root = tmp_path / "canonical"
    worker = multiprocessing.get_context("spawn").Process(
        target=_exit_after_close_commit, args=(root,)
    )
    worker.start()
    worker.join(timeout=30)
    if worker.is_alive():
        worker.terminate()
        worker.join()
    assert worker.exitcode == 73

    return CanonicalDataService(root)


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("cutoff_first", [True, False])
def test_close_restores_committed_pair_after_worker_exits(
    tmp_path, monkeypatch, time_machine, crashed_close_catalog, cutoff_first
):
    restarted = crashed_close_catalog
    assert restarted.registered_release_days(_DAY - timedelta(days=1)) == ()
    assert restarted.registered_release_days(_DAY) == (_DAY,)
    registrations = restarted.release_registrations(_DAY)
    stock = restarted.bind(scope_key=FULL_A_SHARE_HISTORY).version_id
    etf = restarted.bind(scope_key=CLOSE_ETF_HISTORY).version_id
    store = CloseSessionEvidence(tmp_path / "receipts")
    assert store.read(_DAY) is None
    container = Mock()
    container.get.return_value = restarted
    monkeypatch.setattr(close_session, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: store.root)
    monkeypatch.setattr(
        close_session, "read_close_margin", lambda *_: {"status": "calendar_missing"}
    )
    deadline = _NOW + timedelta(minutes=35)
    observed = deadline + timedelta(seconds=1)
    time_machine.move_to(observed, tick=False)
    verifier = Mock()
    verifier.verify.return_value = EodReadinessReport(_DAY, "open", observed, (), ())
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )
    publish = Mock(side_effect=AssertionError("recovery must use the committed pair"))
    monkeypatch.setattr(close_session, "publish_close_history", publish)
    monkeypatch.setattr(close_session, "_notify", Mock())
    monkeypatch.setattr(
        close_session,
        "_finish_factors",
        lambda receipt: receipt.model_copy(update={"factor_status": "not_configured"}),
    )

    context = _assert_registration_only_view(store, verifier, restarted)
    if cutoff_first:
        (cutoff_outcome,) = close_session.run_close_deadline(
            _DAY.isoformat(), morning=False
        )
        assert (
            cutoff_outcome["data_version_id"],
            cutoff_outcome["etf_data_version_id"],
        ) == (
            stock,
            etf,
        )
        assert store.read(_DAY) == ClosePublicationReceipt.model_validate(
            cutoff_outcome
        )

    recovered = ClosePublicationReceipt.model_validate(
        closed_a_share_history_flow.fn(_DAY.isoformat())
    )
    assert recovered.status == "published"
    assert (recovered.data_version_id, recovered.etf_data_version_id) == (stock, etf)
    assert recovered.published_at == recovered.etf_published_at == _NOW
    proofs = canonical_recovery.CloseReleaseVerifications(restarted, store.root)
    assert proofs.read_first(stock, FULL_A_SHARE_HISTORY).verified_at == observed
    assert proofs.read_first(etf, CLOSE_ETF_HISTORY).verified_at == observed
    close_session.run_close_deadline(_DAY.isoformat(), morning=False)
    (recorded_cutoff,) = store.read_cutoffs(_DAY)
    assert recorded_cutoff.status == (
        "open_at_check" if cutoff_first else "published_after_deadline"
    )

    time_machine.move_to(observed + timedelta(hours=1), tick=False)
    assert close_session.run_close_session(_DAY) == recovered
    assert store.read_cutoffs(_DAY) == [recorded_cutoff]
    assert proofs.read_first(stock, FULL_A_SHARE_HISTORY).verified_at == observed
    assert proofs.read_first(etf, CLOSE_ETF_HISTORY).verified_at == observed
    assert restarted.release_registrations(_DAY) == registrations
    view = close_session.read_close_session(_DAY, receipts=context)
    assert view.last_available_release is not None
    assert view.last_available_release.published_at == _NOW
    assert view.last_available_etf_release is not None
    assert view.last_available_etf_release.published_at == _NOW
    publish.assert_not_called()


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("single_scope", [True, False])
def test_close_cli_restores_committed_pair_after_worker_exits(
    tmp_path, monkeypatch, time_machine, crashed_close_catalog, single_scope
):
    canonical = crashed_close_catalog
    registrations = canonical.release_registrations(_DAY)
    stock = registrations[FULL_A_SHARE_HISTORY].version_id
    etf = registrations[CLOSE_ETF_HISTORY].version_id
    store = CloseSessionEvidence(tmp_path / "operations" / "close-session")
    proofs = canonical_recovery.CloseReleaseVerifications(canonical, store.root)
    assert store.read(_DAY) is None
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))

    observed = _NOW + timedelta(days=1)
    time_machine.move_to(observed, tick=False)
    with canonical.publication_batch():
        newer = _publish_fixture_scope(
            canonical, FULL_A_SHARE_HISTORY, "stock", 1, day=observed.date()
        )
    assert canonical.bind(scope_key=FULL_A_SHARE_HISTORY).version_id == newer != stock
    part = canonical.bind(etf).manifest.datasets["etf_daily"].files[0]
    path = canonical.root / "objects" / f"{part.sha256}.parquet"
    raw = path.read_bytes()
    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    if single_scope:
        stock_check = _verify_close_cli(FULL_A_SHARE_HISTORY, exit_code=0)
        assert stock_check["scope_issues"] == {}
        receipt = store.read(_DAY)
        assert receipt is not None
        assert receipt.scope_issues == {CLOSE_ETF_HISTORY: "VERSION_UNAVAILABLE"}
        assert receipt.etf_data_version_id == etf
        assert receipt.invalidated_at is None

    result = _verify_close_cli(exit_code=1)
    assert result["status"] == "partial"
    assert result["scope_issues"] == {CLOSE_ETF_HISTORY: "VERSION_UNAVAILABLE"}
    assert set(result["verified_at"]) == {FULL_A_SHARE_HISTORY}
    assert proofs.read_first(stock, FULL_A_SHARE_HISTORY).verified_at == observed
    with pytest.raises(ValueError, match="verification receipt missing"):
        proofs.read_first(etf, CLOSE_ETF_HISTORY)

    repaired_at = observed + timedelta(hours=1)
    time_machine.move_to(repaired_at, tick=False)
    path.write_bytes(raw)
    _verify_close_cli(CLOSE_ETF_HISTORY, exit_code=0)
    complete = store.read(_DAY)
    assert complete is not None
    assert complete.status == "published"
    assert (complete.data_version_id, complete.etf_data_version_id) == (stock, etf)
    assert complete.published_at == complete.etf_published_at == _NOW
    time_machine.move_to(repaired_at + timedelta(hours=1), tick=False)
    repeated = _verify_close_cli(exit_code=0)
    assert set(repeated["verified_at"]) == {
        FULL_A_SHARE_HISTORY,
        CLOSE_ETF_HISTORY,
    }
    assert store.read(_DAY) == complete
    assert proofs.read_first(stock, FULL_A_SHARE_HISTORY).verified_at == observed
    assert proofs.read_first(etf, CLOSE_ETF_HISTORY).verified_at == repaired_at
    assert canonical.release_registrations(_DAY) == registrations


def _verify_close_cli(scope: str | None = None, *, exit_code: int):
    args = ["ops", "verify-close-receipt", "--date", _DAY.isoformat()]
    if scope is not None:
        args.extend(("--scope", scope))
    result = CliRunner().invoke(cli_app, args)
    assert result.exit_code == exit_code, (result.output, result.exception)
    return orjson.loads(result.stdout)


def _assert_registration_only_view(store, verifier, restarted):
    context = Mock()
    context.root = store.root
    context.verifier = verifier
    context.verifications = canonical_recovery.CloseReleaseVerifications(
        restarted, store.root
    )
    context.margin.return_value = {"status": "missing"}
    unverified = close_session.read_close_session(_DAY, receipts=context)
    assert unverified.publication is not None
    assert unverified.publication.published_at == _NOW
    assert unverified.publication.invalidated_at is None
    assert unverified.scope_verified_at == {}
    assert unverified.last_available_release is None
    assert unverified.last_available_etf_release is None
    assert store.read(_DAY) is None

    return context
