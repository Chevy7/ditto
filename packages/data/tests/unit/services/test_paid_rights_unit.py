from datetime import date, timedelta
from decimal import Decimal

import pytest
from ditto_data.services.paid_rights import retained_paid_rights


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
