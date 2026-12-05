"""Fail-closed durable evidence saga for R2 ingestion partitions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from typing import Protocol

from ditto_data.catalog import (
    DataCatalogEntry,
    DataCatalogWriter,
)
from ditto_data.catalog.dataset_spec import MARKET_ONLY_INGESTION_LOG_DATASETS
from ditto_data.catalog.provider_payload import ProviderPayloadArtifact
from ditto_data.catalog.snapshot_completion import (
    SNAPSHOT_WRITE_QUALITY_LEVELS,
    attests_empty_provider_response,
    attests_equivalent_quality,
    market_response_missing_required_rows,
)
from ditto_data.catalog.source_snapshot import (
    ProviderSnapshot,
    ProviderSnapshotReader,
    ProviderSnapshotWriter,
)
from ditto_data.catalog.statement_coverage import STATEMENT_DATASETS
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleReader,
    PartitionLifecycleStatus,
    PartitionLifecycleWriter,
)
from ditto_data.models.ingestion import IngestionLog, IngestionStatus
from ditto_data.quality.quality_types import WriteQualityLevel
from ditto_platform.foundation import logger

from ditto_application.exceptions import AppProcessError

__all__ = [
    "EvidenceCommitOutcome",
    "EvidenceCommitPorts",
    "EvidenceCommitRequest",
    "IngestionEvidenceCommitter",
    "PartitionWriteIntent",
]

_ISSUER_FILING_SOURCES = frozenset({"cninfo", "neeq"})


def _canonical_binding(metadata: tuple[tuple[str, str], ...]) -> dict[str, str]:
    """Extract the commit-injected canonical write binding keys."""
    return {
        key: value
        for key, value in metadata
        if key in ("canonical_checksum", "canonical_row_count")
    }


class _IngestionLogWriter(Protocol):
    def get_log(
        self, dataset: str, source: str, trade_date: str
    ) -> IngestionLog | None:
        """Read the durable result before retrying its write."""
        ...

    def save_log(
        self, log: IngestionLog, *, count_attempt: bool = True
    ) -> IngestionLog:
        """Persist one ingestion log record."""
        ...


@dataclass(frozen=True, slots=True)
class PartitionWriteIntent:
    """A retained input to apply, not proof of a committed canonical write."""

    chunk_id: str
    request_start: str
    request_end: str
    payload: ProviderPayloadArtifact
    snapshot_id: str | None = None


@dataclass(frozen=True, slots=True)
class EvidenceCommitRequest:
    """All immutable facts required to attest one persisted payload."""

    chunk_id: str
    dataset_id: str
    source: str
    request_start: str
    request_end: str
    provider_snapshot: ProviderSnapshot
    catalog_entry: DataCatalogEntry
    success_log: IngestionLog
    quality_levels: tuple[WriteQualityLevel, ...] = ()
    # 摄取/处理日，默认等于覆盖起点。success log 的 trade_date 必须等于它，
    # 而不是等于 provider 覆盖区间的起点（日历日更的覆盖起点是年初）。
    ingestion_date: str | None = None
    # #640 月块逐日落账：chunk 实际应答的分区日集合。每个分区日落一条与
    # 锚日同 canonical 身份的 SUCCESS 日志——日级台账与逐日写入对齐，
    # skip 决策/空洞扫描不再把已覆盖日当缺口。
    partition_days: tuple[str, ...] = ()
    # #640 置位时证据链照常提交（payload/快照/日志），但不推进 COMPLETE：
    # 分区停留可重试态并记该错误码——日级 fetch 失败的月块不得 COMPLETE，
    # 否则 planner 永不再取且快照声明区间会掩盖失败日。
    block_complete_error: str | None = None
    market_coverage_gaps: tuple[tuple[str, str], ...] = ()

    @property
    def is_issuer_filing(self) -> bool:
        """Identify filings that only attest one instrument."""
        return self.source in _ISSUER_FILING_SOURCES or (
            self.source == "sse" and self.dataset_id in STATEMENT_DATASETS
        )

    @property
    def writes_day_summary(self) -> bool:
        """Keep individual issuer filings and market repairs in their own receipts."""
        return (
            not self.is_issuer_filing
            and self.provider_snapshot.margin_requalified_from is None
            and (
                self.provider_snapshot.market_wide
                or self.dataset_id not in MARKET_ONLY_INGESTION_LOG_DATASETS
            )
        )

    @property
    def log_days(self) -> tuple[str, ...]:
        """Distinct business keys that receive this commit outcome."""
        return tuple(dict.fromkeys((self.success_log.trade_date, *self.partition_days)))


@dataclass(frozen=True, slots=True)
class EvidenceCommitOutcome:
    """Fail-closed saga outcome safe to map to an ingestion result."""

    chunk_id: str
    completed: bool
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class EvidenceCommitPorts:
    """Durable ports participating in one evidence commit saga."""

    lifecycle_reader: PartitionLifecycleReader
    lifecycle_writer: PartitionLifecycleWriter
    snapshot_writer: ProviderSnapshotWriter
    snapshot_reader: ProviderSnapshotReader
    catalog_writer: DataCatalogWriter
    ingestion_log_store: _IngestionLogWriter


class IngestionEvidenceCommitter:
    """Advance one partition only after every evidence write is durable."""

    def __init__(
        self,
        *,
        ports: EvidenceCommitPorts,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._ports = ports
        self._now = now or (lambda: datetime.now(UTC))

    def prepare_payload_write(self, intent: PartitionWriteIntent) -> str:
        """Persist a resumable intent before any canonical file can be changed."""
        chunk_id = self._revision_id(
            intent.chunk_id,
            intent.payload.checksum,
            snapshot_id=intent.snapshot_id,
        )
        existing = self._ports.lifecycle_reader.get_checkpoint(chunk_id)
        now = self._now()
        if existing is not None:
            if (
                existing.status is PartitionLifecycleStatus.PLANNED
                and existing.payload_id is not None
                and existing.payload_id.startswith("intent:")
                and not existing.is_active_write_intent(now)
            ):
                self._ports.lifecycle_writer.plan_partition(
                    replace(existing, error_code=None, updated_at=now)
                )
            return chunk_id
        self._ports.lifecycle_writer.plan_partition(
            PartitionCheckpoint(
                chunk_id=chunk_id,
                dataset_id=intent.payload.dataset_id,
                source=intent.payload.source,
                request_start=intent.request_start,
                request_end=intent.request_end,
                status=PartitionLifecycleStatus.PLANNED,
                payload_id=(
                    f"intent:{intent.payload.checksum}:{intent.snapshot_id}"
                    if intent.snapshot_id is not None
                    else f"intent:{intent.payload.checksum}"
                ),
                complete_evidence_id=None,
                error_code=None,
                updated_at=now,
            )
        )
        return chunk_id

    def reject_payload_write(self, chunk_id: str, error_code: str) -> None:
        """Close the exact intent after the writer confirms it rejected the input."""
        try:
            existing = self._ports.lifecycle_reader.get_checkpoint(chunk_id)
            if (
                existing is not None
                and existing.status is PartitionLifecycleStatus.PLANNED
            ):
                self._ports.lifecycle_writer.record_partition_error(
                    chunk_id, error_code=error_code, occurred_at=self._now()
                )
        except Exception:
            logger.exception("partition_rejection_record_failed", chunk_id=chunk_id)

    def commit(self, request: EvidenceCommitRequest) -> EvidenceCommitOutcome:
        """Commit or repair the evidence chain without repeating durable stages."""
        request = replace(
            request,
            provider_snapshot=replace(
                request.provider_snapshot,
                response_metadata=tuple(
                    sorted(
                        {
                            **dict(request.provider_snapshot.response_metadata),
                            "canonical_checksum": request.success_log.checksum,
                            "canonical_row_count": str(request.success_log.rows),
                        }.items()
                    )
                ),
            ),
        )
        self._validate_request(request)
        if market_response_missing_required_rows(request.provider_snapshot):
            return self._record_unexpected_empty(request)
        request = self._versioned_request(request)
        preparation = self._prepare_payload(request)
        if preparation is not None:
            return preparation

        catalog_failure = self._commit_catalog_evidence(request)
        if catalog_failure is not None:
            return catalog_failure
        log_failure = self._commit_success_log(request)
        if log_failure is not None:
            return log_failure
        if request.block_complete_error is not None:
            return self._block_incomplete(request, request.block_complete_error)
        return self._complete(request)

    def _record_unexpected_empty(
        self, request: EvidenceCommitRequest
    ) -> EvidenceCommitOutcome:
        snapshot = request.provider_snapshot
        if attests_empty_provider_response(snapshot):
            try:
                self._ports.snapshot_writer.append_snapshot(snapshot)
            except Exception:
                return EvidenceCommitOutcome(
                    request.chunk_id,
                    completed=False,
                    error_code="SNAPSHOT_WRITE_FAILED",
                )
        return EvidenceCommitOutcome(
            request.chunk_id, completed=False, error_code="EMPTY_DATA_UNEXPECTED"
        )

    def _versioned_request(
        self, request: EvidenceCommitRequest
    ) -> EvidenceCommitRequest:
        chunk_id = self._revision_id(
            request.chunk_id,
            request.provider_snapshot.checksum,
            snapshot_id=request.provider_snapshot.snapshot_id,
            payload_evidence_id=_payload_evidence_id(request),
        )
        if request.market_coverage_gaps:
            checkpoint = self._ports.lifecycle_reader.get_checkpoint(chunk_id)
            if (
                checkpoint is not None
                and checkpoint.status is PartitionLifecycleStatus.COMPLETE
            ):
                # Reopening an upgraded coverage decision must preserve the old receipt.
                revision = sha256(
                    f"{chunk_id}:{request.block_complete_error}".encode()
                ).hexdigest()
                chunk_id = f"{request.chunk_id}:revision:{revision}"
        return replace(request, chunk_id=chunk_id)

    def _revision_id(
        self,
        chunk_id: str,
        checksum: str,
        *,
        snapshot_id: str | None = None,
        payload_evidence_id: str | None = None,
    ) -> str:
        checkpoint = self._ports.lifecycle_reader.get_latest_checkpoint(chunk_id)
        if checkpoint is None:
            return chunk_id
        payload_id = checkpoint.payload_id
        if (
            payload_id is None
            or (payload_id == f"intent:{checksum}" and snapshot_id is None)
            or (
                snapshot_id is not None
                and payload_id == f"intent:{checksum}:{snapshot_id}"
            )
            or (
                payload_id.startswith(f"payload:{checksum}:")
                and not self._identity_conflict(
                    checkpoint, snapshot_id, payload_evidence_id
                )
            )
        ):
            return checkpoint.chunk_id
        revision = sha256(repr((checkpoint.chunk_id, checksum)).encode()).hexdigest()
        return f"{chunk_id}:revision:{revision}"

    def _identity_conflict(
        self,
        checkpoint: PartitionCheckpoint,
        snapshot_id: str | None,
        payload_evidence_id: str | None,
    ) -> bool:
        """Reuse must prove the recorded evidence belongs to this snapshot."""
        if checkpoint.status is PartitionLifecycleStatus.COMPLETE:
            attested = checkpoint.complete_evidence_id
            if attested is None or (
                snapshot_id is not None and attested != snapshot_id
            ):
                return True
        return (
            checkpoint.payload_id is not None
            and payload_evidence_id is not None
            and checkpoint.payload_id != payload_evidence_id
        )

    def _append_provider_snapshot(self, snapshot: ProviderSnapshot) -> None:
        """
        拒绝同 id 快照上的 canonical 绑定漂移（#602）.

        commit() 把 success_log 的 canonical_checksum/row_count 注入响应
        元数据；force 重拉同载荷但富化输出漂移（别名注册/settle 收敛改
        变富化帧）时注入值异于存量——同一不可变快照无法同时见证两个
        canonical 版本，静默回放存量或覆写 success log 都会破坏
        log×snapshot canonical 恒等（PersistedIngestionEvidenceVerifier）
        且不可自愈。此处响亮失败（精确错误码，非泛化 PLF）；既有
        append→persist log 顺序保证失败时 log 与存量配对完好、verify
        保持可过。漂移场景的证据语义待裁决票裁定。
        """
        stored = self._ports.snapshot_reader.get_snapshot(snapshot.snapshot_id)
        if stored is None:
            self._ports.snapshot_writer.append_snapshot(snapshot)
            return
        if _canonical_binding(stored.response_metadata) != _canonical_binding(
            snapshot.response_metadata
        ):
            raise AppProcessError(
                f"canonical write drifted on immutable snapshot: {snapshot.snapshot_id}"
            )
        # Quality levels describe the original write. Re-observation cannot
        # retroactively attest the original receipt or alter its validation.
        metadata = dict(snapshot.response_metadata)
        metadata.pop(SNAPSHOT_WRITE_QUALITY_LEVELS, None)
        original_levels = dict(stored.response_metadata).get(
            SNAPSHOT_WRITE_QUALITY_LEVELS
        )
        if original_levels is not None:
            metadata[SNAPSHOT_WRITE_QUALITY_LEVELS] = original_levels
        self._ports.snapshot_writer.append_snapshot(
            replace(snapshot, response_metadata=tuple(sorted(metadata.items())))
        )

    def _prepare_payload(
        self, request: EvidenceCommitRequest
    ) -> EvidenceCommitOutcome | None:
        try:
            checkpoint = self._prepare_checkpoint(request)
            if checkpoint.status is PartitionLifecycleStatus.COMPLETE:
                evidence_error = self._evidence_error(request)
                if evidence_error is not None:
                    return EvidenceCommitOutcome(
                        request.chunk_id, completed=False, error_code=evidence_error
                    )
                try:
                    self._append_provider_snapshot(request.provider_snapshot)
                except (AppProcessError, ValueError) as error:
                    # Conflicting re-observations leave the sealed receipt in place.
                    code = (
                        "SNAPSHOT_CANONICAL_DRIFT"
                        if isinstance(error, AppProcessError)
                        else "PARTITION_LIFECYCLE_FAILED"
                    )
                    return EvidenceCommitOutcome(
                        request.chunk_id, completed=False, error_code=code
                    )
                log_failure = self._commit_success_log(request)
                if log_failure is not None:
                    return log_failure
                return EvidenceCommitOutcome(request.chunk_id, completed=True)
            self._advance_payload_stage(checkpoint, request)
        except Exception:
            return self._fail(request, error_code="PARTITION_LIFECYCLE_FAILED")
        return None

    def _commit_catalog_evidence(
        self, request: EvidenceCommitRequest
    ) -> EvidenceCommitOutcome | None:
        evidence_error = self._evidence_error(request)
        if evidence_error is not None:
            return self._fail(request, error_code=evidence_error)
        try:
            # The idempotent append also backfills the observation ledger for
            # upgraded stores whose legacy snapshot rows predate observations.
            # #602：崩溃重试同载荷时注入的 canonical 元数据若漂移，先响亮
            # 拒绝再触碰不可变端口。
            self._append_provider_snapshot(request.provider_snapshot)
        except AppProcessError:
            return self._fail(request, error_code="SNAPSHOT_CANONICAL_DRIFT")
        except Exception:
            return self._fail(request, error_code="SNAPSHOT_WRITE_FAILED")
        if not request.writes_day_summary or request.market_coverage_gaps:
            return None
        try:
            self._ports.catalog_writer.upsert_asset(request.catalog_entry)
        except Exception:
            return self._fail(request, error_code="CATALOG_WRITE_FAILED")
        return None

    def _commit_success_log(
        self, request: EvidenceCommitRequest
    ) -> EvidenceCommitOutcome | None:
        if not request.writes_day_summary:
            return None
        logged_days: set[str] = set()
        try:
            gaps = dict(request.market_coverage_gaps)
            for day in request.log_days:
                log = replace(request.success_log, trade_date=day)
                if day in gaps:
                    log = replace(
                        log,
                        status=IngestionStatus.FAIL,
                        error_code=request.block_complete_error,
                        error_message=gaps[day],
                    )
                self._persist_success_log(log)
                logged_days.add(day)
        except Exception:
            return self._fail(
                request,
                error_code="SUCCESS_LOG_WRITE_FAILED",
                logged_days=frozenset(logged_days),
            )
        return None

    def _block_incomplete(
        self,
        request: EvidenceCommitRequest,
        error_code: str,
    ) -> EvidenceCommitOutcome:
        """#640：证据链已提交但分区不得 COMPLETE——记错误码停留可重试态."""
        try:
            self._ports.lifecycle_writer.record_partition_error(
                request.chunk_id,
                error_code=error_code,
                occurred_at=self._now(),
            )
        except Exception:
            return EvidenceCommitOutcome(
                request.chunk_id,
                completed=False,
                error_code="PARTITION_FAILURE_RECORD_FAILED",
            )
        return EvidenceCommitOutcome(
            request.chunk_id,
            completed=False,
            error_code=error_code,
        )

    def _persist_success_log(self, log: IngestionLog) -> None:
        existing = self._ports.ingestion_log_store.get_log(
            log.dataset, log.source, log.trade_date
        )
        if existing is None or (
            existing.status,
            existing.checksum,
            existing.rows,
            existing.error_message,
        ) != (log.status, log.checksum, log.rows, log.error_message):
            self._ports.ingestion_log_store.save_log(log)

    def _complete(self, request: EvidenceCommitRequest) -> EvidenceCommitOutcome:
        try:
            self._advance(
                request.chunk_id,
                PartitionLifecycleStatus.COMPLETE,
                evidence_id=request.provider_snapshot.snapshot_id,
            )
        except Exception:
            return self._fail(
                request,
                error_code="PARTITION_COMPLETE_FAILED",
                logged_days=frozenset(request.log_days),
            )
        return EvidenceCommitOutcome(request.chunk_id, completed=True)

    @staticmethod
    def _validate_request(request: EvidenceCommitRequest) -> None:
        if request.provider_snapshot.dataset_id != request.dataset_id:
            raise AppProcessError("provider snapshot dataset does not match request")
        if request.provider_snapshot.source != request.source:
            raise AppProcessError("provider snapshot source does not match request")
        if (
            request.is_issuer_filing
            and len(request.provider_snapshot.source_ticker_scope) != 1
        ):
            raise AppProcessError(
                "issuer filing evidence requires exactly one instrument"
            )
        if request.catalog_entry.asset != request.provider_snapshot.canonical_asset:
            raise AppProcessError("catalog and provider snapshot assets do not match")
        # #394/#396:数据集级 catalog 行不再携带逐分区内容。内容身份由
        # checkpoint 绑定链承载:PAYLOAD_COMMITTED 的 payload_id 含 payload
        # checksum、COMPLETE 的 complete_evidence_id=snapshot_id(含同一
        # checksum),同 run 不同内容必然落为不同 revision 或被拒绝。
        # success log 记录的是 canonical 写入(enrich 派生后)的 checksum,
        # 与 retained payload checksum 是两个语义,不做逐字节等式;此处
        # 只校验 log 结构与本次 run 的身份一致。
        if (
            request.success_log.dataset != request.dataset_id
            or request.success_log.source != request.source
            or request.success_log.trade_date
            != (request.ingestion_date or request.request_start)
            or request.success_log.status is not IngestionStatus.SUCCESS
            or not isinstance(request.success_log.checksum, str)
            or not request.success_log.checksum
        ):
            raise AppProcessError(
                "success log does not match committed canonical evidence"
            )

    def _prepare_checkpoint(
        self, request: EvidenceCommitRequest
    ) -> PartitionCheckpoint:
        checkpoint = self._ports.lifecycle_reader.get_checkpoint(request.chunk_id)
        if checkpoint is not None and (
            (
                checkpoint.dataset_id,
                checkpoint.source,
                checkpoint.request_start,
                checkpoint.request_end,
            )
            != (
                request.dataset_id,
                request.source,
                request.request_start,
                request.request_end,
            )
            or checkpoint.payload_id
            not in {
                None,
                f"intent:{request.provider_snapshot.checksum}",
                _intent_evidence_id(request),
                _payload_evidence_id(request),
            }
        ):
            raise AppProcessError("partition checkpoint identity conflict")
        if checkpoint is None:
            checkpoint = PartitionCheckpoint(
                chunk_id=request.chunk_id,
                dataset_id=request.dataset_id,
                source=request.source,
                request_start=request.request_start,
                request_end=request.request_end,
                status=PartitionLifecycleStatus.PLANNED,
                payload_id=None,
                complete_evidence_id=None,
                error_code=None,
                updated_at=self._now(),
            )
            self._ports.lifecycle_writer.plan_partition(checkpoint)
            return checkpoint
        # 非 COMPLETE 的既有 checkpoint（含带 error_code 的失败残留）：
        # 阶段保持，重跑按证据幂等推进，无需显式 resume。
        return checkpoint

    def _advance_payload_stage(
        self,
        checkpoint: PartitionCheckpoint,
        request: EvidenceCommitRequest,
    ) -> PartitionCheckpoint:
        if checkpoint.status is not PartitionLifecycleStatus.PLANNED:
            return checkpoint
        return self._ports.lifecycle_writer.advance_partition(
            request.chunk_id,
            PartitionLifecycleStatus.PAYLOAD_COMMITTED,
            occurred_at=self._now(),
            evidence_id=_payload_evidence_id(request),
        )

    def _evidence_error(self, request: EvidenceCommitRequest) -> str | None:
        snapshot = request.provider_snapshot
        if (
            request.quality_levels
            or attests_empty_provider_response(snapshot)
            or attests_equivalent_quality(snapshot)
        ):
            return None
        return "DQ_EVIDENCE_MISSING"

    def _advance(
        self,
        chunk_id: str,
        status: PartitionLifecycleStatus,
        *,
        evidence_id: str | None = None,
    ) -> PartitionCheckpoint:
        return self._ports.lifecycle_writer.advance_partition(
            chunk_id,
            status,
            occurred_at=self._now(),
            evidence_id=evidence_id,
        )

    def _fail(
        self,
        request: EvidenceCommitRequest,
        *,
        error_code: str,
        logged_days: frozenset[str] = frozenset(),
    ) -> EvidenceCommitOutcome:
        # #447: 失败不落独立态——checkpoint 停在当前阶段并记 error_code。
        self._record_commit_failure(request, error_code, logged_days)
        try:
            self._ports.lifecycle_writer.record_partition_error(
                request.chunk_id,
                error_code=error_code,
                occurred_at=self._now(),
            )
        except Exception:
            return EvidenceCommitOutcome(
                request.chunk_id,
                completed=False,
                error_code="PARTITION_FAILURE_RECORD_FAILED",
            )
        return EvidenceCommitOutcome(
            request.chunk_id,
            completed=False,
            error_code=error_code,
        )

    def _record_commit_failure(
        self,
        request: EvidenceCommitRequest,
        error_code: str,
        logged_days: frozenset[str],
    ) -> None:
        if not request.writes_day_summary:
            return
        for day in request.log_days:
            try:
                self._ports.ingestion_log_store.save_log(
                    replace(
                        request.success_log,
                        trade_date=day,
                        status=IngestionStatus.FAIL,
                        error_code=error_code,
                        error_message=request.chunk_id,
                    ),
                    count_attempt=day not in logged_days,
                )
            except Exception:
                logger.exception(
                    "ingestion_commit_failure_log_failed",
                    chunk_id=request.chunk_id,
                    trade_date=day,
                    error_code=error_code,
                )


def _intent_evidence_id(request: EvidenceCommitRequest) -> str:
    return (
        f"intent:{request.provider_snapshot.checksum}:"
        f"{request.provider_snapshot.snapshot_id}"
    )


def _payload_evidence_id(request: EvidenceCommitRequest) -> str:
    """Bind the committed payload stage to one exact provider snapshot."""
    return (
        f"payload:{request.provider_snapshot.checksum}:"
        f"{request.catalog_entry.storage_uri}:{request.provider_snapshot.snapshot_id}"
    )
