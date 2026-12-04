"""Immutable provider payload artifact tests."""

import os
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore


def _payload(*, include_future: bool = False) -> pl.DataFrame:
    rows = {
        "trade_date": ["2026-08-28"],
        "source_ticker": ["000001.SZ"],
        "close": [10.5],
    }
    if include_future:
        rows = {
            "trade_date": ["2026-08-28", "2026-08-31"],
            "source_ticker": ["000001.SZ", "000001.SZ"],
            "close": [10.5, 11.0],
        }
    return pl.DataFrame(rows)


@pytest.mark.unit
@pytest.mark.pit
def test_provider_payload_is_content_addressed_and_future_safe(
    tmp_path: Path,
) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)
    original = store.retain_payload(
        dataset_id="stock_daily",
        source="tushare",
        payload=_payload(),
    )
    replay = store.retain_payload(
        dataset_id="stock_daily",
        source="tushare",
        payload=_payload(),
    )
    revised = store.retain_payload(
        dataset_id="stock_daily",
        source="tushare",
        payload=_payload(include_future=True),
    )

    assert replay == original
    assert revised.uri != original.uri
    assert revised.checksum != original.checksum
    assert store.read_payload(original).to_dicts() == _payload().to_dicts()
    assert (
        store.read_payload(revised).to_dicts()
        == _payload(include_future=True).to_dicts()
    )


@pytest.mark.pit
@pytest.mark.parametrize("dataset_id", ["commodity_daily", "fx_daily"])
def test_reads_pre_sort_artifacts_without_changing_new_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dataset_id: str
) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)
    frame = pl.DataFrame(
        {
            "trade_date": ["2026-10-27", "2026-10-26"],
            "instrument_id": [1, 1],
            "close": [12, 10],
        }
    )
    with monkeypatch.context() as old:
        old.setattr(
            "ditto_data.catalog.provider_payload.dataset_sort_keys", lambda _: ()
        )
        legacy = store.retain_payload(
            dataset_id=dataset_id, source="tushare", payload=frame
        )

    assert store.read_payload(legacy).equals(frame)
    with pytest.raises(ValueError, match="row count drifted"):
        store.read_payload(replace(legacy, row_count=1))

    current = store.retain_payload(
        dataset_id=dataset_id, source="tushare", payload=frame
    )
    assert current.checksum != legacy.checksum
    assert current == store.retain_payload(
        dataset_id=dataset_id, source="tushare", payload=frame.reverse()
    )

    path = tmp_path / legacy.uri
    frame.cast({"close": pl.Int32}).write_parquet(path)
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        store.read_payload(legacy)

    frame.with_columns((pl.col("close") + 1).alias("close")).write_parquet(path)
    with pytest.raises(ValueError, match="checksum or row count drifted"):
        store.read_payload(legacy)


@pytest.mark.unit
@pytest.mark.pit
def test_close_health_payload_checks_changes_after_cache_hit(tmp_path: Path) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)
    reader = store.close_health_reader()
    artifact = store.retain_payload(
        dataset_id="stock_daily", source="tushare", payload=_payload()
    )
    assert reader.read_payload(artifact).equals(_payload())
    assert reader.read_payload(artifact).equals(_payload())
    path = tmp_path / artifact.uri
    schema = path.with_name(f"{path.name}.schema")
    schema_bytes = schema.read_bytes()
    schema.unlink()
    with pytest.raises(FileNotFoundError):
        reader.read_payload(artifact)
    schema.write_bytes(schema_bytes)
    assert reader.read_payload(artifact).equals(_payload())

    original = path.read_bytes()
    before = path.stat()
    path.write_bytes(original[:-1] + b"x")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ValueError, match="immutable provider payload"):
        reader.read_payload(artifact)


@pytest.mark.pit
def test_filtered_payload_rejects_drift_outside_requested_rows(tmp_path: Path) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)
    frame = _payload(include_future=True)
    artifact = store.retain_payload(
        dataset_id="stock_daily", source="tushare", payload=frame
    )
    selected = pl.col("trade_date") == "2026-08-28"
    assert store.read_filtered_payload(artifact, selected).equals(_payload())
    assert store.read_filtered_payload(artifact, selected).equals(_payload())

    path = tmp_path / artifact.uri
    dates = path.stat()
    frame.with_columns(
        pl.when(selected).then(pl.col("close")).otherwise(999.0).alias("close")
    ).write_parquet(path)
    os.utime(path, ns=(dates.st_atime_ns, dates.st_mtime_ns))
    with pytest.raises(ValueError, match="checksum or row count drifted"):
        store.read_filtered_payload(artifact, selected)


@pytest.mark.unit
@pytest.mark.pit
def test_provider_payload_rejects_tampered_content(tmp_path: Path) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)
    artifact = store.retain_payload(
        dataset_id="stock_daily",
        source="tushare",
        payload=_payload(),
    )
    (tmp_path / artifact.uri).write_bytes(b"not parquet")

    with pytest.raises(ValueError, match="immutable provider payload"):
        store.retain_payload(
            dataset_id="stock_daily",
            source="tushare",
            payload=_payload(),
        )


@pytest.mark.unit
def test_provider_payload_rejects_unsafe_identity(tmp_path: Path) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)

    with pytest.raises(ValueError, match="dataset_id"):
        store.retain_payload(
            dataset_id="../stock_daily",
            source="tushare",
            payload=_payload(),
        )


@pytest.mark.unit
@pytest.mark.pit
def test_same_values_with_different_schema_cannot_reuse_artifact(
    tmp_path: Path,
) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)
    int32 = pl.DataFrame(
        {"instrument_id": [1], "close": pl.Series("close", [10], pl.Int32)}
    )
    int64 = int32.cast({"close": pl.Int64})

    first = store.retain_payload(
        dataset_id="stock_daily", source="tushare", payload=int32
    )

    assert int64["close"].dtype != int32["close"].dtype
    assert int64["close"].to_list() == int32["close"].to_list()
    with pytest.raises(ValueError, match="collides across schemas"):
        store.retain_payload(dataset_id="stock_daily", source="tushare", payload=int64)
    assert store.read_payload(first).schema == int32.schema


@pytest.mark.unit
@pytest.mark.pit
def test_publishing_race_keeps_one_schema_per_checksum(tmp_path: Path) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)
    int32 = pl.DataFrame(
        {"instrument_id": [1], "close": pl.Series("close", [10], pl.Int32)}
    )
    int64 = int32.cast({"close": pl.Int64})

    first = store.retain_payload(
        dataset_id="stock_daily", source="tushare", payload=int32
    )
    # The racer starts while nothing is published for this checksum yet.
    (tmp_path / first.uri).unlink()

    original_write = pl.DataFrame.write_parquet

    def delayed_write(frame, target, *args, **kwargs):
        original_write(frame, target, *args, **kwargs)
        if str(target).endswith(".tmp") and frame.schema == int64.schema:
            # The racing winner publishes its schema while the loser is
            # between its own temp write and publication.
            store.retain_payload(
                dataset_id="stock_daily", source="tushare", payload=int32
            )

    # 竞态注入：monkeypatch 类方法（测试专用边界），单点放宽以通过类型检查。
    cast("Any", pl.DataFrame).write_parquet = delayed_write
    try:
        with pytest.raises(ValueError, match="collides across schemas"):
            store.retain_payload(
                dataset_id="stock_daily", source="tushare", payload=int64
            )
    finally:
        pl.DataFrame.write_parquet = original_write

    assert store.read_payload(first).schema == int32.schema


@pytest.mark.unit
@pytest.mark.pit
def test_read_refuses_swapped_physical_schema_and_missing_fingerprint(
    tmp_path: Path,
) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)
    int32 = pl.DataFrame(
        {"instrument_id": [1], "close": pl.Series("close", [10], pl.Int32)}
    )
    artifact = store.retain_payload(
        dataset_id="stock_daily", source="tushare", payload=int32
    )
    path = tmp_path / artifact.uri

    # A crashed pre-guard racer could leave same-value, different-dtype bytes.
    int32.cast({"close": pl.Int64}).write_parquet(path)
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        store.read_payload(artifact)

    int32.write_parquet(path)
    path.with_name(f"{path.name}.schema").unlink()
    with pytest.raises(ValueError, match="fingerprint is missing"):
        store.read_payload(artifact)

    retrained = store.retain_payload(
        dataset_id="stock_daily", source="tushare", payload=int32
    )
    assert store.read_payload(retrained).schema == int32.schema


@pytest.mark.unit
@pytest.mark.pit
def test_read_refuses_reordered_columns(tmp_path: Path) -> None:
    store = FilesystemProviderPayloadStore(tmp_path)
    frame = pl.DataFrame({"instrument_id": [1], "close": [10.5]})
    artifact = store.retain_payload(
        dataset_id="stock_daily", source="tushare", payload=frame
    )
    path = tmp_path / artifact.uri

    reordered = frame.select(reversed(frame.columns))
    reordered.write_parquet(path)

    with pytest.raises(ValueError, match="fingerprint mismatch"):
        store.read_payload(artifact)


@pytest.mark.unit
@pytest.mark.pit
def test_zero_row_schema_drift_is_tolerated_not_fatal(tmp_path: Path) -> None:
    """零行工件 schema 分歧容忍（票 local-021）：mapping 演进不砖死重采.

    空帧校验和退化为常量，同数据集全部零行载荷共享一个身份；首见 schema
    工件保留不动，新 schema 空帧按同身份返回且不抛
    ``collides across schemas``。非空值分歧不在此容忍（见上 int32/int64 用例）。
    """
    store = FilesystemProviderPayloadStore(tmp_path)
    old_schema = pl.DataFrame(schema={"instrument_id": pl.Int64, "close": pl.String})
    new_schema = pl.DataFrame(schema={"instrument_id": pl.Int64, "close": pl.Float64})

    first = store.retain_payload(
        dataset_id="etf_dividend", source="tushare", payload=old_schema
    )
    again = store.retain_payload(
        dataset_id="etf_dividend", source="tushare", payload=new_schema
    )

    assert again.checksum == first.checksum
    assert again.uri == first.uri
    assert store.read_payload(first).schema == old_schema.schema


@pytest.mark.unit
@pytest.mark.pit
def test_zero_row_schema_drift_race_keeps_first_published_schema(
    tmp_path: Path,
) -> None:
    """零行竞态同样容忍：先发布者保住物理 schema，后到者按同身份返回."""
    store = FilesystemProviderPayloadStore(tmp_path)
    old_schema = pl.DataFrame(schema={"instrument_id": pl.Int64, "close": pl.String})
    new_schema = pl.DataFrame(schema={"instrument_id": pl.Int64, "close": pl.Float64})

    first = store.retain_payload(
        dataset_id="etf_dividend", source="tushare", payload=old_schema
    )
    (tmp_path / first.uri).unlink()
    path = tmp_path / first.uri
    path.with_name(f"{path.name}.schema").unlink(missing_ok=True)

    original_write = pl.DataFrame.write_parquet

    def delayed_write(frame, target, *args, **kwargs):
        original_write(frame, target, *args, **kwargs)
        if str(target).endswith(".tmp") and frame.schema == new_schema.schema:
            store.retain_payload(
                dataset_id="etf_dividend", source="tushare", payload=old_schema
            )

    cast("Any", pl.DataFrame).write_parquet = delayed_write
    try:
        loser = store.retain_payload(
            dataset_id="etf_dividend", source="tushare", payload=new_schema
        )
    finally:
        pl.DataFrame.write_parquet = original_write

    assert loser.checksum == first.checksum
    assert store.read_payload(first).schema == old_schema.schema


@pytest.mark.unit
@pytest.mark.pit
def test_trusted_fingerprint_pin_survives_artifact_republication(
    tmp_path: Path,
) -> None:
    from ditto_data.catalog.provider_payload import schema_fingerprint

    store = FilesystemProviderPayloadStore(tmp_path)
    int32 = pl.DataFrame(
        {"instrument_id": [1], "close": pl.Series("close", [10], pl.Int32)}
    )
    original = store.retain_payload(
        dataset_id="stock_daily", source="tushare", payload=int32
    )
    pinned = replace(original, schema_fingerprint=schema_fingerprint(int32))
    path = tmp_path / original.uri

    # Cleanup or partial restore removes the artifact and its sidecar.
    path.unlink()
    path.with_name(f"{path.name}.schema").unlink()

    # A different schema version with identical values republishes the URI.
    int64 = int32.cast({"close": pl.Int64})
    store.retain_payload(dataset_id="stock_daily", source="tushare", payload=int64)

    with pytest.raises(ValueError, match="fingerprint mismatch"):
        store.read_payload(pinned)


@pytest.mark.unit
@pytest.mark.pit
def test_tolerated_artifact_pin_survives_snapshot_read(tmp_path: Path) -> None:
    """对抗轴 F1（票 local-021）：容忍返回的身份带物理 schema 指纹.

    快照侧按返回身份的 fingerprint 钉证据行；若不按物理留存 schema
    标注，读取必在 read_payload 上撕裂（新钉指纹 vs 旧字节）。
    """
    from dataclasses import replace as dc_replace

    from ditto_data.catalog.provider_payload import schema_fingerprint

    store = FilesystemProviderPayloadStore(tmp_path)
    old_schema = pl.DataFrame(schema={"instrument_id": pl.Int64, "close": pl.String})
    new_schema = pl.DataFrame(schema={"instrument_id": pl.Int64, "close": pl.Float64})

    store.retain_payload(
        dataset_id="etf_dividend", source="tushare", payload=old_schema
    )
    tolerated = store.retain_payload(
        dataset_id="etf_dividend", source="tushare", payload=new_schema
    )

    assert tolerated.schema_fingerprint == schema_fingerprint(old_schema)
    # 快照按返回身份钉指纹后（snapshot_reader 的读回形态）必须可读。
    pinned = dc_replace(tolerated, schema_fingerprint=tolerated.schema_fingerprint)
    assert store.read_payload(pinned).schema == old_schema.schema


@pytest.mark.unit
@pytest.mark.pit
def test_tolerated_artifact_heals_missing_sidecar(tmp_path: Path) -> None:
    """对抗轴 F2（票 local-021）：容忍路径也补发 sidecar，不留永久缺档."""
    store = FilesystemProviderPayloadStore(tmp_path)
    old_schema = pl.DataFrame(schema={"instrument_id": pl.Int64, "close": pl.String})
    new_schema = pl.DataFrame(schema={"instrument_id": pl.Int64, "close": pl.Float64})

    first = store.retain_payload(
        dataset_id="etf_dividend", source="tushare", payload=old_schema
    )
    path = tmp_path / first.uri
    path.with_name(f"{path.name}.schema").unlink()

    tolerated = store.retain_payload(
        dataset_id="etf_dividend", source="tushare", payload=new_schema
    )
    assert path.with_name(f"{path.name}.schema").exists()
    assert store.read_payload(tolerated).schema == old_schema.schema
