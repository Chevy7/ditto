"""数据质量检查 Command — 写入时 DQ 校验的原子写操作 (Data Layer v2)."""

from __future__ import annotations

from datetime import date

import polars as pl
from ditto_data.quality import QualityEngine
from ditto_data.quality.quality_types import (
    DQIssue,
    DQResult,
)
from ditto_data.quality.quality_types import (
    DQSeverity as QualitySeverity,
)
from ditto_data.state.control_store import (
    DQAnomalyInput,
    DQAnomalyRow,
    DQDisposition,
    DQSeverity,
    StateControlStore,
)
from ditto_platform.foundation import logger

from ditto_application.contracts import CheckDataQualityCommand
from ditto_application.exceptions import AppCommandError

__all__ = [
    "CheckDataQualityHandler",
]

_ISO_DATE_LENGTH = 10
_SEVERITY_MAP: dict[QualitySeverity, DQSeverity] = {
    QualitySeverity.ERROR: "L1_REJECT_WRITE",
    QualitySeverity.WARNING: "L2_QUARANTINE_ROW",
    QualitySeverity.ALERT: "L3_DEGRADE_WITH_BADGE",
}


def _extract_sample_fields(
    issue: DQIssue,
) -> tuple[date | None, int | None, str | None]:
    if not issue.sample_data:
        return None, None, None
    first = issue.sample_data[0]
    raw_date = first.get("trade_date")
    parsed_date: date | None = None
    if isinstance(raw_date, str) and len(raw_date) >= _ISO_DATE_LENGTH:
        try:
            parsed_date = date.fromisoformat(raw_date[:_ISO_DATE_LENGTH])
        except ValueError:
            parsed_date = None
    raw_iid = first.get("instrument_id")
    instrument_id = (
        raw_iid if isinstance(raw_iid, int) and not isinstance(raw_iid, bool) else None
    )
    raw_code = first.get("ts_code") or first.get("source_ticker")
    ts_code = str(raw_code) if isinstance(raw_code, str) and raw_code else None
    return parsed_date, instrument_id, ts_code


class CheckDataQualityHandler:
    """
    数据质量检查 Command Handler — L1/L2 检查 + Tier 2 异常记录写入.

    直接依赖 ditto_data 层服务（QualityEngine + StateControlStore），
    编排 check -> dq_anomalies 写入与查询流程。
    """

    def __init__(
        self,
        engine: QualityEngine,
        control_store: StateControlStore | None = None,
    ) -> None:
        self._engine = engine
        self._control_store = control_store

    def handle(self, cmd: CheckDataQualityCommand) -> tuple[pl.DataFrame, DQResult]:
        """执行 L1/L2 质量检查，必要时向 Tier 2 ``dq_anomalies`` 记录异常."""
        try:
            result = self._engine.check(
                df=cmd.df,
                dataset=cmd.dataset,
                levels=["l1", "l2"],
                context=cmd.context,
            )
        except ValueError as exc:
            raise AppCommandError(
                str(exc),
                command="check_data_quality",
                dataset=cmd.dataset,
            ) from exc

        self._log_check_result(result, cmd.dataset)

        if result.issues:
            self._record_anomalies(result, cmd.dataset)

        return cmd.df, result

    def list_anomalies(
        self,
        *,
        dataset_key: str | None = None,
        disposition: DQDisposition | None = None,
        limit: int = 200,
    ) -> list[DQAnomalyRow]:
        """从 Tier 2 ``StateControlStore`` 查询已记录的 DQ 异常."""
        if self._control_store is None:
            return []
        return self._control_store.list_dq_anomalies(
            dataset_key=dataset_key,
            disposition=disposition,
            limit=limit,
        )

    def _log_check_result(self, result: DQResult, dataset: str) -> None:
        """记录 DQ 检查结果."""
        if result.passed is None:
            logger.info(
                "DQ rules not configured for write",
                event="dq_write_not_configured",
                dataset=dataset,
            )
        elif result.issues:
            logger.warning(
                "DQ issues found during write",
                event="dq_write_check",
                dataset=dataset,
                issue_count=len(result.issues),
                error_count=result.error_count,
                warn_count=result.warn_count,
            )
        else:
            logger.debug(
                "DQ check passed",
                event="dq_write_check",
                dataset=dataset,
            )

    def _record_anomalies(self, result: DQResult, dataset: str) -> None:
        """将存在质量问题的 findings 写入 Tier 2 ``dq_anomalies``."""
        if self._control_store is None:
            logger.info(
                "StateControlStore not configured, skipping DQ anomaly recording",
                event="dq_quarantine_skipped",
                dataset=dataset,
                issue_count=len(result.issues),
            )
            return

        for issue in result.issues:
            if issue.affected_rows == 0 and not issue.sample_data:
                continue
            self._save_anomaly(dataset, issue)

    def _save_anomaly(self, dataset: str, issue: DQIssue) -> None:
        """保存单个 issue 到 ``dq_anomalies``."""
        if self._control_store is None:
            raise AppCommandError("control_store 未初始化")
        trade_date, instrument_id, ts_code = _extract_sample_fields(issue)
        severity = _SEVERITY_MAP.get(issue.severity, "L2_QUARANTINE_ROW")
        disposition: DQDisposition = (
            "open" if severity == "L3_DEGRADE_WITH_BADGE" else "quarantined"
        )
        try:
            self._control_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key=dataset,
                    severity=severity,
                    rule_code=issue.rule_name,
                    reason=issue.message,
                    trade_date=trade_date,
                    instrument_id=instrument_id,
                    ts_code=ts_code,
                    disposition=disposition,
                )
            )
            logger.info(
                "Recorded DQ anomaly",
                event="dq_quarantine",
                dataset=dataset,
                rule_id=issue.rule_name,
                severity=severity,
                affected_rows=issue.affected_rows,
            )
        except Exception:
            logger.exception(
                "Unexpected error during DQ anomaly recording",
                event="dq_quarantine_unexpected_error",
                dataset=dataset,
                rule_id=issue.rule_name,
            )
