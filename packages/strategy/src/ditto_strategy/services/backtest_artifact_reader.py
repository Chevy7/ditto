"""
BacktestArtifactReader — 回测产物文件读取服务，封装 parquet/json 文件 I/O.

将文件系统访问从 App 层下沉到 Data 层，遵循分层架构约束。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import polars as pl

__all__ = ["BacktestArtifactReader", "BacktestArtifactReaderProtocol"]


@runtime_checkable
class BacktestArtifactReaderProtocol(Protocol):
    """回测产物文件读取协议."""

    def read_json(self, file_path: str | bytes) -> dict[str, Any] | None:
        """Read JSON from a file path or verified bytes."""
        ...

    def read_parquet(self, file_path: str | bytes) -> pl.DataFrame | None:
        """Read Parquet from a file path or verified bytes."""
        ...

    def exists(self, file_path: str) -> bool:
        """检查文件是否存在."""
        ...


class BacktestArtifactReader:
    """回测产物文件读取服务 — 封装 JSON/Parquet 文件 I/O."""

    def read_json(self, file_path: str | bytes) -> dict[str, Any] | None:
        """
        读取 JSON 文件，文件不存在时返回 None.

        Args:
            file_path: JSON 路径或已核验的字节.

        Returns:
            解析后的字典，文件不存在时返回 None.

        """
        if isinstance(file_path, bytes):
            try:
                return json.loads(file_path.decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise json.JSONDecodeError("Invalid UTF-8", "", 0) from exc
        path = Path(file_path)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_bytes().decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise json.JSONDecodeError("Invalid UTF-8", "", 0) from exc

    def read_parquet(self, file_path: str | bytes) -> pl.DataFrame | None:
        """
        读取 Parquet 文件，文件不存在时返回 None.

        Args:
            file_path: Parquet 路径或已核验的字节.

        Returns:
            读取到的 DataFrame，文件不存在时返回 None.

        """
        if isinstance(file_path, bytes):
            return pl.read_parquet(file_path)
        path = Path(file_path)
        if not path.exists():
            return None
        return pl.read_parquet(path)

    def exists(self, file_path: str) -> bool:
        """
        检查文件是否存在.

        Args:
            file_path: 文件路径.

        Returns:
            文件存在返回 True.

        """
        return Path(file_path).exists()
