"""CLI 5-block strategy & single-track Track 2 backtest commands."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Literal

import typer
from ditto_application.config import DEFAULT_INITIAL_CASH
from ditto_application.exceptions import AppNotFoundError
from ditto_application.processes.strategy.track2_runner import (
    Track2RunRequest,
    run_strategy_track2,
)
from ditto_kernel.exceptions import DittoError

from ditto_apps.cli.utils.output import output_json_dicts
from ditto_apps.registry.contexts.strategy import create_strategy_bundle

app = typer.Typer(help="管理 5 积木策略与单轨 Track 2 回测")


@app.command("list")
def list_strategies() -> None:
    """列出 workstation.sqlite 中全部最新 5 积木策略规范。"""
    with create_strategy_bundle() as bundle:
        specs = bundle.strategy_store.list_latest()
    output_json_dicts(
        [
            {
                "strategy_id": spec.strategy_id,
                "name": spec.name,
                "version": spec.version,
                "state": spec.state,
                "asset_class": spec.universe.asset_class,
                "rebalance_freq": spec.allocation.rebalance_freq,
                "spec_hash": spec.spec_hash,
            }
            for spec in specs
        ]
    )


@app.command()
def backtest(
    strategy_id: str = typer.Argument(..., help="5 积木策略 ID"),
    start_date: str = typer.Argument(..., help="开始日期 YYYY-MM-DD"),
    end_date: str = typer.Argument(..., help="结束日期 YYYY-MM-DD"),
    version: int | None = typer.Option(None, "--version", help="精确策略版本"),
    as_of_date: str | None = typer.Option(
        None, "--as-of-date", help="业务截止日期 YYYY-MM-DD"
    ),
    phase: str = typer.Option(
        "POST_CLOSE", "--phase", help="业务时相: PRE_OPEN | POST_CLOSE"
    ),
    initial_cash: float = typer.Option(
        DEFAULT_INITIAL_CASH,
        "--initial-cash",
        help="初始资金",
    ),
) -> None:
    """对 5 积木策略执行单轨 Track 2 完整回测。"""
    if phase not in {"PRE_OPEN", "POST_CLOSE"}:
        raise typer.BadParameter(
            f"非法 phase: {phase!r}, 允许 PRE_OPEN / POST_CLOSE",
            param_hint="--phase",
        )
    typed_phase: Literal["PRE_OPEN", "POST_CLOSE"] = (
        "PRE_OPEN" if phase == "PRE_OPEN" else "POST_CLOSE"
    )
    try:
        start_d = date.fromisoformat(start_date)
        end_d = date.fromisoformat(end_date)
        as_of_d = date.fromisoformat(as_of_date) if as_of_date is not None else None
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    try:
        with create_strategy_bundle() as bundle:
            store = bundle.strategy_store
            spec = (
                store.get(strategy_id, version=version)
                if version is not None
                else (store.get_active(strategy_id) or store.get(strategy_id))
            )
            if spec is None:
                raise AppNotFoundError(
                    f"Strategy not found: {strategy_id}",
                    error_code="STRATEGY_NOT_FOUND",
                )
            run_id = f"cli-{uuid.uuid4().hex[:8]}"
            out = run_strategy_track2(
                Track2RunRequest(
                    spec=spec,
                    start_date=start_d,
                    end_date=end_d,
                    as_of_date=as_of_d,
                    initial_cash=initial_cash,
                    phase=typed_phase,
                    run_id=run_id,
                ),
                lake_market=bundle.lake_market,
                dual_speed=bundle.dual_speed,
                backtest_services=bundle.backtest_services,
            )
    except DittoError as exc:
        typer.secho(f"回测失败: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    end_used = out.screen.result.dates[-1] if out.screen.result.dates else end_date
    typer.echo(
        f"run_id={out.run_id} period={start_date}:{end_used} final_nav={out.final_nav}"
    )
