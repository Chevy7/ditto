from datetime import date, timedelta
from decimal import Decimal

import pytest
from ditto_data.services.paid_rights import (
    matches_paid_rights_quote,
    retained_paid_rights,
)


def test_market_reference_can_use_less_than_the_offered_ratio() -> None:
    assert matches_paid_rights_quote(13.84, 11.64, 4.04, 0.3)
    assert not matches_paid_rights_quote(13.84, 11.55, 4.04, 0.3)
    assert not matches_paid_rights_quote(13.84, 13.84, 4.04, 0.3)
    assert not matches_paid_rights_quote(10.0, 9.0, 1e100, 0.3)


@pytest.mark.pit
def test_hangtian_rights_require_all_originals_at_the_freeze_cutoff():
    issue = next(
        item for item in retained_paid_rights() if item.source_ticker == "000901.SZ"
    )
    assert issue.source_ticker == "000901.SZ"
    assert issue.reference_price(34.72) == Decimal("28.37")
    assert issue.record_date == date(2014, 10, 15)
    assert issue.sellable_on == date(2014, 11, 4)
    cutoff = max(notice.observed_at for notice in issue.notices)
    assert not issue.verify_at(cutoff - timedelta(microseconds=1))
    assert issue.verify_at(cutoff)
    assert issue.preparation_references(
        cutoff - timedelta(microseconds=1)
    ) != issue.preparation_references(cutoff)


@pytest.mark.pit
def test_suspended_rights_keep_domestic_and_supplemental_results_separate():
    issue = next(
        item for item in retained_paid_rights() if item.source_ticker == "600256.SH"
    )
    reference = issue.suspension_reference
    assert reference is not None
    assert issue.supplemental_outcome is not None
    assert issue.ex_date == reference.notice_date == date(2018, 3, 28)
    assert reference.reference_close == 3.81
    assert reference.source_snapshot_id == issue.outcome.source_snapshot_id
    assert issue.supplemental_outcome.notice_date == date(2018, 4, 10)
    assert issue.resumed_on == date(2018, 4, 10)
    assert issue.supplemental_outcome.source_snapshot_id != reference.source_snapshot_id
    assert issue.verify_at(max(notice.observed_at for notice in issue.notices))
