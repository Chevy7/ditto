"""Tests for CapitalQueryFacade (Data Layer v2 + QueryClock)."""

from __future__ import annotations

from datetime import date
from typing import cast
from unittest.mock import MagicMock

import polars as pl
from ditto_application.queries.capital import CapitalQueryFacade
from ditto_data.services.capital_store import CapitalStore
from ditto_kernel.query_clock import QueryClock


class _StubCapitalData:
    """Minimal Lake v2 CapitalStore stub."""

    def __init__(
        self,
        margin: pl.DataFrame | None = None,
        valuation: pl.DataFrame | None = None,
    ) -> None:
        self._margin = margin
        self._valuation = valuation
        self.calls: list[tuple[str, dict[str, object]]] = []

    def get_margin_trading(self, **kwargs: object) -> pl.DataFrame:
        self.calls.append(("get_margin_trading", kwargs))
        return self._margin if self._margin is not None else pl.DataFrame()

    def get_valuation_metrics(self, **kwargs: object) -> pl.DataFrame:
        self.calls.append(("get_valuation_metrics", kwargs))
        return self._valuation if self._valuation is not None else pl.DataFrame()


class TestCapitalQueryFacadeGetMarginTrading:
    """CapitalQueryFacade.get_margin_trading delegates with QueryClock."""

    def test_delegates_to_port_with_query_clock(self) -> None:
        stub = _StubCapitalData(margin=pl.DataFrame({"rzye": [100.0]}))
        facade = CapitalQueryFacade(capital_store=cast(CapitalStore, stub))

        result = facade.get_margin_trading(
            1,
            date(2024, 1, 15),
        )

        assert len(result) == 1
        assert result["rzye"][0] == 100.0
        assert stub.calls[0][1]["clock"] == QueryClock.post_close(date(2024, 1, 15))
        assert stub.calls[0][1]["instrument_ids"] == [1]


class TestCapitalQueryFacadeGetValuationMetrics:
    """CapitalQueryFacade.get_valuation_metrics delegates with QueryClock."""

    def test_delegates_to_port_with_query_clock(self) -> None:
        stub = _StubCapitalData(valuation=pl.DataFrame({"pe": [15.0]}))
        facade = CapitalQueryFacade(capital_store=cast(CapitalStore, stub))

        result = facade.get_valuation_metrics(
            1,
            date(2024, 1, 15),
        )

        assert len(result) == 1
        assert result["pe"][0] == 15.0
        assert stub.calls[0][1]["clock"] == QueryClock.post_close(date(2024, 1, 15))


class TestCapitalQueryFacadeDelegation:
    """CapitalQueryFacade direct delegation."""

    def test_margin_trading_delegates_to_port(self) -> None:
        store = MagicMock(spec=["get_margin_trading"])
        store.get_margin_trading.return_value = pl.DataFrame({"rzye": [100.0]})
        facade = CapitalQueryFacade(capital_store=store)

        result = facade.get_margin_trading(
            1,
            date(2026, 6, 1),
        )

        assert len(result) == 1
        store.get_margin_trading.assert_called_once_with(
            clock=QueryClock.post_close(date(2026, 6, 1)),
            instrument_ids=[1],
            end=date(2026, 6, 1),
        )
