"""Check actual materialization and byte accounting in the storage benchmark."""

from datetime import UTC, date, datetime

import polars as pl
import pytest
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from scripts.evidence.canonical_read_baseline import (
    identities,
    prepare_workload,
    sample,
)
from scripts.evidence.versioned_parquet_baseline import digest, read_json, write_json


def test_storage_measurement_checks_equality_cache_bytes_empty_and_tampering(tmp_path):
    root = tmp_path / "canonical"
    service = CanonicalDataService(root)
    version = service.publish(
        {
            "prices": CanonicalDataset(
                pl.DataFrame(
                    {
                        "instrument_id": [1, 2],
                        "trade_date": [date(2026, 9, 1)] * 2,
                        "knowledge_date": [date(2026, 9, 2)] * 2,
                        "source_snapshot_id": ["source"] * 2,
                        "close": [10.0, 20.0],
                    }
                ),
                "trade_date",
                ("instrument_id", "trade_date"),
            )
        },
        PublicationInputs(
            source_observations=("source",),
            source_cutoff=datetime(2026, 9, 2, tzinfo=UTC),
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=("test",),
        ),
    )
    config = tmp_path / "config.json"
    query = {
        "dataset": "prices",
        "start": "2026-09-01",
        "end": "2026-09-02",
        "instrument_ids": [1],
        "columns": ["close"],
    }
    write_json(
        config,
        {
            "root": str(root),
            "version_id": version,
            "queries": {"short": query, "empty": {**query, "instrument_ids": [99]}},
        },
    )
    case = {
        "config_sha256": digest(config.read_bytes()),
        "identities": identities(),
        "query": "short",
        "repeat": 0,
    }
    outputs = {
        mode: sample(config, {**case, "mode": mode})
        for mode in ("direct", "cold", "repeat")
    }
    assert all(
        row["frames_equal"] and row["rows"] == 1 and row["columns"] == 1
        for row in outputs.values()
    )
    assert (
        outputs["cold"]["verified_object_read_bytes"]
        == outputs["cold"]["selected_file_bytes"]
        > 0
    )
    assert outputs["repeat"]["verified_object_read_bytes"] == 0
    assert outputs["direct"]["verified_object_read_bytes"] is None
    with pytest.raises(ValueError, match="empty benchmark"):
        sample(config, {**case, "query": "empty", "mode": "cold"})
    part = service.bind(version).manifest.datasets["prices"].files[0]
    (root / "objects" / f"{part.sha256}.parquet").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="integrity"):
        sample(config, {**case, "mode": "cold"})
    config.write_text("{}")
    with pytest.raises(ValueError, match="inputs or implementation changed"):
        sample(config, {**case, "mode": "direct"})


def test_workload_preparation_preserves_unmapped_rows_and_verifies_sources(tmp_path):
    day = date(2026, 9, 1)
    prices = pl.DataFrame(
        {
            "source_ticker": ["known"],
            "instrument_id": [1],
            "trade_date": [day],
            "knowledge_date": [day],
            "close": [10.0],
        }
    )
    financials = pl.DataFrame(
        {
            "source_ticker": ["known", "unmapped"],
            "knowledge_date": [day, day],
            "revenue": [1.0, 2.0],
        }
    )
    datasets = {}
    for name, frame, axis in (
        ("prices", prices, "trade_date"),
        ("financials", financials, "knowledge_date"),
    ):
        path = tmp_path / f"{name}.parquet"
        frame.write_parquet(path)
        datasets[name] = {
            "date_column": axis,
            "files": [{"path": path.name, "sha256": digest(path.read_bytes())}],
        }
    manifest = tmp_path / "manifest.json"
    write_json(
        manifest,
        {
            "datasets": datasets,
            "queries": {
                "short": {
                    "dataset": "financials",
                    "load_start": str(day),
                    "end": str(day),
                    "members": ["known"],
                    "columns": ["revenue"],
                }
            },
        },
    )
    config = read_json(prepare_workload(manifest, tmp_path / "prepared"))
    service = CanonicalDataService(tmp_path / "prepared/canonical")
    bound = service.bind(config["version_id"])
    actual = service.read(bound, "financials")
    assert actual.select(financials.columns).equals(financials)
    assert actual["instrument_id"].to_list() == [1, None]
    assert config["queries"]["short"]["instrument_ids"] == [1]
    assert bound.manifest.inputs.limitations
    (tmp_path / "financials.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="retained workload input changed"):
        prepare_workload(manifest, tmp_path / "changed")
