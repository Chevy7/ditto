"""Domain-grouped declarative ``LakeFieldContract`` tables."""

from __future__ import annotations

from ditto_data.lake._field_contracts.corporate_events import (
    CORPORATE_EVENT_FIELD_CONTRACTS,
)
from ditto_data.lake._field_contracts.cross_market_macro import (
    CROSS_MARKET_MACRO_FIELD_CONTRACTS,
)
from ditto_data.lake._field_contracts.equities import EQUITY_FIELD_CONTRACTS
from ditto_data.lake._field_contracts.etf_cb_index import (
    ETF_CB_INDEX_FIELD_CONTRACTS,
)
from ditto_data.lake._field_contracts.financials import (
    FINANCIAL_FIELD_CONTRACTS,
)
from ditto_data.lake._field_contracts.primitives import (
    FieldDimension,
    LakeFieldContract,
)

__all__ = [
    "CORPORATE_EVENT_FIELD_CONTRACTS",
    "CROSS_MARKET_MACRO_FIELD_CONTRACTS",
    "EQUITY_FIELD_CONTRACTS",
    "ETF_CB_INDEX_FIELD_CONTRACTS",
    "FINANCIAL_FIELD_CONTRACTS",
    "FieldDimension",
    "LakeFieldContract",
]
