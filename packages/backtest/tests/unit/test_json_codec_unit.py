"""Unit tests for ditto_backtest internal stdlib JSON codec."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time
from enum import Enum

import pytest
from ditto_backtest._json_codec import backtest_json_dumps, backtest_json_dumps_bytes


class _Color(Enum):
    RED = "red"


@dataclass(frozen=True, slots=True)
class _Record:
    d: date
    dt: datetime
    t: time
    uid: uuid.UUID
    color: _Color
    val: float


def test_backtest_json_dumps_handles_temporal_dataclass_and_non_finite() -> None:
    rec = _Record(
        d=date(2026, 12, 24),
        dt=datetime(2026, 12, 24, 9, 30),
        t=time(9, 30),
        uid=uuid.UUID("12345678-1234-5678-1234-567812345678"),
        color=_Color.RED,
        val=1.5,
    )
    raw = backtest_json_dumps_bytes({"b": rec, "a": [1, 2]}, sort_keys=True)
    assert json.loads(raw) == {
        "a": [1, 2],
        "b": {
            "color": "red",
            "d": "2026-12-24",
            "dt": "2026-12-24T09:30:00",
            "t": "09:30:00",
            "uid": "12345678-1234-5678-1234-567812345678",
            "val": 1.5,
        },
    }

    nan_rec = _Record(
        d=date(2026, 12, 24),
        dt=datetime(2026, 12, 24, 9, 30),
        t=time(9, 30),
        uid=uuid.UUID("12345678-1234-5678-1234-567812345678"),
        color=_Color.RED,
        val=float("nan"),
    )
    sanitized = json.loads(
        backtest_json_dumps(
            {"rec": nan_rec, "seq": [float("inf"), 1.0], "tup": (float("-inf"),)},
            indent=2,
        )
    )
    assert sanitized["rec"]["val"] is None
    assert sanitized["seq"] == [None, 1.0]
    assert sanitized["tup"] == [None]

    with pytest.raises(TypeError, match="not JSON serializable"):
        backtest_json_dumps({"x": object()})

    cyclic: list[object] = []
    cyclic.append(cyclic)
    with pytest.raises(ValueError, match="Circular reference"):
        backtest_json_dumps(cyclic)

    class _BadEnum(Enum):
        NAN = float("nan")

    assert backtest_json_dumps({"e": _BadEnum.NAN}) == '{"e":null}'

    from ditto_backtest._checkpoint_validation import require_canonical_json

    for non_finite in ('{"a":NaN}', '{"a":Infinity}', '{"a":-Infinity}'):
        with pytest.raises(ValueError, match="valid JSON"):
            require_canonical_json("evidence", non_finite)
