"""Retain ETF share-conversion declarations as a source=config snapshot.

The declaration file is the authority (#762); the nightly config-ingest lane is
not wired yet, so this script performs the maintainer manual retention against
``DITTO_STATE_ROOT`` using the same production ports the fixtures and the Q5
live acceptance use (``ProviderPayloadWriter`` + ``ProviderSnapshotWriter``).
Usage::

    DITTO_CONFIG_ROOT=... DITTO_STATE_ROOT=... uv run --no-sync python \\
        scripts/evidence/research_2014_retain_config_declarations.py
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import orjson
from ditto_apps.registry.container import make_app_container
from ditto_data.catalog import DataAssetRef
from ditto_data.catalog.provider_payload import ProviderPayloadWriter
from ditto_data.catalog.source_snapshot import (
    ProviderSnapshot,
    ProviderSnapshotDraft,
    ProviderSnapshotWriter,
)
from ditto_data.sources.etf_share_conversions import EtfShareConversionsConfigSource


def main() -> int:
    """Retain today's declaration file as one config receipt (idempotent)."""
    config_root = Path(__file__).resolve().parents[2]
    source = EtfShareConversionsConfigSource(
        config_root / "config" / "default" / "etf_share_conversions.json"
    )
    frame = source.fetch_etf_share_conversions()
    now = datetime.now(UTC)
    checksum_raw = orjson.dumps(
        frame.to_dicts(), option=orjson.OPT_SORT_KEYS | orjson.OPT_NAIVE_UTC
    )
    checksum = hashlib.sha256(checksum_raw).hexdigest()
    container = make_app_container()
    try:
        payload = container.get(ProviderPayloadWriter).retain_payload(
            dataset_id="etf_share_conversions", source="config", payload=frame
        )
        snapshot = ProviderSnapshot.create(
            ProviderSnapshotDraft(
                dataset_id="etf_share_conversions",
                source="config",
                request_start="2005-01-01",
                request_end="2026-11-12",
                schema_version="config.etf_share_conversions.v1",
                checksum=checksum,
                canonical_asset=DataAssetRef(
                    dataset_id="etf_share_conversions",
                    namespace="market",
                    partition_keys=(),
                ),
                request_parameters_hash=hashlib.sha256(
                    b"config/default/etf_share_conversions.json:" + checksum.encode()
                ).hexdigest(),
                response_metadata=(
                    ("snapshot_layer", "normalized_provider_payload"),
                    (
                        "basis",
                        "maintainer-confirmed declarations; see "
                        "docs/evidence/etf-share-conversions-762.md and "
                        "docs/evidence/research-2014-766-768/README.md",
                    ),
                    ("declaration_path", str(source.path)),
                    ("observed_at", now.isoformat()),
                ),
                row_count=frame.height,
                payload_uri=payload.uri,
                payload_retained=True,
                created_at=now,
            )
        )
        container.get(ProviderSnapshotWriter).append_snapshot(snapshot)
    finally:
        container.close()
    summary = {
        "dataset": "etf_share_conversions",
        "source": "config",
        "snapshot_id": snapshot.snapshot_id,
        "rows": frame.height,
        "checksum": checksum,
        "retained_at": now.isoformat(),
    }
    print(orjson.dumps(summary).decode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
