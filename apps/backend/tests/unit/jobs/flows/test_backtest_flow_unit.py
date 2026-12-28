"""Unit tests for single-track 5-block backtest async job flow."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import Mock

import pytest
from ditto_application.contracts.core import CostConfig
from ditto_application.exceptions import AppError, AppNotFoundError, AppProcessError
from ditto_application.processes.strategy.track2_runner import Track2RunRequest
from ditto_application.queries.artifact_readers import compute_total_return
from ditto_apps.jobs.flows.backtest import (
    BacktestFlowRequest,
    run_backtest_flow,
)
from ditto_kernel.strategy import ImpactModel
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import serialize_strategy_spec
from pytest_mock import MockerFixture


def _make_spec(*, strategy_id: str = "momentum-etf", version: int = 1) -> StrategySpec:
    now = datetime(2025, 1, 1, tzinfo=UTC)
    return StrategySpec(
        strategy_id=strategy_id,
        version=version,
        name="动量ETF测试",
        universe=UniverseMaskBlock(asset_class="etf"),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="mom", expression="etf.close"),)
        ),
        created_at=now,
        updated_at=now,
    )


def _make_bundle(
    *,
    spec: StrategySpec | None,
    run_service: Mock | None,
    run_writer: Mock | None,
) -> Mock:
    bundle = Mock()
    store = Mock()
    store.get_active.return_value = spec
    store.get.return_value = spec
    bundle.strategy_store = store
    bundle.lake_market = Mock()
    bundle.dual_speed = Mock()
    bundle.backtest_services = Mock()
    bundle.run_service = run_service
    bundle.run_writer = run_writer
    bundle.recover_report = None

    ctx = Mock()
    ctx.__enter__ = Mock(return_value=bundle)
    ctx.__exit__ = Mock(return_value=False)
    return ctx


def test_saved_clock_is_checked_independently_of_the_request_digest() -> None:
    saved: dict[str, object] = {
        "run_id": "clock",
        "strategy_id": "etf",
        "start_date": "2025-01-01",
        "requested_end_date": "2025-01-15",
        "end_date": "2025-01-14",
        "phase": "PRE_OPEN",
        "workbench_code_version": "a" * 40,
    }
    request = BacktestFlowRequest.from_verified_inputs(saved, None)
    assert request.as_of_date is None
    assert request.end_date == "2025-01-15"
    for field, invalid in (
        ("phase", None),
        ("phase", "not-a-phase"),
        ("as_of_date", 123),
        ("as_of_date", "20250115"),
        ("requested_end_date", ""),
        ("end_date", "2025-01-15"),
    ):
        with pytest.raises(AppError):
            BacktestFlowRequest.from_verified_inputs({**saved, field: invalid}, None)


class TestRunBacktestFlow:
    """Tests for 5-block run_backtest_flow delegation to run_strategy_track2."""

    def test_successful_flow_returns_completed_and_total_return(
        self,
        mocker: MockerFixture,
    ) -> None:
        spec = _make_spec()
        run_svc = Mock()
        run_svc.get_run.return_value = None
        mocker.patch(
            "ditto_apps.jobs.flows.backtest.create_strategy_bundle",
            return_value=_make_bundle(spec=spec, run_service=run_svc, run_writer=None),
        )
        track2_out = Mock(final_nav=1_100_000.0)
        run_track2 = mocker.patch(
            "ditto_apps.jobs.flows.backtest.run_strategy_track2",
            return_value=track2_out,
        )

        result = run_backtest_flow(
            run_id="run-001",
            strategy_id="momentum-etf",
            start_date="2025-01-02",
            end_date="2025-03-31",
        )

        assert result["run_id"] == "run-001"
        assert result["status"] == "completed"
        assert result["total_return"] == pytest.approx(0.1)
        req: Track2RunRequest = run_track2.call_args.args[0]
        assert req.run_id == "run-001"
        assert req.spec.strategy_id == "momentum-etf"
        assert req.start_date == date(2025, 1, 2)
        assert req.end_date == date(2025, 3, 31)

    def test_flow_executes_pinned_spec_snapshot_even_after_draft_mutation(
        self,
        mocker: MockerFixture,
    ) -> None:
        submitted_spec = _make_spec(strategy_id="draft-s1", version=1)
        mutated_spec = StrategySpec(
            strategy_id="draft-s1",
            version=1,
            name="已修改草稿",
            universe=UniverseMaskBlock(asset_class="etf"),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="mom20", expression="ts_pct_change(etf.close, 20)"
                    ),
                )
            ),
            created_at=submitted_spec.created_at,
            updated_at=submitted_spec.updated_at,
        )
        mocker.patch(
            "ditto_apps.jobs.flows.backtest.create_strategy_bundle",
            return_value=_make_bundle(
                spec=mutated_spec, run_service=None, run_writer=Mock()
            ),
        )
        run_track2 = mocker.patch(
            "ditto_apps.jobs.flows.backtest.run_strategy_track2",
            return_value=Mock(final_nav=1_050_000.0),
        )

        result = run_backtest_flow(
            BacktestFlowRequest(
                run_id="run-pinned",
                strategy_id="draft-s1",
                strategy_version=1,
                start_date="2025-01-02",
                end_date="2025-01-31",
                strategy_spec_json=serialize_strategy_spec(submitted_spec),
                expected_spec_hash=submitted_spec.spec_hash,
            )
        )

        assert result["status"] == "completed"
        req: Track2RunRequest = run_track2.call_args.args[0]
        assert req.spec.spec_hash == submitted_spec.spec_hash

    def test_flow_fails_closed_when_expected_spec_hash_mismatches_unpinned_store(
        self,
        mocker: MockerFixture,
    ) -> None:
        mutated_spec = _make_spec(strategy_id="draft-s1", version=1)
        writer = Mock()
        mocker.patch(
            "ditto_apps.jobs.flows.backtest.create_strategy_bundle",
            return_value=_make_bundle(
                spec=mutated_spec, run_service=None, run_writer=writer
            ),
        )

        with pytest.raises(AppProcessError, match="spec_hash mismatch"):
            run_backtest_flow(
                BacktestFlowRequest(
                    run_id="run-mismatch",
                    strategy_id="draft-s1",
                    strategy_version=1,
                    start_date="2025-01-02",
                    end_date="2025-01-31",
                    expected_spec_hash="f" * 64,
                )
            )
        writer.update_status.assert_called_once()

    def test_flow_preserves_partial_cost_config_overrides_and_pre_open_cutoff(
        self,
        mocker: MockerFixture,
    ) -> None:
        spec = _make_spec()
        mocker.patch(
            "ditto_apps.jobs.flows.backtest.create_strategy_bundle",
            return_value=_make_bundle(spec=spec, run_service=None, run_writer=None),
        )
        run_track2 = mocker.patch(
            "ditto_apps.jobs.flows.backtest.run_strategy_track2",
            return_value=Mock(final_nav=1_000_000.0),
        )

        res = run_backtest_flow(
            {
                "run_id": "run-cost",
                "strategy_id": "momentum-etf",
                "start_date": "2025-01-02",
                "end_date": "2025-01-31",
                "as_of_date": "2025-01-15",
                "phase": "PRE_OPEN",
                "cost_config": {
                    "commission_rate": 0.0002,
                    "impact_model": "square_root",
                },
            }
        )

        assert res["period"] == ("2025-01-02", "2025-01-14")
        req: Track2RunRequest = run_track2.call_args.args[0]
        assert req.phase == "PRE_OPEN"
        assert req.cost_config == CostConfig(
            commission_rate=0.0002,
            impact_model=ImpactModel.SQUARE_ROOT,
            price_mode=None,
            max_adv_participation=None,
            impact_y=None,
        )

    def test_missing_strategy_marks_writer_failed_and_propagates(
        self,
        mocker: MockerFixture,
    ) -> None:
        writer = Mock()
        mocker.patch(
            "ditto_apps.jobs.flows.backtest.create_strategy_bundle",
            return_value=_make_bundle(spec=None, run_service=None, run_writer=writer),
        )

        with pytest.raises(AppNotFoundError, match="Strategy not found"):
            run_backtest_flow(
                run_id="run-missing",
                strategy_id="ghost",
                start_date="2025-01-02",
                end_date="2025-01-31",
            )
        writer.update_status.assert_called_once()


class TestComputeTotalReturn:
    """Tests for compute_total_return helper."""

    def test_positive_negative_and_zero_cash(self) -> None:
        assert compute_total_return(
            initial_cash=1_000_000.0, final_nav=1_200_000.0
        ) == pytest.approx(0.2)
        assert compute_total_return(
            initial_cash=1_000_000.0, final_nav=800_000.0
        ) == pytest.approx(-0.2)
        assert compute_total_return(initial_cash=0.0, final_nav=100_000.0) == 0.0
