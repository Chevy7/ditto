"""Stream 4 unit coverage for protocol_adapters and r3_live_snapshot_builder."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_analysis.research.artifact_service import ResearchArtifactService
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_analysis.research.records import (
    ResearchDatasetSnapshotRecord,
    ResearchDatasetSpecRecord,
    ResearchSpineSnapshotRecord,
    ResearchSpineSpecRecord,
)
from ditto_application.processes.experiments.r2_live_gate_evidence import (
    NullR2LiveGateEvidenceReader,
)
from ditto_apps.registry.infra.protocol_adapters import (
    FuyaoAdjustmentEventsSource,
    LakeComparisonStore,
    LakeFinancialReconcileContext,
    LakeInstrumentStore,
    ProtocolAdapterProvider,
    R2LiveGateEvidenceProvider,
    r2_live_gate_reader_from_environment,
)
from ditto_apps.registry.live import r3_live_snapshot_builder as r3_builder
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.source_accessor import SourceAccessor
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_data.state.control_store import (
    InstrumentMasterRow,
    LakeCommitRecord,
    StateControlStore,
)
from ditto_platform.foundation import SQLiteClient
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
)

# ---------------------------------------------------------------------------
# Part 1: protocol_adapters.py
# ---------------------------------------------------------------------------


class TestR2LiveGateDefaultLoaderAndProvider:
    """Default R2 live-gate loader and Dishka provider fail-closed paths."""

    def test_default_loader_returns_null_reader_when_paths_missing(
        self,
        tmp_path: Path,
    ) -> None:
        reader = r2_live_gate_reader_from_environment(
            {
                "DITTO_R2_LIVE_REPORT_PATH": str(tmp_path / "missing-report.json"),
                "DITTO_R2_LIVE_SOURCE_MANIFEST_PATH": str(
                    tmp_path / "missing-manifest.json"
                ),
            }
        )

        assert isinstance(reader, NullR2LiveGateEvidenceReader)

    def test_r2_live_gate_provider_reads_environment(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("DITTO_R2_LIVE_REPORT_PATH", raising=False)
        monkeypatch.delenv("DITTO_R2_LIVE_SOURCE_MANIFEST_PATH", raising=False)
        provider = R2LiveGateEvidenceProvider()

        reader = provider.r2_live_gate_evidence_reader()

        assert isinstance(reader, NullR2LiveGateEvidenceReader)


class TestLakeFinancialReconcileContext:
    """Behavioral tests for LakeFinancialReconcileContext PIT statement reads."""

    def _seed_financial_lake(self, tmp_path: Path):
        fx = build_lake_fixture(tmp_path, name="fin_reconcile")
        seed_weekday_calendar(fx.store, date(2025, 4, 1), date(2025, 5, 10))
        seed_instruments(
            fx.store,
            [1, 2],
            ts_codes={1: "000001.SH", 2: "000002.SH"},
        )
        raw = pl.DataFrame(
            {
                "instrument_id": [1, 1, 2, 2],
                "ts_code": ["000001.SH", "000001.SH", "000002.SH", "000002.SH"],
                "end_date": [date(2024, 12, 31)] * 4,
                "f_ann_date": [date(2025, 4, 15)] * 4,
                "ann_date": [date(2025, 4, 15)] * 4,
                "statement_type": [
                    "income",
                    "balancesheet",
                    "income",
                    "cashflow",
                ],
                "report_type": [1, 1, 1, 1],
                "update_flag": [0, 0, 0, 0],
                "total_revenue": [100.0, 0.0, 200.0, 0.0],
                "n_income": [20.0, 0.0, 40.0, 0.0],
                "total_assets": [0.0, 500.0, 0.0, 0.0],
                "total_liab": [0.0, 200.0, 0.0, 0.0],
                "total_hldr_eqy_exc_min_int": [0.0, 300.0, 0.0, 0.0],
                "n_cashflow_act": [0.0, 0.0, 0.0, 35.0],
            },
            schema={
                "instrument_id": pl.Int64,
                "ts_code": pl.String,
                "end_date": pl.Date,
                "f_ann_date": pl.Date,
                "ann_date": pl.Date,
                "statement_type": pl.String,
                "report_type": pl.Int64,
                "update_flag": pl.Int64,
                "total_revenue": pl.Float64,
                "n_income": pl.Float64,
                "total_assets": pl.Float64,
                "total_liab": pl.Float64,
                "total_hldr_eqy_exc_min_int": pl.Float64,
                "n_cashflow_act": pl.Float64,
            },
        )
        fx.writer.write_partition("equity_financial_raw", raw, partition_key="2025")
        return fx

    def test_rejects_unsupported_financial_dataset(self, tmp_path: Path) -> None:
        fx = build_lake_fixture(tmp_path, name="fin_unsupported")
        ctx = LakeFinancialReconcileContext(fx.lake_query, fx.store)

        with pytest.raises(RuntimeError, match="unsupported financial dataset"):
            ctx.latest_statements("unknown_statement", "2025-05-01")

    def test_filters_by_statement_type_and_optional_tickers(
        self,
        tmp_path: Path,
    ) -> None:
        fx = self._seed_financial_lake(tmp_path)
        ctx = LakeFinancialReconcileContext(fx.lake_query, fx.store)

        all_income = ctx.latest_statements("income_statement", "2025-04-30")
        assert sorted(all_income["instrument_id"].to_list()) == [1, 2]
        assert set(all_income["statement_type"].to_list()) == {"income"}

        single_bs = ctx.latest_statements(
            "balance_sheet",
            "2025-04-30",
            tickers=["000001.SH"],
        )
        assert single_bs["instrument_id"].to_list() == [1]
        assert single_bs["statement_type"].to_list() == ["balancesheet"]

    def test_returns_empty_when_tickers_unresolved_or_before_ann_date(
        self,
        tmp_path: Path,
    ) -> None:
        fx = self._seed_financial_lake(tmp_path)
        ctx = LakeFinancialReconcileContext(fx.lake_query, fx.store)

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
                assert dataset_key == "equity_financial_raw"
                assert clock is not None
                assert instrument_ids is None
                return payload

        ctx = LakeFinancialReconcileContext(
            cast(LakeQueryService, _StubLakeQuery()),
            fx.store,
        )
        result = ctx.latest_statements("income_statement", "2025-04-30")

        assert result.equals(payload)


class TestLakeComparisonAndInstrumentStores:
    """Behavioral tests for LakeComparisonStore and LakeInstrumentStore."""

    def test_comparison_store_ignores_empty_and_records_non_empty_anomaly(
        self,
        tmp_path: Path,
    ) -> None:
        store = StateControlStore(tmp_path / "state")
        adapter = LakeComparisonStore(store)

        adapter.write_comparison("2025-05-01", pl.DataFrame(), "equity_daily")
        assert store.list_dq_anomalies(dataset_key="equity_daily") == []

        diff = pl.DataFrame({"instrument_id": [1, 2], "diff": [0.05, -0.03]})
        adapter.write_comparison("2025-05-01T15:00:00Z", diff, "equity_daily")

        anomalies = store.list_dq_anomalies(dataset_key="equity_daily")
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
        store = StateControlStore(tmp_path / "state")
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
            provider.financial_reconcile_context(fx.lake_query, fx.store),
            LakeFinancialReconcileContext,
        )
        assert isinstance(
            provider.comparison_store_protocol(fx.store),
            LakeComparisonStore,
        )
        assert isinstance(
            provider.instrument_store_protocol(fx.store),
            LakeInstrumentStore,
        )

        fake_client = MagicMock(spec=SQLiteClient)
        assert provider.compile_cache_backend(fake_client) is fake_client

        fake_tushare = object()
        fake_accessor = MagicMock(spec=SourceAccessor)
        fake_accessor.tushare = fake_tushare
        assert provider.source_data_port(fake_accessor) is fake_tushare


# ---------------------------------------------------------------------------
# Part 2: r3_live_snapshot_builder.py
# ---------------------------------------------------------------------------

_SESSIONS = (date(2026, 7, 30), date(2026, 7, 31))
_BENCHMARK_ID = 3_000_149
_STOCK_ID = 1_000_001
_ETF_ID = 2_000_001


@dataclass
class _InMemoryResearchCatalog:
    """Faithful in-memory stand-in for ResearchCatalogService replay & drift tests."""

    spine_specs: dict[str, ResearchSpineSpecRecord] = field(default_factory=dict)
    dataset_specs: dict[str, ResearchDatasetSpecRecord] = field(default_factory=dict)
    spine_snapshots: dict[str, ResearchSpineSnapshotRecord] = field(
        default_factory=dict
    )
    dataset_snapshots: dict[str, ResearchDatasetSnapshotRecord] = field(
        default_factory=dict
    )
    tamper_dataset_snapshot: bool = False

    def get_spine_spec(self, spine_id: str) -> ResearchSpineSpecRecord | None:
        return self.spine_specs.get(spine_id)

    def save_spine_spec(self, record: ResearchSpineSpecRecord) -> None:
        self.spine_specs[record.spine_id] = record

    def get_dataset_spec(self, dataset_id: str) -> ResearchDatasetSpecRecord | None:
        return self.dataset_specs.get(dataset_id)

    def save_dataset_spec(self, record: ResearchDatasetSpecRecord) -> None:
        self.dataset_specs[record.dataset_id] = record

    def get_spine_snapshot(
        self, spine_snapshot_id: str
    ) -> ResearchSpineSnapshotRecord | None:
        return self.spine_snapshots.get(spine_snapshot_id)

    def save_spine_snapshot(self, record: ResearchSpineSnapshotRecord) -> None:
        self.spine_snapshots[record.spine_snapshot_id] = record

    def get_dataset_snapshot(
        self, snapshot_id: str
    ) -> ResearchDatasetSnapshotRecord | None:
        existing = self.dataset_snapshots.get(snapshot_id)
        if existing is not None and self.tamper_dataset_snapshot:
            return replace(existing, row_count=existing.row_count + 99)
        return existing

    def save_dataset_snapshot(self, record: ResearchDatasetSnapshotRecord) -> None:
        self.dataset_snapshots[record.snapshot_id] = record


def _seed_r3_control_store(tmp_path: Path) -> StateControlStore:
    store = StateControlStore(tmp_path / "r3_state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=_BENCHMARK_ID,
                ts_code="000300.SH",
                ticker="000300",
                name="CSI 300",
                asset_class="index",
                exchange="SSE",
                list_date=date(2005, 4, 8),
            ),
            InstrumentMasterRow(
                instrument_id=_STOCK_ID,
                ts_code="000001.SZ",
                ticker="000001",
                name="Ping An Bank",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2010, 1, 4),
            ),
            InstrumentMasterRow(
                instrument_id=_ETF_ID,
                ts_code="510300.SH",
                ticker="510300",
                name="CSI 300 ETF",
                asset_class="etf",
                exchange="SSE",
                board="broad_index",
                list_date=date(2012, 5, 28),
                settlement_cycle=1,
                limit_pct=0.10,
            ),
        ]
    )
    for dataset_key in (
        "equity_daily",
        "equity_daily_basic",
        "equity_financial_ttm",
        "index_weights",
        "etf_daily",
        "index_daily",
    ):
        store.commit_lake_write(
            LakeCommitRecord(
                dataset_key=dataset_key,
                partition_key="2026",
                wave="daily",
                latest_business_date=date(2026, 7, 31),
                row_count=10,
                checksum_sha256=hashlib.sha256(dataset_key.encode()).hexdigest(),
                source="tushare",
            )
        )
    return store


def _patch_r3_frames(
    monkeypatch: pytest.MonkeyPatch,
    *,
    empty_stock_fundamentals: bool = False,
) -> None:
    """Install minimal valid Polars frames for the 5 11-year scan helpers."""

    def fake_calendar(
        _control_store: StateControlStore,
        *,
        authority_snapshot_id: str,
    ) -> tuple[pl.DataFrame, tuple[date, ...]]:
        frame = pl.DataFrame(
            {
                "trade_date": list(_SESSIONS),
                "is_open": [True, True],
                "source_snapshot_id": [authority_snapshot_id] * 2,
            },
            schema={
                "trade_date": pl.Date,
                "is_open": pl.Boolean,
                "source_snapshot_id": pl.String,
            },
        )
        return frame, _SESSIONS

    def fake_membership(
        _control_store: StateControlStore,
        _lake_query: LakeQueryService,
        *,
        lane: r3_builder.LiveLane,
        sessions: tuple[date, ...],
        authority_snapshot_id: str,
        options: r3_builder.LiveResearchSnapshotOptions,
    ) -> pl.DataFrame:
        _ = options
        member_id = _STOCK_ID if lane == "stock" else _ETF_ID
        return pl.DataFrame(
            {
                "trade_date": list(sessions),
                "instrument_id": [member_id] * len(sessions),
                "is_member": [True] * len(sessions),
                "known_at": [date(2026, 7, 29)] * len(sessions),
                "source_snapshot_id": [authority_snapshot_id] * len(sessions),
            },
            schema={
                "trade_date": pl.Date,
                "instrument_id": pl.Int64,
                "is_member": pl.Boolean,
                "known_at": pl.Date,
                "source_snapshot_id": pl.String,
            },
        )

    def fake_align(
        _root: Path,
        _lane: r3_builder.LiveLane,
        membership: pl.DataFrame,
    ) -> pl.DataFrame:
        return membership

    def fake_fundamental(
        _lake_query: LakeQueryService,
        lane: r3_builder.LiveLane,
        instrument_ids: tuple[int, ...],
        *,
        authority_snapshot_id: str,
    ) -> pl.DataFrame:
        schema = {
            "instrument_id": pl.Int64,
            "known_at": pl.Date,
            "roe": pl.Float64,
            "net_margin": pl.Float64,
            "eps": pl.Float64,
            "net_income": pl.Float64,
            "equity": pl.Float64,
            "earnings_per_share": pl.Float64,
            "market_cap": pl.Float64,
            "source_snapshot_id": pl.String,
        }
        if lane == "stock" and empty_stock_fundamentals:
            return pl.DataFrame(schema=schema)
        return pl.DataFrame(
            {
                "instrument_id": list(instrument_ids),
                "known_at": [date(2026, 7, 1)] * len(instrument_ids),
                "roe": [0.15] * len(instrument_ids),
                "net_margin": [0.12] * len(instrument_ids),
                "eps": [1.5] * len(instrument_ids),
                "net_income": [100.0] * len(instrument_ids),
                "equity": [650.0] * len(instrument_ids),
                "earnings_per_share": [1.5] * len(instrument_ids),
                "market_cap": [1_000.0] * len(instrument_ids),
                "source_snapshot_id": [authority_snapshot_id] * len(instrument_ids),
            },
            schema=schema,
        )

    def fake_bars(
        _root: Path,
        lane: r3_builder.LiveLane,
        _membership: pl.DataFrame,
        sessions: tuple[date, ...],
        *,
        authority_snapshot_id: str,
    ) -> pl.DataFrame:
        member_id = _STOCK_ID if lane == "stock" else _ETF_ID
        rows: list[dict[str, object]] = []
        for day in sessions:
            for iid in (member_id, _BENCHMARK_ID):
                rows.append(
                    {
                        "trade_date": day,
                        "instrument_id": iid,
                        "open": 10.0,
                        "high": 10.5,
                        "low": 9.8,
                        "close": 10.2,
                        "prev_close": 10.0,
                        "volume": 50_000.0,
                        "amount": 510_000.0,
                        "is_suspended": False,
                        "limit_up": 11.0,
                        "limit_down": 9.0,
                        "avg_volume_20d": 48_000.0,
                        "adj_factor": 1.0,
                        "source_snapshot_id": authority_snapshot_id,
                    }
                )
        return pl.DataFrame(
            rows,
            schema={
                "trade_date": pl.Date,
                "instrument_id": pl.Int64,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "prev_close": pl.Float64,
                "volume": pl.Float64,
                "amount": pl.Float64,
                "is_suspended": pl.Boolean,
                "limit_up": pl.Float64,
                "limit_down": pl.Float64,
                "avg_volume_20d": pl.Float64,
                "adj_factor": pl.Float64,
                "source_snapshot_id": pl.String,
            },
        ).sort(["trade_date", "instrument_id"])

    monkeypatch.setattr(r3_builder, "_calendar", fake_calendar)
    monkeypatch.setattr(r3_builder, "_live_membership", fake_membership)
    monkeypatch.setattr(r3_builder, "align_live_membership", fake_align)
    monkeypatch.setattr(r3_builder, "_fundamental", fake_fundamental)
    monkeypatch.setattr(r3_builder, "build_live_bars", fake_bars)


class TestBuildLiveResearchSnapshot:
    """Behavioral build, idempotent replay, and drift guards for R3 snapshots."""

    def test_etf_snapshot_build_and_idempotent_replay_and_drift_detection(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = _seed_r3_control_store(tmp_path)
        artifact_service = ResearchArtifactService(artifact_root=tmp_path / "artifacts")
        catalog = _InMemoryResearchCatalog()
        _patch_r3_frames(monkeypatch)
        opts = r3_builder.LiveResearchSnapshotOptions(
            created_at=datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
        )

        first = r3_builder.build_live_research_snapshot(
            lane="etf",
            data_root=tmp_path,
            artifact_service=artifact_service,
            catalog_service=cast(ResearchCatalogService, catalog),
            control_store=store,
            lake_query=cast(LakeQueryService, object()),
            options=opts,
        )
        assert first.lane == "etf"
        assert first.dataset_id == "r3-live-etf-golden"
        assert first.row_count == 4
        assert first.snapshot_id in catalog.dataset_snapshots

        # Idempotent replay hits equal existing spine_spec, dataset_spec,
        # spine_snapshot, and dataset_snapshot branches.
        second = r3_builder.build_live_research_snapshot(
            lane="etf",
            data_root=tmp_path,
            artifact_service=artifact_service,
            catalog_service=cast(ResearchCatalogService, catalog),
            control_store=store,
            lake_query=cast(LakeQueryService, object()),
            options=opts,
        )
        assert second.snapshot_id == first.snapshot_id
        assert second.manifest_hash == first.manifest_hash

        # Tampering with persisted dataset snapshot triggers catalog replay drift.
        catalog.tamper_dataset_snapshot = True
        with pytest.raises(ValueError, match="catalog replay drift"):
            r3_builder.build_live_research_snapshot(
                lane="etf",
                data_root=tmp_path,
                artifact_service=artifact_service,
                catalog_service=cast(ResearchCatalogService, catalog),
                control_store=store,
                lake_query=cast(LakeQueryService, object()),
                options=opts,
            )

    def test_stock_snapshot_build_with_default_timestamp_and_dependencies(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = _seed_r3_control_store(tmp_path)
        artifact_service = ResearchArtifactService(artifact_root=tmp_path / "artifacts")
        catalog = _InMemoryResearchCatalog()
        _patch_r3_frames(monkeypatch)

        built = r3_builder.build_live_research_snapshot(
            lane="stock",
            data_root=tmp_path,
            artifact_service=artifact_service,
            catalog_service=cast(ResearchCatalogService, catalog),
            control_store=store,
            lake_query=cast(LakeQueryService, object()),
        )

        assert built.lane == "stock"
        assert built.dataset_id == "r3-live-stock-golden"
        assert built.row_count == 4
        kinds = {item["artifact_kind"] for item in built.input_evidence}
        assert "dependency_adj_factor" in kinds
        assert "dependency_income_statement" in kinds
        assert "factor" in kinds

    def test_stock_snapshot_rejects_empty_complete_fundamentals(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = _seed_r3_control_store(tmp_path)
        artifact_service = ResearchArtifactService(artifact_root=tmp_path / "artifacts")
        catalog = _InMemoryResearchCatalog()
        _patch_r3_frames(monkeypatch, empty_stock_fundamentals=True)

        with pytest.raises(
            ValueError, match="live stock membership has no complete fundamentals"
        ):
            r3_builder.build_live_research_snapshot(
                lane="stock",
                data_root=tmp_path,
                artifact_service=artifact_service,
                catalog_service=cast(ResearchCatalogService, catalog),
                control_store=store,
                lake_query=cast(LakeQueryService, object()),
            )

    def test_manifest_publication_hash_drift_raises(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = _seed_r3_control_store(tmp_path)
        real_artifacts = ResearchArtifactService(artifact_root=tmp_path / "artifacts")
        catalog = _InMemoryResearchCatalog()
        _patch_r3_frames(monkeypatch)

        class _DriftOnManifestArtifactService:
            def publish_frozen_research_input(
                self, input_id: str, payload: bytes
            ) -> str:
                if input_id.startswith("r3-live-etf-") and "@sha256:" not in input_id:
                    return "0" * 64
                return real_artifacts.publish_frozen_research_input(input_id, payload)

        with pytest.raises(
            ValueError, match="frozen snapshot manifest publication hash drift"
        ):
            r3_builder.build_live_research_snapshot(
                lane="etf",
                data_root=tmp_path,
                artifact_service=cast(
                    ResearchArtifactService, _DriftOnManifestArtifactService()
                ),
                catalog_service=cast(ResearchCatalogService, catalog),
                control_store=store,
                lake_query=cast(LakeQueryService, object()),
            )

    def test_build_composed_live_research_snapshot_resolves_ports_and_closes_container(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = _seed_r3_control_store(tmp_path)
        artifact_service = ResearchArtifactService(artifact_root=tmp_path / "artifacts")
        catalog = _InMemoryResearchCatalog()
        lake_query = cast(LakeQueryService, object())
        _patch_r3_frames(monkeypatch)

        closed = False

        class _FakeContainer:
            def get(self, key: type[object]) -> object:
                mapping: dict[type[object], object] = {
                    ResearchArtifactService: artifact_service,
                    ResearchCatalogService: catalog,
                    StateControlStore: store,
                    LakeQueryService: lake_query,
                }
                return mapping[key]

            def close(self) -> None:
                nonlocal closed
                closed = True

        monkeypatch.setattr(r3_builder, "make_app_container", _FakeContainer)

        result = r3_builder.build_composed_live_research_snapshot(
            lane="etf",
            data_root=tmp_path,
            etf_tickers=("510300",),
        )

        assert closed is True
        assert result.lane == "etf"
        assert result.dataset_id == "r3-live-etf-golden"
