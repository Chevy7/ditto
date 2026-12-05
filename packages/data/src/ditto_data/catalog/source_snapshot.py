"""Provider-specific immutable snapshot contracts."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol, runtime_checkable

import orjson

from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.dataset_spec import FUND_PORTFOLIO_ROSTER_SCOPE

__all__ = [
    "MARGIN_VERIFIED_MARKET_ROWS",
    "ProviderSnapshot",
    "ProviderSnapshotDraft",
    "ProviderSnapshotReader",
    "ProviderSnapshotWriter",
    "margin_market_identity_scope",
    "report_period_gaps_for_snapshot",
    "request_parameters_hash",
    "research_withdrawn_for_snapshot",
    "snapshot_identity",
]

MARGIN_VERIFIED_MARKET_ROWS = "margin_verified_market_rows"
REQUALIFIED_MARGIN_ORIGIN = "requalified_margin_from_snapshot"
FUND_SHARE_QUOTE_SNAPSHOT = "fund_share_quote_snapshot"
_LEGACY_MARGIN_MARKET_TRADE_DATES = "margin_market_trade_dates"
SNAPSHOT_WRITE_QUALITY_BASIS = "write_quality_basis"
ISSUER_PUBLICATION_VERIFIED = "source_issuer_publication_verified"
EQUIVALENT_QUALITY_BASIS = "equivalent_constraints"
# local-130: issuer totals without dated proof of listed-only share scope.
# Keep the original immutable payloads and COMPLETE receipts for audit.
_WITHDRAWN_FUND_SHARE_SNAPSHOTS = frozenset(
    f"snapshot:cninfo:fund_share:sha256:{digest}"
    for digest in (
        "68db5614c50e6896cda419a9a4aace7e43c23f4fc58ea60b3d9e666fbe3de27c",
        "6ac038f2ca0145dee5df8ab07450436161c74f1fb0a06065e456f307ee520c26",
        "0d283545bf3bb5d166e5c1afd917a44f6ae8e28c61903a557e2c6ed185031e20",
        "b9fc408b34526dbee22edd51c121b0ace4b407acc071cb1b84593decf4a6f603",
        "fbb3ccce93a784edcb4977b795fd2d4457c4a5fd094959427e0910b725d0217f",
        "3769948d39ab29a86ed795b8931af5d38413000ac6827808fb40db4a20935b8f",
        "c3bd80eb29d0d0d48e22a12a8c47657df5a56f4b02ab276f2ff1e4e3aa41e8ed",
        "c67407d0c99d58989493eb1cb04875ba6571dc9e6ff783b7b84ce87b6ff9aa4f",
        "096ace053ec4080d0a8ba1dd29f557aee6d6c0a3dda2946ff4d74f89bfd51783",
    )
)
_SECRET_MARKERS: tuple[str, ...] = (
    "api_key",
    "authorization",
    "credential",
    "password",
    "secret",
    "token",
)


def report_period_gaps_for_snapshot(snapshot_id: str) -> tuple[str, ...]:
    """Coverage adjudication for the exact incomplete 2026-11-19 income receipt."""
    if snapshot_id == (
        "snapshot:tushare:income_statement:sha256:"
        "cb34781756abe79a542fb5083799b8162255568739ac7f1d8dde8e74ba647b6b"
    ):
        return ("2025-12-31", "2026-06-30")
    return ()


def research_withdrawn_for_snapshot(snapshot_id: str) -> bool:
    """Test consumption eligibility without changing the retained observation."""
    return snapshot_id in _WITHDRAWN_FUND_SHARE_SNAPSHOTS


def _validate_text(field: str, value: str) -> None:
    if not value or value.strip() != value:
        msg = f"Invalid provider snapshot {field}: {value!r}"
        raise ValueError(msg)


def _validate_no_secret_metadata(metadata: tuple[tuple[str, str], ...]) -> None:
    for key, _value in metadata:
        normalized = key.casefold().replace("-", "_")
        if any(marker in normalized for marker in _SECRET_MARKERS):
            msg = f"provider snapshot metadata must not contain secret field {key!r}"
            raise ValueError(msg)


@dataclass(frozen=True)
class ProviderSnapshotDraft:
    """Provider response values used to derive an immutable snapshot ID."""

    dataset_id: str
    source: str
    request_start: str
    request_end: str
    schema_version: str
    checksum: str
    canonical_asset: DataAssetRef
    request_parameters_hash: str
    response_metadata: tuple[tuple[str, str], ...]
    row_count: int
    payload_uri: str | None
    payload_retained: bool
    created_at: datetime
    schema_fingerprint: str | None = None


@dataclass(frozen=True)
class ProviderSnapshot:
    """Immutable provider response evidence linked to one canonical asset."""

    snapshot_id: str
    dataset_id: str
    source: str
    request_start: str
    request_end: str
    schema_version: str
    checksum: str
    canonical_asset: DataAssetRef
    request_parameters_hash: str
    response_metadata: tuple[tuple[str, str], ...]
    row_count: int
    payload_uri: str | None
    payload_retained: bool
    created_at: datetime
    schema_fingerprint: str | None = None
    # 首次可见时间由 created_at 表示；后续相同内容的重观察只追加事件。
    observations: tuple[datetime, ...] = ()

    @property
    def source_ticker_scope(self) -> frozenset[str]:
        """Resolve retained request scope; an empty set denotes the market."""
        partitions = frozenset(
            key.removeprefix("source_ticker=")
            for key in self.canonical_asset.partition_keys
            if key.startswith("source_ticker=")
        )
        ticker = dict(self.response_metadata).get("source_ticker")
        if ticker is None:
            return partitions
        metadata_scope = frozenset((ticker,))
        if not ticker.strip() or (partitions and partitions != metadata_scope):
            raise ValueError("provider snapshot source ticker scope is inconsistent")
        return metadata_scope

    @property
    def market_wide(self) -> bool:
        """Only an unrestricted source request can attest market coverage."""
        metadata = dict(self.response_metadata)
        return not (
            self.source_ticker_scope
            or metadata.get("exchange")
            or metadata.get(FUND_PORTFOLIO_ROSTER_SCOPE)
            or any(
                key.startswith("exchange=")
                for key in self.canonical_asset.partition_keys
            )
        )

    def margin_observed_market_gap(self, trade_date: str) -> bool:
        """Recognize an explicit gap for a single observed market session."""
        rows = dict(self.response_metadata).get(MARGIN_VERIFIED_MARKET_ROWS, "")
        return (
            f"{trade_date}:0" in rows.split(",")
            and self.snapshot_id == self.expected_snapshot_id()
        )

    @property
    def margin_requalified_from(self) -> str | None:
        """Original retained source response of a later margin qualification."""
        return dict(self.response_metadata).get(REQUALIFIED_MARGIN_ORIGIN)

    @property
    def known_report_period_gaps(self) -> tuple[str, ...]:
        """Known gaps from adjudication of this exact receipt."""
        return report_period_gaps_for_snapshot(self.snapshot_id)

    @property
    def research_withdrawn(self) -> bool:
        """Deny new consumption of the exact adjudicated snapshot."""
        return research_withdrawn_for_snapshot(self.snapshot_id)

    @property
    def ambiguous_dividend_day(self) -> bool:
        """Old single-day market receipts do not identify the dividend date axis."""
        return (
            self.dataset_id == "dividend"
            and self.source == "tushare"
            and self.request_start == self.request_end
            and self.schema_version
            in {
                "fundamental.dividend.v1",
                "fundamental.dividend.v2",
                "fundamental.dividend.v3",
                "fundamental.dividend.v4",
            }
            and not self.source_ticker_scope
        )

    def __post_init__(self) -> None:
        """Validate source evidence without persisting provider secrets."""
        for field in (
            "snapshot_id",
            "dataset_id",
            "source",
            "request_start",
            "request_end",
            "schema_version",
            "checksum",
            "request_parameters_hash",
        ):
            _validate_text(field, str(getattr(self, field)))
        if self.source != self.source.lower():
            msg = f"Invalid provider snapshot source: {self.source!r}"
            raise ValueError(msg)
        if self.canonical_asset.dataset_id != self.dataset_id:
            msg = "provider snapshot canonical asset dataset must match dataset_id"
            raise ValueError(msg)
        try:
            request_start = date.fromisoformat(self.request_start)
            request_end = date.fromisoformat(self.request_end)
        except ValueError as error:
            msg = "provider snapshot request interval must use ISO dates"
            raise ValueError(msg) from error
        if request_end < request_start:
            raise ValueError("provider snapshot request_end precedes request_start")
        if self.row_count < 0:
            raise ValueError("provider snapshot row_count must be non-negative")
        if self.created_at.tzinfo is None:
            raise ValueError("provider snapshot created_at must be timezone-aware")
        _validate_observations(self.observations, self.created_at)
        if len({key for key, _value in self.response_metadata}) != len(
            self.response_metadata
        ):
            raise ValueError("provider snapshot response metadata has duplicate keys")
        _validate_no_secret_metadata(self.response_metadata)
        if self.payload_retained and not self.payload_uri:
            raise ValueError("retained provider snapshot requires payload_uri")

    @classmethod
    def create(cls, draft: ProviderSnapshotDraft) -> ProviderSnapshot:
        """Create a snapshot with a deterministic provider-specific identity."""
        placeholder = cls(
            snapshot_id="pending",
            dataset_id=draft.dataset_id,
            source=draft.source,
            request_start=draft.request_start,
            request_end=draft.request_end,
            schema_version=draft.schema_version,
            checksum=draft.checksum,
            canonical_asset=draft.canonical_asset,
            request_parameters_hash=draft.request_parameters_hash,
            response_metadata=tuple(sorted(draft.response_metadata)),
            row_count=draft.row_count,
            payload_uri=draft.payload_uri,
            payload_retained=draft.payload_retained,
            created_at=draft.created_at,
        )
        return cls(
            snapshot_id=placeholder.expected_snapshot_id(),
            dataset_id=placeholder.dataset_id,
            source=placeholder.source,
            request_start=placeholder.request_start,
            request_end=placeholder.request_end,
            schema_version=placeholder.schema_version,
            checksum=placeholder.checksum,
            canonical_asset=placeholder.canonical_asset,
            request_parameters_hash=placeholder.request_parameters_hash,
            response_metadata=placeholder.response_metadata,
            row_count=placeholder.row_count,
            payload_uri=placeholder.payload_uri,
            payload_retained=placeholder.payload_retained,
            created_at=placeholder.created_at,
            schema_fingerprint=draft.schema_fingerprint,
        )

    def expected_snapshot_id(self) -> str:
        """Return the identity mandated by the R2 provider snapshot contract."""
        metadata = dict(self.response_metadata)
        scope = metadata.get(
            FUND_PORTFOLIO_ROSTER_SCOPE
        ) or margin_market_identity_scope(metadata.get(MARGIN_VERIFIED_MARKET_ROWS))
        if scope is None and metadata.get("identity_scope") == "source_ticker":
            scope = metadata.get("source_ticker")
        elif scope is None and (
            legacy_days := metadata.get(_LEGACY_MARGIN_MARKET_TRADE_DATES)
        ):
            scope = f"{_LEGACY_MARGIN_MARKET_TRADE_DATES}={legacy_days}"
        if metadata.get(SNAPSHOT_WRITE_QUALITY_BASIS) == EQUIVALENT_QUALITY_BASIS:
            scope = equivalent_quality_identity_scope(scope)
        if origin := metadata.get(REQUALIFIED_MARGIN_ORIGIN):
            scope = f"{scope or ''}:{REQUALIFIED_MARGIN_ORIGIN}={origin}"
        if quote_snapshot := metadata.get(FUND_SHARE_QUOTE_SNAPSHOT):
            scope = fund_share_quote_scope(quote_snapshot)
        return snapshot_identity(
            self.dataset_id,
            self.source,
            self.request_start,
            self.request_end,
            self.schema_version,
            self.checksum,
            scope=scope,
        )


def _validate_observations(
    observations: tuple[datetime, ...], created_at: datetime
) -> None:
    """Observation events are timezone-aware and never predate visibility."""
    for observed in observations:
        if observed.tzinfo is None:
            raise ValueError("provider snapshot observations must be timezone-aware")
        if observed < created_at:
            raise ValueError("provider snapshot observation precedes created_at")


def fund_share_quote_scope(quote_snapshot: str) -> str:
    """Keep a revised quote denominator distinct even for identical share rows."""
    return f"{FUND_SHARE_QUOTE_SNAPSHOT}={quote_snapshot}"


def request_parameters_hash(
    dataset: str, source: str, start: str, end: str, ticker: str | None
) -> str:
    """Bind an ingestion request to its date window and optional provider ticker."""
    fields = orjson.dumps([dataset, source, start, end, ticker])
    return f"sha256:{hashlib.sha256(fields).hexdigest()}"


def snapshot_identity(
    dataset_id: str,
    source: str,
    request_start: str,
    request_end: str,
    schema_version: str,
    checksum: str,
    *,
    scope: str | None = None,
) -> str:
    """Derive the deterministic provider snapshot identity before creation."""
    fields = [dataset_id, source, request_start, request_end, schema_version, checksum]
    if scope is not None:
        fields.append(scope)
    payload = orjson.dumps(fields)
    digest = hashlib.sha256(payload).hexdigest()
    return f"snapshot:{source}:{dataset_id}:sha256:{digest}"


def margin_market_identity_scope(verified_rows: str | None) -> str | None:
    """Bind per-session row counts or an incomplete market observation."""
    if verified_rows is None:
        return None
    return f"{MARGIN_VERIFIED_MARKET_ROWS}={verified_rows}"


def equivalent_quality_identity_scope(scope: str | None) -> str:
    """Give newly attested equivalent writes a separate receipt from legacy bytes."""
    return f"{SNAPSHOT_WRITE_QUALITY_BASIS}={EQUIVALENT_QUALITY_BASIS}:{scope or ''}"


@runtime_checkable
class ProviderSnapshotReader(Protocol):
    """Read immutable provider snapshots."""

    def get_snapshot(self, snapshot_id: str) -> ProviderSnapshot | None:
        """Return one snapshot by deterministic ID."""
        ...

    def get_observed_at(self, snapshot_id: str) -> datetime | None:
        """Return the first recorded local catalog observation, if known."""
        ...

    def get_predecessor(self, snapshot_id: str) -> str | None:
        """Return the prior observed content identity, if recorded."""
        ...

    def list_snapshots(
        self,
        *,
        dataset_id: str | None = None,
        source: str | None = None,
        canonical_asset: DataAssetRef | None = None,
        covering_date: date | None = None,
        dataset_ids: tuple[str, ...] | None = None,
    ) -> tuple[ProviderSnapshot, ...]:
        """List snapshots filtered by identity and inclusive request date."""
        ...


@runtime_checkable
class SourceObservationLinkReader(Protocol):
    """Read the raw acquisitions bound to an immutable snapshot."""

    def get_raw_observation_ids(
        self, snapshot_id: str, *, observed_before: datetime | None = None
    ) -> tuple[str, ...]: ...

    def get_raw_observation_batches(
        self, snapshot_id: str
    ) -> tuple[tuple[str, ...], ...]: ...


@runtime_checkable
class ProviderSnapshotWriter(Protocol):
    """Append immutable provider snapshots."""

    def append_snapshot(self, snapshot: ProviderSnapshot) -> None:
        """Append immutable snapshot evidence idempotently."""
        ...
