"""Real Parquet/SQLite publication, pinned reads and restart failure boundaries."""

import os
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from tempfile import TemporaryFile

import orjson
import polars as pl
import pytest
from ditto_data.catalog.workstation_baseline import BaselineObservation
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    CanonicalRead,
    PublicationInputs,
)


def _inputs():
    return PublicationInputs(
        source_observations=("snapshot:original",),
        source_cutoff=datetime(2026, 11, 17, tzinfo=UTC),
        mapping_hash="1" * 64,
        rules_hash="2" * 64,
        code_hash="3" * 64,
        environment_hash="4" * 64,
        limitations=("Historical local possession is not certified.",),
    )


def _dataset(value=10.0):
    return CanonicalDataset(
        frame=pl.DataFrame(
            {
                "instrument_id": [1, 1, 2],
                "trade_date": [date(2025, 12, 31), date(2026, 1, 5), date(2026, 1, 5)],
                "knowledge_date": [
                    date(2025, 12, 31),
                    date(2026, 1, 5),
                    date(2026, 1, 5),
                ],
                "source_snapshot_id": ["snapshot:original"] * 3,
                "close": [9.0, value, 20.0],
            }
        ),
        date_column="trade_date",
        key_columns=("instrument_id", "trade_date"),
    )


@pytest.mark.integration
def test_workstation_baseline_pins_independent_scopes_until_same_day(tmp_path):
    canonical = CanonicalDataService(tmp_path)

    def publish(scope_key, through, value):
        inputs = _inputs().model_copy(
            update={
                "scope_key": scope_key,
                "context": {"execution_start": "2025-12-31", "end": through},
            }
        )
        return canonical.publish({"quotes": _dataset(value)}, inputs)

    stock = publish("csi_a_share", "2026-01-05", 10.0)
    etf = publish("csi_etf_broad", "2026-01-05", 20.0)
    first = canonical.stage_workstation_baseline(
        {"csi_a_share": stock, "csi_etf_broad": etf}
    )
    assert canonical.workstation_baseline() is None
    canonical.activate_workstation_baseline(first.baseline_id, previous=None)

    stock_next = publish("csi_a_share", "2026-01-06", 100.0)
    assert canonical.bind(scope_key="csi_a_share").version_id == stock_next
    assert canonical.bind_workstation(scope_key="csi_a_share").version_id == stock
    with pytest.raises(ValueError, match="qualified canonical publication changed"):
        canonical.activate_workstation_baseline(
            first.baseline_id,
            previous=first.baseline_id,
            expected_versions={"csi_a_share": stock},
        )
    second = canonical.stage_workstation_baseline(
        {"csi_a_share": stock_next, "csi_etf_broad": etf}
    )
    canonical.activate_workstation_baseline(
        second.baseline_id, previous=first.baseline_id
    )
    restarted = CanonicalDataService(tmp_path)
    assert restarted.workstation_baseline() == second
    assert restarted.bind_workstation(scope_key="csi_a_share").version_id == stock_next
    assert second.select(("csi_a_share",)) == {"csi_a_share": stock_next}
    with pytest.raises(ValueError, match="same business date"):
        second.select(("csi_a_share", "csi_etf_broad"))
    with pytest.raises(ValueError, match="changed"):
        restarted.activate_workstation_baseline(
            first.baseline_id, previous=first.baseline_id
        )
    assert restarted.workstation_baseline() == second
    assert restarted.workstation_baseline(first.baseline_id) == first
    bound = restarted.bind(first.select(("csi_a_share",))["csi_a_share"])
    assert restarted.read(bound, "quotes")["close"].to_list() == [9.0, 10.0, 20.0]

    etf_next = publish("csi_etf_broad", "2026-01-06", 200.0)
    third = canonical.stage_workstation_baseline(
        {"csi_a_share": stock_next, "csi_etf_broad": etf_next}
    )
    canonical.activate_workstation_baseline(
        third.baseline_id, previous=second.baseline_id
    )
    assert third.select(("csi_a_share", "csi_etf_broad")) == {
        "csi_a_share": stock_next,
        "csi_etf_broad": etf_next,
    }
    etf_latest = publish("csi_etf_broad", "2026-01-07", 300.0)
    fourth = canonical.stage_workstation_baseline(
        {"csi_a_share": stock_next, "csi_etf_broad": etf_latest}
    )
    canonical.activate_workstation_baseline(
        fourth.baseline_id, previous=third.baseline_id
    )
    assert fourth.select(("csi_etf_broad",)) == {"csi_etf_broad": etf_latest}
    with pytest.raises(ValueError, match="same business date"):
        fourth.select(("csi_a_share", "csi_etf_broad"))


@pytest.mark.integration
def test_workstation_candidate_requires_its_own_supplementary_evidence(tmp_path):
    canonical = CanonicalDataService(tmp_path / "canonical")
    inputs = _inputs().model_copy(
        update={"context": {"execution_start": "2025-12-31", "end": "2026-01-05"}}
    )
    version = canonical.publish({"quotes": _dataset()}, inputs)
    metadata = tmp_path / "metadata/metadata.sqlite"
    metadata.parent.mkdir()
    with sqlite3.connect(metadata) as db:
        db.execute("CREATE TABLE provider_snapshots(snapshot_id TEXT PRIMARY KEY)")
    missing = BaselineObservation(
        dataset="global_index_daily",
        source="tushare",
        snapshot_id="snapshot:tushare:global_index_daily:sha256:" + "1" * 64,
        checksum="a" * 32,
        first=date(2026, 1, 5),
        through=date(2026, 1, 5),
        knowledge_cutoff=inputs.source_cutoff,
    )
    with pytest.raises(ValueError, match="scope"):
        canonical.stage_workstation_baseline(
            {"market": version},
            (missing.model_copy(update={"version_id": version}),),
        )
    candidate = canonical.stage_workstation_baseline({"market": version}, (missing,))
    with pytest.raises(ValueError, match="missing provider snapshot"):
        canonical.verify_baseline_observations(tmp_path, candidate)
    assert canonical.workstation_baseline() is None


@pytest.mark.integration
def test_manifest_identity_preserves_nested_json_and_rejects_tampering(tmp_path):
    service = CanonicalDataService(tmp_path)
    inputs = _inputs().model_copy(
        update={
            "source_cutoff": datetime(
                2026, 11, 17, tzinfo=timezone(timedelta(hours=8))
            ),
            "context": {"nested": {"数值": [True, 1, -0.0, 1e-13, None, 2**64 - 1]}},
        }
    )
    version = service.publish({"quotes": _dataset()}, inputs)
    bound = service.bind(version)
    legacy_bytes = orjson.dumps(
        orjson.loads(bound.manifest.model_dump_json(exclude_none=True)),
        option=orjson.OPT_SORT_KEYS,
    )
    assert (tmp_path / "versions" / f"{version}.json").read_bytes() == legacy_bytes
    service.verify_objects(bound)
    bound.manifest.inputs.context["nested"] = {
        "数值": [1, 1, -0.0, 1e-13, None, 2**64 - 1]
    }
    with pytest.raises(ValueError, match="manifest integrity"):
        service.read(bound, "quotes")


@pytest.mark.integration
@pytest.mark.parametrize("on_disk", [False, True])
def test_verified_scan_owns_each_partition_before_materialization(tmp_path, on_disk):
    scratch = tmp_path / "reader-temp" if on_disk else None
    service = CanonicalDataService(tmp_path, scan_directory=scratch)
    version = service.publish({"quotes": _dataset()}, _inputs())
    bound = service.bind(version)
    query = CanonicalRead(instrument_ids=(1,), columns=("trade_date", "close"))
    expected = service.read(bound, "quotes", query)
    scan = service.scan_verified(bound, "quotes", query)
    if scratch is not None:
        assert scratch.is_dir()
        assert not list(scratch.iterdir())
    part = bound.manifest.datasets["quotes"].files[-1]
    path = tmp_path / "objects" / f"{part.sha256}.parquet"
    path.write_bytes(b"x" * part.size)
    assert scan.collect().equals(expected)
    with pytest.raises(ValueError, match="integrity"):
        service.scan_verified(bound, "quotes", query)
    service.revoke(version, "withdrawn")
    with pytest.raises(ValueError, match="revoked"):
        service.scan_verified(bound, "quotes", query)


@pytest.mark.integration
def test_verified_scan_bounds_scratch_writes_and_reports_unusable_directory(
    tmp_path, monkeypatch
):
    scratch = tmp_path / "reader-temp"
    service = CanonicalDataService(tmp_path, scan_directory=scratch)
    bound = service.bind(service.publish({"quotes": _dataset()}, _inputs()))
    part = bound.manifest.datasets["quotes"].files[0]
    path = tmp_path / "objects" / f"{part.sha256}.parquet"
    inode = path.stat().st_ino
    fstat = os.fstat
    written = []

    def append_after_stat(fd):
        status = fstat(fd)
        if status.st_ino == inode:
            with path.open("ab") as stream:
                stream.write(b"x" * (part.size * 4))
        return status

    @contextmanager
    def tracked_tempfile(**kwargs):
        with TemporaryFile(**kwargs) as stream:
            try:
                yield stream
            finally:
                written.append(stream.seek(0, 2))

    monkeypatch.setattr(
        "ditto_data.services.canonical_data.TemporaryFile", tracked_tempfile
    )
    monkeypatch.setattr(os, "fstat", append_after_stat)
    with pytest.raises(ValueError, match="integrity"):
        service.scan_verified(bound, "quotes", CanonicalRead())
    assert written == [part.size]
    scratch.rmdir()
    scratch.touch()
    with pytest.raises(ValueError, match="scan directory"):
        service.scan_verified(bound, "quotes", CanonicalRead())


@pytest.mark.integration
def test_verified_scan_checks_the_bytes_written_to_private_storage(
    tmp_path, monkeypatch
):
    service = CanonicalDataService(tmp_path, scan_directory=tmp_path / "reader-temp")
    bound = service.bind(service.publish({"quotes": _dataset()}, _inputs()))

    @contextmanager
    def corrupt_tempfile(**kwargs):
        with TemporaryFile(**kwargs) as stream:
            write = stream.write
            stream.write = lambda chunk: write(bytes([chunk[0] ^ 1]) + chunk[1:])
            yield stream

    monkeypatch.setattr(
        "ditto_data.services.canonical_data.TemporaryFile", corrupt_tempfile
    )
    with pytest.raises(ValueError, match="integrity"):
        service.scan_verified(bound, "quotes", CanonicalRead())


@pytest.mark.integration
@pytest.mark.parametrize("invalid", ["bytes", "revoked"])
def test_unchanged_preparation_verifies_current_bytes_and_revocation(
    tmp_path, monkeypatch, invalid
):
    service = CanonicalDataService(tmp_path)
    inputs = _inputs().model_copy(update={"preparation_hash": "a" * 64})
    version = service.publish_from(lambda: ({"stock_daily": _dataset()}, inputs))
    service = CanonicalDataService(tmp_path)
    bound = service.find_prepared("market", "a" * 64)
    assert bound is not None
    assert bound.version_id == version
    assert service.find_prepared("market", "b" * 64) is None
    monkeypatch.setattr(
        service, "_write_dataset", lambda *_: pytest.fail("unchanged write")
    )
    assert service.publish_from(lambda: bound) == version
    if invalid == "bytes":
        part = bound.manifest.datasets["stock_daily"].files[0]
        (tmp_path / "objects" / f"{part.sha256}.parquet").write_bytes(b"damaged")
    else:
        service.revoke(version, "invalid source")
        # Different evidence can still be rebuilt after a revoked current version.
        assert service.find_prepared("market", "b" * 64) is None
    with pytest.raises(ValueError, match=r"integrity|revoked"):
        service.publish_from(lambda: bound)


@pytest.mark.integration
def test_unchanged_preparation_requires_registered_issuer_original(
    tmp_path, monkeypatch
):
    from ditto_data.services.cash_dividends import reviewed_nonholder_distributions

    rule = reviewed_nonholder_distributions()[0]
    notice = rule.issuer_notice
    assert notice
    inputs = _inputs().model_copy(
        update={
            "preparation_hash": "a" * 64,
            "source_observations": ("snapshot:original", notice.source_snapshot_id),
        }
    )
    service = CanonicalDataService(tmp_path)
    version = service.publish_from(lambda: ({"stock_daily": _dataset()}, inputs))
    prepared = service.find_prepared("market", "a" * 64)
    assert prepared is not None
    assert prepared.version_id == version
    monkeypatch.setattr("ditto_data.config.data_source.files", lambda _: tmp_path)
    with pytest.raises(ValueError, match="notice missing or checksum mismatch"):
        service.publish_from(lambda: prepared)


@pytest.mark.integration
def test_availability_rechecks_objects_and_revocation_after_warm_verification(tmp_path):
    service = CanonicalDataService(tmp_path)
    version = service.publish({"stock_daily": _dataset()}, _inputs())
    pinned = service.bind(version)
    objects = service.verify_objects(pinned)
    service.assert_archive_present(version, objects)
    CanonicalDataService(tmp_path).verify_objects(pinned)
    part = pinned.manifest.datasets["stock_daily"].files[-1]
    path = tmp_path / "objects" / f"{part.sha256}.parquet"
    original = path.read_bytes()
    before = path.stat()
    path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ValueError, match="integrity"):
        service.verify_objects(pinned)

    path.unlink()
    with pytest.raises(ValueError, match="archive member missing"):
        service.assert_archive_present(version, objects)
    with pytest.raises(ValueError, match="unable to read partition"):
        service.verify_objects(pinned)
    path.write_bytes(original)
    service.verify_objects(pinned)
    service.revoke(version, "revoked after warm verification")
    with pytest.raises(ValueError, match="revoked"):
        service.assert_archive_present(version, objects)
    with pytest.raises(ValueError, match="revoked"):
        service.verify_objects(pinned)


@pytest.mark.integration
def test_publication_restart_pinning_recovery_and_corruption(tmp_path, monkeypatch):
    # A first publication can crash after SQLite creates its file, before DDL.
    sqlite3.connect(tmp_path / "catalog.sqlite").close()
    service = CanonicalDataService(tmp_path)
    first = service.publish({"stock_daily": _dataset()}, _inputs())
    pinned = service.bind()
    assert pinned.version_id == first
    query = CanonicalRead(
        start=date(2026, 1, 1),
        end=date(2026, 1, 31),
        instrument_ids=(1,),
        columns=("instrument_id", "close"),
    )
    original = service.read(pinned, "stock_daily", query)
    assert original.to_dicts() == [{"instrument_id": 1, "close": 10.0}]
    assert service.publish({"stock_daily": _dataset()}, _inputs()) == first
    assert (
        service.publish(
            {"stock_daily": _dataset()},
            _inputs().model_copy(
                update={"source_cutoff": _inputs().source_cutoff + timedelta(days=1)}
            ),
        )
        == first
    )

    def build_under_lock():
        assert CanonicalDataService(tmp_path).bind().version_id == first
        with pytest.raises(ValueError, match="already in progress"):
            CanonicalDataService(tmp_path).publish(
                {"stock_daily": _dataset()}, _inputs()
            )
        return {"stock_daily": _dataset()}, _inputs()

    assert service.publish_from(build_under_lock) == first

    # A failure after immutable files exist must leave the completed pointer alone.
    register = service._register
    with monkeypatch.context() as patch:
        patch.setattr(
            service, "_register", lambda *_: (_ for _ in ()).throw(OSError("crash"))
        )
        with pytest.raises(OSError, match="crash"):
            service.publish({"stock_daily": _dataset(11.0)}, _inputs())
    assert CanonicalDataService(tmp_path).bind().version_id == first
    monkeypatch.setattr(service, "_register", register)
    second = service.publish({"stock_daily": _dataset(11.0)}, _inputs())
    restarted = CanonicalDataService(tmp_path)
    assert restarted.bind().version_id == second != first
    assert restarted.read(pinned, "stock_daily", query).equals(original)
    assert (
        restarted.read(restarted.bind(), "stock_daily", query)["close"].item() == 11.0
    )
    # The unchanged year is shared by content identity, not copied for every version.
    assert len(list((tmp_path / "objects").glob("*.parquet"))) == 3

    restarted.revoke(second, "wrong source revision")
    for version_id in (None, second):
        with pytest.raises(ValueError, match="revoked"):
            restarted.bind(version_id)
    with pytest.raises(ValueError, match="revoked"):
        restarted.assert_usable(second)
    # Revocation cannot be erased by repeating an otherwise identical publication.
    with pytest.raises(ValueError, match="revoked"):
        restarted.publish({"stock_daily": _dataset(11.0)}, _inputs())

    part = pinned.manifest.datasets["stock_daily"].files[-1]
    target = tmp_path / "objects" / f"{part.sha256}.parquet"
    payload = target.read_bytes()
    target.write_bytes(bytes([payload[0] ^ 1]) + payload[1:])
    with pytest.raises(ValueError, match="integrity"):
        CanonicalDataService(tmp_path).read(pinned, "stock_daily", query)
    # A caller's already materialized object is isolated from storage replacement.
    assert original["close"].item() == 10.0
    target.write_bytes(payload[:20])
    with pytest.raises(ValueError, match="integrity"):
        CanonicalDataService(tmp_path).read(pinned, "stock_daily", query)
    target.write_bytes(payload)
    (tmp_path / "versions" / f"{first}.json").unlink()
    with pytest.raises(ValueError, match="manifest"):
        restarted.bind(first)


@pytest.mark.integration
@pytest.mark.pit
def test_publication_preserves_future_revisions_and_rejects_bad_inputs(tmp_path):
    service = CanonicalDataService(tmp_path)
    dataset = _dataset()
    assert isinstance(dataset.frame, pl.DataFrame)
    future = dataset.frame.tail(1).with_columns(
        pl.lit(date(2026, 1, 6)).alias("knowledge_date"),
        pl.lit("snapshot:future").alias("source_snapshot_id"),
        pl.lit(999.0).alias("close"),
    )
    revisions = replace(
        dataset,
        frame=pl.concat([dataset.frame, future]),
        date_column="knowledge_date",
        key_columns=("instrument_id", "trade_date", "knowledge_date"),
    )
    inputs = _inputs().model_copy(
        update={"source_observations": ("snapshot:original", "snapshot:future")}
    )
    service.publish({"revisions": revisions}, inputs)
    binding = service.bind()
    before = service.read(
        binding, "revisions", CanonicalRead(end=date(2026, 1, 5), instrument_ids=(2,))
    )
    after = service.read(
        binding, "revisions", CanonicalRead(end=date(2026, 1, 6), instrument_ids=(2,))
    )
    assert before["close"].to_list() == [20.0]
    assert after["close"].to_list() == [20.0, 999.0]
    for bad in (
        replace(dataset, frame=pl.concat([dataset.frame, dataset.frame])),
        replace(
            dataset,
            frame=dataset.frame.with_columns(pl.lit(None).alias("knowledge_date")),
        ),
        replace(
            dataset,
            frame=dataset.frame.with_columns(
                pl.lit("absent").alias("source_snapshot_id")
            ),
        ),
    ):
        with pytest.raises(ValueError):
            service.publish({"stock_daily": bad}, _inputs())
    assert service.bind().version_id == binding.version_id


def test_orphan_cleanup_excludes_publishers_and_keeps_registered_versions(
    tmp_path, monkeypatch
):
    service = CanonicalDataService(tmp_path)
    original = service.publish({"stock_daily": _dataset()}, _inputs())
    with monkeypatch.context() as patch:
        patch.setattr(
            service, "_register", lambda *_: (_ for _ in ()).throw(OSError("crash"))
        )
        with pytest.raises(OSError, match="crash"):
            service.publish({"stock_daily": _dataset(11)}, _inputs())
    staged = tmp_path / "staging" / "tmp12345678"
    staged.mkdir()
    (staged / "partial").write_bytes(b"unpublished")
    unknown = tmp_path / "objects" / "user-notes.txt"
    unknown.write_text("keep")
    orphans = service.prune_orphans()
    assert len(orphans) == 3
    assert all((tmp_path / name).exists() for name in orphans)
    with service.maintenance(), pytest.raises(ValueError, match="already in progress"):
        service.prune_orphans(apply=True)
    assert service.prune_orphans(apply=True) == orphans
    assert all(not (tmp_path / name).exists() for name in orphans)
    assert unknown.read_text() == "keep"
    assert service.bind().version_id == original
    assert service.read(service.bind(), "stock_daily").equals(
        _dataset().frame.lazy().collect()
    )
    corrected = service.publish({"stock_daily": _dataset(11)}, _inputs())
    service.revoke(original, "superseded source")
    assert service.prune_orphans() == ()
    service.revoke(corrected, "known bad current version")
    assert service.inspect_current() == {"market": corrected}
    with pytest.raises(ValueError, match="revoked"):
        service.bind()


@pytest.mark.parametrize("damage", ["manifest", "pointer"])
def test_orphan_cleanup_refuses_damaged_current_before_removing_files(tmp_path, damage):
    service = CanonicalDataService(tmp_path)
    identity = service.publish({"stock_daily": _dataset()}, _inputs())
    orphan = tmp_path / "objects" / ("f" * 64 + ".parquet")
    orphan.write_bytes(b"unregistered")
    if damage == "manifest":
        (tmp_path / "versions" / f"{identity}.json").unlink()
    else:
        with sqlite3.connect(tmp_path / "catalog.sqlite") as connection:
            connection.execute("DELETE FROM versions")
    with pytest.raises(ValueError):
        service.prune_orphans(apply=True)
    assert orphan.exists()


def test_verified_materialized_read_is_isolated_and_revocation_still_applies(tmp_path):
    service = CanonicalDataService(tmp_path)
    first = service.publish({"stock_daily": _dataset()}, _inputs())
    bound = service.bind(first)
    query = CanonicalRead(start=date(2026, 1, 1), instrument_ids=(1,))
    expected = service.read(bound, "stock_daily", query)
    changed = service.read(bound, "stock_daily", query)
    changed.replace_column(
        changed.get_column_index("close"), pl.Series("close", [999.0])
    )
    changed.drop_in_place("knowledge_date")
    assert service.read(bound, "stock_daily", query).equals(expected)
    second = service.publish({"stock_daily": _dataset(11.0)}, _inputs())
    assert (
        service.read(service.bind(second), "stock_daily", query)["close"].item() == 11
    )
    assert service.read(bound, "stock_daily", query).equals(expected)

    # The cache owns decoded buffers: it cannot be a lazy scan or a file handle.
    part = bound.manifest.datasets["stock_daily"].files[-1]
    (tmp_path / "objects" / f"{part.sha256}.parquet").write_bytes(b"damaged")
    assert service.read(bound, "stock_daily", query).equals(expected)
    with pytest.raises(ValueError, match="integrity"):
        CanonicalDataService(tmp_path).read(bound, "stock_daily", query)
    with pytest.raises(ValueError, match="integrity"):
        service.read(bound, "stock_daily", replace(query, instrument_ids=(2,)))
    service.revoke(first, "incorrect input")
    with pytest.raises(ValueError, match="revoked"):
        service.read(bound, "stock_daily", query)


def test_materialized_read_reuse_obeys_the_byte_budget(tmp_path):
    service = CanonicalDataService(tmp_path, cache_max_bytes=8)
    bound = service.bind(service.publish({"stock_daily": _dataset()}, _inputs()))
    first = CanonicalRead(
        start=date(2026, 1, 1), instrument_ids=(1,), columns=("close",)
    )
    second = replace(first, instrument_ids=(2,))
    assert service.read(bound, "stock_daily", first)["close"].item() == 10
    assert service.read(bound, "stock_daily", second)["close"].item() == 20
    part = bound.manifest.datasets["stock_daily"].files[-1]
    (tmp_path / "objects" / f"{part.sha256}.parquet").write_bytes(b"damaged")
    assert service.read(bound, "stock_daily", second)["close"].item() == 20
    with pytest.raises(ValueError, match="integrity"):
        service.read(bound, "stock_daily", first)


@pytest.mark.parametrize("budget", [0, 7])
def test_disabled_or_oversize_materialization_is_not_retained(tmp_path, budget):
    service = CanonicalDataService(tmp_path, cache_max_bytes=budget)
    bound = service.bind(service.publish({"stock_daily": _dataset()}, _inputs()))
    query = CanonicalRead(
        start=date(2026, 1, 1), instrument_ids=(1,), columns=("close",)
    )
    assert service.read(bound, "stock_daily", query)["close"].item() == 10
    part = bound.manifest.datasets["stock_daily"].files[-1]
    (tmp_path / "objects" / f"{part.sha256}.parquet").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="integrity"):
        service.read(bound, "stock_daily", query)


def test_concurrent_materializations_keep_independent_returns(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    service = CanonicalDataService(tmp_path, cache_max_bytes=8)
    bound = service.bind(service.publish({"stock_daily": _dataset()}, _inputs()))
    query = CanonicalRead(
        start=date(2026, 1, 1), instrument_ids=(1,), columns=("close",)
    )
    barrier = Barrier(4)
    read_file = service._read_file

    def simultaneous_miss(definition, part, scan_directory):
        scan = read_file(definition, part, scan_directory)
        barrier.wait(timeout=5)
        return scan

    with monkeypatch.context() as patch:
        patch.setattr(service, "_read_file", simultaneous_miss)
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(
                executor.map(
                    lambda _: service.read(bound, "stock_daily", query), range(4)
                )
            )
    results[0].replace_column(0, pl.Series("close", [999.0]))
    assert all(frame["close"].item() == 10 for frame in results[1:])
    part = bound.manifest.datasets["stock_daily"].files[-1]
    (tmp_path / "objects" / f"{part.sha256}.parquet").write_bytes(b"damaged")
    assert service.read(bound, "stock_daily", query)["close"].item() == 10


def test_changed_year_only_reencodes_affected_parquet_and_matches_clean_build(
    tmp_path, monkeypatch
):
    service = CanonicalDataService(tmp_path / "incremental")
    inputs = _inputs()
    first = service.publish({"bars": _dataset()}, inputs)
    changed = {"bars": _dataset(11.0)}
    clean = CanonicalDataService(tmp_path / "clean")
    expected = clean.publish(changed, inputs)
    writes = []
    original = pl.DataFrame.write_parquet

    def write(frame, *args, **kwargs):
        if kwargs.get("compression") == "zstd":
            writes.append(frame["trade_date"].dt.year().unique().item())
        return original(frame, *args, **kwargs)

    monkeypatch.setattr(pl.DataFrame, "write_parquet", write)
    actual = service.publish(changed, inputs)
    assert actual == expected
    assert writes == [2026]
    before = service.bind(first).manifest.datasets["bars"].files
    after = service.bind(actual).manifest.datasets["bars"].files
    assert before[0] == after[0]
    assert before[1].sha256 != after[1].sha256
    # Removing a whole year must drop it from the new manifest.
    bars = _dataset(11.0)
    shortened = replace(
        bars, frame=bars.frame.filter(pl.col("trade_date").dt.year() == 2026)
    )
    writes.clear()
    clipped = service.publish({"bars": shortened}, inputs)
    assert writes == []
    assert service.bind(clipped).manifest.datasets["bars"].files == (after[1],)
    # A logical match cannot bless a damaged immutable object.
    (service.root / "objects" / f"{after[1].sha256}.parquet").write_bytes(b"broken")
    with pytest.raises(ValueError, match="integrity"):
        service.publish({"bars": shortened}, inputs)


def test_restricted_valuation_requires_explicit_historical_binding(tmp_path):
    service = CanonicalDataService(tmp_path)
    datasets = {"stock_daily": _dataset()}
    ordinary = service.publish(datasets, _inputs())
    restricted = service.publish(
        datasets,
        _inputs().model_copy(update={"scope_key": "restricted-valuation.market"}),
    )
    assert service.bind(scope_key="market").version_id == ordinary
    with pytest.raises(ValueError, match="restricted historical valuation"):
        service.bind(restricted)
    with pytest.raises(ValueError, match="restricted historical valuation"):
        service.bind(scope_key="restricted-valuation.market")
    bound = service.bind(restricted, scope_key="market", historical_valuation=True)
    assert service.read(bound, "stock_daily").height == 3
    assert [
        item.version_id
        for item in service.iter_usable_publications(
            "market", historical_valuation=False
        )
    ] == [ordinary]
    assert [
        item.version_id
        for item in service.iter_usable_publications(
            "market", historical_valuation=True, exclude=ordinary
        )
    ] == [restricted]
    with pytest.raises(ValueError, match="different scope"):
        service.bind(restricted, scope_key="other", historical_valuation=True)
    service.revoke(restricted, "withdrawn")
    assert (
        list(
            service.iter_usable_publications(
                "market", historical_valuation=True, exclude=ordinary
            )
        )
        == []
    )
    with pytest.raises(ValueError, match="withdrawn"):
        service.bind(restricted, scope_key="market", historical_valuation=True)


def test_year_partitioning_rejects_duplicates_across_years_without_date_in_key(
    tmp_path,
):
    service = CanonicalDataService(tmp_path)
    bars = _dataset()
    with pytest.raises(ValueError, match="duplicate keys"):
        service.publish(
            {
                "quotes": replace(
                    bars, frame=bars.frame.lazy(), key_columns=("instrument_id",)
                )
            },
            _inputs(),
        )


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "unknown_filing",
        "wrong_security",
        "decision_day",
        "before_receipt",
        "unregistered_end",
    ],
)
def test_issuer_only_execution_status_requires_registered_dated_originals(
    tmp_path, monkeypatch, fault
):
    import ditto_data.services.canonical_data as canonical

    prefix = "cninfo:issuer-disclosure:sha256:"
    opening = (
        prefix + "7530172c06a0212470c5d0e973daabbe847c88b562ad1222dd36e4eea44396b2"
    )
    ending = prefix + "c6759a86f37a4a80a89bcca566b8ac82ca10f802d0acfb91f12f5efb209465d2"
    reference = prefix + "0" * 64 if fault == "unknown_filing" else opening
    day = date(2019, 5, 13 if fault == "decision_day" else 14)
    data = _dataset()
    data = replace(
        data,
        frame=data.frame.head(1).with_columns(
            pl.lit(day).alias("trade_date"),
            pl.lit(1000001 if fault == "wrong_security" else 1000410).alias(
                "instrument_id"
            ),
            pl.lit(reference).alias("status_source_snapshot_id"),
        ),
    )
    inputs = _inputs().model_copy(
        update={
            "source_observations": ("snapshot:original", reference)
            if fault == "unregistered_end"
            else ("snapshot:original", reference, ending),
            "source_cutoff": datetime(
                2026, 11, 17 if fault == "before_receipt" else 19, tzinfo=UTC
            ),
            "context": {"issuer_suspension_end_notices": {reference: [ending]}},
        }
    )
    service = CanonicalDataService(tmp_path / "canonical")
    if not fault:
        version = service.publish({"stock_execution": data}, inputs)
        bound = service.bind(version)
        assert service.inspect_current(evidence_root=tmp_path) == {
            inputs.scope_key: version
        }
        from ditto_data.services import issuer_suspensions

        verify = issuer_suspensions.verify_issuer_notice

        def missing_end(digest):
            if ending.endswith(digest):
                raise ValueError("missing issuer original")
            verify(digest)

        monkeypatch.setattr(issuer_suspensions, "verify_issuer_notice", missing_end)
        with pytest.raises(ValueError, match="missing issuer original"):
            service.publish_from(lambda: bound)
        return
    with pytest.raises(ValueError, match="issuer status"):
        service.publish({"stock_execution": data}, inputs)
    # A pre-validation publication also has to pass the current restore gate.
    with monkeypatch.context() as old:
        old.setattr(canonical, "_verify_issuer_status_inputs", lambda *_: None)
        old_version = service.publish({"stock_execution": data}, inputs)
    with pytest.raises(ValueError, match="issuer status"):
        service.inspect_current(evidence_root=tmp_path)
    # Switching current preserves the explicit old version's own cutoff and obligations.
    service.publish({"stock_execution": _dataset()}, _inputs())
    assert service.inspect_current(evidence_root=tmp_path)
    bound = service.bind(old_version)
    for read in (service.read, service.scan_verified):
        with pytest.raises(ValueError, match="issuer status"):
            read(bound, "stock_execution", CanonicalRead(columns=("close",)))


@pytest.mark.integration
@pytest.mark.parametrize("fail", [False, True])
def test_publication_batch_qualifies_new_ids_before_either_pointer_is_public(
    tmp_path, fail
):
    service = CanonicalDataService(tmp_path)
    observer = CanonicalDataService(tmp_path)
    scopes = ("stock_scope", "etf_scope")
    day = date(2026, 11, 19)
    inputs = {
        scope: _inputs().model_copy(
            update={
                "scope_key": scope,
                "context": {"execution_start": "2025-12-31", "end": "2026-01-05"},
            }
        )
        for scope in scopes
    }
    previous = {
        scope: service.publish({"quotes": _dataset()}, inputs[scope])
        for scope in scopes
    }
    previous_baseline = service.stage_workstation_baseline(previous)
    service.activate_workstation_baseline(previous_baseline.baseline_id, previous=None)

    def prepare_and_verify():
        with service.publication_batch():
            candidate = {
                scope: service.publish({"quotes": _dataset(42.0)}, inputs[scope])
                for scope in scopes
            }
            for scope, version_id in candidate.items():
                assert service.bind(scope_key=scope).version_id == version_id
                assert observer.bind(scope_key=scope).version_id == previous[scope]
                with pytest.raises(ValueError, match="not completed"):
                    observer.bind(version_id)
            registration = service.register_release(day, candidate, previous)
            assert {
                scope: entry.version_id for scope, entry in registration.items()
            } == candidate
            assert observer.release_registrations(day) == {}
            candidate_baseline = service.stage_workstation_baseline(candidate)
            service.activate_workstation_baseline(
                candidate_baseline.baseline_id,
                previous=previous_baseline.baseline_id,
                expected_versions=candidate,
            )
            assert observer.workstation_baseline() == previous_baseline
            if fail:
                raise ValueError("batch interrupted before commit")
            return candidate

    if fail:
        with pytest.raises(ValueError, match="batch interrupted"):
            prepare_and_verify()
        expected = previous
    else:
        expected = prepare_and_verify()
    assert {
        scope: observer.bind(scope_key=scope).version_id for scope in scopes
    } == expected
    assert {
        scope: entry.version_id
        for scope, entry in observer.release_registrations(day).items()
    } == ({} if fail else expected)
    active = observer.workstation_baseline()
    assert active is not None
    assert active.select(scopes) == expected
