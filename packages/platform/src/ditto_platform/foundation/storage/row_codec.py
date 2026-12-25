"""Strict boundary decoders for SQLite row mappings (Parse, don't validate)."""

from __future__ import annotations

import math

__all__ = [
    "row_float",
    "row_int",
    "row_opt_float",
    "row_opt_int",
    "row_opt_str",
    "row_str",
]


def row_str(value: object) -> str:
    """Decode a required SQLite ``TEXT`` cell as ``str``."""
    if not isinstance(value, str):
        raise ValueError(f"Expected SQLite TEXT str, got {type(value).__name__}")
    return value


def row_opt_str(value: object) -> str | None:
    """Decode an optional SQLite ``TEXT`` cell as ``str | None``."""
    if value is None:
        return None
    return row_str(value)


def row_int(value: object) -> int:
    """Decode a required SQLite cell as ``int`` (rejecting ``bool`` and ``None``)."""
    if value is None or isinstance(value, bool):
        raise ValueError(f"Expected SQLite integer, got {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value)
    raise ValueError(f"Expected SQLite integer, got {type(value).__name__}")


def row_opt_int(value: object) -> int | None:
    """Decode an optional SQLite cell as ``int | None`` (rejecting ``bool``)."""
    if value is None:
        return None
    return row_int(value)


def row_float(value: object) -> float:
    """Decode a required SQLite cell as finite ``float`` (rejecting ``bool``)."""
    if value is None or isinstance(value, bool):
        raise ValueError(f"Expected SQLite real/numeric value, got {value!r}")
    if isinstance(value, int | float | str):
        result = float(value)
    else:
        type_name = type(value).__name__
        raise ValueError(f"Expected SQLite real/numeric value, got {type_name}")
    if not math.isfinite(result):
        raise ValueError(f"Expected finite SQLite float, got {result!r}")
    return result


def row_opt_float(value: object) -> float | None:
    """Decode an optional SQLite cell as finite ``float | None``."""
    if value is None:
        return None
    return row_float(value)
