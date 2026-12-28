"""
Single-track 5-block async backtest execution flow.

Executes workbench backtests inside the bounded subprocess pool with OS file
locks, delegating execution to unified ``run_strategy_track2`` over
``workstation.sqlite``'s 5-block ``StrategySpecStorePort``.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from datetime import date
from functools import partial
from hashlib import sha256
from typing import Literal, cast

from ditto_application.commands.backtest import (
    BacktestRunHandler,
    CostConfig,
    idempotent_run_id,
)
from ditto_application.config import DEFAULT_INITIAL_CASH
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppError,
    AppErrorCategory,
    AppProcessError,
)
from ditto_application.processes.execution.backtest_audit import REPORT_WRITE_FAILURE
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
)
from ditto_application.processes.strategy.inputs import FullBacktestRequest
from ditto_application.processes.strategy.rerun import SavedRerun
from ditto_application.processes.strategy.spec_resolution import (
    resolve_backtest_clock_cutoff,
    resolve_strategy_spec,
)
from ditto_application.processes.strategy.track2_reference import AcceptedBacktestInputs
from ditto_application.processes.strategy.track2_runner import (
    Track2RunOutput,
    Track2RunRequest,
    run_strategy_track2,
)
from ditto_application.processes.strategy.validation_report import validation_record
from ditto_application.queries.artifact_readers import compute_total_return
from ditto_application.runtime.mutation_idempotency import MutationIdempotency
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
    expected_generation: int | None = None
    expected_input_digest: str | None = None
    accepted_inputs: AcceptedBacktestInputs | None = None
    studio_validation: bool = False

    def report_request_bytes(self) -> bytes:
        """Preserve report recovery keys for requests predating the optional flags."""
        fields = asdict(self)
        if self.accepted_inputs is None:
            fields.pop("accepted_inputs")
        if not self.studio_validation:
            fields.pop("studio_validation")
        if self.expected_generation is None:
            fields.pop("expected_generation")
            fields.pop("expected_input_digest")
        return json_dumps_bytes(fields, sort_keys=True)

    @classmethod
    def from_mapping(cls, params: Mapping[str, object]) -> BacktestFlowRequest:
        """Build a typed flow request from saved config_json or wire parameters."""
        return cls.from_verified_inputs(params, SavedRerun.parse(params))

    @classmethod
    def from_verified_inputs(
        cls, params: Mapping[str, object], replay: SavedRerun | None
    ) -> BacktestFlowRequest:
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
        if params.get("workbench_code_version") is not None:
            start = params.get("start_date")
            requested = params.get("requested_end_date")
            if (
                raw_phase not in ("PRE_OPEN", "POST_CLOSE")
                or not isinstance(start, str)
                or not isinstance(requested, str)
                or (raw_as_of is not None and not isinstance(raw_as_of, str))
            ):
                raise AppProcessError("受理时的回测日期或时相无效。")
            _, _, _, cutoff = BacktestRunHandler.validate_dates(
                start, requested, as_of_date=raw_as_of, phase=phase
            )
            if params.get("end_date") != cutoff.isoformat():
                raise AppProcessError("受理时的有效截止日与回测时钟不符。")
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
        studio = params.get("studio_validation", False)
        if not isinstance(studio, bool):
            raise ValueError("Invalid studio_validation")
        return cls(
            accepted_inputs=(
                AcceptedBacktestInputs.parse(params["accepted_inputs"])
                if "accepted_inputs" in params
                else None
            ),
            expected_generation=replay.generation if replay else None,
            expected_input_digest=replay.digest if replay else None,
            studio_validation=studio,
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


# The process pool bounds execution but its submission queue is unbounded.
# Keep one waiting job per worker. Duplicate requests already have a durable
# run_id; they share the original dispatch without occupying another slot.
_admission = threading.Condition()
_dispatched: dict[str, Literal["submitted", "settling"]] = {}
_deleting: set[str] = set()
_submitting: set[str] = set()


def _settling(run_id: str) -> AppCommandError:
    return AppCommandError(
        "正在核对回测状态。请稍后用原请求重试",
        category=AppErrorCategory.UNAVAILABLE,
        error_code="BACKTEST_WORKER_SETTLING",
        details={"run_id": run_id},
    )


@contextmanager
def workbench_submission(identity: MutationIdempotency | None) -> Generator[None]:
    """Keep a replay from reopening a job before a refusal is durable."""
    if identity is None:
        yield
        return
    run_id = idempotent_run_id(identity)
    with _admission:
        if run_id in _submitting or run_id in _deleting:
            raise _settling(run_id)
        _submitting.add(run_id)
    try:
        yield
    finally:
        with _admission:
            _submitting.remove(run_id)
            _admission.notify_all()


def delete_workbench_run(run_id: str, delete_terminal: Callable[[str], bool]) -> bool:
    """Keep the idempotent receipt until the last worker callback releases it."""
    with _admission:
        if run_id in _dispatched or run_id in _deleting or run_id in _submitting:
            raise AppConflictError(
                "回测仍在执行或收尾。请稍后核对状态再删除。",
                error_code="BACKTEST_RUN_STATE_CONFLICT",
                details={"run_id": run_id},
            )
        _deleting.add(run_id)
    try:
        # No global admission lock during SQLite I/O.
        return delete_terminal(run_id)
    finally:
        with _admission:
            _deleting.remove(run_id)
            _admission.notify_all()


def _release_workbench_slot(run_id: str) -> None:
    with _admission:
        _dispatched.pop(run_id, None)
        _admission.notify_all()


def _reconcile_lost_worker(run_id: str, reason: str) -> None:
    """Only a released OS lock proves a failed future has no live run owner."""
    try:
        with _locked_workbench(run_id) as bundle:
            if bundle is None or bundle.run_service is None:
                return
            runs = bundle.run_service
            current = runs.get_run(run_id)
            if current is None:
                return
            if current.status == RunStatus.PENDING:
                runs.mark_pending_failed(
                    run_id, f"Failed to submit backtest worker: {reason}"
                )
            elif current.status == RunStatus.RUNNING:
                # Installed files remain recoverable after a worker died before
                # the matching durable status was committed.
                prefix = (
                    f"{REPORT_WRITE_FAILURE}: "
                    if current.current_step == "publishing_report"
                    else ""
                )
                runs.mark_failed(run_id, f"{prefix}Backtest worker stopped: {reason}")
    except Exception:
        logger.exception("Could not reconcile interrupted backtest", run_id=run_id)


def _settle_interrupted_job(run_id: str, failure: str) -> None:
    # The failure can be visible in SQLite before this callback drops its
    # slot. A retry can no longer share that worker once settlement starts.
    with _admission:
        _dispatched[run_id] = "settling"
    try:
        _reconcile_lost_worker(run_id, failure)
    finally:
        _release_workbench_slot(run_id)


def _workbench_finished(run_id: str, done: Future[None]) -> None:
    if done.cancelled():
        failure = "CancelledError"
    elif (error := done.exception()) is not None:
        failure = type(error).__name__
    else:
        _release_workbench_slot(run_id)
        return
    # A broken process pool invokes callbacks under its internal shutdown
    # lock. Reconcile on a separate thread, still charged to this slot.
    threading.Thread(
        target=_settle_interrupted_job,
        args=(run_id, failure),
        name="backtest-worker-reconcile",
    ).start()


def submit_workbench_backtest(
    run_id: str,
    *,
    request_id: str | None = None,
    recovery_stop: threading.Event | None = None,
) -> bool:
    """Bound outstanding work across POST, retry and startup recovery."""
    executor = get_subprocess_executor()
    limit = executor.max_workers * 2
    with _admission:
        while True:
            if recovery_stop is None and (
                _dispatched.get(run_id) == "settling" or run_id in _deleting
            ):
                raise _settling(run_id)
            if run_id in _dispatched or (
                recovery_stop is not None and recovery_stop.is_set()
            ):
                return False
            if recovery_stop is not None and run_id in _submitting:
                _admission.wait(timeout=0.25)
                continue
            if run_id not in _deleting and len(_dispatched) < limit:
                _dispatched[run_id] = "submitted"
                break
            if recovery_stop is None:
                raise AppCommandError(
                    "回测队列已满。待已有运行结束后用原请求重试",
                    category=AppErrorCategory.UNAVAILABLE,
                    error_code="BACKTEST_QUEUE_FULL",
                    details={"run_id": run_id, "capacity": limit},
                )
            _admission.wait(timeout=0.25)
    try:
        job = executor.submit(
            execute_workbench_backtest,
            run_id,
            request_id=request_id,
            in_subprocess=True,
            recovering=recovery_stop is not None,
        )
    except BaseException as exc:
        if recovery_stop is not None:
            _settle_interrupted_job(run_id, type(exc).__name__)
        else:
            _release_workbench_slot(run_id)
        raise
    job.add_done_callback(partial(_workbench_finished, run_id))
    return True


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
    recovery_stop = stop_event or threading.Event()
    for run_id in unfinished:
        if stop_event is not None and stop_event.is_set():
            break
        if use_subprocess:
            try:
                if not submit_workbench_backtest(run_id, recovery_stop=recovery_stop):
                    continue
            except Exception:
                logger.exception("Could not submit recovered backtest", run_id=run_id)
                continue
        else:
            execute_workbench_backtest(run_id, in_subprocess=False, recovering=True)
        dispatched.append(run_id)
    return dispatched


@contextmanager
def _locked_workbench(run_id: str) -> Generator[StrategyBundle | None]:
    """Acquire the same nonblocking, process-wide run lock for work and recovery."""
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
            yield None
            return
        yield bundle


def _run_workbench_backtest_body(run_id: str, *, recovering: bool) -> None:
    """Load and validate the saved request only after claiming its process lock."""
    with _locked_workbench(run_id) as bundle:
        if bundle is None or bundle.run_service is None:
            return
        runs = bundle.run_service
        record = runs.get_run(run_id)
        if record is None or not (
            record.status in (RunStatus.PENDING, RunStatus.RUNNING)
            or (
                record.status == RunStatus.FAILED
                and record.error_message.startswith(REPORT_WRITE_FAILURE)
            )
        ):
            return
        try:
            raw: object = json_loads(record.config_json)
        except ValueError:
            raw = None
        if not isinstance(raw, dict):
            runs.mark_failed(run_id, "Invalid saved workbench request")
            return
        saved = cast(dict[str, object], raw)
        code_version = saved.get("workbench_code_version")
        # A damaged version must not erase ownership of a queued or claimed run.
        # Synchronous jobs have neither a workbench version nor an admission receipt.
        if not isinstance(code_version, str) and saved.keys().isdisjoint(
            ("accepted_inputs", "submission_digest", "child_request_digest")
        ):
            return
        if (
            not isinstance(code_version, str)
            or (
                code_version == ""
                and (recovering or record.status != RunStatus.PENDING)
            )
            or code_version != os.getenv("DITTO_GIT_SHA", "")
        ):
            runs.mark_failed(
                run_id, f"Workbench backtest requires original code for {run_id}"
            )
            return
        try:
            replay = SavedRerun.parse(saved, record)
            if replay is not None:
                replay.verify_source(runs.get_run(replay.source_id), record)
            saved.update(
                run_id=record.run_id,
                strategy_id=record.strategy_id,
                parent_run_id=record.parent_run_id,
                strategy_version=(
                    int(record.strategy_version) if record.strategy_version else 0
                ),
            )
            request = BacktestFlowRequest.from_verified_inputs(saved, replay)
            _execute_backtest(
                request,
                bundle,
                workbench=True,
                replay=replay,
            )
        except Exception as exc:
            runs.mark_failed(
                run_id, str(exc) if isinstance(exc, AppError) else type(exc).__name__
            )
            raise


def execute_workbench_backtest(
    run_id: str,
    *,
    request_id: str | None = None,
    in_subprocess: bool = True,
    recovering: bool = False,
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
                _run_workbench_backtest_body(run_id, recovering=recovering)
            except Exception:
                logger.exception(
                    "Workbench backtest execution failed",
                    event="workbench_backtest_failed",
                    run_id=run_id,
                )
                if in_subprocess:
                    raise
    finally:
        if worker_logging_configured:
            logger.complete()


def _execute_backtest(
    flow_request: BacktestFlowRequest,
    bundle: StrategyBundle,
    *,
    workbench: bool = False,
    replay: SavedRerun | None = None,
) -> dict[str, object]:
    request_bytes = flow_request.report_request_bytes()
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
        if replay is None and flow_request.accepted_inputs is None:
            raise AppProcessError("无法核实受理时的回测输入。请重新提交。")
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
        if flow_request.expected_generation is not None:
            parent = run_svc.get_run(replay.source_id) if run_svc and replay else None
            if (
                bundle.reruns is None
                or replay is None
                or parent is None
                or parent.strategy_id != flow_request.strategy_id
            ):
                raise AppProcessError("原运行输入无法复核。已停止执行。")
            checked_digest = bundle.reruns.check_dispatch(parent, replay, code_version)
            if checked_digest != flow_request.expected_input_digest:
                raise AppProcessError("排队期间输入发生变化。请重新核对。")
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

        def studio_result(
            finish_track2: Callable[[], Track2RunOutput], generation: int
        ) -> dict[str, object]:
            if bundle.strategy_service is None:
                raise AppCommandError("工作室终验服务不可用。")
            validation = bundle.strategy_service.complete_validation(
                spec,
                FullBacktestRequest(
                    start_date=start_d,
                    end_date=end_d,
                    as_of_date=as_of_d,
                    phase=flow_request.phase,
                    strategy_version=spec.version,
                    expected_spec_hash=spec.spec_hash,
                    initial_cash=flow_request.initial_cash,
                ),
                generation=generation,
                finish_track2=finish_track2,
            )
            return validation_record(validation)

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
                expected_generation=flow_request.expected_generation,
                expected_input_digest=flow_request.expected_input_digest,
                accepted_inputs=flow_request.accepted_inputs,
                replay_frozen_inputs=replay_frozen_inputs,
            ),
            lake_market=bundle.lake_market,
            dual_speed=bundle.dual_speed,
            backtest_services=bundle.backtest_services,
            studio_result=studio_result if flow_request.studio_validation else None,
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
        return _claim_request_identity(
            BacktestFlowRequest.from_mapping(saved)
        ) == _claim_request_identity(request)
    except (AppError, KeyError, TypeError, ValueError):
        return False


def _claim_request_identity(request: BacktestFlowRequest) -> bytes:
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
    value = params.get(key)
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
