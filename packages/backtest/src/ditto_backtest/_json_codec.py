"""Internal stdlib JSON codec for ditto_backtest (Bridge #2 isolates ditto_platform)."""

from __future__ import annotations

import dataclasses
import json
import math
import uuid
from collections.abc import Mapping
from datetime import date, datetime, time
from enum import Enum
from typing import NoReturn

_COMPACT_SEPARATORS = (",", ":")
_INDENT_SEPARATORS = (",", ": ")


def _reject_non_finite_constant(token: str) -> NoReturn:
    msg = f"Non-standard JSON constant {token!r} is not allowed"
    raise json.JSONDecodeError(msg, token, 0)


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


def _sanitize_container(value: object, *, seen: set[int]) -> object:
    obj_id = id(value)
    if obj_id in seen:
        raise ValueError("Circular reference detected")
    seen.add(obj_id)
    try:
        if isinstance(value, Mapping):
            return {k: _sanitize_non_finite(v, seen=seen) for k, v in value.items()}
        if isinstance(value, list):
            return [_sanitize_non_finite(item, seen=seen) for item in value]
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return {
                field.name: _sanitize_non_finite(getattr(value, field.name), seen=seen)
                for field in dataclasses.fields(value)
            }
        return value
    finally:
        seen.discard(obj_id)


def _sanitize_non_finite(value: object, *, seen: set[int]) -> object:
    if isinstance(value, float):
        return None if not math.isfinite(value) else value
    if isinstance(value, Enum):
        return _sanitize_non_finite(value.value, seen=seen)
    if isinstance(value, tuple):
        return tuple(_sanitize_non_finite(item, seen=seen) for item in value)
    if isinstance(value, (Mapping, list)) or (
        dataclasses.is_dataclass(value) and not isinstance(value, type)
    ):
        return _sanitize_container(value, seen=seen)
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
    except ValueError as exc:
        if "Circular reference" in str(exc):
            raise
        return json.dumps(
            _sanitize_non_finite(value, seen=set()),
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


def backtest_json_loads(data: str | bytes | bytearray) -> object:
    """Strictly parse RFC 8259 JSON (rejects NaN/Infinity and invalid UTF-8)."""
    if isinstance(data, (bytes, bytearray)):
        try:
            text = bytes(data).decode("utf-8")
        except UnicodeDecodeError as exc:
            msg = f"Invalid UTF-8 in JSON input: {exc.reason}"
            raise json.JSONDecodeError(msg, "", 0) from exc
    else:
        text = data
    return json.loads(text, parse_constant=_reject_non_finite_constant)
