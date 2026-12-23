"""Canonical stdlib JSON codec primitives (single-track JSON replacing orjson)."""

from __future__ import annotations

import dataclasses
import json
import math
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from enum import Enum

_COMPACT_SEPARATORS = (",", ":")
_INDENT_SEPARATORS = (",", ": ")
_ZERO_OFFSET = timedelta(0)

__all__ = [
    "json_dumps",
    "json_dumps_bytes",
    "json_loads",
]


def _format_datetime(value: datetime, *, utc_z: bool) -> str:
    if utc_z and value.tzinfo is not None and value.utcoffset() == _ZERO_OFFSET:
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return value.isoformat()


def _stringify_key(key: object, *, utc_z: bool) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, datetime):
        return _format_datetime(key, utc_z=utc_z)
    if isinstance(key, (date, time)):
        return key.isoformat()
    if isinstance(key, Enum):
        return str(key.value)
    return str(key)


def _normalize_keys(value: object, *, utc_z: bool) -> object:
    if isinstance(value, Mapping):
        return {
            _stringify_key(k, utc_z=utc_z): _normalize_keys(v, utc_z=utc_z)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_normalize_keys(item, utc_z=utc_z) for item in value]
    if isinstance(value, tuple):
        return tuple(_normalize_keys(item, utc_z=utc_z) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _normalize_keys(getattr(value, field.name), utc_z=utc_z)
            for field in dataclasses.fields(value)
        }
    return value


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


def _build_default(
    *,
    utc_z: bool,
    fallback: Callable[[object], object] | None,
) -> Callable[[object], object]:
    def _encode(obj: object) -> object:
        if isinstance(obj, datetime):
            return _format_datetime(obj, utc_z=utc_z)
        if isinstance(obj, (date, time)):
            return obj.isoformat()
        if isinstance(obj, uuid.UUID):
            return str(obj)
        if isinstance(obj, Enum):
            return obj.value
        if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
            return {
                field.name: getattr(obj, field.name)
                for field in dataclasses.fields(obj)
            }
        if fallback is not None:
            return fallback(obj)
        msg = f"Object of type {type(obj).__name__} is not JSON serializable"
        raise TypeError(msg)

    return _encode


def json_dumps(
    value: object,
    *,
    sort_keys: bool = False,
    indent: int | None = None,
    non_str_keys: bool = False,
    utc_z: bool = False,
    append_newline: bool = False,
    default: Callable[[object], object] | None = None,
) -> str:
    """Serialize ``value`` to canonical UTF-8 JSON ``str`` using stdlib ``json``."""
    target = _normalize_keys(value, utc_z=utc_z) if non_str_keys else value
    separators = _COMPACT_SEPARATORS if indent is None else _INDENT_SEPARATORS
    encoder_default = _build_default(utc_z=utc_z, fallback=default)
    try:
        rendered = json.dumps(
            target,
            ensure_ascii=False,
            separators=separators,
            sort_keys=sort_keys,
            indent=indent,
            allow_nan=False,
            default=encoder_default,
        )
    except ValueError:
        sanitized = _sanitize_non_finite(target)
        rendered = json.dumps(
            sanitized,
            ensure_ascii=False,
            separators=separators,
            sort_keys=sort_keys,
            indent=indent,
            allow_nan=False,
            default=encoder_default,
        )
    return f"{rendered}\n" if append_newline else rendered


def json_dumps_bytes(
    value: object,
    *,
    sort_keys: bool = False,
    indent: int | None = None,
    non_str_keys: bool = False,
    utc_z: bool = False,
    append_newline: bool = False,
    default: Callable[[object], object] | None = None,
) -> bytes:
    """Serialize ``value`` to canonical UTF-8 JSON ``bytes`` using stdlib ``json``."""
    return json_dumps(
        value,
        sort_keys=sort_keys,
        indent=indent,
        non_str_keys=non_str_keys,
        utc_z=utc_z,
        append_newline=append_newline,
        default=default,
    ).encode("utf-8")


json_loads = json.loads
