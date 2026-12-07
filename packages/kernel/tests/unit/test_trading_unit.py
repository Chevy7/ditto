"""MarketSnapshot 的事前定量参考价判定."""

from __future__ import annotations

import pytest
from ditto_kernel.identity import InstrumentId
from ditto_kernel.trading import MarketSnapshot, SizingReference

_IID = InstrumentId(1)
_SESSION = "2026-03-02"


def _snapshot(reference: SizingReference | None) -> MarketSnapshot:
    return MarketSnapshot(
        trade_date=_SESSION,
        instrument_id=_IID,
        open=10.0,
        high=10.0,
        low=10.0,
        close=10.5,
        prev_close=10.0,
        volume=1_000.0,
        amount=10_000.0,
        sizing_reference=reference,
    )


@pytest.mark.pit
class TestSizingPrice:
    """参考价只在提交前已可见、且为有限正数时可用."""

    def test_visible_positive_finite_reference_is_usable(self) -> None:
        snapshot = _snapshot(SizingReference(price=10.0, known_on=_SESSION))

        assert snapshot.sizing_price(_SESSION) == 10.0

    @pytest.mark.parametrize(
        "reference",
        [
            None,
            SizingReference(price=10.0, known_on="2026-03-03"),
            SizingReference(price=0.0, known_on=_SESSION),
            SizingReference(price=-1.0, known_on=_SESSION),
            SizingReference(price=float("nan"), known_on=_SESSION),
            SizingReference(price=float("inf"), known_on=_SESSION),
        ],
    )
    def test_other_references_are_missing(
        self, reference: SizingReference | None
    ) -> None:
        """缺价、可见时刻晚于提交日、非正或非有限，都视为本笔事前价缺失."""

        assert _snapshot(reference).sizing_price(_SESSION) is None
