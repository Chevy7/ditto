"""The formal configuration carries the same adjudicated rulings as development.

Rulings are audited decisions, not environment knobs. A production process that
lacks them rejects the same canonical release a development process accepts.
"""

import json
from pathlib import Path

import pytest

RULINGS = (
    "DIVIDEND_DISTRIBUTION_RULINGS",
    "DIVIDEND_AMOUNT_RULINGS",
    "STOCK_STATUS_COVERAGE_RULINGS",
)


def _values(environment: str) -> dict[str, str]:
    path = (
        Path(__file__).resolve().parents[6] / "config" / environment / "data_source.env"
    )
    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and not key.startswith("#"):
            values[key] = value.strip().strip("'\"")
    return values


@pytest.mark.parametrize("key", RULINGS)
def test_production_declares_the_same_rulings_as_development(key: str) -> None:
    production = _values("production")[key]
    development = _values("development")[key]

    assert production == development
    assert isinstance(json.loads(production), list)
    assert production
