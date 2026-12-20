"""Domain contracts and ports for custom factors and external alpha signals."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol, runtime_checkable

__all__ = [
    "CustomFactorInput",
    "CustomFactorRow",
    "CustomFactorStorePort",
    "ExternalAlphaSignalInput",
    "ExternalAlphaSignalRow",
    "ExternalAlphaSignalStorePort",
]


@dataclass(frozen=True, slots=True)
class CustomFactorInput:
    """Input payload for persisting a custom factor in ``workstation.sqlite``."""

    name: str
    expression: str
    asset_class: Literal["stock", "etf"] = "stock"
    category: str = "custom"
    description: str = ""
    tags: tuple[str, ...] = ()
    last_ic: float | None = None
    last_icir: float | None = None
    factor_id: str | None = None


@dataclass(frozen=True, slots=True)
class CustomFactorRow:
    """Persisted custom factor library entry from ``custom_factors``."""

    factor_id: str
    name: str
    expression: str
    asset_class: Literal["stock", "etf"]
    category: str
    description: str
    tags: tuple[str, ...]
    last_ic: float | None
    last_icir: float | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ExternalAlphaSignalInput:
    """Input payload for registering a PIT-validated external signal file."""

    signal_name: str
    storage_path: str
    file_format: Literal["parquet", "csv"]
    asset_class: Literal["stock", "etf"] = "stock"
    description: str = ""
    row_count: int = 0
    instrument_count: int = 0
    min_trade_date: date | None = None
    max_trade_date: date | None = None
    has_available_at: bool = False
    checksum_sha256: str = ""


@dataclass(frozen=True, slots=True)
class ExternalAlphaSignalRow:
    """Registered external alpha signal table metadata in ``external_alpha_signals``."""

    signal_name: str
    storage_path: str
    file_format: Literal["parquet", "csv"]
    asset_class: Literal["stock", "etf"]
    description: str
    row_count: int
    instrument_count: int
    min_trade_date: date | None
    max_trade_date: date | None
    has_available_at: bool
    checksum_sha256: str
    registered_at: str
    updated_at: str


@runtime_checkable
class CustomFactorStorePort(Protocol):
    """Port for persisting and querying user-authored custom factor expressions."""

    def upsert_custom_factor(self, entry: CustomFactorInput) -> CustomFactorRow:
        """Create or update a persistent custom factor expression."""
        ...

    def get_custom_factor(self, factor_id: str) -> CustomFactorRow | None:
        """Fetch one persisted custom factor by id."""
        ...

    def list_custom_factors(
        self,
        *,
        asset_class: Literal["stock", "etf"] | None = None,
    ) -> list[CustomFactorRow]:
        """List persistent custom factors ordered newest-first."""
        ...

    def delete_custom_factor(self, factor_id: str) -> bool:
        """Delete one persisted custom factor by id."""
        ...


@runtime_checkable
class ExternalAlphaSignalStorePort(Protocol):
    """Port for registering and querying external alpha signal files."""

    def upsert_external_signal(
        self,
        entry: ExternalAlphaSignalInput,
    ) -> ExternalAlphaSignalRow:
        """Register or update a PIT-validated external alpha signal table."""
        ...

    def get_external_signal(self, signal_name: str) -> ExternalAlphaSignalRow | None:
        """Fetch one registered external alpha signal by name."""
        ...

    def list_external_signals(self) -> list[ExternalAlphaSignalRow]:
        """List all registered external alpha signals ordered by name."""
        ...

    def delete_external_signal(self, signal_name: str) -> bool:
        """Unregister an external alpha signal without deleting user files on disk."""
        ...
