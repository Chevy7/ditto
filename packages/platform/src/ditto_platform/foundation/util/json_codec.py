"""Canonical stdlib JSON codec primitives (single-track JSON replacing orjson)."""

from __future__ import annotations

import dataclasses
import json
import math
import re
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from enum import Enum
from typing import Any, NoReturn

_COMPACT_SEPARATORS = (",", ":")
_INDENT_SEPARATORS = (",", ": ")
_ZERO_OFFSET = timedelta(0)
_ORJSON_FIXED_POINT_EXP = 5
# Branch 1 consumes complete JSON string literals verbatim so branch 2 only ever
# matches numeric exponent tokens outside strings.
_JSON_STRING_OR_SMALL_EXP_RE = re.compile(
    r'"(?:\\.|[^"\\])*"|(-?\d+(?:\.\d+)?)e-0([1-9])(?![0-9])'
)

__all__ = [
    "json_dumps",
    "json_dumps_bytes",
    "json_loads",
    "legacy_orjson_compat_bytes",
]


def _reject_non_finite_constant(token: str) -> NoReturn:
    msg = f"Non-standard JSON constant {token!r} is not allowed"
    raise json.JSONDecodeError(msg, token, 0)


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


def _normalize_keys(value: object, *, utc_z: bool, seen: set[int]) -> object:
    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError("Circular reference detected")
        seen.add(obj_id)
        try:
            return {
                _stringify_key(k, utc_z=utc_z): _normalize_keys(
                    v, utc_z=utc_z, seen=seen
                )
                for k, v in value.items()
            }
        finally:
            seen.discard(obj_id)
    if isinstance(value, list):
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError("Circular reference detected")
        seen.add(obj_id)
        try:
            return [_normalize_keys(item, utc_z=utc_z, seen=seen) for item in value]
        finally:
            seen.discard(obj_id)
    if isinstance(value, tuple):
        return tuple(_normalize_keys(item, utc_z=utc_z, seen=seen) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError("Circular reference detected")
        seen.add(obj_id)
        try:
            return {
                field.name: _normalize_keys(
                    getattr(value, field.name), utc_z=utc_z, seen=seen
                )
                for field in dataclasses.fields(value)
            }
        finally:
            seen.discard(obj_id)
    return value


def _sanitize_container(
    value: object,
    *,
    seen: set[int],
    default: Callable[[object], object] | None,
) -> object:
    obj_id = id(value)
    if obj_id in seen:
        raise ValueError("Circular reference detected")
    seen.add(obj_id)
    try:
        if isinstance(value, Mapping):
            return {
                k: _sanitize_non_finite(v, seen=seen, default=default)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [
                _sanitize_non_finite(item, seen=seen, default=default) for item in value
            ]
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return {
                field.name: _sanitize_non_finite(
                    getattr(value, field.name), seen=seen, default=default
                )
                for field in dataclasses.fields(value)
            }
        return value
    finally:
        seen.discard(obj_id)


def _sanitize_non_finite(
    value: object,
    *,
    seen: set[int],
    default: Callable[[object], object] | None,
) -> object:
    if isinstance(value, float):
        return None if not math.isfinite(value) else value
    if isinstance(value, Enum):
        return _sanitize_non_finite(value.value, seen=seen, default=default)
    if isinstance(value, tuple):
        return tuple(
            _sanitize_non_finite(item, seen=seen, default=default) for item in value
        )
    if isinstance(value, (Mapping, list)) or (
        dataclasses.is_dataclass(value) and not isinstance(value, type)
    ):
        return _sanitize_container(value, seen=seen, default=default)
    if default is not None and not isinstance(
        value, (str, int, bool, type(None), datetime, date, time, uuid.UUID)
    ):
        return _sanitize_non_finite(default(value), seen=seen, default=None)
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
    target = _normalize_keys(value, utc_z=utc_z, seen=set()) if non_str_keys else value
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
    except ValueError as exc:
        if "Circular reference" in str(exc):
            raise
        sanitized = _sanitize_non_finite(target, seen=set(), default=default)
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


def legacy_orjson_compat_bytes(value: object) -> bytes:
    """
    Render sorted compact JSON bytes matching historical ryu float formatting.

    Rewrites only numeric exponent tokens outside JSON strings (``1e-05`` ->
    ``0.00001`` and ``1e-06``..``1e-09`` -> ``1e-6``..``1e-9``, preserving signs)
    for read-boundary hash compatibility with records persisted before local-225.
    """
    rendered = json_dumps(value, sort_keys=True)

    def _replace(match: re.Match[str]) -> str:
        mantissa = match.group(1)
        if mantissa is None:
            return match.group(0)
        exp = int(match.group(2))
        if exp == _ORJSON_FIXED_POINT_EXP:
            sign = "-" if mantissa.startswith("-") else ""
            digits = mantissa.lstrip("-").replace(".", "")
            return f"{sign}0.{'0' * (exp - 1)}{digits}".rstrip("0")
        return f"{mantissa}e-{exp}"

    return _JSON_STRING_OR_SMALL_EXP_RE.sub(_replace, rendered).encode("utf-8")


def _strict_json_loads(data: str | bytes | bytearray) -> object:
    if isinstance(data, (bytes, bytearray)):
        try:
            text = bytes(data).decode("utf-8")
        except UnicodeDecodeError as exc:
            msg = f"Invalid UTF-8 in JSON input: {exc.reason}"
            raise json.JSONDecodeError(msg, "", 0) from exc
    else:
        text = data
    return json.loads(text, parse_constant=_reject_non_finite_constant)


# Typed at module level so callers retain dynamic JSON indexing without ANN401.
json_loads: Callable[[str | bytes | bytearray], Any] = _strict_json_loads
