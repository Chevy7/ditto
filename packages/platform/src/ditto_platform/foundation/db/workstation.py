"""Nominal DI binding token for the consolidated RPO=0 ``workstation.sqlite`` pool."""

from __future__ import annotations

from dataclasses import dataclass

from ditto_platform.foundation.db.sqlite_pool import SQLitePool

__all__ = ["WorkstationDatabase"]


@dataclass(frozen=True, slots=True)
class WorkstationDatabase:
    """Nominal workstation database binding selected by the composition root."""

    pool: SQLitePool
    schema_initialized: bool = False
