"""
FundamentalStore - Data Layer v2 PIT financial & corporate events query facade.

Reads strictly from Tier 1 Parquet Lake (``equity_financial_raw``,
``equity_financial_ttm``, ``equity_earnings_events``, ``ref_dividend``,
``etf_dividend``) via :class:`LakeQueryService` under :class:`QueryClock`.
Retired ``fund_portfolio`` and ``fund_report_evidence`` blobs are removed.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import polars as pl
from ditto_kernel.query_clock import QueryClock

from ditto_data.lake.dividends import annotate_raw_dividends
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import StateControlStore

__all__ = ["FundamentalStore"]


def _parse_date_opt(value: date | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


class FundamentalStore:
    """Tier 1 Parquet Lake fundamental & dividend query facade."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        control_store: StateControlStore,
    ) -> None:
        self._lake = lake_query
        self._store = control_store

    def _resolve_clock(
        self,
        dataset_key: str,
        clock: QueryClock | None,
        asof: date | str | None = None,
    ) -> QueryClock:
        if clock is not None:
            return clock
        asof_d = _parse_date_opt(asof)
        if asof_d is not None:
            return QueryClock.post_close(asof_d)
        wm = self._store.get_watermark(dataset_key)
        if wm is not None and wm.latest_business_date is not None:
            return QueryClock.post_close(wm.latest_business_date)
        msg = f"Cannot resolve QueryClock for {dataset_key!r}"
        raise ValueError(msg)

    def get_financial_ttm(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query precomputed PIT single-quarter & rolling TTM financials."""
        resolved = self._resolve_clock("equity_financial_ttm", clock, end)
        return self._lake.query(
            "equity_financial_ttm",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )

    def get_financial_raw(
        self,
        *,
        clock: QueryClock | None = None,
        statement_type: str | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """
        Query PIT raw financial statements.

        Covers ``income``, ``balancesheet``, ``cashflow``, and ``fina_indicator``.
        """
        resolved = self._resolve_clock("equity_financial_raw", clock, end)
        df = self._lake.query(
            "equity_financial_raw",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if (
            not df.is_empty()
            and statement_type is not None
            and "statement_type" in df.columns
        ):
            if statement_type in {"balance", "balancesheet", "balance_sheet"}:
                df = df.filter(
                    pl.col("statement_type").is_in(["balance", "balancesheet"])
                )
            else:
                df = df.filter(pl.col("statement_type") == statement_type)
        return df

    def get_earnings_events(
        self,
        *,
        clock: QueryClock | None = None,
        event_type: str | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query PIT earnings forecast & express events (``equity_earnings_events``)."""
        resolved = self._resolve_clock("equity_earnings_events", clock, end)
        df = self._lake.query(
            "equity_earnings_events",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if not df.is_empty() and event_type is not None and "event_type" in df.columns:
            df = df.filter(pl.col("event_type") == event_type)
        return df

    def get_dividend(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
        etf: bool = False,
        include_raw_stages: bool = False,
    ) -> pl.DataFrame:
        """Query PIT stock or ETF dividends (``ref_dividend`` / ``etf_dividend``)."""
        dataset_key = "etf_dividend" if etf else "ref_dividend"
        resolved = self._resolve_clock(dataset_key, clock, end)
        if not etf and include_raw_stages:
            raw = self._lake.query_raw_dividends(
                clock=resolved,
                start_date=_parse_date_opt(start),
                end_date=_parse_date_opt(end),
                instrument_ids=instrument_ids,
            )
            return annotate_raw_dividends(raw)
        return self._lake.query(
            dataset_key,
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
