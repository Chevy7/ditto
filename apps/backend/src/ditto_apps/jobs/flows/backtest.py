"""
本地异步回测执行服务 — 基于 metadata.sqlite 持久状态与有界子进程隔离.

通过有界子进程池与进程级文件锁执行工作台回测，委托 BacktestService 管理状态机
PENDING→RUNNING→COMPLETED/FAILED，并在 API 启动期原子恢复中断运行。
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from functools import partial
from hashlib import sha256
from typing import Literal, cast

from ditto_application.commands.backtest import (
    CostConfig,
    parse_candidate_parameters,
    requested_data_version,
    restore_candidate_parameter_overrides,
)
from ditto_application.config import DEFAULT_INITIAL_CASH
from ditto_application.exceptions import AppError, AppProcessError
from ditto_application.processes.execution.backtest_audit import REPORT_WRITE_FAILURE
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
    BacktestServiceOptions,
    FillMode,
)
from ditto_application.processes.execution.fee_override import (
    build_fee_model,
    build_slippage_model,
)
from ditto_application.queries.artifact_utils import compute_total_return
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
from ditto_apps.jobs.flows.backtest_attempt import (
    claim_workbench_job,
)
from ditto_apps.jobs.subprocess_executor import get_subprocess_executor
from ditto_apps.registry.contexts.bundle import StrategyBundle
from ditto_apps.registry.contexts.strategy import (
    create_strategy_bundle,
    unfinished_workbench_backtests,
)


@dataclass(frozen=True)
class BacktestFlowRequest:
    """Serializable request for one backend backtest job flow."""

    run_id: str
    strategy_id: str
    start_date: str
    end_date: str
    strategy_version: int = 0
    initial_cash: float = DEFAULT_INITIAL_CASH
    parameter_overrides: tuple[str, ...] = ()
    rebalance_freq: str | None = None
    cost_config: dict[str, object] | None = None
    participation_rate: float = 0.05
    fill_mode: FillMode = "partial"
    allow_experimental_data: bool = False
    historical_reconstruction: bool = False
    data_version_id: str | None = None
    parent_run_id: str = ""
    resume_from_run_id: str = ""
    resume_checkpoint_trade_date: str = ""
    resume_checkpoint_completed_days: int = 0
    resume_checkpoint_total_days: int = 0
    resume_checkpoint_nav: float = 0.0
    resume_checkpoint_order_count: int = 0
    resume_checkpoint_fill_count: int = 0
    resume_account_state_json: str = ""
    resume_account_state_hash: str = ""
    resume_settlement_state_json: str = ""
    resume_settlement_state_hash: str = ""
    resume_runtime_state_json: str = ""
    resume_runtime_state_hash: str = ""

    @classmethod
    def from_mapping(cls, params: Mapping[str, object]) -> BacktestFlowRequest:
        """Build a request from API/job wire parameters."""
        return cls(
            run_id=_required_str(params, "run_id"),
            strategy_id=_required_str(params, "strategy_id"),
            strategy_version=_int_param(params, "strategy_version"),
            start_date=_required_str(params, "start_date"),
            end_date=_required_str(params, "end_date"),
            initial_cash=_float_param(params, "initial_cash", DEFAULT_INITIAL_CASH),
            parameter_overrides=_tuple_str_param(params.get("parameter_overrides")),
            rebalance_freq=_str_param(params, "rebalance_freq") or None,
            cost_config=_cost_config_param(params.get("cost_config")),
            participation_rate=_float_param(params, "participation_rate", 0.05),
            fill_mode=cast(
                FillMode,
                _str_param(params, "fill_mode", "partial"),
            ),
            allow_experimental_data=_bool_param(
                params,
                "allow_experimental_data",
                False,
            ),
            data_version_id=requested_data_version(params.get("data_version_id")),
            historical_reconstruction=_bool_param(
                params, "historical_reconstruction", False
            ),
            parent_run_id=_str_param(params, "parent_run_id"),
            resume_from_run_id=_str_param(params, "resume_from_run_id"),
            resume_checkpoint_trade_date=_str_param(
                params,
                "resume_checkpoint_trade_date",
            ),
            resume_checkpoint_completed_days=_int_param(
                params,
                "resume_checkpoint_completed_days",
            ),
            resume_checkpoint_total_days=_int_param(
                params,
                "resume_checkpoint_total_days",
            ),
            resume_checkpoint_nav=_float_param(
                params,
                "resume_checkpoint_nav",
                0.0,
            ),
            resume_checkpoint_order_count=_int_param(
                params,
                "resume_checkpoint_order_count",
            ),
            resume_checkpoint_fill_count=_int_param(
                params,
                "resume_checkpoint_fill_count",
            ),
            resume_account_state_json=_str_param(params, "resume_account_state_json"),
            resume_account_state_hash=_str_param(params, "resume_account_state_hash"),
            resume_settlement_state_json=_str_param(
                params,
                "resume_settlement_state_json",
            ),
            resume_settlement_state_hash=_str_param(
                params,
                "resume_settlement_state_hash",
            ),
            resume_runtime_state_json=_str_param(params, "resume_runtime_state_json"),
            resume_runtime_state_hash=_str_param(params, "resume_runtime_state_hash"),
        )


BacktestFlowInput = BacktestFlowRequest | Mapping[str, object] | None


def _status_str(status: RunStatus) -> str:
    """RunStatus → str，供 writer.update_status 等接受 str 的接口使用."""
    return status.value


def run_backtest_flow(
    request: BacktestFlowInput = None,
    **wire_params: object,
) -> dict[str, object]:
    """
    本地执行回测请求.

    BacktestService 内部管理状态机: PENDING → RUNNING → COMPLETED / FAILED.
    run_service 通过 BacktestServiceOptions 传递给 BacktestService。

    Args:
        request: typed flow request or mapping of wire parameters.
        wire_params: legacy keyword wire parameters kept for API/backward compatibility.

    Returns:
        包含 run_id, status, total_return 的结果字典.

    """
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
                strategy_version=int(record.strategy_version),
            )
            overrides = restore_candidate_parameter_overrides(saved)
            if overrides is not None:
                saved["parameter_overrides"] = overrides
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
    fee_model = build_fee_model(cost_cfg) if cost_cfg is not None else None
    slippage_model = build_slippage_model(cost_cfg) if cost_cfg is not None else None

    config = BacktestCatalogRequestConfig(
        historical_reconstruction=flow_request.historical_reconstruction,
        data_catalog_identities=(f"canonical:{flow_request.data_version_id}",)
        if flow_request.data_version_id is not None
        else (),
        strategy_id=flow_request.strategy_id,
        strategy_version=(
            str(flow_request.strategy_version)
            if flow_request.strategy_version > 0
            else ""
        ),
        run_id=flow_request.run_id,
        code_version=os.getenv("DITTO_GIT_SHA", ""),
        start_date=flow_request.start_date,
        end_date=flow_request.end_date,
        initial_cash=flow_request.initial_cash,
        candidate_parameters=parse_candidate_parameters(
            flow_request.parameter_overrides
        ),
        expected_rebalance_freq=flow_request.rebalance_freq,
        parent_run_id=flow_request.parent_run_id,
        participation_rate=flow_request.participation_rate,
        fill_mode=flow_request.fill_mode,
        price_mode=cost_cfg.price_mode if cost_cfg is not None else "close",
        max_adv_participation=(
            cost_cfg.max_adv_participation if cost_cfg is not None else 0.0
        ),
        resume_from_run_id=flow_request.resume_from_run_id,
        resume_checkpoint_trade_date=flow_request.resume_checkpoint_trade_date,
        resume_checkpoint_completed_days=flow_request.resume_checkpoint_completed_days,
        resume_checkpoint_total_days=flow_request.resume_checkpoint_total_days,
        resume_checkpoint_nav=flow_request.resume_checkpoint_nav,
        resume_checkpoint_order_count=flow_request.resume_checkpoint_order_count,
        resume_checkpoint_fill_count=flow_request.resume_checkpoint_fill_count,
        resume_account_state_json=flow_request.resume_account_state_json,
        resume_account_state_hash=flow_request.resume_account_state_hash,
        resume_settlement_state_json=flow_request.resume_settlement_state_json,
        resume_settlement_state_hash=flow_request.resume_settlement_state_hash,
        resume_runtime_state_json=flow_request.resume_runtime_state_json,
        resume_runtime_state_hash=flow_request.resume_runtime_state_hash,
    )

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
    replay_frozen_inputs = False
    if workbench:
        replay_frozen_inputs = claim_workbench_job(
            bundle,
            config,
            request=request_bytes,
            matches_saved_request=partial(_matches_saved_request, flow_request),
        )

    try:
        options = BacktestServiceOptions(
            run_service=bundle.run_service,
            fee_model=fee_model,
            slippage_model=slippage_model,
            allow_experimental_data=flow_request.allow_experimental_data,
            report_request_hash=request_hash,
            replay_frozen_inputs=replay_frozen_inputs,
        )

        report = bundle.strategy_facade.run_backtest_from_catalog(
            config=config,
            options=options,
        )

        total_return = compute_total_return(
            initial_cash=report.initial_cash,
            final_nav=report.final_nav,
        )

        # 从 RunRecord 读取实际状态（service 内部可能已标记 cancelled）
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
        if (overrides := restore_candidate_parameter_overrides(saved)) is not None:
            saved["parameter_overrides"] = overrides
        return _claim_request_identity(saved) == _claim_request_identity(
            asdict(request)
        )
    except (AppError, KeyError, TypeError, ValueError):
        return False


def _claim_request_identity(params: Mapping[str, object]) -> bytes:
    request = BacktestFlowRequest.from_mapping(params)
    fields = asdict(request)
    fields["parameter_overrides"] = sorted(
        parse_candidate_parameters(request.parameter_overrides),
        key=lambda item: item.path,
    )
    fields["cost_config"] = _deserialize_cost_config(request.cost_config)
    return json_dumps_bytes(fields, sort_keys=True)


def _normalize_flow_request(
    request: BacktestFlowInput,
    wire_params: Mapping[str, object],
) -> BacktestFlowRequest:
    """Normalize typed and legacy API wire inputs into one request."""
    if isinstance(request, BacktestFlowRequest):
        if wire_params:
            msg = "BacktestFlowRequest cannot be combined with keyword wire params"
            raise ValueError(msg)
        return request
    if request is None:
        return BacktestFlowRequest.from_mapping(wire_params)
    merged: dict[str, object] = dict(request)
    merged.update(wire_params)
    return BacktestFlowRequest.from_mapping(merged)


def _required_str(params: Mapping[str, object], key: str) -> str:
    """Read a required string flow parameter."""
    value = params[key]
    if value is None:
        msg = f"Missing required backtest flow parameter: {key}"
        raise ValueError(msg)
    return str(value)


def _str_param(params: Mapping[str, object], key: str, default: str = "") -> str:
    """Read an optional string flow parameter."""
    value = params.get(key)
    if value is None:
        return default
    return str(value)


def _int_param(params: Mapping[str, object], key: str, default: int = 0) -> int:
    """Read an optional integer flow parameter."""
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
    """Read an optional float flow parameter."""
    value = params.get(key)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        return float(value)
    return default


def _bool_param(params: Mapping[str, object], key: str, default: bool) -> bool:
    """Read an optional bool flow parameter."""
    value = params.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in {"1", "true", "yes", "y"}
    return default


def _tuple_str_param(raw: object) -> tuple[str, ...]:
    """Read parameter overrides from wire input."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, tuple):
        tuple_items = cast(tuple[object, ...], raw)
        return tuple(str(item) for item in tuple_items)
    if isinstance(raw, list):
        list_items = cast(list[object], raw)
        return tuple(str(item) for item in list_items)
    return ()


def _cost_config_param(raw: object) -> dict[str, object] | None:
    """Read serialized cost config from wire input."""
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        mapping = cast(Mapping[object, object], raw)
        return {str(key): value for key, value in mapping.items()}
    return None


def _deserialize_cost_config(
    raw: dict[str, object] | None,
) -> CostConfig | None:
    """将 dict 反序列化为 CostConfig dataclass."""
    if raw is None:
        return None
    defaults = CostConfig()
    raw_price_mode = raw.get("price_mode")
    price_mode: Literal["close", "next_open", "next_vwap"] = (
        cast(Literal["close", "next_open", "next_vwap"], raw_price_mode)
        if raw_price_mode in {"close", "next_open", "next_vwap"}
        else defaults.price_mode
    )
    return CostConfig(
        commission_rate=_get_float(raw, "commission_rate", defaults.commission_rate),
        commission_min=_get_float(raw, "commission_min", defaults.commission_min),
        stamp_duty_rate=_get_float(raw, "stamp_duty_rate", defaults.stamp_duty_rate),
        slippage_bps=_get_float(raw, "slippage_bps", defaults.slippage_bps),
        impact_model=_get_impact_model(raw, "impact_model", defaults.impact_model),
        impact_y=_get_float(raw, "impact_y", defaults.impact_y),
        max_adv_participation=_get_float(
            raw, "max_adv_participation", defaults.max_adv_participation
        ),
        price_mode=price_mode,
    )


def _get_float(data: dict[str, object], key: str, default: float) -> float:
    """从 dict 安全提取 float 值."""
    val = data.get(key)
    if isinstance(val, (int, float)):
        return float(val)
    return default


def _get_impact_model(
    data: dict[str, object],
    key: str,
    default: ImpactModel,
) -> ImpactModel:
    """
    从 dict 安全提取 impact_model 值.

    Raises:
        ValueError: 值不为空且不是合法值时抛出.

    """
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
