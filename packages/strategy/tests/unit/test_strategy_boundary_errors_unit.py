"""Strategy public-boundary error tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from ditto_strategy.errors import StrategySpecError
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    StrategySpec,
    UniverseMaskBlock,
)


def test_strategy_spec_raises_strategy_spec_error_for_blank_id() -> None:
    """Public 5-block StrategySpec validation failures use the strategy domain error."""
    now = datetime(2026, 6, 1, tzinfo=UTC)
    with pytest.raises(StrategySpecError, match="strategy_id must be non-empty"):
        StrategySpec(
            strategy_id="   ",
            version=1,
            name="momentum",
            universe=UniverseMaskBlock(asset_class="etf", universe_id="cn_etf"),
            alpha=AlphaRankingBlock(
                factors=(AlphaFactorTerm(name="mom", expression="close"),)
            ),
            created_at=now,
            updated_at=now,
        )
