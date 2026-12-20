"""Pure AIP-140 rate/ratio unit conversion and domain-boundary mapping helpers."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import fields as dc_fields
from dataclasses import is_dataclass
from decimal import Decimal

_HUNDRED = Decimal("100")
_DEC_RATE_Q = Decimal("0.000001")


def pct_to_rate(value: float | None) -> float | None:
    """Convert a 0..100 percentage value to a 0..1 decimal rate."""
    if value is None:
        return None
    return round(float(value) / 100.0, 8)


def pct_to_rate_required(value: float) -> float:
    """Convert a non-null 0..100 percentage value to a 0..1 decimal rate."""
    return round(float(value) / 100.0, 8)


def rate_to_pct(value: float | None) -> float | None:
    """Convert a 0..1 decimal rate to a 0..100 percentage value for legacy domains."""
    if value is None:
        return None
    return round(float(value) * 100.0, 8)


def decimal_pct_to_rate(value: Decimal) -> Decimal:
    """Convert a 0..100 Decimal percentage to a 0..1 Decimal rate."""
    return (value / _HUNDRED).quantize(_DEC_RATE_Q)


def to_decimal(value: Decimal | float | int | str | None) -> Decimal | None:
    """Normalize numeric values into Decimal for exact monetary wire serialization."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _extract_mapping(data: object) -> dict[str, object] | None:
    if isinstance(data, Mapping):
        return {str(k): v for k, v in data.items()}
    if is_dataclass(data) and not isinstance(data, type):
        return {f.name: getattr(data, f.name) for f in dc_fields(data)}
    model_fields = getattr(type(data), "model_fields", None)
    if isinstance(model_fields, Mapping):
        return {str(k): getattr(data, str(k)) for k in model_fields}
    if hasattr(data, "__dict__"):
        return {k: v for k, v in vars(data).items() if not k.startswith("_")}
    return None


def _apply_renames(payload: dict[str, object], renames: Mapping[str, str]) -> None:
    for old_key, new_key in renames.items():
        if new_key not in payload and old_key in payload:
            payload[new_key] = payload.pop(old_key)
        elif old_key in payload and old_key != new_key:
            payload.pop(old_key, None)


def _apply_pct_to_rate(payload: dict[str, object], fields: Mapping[str, str]) -> None:
    for old_key, new_key in fields.items():
        if new_key not in payload and old_key in payload:
            raw = payload.pop(old_key)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                payload[new_key] = round(float(raw) / 100.0, 8)
            else:
                payload[new_key] = raw
        elif old_key in payload and old_key != new_key:
            payload.pop(old_key, None)


def _convert_decimal_pct(raw: object) -> object:
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        return decimal_pct_to_rate(raw)
    if isinstance(raw, (int, float, str)) and not isinstance(raw, bool):
        return decimal_pct_to_rate(Decimal(str(raw)))
    return raw


def _apply_decimal_pct_to_rate(
    payload: dict[str, object], fields: Mapping[str, str]
) -> None:
    for old_key, new_key in fields.items():
        if new_key not in payload and old_key in payload:
            payload[new_key] = _convert_decimal_pct(payload.pop(old_key))
        elif old_key in payload and old_key != new_key:
            payload.pop(old_key, None)


def _apply_decimals(
    payload: dict[str, object], decimal_fields: Collection[str]
) -> None:
    for key in decimal_fields:
        raw = payload.get(key)
        if (
            raw is not None
            and isinstance(raw, (int, float, str))
            and not isinstance(raw, bool)
        ):
            payload[key] = Decimal(str(raw))


def map_domain_payload(
    data: object,
    *,
    renames: Mapping[str, str] | None = None,
    pct_to_rate_fields: Mapping[str, str] | None = None,
    decimal_pct_to_rate_fields: Mapping[str, str] | None = None,
    decimal_fields: Collection[str] = (),
    drop_keys: Collection[str] = (),
) -> object:
    """
    Map legacy domain object/dict attributes to canonical AIP-140 wire fields.

    Only applies conversion when the target canonical field is absent and the
    legacy source key is present, so direct construction with canonical fields
    never double-scales.
    """
    payload = _extract_mapping(data)
    if payload is None:
        return data
    if renames:
        _apply_renames(payload, renames)
    if pct_to_rate_fields:
        _apply_pct_to_rate(payload, pct_to_rate_fields)
    if decimal_pct_to_rate_fields:
        _apply_decimal_pct_to_rate(payload, decimal_pct_to_rate_fields)
    if decimal_fields:
        _apply_decimals(payload, decimal_fields)
    for key in drop_keys:
        payload.pop(key, None)
    return payload
