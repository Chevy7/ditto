"""Dependency resolution contracts; canonical I/O is tested through publication."""

import pytest
from ditto_features.materialization.dependency_registry import (
    resolve_etf_dependency,
    resolve_market_dependency,
)


class TestResolveMarketDependency:
    """Tests for _resolve_market_dependency helper."""

    @pytest.mark.parametrize(
        ("dep", "expected"),
        [
            ("market.close", ("market.stock_daily", "close")),
            ("market.open", ("market.stock_daily", "open")),
            ("market.volume", ("market.stock_daily", "volume")),
            ("market.adj_factor", ("market.adj_factor", "adj_factor")),
            ("market.is_suspended", ("market.stock_status", "is_suspended")),
            ("market.is_st", ("market.stock_status", "is_st")),
        ],
    )
    def test_resolves_known_dependencies(
        self,
        dep: str,
        expected: tuple[str, str],
    ) -> None:
        assert resolve_market_dependency(dep) == expected


class TestResolveEtfDependency:
    """Tests for _resolve_etf_dependency helper."""

    @pytest.mark.parametrize(
        ("dep", "expected"),
        [
            ("etf.close", ("etf.daily", "close")),
            ("etf.open", ("etf.daily", "open")),
            ("etf.volume", ("etf.daily", "volume")),
            ("etf.pct_change", ("etf.daily", "pct_change")),
        ],
    )
    def test_resolves_known_etf_dependencies(
        self,
        dep: str,
        expected: tuple[str, str],
    ) -> None:
        assert resolve_etf_dependency(dep) == expected
