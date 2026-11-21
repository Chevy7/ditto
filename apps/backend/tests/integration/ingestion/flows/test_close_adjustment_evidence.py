"""Drive the actual close task, retained artifacts and readiness API projection."""

from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import polars as pl
import pytest
import yaml
from ditto_application.processes.ingestion.advance_history import (
    CLOSE_ETF_HISTORY,
    PublishCloseHistory,
)
from ditto_application.processes.ingestion.eod_readiness import EodReadinessReport
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.processes.quality.adjustment_reconciliation import (
    AdjustmentReconciler,
)
from ditto_application.published_history import PublishedHistoryScope
from ditto_apps.jobs import close_session
from ditto_apps.jobs.tasks import dq_reconcile
from ditto_apps.models.close_session import (
    ClosePublicationReceipt,
    CloseReadinessResponse,
)
from ditto_apps.registry.contexts import canonical_recovery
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
from ditto_data.quality.engine import QualityEngine
from ditto_data.quality.spec import DatasetRules, DQSpec
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.sources.fuyao.client import date_to_ms
from ditto_platform.foundation import SQLiteClient, SQLitePool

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

    def retain(self, dataset: str, frame: pl.DataFrame, at: datetime) -> str:
        artifact = self.payloads.retain_payload(
            dataset_id=dataset, source="tushare", payload=frame
        )
        start, end = (
            min(frame["trade_date"]).isoformat(),
            max(frame["trade_date"]).isoformat(),
        )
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
        return self.complete(item)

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

    def complete(self, item: ProviderSnapshot) -> str:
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
            occurred_at=item.created_at,
            evidence_id=key,
        )
        return key


def _retain_dump(
    root: Path, rows: list[tuple[str, date, float]], at: datetime
) -> dict[str, object]:
    frame = pl.DataFrame(
        {
            "thscode": [item[0] for item in rows],
            "ex_date_ms": [date_to_ms(item[1]) for item in rows],
            "currency": ["CNY"] * len(rows),
            "dividend_per_share": [item[2] for item in rows],
            "per_share_bonus": [0.0] * len(rows),
            "allotment_ratio": [0.0] * len(rows),
            "allotment_price": [0.0] * len(rows),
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


@pytest.mark.integration
@pytest.mark.parametrize("damage", ["revoked", "corrupt"])
def test_close_rechecks_both_durable_releases_at_reentry_and_cutoff(
    tmp_path, monkeypatch, time_machine, damage
):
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

    def publish(scope_key, asset, iid):
        past = _DAY.replace(year=2025)
        frame = pl.DataFrame(
            {
                "instrument_id": [iid, iid],
                "trade_date": [past, _DAY],
                "source_snapshot_id": ["fixture", "fixture"],
                "knowledge_date": [past, _DAY],
            },
        )
        scope = PublishedHistoryScope(
            asset_class=asset,
            source="tushare",
            start=_DAY,
            end=_DAY,
            execution_start=_DAY,
            ticker_ids={},
            benchmark_ids={},
            members=(),
            sample_pool={},
            roster=[],
            membership_intervals=[],
            sources=[],
            status_coverage={},
            cash_dividends=(),
            share_conversions=(),
        )
        return canonical.publish(
            {
                name: CanonicalDataset(
                    frame, "trade_date", ("instrument_id", "trade_date")
                )
                for name in (
                    "calendar",
                    f"{asset}_daily",
                    f"{asset}_execution",
                    "fund_adj" if asset == "etf" else "adj_factor",
                )
            },
            PublicationInputs(
                source_observations=("fixture",),
                source_cutoff=_NOW,
                mapping_hash="a" * 64,
                rules_hash="b" * 64,
                code_hash="c" * 64,
                environment_hash="d" * 64,
                limitations=(),
                scope_key=scope_key,
                context=scope.model_dump(mode="json"),
            ),
        )

    with canonical.publication_batch():
        stock = publish(FULL_A_SHARE_HISTORY, "stock", 1)
        etf = publish(CLOSE_ETF_HISTORY, "etf", 2)
    store = close_session.CloseSessionEvidence(tmp_path)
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
