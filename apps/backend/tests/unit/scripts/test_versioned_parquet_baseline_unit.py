"""Real-file checks for the local-050 measurement tool, not product certification."""

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from scripts.evidence.versioned_parquet_baseline import (
    digest,
    load,
    prepare,
    read_json,
    sample,
    select_files,
    write_json,
)


def test_layouts_preserve_rows_projection_warmup_and_reject_changed_bytes(
    tmp_path, monkeypatch
):
    original = tmp_path / "source.parquet"
    pl.DataFrame(
        {
            "instrument_id": [1, 2, 1, 1],
            "trade_date": [
                date(2025, 12, 31),
                date(2026, 1, 1),
                date(2026, 1, 2),
                date(2026, 2, 2),
            ],
            "close": [10.0, 20.0, 12.0, 999.0],
            "unused": ["a", "b", "c", "d"],
        }
    ).write_parquet(original)
    source = tmp_path / "source.json"
    spec = {
        "files": [str(original)],
        "date_column": "trade_date",
        "entity_column": "instrument_id",
        "sort": ["trade_date", "instrument_id"],
    }
    query = {
        "dataset": "prices",
        "load_start": "2025-12-31",
        "end": "2026-01-02",
        "members": [1],
        "columns": ["trade_date", "close"],
    }
    write_json(source, {"datasets": {"prices": spec}, "queries": {"short": query}})
    config_bytes = source.read_bytes()
    read_bytes = Path.read_bytes

    def read_with_source_edit(path):
        if path == original:
            source.write_text("{}")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_with_source_edit)
    root = tmp_path / "experiment"
    manifest = read_json(prepare(source, root))
    assert manifest["source_config_sha256"] == digest(config_bytes)
    expected = pl.DataFrame(
        {"trade_date": [date(2025, 12, 31), date(2026, 1, 2)], "close": [10.0, 12.0]}
    )
    # Editing the mutable original after preparation must not change the input.
    original.write_bytes(b"no longer the same source")
    for layout in ["year", "month"]:
        files = select_files(manifest, "prices", layout, query)
        assert len(files) == 2
        direct, _ = load(root, spec, files, query, verified=False)
        verified, metrics = load(root, spec, files, query, verified=True)
        assert direct.equals(expected)
        assert verified.equals(expected)
        with pytest.raises(ValueError, match="empty benchmark workload"):
            load(root, spec, files, {**query, "members": [999]}, verified=True)
        assert metrics["verified_read_bytes"] == sum(f["bytes"] for f in files)
        changed = verified.clone()
        changed[0, "close"] = -1
        assert verified.equals(expected)
        # Same-size replacement is rejected even if Parquet would still parse.
        path = root / files[0]["path"]
        payload = path.read_bytes()
        path.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
        with pytest.raises(ValueError, match="integrity mismatch"):
            load(root, spec, files, query, verified=True)
        path.write_bytes(payload[:10])
        with pytest.raises(ValueError, match="integrity mismatch"):
            load(root, spec, files, query, verified=True)
    with pytest.raises(FileExistsError):
        prepare(source, root)
    with pytest.raises(ValueError, match="no selected partitions"):
        select_files(
            manifest,
            "prices",
            "year",
            {**query, "load_start": "2028-01-01", "end": "2028-01-02"},
        )


def test_worker_rejects_changed_measurement_code(tmp_path):
    manifest = tmp_path / "manifest.json"
    write_json(manifest, {})
    with pytest.raises(ValueError, match="benchmark script changed"):
        sample(
            manifest,
            {
                "script_sha256": "0" * 64,
                "manifest_sha256": digest(manifest.read_bytes()),
            },
        )


def test_duckdb_audit_reads_verified_copies_and_detects_object_replacement(
    tmp_path, monkeypatch
):
    import shutil
    import subprocess

    from ditto_data.services.canonical_data import CanonicalDataService
    from packages.application.tests.published_materialization_support import (
        publish_market_inputs,
    )
    from scripts.evidence.check_duckdb_parquet import check

    if shutil.which("duckdb") is None:
        pytest.skip("standalone DuckDB CLI unavailable")
    service = CanonicalDataService(tmp_path / "canonical")
    bars = pl.DataFrame(
        {
            "trade_date": [date(2025, 12, 31), date(2026, 1, 2)],
            "instrument_id": [2**53 + 1, 2**53 + 1],
            "close": [10.0, 11.0],
        }
    )
    version = publish_market_inputs(service, {"stock_daily": bars})
    bound = service.bind(version)
    source = (
        service.root
        / "objects"
        / (bound.manifest.datasets["stock_daily"].files[0].sha256 + ".parquet")
    )
    execute = subprocess.check_output

    def replace_after_verification(command, **options):
        assert str(service.root) not in command[-1]
        if "-json" in command:
            pl.read_parquet(source).with_columns(
                pl.lit(999.0).alias("close")
            ).write_parquet(source)
        return execute(command, **options)

    monkeypatch.setattr(subprocess, "check_output", replace_after_verification)
    with pytest.raises(ValueError, match="object checksum mismatch"):
        check(service.root, version)
