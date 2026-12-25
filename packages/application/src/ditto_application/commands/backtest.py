"""
Single-track 5-block backtest trigger, cancel, and retry commands.

Binds ``POST /api/v1/backtests/runs`` directly to ``workstation.sqlite``'s
authoritative 5-block ``StrategySpecStorePort`` and unified Track 2 execution.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, cast

from ditto_kernel.strategy import RunStatus
from ditto_platform.foundation import json_dumps
from ditto_strategy.alpha.parameters import canonical_parameter_hash
from ditto_strategy.runs.artifact_evidence import (
    is_track2_rerun_pinned,
    workbench_rerun_pin,
)
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.specs.store import (
    StrategySpecStorePort,
    serialize_strategy_spec,
)

from ditto_application.config import DEFAULT_INITIAL_CASH
from ditto_application.contracts.core import CostConfig
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppFieldError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.execution.strategy_types import RunLifecycleService
from ditto_application.processes.strategy.spec_resolution import (
    canonical_spec_hex64,
    precompile_strategy_spec_alpha,
    resolve_backtest_clock_cutoff,
    resolve_strategy_spec,
)
from ditto_application.runtime.mutation_idempotency import (
    MutationIdempotency,
    canonical_request_hash,
    find_mutation_receipt,
    mutation_event_id,
    mutation_receipt_detail,
    without_validated_mutation_receipt,
)

__all__ = [
    "BacktestRunCommand",
    "BacktestRunHandler",
    "BacktestRunResult",
    "CancelRunCommand",
    "CancelRunHandler",
    "CostConfig",
    "RetryRunCommand",
    "RetryRunHandler",
]

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WORKER_SUBMIT_FAILURE_PREFIX = "Failed to submit backtest worker:"


@dataclass(frozen=True)
class BacktestRunCommand:
    """Single-track 5-block async backtest trigger command."""

    strategy_id: str
    start_date: str
    end_date: str
    strategy_version: int | None = None
    as_of_date: str | None = None
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    initial_cash: float = DEFAULT_INITIAL_CASH
    cost_config: CostConfig | None = None
    idempotency: MutationIdempotency | None = None
    workbench_code_version: str | None = None
    parent_run_id: str | None = None
    rerun_mode: Literal["reproduce", "modified_rerun"] | None = None
    input_diff: dict[str, object] | None = None


@dataclass(frozen=True)
class BacktestRunResult:
    """Async backtest submission receipt."""

    run_id: str
    strategy_id: str
    status: str
    strategy_version: int | None = None
    rebalance_freq: str | None = None
    cost_config: CostConfig | None = None


class BacktestRunHandler:
    """Validate 5-block StrategySpec + factor AST, then persist backtest_run."""

    def __init__(
        self,
        *,
        strategy_store: StrategySpecStorePort,
        run_service: RunLifecycleService,
    ) -> None:
        self._strategy_store = strategy_store
        self._run_service = run_service

    def mark_submission_failed(self, run_id: str, error_message: str) -> None:
        """Mark a newly accepted PENDING run failed if worker dispatch fails."""
        self._run_service.mark_pending_failed(run_id, error_message)

    def handle(self, command: BacktestRunCommand) -> BacktestRunResult:
        """Validate submission, resolve 5-block spec, and persist backtest_run."""
        run_id = (
            canonical_request_hash(mutation_event_id(command.idempotency))
            if command.idempotency is not None
            else uuid.uuid4().hex[:8]
        )
        replay = self._existing_submission(command, run_id)
        if replay is not None:
            return replay

        start_d, end_d, as_of_d, cutoff = self._validate_dates(
            command.start_date,
            command.end_date,
            as_of_date=command.as_of_date,
            phase=command.phase,
        )
        if command.initial_cash <= 0.0:
            raise AppValidationError(
                "initial_cash must be positive",
                error_code="INVALID_INITIAL_CASH",
                field_errors=(
                    AppFieldError(
                        pointer="/initial_cash",
                        code="INVALID_INITIAL_CASH",
                        detail="initial_cash must be strictly positive",
                    ),
                ),
            )

        spec = resolve_strategy_spec(
            self._strategy_store,
            strategy_id=command.strategy_id,
            strategy_version=command.strategy_version,
        )
        precompile_strategy_spec_alpha(spec)

        canonical_hex = canonical_spec_hex64(spec.spec_hash)
        param_hash = canonical_parameter_hash(())
        eff_price_mode = (
            command.cost_config.price_mode
            if (
                command.cost_config is not None
                and command.cost_config.price_mode is not None
            )
            else spec.execution.price_mode
        )
        config_data: dict[str, object] = {
            "start_date": start_d.isoformat(),
            "end_date": cutoff.isoformat(),
            "requested_end_date": end_d.isoformat(),
            "as_of_date": as_of_d.isoformat() if as_of_d is not None else None,
            "phase": command.phase,
            "initial_cash": command.initial_cash,
            "strategy_version": spec.version,
            "strategy_name": spec.name,
            "base_spec_hash": canonical_hex,
            "spec_hash": canonical_hex,
            "verified_spec_hash": spec.spec_hash,
            "strategy_spec_json": serialize_strategy_spec(spec),
            "parameter_hash": param_hash,
            "engine_track": "track2",
            "rebalance_freq": spec.allocation.rebalance_freq,
            "price_mode": eff_price_mode,
            "execution_delay": 1,
            "knowledge_lag_days": 0,
            "universe": spec.universe.asset_class,
            "workbench_code_version": command.workbench_code_version,
        }
        if command.rerun_mode is not None:
            config_data["rerun_mode"] = command.rerun_mode
        if command.input_diff:
            config_data["input_diff"] = command.input_diff
        if command.cost_config is not None:
            config_data["cost_config"] = {
                "commission_rate": command.cost_config.commission_rate,
                "commission_min": command.cost_config.commission_min,
                "stamp_duty_rate": command.cost_config.stamp_duty_rate,
                "slippage_bps": command.cost_config.slippage_bps,
                "impact_model": command.cost_config.impact_model.value,
                "impact_y": command.cost_config.impact_y,
                "max_adv_participation": command.cost_config.max_adv_participation,
                "price_mode": command.cost_config.price_mode,
            }
        if command.idempotency is not None:
            config_data = mutation_receipt_detail(
                command.idempotency,
                response={
                    "run_id": run_id,
                    "strategy_id": command.strategy_id,
                    "strategy_version": spec.version,
                },
                detail=config_data,
            )

        self._run_service.create_run(
            run_id=run_id,
            strategy_id=spec.strategy_id,
            strategy_version=str(spec.version),
            mode="backtest",
            parent_run_id=command.parent_run_id or "",
            config_json=json_dumps(config_data),
        )

        if command.idempotency is not None:
            replay = self._existing_submission(command, run_id)
            if replay is None:
                raise AppCommandError("Backtest submission was not persisted")
            return replay

        return BacktestRunResult(
            run_id=run_id,
            strategy_id=spec.strategy_id,
            status="pending",
            strategy_version=spec.version,
            rebalance_freq=spec.allocation.rebalance_freq,
            cost_config=command.cost_config,
        )

    def _existing_submission(
        self, command: BacktestRunCommand, run_id: str
    ) -> BacktestRunResult | None:
        if command.idempotency is None:
            return None
        record = self._run_service.get_run(run_id)
        if record is None:
            return None
        try:
            decoded = json.loads(record.config_json)
        except json.JSONDecodeError as exc:
            raise AppConflictError("Invalid backtest submission receipt") from exc
        if not isinstance(decoded, dict):
            raise AppConflictError("Invalid backtest submission receipt")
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
            raise AppConflictError("Invalid backtest submission version")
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
            raise AppConflictError("Invalid backtest submission receipt")
        status = record.status
        if status == RunStatus.FAILED and record.error_message.startswith(
            _WORKER_SUBMIT_FAILURE_PREFIX
        ):
            retry_fn = getattr(self._run_service, "retry_failed", None)
            if callable(retry_fn) and retry_fn(run_id, config_json=record.config_json):
                status = RunStatus.PENDING
        frequency = config.get("rebalance_freq")
        return BacktestRunResult(
            run_id=run_id,
            rebalance_freq=frequency if isinstance(frequency, str) else None,
            strategy_id=record.strategy_id,
            status=status,
            strategy_version=version,
            cost_config=command.cost_config,
        )

    @staticmethod
    def _parse_strict_iso_date(raw: str, *, field_name: str, error_code: str) -> date:
        if not isinstance(raw, str) or _ISO_DATE_RE.fullmatch(raw) is None:
            raise AppValidationError(
                f"日期格式无效: {field_name}='{raw}', 期望 YYYY-MM-DD",
                error_code=error_code,
                field_errors=(
                    AppFieldError(
                        pointer=f"/{field_name}",
                        code=error_code,
                        detail="Expected canonical YYYY-MM-DD calendar date",
                    ),
                ),
            )
        try:
            return date.fromisoformat(raw)
        except ValueError:
            raise AppValidationError(
                f"日期格式无效: {field_name}='{raw}', 期望 YYYY-MM-DD",
                error_code=error_code,
                field_errors=(
                    AppFieldError(
                        pointer=f"/{field_name}",
                        code=error_code,
                        detail="Expected valid YYYY-MM-DD calendar date",
                    ),
                ),
            ) from None

    @classmethod
    def _validate_dates(
        cls,
        start_date: str,
        end_date: str,
        *,
        as_of_date: str | None = None,
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
    ) -> tuple[date, date, date | None, date]:
        start = cls._parse_strict_iso_date(
            start_date, field_name="start_date", error_code="INVALID_START_DATE"
        )
        end = cls._parse_strict_iso_date(
            end_date, field_name="end_date", error_code="INVALID_END_DATE"
        )
        parsed_as_of = (
            cls._parse_strict_iso_date(
                as_of_date, field_name="as_of_date", error_code="INVALID_AS_OF_DATE"
            )
            if as_of_date is not None
            else None
        )
        _, cutoff = resolve_backtest_clock_cutoff(
            start,
            end,
            as_of_date=parsed_as_of,
            phase=phase,
        )
        return start, end, parsed_as_of, cutoff


# ---------------------------------------------------------------------------
# Cancel / Retry Command Handlers
# ---------------------------------------------------------------------------

_CANCEL_ALLOWED = {RunStatus.PENDING, RunStatus.RUNNING}
_RETRY_ALLOWED = {RunStatus.FAILED, RunStatus.CANCELLED}


@dataclass(frozen=True)
class CancelRunCommand:
    """Cancel an in-flight backtest run."""

    run_id: str


@dataclass(frozen=True)
class RetryRunCommand:
    """Retry a failed/cancelled (or pinned completed) backtest run."""

    run_id: str
    idempotency: MutationIdempotency | None = None
    workbench_code_version: str | None = None


class CancelRunHandler:
    """Cancel or delete terminal backtest runs."""

    def __init__(self, *, run_service: RunLifecycleService) -> None:
        self._run_service = run_service

    def handle(self, command: CancelRunCommand) -> None:
        """Mark a pending/running backtest run cancelled."""
        run_id = command.run_id
        record = self._run_service.get_run(run_id)
        if record is None:
            raise AppNotFoundError(
                f"Run not found: {run_id}",
                error_code="BACKTEST_RUN_NOT_FOUND",
                details={"run_id": run_id},
            )
        if record.status not in _CANCEL_ALLOWED:
            raise AppConflictError(
                f"Cannot cancel run in '{record.status}' status",
                error_code="BACKTEST_RUN_STATE_CONFLICT",
                details={"run_id": run_id, "status": str(record.status)},
            )
        self._run_service.mark_cancelled(run_id)

    def delete_terminal(self, run_id: str) -> bool:
        """Delete a failed or cancelled backtest run; reject active/completed runs."""
        record = self._run_service.get_run(run_id)
        if record is None:
            raise AppNotFoundError(
                f"Run not found: {run_id}",
                error_code="BACKTEST_RUN_NOT_FOUND",
                details={"run_id": run_id},
            )
        if record.status not in {"failed", "cancelled"}:
            raise AppConflictError(
                f"Cannot delete run in '{record.status}' status; "
                "only failed or cancelled runs can be deleted",
                error_code="BACKTEST_RUN_STATE_CONFLICT",
                details={"run_id": run_id, "status": str(record.status)},
            )
        deleter = getattr(self._run_service, "delete_terminal_run", None)
        if not callable(deleter):
            raise AppCommandError("configured run store does not support deletion")
        return bool(deleter(run_id))

    def purge_legacy_runs(
        self,
        *,
        archive_path: Path,
        reason: str,
        purged_at: str,
    ) -> dict[str, object]:
        """Archive and atomically purge pre-5-block legacy backtest rows."""
        purger = getattr(self._run_service, "purge_legacy_runs", None)
        if not callable(purger):
            raise AppCommandError("configured run store does not support legacy purge")
        return dict(
            purger(
                archive_path=archive_path,
                reason=reason,
                purged_at=purged_at,
            )
        )


class RetryRunHandler:
    """Create a child retry run from a failed/cancelled or pinned completed run."""

    def __init__(
        self,
        *,
        run_service: RunLifecycleService,
        artifacts: StrategyArtifactService | None = None,
    ) -> None:
        self._run_service = run_service
        self._artifacts = artifacts

    def _rerun_config(self, record: StrategyRunRecord) -> tuple[str, bool]:
        config = _load_config_json(record.config_json)
        original = (
            self._artifacts.get_artifact(f"{record.run_id}:historical_inputs")
            if self._artifacts is not None
            else None
        )
        if is_track2_rerun_pinned(record, config):
            if original is not None:
                if (
                    original.metadata.get("input_status") not in (None, "ready")
                    or original.metadata.get("restricted_suspension_valuation") is True
                ):
                    raise AppConflictError(
                        "Cannot reproduce run with restricted historical inputs",
                        error_code="BACKTEST_RERUN_UNSUPPORTED",
                    )
                orig_ver = original.metadata.get("data_version_id")
                if isinstance(orig_ver, str) and orig_ver:
                    config["data_version_id"] = orig_ver
            cleaned = without_validated_mutation_receipt(config)
            has_data_ver = bool(cleaned.get("data_version_id"))
            has_spec_or_cost = any(
                k in cleaned for k in ("strategy_spec_json", "cost_config", "spec_hash")
            )
            reproducible = (
                has_data_ver or self._artifacts is None
            ) and has_spec_or_cost
            return json_dumps(cleaned), reproducible
        pin = workbench_rerun_pin(record, config, original)
        if pin is None:
            raise AppConflictError(
                "Cannot rerun without a saved workbench request and fixed inputs",
                error_code="BACKTEST_RERUN_UNSUPPORTED",
            )
        config["strategy_version"], config["data_version_id"] = pin
        config.pop("rebalance_freq", None)
        return json_dumps(without_validated_mutation_receipt(config)), True

    def handle(self, command: RetryRunCommand) -> str:
        """Persist and return the new child ``run_id``."""
        run_id = command.run_id
        record = self._run_service.get_run(run_id)
        if record is None:
            raise AppNotFoundError(
                f"Run not found: {run_id}",
                error_code="BACKTEST_RUN_NOT_FOUND",
                details={"run_id": run_id},
            )

        if record.status == RunStatus.COMPLETED:
            config_json, is_reproducible = self._rerun_config(record)
            parsed_cfg = _load_config_json(config_json)
            parsed_cfg["rerun_mode"] = (
                "reproduce" if is_reproducible else "modified_rerun"
            )
            config_json = json_dumps(parsed_cfg)
        elif record.status in _RETRY_ALLOWED:
            config_json = json_dumps(
                without_validated_mutation_receipt(
                    _load_config_json(record.config_json)
                )
            )
        else:
            raise AppConflictError(
                f"Cannot retry run in '{record.status}' status",
                error_code="BACKTEST_RUN_STATE_CONFLICT",
                details={"run_id": run_id, "status": str(record.status)},
            )

        new_run_id = (
            canonical_request_hash(mutation_event_id(command.idempotency))
            if command.idempotency is not None
            else uuid.uuid4().hex[:8]
        )
        expected = {"run_id": new_run_id, "parent_run_id": run_id}
        if command.idempotency is not None:
            config_json = json_dumps(
                mutation_receipt_detail(
                    command.idempotency,
                    response=expected,
                    detail=without_validated_mutation_receipt(
                        _load_config_json(config_json)
                    ),
                )
            )
        if command.workbench_code_version is not None:
            owned_config = _load_config_json(config_json)
            if "resume_from_run_id" in owned_config:
                _require_checkpoint_code_version(
                    owned_config, command.workbench_code_version
                )
            owned_config["workbench_code_version"] = command.workbench_code_version
            config_json = json_dumps(owned_config)
        self._run_service.create_run(
            run_id=new_run_id,
            strategy_id=record.strategy_id,
            strategy_version=record.strategy_version,
            mode=record.mode,
            parent_run_id=run_id,
            config_json=config_json,
        )
        if command.idempotency is not None:
            self._verify_and_recover_retry_child(
                new_run_id=new_run_id,
                parent_run_id=run_id,
                expected=expected,
                idempotency=command.idempotency,
            )
        return new_run_id

    def _verify_and_recover_retry_child(
        self,
        *,
        new_run_id: str,
        parent_run_id: str,
        expected: Mapping[str, object],
        idempotency: MutationIdempotency,
    ) -> None:
        child = self._run_service.get_run(new_run_id)
        if child is None or child.parent_run_id != parent_run_id:
            raise AppCommandError("Retry request was not persisted")
        saved: object = json.loads(child.config_json)
        if (
            not isinstance(saved, dict)
            or find_mutation_receipt([cast("dict[str, object]", saved)], idempotency)
            != expected
        ):
            raise AppConflictError("Invalid backtest retry receipt")
        if child.status == RunStatus.FAILED and child.error_message.startswith(
            _WORKER_SUBMIT_FAILURE_PREFIX
        ):
            retry_fn = getattr(self._run_service, "retry_failed", None)
            if callable(retry_fn):
                retry_fn(new_run_id, config_json=child.config_json)

    def mark_submission_failed(self, run_id: str, error_message: str) -> None:
        """Mark a pending retry run failed when background worker submission fails."""
        self._run_service.mark_pending_failed(run_id, error_message)


def _require_checkpoint_code_version(
    config: dict[str, object], code_version: str | None
) -> None:
    if (
        code_version is not None
        and config.get("workbench_code_version") != code_version
    ):
        raise AppConflictError(
            "Checkpoint code identity differs. Use the original build."
        )


def _load_config_json(config_json: str) -> dict[str, object]:
    """Load run config JSON as a mutable dict."""
    if not config_json:
        return {}
    raw = json.loads(config_json)
    if not isinstance(raw, dict):
        raise AppCommandError("Run config_json must be an object")
    raw_dict = cast(dict[object, object], raw)
    return {str(key): value for key, value in raw_dict.items()}
