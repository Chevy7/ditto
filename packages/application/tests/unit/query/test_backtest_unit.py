"""Tests for BacktestQueryFacade — 回测查询编排 facade 统一入口."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.queries.backtest import BacktestQueryFacade, RunSummary
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.models import StrategyRunRecord


def _make_run_record(
    run_id: str = "run-001",
    strategy_id: str = "strat-001",
    status: str = "completed",
) -> StrategyRunRecord:
    """构造测试用 StrategyRunRecord."""
    return StrategyRunRecord(
        run_id=run_id,
        strategy_id=strategy_id,
        status=status,
    )


def _make_run_summary(
    run_id: str = "run-001",
    strategy_id: str = "strat-001",
    status: str = "completed",
) -> RunSummary:
    """构造测试用 RunSummary."""
    return RunSummary(
        run_id=run_id,
        strategy_id=strategy_id,
        status=status,
        report_state="missing" if status == "completed" else None,
        report_availability="missing_nav_series" if status == "completed" else None,
        missing_artifacts=(
            ("backtest_report.json", "nav.parquet") if status == "completed" else ()
        ),
    )


def _make_artifact_record(
    run_id: str = "run-001",
    file_path: str = "/data/artifacts/run-001",
    artifact_type: ArtifactKind = ArtifactKind.BACKTEST_REPORT,
) -> StrategyArtifactRecord:
    """构造测试用 StrategyArtifactRecord."""
    return StrategyArtifactRecord(
        artifact_id=f"art-{run_id}",
        strategy_id="strat-001",
        run_id=run_id,
        artifact_type=artifact_type,
        file_path=file_path,
    )


def _sample_report_json() -> dict[str, object]:
    """构造样例回测报告 JSON 内容."""
    return {
        "run_id": "run-001",
        "period": {"start": "2024-01-01", "end": "2024-03-31"},
        "initial_cash": 1_000_000.0,
        "final_nav": 1_050_000.0,
        "aggregated_trade_stats": {
            "total_trades": 42,
            "win_rate": 0.6,
        },
        "alpha_stats": {
            "sharpe": 1.8,
            "max_drawdown": -0.05,
        },
    }


def _make_facade(
    *,
    run_model: MagicMock | None = None,
    trade_facade: MagicMock | None = None,
    audit_service: MagicMock | None = None,
    artifact_service: MagicMock | None = None,
    artifact_reader: MagicMock | None = None,
) -> BacktestQueryFacade:
    """构造 BacktestQueryFacade 实例，注入 mock 依赖."""
    return BacktestQueryFacade(
        trade_facade=trade_facade
        or MagicMock(
            spec=["query_trades"],
        ),
        run_model=run_model or MagicMock(spec=["list_runs", "get_run"]),
        audit_service=audit_service or MagicMock(spec=["query"]),
        artifact_service=artifact_service or MagicMock(spec=["list_for_runs"]),
        artifact_reader=artifact_reader
        or MagicMock(spec=["read_json", "read_parquet", "exists"]),
    )


# =====================================================================
# list_runs — 委托给 RunReadModel
# =====================================================================


class TestBacktestQueryFacadeListRuns:
    """BacktestQueryFacade.list_runs — 委托给 RunReadModel."""

    def test_list_runs_no_filter(self) -> None:
        """无过滤条件时直接委托，返回 RunSummary 列表."""
        records = [_make_run_record("run-001"), _make_run_record("run-002")]
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.list_runs.return_value = records

        facade = _make_facade(run_model=run_model)
        result = facade.list_runs()

        expected = [_make_run_summary("run-001"), _make_run_summary("run-002")]
        assert result == expected
        run_model.list_runs.assert_called_once_with(
            strategy_id=None,
            status=None,
            start_date=None,
            end_date=None,
            limit=None,
            offset=None,
        )

    def test_list_runs_with_filters(self) -> None:
        """传递过滤条件，返回 RunSummary 列表."""
        records = [_make_run_record("run-001")]
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.list_runs.return_value = records

        facade = _make_facade(run_model=run_model)
        result = facade.list_runs(
            strategy_id="strat-001",
            status="completed",
            start_date="2024-01-01",
            end_date="2024-03-31",
        )

        assert result == [_make_run_summary("run-001")]
        run_model.list_runs.assert_called_once_with(
            strategy_id="strat-001",
            status="completed",
            start_date="2024-01-01",
            end_date="2024-03-31",
            limit=None,
            offset=None,
        )


# =====================================================================
# get_run — 委托给 RunReadModel
# =====================================================================


class TestBacktestQueryFacadeGetRun:
    """BacktestQueryFacade.get_run — 委托给 RunReadModel."""

    def test_get_run_found(self) -> None:
        """找到运行记录时返回 RunSummary."""
        run = _make_run_record("run-001")
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run

        facade = _make_facade(run_model=run_model)
        result = facade.get_run("run-001")

        assert result == _make_run_summary("run-001")
        run_model.get_run.assert_called_once_with("run-001")

    def test_get_run_not_found(self) -> None:
        """未找到运行记录时返回 None."""
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = None

        facade = _make_facade(run_model=run_model)
        result = facade.get_run("nonexistent")

        assert result is None
        run_model.get_run.assert_called_once_with("nonexistent")


# =====================================================================
# get_trades — 委托给 BacktestTradeQueryFacade
# =====================================================================


class TestBacktestQueryFacadeGetTrades:
    """BacktestQueryFacade.get_trades — 委托给 BacktestTradeQueryFacade."""

    def test_get_trades(self) -> None:
        """基础成交查询."""
        trade_df = pl.DataFrame({"trade_id": ["T001", "T002"]})
        trade_facade = MagicMock(spec=["query_trades"])
        trade_facade.query_trades.return_value = trade_df

        facade = _make_facade(trade_facade=trade_facade)
        result = facade.get_trades(run_id="run-001")

        # mock 原样转发，恒等断言强于值相等
        assert result is trade_df
        trade_facade.query_trades.assert_called_once_with(
            run_id="run-001",
            start_date=None,
            end_date=None,
            trade_date=None,
            limit=None,
            offset=0,
        )

    def test_get_trades_with_pagination(self) -> None:
        """带分页参数的成交查询."""
        trade_df = pl.DataFrame({"trade_id": ["T002"]})
        trade_facade = MagicMock(spec=["query_trades"])
        trade_facade.query_trades.return_value = trade_df

        facade = _make_facade(trade_facade=trade_facade)
        result = facade.get_trades(
            run_id="run-001",
            start_date="2024-01-10",
            end_date="2024-03-31",
            limit=10,
            offset=5,
        )

        # mock 原样转发，恒等断言强于值相等
        assert result is trade_df
        trade_facade.query_trades.assert_called_once_with(
            run_id="run-001",
            start_date="2024-01-10",
            end_date="2024-03-31",
            trade_date=None,
            limit=10,
            offset=5,
        )

    def test_get_trades_with_trade_date(self) -> None:
        """按固定交易日精确过滤逐笔成交."""
        trade_df = pl.DataFrame({"trade_id": ["T003"]})
        trade_facade = MagicMock(spec=["query_trades"])
        trade_facade.query_trades.return_value = trade_df

        facade = _make_facade(trade_facade=trade_facade)
        result = facade.get_trades(
            run_id="run-001",
            trade_date="2024-02-19",
        )

        assert result is trade_df
        trade_facade.query_trades.assert_called_once_with(
            run_id="run-001",
            start_date=None,
            end_date=None,
            trade_date="2024-02-19",
            limit=None,
            offset=0,
        )


# =====================================================================
# get_audit — 委托给 ExecutionAuditService
# =====================================================================


class TestBacktestQueryFacadeGetAudit:
    """BacktestQueryFacade.get_audit — 委托给 ExecutionAuditService."""

    def test_get_audit_all(self) -> None:
        """查询全部审计记录."""
        audit_records = [
            {"id": 1, "run_id": "run-001", "record_type": "risk_scan"},
            {"id": 2, "run_id": "run-001", "record_type": "pre_trade_decision"},
        ]
        audit_service = MagicMock(spec=["query"])
        audit_service.query.return_value = audit_records

        facade = _make_facade(audit_service=audit_service)
        result = facade.get_audit("run-001")

        assert result == audit_records
        audit_service.query.assert_called_once_with(
            "run-001",
            record_type=None,
            start_date=None,
            end_date=None,
        )

    def test_get_audit_by_type(self) -> None:
        """按记录类型过滤."""
        audit_records = [
            {"id": 1, "run_id": "run-001", "record_type": "risk_scan"},
        ]
        audit_service = MagicMock(spec=["query"])
        audit_service.query.return_value = audit_records

        facade = _make_facade(audit_service=audit_service)
        result = facade.get_audit("run-001", record_type="risk_scan")

        assert result == audit_records
        audit_service.query.assert_called_once_with(
            "run-001",
            record_type="risk_scan",
            start_date=None,
            end_date=None,
        )

    def test_get_audit_with_dates(self) -> None:
        """按日期范围过滤."""
        audit_service = MagicMock(spec=["query"])
        audit_service.query.return_value = []

        facade = _make_facade(audit_service=audit_service)
        result = facade.get_audit(
            "run-001",
            start_date="2024-01-01",
            end_date="2024-03-31",
        )

        assert result == []
        audit_service.query.assert_called_once_with(
            "run-001",
            record_type=None,
            start_date="2024-01-01",
            end_date="2024-03-31",
        )


# =====================================================================
# get_report — 通过 BacktestArtifactReader 读取 backtest_report.json
# =====================================================================


class TestBacktestQueryFacadeGetReport:
    """BacktestQueryFacade.get_report -- 通过 ArtifactReader 读取 report JSON."""

    def test_get_report_found(self) -> None:
        """运行记录存在且 report JSON 存在时返回内容."""
        report_data = _sample_report_json()

        run = _make_run_record("run-001")
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run

        artifact_record = _make_artifact_record(
            run_id="run-001",
            file_path="/data/artifacts/run-001",
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [artifact_record]

        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.read_json.return_value = report_data

        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )
        result = facade.get_report("run-001")

        assert result is not None
        assert result["run_id"] == "run-001"
        assert result["initial_cash"] == 1_000_000.0
        assert result["final_nav"] == 1_050_000.0
        artifact_reader.read_json.assert_called_once_with(
            "/data/artifacts/run-001/backtest_report.json",
        )

    def test_get_report_not_found(self) -> None:
        """run_id 不存在时返回 None."""
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = None

        facade = _make_facade(run_model=run_model)
        result = facade.get_report("nonexistent")

        assert result is None

    def test_get_report_missing_json_returns_none(self) -> None:
        """运行记录存在但 backtest_report.json 不存在时返回 None."""
        run = _make_run_record("run-001")
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run

        artifact_record = _make_artifact_record(
            run_id="run-001",
            file_path="/data/artifacts/run-001",
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [artifact_record]

        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.read_json.return_value = None

        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )
        result = facade.get_report("run-001")

        assert result is None

    def test_get_report_no_artifact_returns_none(self) -> None:
        """运行记录存在但没有对应产物记录时返回 None."""
        run = _make_run_record("run-001")
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run

        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = []

        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
        )
        result = facade.get_report("run-001")

        assert result is None

    def test_get_report_prefers_backtest_report_artifact_type(self) -> None:
        """同一 run 有 replay proof 时仍读取 backtest_report 产物目录."""
        report_data = _sample_report_json()
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = _make_run_record("run-001")

        proof_record = _make_artifact_record(
            run_id="run-001",
            file_path="/data/artifacts/run-001-proof",
            artifact_type=ArtifactKind.REPLAY_PROOF,
        )
        report_record = _make_artifact_record(
            run_id="run-001",
            file_path="/data/artifacts/run-001-report",
            artifact_type=ArtifactKind.BACKTEST_REPORT,
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [proof_record, report_record]

        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.read_json.return_value = report_data

        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )

        result = facade.get_report("run-001")

        assert result == report_data
        artifact_reader.read_json.assert_called_once_with(
            "/data/artifacts/run-001-report/backtest_report.json",
        )


# =====================================================================
# get_replay_proof — 通过 BacktestArtifactReader 读取 replay_proof.json
# =====================================================================


class TestBacktestQueryFacadeGetReplayProof:
    """BacktestQueryFacade.get_replay_proof -- 读取 replay proof JSON."""

    def test_get_replay_proof_found(self) -> None:
        """运行和 replay proof artifact 存在时返回 proof 内容."""
        proof_data: dict[str, object] = {
            "proof_version": 1,
            "original_run_id": "run-original",
            "replay_run_id": "run-replay",
            "is_reproducible": True,
            "nav_correlation": 1.0,
            "max_nav_diff_bps": 0.0,
            "input_data_match": True,
            "manifest_diff": {"has_diff": False},
            "fill_match": None,
            "account_state_match": None,
        }
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = _make_run_record("run-replay")
        proof_record = _make_artifact_record(
            run_id="run-replay",
            file_path="/data/artifacts/run-replay",
            artifact_type=ArtifactKind.REPLAY_PROOF,
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [proof_record]
        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.read_json.return_value = proof_data

        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )

        result = facade.get_replay_proof("run-replay")

        assert result == proof_data
        artifact_reader.read_json.assert_called_once_with(
            "/data/artifacts/run-replay/replay_proof.json",
        )

    def test_get_replay_proof_missing_run_returns_none(self) -> None:
        """run_id 不存在时返回 None."""
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = None
        facade = _make_facade(run_model=run_model)

        result = facade.get_replay_proof("missing")

        assert result is None

    def test_get_replay_proof_missing_artifact_returns_none(self) -> None:
        """运行存在但无 replay proof artifact 时返回 None."""
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = _make_run_record("run-replay")
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [
            _make_artifact_record(
                run_id="run-replay",
                artifact_type=ArtifactKind.BACKTEST_REPORT,
            ),
        ]
        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
        )

        result = facade.get_replay_proof("run-replay")

        assert result is None


# =====================================================================
# get_replay_evidence_summary — 组合 restored report + replay proof
# =====================================================================


class TestBacktestQueryFacadeGetReplayEvidenceSummary:
    """BacktestQueryFacade.get_replay_evidence_summary -- 恢复/重放证据摘要."""

    def test_composes_restored_report_and_replay_proof(self) -> None:
        """summary 应组合原始 restored-run report 与 replay proof 证据."""
        resume_provenance = {
            "from_run_id": "run-root",
            "checkpoint_trade_date": "2026-01-31",
            "checkpoint_completed_days": 21,
            "checkpoint_total_days": 60,
            "checkpoint_nav": 1_020_000.0,
            "account_state_hash": "sha256:account",
            "runtime_state_hash": "sha256:runtime",
        }
        report_data = {
            **_sample_report_json(),
            "run_id": "run-restored",
            "resume_provenance": resume_provenance,
        }
        proof_data: dict[str, object] = {
            "proof_version": 1,
            "original_run_id": "run-restored",
            "replay_run_id": "run-replay",
            "is_reproducible": True,
            "nav_correlation": 1.0,
            "max_nav_diff_bps": 0.0,
            "input_data_match": True,
            "manifest_diff": {"has_diff": False},
            "fill_match": True,
            "account_state_match": True,
            "original_resume_provenance": resume_provenance,
        }
        run_model = MagicMock(spec=["list_runs", "get_run"])

        def _get_run(run_id: str) -> StrategyRunRecord:
            return _make_run_record(run_id)

        run_model.get_run.side_effect = _get_run

        report_record = _make_artifact_record(
            run_id="run-restored",
            file_path="/data/artifacts/run-restored",
            artifact_type=ArtifactKind.BACKTEST_REPORT,
        )
        proof_record = _make_artifact_record(
            run_id="run-replay",
            file_path="/data/artifacts/run-replay",
            artifact_type=ArtifactKind.REPLAY_PROOF,
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [proof_record, report_record]

        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])

        def _read_json(path: str) -> dict[str, object] | None:
            if path.endswith("/run-restored/backtest_report.json"):
                return report_data
            if path.endswith("/run-replay/replay_proof.json"):
                return proof_data
            return None

        artifact_reader.read_json.side_effect = _read_json
        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )

        summary = facade.get_replay_evidence_summary("run-replay")

        assert summary is not None
        assert summary.run_id == "run-replay"
        assert summary.original_run_id == "run-restored"
        assert summary.replay_run_id == "run-replay"
        assert summary.is_reproducible is True
        assert summary.fill_match is True
        assert summary.account_state_match is True
        assert summary.report_resume_provenance == resume_provenance
        assert summary.proof_resume_provenance == resume_provenance
        assert summary.resume_provenance_match is True
        assert summary.missing_sections == ()

    def test_missing_replay_proof_returns_none(self) -> None:
        """没有 replay proof artifact 时 summary 返回 None."""
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = _make_run_record("run-replay")
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = []
        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
        )

        assert facade.get_replay_evidence_summary("run-replay") is None


# =====================================================================
# get_nav_series — 通过 BacktestArtifactReader 读取 nav.parquet
# =====================================================================


class TestBacktestQueryFacadeGetNavSeries:
    """BacktestQueryFacade.get_nav_series — 通过 ArtifactReader 读取 nav.parquet."""

    def test_get_nav_series_found(self) -> None:
        """产物存在且 nav.parquet 可读取时返回字典列表."""
        nav_df = pl.DataFrame(
            {
                "date": ["2024-01-01", "2024-01-02"],
                "nav": [1_000_000.0, 1_010_000.0],
            }
        )

        artifact_record = _make_artifact_record(
            run_id="run-001",
            file_path="/data/artifacts/run-001",
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [artifact_record]

        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.read_parquet.return_value = nav_df

        facade = _make_facade(
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )
        result = facade.get_nav_series("run-001")

        assert len(result) == 2
        assert result[0]["date"] == "2024-01-01"
        assert result[0]["nav"] == 1_000_000.0
        assert result[1]["date"] == "2024-01-02"
        assert result[1]["nav"] == 1_010_000.0
        artifact_reader.read_parquet.assert_called_once_with(
            "/data/artifacts/run-001/nav.parquet",
        )

    def test_get_nav_series_no_artifact(self) -> None:
        """产物记录不存在时返回空列表."""
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = []

        facade = _make_facade(artifact_service=artifact_service)
        result = facade.get_nav_series("run-001")

        assert result == []

    def test_get_nav_series_missing_parquet(self) -> None:
        """nav.parquet 不存在时返回空列表."""
        artifact_record = _make_artifact_record(
            run_id="run-001",
            file_path="/data/artifacts/run-001",
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [artifact_record]

        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.read_parquet.return_value = None

        facade = _make_facade(
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )
        result = facade.get_nav_series("run-001")

        assert result == []


# =====================================================================
# get_yearly_performance — 读取时从 nav.parquet + 报告账单派生年度行
# =====================================================================


class TestBacktestQueryFacadeGetYearlyPerformance:
    """BacktestQueryFacade.get_yearly_performance — 年度派生汇总读取."""

    def test_derives_rows_from_saved_artifacts(self) -> None:
        """nav.parquet 与报告费用账单同源输入 → 按年汇总行."""
        nav_df = pl.DataFrame(
            {
                "trade_date": ["2014-01-02", "2014-12-31", "2015-12-31"],
                "nav": [1_000_000.0, 1_100_000.0, 1_155_000.0],
            }
        )
        report = {
            "run_id": "run-001",
            "initial_cash": 1_000_000,
            "fee_statement": {
                "fills": [{"trade_date": "2014-06-30", "total_fee": 5.0}],
            },
        }
        run = _make_run_record("run-001")
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run
        artifact_record = _make_artifact_record(
            run_id="run-001",
            file_path="/data/artifacts/run-001",
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [artifact_record]
        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.read_parquet.return_value = nav_df
        artifact_reader.read_json.return_value = report

        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )
        result = facade.get_report("run-001", include_yearly=True)
        assert result is not None
        artifact_reader.read_json.assert_called_once()
        # 首年锚定报告 initial_cash，次年锚定上年收盘。
        assert result["yearly_performance"] == [
            {
                "year": 2014,
                "start_nav": 1_000_000.0,
                "end_nav": 1_100_000.0,
                "period_return_rate": 0.1,
                "max_drawdown_rate": 0.0,
                "trade_count": 1,
                "total_fees": 5.0,
            },
            {
                "year": 2015,
                "start_nav": 1_100_000.0,
                "end_nav": 1_155_000.0,
                "period_return_rate": 0.05,
                "max_drawdown_rate": 0.0,
                "trade_count": 0,
                "total_fees": 0.0,
            },
        ]
        artifact_reader.read_parquet.assert_called_once_with(
            "/data/artifacts/run-001/nav.parquet",
        )

    def test_no_nav_rows_returns_empty(self) -> None:
        """nav.parquet 缺失或为空时不造行."""
        run = _make_run_record("run-001")
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run
        artifact_record = _make_artifact_record(
            run_id="run-001",
            file_path="/data/artifacts/run-001",
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [artifact_record]
        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.read_parquet.return_value = None

        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )
        assert facade.get_yearly_performance("run-001") == []

    def test_missing_fee_statement_still_counts_years(self) -> None:
        """旧报告无费用账单时年度行仍产出，笔数与费用为零."""
        nav_df = pl.DataFrame(
            {"trade_date": ["2014-01-02"], "nav": [1.0]},
        )
        run = _make_run_record("run-001")
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run
        artifact_record = _make_artifact_record(
            run_id="run-001",
            file_path="/data/artifacts/run-001",
        )
        artifact_service = MagicMock(spec=["list_for_runs"])
        artifact_service.list_for_runs.return_value = [artifact_record]
        artifact_reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        artifact_reader.read_parquet.return_value = nav_df
        artifact_reader.read_json.return_value = {"run_id": "run-001"}

        facade = _make_facade(
            run_model=run_model,
            artifact_service=artifact_service,
            artifact_reader=artifact_reader,
        )
        result = facade.get_yearly_performance("run-001")
        assert result == [
            {
                "year": 2014,
                "start_nav": 1.0,
                "end_nav": 1.0,
                "period_return_rate": 0.0,
                "max_drawdown_rate": 0.0,
                "trade_count": 0,
                "total_fees": 0.0,
            }
        ]


# =====================================================================
# get_benchmark_return — 仅用冻结基准序列计算区间收益率
# =====================================================================


class TestBacktestQueryFacadeGetBenchmarkReturn:
    """BacktestQueryFacade.get_benchmark_return — 区间收益不可用年化指标替代."""

    def test_annualized_regression_is_not_a_benchmark_period_return(self) -> None:
        """Even a finite implied annualized return is not a saved period return."""
        report = {
            "alpha_stats": {
                "annualized_return": 15.0,
                "alpha_annualized": 5.0,
                "beta": 0.8,
                "tracking_error": 3.0,
                "information_ratio": 1.2,
            },
        }
        facade = _make_facade()
        facade.get_report = MagicMock(return_value=report)  # type: ignore[method-assign]

        result = facade.get_benchmark_return("run-001")

        assert result is None
        assert facade.get_benchmark("run-001")[1] is None

    def test_get_benchmark_return_returns_none_when_no_benchmark(self) -> None:
        """report 无基准数据（beta=None）时返回 None."""
        report = {
            "alpha_stats": {
                "annualized_return": 15.0,
                "alpha_annualized": None,
                "beta": None,
                "tracking_error": None,
                "information_ratio": None,
            },
        }
        facade = _make_facade()
        facade.get_report = MagicMock(return_value=report)  # type: ignore[method-assign]

        result = facade.get_benchmark_return("run-001")

        assert result is None

    def test_get_benchmark_return_returns_none_when_no_report(self) -> None:
        """report 不存在时返回 None."""
        facade = _make_facade()
        facade.get_report = MagicMock(return_value=None)  # type: ignore[method-assign]

        result = facade.get_benchmark_return("run-001")

        assert result is None

    def test_get_benchmark_return_returns_none_when_no_alpha_stats(self) -> None:
        """report 中没有 alpha_stats 时返回 None."""
        facade = _make_facade()
        facade.get_report = MagicMock(return_value={"run_id": "run-001"})  # type: ignore[method-assign]

        result = facade.get_benchmark_return("run-001")

        assert result is None


# =====================================================================
# get_benchmark_nav_series — 基准 NAV 序列（config_json → bars 归一自算）
# =====================================================================


def _benchmark_bars_frame() -> pl.DataFrame:
    """基准标的运行期间收盘价（首日 4.0 → 归一基点）."""
    return pl.DataFrame(
        {
            "trade_date": ["2026-01-05", "2026-01-06", "2026-01-07"],
            "close": [4.0, 4.4, 4.2],
        }
    )


class TestBacktestQueryFacadeGetBenchmarkNavSeries:
    """BacktestQueryFacade.get_benchmark_nav_series — 基准 NAV 序列."""

    def test_one_captured_level_has_no_return_window(self) -> None:
        service = MagicMock(spec=["list_for_runs"])
        service.list_for_runs.return_value = [_make_artifact_record()]
        reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        reader.read_json.return_value = {
            "run_id": "run-001",
            "strategy_promotion": {"benchmark": 2000001},
        }
        model = MagicMock(spec=["get_run", "list_runs"])
        model.get_run.return_value = _make_run_record()
        reader.read_parquet.return_value = pl.DataFrame(
            {"trade_date": ["2026-10-08"], "nav": [100.0], "benchmark_nav": [4000.0]}
        )
        facade = _make_facade(
            run_model=model, artifact_service=service, artifact_reader=reader
        )
        assert facade.get_benchmark("run-001") == ([("2026-10-08", 1.0)], None)

    def test_captured_benchmark_survives_changed_market_data(self) -> None:
        artifact = _make_artifact_record()
        service = MagicMock(spec=["list_for_runs"])
        service.list_for_runs.return_value = [artifact]
        reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        reader.read_json.return_value = {
            "run_id": "run-001",
            "strategy_promotion": {"benchmark": 2000001},
        }
        model = MagicMock(spec=["get_run", "list_runs"])
        model.get_run.return_value = _make_run_record()
        reader.read_parquet.return_value = pl.DataFrame(
            {
                "trade_date": ["2026-10-08", "2026-10-09"],
                "nav": [99995.0, 100995.0],
                "benchmark_nav": [4000.0, 4040.0],
            }
        )
        market = MagicMock(spec=["find_bars"])
        market.find_bars.return_value = pl.DataFrame(
            {"trade_date": ["2026-10-08", "2026-10-09"], "close": [1.0, 999999.0]}
        )
        facade = _inject_market(
            _make_facade(
                run_model=model, artifact_service=service, artifact_reader=reader
            ),
            market,
        )
        assert facade.get_benchmark_return("run-001") == pytest.approx(0.01)
        assert facade.get_benchmark_nav_series("run-001") == [
            ("2026-10-08", 1.0),
            ("2026-10-09", 1.01),
        ]
        market.find_bars.assert_not_called()

    @pytest.mark.parametrize(
        ("dates", "levels"),
        [
            (["2026-10-08", "2026-10-08"], [9.0, 8.0]),
            (["2026-10-09", "2026-10-08"], [9.0, 8.0]),
            (["2026-10-07", "2026-10-08"], [0.0, 8.0]),
            (["2026-10-07", "2026-10-08"], [9.0, None]),
        ],
    )
    def test_corrupt_benchmark_is_not_a_return(
        self, dates: list[str], levels: list[float | None]
    ) -> None:
        from ditto_application.exceptions import AppQueryError

        service = MagicMock(spec=["list_for_runs"])
        service.list_for_runs.return_value = [_make_artifact_record()]
        reader = MagicMock(spec=["read_json", "read_parquet", "exists"])
        reader.read_parquet.return_value = pl.DataFrame(
            {"trade_date": dates, "nav": [100.0, 101.0], "benchmark_nav": levels}
        )
        facade = _make_facade(artifact_service=service, artifact_reader=reader)
        with pytest.raises(AppQueryError):
            facade.get_benchmark("run-001")

    def test_unfrozen_market_cannot_supply_historical_performance(self) -> None:
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = _run_with_config(benchmark_id=2_000_001)
        market = MagicMock(spec=["find_bars"])
        market.find_bars.return_value = _benchmark_bars_frame()
        facade = _inject_market(_make_facade(run_model=run_model), market)
        assert facade.get_benchmark("run-001") == (None, None)
        market.find_bars.assert_not_called()

    def test_normalizes_configured_benchmark_close_to_unit_base(self) -> None:
        """配置 benchmark_id 时按运行期间收盘价归一到 1.0 起步."""

        run_record = _run_with_config(
            benchmark_id=2_000_001,
            start_date="2026-01-05",
            end_date="2026-01-07",
        )
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run_record
        market = MagicMock(spec=["find_bars"])
        market.find_bars.return_value = _benchmark_bars_frame()

        facade = _make_facade(run_model=run_model)
        facade_with_market = _inject_market(facade, market)

        result = facade_with_market.get_benchmark_nav_series("run-001")

        assert result == [
            ("2026-01-05", 1.0),
            ("2026-01-06", pytest.approx(1.1)),
            ("2026-01-07", pytest.approx(1.05)),
        ]
        market.find_bars.assert_called_once_with(
            instrument_ids=[2_000_001],
            start="2026-01-05",
            end="2026-01-07",
        )

    def test_returns_none_when_benchmark_not_configured(self) -> None:
        """config_json 未携带整型 benchmark_id 时返回 None（未配置基准）."""
        run_record = _run_with_config(benchmark_id=None)
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run_record
        market = MagicMock(spec=["find_bars"])

        facade = _inject_market(_make_facade(run_model=run_model), market)

        assert facade.get_benchmark_nav_series("run-001") is None
        market.find_bars.assert_not_called()

    def test_returns_empty_list_when_benchmark_bars_missing(self) -> None:
        """配置了基准但行情缺失时返回空列表（数据不可得 ≠ 未配置）."""
        run_record = _run_with_config(
            benchmark_id=2_000_001,
            start_date="2026-01-05",
            end_date="2026-01-07",
        )
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run_record
        market = MagicMock(spec=["find_bars"])
        market.find_bars.return_value = pl.DataFrame(
            schema={"trade_date": pl.String, "close": pl.Float64}
        )

        facade = _inject_market(_make_facade(run_model=run_model), market)

        assert facade.get_benchmark_nav_series("run-001") == []

    def test_returns_none_without_market_dependency(self) -> None:
        """未注入 market 查询时保持旧的 fail-closed 语义（None）."""
        facade = _make_facade()

        assert facade.get_benchmark_nav_series("run-001") is None

    def test_propagates_maturity_gate_error(self) -> None:
        """基准行情处于 experimental 成熟度门控时向上传播，不静默降级."""
        from ditto_application.exceptions import AppQueryError

        run_record = _run_with_config(benchmark_id=1_000_001)
        run_model = MagicMock(spec=["list_runs", "get_run"])
        run_model.get_run.return_value = run_record
        market = MagicMock(spec=["find_bars"])
        market.find_bars.side_effect = AppQueryError("gated")

        facade = _inject_market(_make_facade(run_model=run_model), market)

        with pytest.raises(AppQueryError):
            facade.get_benchmark_nav_series("run-001")


def _run_with_config(
    *,
    benchmark_id: int | None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> StrategyRunRecord:
    """构造携带 benchmark 配置 config_json 的运行记录."""
    import json

    return replace(
        _make_run_record(),
        config_json=json.dumps(
            {
                "benchmark_id": benchmark_id,
                "start_date": start_date,
                "end_date": end_date,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    )


def _inject_market(
    facade: BacktestQueryFacade, market: MagicMock
) -> BacktestQueryFacade:
    """把 mock market facade 注入已构造的 BacktestQueryFacade."""
    facade.__dict__["_market"] = market
    return facade


def test_legacy_frequency_issue_is_independent_of_report_availability() -> None:
    old = replace(
        _make_run_record("77ce20b4", "seed_stock_selection_rotation"),
        strategy_version="1",
        config_json='{"start_date":"2014-01-02","end_date":"2026-10-16","rebalance_freq":"daily"}',
    )
    current = _make_run_record("current")
    run_model = MagicMock()
    run_model.list_runs.return_value = [old, current]
    run_model.get_run.return_value = old
    artifacts = MagicMock()
    artifacts.list_for_runs.return_value = [
        _make_artifact_record(old.run_id, "/legacy"),
        replace(
            _make_artifact_record(current.run_id, "/current"),
            metadata={"total_trades": 0, "fill_count": 0},
        ),
    ]
    reader = MagicMock()
    reader.exists.side_effect = lambda path: path == "/current/backtest_report.json"
    reader.read_json.return_value = {"run_id": "current"}
    facade = _make_facade(
        run_model=run_model, artifact_service=artifacts, artifact_reader=reader
    )

    legacy, no_trades = facade.list_runs()
    artifacts.list_for_runs.assert_called_once_with(
        (old.run_id, current.run_id), ArtifactKind.BACKTEST_REPORT
    )
    assert legacy.report_state == "missing"
    assert legacy.frequency_issue == "monthly"
    assert facade.get_run(old.run_id) == legacy
    assert no_trades.report_state == "no_trades"
    assert no_trades.frequency_issue is None


def test_list_runs_converts_alpha_stats_percentage_points_to_rates() -> None:
    """AlphaStatistics 百分数点字段折算为 AIP-140 0..1 比率."""
    run = _make_run_record("run-pct-points", "seed_momentum")
    run_model = MagicMock()
    run_model.list_runs.return_value = [run]
    artifacts = MagicMock()
    artifacts.list_for_runs.return_value = [_make_artifact_record(run.run_id, "/run")]
    reader = MagicMock()
    reader.exists.return_value = True
    reader.read_json.return_value = {
        "run_id": run.run_id,
        "alpha_stats": {
            "annualized_return": 22.4,
            "sharpe_ratio": 1.98,
            "max_drawdown": -4.9,
            "total_turnover": 2.1,
            "total_fees": 120.5,
            "total_slippage": 45.25,
        },
        "period": {"start": "2025-01-02", "end": "2026-06-05"},
    }
    facade = _make_facade(
        run_model=run_model, artifact_service=artifacts, artifact_reader=reader
    )

    [summary] = facade.list_runs()

    assert summary.annualized_return == pytest.approx(0.224)
    assert summary.max_drawdown == pytest.approx(-0.049)
    assert summary.sharpe_ratio == pytest.approx(1.98)
    assert summary.turnover == pytest.approx(2.1)
    assert summary.total_cost == pytest.approx(165.75)
    assert summary.start_date == "2025-01-02"
    assert summary.end_date == "2026-06-05"


def test_list_runs_reads_report_when_metadata_only_has_partial_metrics() -> None:
    """真实 persist_artifact 仅写 sharpe/max_drawdown 时仍回读 report 补齐其余指标."""
    run = _make_run_record("run-partial-meta", "seed_momentum")
    run_model = MagicMock()
    run_model.list_runs.return_value = [run]
    artifacts = MagicMock()
    artifacts.list_for_runs.return_value = [
        replace(
            _make_artifact_record(run.run_id, "/run"),
            metadata={
                "sharpe_ratio": 1.98,
                "max_drawdown": -4.9,
                "period_start": "2025-01-02",
                "period_end": "2026-06-05",
            },
        )
    ]
    reader = MagicMock()
    reader.exists.return_value = True
    reader.read_json.return_value = {
        "run_id": run.run_id,
        "alpha_stats": {
            "annualized_return": 22.4,
            "sharpe_ratio": 1.98,
            "max_drawdown": -4.9,
            "total_turnover": 2.1,
            "total_slippage": 45.25,
        },
        "period": {"start": "2025-01-02", "end": "2026-06-05"},
    }
    facade = _make_facade(
        run_model=run_model, artifact_service=artifacts, artifact_reader=reader
    )

    [summary] = facade.list_runs()

    assert summary.annualized_return == pytest.approx(0.224)
    assert summary.sharpe_ratio == pytest.approx(1.98)
    assert summary.max_drawdown == pytest.approx(-0.049)
    assert summary.turnover == pytest.approx(2.1)
    assert summary.total_cost == pytest.approx(45.25)
    assert summary.start_date == "2025-01-02"
    assert summary.end_date == "2026-06-05"


def test_report_availability_covers_all_six_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1.6: Distinguish all 6 report_availability states."""
    # 1. track1 -> legacy_incompatible (NOT bare 404!)
    t1 = replace(_make_run_record("r-t1"), config_json='{"engine_track": "track1"}')
    rm1 = MagicMock(spec=["list_runs", "get_run"])
    rm1.get_run.return_value = t1
    f1 = _make_facade(run_model=rm1)
    s1 = f1.get_run("r-t1")
    assert s1 is not None
    assert s1.report_availability == "legacy_incompatible"

    # 2. completed track2 with no artifact -> missing_nav_series
    t2 = replace(_make_run_record("r-miss"), config_json='{"engine_track": "track2"}')
    rm2 = MagicMock(spec=["list_runs", "get_run"])
    rm2.get_run.return_value = t2
    f2 = _make_facade(run_model=rm2)
    s2 = f2.get_run("r-miss")
    assert s2 is not None
    assert s2.report_availability == "missing_nav_series"
    assert s2.missing_artifacts == ("backtest_report.json", "nav.parquet")

    # 3. metadata run_id mismatch -> identity_mismatch
    art_mismatch = replace(
        _make_artifact_record("r-id", "/run"),
        metadata={"run_id": "other-run"},
    )
    as3 = MagicMock()
    as3.list_for_runs.return_value = [art_mismatch]
    rm3 = MagicMock(spec=["list_runs", "get_run"])
    rm3.get_run.return_value = _make_run_record("r-id")
    rd3 = MagicMock(spec=["read_json", "read_parquet", "exists"])
    rd3.exists.return_value = True
    f3 = _make_facade(run_model=rm3, artifact_service=as3, artifact_reader=rd3)
    s3 = f3.get_run("r-id")
    assert s3 is not None
    assert s3.report_availability == "identity_mismatch"

    # 4. report exists on disk but unreadable JSON -> corrupted_artifact
    art_bad = _make_artifact_record("r-bad", "/run")
    as4 = MagicMock()
    as4.list_for_runs.return_value = [art_bad]
    rm4 = MagicMock(spec=["list_runs", "get_run"])
    rm4.get_run.return_value = _make_run_record("r-bad")
    rd4 = MagicMock(spec=["read_json", "read_parquet", "exists"])
    rd4.exists.return_value = True
    rd4.read_json.return_value = None
    f4 = _make_facade(run_model=rm4, artifact_service=as4, artifact_reader=rd4)
    s4 = f4.get_run("r-bad")
    assert s4 is not None
    assert s4.report_availability == "corrupted_artifact"

    # 5. nav exists on disk but raises OSError -> transient_read_error
    import hashlib

    run_dir_tr = tmp_path / "r-tr"
    run_dir_tr.mkdir()
    rep_bytes = b"{}"
    nav_bytes = b"PAR1"
    (run_dir_tr / "backtest_report.json").write_bytes(rep_bytes)
    (run_dir_tr / "nav.parquet").write_bytes(nav_bytes)
    rf_meta = {
        "backtest_report.json": hashlib.sha256(rep_bytes).hexdigest(),
        "nav.parquet": hashlib.sha256(nav_bytes).hexdigest(),
    }
    art_tr = replace(
        _make_artifact_record("r-tr", str(run_dir_tr)),
        metadata={"report_files": rf_meta},
    )
    as5 = MagicMock()
    as5.list_for_runs.return_value = [art_tr]
    rm5 = MagicMock(spec=["list_runs", "get_run"])
    rm5.get_run.return_value = _make_run_record("r-tr")
    rd5 = MagicMock(spec=["read_json", "read_parquet", "exists"])
    rd5.exists.return_value = True
    rd5.read_json.return_value = {}
    f5 = _make_facade(run_model=rm5, artifact_service=as5, artifact_reader=rd5)

    def _raise_os(_report: object) -> list[dict[str, object]]:
        raise OSError("disk busy")

    monkeypatch.setattr(f5, "_read_nav", _raise_os)
    s5 = f5.get_run("r-tr")
    assert s5 is not None
    assert s5.report_availability == "transient_read_error"

    # 6. ready when report and nav are both readable
    art_ok = replace(
        _make_artifact_record("r-ok", str(run_dir_tr)),
        metadata={"report_files": rf_meta},
    )
    as6 = MagicMock()
    as6.list_for_runs.return_value = [art_ok]
    rm6 = MagicMock(spec=["list_runs", "get_run"])
    rm6.get_run.return_value = _make_run_record("r-ok")
    rd6 = MagicMock(spec=["read_json", "read_parquet", "exists"])
    rd6.exists.return_value = True
    rd6.read_json.return_value = {}
    rd6.read_parquet.return_value = pl.DataFrame(
        {"trade_date": ["2026-01-02"], "nav": [1.0]}
    )
    f6 = _make_facade(run_model=rm6, artifact_service=as6, artifact_reader=rd6)
    s6 = f6.get_run("r-ok")
    assert s6 is not None
    assert s6.report_availability == "ready"


def test_unindexed_report_does_not_prove_the_series_is_present() -> None:
    runs = MagicMock()
    runs.get_run.return_value = _make_run_record()
    artifacts = MagicMock()
    artifacts.list_for_runs.return_value = [_make_artifact_record()]
    reader = MagicMock()
    reader.read_json.return_value = _sample_report_json()
    facade = _make_facade(
        run_model=runs, artifact_service=artifacts, artifact_reader=reader
    )
    reader.exists.side_effect = lambda name: name.endswith(".json")
    summary = facade.get_run("run-001")
    assert summary is not None
    assert summary.missing_artifacts == ("nav.parquet",)
    reader.exists.side_effect = lambda name: name.endswith(".parquet")
    summary = facade.get_run("run-001")
    assert summary is not None
    assert summary.missing_artifacts == ("backtest_report.json",)
