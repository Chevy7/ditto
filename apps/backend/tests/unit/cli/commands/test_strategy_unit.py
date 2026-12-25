"""5-block Strategy CLI unit tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import MagicMock, Mock

import pytest
import typer
from ditto_apps.cli.commands.strategy import app as strategy_app
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from pytest_mock import MockerFixture
from typer.testing import CliRunner

app = typer.Typer()
app.add_typer(strategy_app, name="strategy")

CREATE_BUNDLE_PATH = "ditto_apps.cli.commands.strategy.create_strategy_bundle"
RUN_TRACK2_PATH = "ditto_apps.cli.commands.strategy.run_strategy_track2"


def _sample_spec(strategy_id: str = "alpha.strategy") -> StrategySpec:
    now = datetime(2026, 11, 9, 0, 0, tzinfo=UTC)
    return StrategySpec(
        strategy_id=strategy_id,
        version=2,
        name="Alpha 5-block",
        description="CLI test strategy",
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
                    name="mom",
                    expression="ts_slope(etf.close, 20)",
                    weight=1.0,
                    direction="desc",
                ),
            ),
            holding_period=5,
            top_k=2,
        ),
        regime=RegimeExitBlock(),
        allocation=AllocationRebalanceBlock(
            allocation_method="equal_weight",
            rebalance_freq="weekly",
            enter_rank=2,
            exit_rank=3,
        ),
        execution=ExecutionAssumptionsBlock(),
        state="active",
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.mark.unit
class TestStrategyCommandHelp:
    def test_strategy_group_and_subcommand_help_exist(self, runner: CliRunner) -> None:
        assert runner.invoke(app, ["strategy", "--help"]).exit_code == 0
        assert runner.invoke(app, ["strategy", "list", "--help"]).exit_code == 0
        assert runner.invoke(app, ["strategy", "backtest", "--help"]).exit_code == 0


@pytest.mark.unit
class TestStrategyCommandExecution:
    def test_strategy_list_outputs_5block_json(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        spec = _sample_spec()
        store = MagicMock()
        store.list_latest.return_value = [spec]
        mock_bundle = mocker.patch(CREATE_BUNDLE_PATH)
        mock_bundle.return_value.__enter__.return_value = Mock(strategy_store=store)

        result = runner.invoke(app, ["strategy", "list"])
        assert result.exit_code == 0
        rows = json.loads(result.output)
        assert len(rows) == 1
        assert rows[0]["strategy_id"] == "alpha.strategy"
        assert rows[0]["version"] == 2
        assert rows[0]["asset_class"] == "etf"

    def test_strategy_backtest_runs_track2_and_reports_nav(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        spec = _sample_spec()
        store = MagicMock()
        store.get_active.return_value = spec
        mock_bundle = mocker.patch(CREATE_BUNDLE_PATH)
        mock_bundle.return_value.__enter__.return_value = Mock(
            strategy_store=store,
            lake_market=MagicMock(),
            dual_speed=MagicMock(),
            backtest_services=MagicMock(),
        )
        mock_run = mocker.patch(RUN_TRACK2_PATH)
        mock_run.return_value = Mock(
            run_id="cli-12345678",
            final_nav=1_050_000.0,
            screen=Mock(result=Mock(dates=["2024-01-02", "2024-01-31"])),
        )

        result = runner.invoke(
            app,
            [
                "strategy",
                "backtest",
                "alpha.strategy",
                "2024-01-02",
                "2024-01-31",
                "--initial-cash",
                "2000000",
            ],
        )
        assert result.exit_code == 0
        assert "run_id=cli-12345678" in result.output
        assert "final_nav=1050000.0" in result.output
        req = mock_run.call_args.args[0]
        assert req.spec == spec
        assert req.initial_cash == 2_000_000.0

    def test_strategy_backtest_missing_strategy_exits_one(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        store = MagicMock()
        store.get_active.return_value = None
        store.get.return_value = None
        mock_bundle = mocker.patch(CREATE_BUNDLE_PATH)
        mock_bundle.return_value.__enter__.return_value = Mock(strategy_store=store)

        result = runner.invoke(
            app, ["strategy", "backtest", "missing", "2024-01-02", "2024-01-31"]
        )
        assert result.exit_code == 1
        assert "回测失败" in (result.output + str(result.stderr or ""))
