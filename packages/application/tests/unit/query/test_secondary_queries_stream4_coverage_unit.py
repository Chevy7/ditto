"""Stream 4 unit coverage for secondary application query modules."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries import (
    historical_universe as hu_mod,
)
from ditto_application.queries import (
    ingestion_status as ing_mod,
)
from ditto_application.queries.backtest import (
    BacktestQueryEvidence,
    BacktestQueryFacade,
)
from ditto_application.queries.historical_universe import (
    HistoricalUniverseQuery,
    HistoricalUniverseSources,
    empty_published_history,
)
from ditto_application.queries.ingestion_status import (
    DatasetStatus,
    IngestionStatusQueryFacade,
    summarize_status_by_maturity,
)
from ditto_data.catalog import default_dataset_metadata
from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    IngestionRunInput,
    LakeCommitRecord,
)
from ditto_kernel.query_clock import QueryClock
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.artifact_evidence import ArtifactFileLayout
from ditto_strategy.runs.models import StrategyRunRecord
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)

# ---------------------------------------------------------------------------
# Helpers for BacktestQueryFacade
# ---------------------------------------------------------------------------


def _run_record(
    run_id: str = "run-001",
    *,
    strategy_id: str = "strat-001",
    strategy_version: str = "1",
    status: str = "completed",
    config_json: str = "{}",
) -> StrategyRunRecord:
    return StrategyRunRecord(
        run_id=run_id,
        strategy_id=strategy_id,
        strategy_version=strategy_version,
        status=status,
        config_json=config_json,
    )


def _artifact_record(
    *,
    run_id: str = "run-001",
    strategy_id: str = "strat-001",
    artifact_id: str | None = None,
    artifact_type: ArtifactKind = ArtifactKind.BACKTEST_REPORT,
    file_path: str = "",
    metadata: dict[str, object] | None = None,
) -> StrategyArtifactRecord:
    return StrategyArtifactRecord(
        artifact_id=artifact_id or f"{run_id}:{artifact_type.value}",
        strategy_id=strategy_id,
        run_id=run_id,
        artifact_type=artifact_type,
        file_path=file_path,
        metadata=metadata or {},
    )


def _backtest_facade(
    *,
    run_model: MagicMock | None = None,
    artifact_service: MagicMock | None = None,
    artifact_reader: MagicMock | None = None,
    market: MagicMock | None = None,
    evidence: BacktestQueryEvidence = BacktestQueryEvidence(),
) -> BacktestQueryFacade:
    return BacktestQueryFacade(
        trade_facade=MagicMock(spec=["query_trades"]),
        run_model=run_model
        or MagicMock(spec=["list_runs", "list_runs_page", "get_run"]),
        audit_service=MagicMock(spec=["query"]),
        artifact_service=artifact_service
        or MagicMock(spec=["list_for_runs", "get_artifact"]),
        artifact_reader=artifact_reader
        or MagicMock(spec=["read_json", "read_parquet", "exists"]),
        market=market,
        evidence=evidence,
    )


def _write_indexed_report_dir(
    tmp_path: Path,
    run_id: str,
    *,
    report_payload: dict[str, object],
    nav_frame: pl.DataFrame | None = None,
) -> tuple[ArtifactFileLayout, StrategyArtifactRecord]:
    layout = ArtifactFileLayout(tmp_path / "artifacts")
    report_dir = layout.report_dir(run_id)
    report_dir.mkdir(parents=True, exist_ok=True)
    report_bytes = json.dumps(
        report_payload, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    (report_dir / "backtest_report.json").write_bytes(report_bytes)
    files: dict[str, str] = {
        "backtest_report.json": hashlib.sha256(report_bytes).hexdigest()
    }
    if nav_frame is not None:
        nav_path = report_dir / "nav.parquet"
        nav_frame.write_parquet(nav_path)
        files["nav.parquet"] = hashlib.sha256(nav_path.read_bytes()).hexdigest()
    record = _artifact_record(
        run_id=run_id,
        artifact_type=ArtifactKind.BACKTEST_REPORT,
        file_path=str(report_dir),
        metadata={"report_files": files},
    )
    return layout, record


# ---------------------------------------------------------------------------
# Part 1: backtest.py
# ---------------------------------------------------------------------------


class TestBacktestQueryFacadeEdges:
    """Uncovered request, participation, NAV, benchmark, and replay-evidence paths."""

    def test_legacy_frequency_issue_ignores_mismatched_strategy_or_bad_json(
        self,
    ) -> None:
        run_model = MagicMock(spec=["list_runs", "get_run"])
        artifact_service = MagicMock(spec=["list_for_runs", "get_artifact"])
        artifact_service.list_for_runs.return_value = []
        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.exists.return_value = False
        facade = _backtest_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )

        # Legacy run_id "77ce20b4": wrong strategy, broken JSON, non-dict JSON
        records = [
            _run_record("77ce20b4", strategy_id="other_strategy", config_json="{}"),
            _run_record(
                "77ce20b4",
                strategy_id="seed_stock_selection_rotation",
                config_json="{bad-json",
            ),
            _run_record(
                "77ce20b4",
                strategy_id="seed_stock_selection_rotation",
                config_json='["not-a-dict"]',
            ),
        ]
        run_model.list_runs.return_value = records

        summaries = facade.list_runs()

        assert [s.frequency_issue for s in summaries] == [None, None, None]

    def test_get_request_validation_purposes_lake_watermark_and_evidence_errors(
        self,
        tmp_path: Path,
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="bt_req_lake")
        seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 10))
        seed_instruments(fx.reference_store, [1])
        write_equity_bars(
            fx.writer,
            pl.DataFrame(
                {
                    "instrument_id": [1],
                    "trade_date": [date(2026, 1, 5)],
                    "close": [10.0],
                }
            ),
        )
        layout = ArtifactFileLayout(tmp_path / "artifacts")

        run_model = MagicMock(spec=["get_run"])
        artifact_service = MagicMock(spec=["get_artifact", "list_for_runs"])
        facade = _backtest_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            evidence=BacktestQueryEvidence(
                lake_market=fx.lake_market,
                artifacts=layout,
            ),
        )

        # 1. Missing run -> None
        run_model.get_run.return_value = None
        assert facade.get_request("missing") is None

        # 2. Invalid JSON & non-dict JSON -> AppQueryError
        run_model.get_run.return_value = _run_record("r-bad", config_json="{broken")
        with pytest.raises(AppQueryError, match="invalid saved backtest request"):
            facade.get_request("r-bad")

        run_model.get_run.return_value = _run_record("r-list", config_json="[1, 2]")
        with pytest.raises(AppQueryError, match="invalid saved backtest request"):
            facade.get_request("r-list")

        # 3. Empty config -> unclassified purpose, no artifacts -> participation None
        run_model.get_run.return_value = _run_record("r-empty", config_json="")
        artifact_service.get_artifact.return_value = None
        empty_req = facade.get_request("r-empty")
        assert empty_req is not None
        assert empty_req["purpose"] == "unclassified"
        assert empty_req["participation_summary"] is None

        # 4. Strict snapshot replay + valid lake watermark (matching gen-1)
        valid_version = fx.lake_market.version_id("eq_bar_daily")
        run_model.get_run.return_value = _run_record(
            "r-snap",
            config_json=json.dumps(
                {
                    "research_snapshot_id": "snap-001",
                    "data_version_id": valid_version,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        )
        snap_req = facade.get_request("r-snap")
        assert snap_req is not None
        assert snap_req["purpose"] == "strict_snapshot_replay"
        assert snap_req["limitations"] == []

        # 4b. Non-lake data_version_id skips lake watermark verification (413->424)
        run_model.get_run.return_value = _run_record(
            "r-legacy-ver",
            config_json=json.dumps(
                {"data_version_id": "legacy-v1"},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        )
        legacy_req = facade.get_request("r-legacy-ver")
        assert legacy_req is not None
        assert legacy_req["data_version_id"] == "legacy-v1"
        assert legacy_req["limitations"] == []

        # 5. Restricted suspension valuation + unavailable pinned generation + bad
        # participation path -> resolve_artifact returns None -> limitation appended
        bad_part_artifact = _artifact_record(
            run_id="r-restr",
            artifact_type=ArtifactKind.DAILY_PARTICIPATION,
            file_path="relative/wrong/location",
        )
        inputs_artifact = _artifact_record(
            run_id="r-restr",
            artifact_type=ArtifactKind.HISTORICAL_INPUTS,
            metadata={
                "restricted_suspension_valuation": True,
                "data_version_id": "lake-v2:eq_bar_daily:gen-999",
            },
        )
        run_model.get_run.return_value = _run_record(
            "r-restr",
            config_json=json.dumps(
                {"historical_reconstruction": True},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        )
        artifact_service.get_artifact.side_effect = lambda aid: (
            inputs_artifact if aid == "r-restr:historical_inputs" else bad_part_artifact
        )
        restr_req = facade.get_request("r-restr")
        assert restr_req is not None
        assert restr_req["purpose"] == "limited_historical_research"
        assert restr_req["input_status"] == "restricted"
        limitations = cast("list[str]", restr_req["limitations"])
        assert any("watermark unavailable" in msg for msg in limitations)
        assert any("location is invalid" in msg for msg in limitations)

        # 6. Mismatched artifact identity in _request_inputs -> recorded as limitation
        mismatched = _artifact_record(
            run_id="other-run",
            artifact_id="r-mismatch:historical_inputs",
            artifact_type=ArtifactKind.HISTORICAL_INPUTS,
        )
        run_model.get_run.return_value = _run_record("r-mismatch", config_json="{}")
        artifact_service.get_artifact.side_effect = lambda aid: (
            mismatched if aid == "r-mismatch:historical_inputs" else None
        )
        mismatch_req = facade.get_request("r-mismatch")
        assert mismatch_req is not None
        assert any(
            "evidence identity is invalid" in str(msg)
            for msg in cast("list[object]", mismatch_req["limitations"])
        )

    def test_get_participation_and_yearly_performance_missing_paths(self) -> None:
        run_model = MagicMock(spec=["get_run"])
        artifact_service = MagicMock(spec=["get_artifact", "list_for_runs"])
        facade = _backtest_facade(
            run_model=run_model, artifact_service=artifact_service
        )

        run_model.get_run.return_value = None
        assert facade.get_participation("missing", identity="id-1") is None
        assert facade.get_yearly_performance("missing") == []

        run_model.get_run.return_value = _run_record("r-1")
        artifact_service.get_artifact.return_value = None
        artifact_service.list_for_runs.return_value = []
        with pytest.raises(
            AppQueryError, match="participation evidence is unavailable"
        ):
            facade.get_participation("r-1", identity="id-1")
        assert facade.get_yearly_performance("r-1") == []

    def test_nav_error_paths_location_read_missing_and_invalid(
        self, tmp_path: Path
    ) -> None:
        layout = ArtifactFileLayout(tmp_path / "artifacts")
        artifact_service = MagicMock(spec=["list_for_runs", "get_artifact"])
        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        facade = _backtest_facade(
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
            evidence=BacktestQueryEvidence(artifacts=layout),
        )

        # 1. Indexed artifact with unresolvable relative path -> location invalid
        bad_loc = _artifact_record(
            run_id="r-loc",
            file_path="wrong/relative/path",
            metadata={"report_files": {"nav.parquet": "abc"}},
        )
        artifact_service.list_for_runs.return_value = [bad_loc]
        with pytest.raises(AppQueryError, match="NAV location is invalid"):
            facade.get_nav_series("r-loc")

        # 2. Non-indexed artifact with empty file_path -> returns []
        empty_path = _artifact_record(run_id="r-empty-path", file_path="")
        artifact_service.list_for_runs.return_value = [empty_path]
        assert facade.get_nav_series("r-empty-path") == []

        # 3. read_parquet raises OSError -> cannot be read
        valid_legacy = _artifact_record(run_id="r-os", file_path=str(tmp_path))
        artifact_service.list_for_runs.return_value = [valid_legacy]
        artifact_reader.read_parquet.side_effect = OSError("disk error")
        with pytest.raises(AppQueryError, match="NAV cannot be read"):
            facade.get_nav_series("r-os")

        # 4. Indexed artifact where read_parquet returns None -> NAV is missing
        layout2, indexed = _write_indexed_report_dir(
            tmp_path,
            "r-none",
            report_payload={"run_id": "r-none"},
            nav_frame=pl.DataFrame({"trade_date": ["2026-01-05"], "nav": [1.0]}),
        )
        facade2 = _backtest_facade(
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
            evidence=BacktestQueryEvidence(artifacts=layout2),
        )
        artifact_service.list_for_runs.return_value = [indexed]
        artifact_reader.read_parquet.side_effect = None
        artifact_reader.read_parquet.return_value = None
        with pytest.raises(AppQueryError, match="stored backtest NAV is missing"):
            facade2.get_nav_series("r-none")

        # 5. Indexed artifact with NaN nav -> NAV is invalid
        artifact_reader.read_parquet.return_value = pl.DataFrame(
            {"trade_date": ["2026-01-05"], "nav": [float("nan")]}
        )
        with pytest.raises(AppQueryError, match="stored backtest NAV is invalid"):
            facade2.get_nav_series("r-none")

    def test_benchmark_gap_corrupt_captured_legacy_errors_and_resumed_coverage(
        self, tmp_path: Path
    ) -> None:
        # 1. Legacy benchmark return catches AttributeError / ValueError
        run_model = MagicMock(spec=["get_run"])
        artifact_service = MagicMock(spec=["list_for_runs", "get_artifact"])
        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        market = MagicMock(spec=["find_bars"])
        facade = _backtest_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
            market=market,
        )
        legacy_run = _run_record(
            "r-leg",
            config_json=json.dumps(
                {"benchmark_id": 100}, ensure_ascii=False, separators=(",", ":")
            ),
        )
        legacy_art = _artifact_record(run_id="r-leg", file_path=str(tmp_path))
        run_model.get_run.return_value = legacy_run
        artifact_service.list_for_runs.return_value = [legacy_art]
        artifact_reader.read_parquet.return_value = pl.DataFrame(
            {"trade_date": ["2026-01-05"], "nav": [1.0]}
        )
        artifact_reader.read_json.return_value = {"alpha_stats": "not-a-dict"}
        assert facade.get_benchmark_return("r-leg") is None

        # 2. Legacy benchmark series with zero base close -> returns []
        market.find_bars.return_value = pl.DataFrame(
            {"trade_date": [date(2026, 1, 5)], "close": [0.0]}
        )
        assert facade.get_benchmark_nav_series("r-leg") == []

        # 3. Indexed empty NAV without benchmark_id -> (None, True)
        layout, empty_nav_rec = _write_indexed_report_dir(
            tmp_path,
            "r-enav",
            report_payload={"run_id": "r-enav", "nav_series": []},
            nav_frame=pl.DataFrame(schema={"trade_date": pl.String, "nav": pl.Float64}),
        )
        facade_idx = _backtest_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
            evidence=BacktestQueryEvidence(artifacts=layout),
        )
        run_model.get_run.return_value = _run_record("r-enav", config_json="{broken")
        artifact_service.list_for_runs.return_value = [empty_nav_rec]
        artifact_reader.read_parquet.return_value = pl.DataFrame(
            schema={"trade_date": pl.String, "nav": pl.Float64}
        )
        assert facade_idx.get_benchmark_nav_series("r-enav") is None

        # 4. Indexed report with resume_from_run_id + include_yearly coverage
        #    and invalid benchmark_gap (non-dict, then non-list missing_dates)
        nav_ok = pl.DataFrame({"trade_date": ["2026-01-05"], "nav": [1.0]})
        layout_r, rec_r = _write_indexed_report_dir(
            tmp_path,
            "r-res",
            report_payload={"run_id": "r-res"},
            nav_frame=nav_ok,
        )
        facade_r = _backtest_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
            evidence=BacktestQueryEvidence(artifacts=layout_r),
        )
        run_model.get_run.return_value = _run_record(
            "r-res",
            config_json=json.dumps(
                {"resume_from_run_id": "parent-0"},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        )
        artifact_service.list_for_runs.return_value = [rec_r]
        artifact_reader.read_parquet.return_value = nav_ok
        artifact_reader.read_json.return_value = {"run_id": "r-res"}
        rep = facade_r.get_report("r-res", include_yearly=True)
        assert rep is not None
        assert any("已恢复的账户前缀" in msg for msg in rep["coverage"]["limitations"])

        # Non-dict benchmark_gap
        artifact_reader.read_json.return_value = {
            "run_id": "r-res",
            "benchmark_gap": "invalid",
        }
        with pytest.raises(AppQueryError, match="benchmark gap is invalid"):
            facade_r.get_report("r-res", include_yearly=True)

        # Non-list missing_dates in benchmark_gap
        artifact_reader.read_json.return_value = {
            "run_id": "r-res",
            "benchmark_gap": {"benchmark_id": 1, "missing_dates": "bad"},
        }
        with pytest.raises(AppQueryError, match="benchmark gap is invalid"):
            facade_r.get_report("r-res", include_yearly=True)

        # 5. Corrupt captured benchmark_nav (<= 0) -> AppQueryError
        artifact_reader.read_parquet.return_value = pl.DataFrame(
            {"trade_date": ["2026-01-05"], "nav": [1.0], "benchmark_nav": [0.0]}
        )
        with pytest.raises(AppQueryError, match="captured benchmark is incomplete"):
            facade_r.get_benchmark("r-res")

    def test_replay_evidence_summary_reports_missing_sections(
        self, tmp_path: Path
    ) -> None:
        run_model = MagicMock(spec=["get_run"])
        artifact_service = MagicMock(spec=["list_for_runs", "get_artifact"])
        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        facade = _backtest_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )

        # Case A: missing original_run_id + non-dict proof_resume -> 3 missing sections
        proof_art = _artifact_record(
            run_id="replay-1",
            artifact_type=ArtifactKind.REPLAY_PROOF,
            file_path=str(tmp_path),
        )
        run_model.get_run.return_value = _run_record("replay-1")
        artifact_service.list_for_runs.return_value = [proof_art]
        artifact_reader.read_json.return_value = {
            "original_run_id": "",
            "original_resume_provenance": "not-a-dict",
            "is_reproducible": True,
            "input_data_match": True,
        }
        summary_a = facade.get_replay_evidence_summary("replay-1")
        assert summary_a is not None
        assert summary_a.missing_sections == (
            "original_run_id",
            "original_report",
            "proof_original_resume_provenance",
        )

        # Case B: original report exists without resume_provenance
        orig_report_art = _artifact_record(
            run_id="orig-1",
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=str(tmp_path),
        )
        run_model.get_run.side_effect = _run_record
        artifact_service.list_for_runs.side_effect = lambda run_ids, *_args: (
            [proof_art] if run_ids == ("replay-1",) else [orig_report_art]
        )
        artifact_reader.read_json.side_effect = [
            {
                "original_run_id": "orig-1",
                "original_resume_provenance": {"step": 1},
                "is_reproducible": True,
                "input_data_match": True,
            },
            {"run_id": "orig-1"},
        ]
        summary_b = facade.get_replay_evidence_summary("replay-1")
        assert summary_b is not None
        assert summary_b.missing_sections == ("report_resume_provenance",)


# ---------------------------------------------------------------------------
# Part 2: ingestion_status.py
# ---------------------------------------------------------------------------


class TestIngestionStatusCoverage:
    """Watermark fallback freshness, history sorting, maturity warnings, and _utcnow."""

    def test_summarize_status_by_maturity_handles_unknown_freshness_bucket(
        self,
    ) -> None:
        statuses = [
            DatasetStatus(
                dataset="custom_ds",
                latest_date=None,
                latest_status=None,
                dataset_maturity=None,
                record_count=0,
                last_attempt=None,
                catalog_freshness_status="unexpected_bucket",
            )
        ]

        summary = summarize_status_by_maturity(statuses)

        assert len(summary) == 1
        assert summary[0].maturity == "unknown"
        assert summary[0].dataset_count == 1
        assert summary[0].fresh_count == 0
        assert summary[0].missing_count == 0

    def test_watermark_fallback_freshness_statuses_and_invalid_timestamp(
        self, tmp_path: Path
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="ing_wm")
        # 1. ready watermark with NO ingestion runs (direct commit)
        fx.catalog_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="eq_bar_daily",
                partition_key="2026",
                wave="daily",
                latest_business_date=date(2026, 6, 1),
                row_count=50,
                checksum_sha256="a" * 64,
                source="tushare",
            )
        )
        # 2. degraded watermark + failed ingestion run
        fx.catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave="daily",
                dataset_key="etf_bar_daily",
                status="failed",
                target_date=date(2026, 6, 1),
                error_message="partial fetch",
                update_watermark_status="degraded",
            )
        )
        # 3. optional_skip watermark
        fx.catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave="daily",
                dataset_key="idx_bar_daily",
                status="skipped",
                target_date=date(2026, 6, 1),
                update_watermark_status="optional_skip",
                optional_skip=True,
            )
        )
        # 4. failed watermark -> freshness "missing"
        fx.catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave="daily",
                dataset_key="fin_statement_vintages",
                status="failed",
                target_date=date(2026, 6, 1),
                error_message="boom",
                update_watermark_status="failed",
            )
        )

        # Use a wrapper store on top of fx.store for the bad updated_at edge case
        facade = IngestionStatusQueryFacade(lake_market=fx.lake_market)
        statuses = {
            item.dataset: item
            for item in facade.get_status(
                [
                    "stock_daily",
                    "etf_daily",
                    "index_daily",
                    "cash_flow",
                    "unknown_custom_dataset",
                ]
            )
        }

        # Verify watermark-backed freshness across all dataset states.
        assert statuses["stock_daily"].catalog_freshness_status == "fresh"
        assert statuses["stock_daily"].catalog_storage_uri == "lake-v2://eq_bar_daily"
        assert statuses["etf_daily"].latest_status == "failed"
        assert statuses["etf_daily"].catalog_freshness_status == "stale"
        assert statuses["index_daily"].catalog_freshness_status == "not_applicable"
        assert statuses["cash_flow"].catalog_freshness_status == "missing"
        assert statuses["cash_flow"].dataset_maturity_warning is not None
        assert "experimental" in statuses["cash_flow"].dataset_maturity_warning
        assert statuses["unknown_custom_dataset"].dataset_maturity is None
        assert statuses["unknown_custom_dataset"].dataset_maturity_warning is None

        # Watermark with no runs + unparseable updated_at -> hits 225->226 & 263-264
        mock_market = MagicMock()
        mock_market.catalog_store.get_watermark.return_value = DatasetWatermarkRow(
            dataset_key="eq_bar_daily",
            wave="daily",
            latest_business_date=date(2026, 6, 1),
            row_count=10,
            lake_generation_id=3,
            status="ready",
            source="tushare",
            degraded_reason=None,
            optional_skip=False,
            updated_at="not-an-iso-timestamp",
        )
        mock_market.catalog_store.list_ingestion_runs.return_value = []
        wm_only_status = IngestionStatusQueryFacade(lake_market=mock_market).get_status(
            ["stock_daily"]
        )[0]
        assert wm_only_status.latest_status == "success"
        assert wm_only_status.catalog_freshness_at is None
        assert wm_only_status.catalog_schema_hash == "gen-3"

    def test_reserved_maturity_warning_and_not_applicable_without_sla(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mock_market = MagicMock()
        mock_market.catalog_store.get_watermark.return_value = None
        mock_market.catalog_store.list_ingestion_runs.return_value = []

        reserved_meta = replace(
            default_dataset_metadata()["stock_daily"],
            maturity="reserved",
            freshness_sla_hours=None,
        )
        monkeypatch.setattr(
            ing_mod,
            "default_dataset_metadata",
            lambda: {"stock_daily": reserved_meta},
        )
        status = IngestionStatusQueryFacade(lake_market=mock_market).get_status(
            ["stock_daily"]
        )[0]

        assert status.dataset_maturity == "reserved"
        assert status.catalog_freshness_status == "not_applicable"
        assert status.dataset_maturity_warning == (
            "reserved data is not available for runtime use"
        )

    def test_get_history_maps_legacy_and_lake_keys_and_sorts_descending(
        self, tmp_path: Path
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="ing_hist")
        fx.catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave="daily",
                dataset_key="eq_bar_daily",
                status="success",
                target_date=date(2026, 6, 1),
                rows_written=100,
            )
        )
        fx.catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave="daily",
                dataset_key="eq_bar_daily",
                status="failed",
                target_date=date(2026, 6, 3),
                rows_written=0,
                error_message="network timeout",
            )
        )
        fx.catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave="daily",
                dataset_key="eq_bar_daily",
                status="success",
                target_date=None,
                rows_written=50,
            )
        )

        facade = IngestionStatusQueryFacade(lake_market=fx.lake_market)
        limited = facade.get_history("stock_daily", limit=2)
        all_items = facade.get_history("eq_bar_daily", limit=10)

        assert len(limited) == 2
        assert len(all_items) == 3
        dates = [item.trade_date for item in all_items]
        assert dates == sorted(dates, reverse=True)
        failed = [item for item in all_items if item.status == "failed"]
        assert len(failed) == 1
        assert failed[0].error_message == "network timeout"


# ---------------------------------------------------------------------------
# Part 3: historical_universe.py
# ---------------------------------------------------------------------------


class TestHistoricalUniverseCoverage:
    """Scope validation, clock resolution, registry restriction, and published stock."""

    def test_sources_validation_and_publication_scope(self) -> None:
        with pytest.raises(AppQueryError, match="HISTORY_SCOPE_INVALID"):
            HistoricalUniverseSources(universe_id="", asset_kind="stock")

        with pytest.raises(AppQueryError, match="HISTORY_SNAPSHOT_MISSING"):
            HistoricalUniverseSources(
                universe_id="u1",
                asset_kind="stock",
                master_snapshot_ids=("   ",),
            )

        with pytest.raises(AppQueryError, match="ETF_INDEX_MEMBERSHIP_UNSUPPORTED"):
            HistoricalUniverseSources(
                universe_id="u1",
                asset_kind="etf",
                membership_snapshot_ids=("m1",),
            )

        with pytest.raises(AppQueryError, match="MEMBERSHIP_SCOPE_MISSING"):
            HistoricalUniverseSources(
                universe_id="u1",
                asset_kind="stock",
                index_id="  ",
            )

        with pytest.raises(AppQueryError, match="MEMBERSHIP_SCOPE_MISSING"):
            HistoricalUniverseSources(
                universe_id="u1",
                asset_kind="stock",
                registry_member_ids=(),
            )

        valid = HistoricalUniverseSources(
            universe_id="u1",
            asset_kind="stock",
            master_snapshot_ids=("snap-b", "snap-a"),
        )
        assert valid.publication_scope.startswith("historical-universe-")
        assert valid.publication_scope == valid.publication_scope

    def test_resolve_clock_cutoff_variants_and_errors(self, tmp_path: Path) -> None:
        fx = build_lake_fixture(tmp_path, name="hu_clock")
        seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 15))
        seed_instruments(fx.reference_store, [1, 2])
        write_equity_bars(
            fx.writer,
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "trade_date": [date(2026, 1, 5), date(2026, 1, 5)],
                    "close": [10.0, 20.0],
                }
            ),
        )
        query = HistoricalUniverseQuery(fx.lake_market)
        sources = HistoricalUniverseSources(universe_id="u1", asset_kind="stock")
        pinned = query.pin(sources)

        # Missing cutoffs and clock
        with pytest.raises(AppQueryError, match="HISTORY_CUTOFF_INVALID"):
            pinned.resolve()

        # Naive cutoff or publication_cutoff > knowledge_cutoff
        with pytest.raises(AppQueryError, match="HISTORY_CUTOFF_INVALID"):
            pinned.resolve(
                knowledge_cutoff=datetime(2026, 1, 10, 12, 0),
                publication_cutoff=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
            )
        with pytest.raises(AppQueryError, match="HISTORY_CUTOFF_INVALID"):
            pinned.resolve(
                knowledge_cutoff=datetime(2026, 1, 5, 12, 0, tzinfo=UTC),
                publication_cutoff=datetime(2026, 1, 6, 12, 0, tzinfo=UTC),
            )

        # as_of=None -> uses publication_cutoff clock
        res_none = pinned.resolve(
            knowledge_cutoff=datetime(2026, 1, 6, 12, 0, tzinfo=UTC),
            publication_cutoff=datetime(2026, 1, 5, 12, 0, tzinfo=UTC),
        )
        assert res_none.evidence["as_of"] == "2026-01-05"

        # as_of earlier date than cutoff_clock -> QueryClock.post_close(as_of)
        res_earlier = pinned.resolve(
            as_of=date(2026, 1, 5),
            knowledge_cutoff=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
            publication_cutoff=datetime(2026, 1, 9, 12, 0, tzinfo=UTC),
        )
        assert res_earlier.evidence["query_clock"] == {
            "as_of_date": "2026-01-05",
            "phase": "POST_CLOSE",
        }

        # Naive datetime as_of in resolve_published_stock -> HISTORY_CUTOFF_INVALID
        with pytest.raises(AppQueryError, match="HISTORY_CUTOFF_INVALID"):
            query.resolve_published_stock(
                as_of=datetime(2026, 1, 5, 12, 0),
                knowledge_cutoff=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
                publication_cutoff=datetime(2026, 1, 9, 12, 0, tzinfo=UTC),
            )

        # Aware datetime as_of -> min(as_of_clock, cutoff_clock)
        pub_res = query.resolve_published_stock(
            as_of=datetime(2026, 1, 5, 12, 0, tzinfo=UTC),
            knowledge_cutoff=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
            publication_cutoff=datetime(2026, 1, 9, 12, 0, tzinfo=UTC),
        )
        assert pub_res.frame.height == 2
        assert pub_res.evidence["rule_version"] == "published-stock-universe-lake-v2"

    def test_resolve_at_clock_registry_restriction_empty_and_projection_errors(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="hu_reg")
        seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 10))
        seed_instruments(fx.reference_store, [1, 2])
        write_equity_bars(
            fx.writer,
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "trade_date": [date(2026, 1, 5), date(2026, 1, 5)],
                    "close": [10.0, 20.0],
                }
            ),
        )
        query = HistoricalUniverseQuery(fx.lake_market)
        clock = QueryClock.post_close(date(2026, 1, 5))

        # Restrict to subset -> succeeds
        restricted = query.resolve_at_clock(
            clock=clock,
            registry_member_ids=(1,),
        )
        assert restricted.frame["instrument_id"].to_list() == [1]

        # Missing registry member -> AppQueryError
        with pytest.raises(
            AppQueryError, match="does not cover the observed registry members"
        ):
            query.resolve_at_clock(clock=clock, registry_member_ids=(1, 999))

        # Empty published stock scope -> HISTORY_SCOPE_EMPTY
        fx_empty = build_lake_fixture(tmp_path, name="hu_empty")
        seed_weekday_calendar(
            fx_empty.reference_store, date(2026, 1, 1), date(2026, 1, 10)
        )
        with pytest.raises(AppQueryError, match="HISTORY_SCOPE_EMPTY"):
            HistoricalUniverseQuery(fx_empty.lake_market).resolve_published_stock(
                as_of=date(2026, 1, 5),
                clock=clock,
            )

        # Lake projection raises ValueError -> wrapped into AppQueryError in both paths
        def _boom(**_kwargs: object) -> pl.DataFrame:
            raise ValueError("corrupted lake partition")

        monkeypatch.setattr(hu_mod, "project_historical_universe_from_lake", _boom)
        with pytest.raises(AppQueryError, match="corrupted lake partition"):
            query.resolve_at_clock(clock=clock)
        with pytest.raises(AppQueryError, match="corrupted lake partition"):
            query.resolve_published_stock(as_of=date(2026, 1, 5), clock=clock)

    def test_empty_published_history_schema(self) -> None:
        frame = empty_published_history(
            ("instrument_id", "list_date", "investable", "extra_field")
        )

        assert frame.is_empty()
        assert frame.schema == {
            "instrument_id": pl.Int64,
            "list_date": pl.Date,
            "investable": pl.Boolean,
            "extra_field": pl.String,
        }
