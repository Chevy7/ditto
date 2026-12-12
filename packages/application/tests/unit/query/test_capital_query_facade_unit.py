"""Tests for CapitalQueryFacade (Data Layer v2 + QueryClock)."""

from __future__ import annotations

from datetime import date
from typing import cast
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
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
            allow_experimental_data=True,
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
            allow_experimental_data=True,
        )

        assert len(result) == 1
        assert result["pe"][0] == 15.0
        assert stub.calls[0][1]["clock"] == QueryClock.post_close(date(2024, 1, 15))


class TestCapitalQueryFacadeMaturityGate:
    """CapitalQueryFacade maturity read gate."""

    @pytest.mark.parametrize(
        ("method_name", "dataset_id"),
        [
            ("get_margin_trading", "margin_trading"),
            ("get_valuation_metrics", "valuation_metrics"),
        ],
    )
    def test_experimental_datasets_require_explicit_research_opt_in(
        self,
        method_name: str,
        dataset_id: str,
    ) -> None:
        store = MagicMock(spec=["get_margin_trading", "get_valuation_metrics"])
        facade = CapitalQueryFacade(capital_store=store)

        with pytest.raises(AppQueryError, match="allow_experimental_data=True") as exc:
            getattr(facade, method_name)(1, date(2026, 6, 1))

        getattr(store, method_name).assert_not_called()
        assert dataset_id in str(exc.value)

    def test_allow_experimental_data_delegates_to_port(self) -> None:
        store = MagicMock(spec=["get_margin_trading"])
        store.get_margin_trading.return_value = pl.DataFrame({"rzye": [100.0]})
        facade = CapitalQueryFacade(capital_store=store)

        result = facade.get_margin_trading(
            1,
            date(2026, 6, 1),
            allow_experimental_data=True,
        )

        assert len(result) == 1
        store.get_margin_trading.assert_called_once_with(
            clock=QueryClock.post_close(date(2026, 6, 1)),
            instrument_ids=[1],
            end=date(2026, 6, 1),
        )
