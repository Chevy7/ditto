"""Unit tests for ditto_platform.foundation.storage.row_codec SQLite row decoders."""

from __future__ import annotations

import math

import pytest
from ditto_platform.foundation.storage.row_codec import (
    row_float,
    row_int,
    row_opt_float,
    row_opt_int,
    row_opt_str,
    row_str,
)


def test_row_str_and_opt_str_reject_non_text() -> None:
    assert row_str("abc") == "abc"
    assert row_str("") == ""
    assert row_opt_str(None) is None
    assert row_opt_str("xyz") == "xyz"
    for bad in (None, True, False, 42, b"blob", ["a"], {"a": 1}):
        with pytest.raises(ValueError, match="Expected SQLite TEXT str"):
            row_str(bad)
    for bad_opt in (True, b"blob", 42):
        with pytest.raises(ValueError, match="Expected SQLite TEXT str"):
            row_opt_str(bad_opt)


def test_row_int_and_opt_int_reject_bool_and_malformed() -> None:
    assert row_int(0) == 0
    assert row_int("42") == 42
    assert row_opt_int(None) is None
    assert row_opt_int(7) == 7
    for bad in (None, True, False, "not-an-int", b"1"):
        with pytest.raises(ValueError):
            row_int(bad)
    with pytest.raises(ValueError):
        row_opt_int(True)


def test_row_float_and_opt_float_reject_bool_non_finite_and_malformed() -> None:
    assert row_float(0) == 0.0
    assert row_float(1.5) == 1.5
    assert row_float("2.25") == 2.25
    assert row_opt_float(None) is None
    assert row_opt_float(3) == 3.0
    for bad in (
        None,
        True,
        False,
        "bad",
        math.nan,
        math.inf,
        -math.inf,
        "nan",
        "inf",
        b"1.0",
    ):
        with pytest.raises(ValueError):
            row_float(bad)
    for bad_opt in (False, math.nan, math.inf, "inf"):
        with pytest.raises(ValueError):
            row_opt_float(bad_opt)
