"""Canonical catalog and provider snapshot evidence builders."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

import orjson
import polars as pl
from ditto_data.catalog import (
    DataAssetRef,
    DataCatalogEntry,
    DataSchemaFingerprint,
    default_dataset_metadata,
)
from ditto_data.catalog.dataset_spec import (
    ETF_DAILY_MARKET_CLASSIFIED_DATES,
    ETF_DAILY_MARKET_RAW_ROWS,
    FUND_PORTFOLIO_ROSTER_SCOPE,
    HK_HOLD_ROWS_BEFORE_COLLAPSE,
)
from ditto_data.catalog.provider_payload import (
    ProviderPayloadArtifact,
    schema_fingerprint,
)
from ditto_data.catalog.snapshot_completion import SNAPSHOT_WRITE_QUALITY_LEVELS
from ditto_data.catalog.source_snapshot import (
    EQUIVALENT_QUALITY_BASIS,
    FUND_SHARE_QUOTE_SNAPSHOT,
    MARGIN_VERIFIED_MARKET_ROWS,
    REQUALIFIED_MARGIN_ORIGIN,
    SNAPSHOT_WRITE_QUALITY_BASIS,
    ProviderSnapshot,
    ProviderSnapshotDraft,
    request_parameters_hash,
    snapshot_identity,
)
from ditto_data.ingestion.partition_state import ingestion_partition_id
from ditto_data.models.ingestion import (
    IngestionLog,
    IngestionQualityEvidence,
    IngestionStatus,
)
from ditto_data.quality.quality_types import WriteQualityLevel
from ditto_platform.foundation import WriteResult

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.evidence_commit import EvidenceCommitRequest

__all__ = [
    "CatalogWriteContext",
    "build_data_catalog_entry",
    "build_evidence_commit_request",
]


@dataclass(frozen=True)
class CatalogWriteContext:
    """Catalog metadata context for one successful ingestion write."""

    dataset: str
    trade_date: str
    source_name: str
    write_result: WriteResult
    df: pl.DataFrame
    source_ticker: str | None = None
    fund_portfolio_roster_scope: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    quality_levels: tuple[WriteQualityLevel, ...] = ()
    quality_equivalent: bool = False
    margin_verified_market_rows: str | None = None
    chunk_id: str | None = None
    payload_retained: bool = True
    provider_payload: ProviderPayloadArtifact | None = None
    # #640 月块逐日落账/阻断完成的透传（语义见 EvidenceCommitRequest）。
    partition_days: tuple[str, ...] = ()
    block_complete_error: str | None = None
    market_coverage_gaps: tuple[tuple[str, str], ...] = ()
    requalified_margin_origin: str | None = None
    fund_share_quote_snapshot_id: str | None = None


def _dataset_namespace(dataset: str) -> str:
    metadata = default_dataset_metadata().get(dataset)
    return "data" if metadata is None else metadata.domain


def _output_asset(dataset: str) -> DataAssetRef:
    """
    #394: catalog 收敛为数据集级描述行,partition_keys 恒为空。

    每 (namespace, dataset_id) 一行整行 replace;精确来源覆盖由
    provider_snapshots 承载,不再物化到 catalog 分区。
    """
    return DataAssetRef(
        dataset_id=dataset,
        namespace=_dataset_namespace(dataset),
        partition_keys=(),
    )


def _schema_hash_from_dataframe(df: pl.DataFrame) -> str:
    fields = [
        (name, str(dtype)) for name, dtype in zip(df.columns, df.dtypes, strict=True)
    ]
    payload = orjson.dumps(fields).decode()
    return f"schema:sha256:{hashlib.sha256(payload.encode()).hexdigest()}"


def dataset_schema_version(dataset: str) -> str:
    metadata = default_dataset_metadata().get(dataset)
    if metadata is None or metadata.schema_version is None:
        raise AppProcessError(
            f"Missing DataCatalog schema_version for dataset={dataset!r}"
        )
    return metadata.schema_version


def display_snapshot_id(ctx: CatalogWriteContext) -> str:
    """Canonical provider snapshot identity for this write, without storing it."""
    return snapshot_identity(
        ctx.dataset,
        ctx.source_name,
        ctx.start_date or ctx.trade_date,
        ctx.end_date or ctx.trade_date,
        dataset_schema_version(ctx.dataset),
        ctx.write_result.checksum,
    )


def build_data_catalog_entry(
    ctx: CatalogWriteContext,
    *,
    now: datetime,
    source_snapshot_id: str,
) -> DataCatalogEntry:
    """
    Build the dataset-level catalog entry for one persisted payload.

    整行 replace:freshness_at 取本次写入时刻,schema_* 取本次载荷,
    source_snapshot_id 保留最后写入的 canonical snapshot id 仅作展示。
    """
    return DataCatalogEntry(
        asset=_output_asset(ctx.dataset),
        storage_uri=ctx.write_result.file_path,
        schema=DataSchemaFingerprint(
            schema_hash=_schema_hash_from_dataframe(ctx.df),
            row_count=ctx.write_result.rows_written,
            created_at=now,
            schema_version=dataset_schema_version(ctx.dataset),
            columns=tuple(ctx.df.columns),
        ),
        source=ctx.source_name,
        freshness_at=now,
        source_snapshot_id=source_snapshot_id,
    )


def _etf_market_classification(ctx: CatalogWriteContext) -> tuple[tuple[str, str], ...]:
    if (
        ctx.dataset != "etf_daily"
        or ctx.source_name != "tushare"
        or ctx.source_ticker is not None
        or ctx.df.is_empty()
        or ctx.df.schema.get(ETF_DAILY_MARKET_RAW_ROWS) != pl.UInt32
    ):
        return ()
    raw = pl.col(ETF_DAILY_MARKET_RAW_ROWS)
    days = ctx.df.group_by("trade_date").agg(
        (
            (raw.null_count() == 0) & (raw.n_unique() == 1) & (raw.min() >= pl.len())
        ).alias("classified")
    )
    if not days["classified"].all() or days["trade_date"].null_count():
        return ()
    return (
        (
            ETF_DAILY_MARKET_CLASSIFIED_DATES,
            ",".join(days["trade_date"].cast(pl.String).sort()),
        ),
    )


def _hk_hold_convergence(ctx: CatalogWriteContext) -> tuple[tuple[str, str], ...]:
    if ctx.dataset != "hk_hold" or HK_HOLD_ROWS_BEFORE_COLLAPSE not in ctx.df:
        return ()
    before = int(
        ctx.df.select("trade_date", HK_HOLD_ROWS_BEFORE_COLLAPSE)
        .unique()
        .get_column(HK_HOLD_ROWS_BEFORE_COLLAPSE)
        .sum()
    )
    after = ctx.df.height
    return (
        ("hk_hold_rows_before_collapse", str(before)),
        ("hk_hold_rows_after_collapse", str(after)),
        ("hk_hold_collapsed_rows", str(before - after)),
    )


def build_evidence_commit_request(
    ctx: CatalogWriteContext,
) -> EvidenceCommitRequest:
    """Build immutable provider/catalog/log evidence for one payload."""
    if ctx.payload_retained and ctx.provider_payload is None:
        raise AppProcessError("R2 evidence commit requires immutable provider payload")
    now = datetime.now(UTC)
    request_start = ctx.start_date or ctx.trade_date
    request_end = ctx.end_date or ctx.trade_date
    payload_checksum = (
        ctx.provider_payload.checksum
        if ctx.provider_payload is not None
        else ctx.write_result.checksum
    )
    payload_row_count = (
        ctx.provider_payload.row_count
        if ctx.provider_payload is not None
        else ctx.write_result.rows_written
    )
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id=ctx.dataset,
            source=ctx.source_name,
            request_start=request_start,
            request_end=request_end,
            schema_version=dataset_schema_version(ctx.dataset),
            checksum=payload_checksum,
            canonical_asset=_output_asset(ctx.dataset),
            request_parameters_hash=request_parameters_hash(
                ctx.dataset,
                ctx.source_name,
                request_start,
                request_end,
                ctx.source_ticker or ctx.fund_portfolio_roster_scope,
            ),
            response_metadata=tuple(
                sorted(
                    (
                        (
                            "snapshot_layer",
                            (
                                "normalized_provider_payload"
                                if ctx.payload_retained
                                else "verified_empty_provider_observation"
                            ),
                        ),
                        *_etf_market_classification(ctx),
                        *_hk_hold_convergence(ctx),
                        *(
                            (
                                (
                                    FUND_SHARE_QUOTE_SNAPSHOT,
                                    ctx.fund_share_quote_snapshot_id,
                                ),
                            )
                            if ctx.fund_share_quote_snapshot_id is not None
                            else ()
                        ),
                        *(
                            (
                                (
                                    REQUALIFIED_MARGIN_ORIGIN,
                                    ctx.requalified_margin_origin,
                                ),
                            )
                            if ctx.requalified_margin_origin is not None
                            else ()
                        ),
                        *(
                            (
                                (
                                    FUND_PORTFOLIO_ROSTER_SCOPE,
                                    ctx.fund_portfolio_roster_scope,
                                ),
                            )
                            if ctx.fund_portfolio_roster_scope is not None
                            else ()
                        ),
                        *(
                            ((SNAPSHOT_WRITE_QUALITY_BASIS, EQUIVALENT_QUALITY_BASIS),)
                            if ctx.quality_equivalent
                            else ()
                        ),
                        *(
                            (
                                (
                                    MARGIN_VERIFIED_MARKET_ROWS,
                                    ctx.margin_verified_market_rows,
                                ),
                            )
                            if ctx.margin_verified_market_rows is not None
                            else ()
                        ),
                        *(
                            (
                                (
                                    SNAPSHOT_WRITE_QUALITY_LEVELS,
                                    ",".join(ctx.quality_levels),
                                ),
                            )
                            if ctx.quality_levels
                            else ()
                        ),
                        # 数据集级 canonical asset 不再携带标的维度;按标的写入
                        # 仍把标的事实留在响应元数据里,行级 lineage 据此区分
                        # 标的专属窗口与全市场窗口。
                        *(
                            (("source_ticker", ctx.source_ticker),)
                            if ctx.source_ticker is not None
                            else ()
                        ),
                        # Identical market and ticker share responses need
                        # independent receipts. Legacy IDs remain readable.
                        *(
                            (("identity_scope", "source_ticker"),)
                            if ctx.source_ticker is not None
                            and (
                                payload_row_count == 0
                                or ctx.dataset == "fund_share"
                                or ctx.quality_equivalent
                            )
                            else ()
                        ),
                    )
                )
            ),
            row_count=payload_row_count,
            payload_uri=(
                ctx.provider_payload.uri
                if ctx.provider_payload is not None and ctx.payload_retained
                else None
            ),
            payload_retained=ctx.payload_retained,
            created_at=now,
            schema_fingerprint=(
                # 零行容忍路径（票 local-021）返回的身份已按物理留存 schema
                # 标注——证据钉必须跟工件字节走，否则 read_payload 撕裂
                # （对抗轴 F1）；常规路径该字段为 None，回落调用方帧指纹。
                (
                    ctx.provider_payload.schema_fingerprint
                    if ctx.provider_payload is not None
                    and ctx.provider_payload.schema_fingerprint is not None
                    else schema_fingerprint(ctx.df)
                )
                if ctx.payload_retained
                else None
            ),
        )
    )
    return EvidenceCommitRequest(
        chunk_id=ingestion_partition_id(
            source=ctx.source_name,
            dataset=ctx.dataset,
            start=request_start,
            end=request_end,
            source_ticker=ctx.source_ticker or ctx.fund_portfolio_roster_scope,
            chunk_id=ctx.chunk_id,
        ),
        dataset_id=ctx.dataset,
        source=ctx.source_name,
        request_start=request_start,
        request_end=request_end,
        ingestion_date=ctx.trade_date,
        provider_snapshot=snapshot,
        catalog_entry=build_data_catalog_entry(
            ctx,
            now=now,
            source_snapshot_id=snapshot.snapshot_id,
        ),
        success_log=IngestionLog(
            dataset=ctx.dataset,
            source=ctx.source_name,
            trade_date=ctx.trade_date,
            status=IngestionStatus.SUCCESS,
            checksum=ctx.write_result.checksum,
            rows=ctx.write_result.rows_written,
        ),
        quality_levels=ctx.quality_levels,
        partition_days=ctx.partition_days,
        block_complete_error=ctx.block_complete_error,
        market_coverage_gaps=ctx.market_coverage_gaps,
    )


def write_quality_evidence(ctx: CatalogWriteContext) -> IngestionQualityEvidence | None:
    """Describe the actual source of a successful canonical write's eligibility."""
    if not (ctx.quality_levels or ctx.quality_equivalent):
        return None
    return IngestionQualityEvidence(
        kind="equivalent_constraints" if ctx.quality_equivalent else "write_time_l1_l2",
        status="equivalent_constraints" if ctx.quality_equivalent else "passed",
        source=ctx.source_name,
        trade_date=ctx.trade_date,
        levels=ctx.quality_levels,
        row_count=ctx.write_result.rows_written,
        checksum=ctx.write_result.checksum,
    )
