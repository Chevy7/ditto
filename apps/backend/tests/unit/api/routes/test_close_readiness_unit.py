"""Readiness must not turn the next target date into an observed market close."""

from dataclasses import replace
from datetime import date
from unittest.mock import Mock

from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.system_data_health import (
    DatasetHealthEntry,
    SystemDataHealthQueryService,
    SystemDataHealthView,
)
from ditto_apps.api.routes.ingestion import _build_lake_close_readiness
from ditto_kernel.query_clock import QueryClock


def test_close_evidence_excludes_future_empty_and_not_yet_known_closes() -> None:
    friday, saturday, monday = (date(2026, 12, i) for i in (25, 26, 28))
    stock = DatasetHealthEntry(
        "eq_bar_daily",
        "market",
        "wave1",
        friday,
        42,
        35,
        "ready",
        "tushare",
        None,
        False,
        None,
    )
    etf = replace(stock, dataset_key="etf_bar_daily", latest_business_date=monday)
    empty = replace(stock, dataset_key="eq_valuation_daily", row_count=0)
    margin = replace(etf, dataset_key="eq_margin_daily")
    health = Mock(spec=SystemDataHealthQueryService)
    metadata = Mock(spec=MetadataQueryFacade)
    metadata.calendar_status.return_value = "open"
    view = SystemDataHealthView(
        "degraded",
        (),
        QueryClock.pre_open(saturday),
        (),
        (stock, etf, empty, margin),
        (),
        (),
        0,
        1,
        True,
        (),
    )
    for clock in (view.current_clock, QueryClock.pre_open(monday)):
        health.get_data_health.return_value = replace(view, current_clock=clock)
        result = _build_lake_close_readiness(health, metadata, friday)
        assert result.workstation_baseline is not None
        assert result.workstation_baseline.scope_through == {"csi_a_share": friday}
        assert result.workstation_baseline.listed_share_through is None
        assert [e.dataset for e in result.datasets if e.ready] == ["eq_bar_daily"]
        assert result.margin.status == "pending"
        assert result.margin.trade_date is None
    health.get_data_health.return_value = replace(
        view, current_clock=QueryClock.post_close(monday)
    )
    result = _build_lake_close_readiness(health, metadata, monday)
    assert result.workstation_baseline is not None
    assert result.workstation_baseline.scope_through == {
        "csi_a_share": friday,
        "csi_etf_broad": monday,
    }
    assert [e.dataset for e in result.datasets if e.ready] == ["etf_bar_daily"]
    assert result.margin.status == "ready"
    assert result.margin.trade_date == monday
