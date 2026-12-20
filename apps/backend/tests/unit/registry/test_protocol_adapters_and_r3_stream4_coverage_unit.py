"""Unit coverage for protocol_adapters."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_apps.registry.infra.protocol_adapters import (
    FuyaoAdjustmentEventsSource,
    LakeComparisonStore,
    LakeFinancialReconcileContext,
    LakeInstrumentStore,
    ProtocolAdapterProvider,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.source_accessor import SourceAccessor
from ditto_data.sources.fuyao.source import FuyaoSource
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
)


class TestLakeFinancialReconcileContext:
    """Behavioral tests for LakeFinancialReconcileContext PIT statement reads."""

    def _seed_financial_lake(self, tmp_path: Path):
        fx = build_lake_fixture(tmp_path, name="fin_reconcile")
        seed_weekday_calendar(fx.reference_store, date(2025, 4, 1), date(2025, 5, 10))
        seed_instruments(
            fx.reference_store,
            [1, 2],
            ts_codes={1: "000001.SH", 2: "000002.SH"},
        )
        raw = pl.DataFrame(
            {
                "instrument_id": [1, 1, 2, 2],
                "ticker": ["000001.SH", "000001.SH", "000002.SH", "000002.SH"],
                "period_end_date": [date(2024, 12, 31)] * 4,
                "first_ann_date": [date(2025, 4, 15)] * 4,
                "ann_date": [date(2025, 4, 15)] * 4,
                "statement_type": [
                    "income",
                    "balance",
                    "income",
                    "cashflow",
                ],
                "report_type": [1, 1, 1, 1],
                "update_flag": [0, 0, 0, 0],
                "total_revenue": [100.0, 0.0, 200.0, 0.0],
                "net_profit_parent": [20.0, 0.0, 40.0, 0.0],
                "total_assets": [0.0, 500.0, 0.0, 0.0],
                "total_liabilities": [0.0, 200.0, 0.0, 0.0],
                "parent_equity": [0.0, 300.0, 0.0, 0.0],
                "operating_cash_flow": [0.0, 0.0, 0.0, 35.0],
            },
            schema={
                "instrument_id": pl.Int64,
                "ticker": pl.String,
                "period_end_date": pl.Date,
                "first_ann_date": pl.Date,
                "ann_date": pl.Date,
                "statement_type": pl.String,
                "report_type": pl.Int64,
                "update_flag": pl.Int64,
                "total_revenue": pl.Float64,
                "net_profit_parent": pl.Float64,
                "total_assets": pl.Float64,
                "total_liabilities": pl.Float64,
                "parent_equity": pl.Float64,
                "operating_cash_flow": pl.Float64,
            },
        )
        fx.writer.write_partition("fin_statements_pit", raw, partition_key="2025")
        return fx

    def test_rejects_unsupported_financial_dataset(self, tmp_path: Path) -> None:
        fx = build_lake_fixture(tmp_path, name="fin_unsupported")
        ctx = LakeFinancialReconcileContext(fx.lake_query, fx.reference_store)

        with pytest.raises(RuntimeError, match="unsupported financial dataset"):
            ctx.latest_statements("unknown_statement", "2025-05-01")

    def test_filters_by_statement_type_and_optional_tickers(
        self,
        tmp_path: Path,
    ) -> None:
        fx = self._seed_financial_lake(tmp_path)
        ctx = LakeFinancialReconcileContext(fx.lake_query, fx.reference_store)

        all_income = ctx.latest_statements("income_statement", "2025-04-30")
        assert sorted(all_income["instrument_id"].to_list()) == [1, 2]
        assert set(all_income["statement_type"].to_list()) == {"income"}

        single_bs = ctx.latest_statements(
            "balance_sheet",
            "2025-04-30",
            tickers=["000001.SH"],
        )
        assert single_bs["instrument_id"].to_list() == [1]
        assert single_bs["statement_type"].to_list() == ["balance"]

    def test_returns_empty_when_tickers_unresolved_or_before_ann_date(
        self,
        tmp_path: Path,
    ) -> None:
        fx = self._seed_financial_lake(tmp_path)
        ctx = LakeFinancialReconcileContext(fx.lake_query, fx.reference_store)

        unresolved = ctx.latest_statements(
            "cash_flow",
            "2025-04-30",
            tickers=["999999.SH"],
        )
        assert unresolved.is_empty()

        too_early = ctx.latest_statements("income_statement", "2024-01-01")
        assert too_early.is_empty()

    def test_passes_through_frame_without_statement_type_column(
        self,
        tmp_path: Path,
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="fin_no_stmt_col")
        payload = pl.DataFrame({"instrument_id": [1], "revenue": [50.0]})

        class _StubLakeQuery:
            def query(
                self,
                dataset_key: str,
                *,
                clock: object,
                instrument_ids: list[int] | None = None,
            ) -> pl.DataFrame:
                assert dataset_key == "fin_statements_pit"
                assert clock is not None
                assert instrument_ids is None
                return payload

        ctx = LakeFinancialReconcileContext(
            cast(LakeQueryService, _StubLakeQuery()),
            fx.reference_store,
        )
        result = ctx.latest_statements("income_statement", "2025-04-30")

        assert result.equals(payload)


class TestLakeComparisonAndInstrumentStores:
    """Behavioral tests for LakeComparisonStore and LakeInstrumentStore."""

    def test_comparison_store_ignores_empty_and_records_non_empty_anomaly(
        self,
        tmp_path: Path,
    ) -> None:
        store = LakeCatalogStore(tmp_path / "state")
        adapter = LakeComparisonStore(store)

        adapter.write_comparison("2025-05-01", pl.DataFrame(), "eq_bars_daily")
        assert store.list_dq_anomalies(dataset_key="eq_bars_daily") == []

        diff = pl.DataFrame({"instrument_id": [1, 2], "diff": [0.05, -0.03]})
        adapter.write_comparison("2025-05-01T15:00:00Z", diff, "eq_bars_daily")

        anomalies = store.list_dq_anomalies(dataset_key="eq_bars_daily")
        assert len(anomalies) == 1
        assert anomalies[0].trade_date == date(2025, 5, 1)
        assert anomalies[0].severity == "L3_DEGRADE_WITH_BADGE"
        assert anomalies[0].rule_code == "CROSS_SOURCE_COMPARISON"
        assert anomalies[0].disposition == "open"
        assert "2 rows" in anomalies[0].reason

    def test_instrument_store_enriches_tickers_and_handles_edge_frames(
        self,
        tmp_path: Path,
    ) -> None:
        store = ReferenceStore(tmp_path / "state")
        seed_instruments(store, [101], ts_codes={101: "600519.SH"})
        adapter = LakeInstrumentStore(store)

        empty = pl.DataFrame(schema={"instrument_id": pl.Int64})
        assert adapter.enrich_with_ticker(empty).equals(empty)

        no_id_col = pl.DataFrame({"close": [10.0]})
        assert adapter.enrich_with_ticker(no_id_col).equals(no_id_col)

        enriched = adapter.enrich_with_ticker(
            pl.DataFrame({"instrument_id": [101, 999], "close": [10.0, 20.0]})
        )
        assert enriched["ticker"].to_list() == ["600519", None]


class TestProtocolAdapterProvider:
    """Direct Dishka provider bindings and fail-closed secondary source errors."""

    def test_secondary_fuyao_protocols_return_source_or_raise_when_unconfigured(
        self,
        tmp_path: Path,
    ) -> None:
        provider = ProtocolAdapterProvider()
        fake_fuyao = MagicMock(spec=FuyaoSource)

        assert provider.secondary_bars_source_protocol(fake_fuyao) is fake_fuyao
        assert provider.secondary_index_bars_source_protocol(fake_fuyao) is fake_fuyao
        assert provider.secondary_financials_source_protocol(fake_fuyao) is fake_fuyao
        assert provider.secondary_fund_nav_source_protocol(fake_fuyao) is fake_fuyao

        with pytest.raises(RuntimeError, match="secondary bars source is unconfigured"):
            provider.secondary_bars_source_protocol(None)
        with pytest.raises(
            RuntimeError, match="secondary index source is unconfigured"
        ):
            provider.secondary_index_bars_source_protocol(None)
        with pytest.raises(
            RuntimeError, match="secondary financials source is unconfigured"
        ):
            provider.secondary_financials_source_protocol(None)
        with pytest.raises(
            RuntimeError, match="secondary fund NAV source is unconfigured"
        ):
            provider.secondary_fund_nav_source_protocol(None)

        events = provider.secondary_adjustment_events_source_protocol(tmp_path)
        assert isinstance(events, FuyaoAdjustmentEventsSource)

    def test_lake_and_platform_protocol_bindings(self, tmp_path: Path) -> None:
        fx = build_lake_fixture(tmp_path, name="provider_lake")
        provider = ProtocolAdapterProvider()

        assert isinstance(
            provider.financial_reconcile_context(fx.lake_query, fx.reference_store),
            LakeFinancialReconcileContext,
        )
        assert isinstance(
            provider.comparison_store_protocol(fx.catalog_store),
            LakeComparisonStore,
        )
        assert isinstance(
            provider.instrument_store_protocol(fx.reference_store),
            LakeInstrumentStore,
        )

        fake_tushare = object()
        fake_accessor = MagicMock(spec=SourceAccessor)
        fake_accessor.tushare = fake_tushare
        assert provider.source_data_port(fake_accessor) is fake_tushare
