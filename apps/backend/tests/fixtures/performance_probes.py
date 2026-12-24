"""Exact composition probes for OPS-09 workstation performance evidence."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import polars as pl
from apps.backend.tests.fixtures.workstation_performance import PerformanceCase
from ditto_application.queries.ingestion_status import (
    DatasetStatus,
    summarize_status_by_maturity,
)
from ditto_application.queries.portfolio_comparison import (
    GetPortfolioComparisonQuery,
    PortfolioComparisonRequest,
    PortfolioComparisonSource,
)
from ditto_features.technical_analysis.contracts import (
    TechnicalAnalysisInput,
    TechnicalAnalysisSpec,
    TechnicalBar,
    TechnicalTimeframe,
)
from ditto_features.technical_analysis.service import TechnicalAnalysisService
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.portfolio_comparison import (
    PortfolioHoldingInput,
    PortfolioValuationInput,
)
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import ScreenerBlockRunner, ScreenerSpec


def default_workstation_performance_cases() -> tuple[PerformanceCase, ...]:
    """Build the four deterministic operations named by OPS-09."""
    statuses = _read_model_statuses()
    screener_spec, screener_panel = _screener_input()
    screener_as_of = datetime(2026, 8, 31, 7, tzinfo=UTC)
    technical_input = _technical_input()
    comparison_query, comparison_request = _comparison_operation()
    return (
        PerformanceCase(
            "read_models",
            lambda: summarize_status_by_maturity(statuses),
            threshold_ms=250.0,
        ),
        PerformanceCase(
            "selection",
            lambda: ScreenerBlockRunner().run_on_panel(
                spec=screener_spec,
                scored_panel=screener_panel,
                trade_date=date(2026, 8, 31),
                as_of_phase="POST_CLOSE",
                created_at=screener_as_of,
            ),
            threshold_ms=1_000.0,
        ),
        PerformanceCase(
            "technical_analysis",
            lambda: TechnicalAnalysisService().analyze(technical_input),
            threshold_ms=1_000.0,
        ),
        PerformanceCase(
            "portfolio_comparison",
            lambda: comparison_query.get(comparison_request),
            threshold_ms=250.0,
        ),
    )


def _read_model_statuses() -> list[DatasetStatus]:
    return [
        DatasetStatus(
            dataset=f"dataset-{index}",
            latest_date="2026-08-31",
            latest_status="success",
            dataset_maturity="initial-focus" if index % 3 else "experimental",
            record_count=1_000 + index,
            last_attempt=None,
            catalog_freshness_status="fresh" if index % 2 else "stale",
            catalog_freshness_sla_hours=24,
        )
        for index in range(500)
    ]


def _screener_input() -> tuple[ScreenerSpec, pl.DataFrame]:
    spec = ScreenerSpec(
        screener_id="performance-stock",
        name="Performance Stock Screener",
        universe=UniverseMaskBlock(
            asset_class="stock",
            min_listing_days=120,
            min_adv_20d=20_000_000.0,
        ),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(name="quality", expression="rank(roe)", weight=0.4),
                AlphaFactorTerm(
                    name="momentum", expression="rank(ret_20d)", weight=0.6
                ),
            ),
            top_k=25,
        ),
    )
    trade_day = date(2026, 8, 31)
    panel = pl.DataFrame(
        {
            "trade_date": [trade_day] * 500,
            "instrument_id": [600000 + index for index in range(500)],
            "ts_code": [f"{600000 + index:06d}.SH" for index in range(500)],
            "name": [f"Instrument {index}" for index in range(500)],
            "score": [
                0.4 * ((index % 17) / 17) + 0.6 * ((index % 29) / 29)
                for index in range(500)
            ],
            "close": [10.0 + (index % 50) * 0.5 for index in range(500)],
            "__tradable_mask__": [True] * 500,
        }
    )
    return spec, panel


def _technical_input() -> TechnicalAnalysisInput:
    start = datetime(2025, 12, 1, 7, tzinfo=UTC)
    bars = tuple(
        TechnicalBar(
            occurred_at=start + timedelta(days=index),
            knowledge_at=start + timedelta(days=index, minutes=5),
            publication_at=start + timedelta(days=index),
            source_snapshot_id="market:sha256:performance",
            open=100.0 + index * 0.1,
            high=102.0 + index * 0.1,
            low=99.0 + index * 0.1,
            close=101.0 + index * 0.1,
            volume=1_000_000.0 + index,
            turnover=(101.0 + index * 0.1) * (1_000_000.0 + index),
            adjustment_factor=1.0,
            suspended=False,
            benchmark_close=100.0 + index * 0.08,
            industry_close=100.0 + index * 0.09,
        )
        for index in range(252)
    )
    cutoff = datetime(2026, 8, 31, 15, tzinfo=UTC)
    return TechnicalAnalysisInput(
        instrument_id=InstrumentId(600519),
        instrument_name="贵州茅台",
        as_of=cutoff,
        knowledge_cutoff=cutoff,
        publication_cutoff=cutoff,
        source_snapshot_ids=("market:sha256:performance",),
        spec=TechnicalAnalysisSpec(
            spec_id="performance-technical",
            spec_version="1",
            algorithm_version="technical-analysis.v1",
            timeframes=(TechnicalTimeframe.DAILY,),
        ),
        bars=bars,
        selection_run_id="selection-run:sha256:performance",
    )


class _ComparisonSource:
    def __init__(self, source: PortfolioComparisonSource) -> None:
        self._source = source

    def load(self, request: PortfolioComparisonRequest) -> PortfolioComparisonSource:
        del request
        return self._source


def _valuation(kind: str) -> PortfolioValuationInput:
    return PortfolioValuationInput(
        portfolio_id=f"{kind}-main",
        portfolio_kind=kind,
        as_of="2026-08-31",
        valuation_snapshot_id="valuation:performance",
        source_snapshot_ids=("canonical:performance",),
        currency="CNY",
        cash=Decimal("10000"),
        total_value=Decimal("100000"),
        positions=(
            PortfolioHoldingInput(
                instrument_id=600519,
                quantity=Decimal("100"),
                last_price=Decimal("600"),
                market_value=Decimal("60000"),
                industry="consumer",
            ),
            PortfolioHoldingInput(
                instrument_id=510300,
                quantity=Decimal("75"),
                last_price=Decimal("400"),
                market_value=Decimal("30000"),
                industry="fund",
            ),
        ),
        valuation_complete=True,
    )


def _comparison_operation() -> tuple[
    GetPortfolioComparisonQuery,
    PortfolioComparisonRequest,
]:
    source = PortfolioComparisonSource(
        model=_valuation("model"),
        paper=_valuation("paper"),
        manual=_valuation("manual"),
    )
    cutoff = datetime(2026, 8, 31, 15, tzinfo=UTC)
    request = PortfolioComparisonRequest(
        strategy_id="strategy-performance",
        model_portfolio_id="model-main",
        paper_account_id="paper-main",
        manual_account_id="manual-main",
        paper_session_id="paper-session-performance",
        as_of="2026-08-31",
        knowledge_cutoff=cutoff,
        publication_cutoff=cutoff,
        data_version_ids=("performance",),
        valuation_snapshot_id="valuation:performance",
    )
    return GetPortfolioComparisonQuery(source=_ComparisonSource(source)), request


__all__ = ["default_workstation_performance_cases"]
