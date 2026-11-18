"""Only the reviewed absent factor may be estimated for a suspended valuation."""

from datetime import date
from importlib.resources import files
from io import BytesIO

import polars as pl
import pytest
from ditto_data.services.suspension_valuation import research_suspension_factors

pytestmark = pytest.mark.pit


@pytest.mark.parametrize(
    "case",
    ["approved", "real_trade", "revised_status", "future", "changed_factor", "native"],
)
def test_restricted_estimate_requires_same_identity_sources_and_visible_anchors(case):
    rules = files("ditto_data.services").joinpath("suspension_valuation_20260203.json")
    rule = pl.read_json(BytesIO(rules.read_bytes())).row(0, named=True)
    target, prior = date(2026, 2, 3), date(2026, 2, 2)
    anchor = date.fromisoformat(rule["valuation_date"])
    bars = pl.DataFrame(
        [
            {
                "source_ticker": rule["source_ticker"],
                "instrument_id": rule["instrument_id"],
                "trade_date": target,
                "valuation_date": anchor,
                "knowledge_date": anchor,
                "is_suspended": True,
                "is_valuation_only": case != "real_trade",
                "amount": 0.0,
                "volume": 0.0,
                "source_snapshot_id": rule["quote_source"],
                "status_source_snapshot_id": "revised"
                if case == "revised_status"
                else rule["status_source"],
            }
        ]
    )
    history = pl.DataFrame(
        {
            "instrument_id": [rule["instrument_id"]] * 3,
            "trade_date": [anchor, prior, date(2026, 2, 4)],
            "knowledge_date": [
                anchor,
                date(2026, 2, 4) if case == "future" else prior,
                date(2026, 2, 4),
            ],
            "source_snapshot_id": ["trade", rule["prior_factor_source"], "future"],
            "adj_factor": [1.25, 1.5 if case == "changed_factor" else 1.25, 999.0],
        }
    )
    native = (
        history.head(1).with_columns(pl.lit(target).alias("trade_date"))
        if case == "native"
        else history.clear()
    )
    output, factors = research_suspension_factors(bars, native, history.lazy())
    if case == "approved":
        assert output["valuation_notice_sha256"].to_list() == [rule["notice_sha256"]]
        assert factors["adj_factor"].to_list() == [1.25]
        assert factors["source_snapshot_id"][0].startswith("derived:")
    else:
        assert factors.equals(native)
        assert output.equals(bars)
