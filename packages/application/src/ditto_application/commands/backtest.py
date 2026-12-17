"""
回测触发 Command — 参数校验 + 因子预编译 + RunRecord 创建.

Handler 编排: StrategyCatalogService（读策略）+ FactorBridge（预编译）
+ RunLifecycleService（创建 RunRecord）。
异步回测子进程调度由 apps API 层负责（apps 边界）。
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import cast

import orjson
from ditto_kernel.strategy import RunStatus
from ditto_strategy.alpha.parameters import (
    CandidateParameter,
    EffectiveParameter,
    ParameterBinder,
    ParameterValue,
    legacy_parameter_path,
)
from ditto_strategy.contracts import StrategyCatalogReader
from ditto_strategy.errors import StrategySpecError
from ditto_strategy.models import StrategySpecRecord
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.services.strategy_run_service import (
    StrategyRunCheckpointReaderProtocol,
)

from ditto_application.artifact_evidence import workbench_rerun_pin
from ditto_application.config import DEFAULT_INITIAL_CASH
from ditto_application.contracts import CostConfig
from ditto_application.exceptions import (
    AppBuilderError,
    AppCommandError,
    AppQueryError,
)
from ditto_application.mutation_idempotency import (
    MutationIdempotency,
    canonical_request_hash,
    find_mutation_receipt,
    mutation_event_id,
    mutation_receipt_detail,
    without_validated_mutation_receipt,
)
from ditto_application.processes.execution.factor_bridge import FactorBridge
from ditto_application.processes.execution.strategy_types import RunLifecycleService
from ditto_application.published_history import (
    BacktestPublicationCoverage,
    BacktestPublicationRequest,
)
from ditto_application.strategy_spec_deserialization import (
    deserialize_strategy_spec,
    ordinary_rebalance_frequency,
)

__all__ = [
    "BacktestRunCommand",
    "BacktestRunHandler",
    "BacktestRunResult",
    "CancelRunCommand",
    "CancelRunHandler",
    "CostConfig",
    "ResumeRunCommand",
    "ResumeRunHandler",
    "RetryRunCommand",
    "RetryRunHandler",
    "parse_candidate_parameters",
    "restore_candidate_parameter_overrides",
]


_DATA_VERSION_PATTERN = re.compile(r"(?:[a-f0-9]{64}|lake-v2:[a-z0-9_]+:gen-[0-9]+)")


def requested_data_version(value: object) -> str | None:
    """An omitted version selects the current scope; a malformed pin is rejected."""
    if value is None:
        return None
    if not isinstance(value, str) or _DATA_VERSION_PATTERN.fullmatch(value) is None:
        raise AppCommandError(
            "data_version_id must be a Lake v2 generation id "
            + "or 64-char lowercase hex digest"
        )
    return value


@dataclass(frozen=True)
class BacktestRunCommand:
    """回测触发命令."""

    strategy_id: str
    start_date: str
    end_date: str
    strategy_version: int | None = None
    initial_cash: float = DEFAULT_INITIAL_CASH
    parameter_overrides: tuple[str, ...] = ()
    cost_config: CostConfig | None = None
    allow_experimental_data: bool = False
    historical_reconstruction: bool = False
    idempotency: MutationIdempotency | None = None
    data_version_id: str | None = None
    workbench_code_version: str | None = None
    confirmed_window: tuple[date, date] | None = None

    def __post_init__(self) -> None:
        """Reject invalid pins before creating a run."""
        requested_data_version(self.data_version_id)


@dataclass(frozen=True)
class BacktestRunResult:
    """回测触发结果."""

    run_id: str
    strategy_id: str
    status: str
    strategy_version: int | None = None
    candidate_parameters: tuple[CandidateParameter, ...] = ()
    rebalance_freq: str | None = None
    cost_config: CostConfig | None = None
    data_version_id: str | None = None


def _saved_window_fields(
    command: BacktestRunCommand, coverage: BacktestPublicationCoverage | None
) -> dict[str, object]:
    if coverage is None:
        return {}
    fields: dict[str, object] = {
        "planned_trading_days": coverage.planned_trading_days,
        "warmup_sessions": coverage.warmup_sessions,
    }
    if command.confirmed_window is not None:
        fields.update(
            requested_start_date=command.start_date,
            requested_end_date=command.end_date,
            start_date=coverage.effective_start_date,
            end_date=coverage.effective_end_date,
            discarded_sessions=list(coverage.discarded_sessions),
        )
    return fields


class BacktestRunHandler:
    """
    回测触发 Command Handler — 校验→预编译→创建记录.

    Parameters
    ----------
        catalog_service: 策略目录服务（读策略 Spec）
        run_service: 策略运行生命周期服务
        factor_bridge: 因子桥接（预编译表达式）

    """

    def __init__(
        self,
        *,
        catalog_service: StrategyCatalogReader,
        run_service: RunLifecycleService,
        factor_bridge: FactorBridge,
        qualify_publication: Callable[
            [BacktestPublicationRequest], BacktestPublicationCoverage
        ]
        | None = None,
    ) -> None:
        self._qualify_publication = qualify_publication
        self._catalog_service = catalog_service
        self._run_service = run_service
        self._factor_bridge = factor_bridge

    def mark_submission_failed(self, run_id: str, error_message: str) -> None:
        """Mark a newly accepted PENDING run failed if worker dispatch fails."""
        self._run_service.mark_pending_failed(run_id, error_message)

    def handle(self, command: BacktestRunCommand) -> BacktestRunResult:
        """
        处理回测触发命令.

        Args:
            command: 回测触发命令.

        Returns:
            BacktestRunResult 包含 run_id 和状态.

        Raises:
            AppCommandError: 策略不存在、日期非法、因子编译失败.

        """
        run_id = (
            canonical_request_hash(mutation_event_id(command.idempotency))
            if command.idempotency is not None
            else uuid.uuid4().hex[:8]
        )
        replay = self._existing_submission(command, run_id)
        if replay is not None:
            return replay

        # 1. 校验日期
        self._validate_dates(command.start_date, command.end_date)

        # 2. Resolve published once, then lock the exact immutable version.
        spec_record = self._resolve_exact_published_record(command)

        # 3. 预编译因子表达式（如果策略包含 signal_expressions）
        spec_json = spec_record.spec_json
        signal_expressions = _extract_signal_expressions(spec_json)
        signal_weights = _extract_signal_weights(spec_json, command.strategy_id)

        if signal_expressions:
            # 未指定权重时，自动生成等权
            if not signal_weights:
                signal_weights = tuple(
                    1.0 / len(signal_expressions) for _ in signal_expressions
                )
            self._factor_bridge.compile_and_validate(signal_expressions, signal_weights)

        # 4. Parse the legacy wire syntax once and bind it to the exact spec.
        candidate_parameters = parse_candidate_parameters(command.parameter_overrides)
        try:
            legacy_spec = deserialize_strategy_spec(spec_record)
            binding = ParameterBinder().bind(
                legacy_spec,
                candidate_parameters=candidate_parameters,
            )
            frequency = ordinary_rebalance_frequency(
                spec_record, legacy_spec, binding.effective_parameters
            )
        except (AppBuilderError, StrategySpecError) as exc:
            raise AppCommandError(str(exc), details=exc.details) from exc

        coverage = self._qualify_new_submission(
            command, spec_record.version, candidate_parameters
        )
        data_version_id = (
            coverage.data_version_id if coverage else command.data_version_id
        )

        # 5. Persist only typed candidate/effective values and immutable identities.
        config_data: dict[str, object] = {
            "start_date": command.start_date,
            "end_date": command.end_date,
            "strategy_version": spec_record.version,
            "rebalance_freq": frequency,
            "decision_dates": list(coverage.decision_dates) if coverage else [],
            "effective_start_date": coverage.effective_start_date if coverage else None,
            "effective_end_date": coverage.effective_end_date if coverage else None,
            "initial_cash": command.initial_cash,
            "candidate_parameters": _parameter_payload(candidate_parameters),
            "effective_parameters": _parameter_payload(
                binding.effective_parameters,
            ),
            "base_spec_hash": binding.base_spec_hash,
            "spec_hash": binding.resolved_spec_hash,
            "parameter_hash": binding.parameter_hash,
            "allow_experimental_data": command.allow_experimental_data,
            "historical_reconstruction": command.historical_reconstruction,
            "universe": legacy_spec.universe,
            "workbench_code_version": command.workbench_code_version,
        }
        config_data.update(_saved_window_fields(command, coverage))
        if data_version_id is not None:
            config_data["data_version_id"] = data_version_id
        if command.cost_config is not None:
            config_data["cost_config"] = {
                "commission_rate": command.cost_config.commission_rate,
                "commission_min": command.cost_config.commission_min,
                "stamp_duty_rate": command.cost_config.stamp_duty_rate,
                "slippage_bps": command.cost_config.slippage_bps,
                "impact_model": command.cost_config.impact_model,
            }
        if command.idempotency is not None:
            config_data = mutation_receipt_detail(
                command.idempotency,
                response={
                    "run_id": run_id,
                    "strategy_id": command.strategy_id,
                    "strategy_version": spec_record.version,
                },
                detail=config_data,
            )
        config_json = orjson.dumps(config_data).decode("utf-8")

        # 6. 创建 RunRecord with the same exact catalog version.
        self._run_service.create_run(
            run_id=run_id,
            strategy_id=command.strategy_id,
            strategy_version=str(spec_record.version),
            mode="backtest",
            config_json=config_json,
        )

        # Read the durable winner, including a concurrent insert with this key.
        if command.idempotency is not None:
            replay = self._existing_submission(command, run_id)
            if replay is None:
                raise AppCommandError("Backtest submission was not persisted")
            return replay

        return BacktestRunResult(
            run_id=run_id,
            strategy_id=command.strategy_id,
            status="pending",
            strategy_version=spec_record.version,
            candidate_parameters=candidate_parameters,
            rebalance_freq=frequency,
            cost_config=command.cost_config,
            data_version_id=data_version_id,
        )

    def _qualify_new_submission(
        self,
        command: BacktestRunCommand,
        strategy_version: int,
        candidate_parameters: tuple[CandidateParameter, ...],
    ) -> BacktestPublicationCoverage | None:
        if self._qualify_publication is None:
            if command.confirmed_window is not None:
                raise AppCommandError("无法核验确认的回测区间。")
            return None
        try:
            coverage = self._qualify_publication(
                BacktestPublicationRequest(
                    strategy_id=command.strategy_id,
                    strategy_version=strategy_version,
                    data_version_id=command.data_version_id,
                    start_date=date.fromisoformat(command.start_date),
                    end_date=date.fromisoformat(command.end_date),
                    historical_reconstruction=command.historical_reconstruction,
                    allow_experimental_data=command.allow_experimental_data,
                    candidate_parameters=candidate_parameters,
                    confirmed_window=command.confirmed_window,
                )
            )
        except (AppBuilderError, AppQueryError, ValueError) as exc:
            raise AppCommandError(
                str(exc), details={"code": "BACKTEST_INPUT_REFUSED"}
            ) from exc
        if not coverage.eligible:
            raise AppCommandError(
                coverage.reason or "规范数据不满足本次回测资格。",
                details={"code": "BACKTEST_INPUT_REFUSED"},
            )
        if command.confirmed_window is not None and (
            command.confirmed_window
            != (coverage.effective_start_date, coverage.effective_end_date)
            or command.data_version_id != coverage.data_version_id
            or not coverage.discarded_sessions
        ):
            raise AppCommandError(
                "已核验窗口与用户确认的区间或版本不一致。",
                details={"code": "BACKTEST_INPUT_REFUSED"},
            )
        return coverage

    def _existing_submission(
        self, command: BacktestRunCommand, run_id: str
    ) -> BacktestRunResult | None:
        if command.idempotency is None:
            return None
        record = self._run_service.get_run(run_id)
        if record is None:
            return None
        try:
            decoded = orjson.loads(record.config_json)
        except orjson.JSONDecodeError as exc:
            raise AppCommandError("Invalid backtest submission receipt") from exc
        if not isinstance(decoded, dict):
            raise AppCommandError("Invalid backtest submission receipt")
        config = cast("dict[str, object]", decoded)
        receipt = find_mutation_receipt([config], command.idempotency)
        version = config.get("strategy_version")
        if (
            type(version) is not int
            or version <= 0
            or str(version) != record.strategy_version
            or (
                command.strategy_version is not None
                and command.strategy_version != version
            )
        ):
            raise AppCommandError("Invalid backtest submission version")
        if (
            receipt
            != {
                "run_id": run_id,
                "strategy_id": command.strategy_id,
                "strategy_version": version,
            }
            or record.strategy_id != command.strategy_id
            or record.mode != "backtest"
        ):
            raise AppCommandError("Invalid backtest submission receipt")
        frequency = config.get("rebalance_freq")
        return BacktestRunResult(
            run_id=run_id,
            rebalance_freq=frequency if isinstance(frequency, str) else None,
            strategy_id=record.strategy_id,
            status=record.status,
            strategy_version=version,
            cost_config=command.cost_config,
            data_version_id=requested_data_version(config.get("data_version_id")),
        )

    def _resolve_exact_published_record(
        self,
        command: BacktestRunCommand,
    ) -> StrategySpecRecord:
        expected_version: int | None
        if command.strategy_version is not None:
            if (
                type(command.strategy_version) is not int
                or command.strategy_version <= 0
            ):
                raise AppCommandError(
                    "strategy_version must be a positive integer",
                    details={"field": "strategy_version"},
                )
            expected_version = command.strategy_version
            exact = self._catalog_service.get_spec(
                command.strategy_id,
                expected_version,
            )
        else:
            selected = self._catalog_service.get_active_published(command.strategy_id)
            if selected is None:
                expected_version = None
                exact = None
            else:
                expected_version = selected.version
                exact = self._catalog_service.get_spec(
                    command.strategy_id,
                    expected_version,
                )
        if exact is None:
            msg = f"Strategy not found: {command.strategy_id}"
            raise AppCommandError(msg)
        if (
            exact.strategy_id != command.strategy_id
            or exact.version != expected_version
        ):
            raise AppCommandError(
                "Backtest requires one exact published strategy version",
                details={
                    "strategy_id": command.strategy_id,
                    "expected_strategy_version": expected_version,
                    "actual_strategy_version": exact.version,
                },
            )
        return exact

    @staticmethod
    def _validate_dates(start_date: str, end_date: str) -> None:
        """校验日期格式和范围."""
        try:
            start = date.fromisoformat(start_date)
        except ValueError:
            msg = f"日期格式无效: start_date='{start_date}', 期望 YYYY-MM-DD"
            raise AppCommandError(msg) from None

        try:
            end = date.fromisoformat(end_date)
        except ValueError:
            msg = f"日期格式无效: end_date='{end_date}', 期望 YYYY-MM-DD"
            raise AppCommandError(msg) from None

        if start > end:
            msg = f"日期范围无效: start_date={start_date} > end_date={end_date}"
            raise AppCommandError(msg)


def _extract_signal_expressions(
    spec_json: dict[str, object],
) -> tuple[str, ...]:
    """从 spec_json 提取 signal_expressions."""
    raw = spec_json.get("signal_expressions")
    if not isinstance(raw, list):
        return ()
    return tuple(str(item) for item in cast(list[object], raw))


def _extract_signal_weights(
    spec_json: dict[str, object],
    strategy_id: str,
) -> tuple[float, ...]:
    """从 spec_json 提取 signal_weights."""
    raw = spec_json.get("signal_weights")
    if not isinstance(raw, list):
        return ()
    weights: list[float] = []
    for index, item in enumerate(cast(list[object], raw)):
        value = str(item)
        try:
            weights.append(float(value))
        except ValueError:
            msg = (
                f"invalid signal_weights[{index}] for strategy_id={strategy_id}: "
                f"{value}"
            )
            raise AppCommandError(
                msg,
                strategy_id=strategy_id,
                field="signal_weights",
                index=index,
                value=value,
            ) from None
    return tuple(weights)


def _parameter_payload(
    parameters: tuple[CandidateParameter, ...] | tuple[EffectiveParameter, ...],
) -> list[dict[str, ParameterValue]]:
    return [
        {"path": parameter.path, "value": parameter.value} for parameter in parameters
    ]


def restore_candidate_parameter_overrides(
    config: Mapping[str, object],
) -> tuple[str, ...] | None:
    """Encode the saved typed candidates for the existing flow request wire."""
    if "candidate_parameters" not in config:
        return None
    values = config["candidate_parameters"]
    if not isinstance(values, list):
        raise AppCommandError("Invalid saved backtest candidate parameters")
    overrides: list[str] = []
    for item in cast(list[object], values):
        if not isinstance(item, dict):
            raise AppCommandError("Invalid saved backtest candidate parameter")
        fields = cast(dict[str, object], item)
        path = fields.get("path")
        if not isinstance(path, str) or not path or "value" not in fields:
            raise AppCommandError("Invalid saved backtest candidate parameter")
        overrides.append(path + "=" + orjson.dumps(fields["value"]).decode())
    return tuple(overrides)


def _require_override_strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, tuple):
        raise AppCommandError(
            "parameter_overrides must be tuple[str, ...]",
            details={"field": "parameter_overrides"},
        )
    overrides: list[str] = []
    for item in cast(tuple[object, ...], value):
        if not isinstance(item, str):
            raise AppCommandError(
                "parameter_overrides must be tuple[str, ...]",
                details={"field": "parameter_overrides"},
            )
        overrides.append(item)
    return tuple(overrides)


def parse_candidate_parameters(
    parameter_overrides: tuple[str, ...],
) -> tuple[CandidateParameter, ...]:
    """Parse the legacy ``key=value`` syntax into strict typed candidates once."""
    parameter_overrides = _require_override_strings(parameter_overrides)
    candidates: list[CandidateParameter] = []
    seen_paths: set[str] = set()
    for index, raw in enumerate(parameter_overrides):
        if "=" not in raw:
            raise AppCommandError(
                "parameter override must use key=value syntax",
                details={"field": "parameter_overrides", "index": index},
            )
        raw_name, raw_value = raw.split("=", 1)
        name = raw_name.strip()
        value_text = raw_value.strip()
        if not name or not value_text:
            raise AppCommandError(
                "parameter override key and value must be non-empty",
                details={"field": "parameter_overrides", "index": index},
            )
        path = name if name.startswith("/") else legacy_parameter_path(name)
        if path in seen_paths:
            raise AppCommandError(
                "duplicate parameter override path",
                details={
                    "field": "parameter_overrides",
                    "index": index,
                    "path": path,
                },
            )
        try:
            decoded = orjson.loads(value_text)
        except orjson.JSONDecodeError:
            if value_text in {"NaN", "Infinity", "-Infinity"}:
                raise AppCommandError(
                    "parameter override value is not a finite JSON scalar",
                    details={
                        "field": "parameter_overrides",
                        "index": index,
                        "path": path,
                    },
                ) from None
            decoded = value_text
        if decoded is None or type(decoded) not in {bool, int, float, str}:
            raise AppCommandError(
                "parameter override value must be a JSON scalar",
                details={
                    "field": "parameter_overrides",
                    "index": index,
                    "path": path,
                },
            )
        try:
            candidate = CandidateParameter(path=path, value=decoded)
        except StrategySpecError as exc:
            raise AppCommandError(str(exc), details=exc.details) from exc
        seen_paths.add(path)
        candidates.append(candidate)
    return tuple(candidates)


# ---------------------------------------------------------------------------
# Cancel / Retry Command Handlers
# ---------------------------------------------------------------------------

_CANCEL_ALLOWED = {RunStatus.PENDING, RunStatus.RUNNING}
_RETRY_ALLOWED = {RunStatus.FAILED, RunStatus.CANCELLED}
_RESUME_ALLOWED = {RunStatus.FAILED, RunStatus.CANCELLED}


@dataclass(frozen=True)
class CancelRunCommand:
    """取消运行命令."""

    run_id: str


@dataclass(frozen=True)
class RetryRunCommand:
    """重试运行命令."""

    run_id: str
    idempotency: MutationIdempotency | None = None
    workbench_code_version: str | None = None


@dataclass(frozen=True)
class ResumeRunCommand:
    """从 checkpoint 恢复运行命令."""

    run_id: str
    workbench_code_version: str | None = None


class CancelRunHandler:
    """
    取消运行 Command Handler — 检查状态 + 标记取消.

    Parameters
    ----------
        run_service: 策略运行生命周期服务

    """

    def __init__(self, *, run_service: RunLifecycleService) -> None:
        self._run_service = run_service

    def handle(self, command: CancelRunCommand) -> None:
        """
        处理取消运行命令.

        Args:
            command: 取消运行命令.

        Raises:
            ValueError: 运行不存在或状态不允许取消.

        """
        run_id = command.run_id
        record = self._run_service.get_run(run_id)
        if record is None:
            msg = f"Run not found: {run_id}"
            raise AppCommandError(msg)

        if record.status not in _CANCEL_ALLOWED:
            msg = f"Cannot cancel run in '{record.status}' status"
            raise AppCommandError(msg)

        self._run_service.mark_cancelled(run_id)

    def delete_terminal(self, run_id: str) -> bool:
        """Delete a failed or cancelled backtest run; reject active/completed runs."""
        record = self._run_service.get_run(run_id)
        if record is None:
            raise AppCommandError(f"Run not found: {run_id}")
        if record.status not in {"failed", "cancelled"}:
            raise AppCommandError(
                f"Cannot delete run in '{record.status}' status; "
                "only failed or cancelled runs can be deleted"
            )
        deleter = getattr(self._run_service, "delete_terminal_run", None)
        if not callable(deleter):
            raise AppCommandError("configured run store does not support deletion")
        return bool(deleter(run_id))


class RetryRunHandler:
    """
    重试运行 Command Handler — 检查状态 + 创建新运行.

    Parameters
    ----------
        run_service: 策略运行生命周期服务

    """

    def __init__(
        self,
        *,
        run_service: RunLifecycleService,
        artifacts: StrategyArtifactService | None = None,
    ) -> None:
        self._run_service = run_service
        self._artifacts = artifacts

    def _rerun_config(self, record: StrategyRunRecord) -> str:
        config = _load_config_json(record.config_json)
        original = (
            self._artifacts.get_artifact(f"{record.run_id}:historical_inputs")
            if self._artifacts is not None
            else None
        )
        pin = workbench_rerun_pin(record, config, original)
        if pin is None:
            raise AppCommandError(
                "Cannot rerun without a saved workbench request and fixed inputs"
            )
        config["strategy_version"], config["data_version_id"] = pin
        # A fresh run resolves the declared frequency against the same strategy.
        config.pop("rebalance_freq", None)
        return orjson.dumps(without_validated_mutation_receipt(config)).decode()

    def handle(self, command: RetryRunCommand) -> str:
        """
        处理重试运行命令.

        Args:
            command: 重试运行命令.

        Returns:
            新运行 ID.

        Raises:
            ValueError: 运行不存在或状态不允许重试.

        """
        run_id = command.run_id
        record = self._run_service.get_run(run_id)
        if record is None:
            msg = f"Run not found: {run_id}"
            raise AppCommandError(msg)

        if record.status == RunStatus.COMPLETED:
            config_json = self._rerun_config(record)
        elif record.status in _RETRY_ALLOWED:
            config_json = record.config_json
        else:
            raise AppCommandError(f"Cannot retry run in '{record.status}' status")

        new_run_id = (
            canonical_request_hash(mutation_event_id(command.idempotency))
            if command.idempotency is not None
            else uuid.uuid4().hex[:8]
        )
        expected = {"run_id": new_run_id, "parent_run_id": run_id}
        if command.idempotency is not None:
            config_json = orjson.dumps(
                mutation_receipt_detail(
                    command.idempotency,
                    response=expected,
                    detail=without_validated_mutation_receipt(
                        _load_config_json(config_json)
                    ),
                )
            ).decode()
        if command.workbench_code_version is not None:
            owned_config = _load_config_json(config_json)
            if "resume_from_run_id" in owned_config:
                _require_checkpoint_code_version(
                    owned_config, command.workbench_code_version
                )
            owned_config["workbench_code_version"] = command.workbench_code_version
            config_json = orjson.dumps(owned_config).decode()
        self._run_service.create_run(
            run_id=new_run_id,
            strategy_id=record.strategy_id,
            strategy_version=record.strategy_version,
            mode=record.mode,
            parent_run_id=run_id,
            config_json=config_json,
        )
        if command.idempotency is not None:
            child = self._run_service.get_run(new_run_id)
            if child is None or child.parent_run_id != run_id:
                raise AppCommandError("Retry request was not persisted")
            saved: object = orjson.loads(child.config_json)
            if (
                not isinstance(saved, dict)
                or find_mutation_receipt(
                    [cast("dict[str, object]", saved)], command.idempotency
                )
                != expected
            ):
                raise AppCommandError("Invalid backtest retry receipt")
        return new_run_id

    def mark_submission_failed(self, run_id: str, error_message: str) -> None:
        """Mark a pending retry run failed when background worker submission fails."""
        self._run_service.mark_pending_failed(run_id, error_message)


class ResumeRunHandler:
    """
    从 checkpoint 恢复运行 Command Handler — 检查状态 + 创建子运行.

    当前恢复命令负责把 latest checkpoint 转换为新的 child run 配置，并从
    ``resume_from`` 日期开始重新提交回测。完整账户/持仓状态恢复与 replay proof
    由后续恢复链路补齐。
    """

    def __init__(
        self,
        *,
        run_service: RunLifecycleService,
        checkpoint_reader: StrategyRunCheckpointReaderProtocol,
        workbench_only: bool = False,
    ) -> None:
        self._run_service = run_service
        self._checkpoint_reader = checkpoint_reader
        self._workbench_only = workbench_only

    def handle(self, command: ResumeRunCommand) -> str:
        """
        处理 checkpoint 恢复命令.

        Args:
            command: checkpoint 恢复命令.

        Returns:
            新运行 ID.

        Raises:
            AppCommandError: 运行不存在、状态不允许恢复或无可恢复 checkpoint.

        """
        run_id = command.run_id
        record = self._run_service.get_run(run_id)
        if record is None:
            msg = f"Run not found: {run_id}"
            raise AppCommandError(msg)

        if record.status not in _RESUME_ALLOWED:
            msg = f"Cannot resume run in '{record.status}' status"
            raise AppCommandError(msg)

        checkpoint = self._checkpoint_reader.get_latest_checkpoint(run_id)
        if checkpoint is None or not checkpoint.can_resume:
            msg = f"No resumable checkpoint for run: {run_id}"
            raise AppCommandError(msg)

        config_data = _load_config_json(record.config_json)
        if self._workbench_only and "data_catalog_identities" in config_data:
            raise AppCommandError("Cannot resume without a saved workbench request")
        _require_checkpoint_code_version(config_data, command.workbench_code_version)
        config_data["start_date"] = checkpoint.resume_from
        config_data.pop("decision_dates", None)
        config_data.pop("effective_start_date", None)
        config_data.pop("effective_end_date", None)
        config_data.pop("planned_trading_days", None)
        config_data["resume_from_run_id"] = run_id
        config_data["resume_checkpoint_trade_date"] = checkpoint.completed_trade_date
        config_data["resume_checkpoint_completed_days"] = checkpoint.completed_days
        config_data["resume_checkpoint_total_days"] = checkpoint.total_days
        config_data["resume_checkpoint_nav"] = checkpoint.nav
        config_data["resume_checkpoint_order_count"] = checkpoint.order_count
        config_data["resume_checkpoint_fill_count"] = checkpoint.fill_count
        state = {
            "resume_account_state_json": checkpoint.account_state_json,
            "resume_account_state_hash": checkpoint.account_state_hash,
            "resume_settlement_state_json": checkpoint.settlement_state_json,
            "resume_settlement_state_hash": checkpoint.settlement_state_hash,
            "resume_runtime_state_json": checkpoint.runtime_state_json,
            "resume_runtime_state_hash": checkpoint.runtime_state_hash,
        }
        config_data.update({key: value for key, value in state.items() if value})
        config_json = orjson.dumps(config_data).decode("utf-8")

        new_run_id = uuid.uuid4().hex[:8]
        self._run_service.create_run(
            run_id=new_run_id,
            strategy_id=record.strategy_id,
            strategy_version=record.strategy_version,
            mode=record.mode,
            parent_run_id=run_id,
            config_json=config_json,
        )
        return new_run_id

    def mark_submission_failed(self, run_id: str, error_message: str) -> None:
        """Mark a pending resumed run failed when background worker submission fails."""
        self._run_service.mark_pending_failed(run_id, error_message)


def _require_checkpoint_code_version(
    config: dict[str, object], code_version: str | None
) -> None:
    if (
        code_version is not None
        and config.get("workbench_code_version") != code_version
    ):
        raise AppCommandError(
            "Checkpoint code identity differs. Use the original build."
        )


def _load_config_json(config_json: str) -> dict[str, object]:
    """Load run config JSON as a mutable dict."""
    if not config_json:
        return {}
    raw = orjson.loads(config_json)
    if not isinstance(raw, dict):
        msg = "Run config_json must be an object"
        raise AppCommandError(msg)
    raw_dict = cast(dict[object, object], raw)
    return {str(key): value for key, value in raw_dict.items()}
