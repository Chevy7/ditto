"""Unit tests for canonical stdlib JSON codec primitives."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from enum import Enum

import pytest
from ditto_platform.foundation.primitives.io import canonical_json_bytes
from ditto_platform.foundation.primitives.json_codec import (
    json_dumps,
    json_dumps_bytes,
    json_loads,
    legacy_orjson_compat_bytes,
)


class _SampleEnum(Enum):
    ALPHA = "alpha"


@dataclass(frozen=True, slots=True)
class _NestedPayload:
    trade_date: date
    recorded_at: datetime
    marker: _SampleEnum
    trace_id: uuid.UUID


def test_json_dumps_compact_utf8_and_sorted_keys() -> None:
    payload = {"b": "中文", "a": [1, 2, {"d": True, "c": None}]}
    rendered = json_dumps(payload, sort_keys=True)
    assert rendered == '{"a":[1,2,{"c":null,"d":true}],"b":"中文"}'
    assert json_dumps_bytes(payload, sort_keys=True) == rendered.encode("utf-8")
    assert canonical_json_bytes(payload) == rendered.encode("utf-8")


def test_json_dumps_indent_and_append_newline() -> None:
    rendered = json_dumps({"b": 2, "a": 1}, sort_keys=True, indent=2)
    assert rendered == '{\n  "a": 1,\n  "b": 2\n}'
    with_newline = json_dumps_bytes({"a": 1}, append_newline=True)
    assert with_newline == b'{"a":1}\n'


def test_json_dumps_dataclass_temporal_utc_z_and_uuid() -> None:
    item = _NestedPayload(
        trade_date=date(2026, 12, 24),
        recorded_at=datetime(2026, 12, 24, 9, 30, 0, tzinfo=UTC),
        marker=_SampleEnum.ALPHA,
        trace_id=uuid.UUID("12345678-1234-5678-1234-567812345678"),
    )
    rendered_iso = json_dumps(
        {"item": item, "clock": time(9, 30, 0)},
        sort_keys=True,
    )
    assert json_loads(rendered_iso) == {
        "clock": "09:30:00",
        "item": {
            "marker": "alpha",
            "recorded_at": "2026-12-24T09:30:00+00:00",
            "trace_id": "12345678-1234-5678-1234-567812345678",
            "trade_date": "2026-12-24",
        },
    }

    shanghai = timezone(timedelta(hours=8))
    rendered_z = json_dumps(
        {
            "utc": datetime(2026, 12, 24, 9, 30, 0, tzinfo=UTC),
            "offset": datetime(2026, 12, 24, 17, 30, 0, tzinfo=shanghai),
        },
        sort_keys=True,
        utc_z=True,
    )
    assert json_loads(rendered_z) == {
        "offset": "2026-12-24T17:30:00+08:00",
        "utc": "2026-12-24T09:30:00Z",
    }


def test_json_dumps_non_str_keys_and_custom_default() -> None:
    payload = {2: "two", 1: {_SampleEnum.ALPHA: date(2026, 12, 24)}}
    rendered = json_dumps(payload, sort_keys=True, non_str_keys=True)
    assert rendered == '{"1":{"alpha":"2026-12-24"},"2":"two"}'

    custom = json_dumps({"obj": object()}, default=lambda _v: "fallback")
    assert custom == '{"obj":"fallback"}'

    with pytest.raises(TypeError, match="not JSON serializable"):
        json_dumps({"obj": object()})


def test_json_loads_accepts_str_bytes_bytearray_and_rejects_invalid() -> None:
    raw = '{"ok":true,"label":"测试"}'
    expected = {"ok": True, "label": "测试"}
    assert json_loads(raw) == expected
    assert json_loads(raw.encode("utf-8")) == expected
    assert json_loads(bytearray(raw.encode("utf-8"))) == expected

    with pytest.raises(json.JSONDecodeError):
        json_loads("{bad json")


def test_json_dumps_sanitizes_non_finite_floats_to_null() -> None:
    item = _NestedPayload(
        trade_date=date(2026, 12, 24),
        recorded_at=datetime(2026, 12, 24, 9, 30, 0, tzinfo=UTC),
        marker=_SampleEnum.ALPHA,
        trace_id=uuid.UUID("12345678-1234-5678-1234-567812345678"),
    )
    payload = {
        "nan": float("nan"),
        "inf": float("inf"),
        "neg_inf": float("-inf"),
        "nested": [1.5, float("nan")],
        "tup": (float("inf"), 2.0),
        "item": item,
    }
    rendered = json_dumps(payload, sort_keys=True)
    decoded = json_loads(rendered)
    assert decoded["nan"] is None
    assert decoded["inf"] is None
    assert decoded["neg_inf"] is None
    assert decoded["nested"] == [1.5, None]
    assert decoded["tup"] == [None, 2.0]
    assert decoded["item"]["marker"] == "alpha"

    # Non-str keys inside dataclass / tuple / list with date & datetime keys
    rich_keys = {
        date(2026, 12, 24): [
            {datetime(2026, 12, 24, 9, 30, tzinfo=UTC): (item,)},
        ]
    }
    encoded_rich = json_dumps(rich_keys, sort_keys=True, non_str_keys=True, utc_z=True)
    assert "2026-12-24T09:30:00Z" in encoded_rich


def test_json_codec_strict_loads_circular_ref_nested_nan_and_legacy_float_compat() -> (
    None
):
    for bad in ("NaN", "Infinity", "-Infinity", '{"x":NaN}'):
        with pytest.raises(json.JSONDecodeError):
            json_loads(bad)
    with pytest.raises(json.JSONDecodeError):
        json_loads(b"\x80\x81")

    cyclic: list[object] = []
    cyclic.append(cyclic)
    with pytest.raises(ValueError, match="Circular reference"):
        json_dumps(cyclic)
    with pytest.raises(ValueError, match="Circular reference"):
        json_dumps(cyclic, non_str_keys=True)

    class _NanEnum(Enum):
        BAD = float("nan")

    assert json_dumps({"a": _NanEnum.BAD}) == '{"a":null}'
    assert json_dumps({"a": object()}, default=lambda _: float("inf")) == '{"a":null}'

    compat = legacy_orjson_compat_bytes(
        {
            "expr": "eq.close / (ts_std(eq.close, 20) + 1e-06) and fee 1e-05",
            "pos_5": 0.00001,
            "neg_5": -0.0000125,
            "pos_6": 1e-6,
            "neg_7": -2.5e-7,
        }
    )
    assert compat == (
        b'{"expr":"eq.close / (ts_std(eq.close, 20) + 1e-06) and fee 1e-05",'
        b'"neg_5":-0.0000125,"neg_7":-2.5e-7,"pos_5":0.00001,"pos_6":1e-6}'
    )


def test_logging_json_formatter_emits_rfc8259_json_for_nan_and_datetime() -> None:
    from types import SimpleNamespace

    from ditto_platform.foundation.observability.logging import _json_formatter

    now = datetime(2026, 12, 24, 9, 30, tzinfo=UTC)
    line = _json_formatter(
        {
            "record": {
                "time": now,
                "level": SimpleNamespace(name="INFO"),
                "name": "test.logger",
                "function": "f",
                "line": 1,
                "message": "wide",
                "exception": None,
            },
            "extra": {
                "nan_v": float("nan"),
                "inf_v": float("inf"),
                "at": now,
            },
        }
    )
    parsed = json_loads(line)
    assert parsed["nan_v"] is None
    assert parsed["inf_v"] is None
    assert parsed["at"] == "2026-12-24T09:30:00+00:00"
