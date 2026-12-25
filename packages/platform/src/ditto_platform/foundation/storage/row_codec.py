"""Strict boundary decoders for SQLite row mappings (Parse, don't validate)."""

from __future__ import annotations

__all__ = [
    "row_float",
    "row_int",
    "row_opt_float",
    "row_opt_int",
    "row_opt_str",
    "row_str",
]


def row_str(value: object) -> str:
    """Decode a required SQLite cell as ``str`` (rejecting ``None``)."""
    if value is None:
        raise ValueError("Expected non-null SQLite text value")
    return value if isinstance(value, str) else str(value)


def row_opt_str(value: object) -> str | None:
    """Decode an optional SQLite cell as ``str | None``."""
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def row_int(value: object) -> int:
    """Decode a required SQLite cell as ``int`` (rejecting ``bool`` and ``None``)."""
    if value is None or isinstance(value, bool):
        raise ValueError(f"Expected SQLite integer, got {value!r}")
    if isinstance(value, int):
        return value
    return int(str(value))


def row_opt_int(value: object) -> int | None:
    """Decode an optional SQLite cell as ``int | None`` (rejecting ``bool``)."""
    if value is None:
        return None
    return row_int(value)


def row_float(value: object) -> float:
    """Decode a required SQLite cell as ``float`` (rejecting ``bool`` and ``None``)."""
    if value is None or isinstance(value, bool):
        raise ValueError(f"Expected SQLite real/numeric value, got {value!r}")
    if isinstance(value, int | float):
        return float(value)
    return float(str(value))


def row_opt_float(value: object) -> float | None:
    """Decode an optional SQLite cell as ``float | None`` (rejecting ``bool``)."""
    if value is None:
        return None
    return row_float(value)
