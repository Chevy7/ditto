"""
Single-track 5-block async backtest execution flow.

Executes workbench backtests inside the bounded subprocess pool with OS file
locks, delegating execution to unified ``run_strategy_track2`` over
``workstation.sqlite``'s 5-block ``StrategySpecStorePort``.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import date
from functools import partial
from hashlib import sha256
from typing import Literal, cast

from ditto_application.commands.backtest import CostConfig
from ditto_application.config import DEFAULT_INITIAL_CASH
from ditto_application.exceptions import AppError, AppProcessError
from ditto_application.processes.execution.backtest_audit import REPORT_WRITE_FAILURE
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
)
from ditto_application.processes.strategy.spec_resolution import (
    resolve_backtest_clock_cutoff,
    resolve_strategy_spec,
)
from ditto_application.processes.strategy.track2_runner import (
    Track2RunRequest,
    run_strategy_track2,
)
from ditto_application.queries.artifact_readers import compute_total_return
from ditto_kernel.strategy import ImpactModel, RunStatus
from ditto_platform.foundation import (
    configure_worker_logging,
    get_environment,
    json_dumps_bytes,
    json_loads,
    logger,
)
from ditto_platform.foundation.concurrency.filelock import (
    FileLockManager,
    LockAcquisitionError,
)

from ditto_apps.config.runtime import configured_state_root
from ditto_apps.jobs.flows.backtest_attempt import claim_workbench_job
from ditto_apps.jobs.subprocess_executor import get_subprocess_executor
from ditto_apps.registry.contexts.bundle import StrategyBundle
from ditto_apps.registry.contexts.strategy import (
    create_strategy_bundle,
    unfinished_workbench_backtests,
)


@dataclass(frozen=True)
class BacktestFlowRequest:
    """Serializable request for one single-track 5-block backtest job flow."""

    run_id: str
    strategy_id: str
    start_date: str
    end_date: str
    as_of_date: str | None = None
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    strategy_version: int = 0
    initial_cash: float = DEFAULT_INITIAL_CASH
    cost_config: dict[str, object] | None = None
    parent_run_id: str = ""
    strategy_spec_json: str | None = None
    expected_spec_hash: str | None = None

    @classmethod
    def from_mapping(cls, params: Mapping[str, object]) -> BacktestFlowRequest:
        """Build a typed flow request from saved config_json or wire parameters."""
        raw_as_of = params.get("as_of_date")
        as_of_date = (
            str(raw_as_of).strip()
            if isinstance(raw_as_of, str) and raw_as_of.strip()
            else None
        )
        raw_phase = params.get("phase")
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = (
            "PRE_OPEN" if raw_phase == "PRE_OPEN" else "POST_CLOSE"
        )
        end_raw = params.get("requested_end_date") or params.get("end_date")
        if end_raw is None:
            raise ValueError("Missing required backtest flow parameter: end_date")
        raw_spec_json = params.get("strategy_spec_json")
        spec_json = (
            raw_spec_json
            if isinstance(raw_spec_json, str) and raw_spec_json.strip()
            else None
        )
        raw_hash = (
            params.get("expected_spec_hash")
            or params.get("verified_spec_hash")
            or params.get("spec_hash")
        )
        expected_hash = (
            str(raw_hash).strip()
            if isinstance(raw_hash, str) and raw_hash.strip()
            else None
        )
        return cls(
            run_id=_required_str(params, "run_id"),
            strategy_id=_required_str(params, "strategy_id"),
            strategy_version=_int_param(params, "strategy_version"),
            start_date=_required_str(params, "start_date"),
            end_date=str(end_raw),
            as_of_date=as_of_date,
            phase=phase,
            initial_cash=_float_param(params, "initial_cash", DEFAULT_INITIAL_CASH),
            cost_config=_cost_config_param(params.get("cost_config")),
            parent_run_id=_str_param(params, "parent_run_id"),
            strategy_spec_json=spec_json,
            expected_spec_hash=expected_hash,
        )


BacktestFlowInput = BacktestFlowRequest | Mapping[str, object] | None


def _status_str(status: RunStatus) -> str:
    return status.value


def run_backtest_flow(
    request: BacktestFlowInput = None,
    **wire_params: object,
) -> dict[str, object]:
    """Execute a 5-block Track 2 backtest synchronously inside a fresh bundle."""
    flow_request = _normalize_flow_request(request, wire_params)
    with create_strategy_bundle() as bundle:
        return _execute_backtest(flow_request, bundle)


def recover_workbench_backtests(
    *,
    use_subprocess: bool = True,
    stop_event: threading.Event | None = None,
) -> list[str]:
    """Re-dispatch accepted workbench requests after the API restarts."""
    dispatched: list[str] = []
    if stop_event is not None and stop_event.is_set():
        return dispatched
    try:
        unfinished = unfinished_workbench_backtests()
    except Exception:
        logger.exception("Could not read unfinished workbench backtests")
        return dispatched
    for run_id in unfinished:
        if stop_event is not None and stop_event.is_set():
            break
        dispatched.append(run_id)
        if use_subprocess:
            get_subprocess_executor().submit(execute_workbench_backtest, run_id)
        else:
            execute_workbench_backtest(run_id, in_subprocess=False)
    return dispatched


def _run_workbench_backtest_body(run_id: str) -> None:
    """Acquire run lock, load persisted config, and execute workbench backtest."""
    with create_strategy_bundle() as bundle, ExitStack() as lock:
        runs = bundle.run_service
        lock_root = bundle.workbench_lock_root
        if runs is None or lock_root is None:
            raise AppProcessError("Workbench backtest has no durable execution context")
        try:
            lock.enter_context(
                FileLockManager(lock_root).acquire(
                    sha256(run_id.encode()).hexdigest(), timeout=0
                )
            )
        except LockAcquisitionError:
            return
        record = runs.get_run(run_id)
        if record is None or not (
            record.status in (RunStatus.PENDING, RunStatus.RUNNING)
            or (
                record.status == RunStatus.FAILED
                and record.error_message.startswith(REPORT_WRITE_FAILURE)
            )
        ):
            return
        raw: object = json_loads(record.config_json)
        if not isinstance(raw, dict):
            return
        saved = cast(dict[str, object], raw)
        code_version = saved.get("workbench_code_version")
        if code_version is None or (
            code_version == "" and record.status != RunStatus.PENDING
        ):
            return
        if code_version != os.getenv("DITTO_GIT_SHA", ""):
            raise AppProcessError(
                f"Workbench backtest requires original code for {run_id}"
            )
        try:
            saved.update(
                run_id=record.run_id,
                strategy_id=record.strategy_id,
                parent_run_id=record.parent_run_id,
                strategy_version=(
                    int(record.strategy_version) if record.strategy_version else 0
                ),
            )
            request = BacktestFlowRequest.from_mapping(saved)
        except (AppError, TypeError, ValueError) as exc:
            runs.mark_pending_failed(run_id, str(exc))
            raise
        _execute_backtest(request, bundle, workbench=True)


def execute_workbench_backtest(
    run_id: str,
    *,
    request_id: str | None = None,
    in_subprocess: bool = True,
) -> None:
    """Read the original request and execute while holding its process lock."""
    state_root = configured_state_root()
    worker_logging_configured = False
    if in_subprocess and state_root is not None:
        configure_worker_logging(
            state_root / "logs",
            environment=get_environment(),
            log_filename=f"ditto_worker_backtest_{os.getpid()}.jsonl",
        )
        worker_logging_configured = True
    ctx_fields: dict[str, object] = {
        "entrypoint": "subprocess" if in_subprocess else "in_process",
        "run_id": run_id,
        "worker_pid": os.getpid(),
    }
    if request_id is not None:
        ctx_fields["request_id"] = request_id
    try:
        with logger.contextualize(**ctx_fields):
            try:
                _run_workbench_backtest_body(run_id)
            except Exception:
                logger.exception(
                    "Workbench backtest execution failed",
                    event="workbench_backtest_failed",
                    run_id=run_id,
                )
    finally:
        if worker_logging_configured:
            logger.complete()


def _execute_backtest(
    flow_request: BacktestFlowRequest,
    bundle: StrategyBundle,
    *,
    workbench: bool = False,
) -> dict[str, object]:
    request_bytes = json_dumps_bytes(asdict(flow_request), sort_keys=True)
    request_hash = sha256(request_bytes).hexdigest()
    cost_cfg = _deserialize_cost_config(flow_request.cost_config)
    code_version = os.getenv("DITTO_GIT_SHA", "")

    writer = bundle.run_writer
    run_svc = bundle.run_service
    recover_report = bundle.recover_report
    recovered = (
        recover_report(flow_request.run_id, request_hash) if recover_report else None
    )
    if recovered is not None:
        if recovered.status == RunStatus.FAILED:
            raise AppProcessError(recovered.error_message)
        return {
            "run_id": flow_request.run_id,
            "status": recovered.status,
            "total_return": compute_total_return(
                initial_cash=recovered.initial_cash, final_nav=recovered.final_nav
            ),
        }

    start_d = date.fromisoformat(flow_request.start_date)
    end_d = date.fromisoformat(flow_request.end_date)
    as_of_d = (
        date.fromisoformat(flow_request.as_of_date)
        if flow_request.as_of_date is not None
        else None
    )
    _, cutoff_d = resolve_backtest_clock_cutoff(
        start_d,
        end_d,
        as_of_date=as_of_d,
        phase=flow_request.phase,
    )

    replay_frozen_inputs = False
    if workbench:
        claim_config = BacktestCatalogRequestConfig(
            strategy_id=flow_request.strategy_id,
            strategy_version=(
                str(flow_request.strategy_version)
                if flow_request.strategy_version > 0
                else ""
            ),
            run_id=flow_request.run_id,
            parent_run_id=flow_request.parent_run_id,
            code_version=code_version,
            start_date=start_d.isoformat(),
            end_date=cutoff_d.isoformat(),
            initial_cash=flow_request.initial_cash,
            price_mode=(
                cost_cfg.price_mode
                if (cost_cfg is not None and cost_cfg.price_mode is not None)
                else "close"
            ),
            max_adv_participation=(
                cost_cfg.max_adv_participation
                if (cost_cfg is not None and cost_cfg.max_adv_participation is not None)
                else 0.0
            ),
        )
        replay_frozen_inputs = claim_workbench_job(
            bundle,
            claim_config,
            request=request_bytes,
            matches_saved_request=partial(_matches_saved_request, flow_request),
        )

    try:
        spec = resolve_strategy_spec(
            bundle.strategy_store,
            strategy_id=flow_request.strategy_id,
            strategy_version=(
                flow_request.strategy_version
                if flow_request.strategy_version > 0
                else None
            ),
            strategy_spec_json=flow_request.strategy_spec_json,
            expected_spec_hash=flow_request.expected_spec_hash,
        )
        output = run_strategy_track2(
            Track2RunRequest(
                spec=spec,
                start_date=start_d,
                end_date=end_d,
                as_of_date=as_of_d,
                initial_cash=flow_request.initial_cash,
                phase=flow_request.phase,
                run_id=flow_request.run_id,
                parent_run_id=flow_request.parent_run_id,
                cost_config=cost_cfg,
                code_version=code_version,
                report_request_hash=request_hash,
                replay_frozen_inputs=replay_frozen_inputs,
            ),
            lake_market=bundle.lake_market,
            dual_speed=bundle.dual_speed,
            backtest_services=bundle.backtest_services,
        )

        total_return = compute_total_return(
            initial_cash=flow_request.initial_cash,
            final_nav=output.final_nav,
        )

        actual_status: str = RunStatus.COMPLETED
        if run_svc is not None:
            record = run_svc.get_run(flow_request.run_id)
            if record is not None and isinstance(record.status, str):
                actual_status = record.status
        elif writer is not None:
            writer.update_status(
                flow_request.run_id,
                _status_str(RunStatus.COMPLETED),
            )

        return {
            "run_id": flow_request.run_id,
            "status": actual_status,
            "total_return": total_return,
            "final_nav": output.final_nav,
            "period": (flow_request.start_date, cutoff_d.isoformat()),
        }
    except Exception as exc:
        if writer is not None:
            writer.update_status(
                flow_request.run_id,
                _status_str(RunStatus.FAILED),
                error_message=str(exc),
            )
        raise


def _matches_saved_request(
    request: BacktestFlowRequest, config_json: str, *, workbench: bool = True
) -> bool:
    """Compare executable parameters across saved workbench and job requests."""
    try:
        value: object = json_loads(config_json)
        if not isinstance(value, dict):
            return False
        saved = cast(dict[str, object], value)
        if not workbench and saved.get("workbench_code_version") is not None:
            return False
        saved.update(
            run_id=request.run_id,
            strategy_id=request.strategy_id,
            parent_run_id=request.parent_run_id,
        )
        saved.setdefault("strategy_version", request.strategy_version)
        return _claim_request_identity(saved) == _claim_request_identity(
            asdict(request)
        )
    except (AppError, KeyError, TypeError, ValueError):
        return False


def _claim_request_identity(params: Mapping[str, object]) -> bytes:
    request = BacktestFlowRequest.from_mapping(params)
    fields = asdict(request)
    fields["cost_config"] = _deserialize_cost_config(request.cost_config)
    return json_dumps_bytes(fields, sort_keys=True)


def _normalize_flow_request(
    request: BacktestFlowInput,
    wire_params: Mapping[str, object],
) -> BacktestFlowRequest:
    if isinstance(request, BacktestFlowRequest):
        if wire_params:
            raise ValueError(
                "BacktestFlowRequest cannot be combined with keyword wire params"
            )
        return request
    if request is None:
        return BacktestFlowRequest.from_mapping(wire_params)
    merged: dict[str, object] = dict(request)
    merged.update(wire_params)
    return BacktestFlowRequest.from_mapping(merged)


def _required_str(params: Mapping[str, object], key: str) -> str:
    value = params[key]
    if value is None:
        raise ValueError(f"Missing required backtest flow parameter: {key}")
    return str(value)


def _str_param(params: Mapping[str, object], key: str, default: str = "") -> str:
    value = params.get(key)
    if value is None:
        return default
    return str(value)


def _int_param(params: Mapping[str, object], key: str, default: int = 0) -> int:
    value = params.get(key)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value:
        return int(value)
    return default


def _float_param(params: Mapping[str, object], key: str, default: float) -> float:
    value = params.get(key)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        return float(value)
    return default


def _cost_config_param(raw: object) -> dict[str, object] | None:
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        mapping = cast(Mapping[object, object], raw)
        return {str(key): value for key, value in mapping.items()}
    return None


def _deserialize_cost_config(
    raw: dict[str, object] | None,
) -> CostConfig | None:
    if raw is None:
        return None
    defaults = CostConfig()
    raw_price_mode = raw.get("price_mode")
    price_mode: Literal["close", "next_open", "next_vwap"] | None = (
        cast(Literal["close", "next_open", "next_vwap"], raw_price_mode)
        if raw_price_mode in {"close", "next_open", "next_vwap"}
        else None
    )
    raw_impact_y = raw.get("impact_y")
    impact_y = (
        float(raw_impact_y)
        if isinstance(raw_impact_y, (int, float)) and not isinstance(raw_impact_y, bool)
        else None
    )
    raw_max_adv = raw.get("max_adv_participation")
    max_adv = (
        float(raw_max_adv)
        if isinstance(raw_max_adv, (int, float)) and not isinstance(raw_max_adv, bool)
        else None
    )
    return CostConfig(
        commission_rate=_get_float(raw, "commission_rate", defaults.commission_rate),
        commission_min=_get_float(raw, "commission_min", defaults.commission_min),
        stamp_duty_rate=_get_float(raw, "stamp_duty_rate", defaults.stamp_duty_rate),
        slippage_bps=_get_float(raw, "slippage_bps", defaults.slippage_bps),
        impact_model=_get_impact_model(raw, "impact_model", defaults.impact_model),
        impact_y=impact_y,
        max_adv_participation=max_adv,
        price_mode=price_mode,
    )


def _get_float(data: dict[str, object], key: str, default: float) -> float:
    val = data.get(key)
    if isinstance(val, (int, float)):
        return float(val)
    return default


def _get_impact_model(
    data: dict[str, object],
    key: str,
    default: ImpactModel,
) -> ImpactModel:
    val = data.get(key)
    if val is None:
        return default
    if isinstance(val, str):
        try:
            return ImpactModel(val)
        except ValueError:
            msg = (
                f"非法 impact_model 值: {val!r}, "
                f"合法值: {[m.value for m in ImpactModel]}"
            )
            raise ValueError(msg) from None
    return default
