"""Generic storage infrastructure shared across packages."""

from ditto_platform.foundation.storage.parquet_store import ParquetStore
from ditto_platform.foundation.storage.parquet_write import (
    CORRECTION_FLAG_COLUMN,
    MergeResult,
)
from ditto_platform.foundation.storage.partition_strategy import (
    PartitionStrategy,
    YearlyPartition,
)
from ditto_platform.foundation.storage.protocols import (
    DatasetReader,
    DatasetWriter,
    SqliteReader,
    SqliteWriter,
)
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_platform.foundation.storage.types import (
    OnDuplicate,
    WriteResult,
    WriteStoreResult,
)
from ditto_platform.foundation.storage.workstation_backup import (
    acquire_server_runtime_lock,
    latest_workstation_backup_receipt,
    server_runtime_lock_path,
)

__all__ = [
    "CORRECTION_FLAG_COLUMN",
    "DatasetReader",
    "DatasetWriter",
    "MergeResult",
    "OnDuplicate",
    "ParquetStore",
    "PartitionStrategy",
    "SQLiteClient",
    "SqliteReader",
    "SqliteWriter",
    "WriteResult",
    "WriteStoreResult",
    "YearlyPartition",
    "acquire_server_runtime_lock",
    "latest_workstation_backup_receipt",
    "server_runtime_lock_path",
]
