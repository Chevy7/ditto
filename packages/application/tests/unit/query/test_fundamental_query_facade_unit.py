"""Tests for FundamentalQueryFacade (Data Layer v2 + QueryClock)."""

from __future__ import annotations

from datetime import date
from typing import cast
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.fundamental import FundamentalQueryFacade
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_kernel.query_clock import QueryClock


class _StubFundamentalStore:
    """Minimal Lake v2 FundamentalStore stub."""

    def __init__(
        self,
        *,
        financial_raw: pl.DataFrame | None = None,
        dividend: pl.DataFrame | None = None,
    ) -> None:
        self._financial_raw = (
            financial_raw if financial_raw is not None else pl.DataFrame()
        )
        self._dividend = dividend if dividend is not None else pl.DataFrame()
        self.calls: list[tuple[str, dict[str, object]]] = []

    def get_financial_raw(self, **kwargs: object) -> pl.DataFrame:
        self.calls.append(("get_financial_raw", kwargs))
        return self._financial_raw

    def get_dividend(self, **kwargs: object) -> pl.DataFrame:
        self.calls.append(("get_dividend", kwargs))
        return self._dividend

    def list_corporate_actions(self, **kwargs: object) -> pl.DataFrame:
        self.calls.append(("list_corporate_actions", kwargs))
        return self._dividend


class TestFundamentalQueryFacadeStatements:
    """FundamentalQueryFacade statement delegation onto Lake v2 FundamentalStore."""

    def test_balance_sheet_returns_dataframe_when_found(self) -> None:
        bs = pl.DataFrame({"total_assets": [1e9]})
        stub = _StubFundamentalStore(financial_raw=bs)
        facade = FundamentalQueryFacade(fundamental_store=cast(FundamentalStore, stub))

        result = facade.get_balance_sheet(
            1,
            date(2024, 1, 15),
            allow_experimental_data=True,
        )

        assert result is not None
        assert len(result) == 1
        assert stub.calls[0][1]["statement_type"] == "balancesheet"
        assert stub.calls[0][1]["clock"] == QueryClock.post_close(date(2024, 1, 15))

    def test_balance_sheet_returns_none_when_empty(self) -> None:
        stub = _StubFundamentalStore(financial_raw=pl.DataFrame())
        facade = FundamentalQueryFacade(fundamental_store=cast(FundamentalStore, stub))

        result = facade.get_balance_sheet(
            999,
            date(2024, 1, 15),
            allow_experimental_data=True,
        )

        assert result is None

    def test_income_statement_and_cash_flow_delegate_with_statement_type(self) -> None:
        frame = pl.DataFrame({"revenue": [1e9]})
        stub = _StubFundamentalStore(financial_raw=frame)
        facade = FundamentalQueryFacade(fundamental_store=cast(FundamentalStore, stub))

        inc = facade.get_income_statement(
            1, date(2024, 1, 15), allow_experimental_data=True
        )
        cf = facade.get_cash_flow(1, date(2024, 1, 15), allow_experimental_data=True)

        assert inc is not None
        assert cf is not None
        assert [c[1]["statement_type"] for c in stub.calls] == ["income", "cashflow"]


class TestFundamentalQueryFacadeMaturityGate:
    """FundamentalQueryFacade explicit dataset maturity read gate."""

    @pytest.mark.parametrize(
        ("method_name", "dataset_id", "args"),
        [
            ("get_cash_flow", "cash_flow", (1, date(2026, 6, 1))),
            ("get_dividend", "dividend", (1, date(2026, 6, 1))),
        ],
    )
    def test_experimental_datasets_require_explicit_research_opt_in(
        self,
        method_name: str,
        dataset_id: str,
        args: tuple[object, ...],
    ) -> None:
        store = MagicMock(spec=["get_financial_raw", "get_dividend"])
        facade = FundamentalQueryFacade(fundamental_store=store)

        with pytest.raises(AppQueryError, match="allow_experimental_data=True") as exc:
            getattr(facade, method_name)(*args)

        store.get_financial_raw.assert_not_called()
        store.get_dividend.assert_not_called()
        assert dataset_id in str(exc.value)

    @pytest.mark.parametrize(
        ("method_name", "stmt_type", "frame"),
        [
            (
                "get_balance_sheet",
                "balancesheet",
                pl.DataFrame({"total_assets": [1e9]}),
            ),
            ("get_income_statement", "income", pl.DataFrame({"net_profit": [1e8]})),
        ],
    )
    def test_promoted_statements_delegate_without_opt_in(
        self,
        method_name: str,
        stmt_type: str,
        frame: pl.DataFrame,
    ) -> None:
        store = MagicMock(spec=["get_financial_raw"])
        store.get_financial_raw.return_value = frame
        facade = FundamentalQueryFacade(fundamental_store=store)

        result = getattr(facade, method_name)(1, date(2026, 6, 1))

        assert result is frame
        store.get_financial_raw.assert_called_once_with(
            clock=QueryClock.post_close(date(2026, 6, 1)),
            statement_type=stmt_type,
            instrument_ids=[1],
        )


class TestFundamentalQueryFacadeDividendAndActions:
    """Dividend & corporate-action delegation."""

    def test_dividend_delegates_with_query_clock(self) -> None:
        div = pl.DataFrame({"cash_div": [0.5]})
        stub = _StubFundamentalStore(dividend=div)
        facade = FundamentalQueryFacade(fundamental_store=cast(FundamentalStore, stub))

        result = facade.get_dividend(1, date(2024, 1, 15), allow_experimental_data=True)

        assert result is not None
        assert len(result) == 1

    def test_list_corporate_actions_delegates_with_as_of(self) -> None:
        actions = pl.DataFrame({"action_type": ["split"]})
        stub = _StubFundamentalStore(dividend=actions)
        facade = FundamentalQueryFacade(fundamental_store=cast(FundamentalStore, stub))

        result = facade.list_corporate_actions(
            1,
            date(2024, 1, 1),
            date(2024, 12, 31),
            as_of_date=date(2024, 6, 30),
            allow_experimental_data=True,
        )

        assert len(result) == 1
