"""One frozen strategy validation record for immediate reads and saved reports."""

from dataclasses import asdict

from ditto_application.processes.execution.dual_speed_backtest import (
    FastScreenOutput,
    WalkForwardOutput,
)
from ditto_application.processes.strategy.inputs import FullBacktestOutput

__all__ = ["screen_record", "validation_record"]


def _trial(out: FastScreenOutput | WalkForwardOutput) -> dict[str, object]:
    return {
        **asdict(out.dsr),
        "trial_incremented": out.trial_incremented,
        "trial_note": out.trial_note,
    }


def screen_record(out: FastScreenOutput) -> dict[str, object]:
    """Persist measured series and their actual business clock."""
    res = out.result
    inputs = out.inputs
    identity = None
    if inputs is not None:
        identity = {
            **asdict(inputs),
            "start_date": inputs.start_date.isoformat(),
            "end_date": inputs.end_date.isoformat(),
            "as_of_date": inputs.as_of_date.isoformat(),
            "effective_start_date": inputs.effective_start_date.isoformat()
            if inputs.effective_start_date
            else None,
            "effective_end_date": inputs.effective_end_date.isoformat()
            if inputs.effective_end_date
            else None,
        }
    analytics = asdict(out.tearsheet)
    analytics["monthly_returns"] = [
        {
            "year": m.year,
            "months": {str(k): v for k, v in m.months.items()},
            "ytd_rate": m.ytd_rate,
        }
        for m in out.tearsheet.monthly_returns
    ]
    return {
        "inputs": identity,
        "strategy_family": out.strategy_family,
        "trial_count": out.trial_count,
        "elapsed_ms": out.elapsed_ms,
        "total_return_rate": res.total_return,
        "annual_return_rate": res.annual_return,
        "annual_volatility_rate": res.annual_volatility,
        "sharpe": res.sharpe,
        "calmar": res.calmar,
        "max_drawdown_rate": res.max_drawdown,
        "total_turnover": res.total_turnover,
        "total_fees": res.total_fees,
        "total_slippage": res.total_slippage,
        "cost_drag_rate": res.cost_drag_rate,
        "adv_capped_orders": res.adv_capped_orders,
        "blocked_orders": res.blocked_buys + res.blocked_sells,
        "nav_series": list(zip(res.dates, res.nav, strict=True)),
        "dsr": _trial(out),
        "tearsheet": analytics,
        "trial_incremented": out.trial_incremented,
        "trial_note": out.trial_note,
    }


def validation_record(out: FullBacktestOutput) -> dict[str, object]:
    """Project one calculation, preserving unavailable capacity and short folds."""
    wf = out.walk_forward
    return {
        "strategy_id": out.strategy_id,
        "strategy_version": out.strategy_version,
        "spec_hash": out.spec_hash,
        "screen": screen_record(out.screen),
        "walk_forward": {
            **asdict(wf.summary),
            "dsr": _trial(wf),
            "elapsed_ms": wf.elapsed_ms,
            "verification_status": wf.verification_status,
            "required_min_days": wf.required_min_days,
            "observed_days": wf.observed_days,
        }
        if wf
        else None,
        "capacity": asdict(out.capacity) if out.capacity else None,
        "run_id": out.run_id,
        "engine_track": out.engine_track,
        "verified_spec_hash": out.verified_spec_hash,
        "rule_triggers": out.rule_triggers.to_dict() if out.rule_triggers else None,
        "total_trades": out.total_trades,
        "final_nav": out.final_nav,
    }
