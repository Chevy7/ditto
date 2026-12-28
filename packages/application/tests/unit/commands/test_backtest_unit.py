"""Unit tests for single-track 5-block BacktestRunHandler + Cancel/Retry Handlers."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, TypedDict, Unpack, cast
from unittest.mock import Mock

import pytest
from ditto_application.commands.backtest import (
    BacktestRunCommand,
    BacktestRunHandler,
    BacktestRunResult,
    CancelRunCommand,
    CancelRunHandler,
    CostConfig,
    RetryRunCommand,
    RetryRunHandler,
)
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.execution.strategy_types import RunLifecycleService
from ditto_application.processes.strategy.rerun import Track2RerunEvidence
from ditto_application.runtime.mutation_idempotency import build_mutation_idempotency
from ditto_kernel.strategy import ImpactModel
from ditto_strategy.models import ArtifactKind
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.strategy_run_service import StrategyRunLifecycleStore
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import StrategySpecStorePort


def _spec(
    *,
    strategy_id: str = "momentum-etf",
    version: int = 7,
    expression: str = "ts_mean(etf.close, 20)",
) -> StrategySpec:
    now = datetime(2026, 11, 9, 0, 0, tzinfo=UTC)
    return StrategySpec(
        strategy_id=strategy_id,
        version=version,
        name=strategy_id,
        description="5-block unit test strategy",
        universe=UniverseMaskBlock(
            asset_class="etf",
            exclude_st=False,
            exclude_suspended=True,
            min_listing_days=0,
            exclude_one_word_limit=False,
            min_adv_20d=0.0,
        ),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="mom_20d",
                    expression=expression,
                    weight=1.0,
                    direction="desc",
                ),
            ),
            holding_period=5,
            top_k=3,
        ),
        regime=RegimeExitBlock(),
        allocation=AllocationRebalanceBlock(
            allocation_method="equal_weight",
            rebalance_freq="weekly",
            enter_rank=3,
            exit_rank=4,
        ),
        execution=ExecutionAssumptionsBlock(),
        state="active",
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def mock_strategy_store() -> Mock:
    store = Mock(spec=StrategySpecStorePort)
    spec = _spec()
    store.get_active.return_value = spec
    store.get.return_value = spec
    return store


@pytest.fixture
def mock_run_service() -> Mock:
    return Mock(spec=RunLifecycleService)


@pytest.fixture
def handler(mock_strategy_store: Mock, mock_run_service: Mock) -> BacktestRunHandler:
    return BacktestRunHandler(
        strategy_store=mock_strategy_store,
        run_service=mock_run_service,
    )


def _make_command(**overrides: Any) -> BacktestRunCommand:
    defaults: dict[str, Any] = {
        "strategy_id": "momentum-etf",
        "start_date": "2025-01-01",
        "end_date": "2025-03-31",
        "initial_cash": 1_000_000.0,
    }
    defaults.update(overrides)
    return BacktestRunCommand(**defaults)


class _RunRecordKwargs(TypedDict, total=False):
    run_id: str
    strategy_id: str
    strategy_version: str
    mode: str
    status: str
    config_json: str


_RUN_RECORD_DEFAULTS: dict[str, object] = {
    "run_id": "abc123",
    "strategy_id": "momentum-etf",
    "strategy_version": "1",
    "mode": "backtest",
    "status": "pending",
    "config_json": "",
}


def _make_run_record(**overrides: Unpack[_RunRecordKwargs]) -> StrategyRunRecord:
    return StrategyRunRecord(
        **cast("dict[str, Any]", {**_RUN_RECORD_DEFAULTS, **overrides})
    )


def test_submission_replays_durable_run_and_rejects_changed_payload(
    mock_strategy_store: Mock,
) -> None:
    records: dict[str, StrategyRunRecord] = {}
    service = Mock(spec=RunLifecycleService)

    def create_run(**kwargs: Any) -> None:
        record = StrategyRunRecord(**kwargs, status="pending", started_at="2025-01-01")
        records.setdefault(record.run_id, record)

    service.create_run.side_effect = create_run
    service.get_run.side_effect = records.get
    handler = BacktestRunHandler(
        strategy_store=mock_strategy_store,
        run_service=service,
    )
    identity = build_mutation_idempotency(
        operation_id="backtests_trigger_backtest",
        resource_id="backtests",
        raw_key="submission-1",
        request_payload={"strategy_version": 7},
    )
    command = BacktestRunCommand(
        strategy_id="momentum-etf",
        strategy_version=7,
        start_date="2025-01-01",
        end_date="2025-01-31",
        idempotency=identity,
    )
    first = handler.handle(command)
    assert not set(first.run_id).intersection('<>:"/\\|?*')
    mock_strategy_store.get.side_effect = AssertionError(
        "replay must use durable version"
    )
    assert handler.handle(command).run_id == first.run_id
    assert len(records) == 1
    assert json.loads(records[first.run_id].config_json)["strategy_version"] == 7
    records[first.run_id] = replace(
        records[first.run_id],
        status="failed",
        error_message="Failed to submit backtest worker: BrokenProcessPool",
    )

    def concurrent_retry(run_id: str, *, config_json: str) -> bool:
        assert config_json == records[run_id].config_json
        records[run_id] = replace(records[run_id], status="running", error_message="")
        return False

    service.retry_failed.side_effect = concurrent_retry
    # A losing conditional reset must observe the worker owned by the winner.
    assert handler.handle(command).status == "running"
    service.retry_failed.assert_called_once()
    assert len(records) == 1
    changed = build_mutation_idempotency(
        operation_id="backtests_trigger_backtest",
        resource_id="backtests",
        raw_key="submission-1",
        request_payload={"strategy_version": 8},
    )
    with pytest.raises(AppCommandError, match="different request"):
        handler.handle(replace(command, idempotency=changed, strategy_version=8))
    records[first.run_id] = replace(records[first.run_id], strategy_version="corrupt")
    with pytest.raises(AppConflictError, match="submission version"):
        handler.handle(command)


class TestBacktestRunHandler:
    def test_successful_run_creates_track2_record(
        self,
        handler: BacktestRunHandler,
        mock_run_service: Mock,
    ) -> None:
        result = handler.handle(_make_command())

        mock_run_service.create_run.assert_called_once()
        call_kwargs = mock_run_service.create_run.call_args.kwargs
        assert call_kwargs["strategy_id"] == "momentum-etf"
        assert call_kwargs["strategy_version"] == "7"
        assert call_kwargs["mode"] == "backtest"

        assert isinstance(result, BacktestRunResult)
        assert result.run_id
        assert result.status == "pending"
        assert result.strategy_version == 7
        assert result.rebalance_freq == "weekly"

        config_data = json.loads(call_kwargs["config_json"])
        assert config_data["strategy_version"] == 7
        assert config_data["engine_track"] == "track2"
        assert config_data["verified_spec_hash"].startswith("strategy-spec-v3:sha256:")
        assert isinstance(config_data["strategy_spec_json"], str)
        assert "v3_spec_hash" not in config_data
        assert len(config_data["spec_hash"]) == 64

    def test_strategy_not_found_raises_404(
        self,
        handler: BacktestRunHandler,
        mock_strategy_store: Mock,
    ) -> None:
        mock_strategy_store.get_active.return_value = None
        mock_strategy_store.get.return_value = None

        with pytest.raises(AppNotFoundError, match="Strategy not found"):
            handler.handle(_make_command(strategy_id="nonexistent"))

    def test_explicit_strategy_version_uses_exact_store_query(
        self,
        handler: BacktestRunHandler,
        mock_strategy_store: Mock,
    ) -> None:
        handler.handle(_make_command(strategy_version=7))

        mock_strategy_store.get_active.assert_not_called()
        mock_strategy_store.get.assert_called_once_with("momentum-etf", version=7)

    def test_invalid_date_range_and_pre_open_cutoff(
        self,
        handler: BacktestRunHandler,
        mock_run_service: Mock,
    ) -> None:
        with pytest.raises(AppValidationError, match="日期范围无效"):
            handler.handle(
                _make_command(start_date="2025-06-01", end_date="2025-01-01")
            )
        with pytest.raises(AppValidationError, match="日期格式无效"):
            handler.handle(_make_command(start_date="not-a-date"))

        handler.handle(
            _make_command(
                start_date="2025-01-02",
                end_date="2025-01-10",
                as_of_date="2025-01-06",
                phase="PRE_OPEN",
            )
        )
        cfg = json.loads(mock_run_service.create_run.call_args.kwargs["config_json"])
        assert cfg["end_date"] == "2025-01-05"
        assert cfg["requested_end_date"] == "2025-01-10"

    def test_factor_compile_failure_raises_without_creating_run(
        self,
        handler: BacktestRunHandler,
        mock_strategy_store: Mock,
        mock_run_service: Mock,
    ) -> None:
        bad_spec = _spec(expression="unknown_dsl_fn(etf.close)")
        mock_strategy_store.get_active.return_value = bad_spec

        with pytest.raises(AppValidationError):
            handler.handle(_make_command())
        mock_run_service.create_run.assert_not_called()

    def test_result_with_cost_config(self, handler: BacktestRunHandler) -> None:
        cost_cfg = CostConfig(
            commission_rate=0.0005,
            commission_min=10.0,
            stamp_duty_rate=0.002,
            slippage_bps=3.0,
            impact_model=ImpactModel.VOLUME_SHARE,
        )
        result = handler.handle(_make_command(cost_config=cost_cfg))
        assert result.cost_config == cost_cfg

    def test_rerun_mode_and_input_diff_persisted_in_config_json(
        self,
        handler: BacktestRunHandler,
        mock_run_service: Mock,
    ) -> None:
        mock_run_service.get_run.return_value = None
        with pytest.raises(AppValidationError):
            handler.handle(_make_command(rerun_mode="reproduce"))
        with pytest.raises(AppValidationError):
            handler.handle(
                _make_command(
                    rerun_mode="modified_rerun",
                    parent_run_id="absent",
                    input_diff={"cost_config": "changed", "reason": "降低佣金"},
                )
            )
        mock_run_service.get_run.return_value = _make_run_record(
            strategy_id="other", status="completed"
        )
        with pytest.raises(AppValidationError):
            handler.handle(
                _make_command(
                    rerun_mode="modified_rerun",
                    parent_run_id="abc123",
                    input_diff={"reason": "other"},
                )
            )
        mock_run_service.create_run.assert_not_called()
        mock_run_service.get_run.return_value = _make_run_record(status="completed")
        handler.handle(
            _make_command(
                parent_run_id="abc123",
                rerun_mode="modified_rerun",
                input_diff={"cost_config": "changed", "reason": "降低佣金"},
            )
        )
        cfg = json.loads(mock_run_service.create_run.call_args.kwargs["config_json"])
        assert cfg["rerun_mode"] == "modified_rerun"
        # The comparison source stays fixed if this attempt is later retried.
        assert cfg["input_diff"] == {
            "cost_config": "changed",
            "reason": "降低佣金",
            "parent_run_id": "abc123",
        }


class TestCancelRunHandler:
    def test_cancel_pending_and_running_runs(self) -> None:
        run_svc = Mock(spec=StrategyRunLifecycleStore)
        run_svc.get_run.return_value = _make_run_record(status="pending")
        CancelRunHandler(run_service=run_svc).handle(CancelRunCommand(run_id="abc123"))
        run_svc.mark_cancelled.assert_called_once_with("abc123")

    @pytest.mark.parametrize(
        "winner", ["completed", "failed", "running", "cancelled", None]
    )
    def test_cancel_rechecks_after_losing_update(self, winner: str | None) -> None:
        runs = Mock(spec=StrategyRunLifecycleStore)
        runs.get_run.side_effect = [
            _make_run_record(status="running"),
            _make_run_record(status=winner) if winner else None,
        ]
        runs.mark_cancelled.return_value = False
        handle = CancelRunHandler(run_service=runs).handle
        command = CancelRunCommand(run_id="abc123")
        if winner == "cancelled":
            handle(command)
        elif winner is None:
            with pytest.raises(AppNotFoundError):
                handle(command)
        else:
            with pytest.raises(AppConflictError) as conflict:
                handle(command)
            assert conflict.value.details["status"] == winner
        assert runs.get_run.call_count == 2
        runs.mark_cancelled.assert_called_once_with("abc123")

    def test_cancel_completed_or_missing_rejected(self) -> None:
        run_svc = Mock(spec=StrategyRunLifecycleStore)
        run_svc.get_run.return_value = _make_run_record(status="completed")
        handler = CancelRunHandler(run_service=run_svc)
        with pytest.raises(AppConflictError, match="Cannot cancel"):
            handler.handle(CancelRunCommand(run_id="abc123"))

        run_svc.get_run.return_value = None
        with pytest.raises(AppNotFoundError, match="Run not found"):
            handler.handle(CancelRunCommand(run_id="missing"))


class TestRetryRunHandler:
    def test_retry_failed_and_completed_5block_runs(self) -> None:
        run_svc = Mock(spec=StrategyRunLifecycleStore)
        run_svc.get_run.return_value = _make_run_record(
            status="failed",
            config_json='{"start_date":"2025-01-01"}',
        )
        handler = RetryRunHandler(run_service=run_svc)
        new_id = handler.handle(RetryRunCommand(run_id="abc123"))
        assert new_id
        call_kwargs = run_svc.create_run.call_args.kwargs
        assert call_kwargs["parent_run_id"] == "abc123"

        run_svc.reset_mock()
        hex64 = "a" * 64
        run_svc.get_run.return_value = _make_run_record(
            status="completed",
            strategy_version="2",
            config_json=(
                f'{{"start_date":"2026-11-02","engine_track":"track2",'
                f'"spec_hash":"{hex64}"}}'
            ),
        )
        # An arbitrary hash, even combined with a syntactically valid dataset id,
        # cannot stand in for the strategy, report and available input evidence.
        with pytest.raises(AppConflictError):
            handler.handle(RetryRunCommand(run_id="abc123"))
        run_svc.get_run.return_value = _make_run_record(
            status="completed",
            strategy_version="2",
            config_json=(
                f'{{"start_date":"2026-11-02","engine_track":"track2",'
                f'"spec_hash":"{hex64}","data_version_id":"lake:eq_bar_daily:gen-3"}}'
            ),
        )
        with pytest.raises(AppConflictError):
            handler.handle(RetryRunCommand(run_id="abc123"))
        run_svc.create_run.assert_not_called()

    def test_retry_pending_or_missing_rejected(self) -> None:
        run_svc = Mock(spec=StrategyRunLifecycleStore)
        run_svc.get_run.return_value = _make_run_record(status="pending")
        handler = RetryRunHandler(run_service=run_svc)
        with pytest.raises(AppConflictError, match="Cannot retry"):
            handler.handle(RetryRunCommand(run_id="abc123"))

        run_svc.get_run.return_value = None
        with pytest.raises(AppNotFoundError, match="Run not found"):
            handler.handle(RetryRunCommand(run_id="missing"))

    def test_retry_completed_restricted_and_missing_pin_rejected(self) -> None:
        run_svc = Mock(spec=StrategyRunLifecycleStore)
        artifacts = Mock()
        hex64 = "b" * 64
        run_svc.get_run.return_value = _make_run_record(
            status="completed",
            strategy_version="2",
            config_json=(
                f'{{"start_date":"2026-11-02","engine_track":"track2",'
                f'"spec_hash":"{hex64}"}}'
            ),
        )
        historical = Mock(
            run_id="abc123",
            strategy_id="momentum-etf",
            artifact_type=ArtifactKind.HISTORICAL_INPUTS,
            metadata={"input_status": "missing"},
        )
        artifacts.get_artifact.side_effect = {
            "abc123:historical_inputs": historical
        }.get
        evidence = Track2RerunEvidence(
            artifacts=artifacts, layout=Mock(), market=Mock(), read_run=run_svc.get_run
        )
        handler = RetryRunHandler(run_service=run_svc, reruns=evidence)
        with pytest.raises(AppConflictError, match="历史输入受限"):
            handler.handle(RetryRunCommand(run_id="abc123"))

        historical.metadata = {
            "input_status": "ready",
            "restricted_suspension_valuation": False,
            "data_version_id": "lake:eq_bar_daily:gen-9",
        }
        with pytest.raises(AppConflictError, match="旧版历史输入"):
            handler.handle(RetryRunCommand(run_id="abc123"))
        artifacts.get_artifact.side_effect = None
        run_svc.create_run.assert_not_called()

        run_svc.get_run.return_value = _make_run_record(
            status="completed",
            strategy_version="2",
            config_json='{"start_date":"2026-11-02"}',
        )
        artifacts.get_artifact.return_value = None
        with pytest.raises(AppConflictError, match="saved workbench request"):
            handler.handle(RetryRunCommand(run_id="abc123"))
