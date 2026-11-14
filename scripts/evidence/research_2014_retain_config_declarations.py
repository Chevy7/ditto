"""Retain ETF share-conversion declarations as a source=config snapshot.

The declaration file is the authority (#762); the nightly config-ingest lane is
not wired yet, so this script performs the maintainer manual retention against
``DITTO_STATE_ROOT`` using the same production ports the fixtures and the Q5
live acceptance use (``ProviderPayloadWriter`` + ``ProviderSnapshotWriter``).

local-012：留存必须产出「可读」证据。快照 checksum/schema 指纹取自留存载荷
本身（与正式摄取链同构），并补写 ``ingestion_partition_checkpoints`` 的
plan→PAYLOAD_COMMITTED→COMPLETE 三段，payload_id/complete_evidence_id 按
``checkpoint_matches_snapshot`` 绑定快照身份——缺任一段
``SnapshotReadService.read`` 都对该快照 fail-closed。

声明文件随 ``DITTO_CONFIG_ROOT`` 定位（与容器同一运行时配置根契约，不读
脚本自身 checkout）；响应元数据只含内容无关字段——同内容重跑跨 checkout
幂等，已存在快照跳过追加、只补齐 lifecycle 证据。

Usage::

    DITTO_CONFIG_ROOT=... DITTO_STATE_ROOT=... uv run --no-sync python \\
        scripts/evidence/research_2014_retain_config_declarations.py
"""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path

import orjson
import polars as pl
from ditto_application.processes.ingestion.ingestion_evidence import (
    ingestion_partition_id,
)
from ditto_apps.registry.container import make_app_container
from ditto_data.catalog import DataAssetRef
from ditto_data.catalog.provider_payload import (
    ProviderPayloadArtifact,
    ProviderPayloadWriter,
    schema_fingerprint,
)
from ditto_data.catalog.snapshot_completion import snapshot_completed
from ditto_data.catalog.source_snapshot import (
    ProviderSnapshot,
    ProviderSnapshotDraft,
    ProviderSnapshotReader,
    ProviderSnapshotWriter,
)
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleReader,
    PartitionLifecycleStatus,
    PartitionLifecycleWriter,
)
from ditto_data.sources.etf_share_conversions import EtfShareConversionsConfigSource

_DECLARATION_RELPATH = "config/default/etf_share_conversions.json"
# 留存收据声明的请求窗=维护者确认地平（confirmed_at），非帧内事件极值；
# 帧内日期越窗即响亮失败，常量随声明演进由维护者同笔更新。
_REQUEST_START = "2005-01-01"
_REQUEST_END = "2026-11-12"


def _declaration_path() -> Path:
    """Resolve the declaration under the runtime config root (fail closed)."""
    config_root = os.environ.get("DITTO_CONFIG_ROOT")
    if not config_root:
        raise SystemExit(
            "DITTO_CONFIG_ROOT is required; the declaration lives under its "
            + _DECLARATION_RELPATH
        )
    return Path(config_root) / _DECLARATION_RELPATH


def _validate_request_window(frame: pl.DataFrame) -> None:
    """Refuse declarations whose event dates fall outside the declared window."""
    for column in ("announcement_date", "effective_date"):
        lo, hi = frame[column].min(), frame[column].max()
        if (
            not isinstance(lo, str)
            or not isinstance(hi, str)
            or lo < _REQUEST_START
            or hi > _REQUEST_END
        ):
            raise SystemExit(
                f"declaration {column} falls outside the retained request "
                + f"window {_REQUEST_START}..{_REQUEST_END}; bump the window "
                + "constants alongside the declaration change"
            )


def _declaration_snapshot(
    frame: pl.DataFrame,
    *,
    payload: ProviderPayloadArtifact,
    now: datetime,
) -> ProviderSnapshot:
    """Build the retained snapshot from the payload's own content identity."""
    return ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="etf_share_conversions",
            source="config",
            request_start=_REQUEST_START,
            request_end=_REQUEST_END,
            schema_version="config.etf_share_conversions.v1",
            checksum=payload.checksum,
            canonical_asset=DataAssetRef(
                dataset_id="etf_share_conversions",
                namespace="market",
                partition_keys=(),
            ),
            request_parameters_hash=hashlib.sha256(
                _DECLARATION_RELPATH.encode() + b":" + payload.checksum.encode()
            ).hexdigest(),
            # 响应元数据不得携带易变或环境相关字段（绝对路径、时钟值）：
            # 同内容重跑必须跨 checkout 幂等。
            response_metadata=(
                ("snapshot_layer", "normalized_provider_payload"),
                (
                    "basis",
                    "maintainer-confirmed declarations; see "
                    + "docs/evidence/etf-share-conversions-762.md and "
                    + "docs/evidence/research-2014-766-768/README.md",
                ),
            ),
            row_count=payload.row_count,
            payload_uri=payload.uri,
            payload_retained=True,
            created_at=now,
            schema_fingerprint=schema_fingerprint(frame),
        )
    )


def _record_lifecycle(
    *,
    reader: PartitionLifecycleReader,
    writer: PartitionLifecycleWriter,
    snapshot: ProviderSnapshot,
    payload: ProviderPayloadArtifact,
    now: datetime,
) -> None:
    """Advance the manual retention partition with formal-chain binding strength.

    chunk_id 复用正式链 ``ingestion_partition_id`` 命名并钉住载荷 checksum：
    声明文件演进产生新内容身份时落为新分区而不是与既有 checkpoint 冲突
    （正式链同场景走 revision 路径，手动路径无历史包袱，直接以内容为键）。
    """
    if snapshot_completed(snapshot, reader):
        return
    chunk_id = (
        ingestion_partition_id(
            source=snapshot.source,
            dataset=snapshot.dataset_id,
            start=snapshot.request_start,
            end=snapshot.request_end,
        )
        + f":{snapshot.checksum}"
    )
    if reader.get_checkpoint(chunk_id) is None:
        writer.plan_partition(
            PartitionCheckpoint(
                chunk_id=chunk_id,
                dataset_id=snapshot.dataset_id,
                source=snapshot.source,
                request_start=snapshot.request_start,
                request_end=snapshot.request_end,
                status=PartitionLifecycleStatus.PLANNED,
                payload_id=None,
                complete_evidence_id=None,
                error_code=None,
                updated_at=now,
            )
        )
    writer.advance_partition(
        chunk_id,
        PartitionLifecycleStatus.PAYLOAD_COMMITTED,
        occurred_at=now,
        evidence_id=(
            f"payload:{snapshot.checksum}:{payload.uri}:{snapshot.snapshot_id}"
        ),
    )
    writer.advance_partition(
        chunk_id,
        PartitionLifecycleStatus.COMPLETE,
        occurred_at=now,
        evidence_id=snapshot.snapshot_id,
    )


def main() -> int:
    """Retain today's declaration file as one config receipt (idempotent)."""
    frame = EtfShareConversionsConfigSource(
        _declaration_path()
    ).fetch_etf_share_conversions()
    _validate_request_window(frame)
    now = datetime.now(UTC)
    container = make_app_container()
    try:
        payload = container.get(ProviderPayloadWriter).retain_payload(
            dataset_id="etf_share_conversions", source="config", payload=frame
        )
        snapshot = _declaration_snapshot(frame, payload=payload, now=now)
        snapshots = container.get(ProviderSnapshotReader)
        # 同内容已留存（身份=内容派生）：跳过追加、只补齐 lifecycle——
        # 兼容存量行的旧式标注差异（如绝对路径 declaration_path），不重写
        # 不可变行，也不让幂等重跑炸在冲突上。
        retained = snapshots.get_snapshot(snapshot.snapshot_id) is None
        if retained:
            container.get(ProviderSnapshotWriter).append_snapshot(snapshot)
        _record_lifecycle(
            reader=container.get(PartitionLifecycleReader),
            writer=container.get(PartitionLifecycleWriter),
            snapshot=snapshot,
            payload=payload,
            now=now,
        )
    finally:
        container.close()
    summary = {
        "dataset": "etf_share_conversions",
        "source": "config",
        "snapshot_id": snapshot.snapshot_id,
        "rows": payload.row_count,
        "checksum": payload.checksum,
        "retained_at": now.isoformat(),
        "snapshot_previously_retained": not retained,
    }
    print(orjson.dumps(summary).decode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
