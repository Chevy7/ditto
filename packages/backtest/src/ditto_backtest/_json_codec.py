"""Internal stdlib JSON codec for ditto_backtest (Bridge #2 isolates ditto_platform)."""

from __future__ import annotations

import dataclasses
import json
import math
import uuid
from collections.abc import Mapping
from datetime import date, datetime, time
from enum import Enum

_COMPACT_SEPARATORS = (",", ":")
_INDENT_SEPARATORS = (",", ": ")


def _default_encode(obj: object) -> object:
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, uuid.UUID):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {
            field.name: getattr(obj, field.name) for field in dataclasses.fields(obj)
        }
    msg = f"Object of type {type(obj).__name__} is not JSON serializable"
    raise TypeError(msg)


def _sanitize_non_finite(value: object) -> object:
    if isinstance(value, float):
        return None if not math.isfinite(value) else value
    if isinstance(value, Mapping):
        return {k: _sanitize_non_finite(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_non_finite(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_non_finite(item) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _sanitize_non_finite(getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    return value


def backtest_json_dumps(
    value: object,
    *,
    sort_keys: bool = False,
    indent: int | None = None,
) -> str:
    """Serialize backtest payloads/dataclasses/dates to canonical UTF-8 JSON."""
    separators = _COMPACT_SEPARATORS if indent is None else _INDENT_SEPARATORS
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            separators=separators,
            sort_keys=sort_keys,
            indent=indent,
            allow_nan=False,
            default=_default_encode,
        )
    except ValueError:
        return json.dumps(
            _sanitize_non_finite(value),
            ensure_ascii=False,
            separators=separators,
            sort_keys=sort_keys,
            indent=indent,
            allow_nan=False,
            default=_default_encode,
        )


def backtest_json_dumps_bytes(
    value: object,
    *,
    sort_keys: bool = False,
    indent: int | None = None,
) -> bytes:
    """Serialize backtest payloads to canonical UTF-8 JSON bytes."""
    return backtest_json_dumps(value, sort_keys=sort_keys, indent=indent).encode(
        "utf-8"
    )
