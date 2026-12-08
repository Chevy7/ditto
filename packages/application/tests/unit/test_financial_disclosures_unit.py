"""One row per disclosure, knowable the day after its announcement (ADR 0020)."""

from datetime import UTC, date, datetime

import polars as pl
import pytest
from ditto_application.exceptions import AppBuilderError
from ditto_application.financial_disclosures import (
    FINANCIAL_DISCLOSURE_COLUMN,
    resolve_financial_disclosures,
)

pytestmark = pytest.mark.pit

_PERIOD = date(2014, 6, 30)
_RECEIPTS = {
    "a": datetime(2026, 10, 19, tzinfo=UTC),
    "b": datetime(2026, 12, 4, tzinfo=UTC),
    "c": datetime(2026, 10, 19, tzinfo=UTC),
}


def _statements() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "source_ticker": ["000001.SZ"] * 3,
            "report_date": [_PERIOD] * 3,
            "knowledge_date": [date(2014, 8, 28)] * 2 + [date(2014, 8, 30)],
            "eps": [1.0, 1.2, 2.0],
            "_observed_at": [_RECEIPTS[name] for name in "abc"],
            "source_snapshot_id": list("abc"),
        }
    )


def test_backfilled_disclosures_are_known_right_after_their_announcement() -> None:
    disclosures = resolve_financial_disclosures(_statements(), date(2026, 12, 8))

    # The same disclosure fetched twice keeps one row: the value observed last.
    assert disclosures.rows(named=True) == [
        {
            "source_ticker": "000001.SZ",
            "report_date": _PERIOD,
            "knowledge_date": date(2014, 8, 29),
            "eps": 1.2,
            "source_snapshot_id": "b",
            FINANCIAL_DISCLOSURE_COLUMN: date(2014, 8, 28),
        },
        {
            "source_ticker": "000001.SZ",
            "report_date": _PERIOD,
            "knowledge_date": date(2014, 8, 31),
            "eps": 2.0,
            "source_snapshot_id": "c",
            FINANCIAL_DISCLOSURE_COLUMN: date(2014, 8, 30),
        },
    ]
    announced_today = resolve_financial_disclosures(_statements(), date(2014, 8, 29))
    assert announced_today["eps"].to_list() == [1.2]


def test_two_values_observed_together_are_refused() -> None:
    statements = _statements().with_columns(
        pl.lit(_RECEIPTS["a"]).alias("_observed_at")
    )

    with pytest.raises(AppBuilderError, match="conflicting values at one receipt time"):
        resolve_financial_disclosures(statements, date(2026, 12, 8))


@pytest.mark.parametrize(
    ("column", "values"),
    [
        ("source_report_type", ["1", "1", "11"]),
        ("source_report_ambiguous", [False, False, True]),
    ],
)
def test_unusable_amounts_are_left_out(column: str, values: list[object]) -> None:
    statements = _statements().with_columns(pl.Series(column, values))

    disclosures = resolve_financial_disclosures(statements, date(2026, 12, 8))

    assert disclosures["eps"].to_list() == [1.2]
    assert column not in disclosures.columns
