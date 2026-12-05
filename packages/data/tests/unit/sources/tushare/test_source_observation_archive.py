"""The actual HTTP -> adapter path retains business fields before normalization."""

import httpx
import orjson
import pytest
from ditto_data.catalog.source_observation import (
    SourceObservationArchive,
    source_observation_ids,
    source_observation_scope,
)
from ditto_data.config import DataSourceSettings
from ditto_data.sources.tushare.adapters.stock import StockTushareAdapter
from ditto_data.sources.tushare.client import TushareClient


def test_official_document_keeps_its_source_and_bytes(tmp_path):
    archive = SourceObservationArchive(tmp_path, source="cninfo")
    document: dict[str, object] = {"encoding": "base64", "content": "JVBERi0xLjc="}
    with source_observation_scope():
        observation = archive.retain(
            api_name="issuer_filing",
            fields="",
            parameters={"announcement_id": "20240705001"},
            data=document,
        )
        assert source_observation_ids() == (observation,)
    record, body = SourceObservationArchive(tmp_path).read(observation)
    assert record["source"] == "cninfo"
    assert body == document


def test_raw_response_survives_lossy_transform_and_repeated_acquisition(tmp_path):
    archive = SourceObservationArchive(tmp_path)
    payload = {
        "code": 0,
        "msg": "",
        "data": {
            "fields": [
                "ts_code",
                "symbol",
                "name",
                "exchange",
                "list_date",
                "delist_date",
                "list_status",
                "vendor_annotation",
            ],
            "items": [
                [
                    "000001.SZ",
                    "000001",
                    "平安银行",
                    "SZSE",
                    "19910403",
                    None,
                    "L",
                    "unmapped-original",
                ]
            ],
        },
    }
    client = TushareClient(
        DataSourceSettings(tushare_token="credential-not-evidence"),
        observation_archive=archive,
    )
    client._client.close()
    client._client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
        base_url="http://source.invalid",
    )
    try:
        adapter = StockTushareAdapter(_client=client)
        with source_observation_scope():
            first = adapter.fetch_stock_basic("000001.SZ")
            first_ids = source_observation_ids()
            assert first_ids
            assert "vendor_annotation" not in first.columns
        with source_observation_scope():
            second = adapter.fetch_stock_basic("000001.SZ")
            second_ids = source_observation_ids()
        assert first.equals(second)
        assert set(first_ids).isdisjoint(second_ids)
        observations = [
            archive.read(identity) for identity in (*first_ids, *second_ids)
        ]
        assert all(body == payload["data"] for _, body in observations)
        assert len(list((tmp_path / "objects").glob("*.json"))) == 1
        assert len({record["acquired_at"] for record, _ in observations}) >= 2
        assert all(
            record["completion"] == "response_received" for record, _ in observations
        )
        for record, _ in observations:
            parameters = record["request_parameters"]
            assert isinstance(parameters, dict)
            assert parameters["ts_code"] == "000001.SZ"
        for file in tmp_path.rglob("*.json"):
            assert b"credential-not-evidence" not in file.read_bytes()
        assert source_observation_ids() == ()
        record, _ = observations[0]
        (tmp_path / "objects" / f"{record['content_sha256']}.json").write_bytes(b"{}")
        with pytest.raises(ValueError, match="checksum"):
            archive.read(first_ids[0])
    finally:
        client.close()


def test_observation_scope_isolated_and_failure_still_resets(tmp_path):
    archive = SourceObservationArchive(tmp_path)
    with source_observation_scope():
        archive.retain(
            api_name="daily",
            fields="ts_code",
            parameters={},
            data={"fields": ["ts_code"], "items": []},
        )
        outer = source_observation_ids()

        @source_observation_scope()
        def fail_after_receive():
            assert source_observation_ids() == ()
            archive.retain(
                api_name="daily",
                fields="ts_code",
                parameters={},
                data={"fields": ["ts_code"], "items": []},
            )
            raise RuntimeError("downstream failed")

        with pytest.raises(RuntimeError):
            fail_after_receive()
        assert source_observation_ids() == outer
    assert source_observation_ids() == ()
    assert len(list((tmp_path / "observations").glob("*.json"))) == 2
    assert all(
        orjson.loads(p.read_bytes())["completion"] == "response_received"
        for p in (tmp_path / "observations").glob("*.json")
    )


def test_reused_content_still_syncs_its_directory(tmp_path, monkeypatch):
    import os

    archive = SourceObservationArchive(tmp_path)

    def retain():
        archive.retain(
            api_name="daily",
            fields="ts_code",
            parameters={},
            data={"fields": ["ts_code"], "items": []},
        )

    retain()
    objects_inode = (tmp_path / "objects").stat().st_ino
    original = os.fsync
    synced = []

    def record_sync(descriptor):
        synced.append(os.fstat(descriptor).st_ino)
        original(descriptor)

    monkeypatch.setattr(os, "fsync", record_sync)
    retain()
    assert objects_inode in synced
